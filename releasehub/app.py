"""HTTP API, authentication and JSON serialization."""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import secrets
import shutil
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlsplit

from .archive import ARCHIVE_FORMATS, archive_extension, archive_mime, list_archive
from .auth import (
    COOKIE_NAME,
    LoginRateLimiter,
    SessionManager,
    hash_password,
    parse_cookies,
    verify_password,
)
from .config import Config
from .database import Database
from .github import GitHubClient, GitHubError
from .manager import ReleaseManager
from .transport import TransportError, parse_proxy
from .utils import (
    filter_assets,
    iso_from_ts,
    mask_secret,
    parse_bool,
    parse_int,
    parse_repo_input,
    sanitize_filename,
    truncate,
)
from .version import APP_NAME, APP_NAME_CN, VERSION

LOGGER = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(self, status: int, message: str, *, code: str = "error"):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


@dataclass
class JsonResponse:
    payload: Any
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class FileResponse:
    path: Path
    download_name: str
    content_type: str
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class EmptyResponse:
    status: int = 204
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes
    client_ip: str
    cookies: dict[str, str]

    def query_one(self, name: str, default: str | None = None) -> str | None:
        values = self.query.get(name)
        return values[0] if values else default

    def json(self) -> dict[str, Any]:
        if not self.body:
            return {}
        try:
            data = json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError(400, "请求体不是有效的 JSON")
        if not isinstance(data, dict):
            raise ApiError(400, "请求体必须是 JSON 对象")
        return data


class ReleaseHubApp:
    def __init__(self, config: Config | None = None):
        self.config = config or Config.from_env()
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        self.data_dir = self.config.data_dir.resolve()
        self.web_dir = self.config.web_dir.resolve()
        self.db = Database(self.data_dir / "releasehub.db")
        self.initial_password = self.db.initialize(
            admin_password=self.config.admin_password,
            reset_password=self.config.reset_password,
            auth_disabled=self.config.auth_disabled,
        )
        self.secret = self._load_secret()
        self.sessions = SessionManager(
            self.secret, secure=self.config.cookie_secure
        )
        self.login_limiter = LoginRateLimiter()
        self.started_at = time.time()

        try:
            configured_workers = int(
                self.db.get_setting("max_parallel_downloads", "2") or 2
            )
        except (TypeError, ValueError):
            configured_workers = 2
        self.manager = ReleaseManager(
            self.db,
            self.data_dir,
            scheduler_enabled=self.config.scheduler_enabled,
            max_workers=max(2, min(5, configured_workers + 1)),
        )
        self.manager.start()
        self._routes = self._build_routes()
        if self.initial_password:
            LOGGER.warning(
                "首次启动已生成管理员密码: %s  （登录后请在“设置”中修改）",
                self.initial_password,
            )
        self.db.log("info", f"{APP_NAME} {VERSION} 初始化完成")

    # ------------------------------------------------------------------ lifecycle
    def close(self) -> None:
        self.manager.stop()

    def _load_secret(self) -> bytes:
        path = self.data_dir / "secret.key"
        try:
            if path.exists():
                data = path.read_bytes()
                if len(data) >= 32:
                    return data
            data = secrets.token_bytes(48)
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            return data
        except OSError:
            LOGGER.exception("无法持久化会话密钥，临时密钥仅本次运行有效")
            return secrets.token_bytes(48)

    @property
    def auth_disabled(self) -> bool:
        return parse_bool(self.db.get_setting("auth_disabled", "0"), False)

    # -------------------------------------------------------------------- routes
    def _build_routes(self) -> list[tuple[str, re.Pattern[str], str]]:
        entries = [
            ("GET", r"^/api/auth/status$", "auth_status"),
            ("POST", r"^/api/auth/login$", "auth_login"),
            ("POST", r"^/api/auth/logout$", "auth_logout"),
            ("POST", r"^/api/auth/password$", "auth_password"),
            ("GET", r"^/api/dashboard$", "dashboard"),
            ("GET", r"^/api/projects$", "projects_list"),
            ("POST", r"^/api/projects$", "projects_create"),
            ("GET", r"^/api/projects/(?P<project_id>\d+)$", "project_get"),
            ("PATCH", r"^/api/projects/(?P<project_id>\d+)$", "project_update"),
            ("DELETE", r"^/api/projects/(?P<project_id>\d+)$", "project_delete"),
            ("POST", r"^/api/projects/(?P<project_id>\d+)/check$", "project_check"),
            ("POST", r"^/api/projects/(?P<project_id>\d+)/pause$", "project_pause"),
            ("POST", r"^/api/projects/(?P<project_id>\d+)/resume$", "project_resume"),
            ("GET", r"^/api/projects/(?P<project_id>\d+)/releases$", "project_releases"),
            ("GET", r"^/api/projects/(?P<project_id>\d+)/current/archive$", "project_current_archive"),
            ("GET", r"^/api/active$", "active_state"),
            ("GET", r"^/api/versions/overview$", "versions_overview"),
            ("GET", r"^/api/releases$", "releases_list"),
            ("GET", r"^/api/releases/(?P<release_id>\d+)$", "release_get"),
            ("POST", r"^/api/releases/(?P<release_id>\d+)/download$", "release_download"),
            ("POST", r"^/api/releases/(?P<release_id>\d+)/download/pause$", "release_download_pause"),
            ("POST", r"^/api/releases/(?P<release_id>\d+)/download/resume$", "release_download_resume"),
            ("POST", r"^/api/releases/(?P<release_id>\d+)/download/cancel$", "release_download_cancel"),
            ("POST", r"^/api/releases/(?P<release_id>\d+)/pin$", "release_pin"),
            ("POST", r"^/api/releases/(?P<release_id>\d+)/activate$", "release_activate"),
            ("DELETE", r"^/api/releases/(?P<release_id>\d+)$", "release_delete"),
            ("GET", r"^/api/releases/(?P<release_id>\d+)/archive$", "release_archive"),
            ("GET", r"^/api/settings$", "settings_get"),
            ("PUT", r"^/api/settings$", "settings_update"),
            ("POST", r"^/api/settings/test$", "settings_test"),
            ("GET", r"^/api/logs$", "logs_list"),
            ("DELETE", r"^/api/logs$", "logs_clear"),
            ("GET", r"^/api/system$", "system_info"),
            ("GET", r"^/healthz$", "health"),
        ]
        return [
            (method, re.compile(pattern), handler) for method, pattern, handler in entries
        ]

    def dispatch(self, request: Request) -> JsonResponse | FileResponse | EmptyResponse:
        if request.path != "/healthz" and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            self._check_csrf(request)

        public = request.path in ("/api/auth/status", "/api/auth/login", "/healthz")
        settings = self.db.get_settings()
        if not public and not self._authenticated(request, settings):
            raise ApiError(401, "未登录或会话已过期", code="unauthorized")

        for method, pattern, handler_name in self._routes:
            if method != request.method:
                continue
            match = pattern.match(request.path)
            if not match:
                continue
            kwargs: dict[str, Any] = {}
            for key, value in match.groupdict().items():
                kwargs[key] = int(value) if key.endswith("_id") else value
            try:
                handler: Callable[..., Any] = getattr(self, handler_name)
                return handler(request, **kwargs)
            except ApiError:
                raise
            except (ValueError, TransportError) as exc:
                raise ApiError(400, str(exc)) from exc
        raise ApiError(404, "接口不存在", code="not_found")

    def _check_csrf(self, request: Request) -> None:
        if request.path == "/api/auth/login":
            return
        if request.headers.get("x-requested-with") != "ReleaseHub":
            raise ApiError(403, "请求缺少安全校验头", code="csrf")
        origin = request.headers.get("origin")
        if origin:
            parsed = urlsplit(origin)
            host = request.headers.get("host", "")
            if parsed.netloc.lower() != host.lower():
                raise ApiError(403, "跨站请求已被拒绝", code="csrf")

    def _authenticated(self, request: Request, settings: dict[str, str]) -> bool:
        if parse_bool(settings.get("auth_disabled"), False):
            return True
        token = request.cookies.get(COOKIE_NAME)
        return self.sessions.verify(token, settings.get("password_hash", ""))

    # --------------------------------------------------------------------- auth
    def auth_status(self, request: Request) -> JsonResponse:
        settings = self.db.get_settings()
        authenticated = self._authenticated(request, settings)
        return JsonResponse(
            {
                "authenticated": authenticated,
                "auth_disabled": parse_bool(settings.get("auth_disabled"), False),
                "username": settings.get("username") or "admin",
                "password_is_default": parse_bool(
                    settings.get("password_is_default"), True
                ),
                "app_name": APP_NAME,
                "app_name_cn": APP_NAME_CN,
                "version": VERSION,
            }
        )

    def auth_login(self, request: Request) -> JsonResponse:
        settings = self.db.get_settings()
        if parse_bool(settings.get("auth_disabled"), False):
            return JsonResponse({"ok": True, "auth_disabled": True})
        ip = request.client_ip
        if self.login_limiter.blocked(ip):
            retry = self.login_limiter.retry_after(ip)
            raise ApiError(
                429, f"尝试次数过多，请在 {retry} 秒后重试", code="rate_limited"
            )
        body = request.json()
        configured_username = settings.get("username") or "admin"
        username = str(body.get("username") or configured_username).strip()
        password = str(body.get("password") or "")
        username_ok = username.casefold() == configured_username.casefold()
        password_ok = verify_password(password, settings.get("password_hash", ""))
        if not username_ok or not password_ok:
            self.login_limiter.fail(ip)
            self.db.log("warning", f"管理员登录失败（来源 {ip}）")
            raise ApiError(401, "用户名或密码不正确", code="bad_credentials")
        self.login_limiter.reset(ip)
        token = self.sessions.issue(settings.get("password_hash", ""))
        self.db.log("info", "管理员已登录")
        return JsonResponse(
            {
                "ok": True,
                "password_is_default": parse_bool(
                    settings.get("password_is_default"), True
                ),
            },
            headers={"Set-Cookie": self.sessions.cookie_header(token)},
        )

    def auth_logout(self, request: Request) -> JsonResponse:
        self.db.log("info", "管理员已退出登录")
        return JsonResponse(
            {"ok": True},
            headers={"Set-Cookie": self.sessions.clear_cookie_header()},
        )

    def auth_password(self, request: Request) -> JsonResponse:
        body = request.json()
        current = str(body.get("current_password") or "")
        new_password = str(body.get("new_password") or "")
        settings = self.db.get_settings()
        if not verify_password(current, settings.get("password_hash", "")):
            raise ApiError(400, "当前密码不正确")
        if len(new_password) < 8:
            raise ApiError(400, "新密码至少需要 8 位")
        if len(new_password) > 128:
            raise ApiError(400, "新密码过长")
        if new_password == current:
            raise ApiError(400, "新密码不能与当前密码相同")
        new_hash = hash_password(new_password)
        self.db.update_settings(
            {"password_hash": new_hash, "password_is_default": "0"}
        )
        token = self.sessions.issue(new_hash)
        self.db.log("warning", "管理员密码已修改")
        return JsonResponse(
            {"ok": True},
            headers={"Set-Cookie": self.sessions.cookie_header(token)},
        )

    # -------------------------------------------------------------- serialization
    @staticmethod
    def _bool(value: Any) -> bool:
        return bool(value)

    def serialize_project(self, project: dict[str, Any]) -> dict[str, Any]:
        state = self.manager.get_state(int(project["id"]))
        if state.get("state") not in (None, "idle"):
            status = "busy"
        elif project.get("last_error"):
            status = "error"
        elif not project.get("enabled"):
            status = "paused"
        else:
            status = "active"
        token = project.get("token") or ""
        return {
            "id": int(project["id"]),
            "owner": project["owner"],
            "repo": project["repo"],
            "full_name": f"{project['owner']}/{project['repo']}",
            "display_name": project.get("display_name") or project["repo"],
            "url": f"https://github.com/{project['owner']}/{project['repo']}",
            "enabled": self._bool(project.get("enabled")),
            "status": status,
            "include_prerelease": self._bool(project.get("include_prerelease")),
            "asset_include": project.get("asset_include") or "",
            "asset_exclude": project.get("asset_exclude") or "",
            "archive_format": project.get("archive_format") or "zip",
            "keep_versions": int(project.get("keep_versions") or 0),
            "check_interval": int(project.get("check_interval") or 3600),
            "auto_download": self._bool(project.get("auto_download")),
            "initialized": self._bool(project.get("initialized")),
            "latest_tag": project.get("latest_tag") or "",
            "current_release_id": project.get("current_release_id"),
            "last_checked_at": project.get("last_checked_at"),
            "next_check_at": iso_from_ts(project.get("next_check_at")),
            "last_error": project.get("last_error") or "",
            "created_at": project.get("created_at"),
            "updated_at": project.get("updated_at"),
            "version_count": int(project.get("version_count") or 0),
            "storage_bytes": int(project.get("storage_bytes") or 0),
            "available_count": int(project.get("available_count") or 0),
            "failed_count": int(project.get("failed_count") or 0),
            "token_set": bool(token),
            "token_hint": mask_secret(token),
            "active": state,
        }

    def _online_release_files(self, release: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            assets = json.loads(release.get("assets_json") or "[]")
        except (TypeError, json.JSONDecodeError):
            assets = []
        files: list[dict[str, Any]] = []
        for asset in assets if isinstance(assets, list) else []:
            if not isinstance(asset, dict):
                continue
            files.append({
                "name": str(asset.get("name") or ""),
                "size": int(asset.get("size") or 0),
                "download_url": str(asset.get("browser_download_url") or ""),
                "sha256": "",
                "source": False,
            })
        owner = str(release.get("owner") or "").strip()
        repo = str(release.get("repo") or "").strip()
        tag = str(release.get("tag") or "").strip()
        if owner and repo and tag:
            encoded = quote(tag, safe="")
            base = f"https://github.com/{owner}/{repo}/archive/refs/tags/{encoded}"
            files.insert(0, {
                "name": "source-code.zip",
                "size": 0,
                "download_url": f"{base}.zip",
                "sha256": "",
                "source": True,
            })
            files.insert(1, {
                "name": "source-code.tar.gz",
                "size": 0,
                "download_url": f"{base}.tar.gz",
                "sha256": "",
                "source": True,
            })
        return files

    def serialize_release(
        self, release: dict[str, Any], *, detail: bool = False
    ) -> dict[str, Any]:
        archive = self.manager.resolve_archive(release)
        has_update = bool(
            release.get("status") in ("done", "empty")
            and release.get("downloaded_fingerprint")
            and release.get("asset_fingerprint")
            and release["downloaded_fingerprint"] != release["asset_fingerprint"]
        )
        project_name = release.get("project_name") or ""
        if not project_name:
            project = self.db.get_project(int(release["project_id"]))
            project_name = project["display_name"] if project else ""
        data: dict[str, Any] = {
            "id": int(release["id"]),
            "project_id": int(release["project_id"]),
            "project_name": project_name,
            "owner": release.get("owner") or "",
            "repo": release.get("repo") or "",
            "github_release_id": release.get("github_release_id"),
            "tag": release.get("tag") or "",
            "name": release.get("name") or "",
            "prerelease": self._bool(release.get("prerelease")),
            "published_at": release.get("published_at"),
            "discovered_at": release.get("discovered_at"),
            "completed_at": release.get("completed_at"),
            "status": release.get("status") or "available",
            "archive_format": release.get("archive_format") or "",
            "archive_size": int(release.get("archive_size") or 0),
            "total_size": int(release.get("total_size") or 0),
            "checksum": release.get("checksum") or "",
            "asset_count": int(release.get("asset_count") or 0),
            "error": release.get("error") or "",
            "progress": int(release.get("progress") or 0),
            "progress_text": release.get("progress_text") or "",
            "download_speed": int(release.get("download_speed") or 0),
            "download_bytes": int(release.get("download_bytes") or 0),
            "pinned": self._bool(release.get("pinned")),
            "is_current": self._bool(release.get("is_current")),
            "revision": int(release.get("revision") or 0),
            "has_update": has_update,
            "html_url": release.get("html_url") or "",
            "archive_available": archive is not None,
            "download_url": f"/api/releases/{release['id']}/archive"
            if archive is not None else "",
            "can_activate": release.get("status") == "done"
            and not self._bool(release.get("is_current")),
            "can_delete": not self._bool(release.get("is_current"))
            and release.get("status") != "downloading",
            "body": truncate(release.get("body") or "", 3000)
            if detail else truncate(release.get("body") or "", 400),
        }
        if detail:
            if archive is not None:
                try:
                    archive_files = list_archive(archive)
                except (OSError, ValueError):
                    archive_files = []
                if not archive_files:
                    archive_files = self.db.get_release_assets(int(release["id"]))
                data["files_mode"] = "archive"
                data["archive_files"] = archive_files
                data["archive_file_count"] = len(archive_files)
                data["online_files"] = []
                data["assets"] = archive_files
            else:
                online_files = self._online_release_files(release)
                data["files_mode"] = "online"
                data["online_files"] = online_files
                data["archive_files"] = []
                data["archive_file_count"] = 0
                data["assets"] = online_files
        return data

    # ---------------------------------------------------------------- dashboard
    def dashboard(self, request: Request) -> JsonResponse:
        stats = self.db.stats()
        projects = [
            self.serialize_project(project)
            for project in self.db.list_projects()[:8]
        ]
        releases = [
            self.serialize_release(release)
            for release in self.db.latest_releases(8)
        ]
        logs = self.db.list_logs(limit=12)
        disk = self._disk_info()
        return JsonResponse(
            {
                "stats": stats,
                "projects": projects,
                "recent_releases": releases,
                "logs": logs,
                "disk": disk,
                "system": self._system_payload(),
            }
        )

    # ------------------------------------------------------------------ projects
    def _project_defaults(self) -> dict[str, Any]:
        settings = self.db.get_settings()
        return {
            "display_name": "",
            "enabled": True,
            "include_prerelease": parse_bool(
                settings.get("default_include_prerelease"), False
            ),
            "asset_include": "",
            "asset_exclude": "",
            "archive_format": settings.get("default_archive_format") or "zip",
            "keep_versions": int(settings.get("default_keep_versions") or 5),
            "check_interval": int(settings.get("default_check_interval") or 3600),
            "auto_download": parse_bool(
                settings.get("default_auto_download"), True
            ),
            "token": "",
        }

    def _validate_project_fields(
        self, body: dict[str, Any], base: dict[str, Any]
    ) -> dict[str, Any]:
        values = dict(base)
        if "display_name" in body:
            name = str(body.get("display_name") or "").strip()
            if len(name) > 80:
                raise ApiError(400, "项目名称不能超过 80 个字符")
            values["display_name"] = name
        if "enabled" in body:
            values["enabled"] = parse_bool(body.get("enabled"))
        if "include_prerelease" in body:
            values["include_prerelease"] = parse_bool(body.get("include_prerelease"))
        if "auto_download" in body:
            values["auto_download"] = parse_bool(body.get("auto_download"))
        if "asset_include" in body:
            values["asset_include"] = str(body.get("asset_include") or "").strip()[:2000]
        if "asset_exclude" in body:
            values["asset_exclude"] = str(body.get("asset_exclude") or "").strip()[:2000]
        if "archive_format" in body:
            fmt = str(body.get("archive_format") or "zip")
            if fmt not in ARCHIVE_FORMATS:
                raise ApiError(400, "压缩格式仅支持 zip 或 tar.gz")
            values["archive_format"] = fmt
        if "keep_versions" in body:
            values["keep_versions"] = parse_int(
                body.get("keep_versions"), default=5, minimum=0, maximum=100,
                label="保留版本数",
            )
        if "check_interval" in body:
            values["check_interval"] = parse_int(
                body.get("check_interval"), default=3600, minimum=60,
                maximum=604800, label="检查间隔",
            )
        if "token" in body:
            token = str(body.get("token") or "").strip()
            if len(token) > 500:
                raise ApiError(400, "Token 过长")
            values["token"] = token
        if body.get("clear_token"):
            values["token"] = ""
        if not values.get("display_name"):
            values["display_name"] = values.get("repo") or "项目"
        return values

    def projects_list(self, request: Request) -> JsonResponse:
        items = [self.serialize_project(project) for project in self.db.list_projects()]
        return JsonResponse({"items": items, "total": len(items)})

    def projects_create(self, request: Request) -> JsonResponse:
        body = request.json()
        owner, repo = parse_repo_input(str(body.get("repo") or ""))
        existing = self.db.get_project_by_repo(owner, repo)
        if existing:
            raise ApiError(409, f"{owner}/{repo} 已在监控列表中")
        defaults = self._project_defaults()
        defaults.update({"owner": owner, "repo": repo, "display_name": repo})
        values = self._validate_project_fields(body, defaults)
        if not values.get("display_name"):
            values["display_name"] = repo
        project = self.db.create_project(values)
        self.db.log(
            "info",
            f"添加项目 {project['display_name']}（{owner}/{repo}）",
            project_id=int(project["id"]), project_name=project["display_name"],
        )
        queued = False
        if parse_bool(body.get("check_now"), True):
            queued = self.manager.submit_check(int(project["id"]), manual=True)
        project = self.db.get_project(int(project["id"]))
        assert project is not None
        return JsonResponse(
            {"project": self.serialize_project(project), "check_queued": queued},
            status=201,
        )

    def _get_project_or_404(self, project_id: int) -> dict[str, Any]:
        project = self.db.get_project(project_id)
        if not project:
            raise ApiError(404, "项目不存在")
        return project

    def project_get(self, request: Request, project_id: int) -> JsonResponse:
        project = self._get_project_or_404(project_id)
        return JsonResponse({"project": self.serialize_project(project)})

    def project_update(self, request: Request, project_id: int) -> JsonResponse:
        project = self._get_project_or_404(project_id)
        body = request.json()
        base = {
            "display_name": project.get("display_name") or project["repo"],
            "enabled": bool(project.get("enabled")),
            "include_prerelease": bool(project.get("include_prerelease")),
            "auto_download": bool(project.get("auto_download")),
            "asset_include": project.get("asset_include") or "",
            "asset_exclude": project.get("asset_exclude") or "",
            "archive_format": project.get("archive_format") or "zip",
            "keep_versions": int(project.get("keep_versions") or 0),
            "check_interval": int(project.get("check_interval") or 3600),
            "token": project.get("token") or "",
            "repo": project["repo"],
        }
        values = self._validate_project_fields(body, base)
        updates = {
            key: values[key]
            for key in (
                "display_name", "enabled", "include_prerelease", "auto_download",
                "asset_include", "asset_exclude", "archive_format", "keep_versions",
                "check_interval", "token",
            )
        }
        if bool(project.get("enabled")) != bool(values["enabled"]):
            updates["next_check_at"] = 0 if values["enabled"] else None
        if int(project.get("check_interval") or 3600) != int(values["check_interval"]):
            updates["next_check_at"] = time.time()
        old_keep = int(project.get("keep_versions") or 0)
        updated = self.db.update_project(project_id, updates)
        assert updated is not None
        self.db.log(
            "info", "项目设置已更新",
            project_id=project_id, project_name=updated["display_name"],
        )
        if int(values["keep_versions"]) != old_keep and not self.manager.is_busy(project_id):
            try:
                self.manager.prune(project_id)
            except Exception:
                LOGGER.exception("Prune failed after project update")
        if values["enabled"] and not project.get("enabled"):
            self.manager.submit_check(project_id, manual=True)
        return JsonResponse({"project": self.serialize_project(updated)})

    def project_delete(self, request: Request, project_id: int) -> JsonResponse:
        project = self._get_project_or_404(project_id)
        delete_files = parse_bool(request.query_one("delete_files", "true"), True)
        self.manager.delete_project(project_id, delete_files=delete_files)
        return JsonResponse(
            {
                "ok": True,
                "deleted": project["display_name"],
                "files_deleted": delete_files,
            }
        )

    def project_check(self, request: Request, project_id: int) -> JsonResponse:
        self._get_project_or_404(project_id)
        if not self.manager.submit_check(project_id, manual=True):
            raise ApiError(409, "项目正在检查或下载，请稍后")
        return JsonResponse({"ok": True, "queued": True}, status=202)

    def project_pause(self, request: Request, project_id: int) -> JsonResponse:
        project = self._get_project_or_404(project_id)
        self.db.update_project(project_id, {"enabled": 0, "next_check_at": None})
        self.db.log(
            "info", "已暂停自动检查",
            project_id=project_id, project_name=project["display_name"],
        )
        updated = self.db.get_project(project_id)
        assert updated is not None
        return JsonResponse({"project": self.serialize_project(updated)})

    def project_resume(self, request: Request, project_id: int) -> JsonResponse:
        project = self._get_project_or_404(project_id)
        self.db.update_project(project_id, {"enabled": 1, "next_check_at": 0})
        self.db.log(
            "info", "已恢复自动检查",
            project_id=project_id, project_name=project["display_name"],
        )
        self.manager.submit_check(project_id, manual=True)
        updated = self.db.get_project(project_id)
        assert updated is not None
        return JsonResponse({"project": self.serialize_project(updated)})

    def project_releases(self, request: Request, project_id: int) -> JsonResponse:
        self._get_project_or_404(project_id)
        limit = parse_int(
            request.query_one("limit", "100"), default=100, minimum=1,
            maximum=500, label="limit",
        )
        offset = parse_int(
            request.query_one("offset", "0"), default=0, minimum=0,
            maximum=1_000_000, label="offset",
        )
        statuses = self._status_filter(request)
        search = (request.query_one("search") or "").strip() or None
        rows = self.db.list_releases(
            project_id=project_id, statuses=statuses, search=search,
            limit=limit, offset=offset,
        )
        total = self.db.count_releases(
            project_id=project_id, statuses=statuses, search=search
        )
        return JsonResponse(
            {
                "items": [self.serialize_release(row) for row in rows],
                "total": total,
            }
        )

    def project_current_archive(self, request: Request, project_id: int) -> FileResponse:
        self._get_project_or_404(project_id)
        current = self.db.current_release(project_id)
        if not current:
            raise ApiError(404, "该项目还没有当前版本")
        release = self.db.get_release_with_project(int(current["id"]))
        if not release:
            raise ApiError(404, "当前版本不存在")
        return self._file_for_release(release)

    def _status_filter(self, request: Request) -> list[str] | None:
        raw = (request.query_one("status") or "").strip()
        if not raw or raw == "all":
            return None
        allowed = {
            "available", "ignored", "downloading", "done", "empty", "failed",
            "cancelled",
        }
        statuses = [item.strip() for item in raw.split(",") if item.strip()]
        invalid = [item for item in statuses if item not in allowed]
        if invalid:
            raise ApiError(400, f"无效的版本状态: {', '.join(invalid)}")
        return statuses or None

    # ------------------------------------------------------------------ releases
    def active_state(self, request: Request) -> JsonResponse:
        """Small polling payload for live progress / speed updates."""
        states = self.manager.active_states()
        releases = []
        for item in states:
            if not item.get("release_id"):
                continue
            releases.append(
                {
                    "id": int(item["release_id"]),
                    "project_id": int(item["project_id"]),
                    "state": item.get("state") or "",
                    "progress": int(item.get("progress") or 0),
                    "text": item.get("text") or "",
                    "speed": int(item.get("speed") or 0),
                    "downloaded": int(item.get("downloaded") or 0),
                    "total": int(item.get("total") or 0),
                    "paused": bool(item.get("paused")),
                    "cancelling": bool(item.get("cancelling")),
                }
            )
        return JsonResponse({"projects": states, "releases": releases})

    def versions_overview(self, request: Request) -> JsonResponse:
        """Projects with their most recent releases, for the two-column view."""
        limit = parse_int(
            request.query_one("limit", "10"), default=10, minimum=1,
            maximum=10, label="limit",
        )
        items: list[dict[str, Any]] = []
        for project in self.db.list_projects():
            releases = self.db.list_releases(
                project_id=int(project["id"]), limit=limit
            )
            items.append(
                {
                    "project": self.serialize_project(project),
                    "releases": [
                        self.serialize_release(release) for release in releases
                    ],
                    "total_releases": self.db.count_releases(
                        project_id=int(project["id"])
                    ),
                }
            )
        return JsonResponse(
            {"items": items, "total_projects": len(items), "limit": limit}
        )

    def releases_list(self, request: Request) -> JsonResponse:
        project_id = request.query_one("project_id")
        pid = None
        if project_id:
            pid = parse_int(project_id, default=0, minimum=1, label="project_id")
        limit = parse_int(
            request.query_one("limit", "100"), default=100, minimum=1,
            maximum=500, label="limit",
        )
        offset = parse_int(
            request.query_one("offset", "0"), default=0, minimum=0,
            maximum=1_000_000, label="offset",
        )
        statuses = self._status_filter(request)
        search = (request.query_one("search") or "").strip() or None
        rows = self.db.list_releases(
            project_id=pid, statuses=statuses, search=search,
            limit=limit, offset=offset,
        )
        total = self.db.count_releases(
            project_id=pid, statuses=statuses, search=search
        )
        return JsonResponse(
            {
                "items": [self.serialize_release(row) for row in rows],
                "total": total,
            }
        )

    def release_get(self, request: Request, release_id: int) -> JsonResponse:
        release = self.db.get_release_with_project(release_id)
        if not release:
            raise ApiError(404, "版本不存在")
        return JsonResponse({"release": self.serialize_release(release, detail=True)})

    def release_download(self, request: Request, release_id: int) -> JsonResponse:
        release = self.db.get_release_with_project(release_id)
        if not release:
            raise ApiError(404, "版本不存在")
        if release["status"] == "downloading":
            raise ApiError(409, "该版本正在下载")
        if not self.manager.submit_download(release_id, pin=True):
            raise ApiError(409, "项目正在检查或下载，请稍后")
        return JsonResponse({"ok": True, "queued": True, "pinned": True}, status=202)

    def release_download_pause(self, request: Request, release_id: int) -> JsonResponse:
        if not self.db.get_release(release_id):
            raise ApiError(404, "版本不存在")
        if not self.manager.pause_download(release_id):
            raise ApiError(409, "当前没有可暂停的下载任务")
        return JsonResponse({"ok": True, "paused": True})

    def release_download_resume(self, request: Request, release_id: int) -> JsonResponse:
        if not self.db.get_release(release_id):
            raise ApiError(404, "版本不存在")
        if not self.manager.resume_download(release_id):
            raise ApiError(409, "当前没有可继续的下载任务")
        return JsonResponse({"ok": True, "paused": False})

    def release_download_cancel(self, request: Request, release_id: int) -> JsonResponse:
        if not self.db.get_release(release_id):
            raise ApiError(404, "版本不存在")
        if not self.manager.cancel_download(release_id):
            raise ApiError(409, "当前没有可取消的下载任务")
        return JsonResponse({"ok": True, "cancelling": True}, status=202)

    def release_pin(self, request: Request, release_id: int) -> JsonResponse:
        release = self.db.get_release_with_project(release_id)
        if not release:
            raise ApiError(404, "版本不存在")
        body = request.json()
        pinned = parse_bool(body.get("pinned"), not bool(release.get("pinned")))
        self.db.update_release(release_id, {"pinned": 1 if pinned else 0})
        self.db.log(
            "info",
            f"{'已固定' if pinned else '已取消固定'}版本 {release['tag']}",
            project_id=int(release["project_id"]),
            project_name=release["project_name"],
        )
        updated = self.db.get_release_with_project(release_id)
        assert updated is not None
        return JsonResponse({"release": self.serialize_release(updated)})

    def release_activate(self, request: Request, release_id: int) -> JsonResponse:
        release = self.manager.activate_release(release_id)
        return JsonResponse({"release": self.serialize_release(release)})

    def release_delete(self, request: Request, release_id: int) -> JsonResponse:
        self.manager.delete_release(release_id)
        return JsonResponse({"ok": True})

    def _file_for_release(self, release: dict[str, Any]) -> FileResponse:
        path = self.manager.resolve_archive(release)
        if not path:
            raise ApiError(404, "该版本没有可下载的归档")
        fmt = release.get("archive_format") or "zip"
        project_name = release.get("repo") or "release"
        filename = sanitize_filename(
            f"{project_name}-{release['tag']}{archive_extension(fmt)}",
            fallback=f"release-{release['id']}{archive_extension(fmt)}",
        )
        return FileResponse(path, filename, archive_mime(fmt))

    def release_archive(self, request: Request, release_id: int) -> FileResponse:
        release = self.db.get_release_with_project(release_id)
        if not release:
            raise ApiError(404, "版本不存在")
        return self._file_for_release(release)

    # ------------------------------------------------------------------ settings
    def _masked_settings(self, settings: dict[str, str]) -> dict[str, Any]:
        token = settings.get("github_token") or ""
        proxy_password = settings.get("proxy_password") or ""
        return {
            "username": settings.get("username") or "admin",
            "proxy_enabled": parse_bool(settings.get("proxy_enabled"), False),
            "proxy_url": settings.get("proxy_url") or "",
            "proxy_username": settings.get("proxy_username") or "",
            "proxy_password_set": bool(proxy_password),
            "proxy_password_hint": mask_secret(proxy_password),
            "github_token_set": bool(token),
            "github_token_hint": mask_secret(token),
            "default_check_interval": int(settings.get("default_check_interval") or 3600),
            "default_keep_versions": int(settings.get("default_keep_versions") or 5),
            "default_archive_format": settings.get("default_archive_format") or "zip",
            "default_auto_download": parse_bool(
                settings.get("default_auto_download"), True
            ),
            "default_include_prerelease": parse_bool(
                settings.get("default_include_prerelease"), False
            ),
            "compression_level": int(settings.get("compression_level") or 6),
            "request_timeout": int(settings.get("request_timeout") or 60),
            "max_parallel_downloads": int(
                settings.get("max_parallel_downloads") or 2
            ),
            "log_limit": int(settings.get("log_limit") or 500),
            "auth_disabled": parse_bool(settings.get("auth_disabled"), False),
            "password_is_default": parse_bool(
                settings.get("password_is_default"), True
            ),
        }

    def settings_get(self, request: Request) -> JsonResponse:
        return JsonResponse({"settings": self._masked_settings(self.db.get_settings())})

    def settings_update(self, request: Request) -> JsonResponse:
        body = request.json()
        current = self.db.get_settings()
        updates: dict[str, str] = {}

        if "username" in body:
            username = str(body.get("username") or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", username):
                raise ApiError(400, "用户名只能包含字母、数字、点、下划线和中划线，长度 1-64")
            updates["username"] = username

        proxy_fields_present = any(
            key in body for key in ("proxy_enabled", "proxy_url", "proxy_username")
        ) or bool(body.get("proxy_password")) or bool(body.get("clear_proxy_password"))

        if "proxy_enabled" in body:
            updates["proxy_enabled"] = "1" if parse_bool(body.get("proxy_enabled")) else "0"
        if "proxy_url" in body:
            updates["proxy_url"] = str(body.get("proxy_url") or "").strip()[:500]
        if "proxy_username" in body:
            updates["proxy_username"] = str(body.get("proxy_username") or "").strip()[:200]
        if body.get("proxy_password"):
            updates["proxy_password"] = str(body.get("proxy_password"))[:500]
        if body.get("clear_proxy_password"):
            updates["proxy_password"] = ""

        if "github_token" in body and str(body.get("github_token") or "").strip():
            updates["github_token"] = str(body.get("github_token")).strip()[:500]
        if body.get("clear_github_token"):
            updates["github_token"] = ""

        numeric = {
            "default_check_interval": (3600, 60, 604800, "默认检查间隔"),
            "default_keep_versions": (5, 0, 100, "默认保留版本数"),
            "compression_level": (6, 0, 9, "压缩等级"),
            "request_timeout": (60, 10, 600, "请求超时"),
            "max_parallel_downloads": (2, 1, 4, "最大并发下载"),
            "log_limit": (500, 100, 5000, "日志保留条数"),
        }
        for key, (default, minimum, maximum, label) in numeric.items():
            if key in body:
                updates[key] = str(
                    parse_int(
                        body.get(key), default=default, minimum=minimum,
                        maximum=maximum, label=label,
                    )
                )
        if "default_include_prerelease" in body:
            updates["default_include_prerelease"] = (
                "1" if parse_bool(body.get("default_include_prerelease")) else "0"
            )
        if "default_auto_download" in body:
            updates["default_auto_download"] = (
                "1" if parse_bool(body.get("default_auto_download")) else "0"
            )
        if "default_archive_format" in body:
            fmt = str(body.get("default_archive_format") or "zip")
            if fmt not in ARCHIVE_FORMATS:
                raise ApiError(400, "压缩格式仅支持 zip 或 tar.gz")
            updates["default_archive_format"] = fmt

        if "auth_disabled" in body:
            desired = parse_bool(body.get("auth_disabled"))
            if desired and not parse_bool(current.get("auth_disabled")):
                if not parse_bool(body.get("confirm_insecure")):
                    raise ApiError(
                        400, "关闭访问控制需要二次确认（confirm_insecure）",
                        code="confirm_required",
                    )
            updates["auth_disabled"] = "1" if desired else "0"

        if proxy_fields_present:
            candidate = dict(current)
            candidate.update(updates)
            if parse_bool(candidate.get("proxy_enabled")):
                try:
                    parse_proxy(candidate)
                except TransportError as exc:
                    raise ApiError(400, str(exc)) from exc
            elif str(candidate.get("proxy_url") or "").strip():
                # Validate a configured-but-disabled address too, so errors are
                # caught before the user enables it.
                test = dict(candidate)
                test["proxy_enabled"] = "1"
                try:
                    parse_proxy(test)
                except TransportError as exc:
                    raise ApiError(400, str(exc)) from exc

        if not updates:
            raise ApiError(400, "没有需要保存的设置")
        self.db.update_settings(updates)
        self.db.log("info", "系统设置已更新")
        return JsonResponse(
            {"ok": True, "settings": self._masked_settings(self.db.get_settings())}
        )

    def settings_test(self, request: Request) -> JsonResponse:
        body = request.json()
        current = self.db.get_settings()
        candidate = dict(current)
        if "proxy_enabled" in body:
            candidate["proxy_enabled"] = (
                "1" if parse_bool(body.get("proxy_enabled")) else "0"
            )
        if "proxy_url" in body:
            candidate["proxy_url"] = str(body.get("proxy_url") or "").strip()
        if "proxy_username" in body:
            candidate["proxy_username"] = str(body.get("proxy_username") or "")
        if body.get("proxy_password"):
            candidate["proxy_password"] = str(body.get("proxy_password"))
        if body.get("clear_proxy_password"):
            candidate["proxy_password"] = ""
        if body.get("github_token"):
            candidate["github_token"] = str(body.get("github_token")).strip()
        if body.get("clear_github_token"):
            candidate["github_token"] = ""
        candidate["request_timeout"] = "20"
        started = time.perf_counter()
        try:
            client = GitHubClient(candidate)
            result = client.rate_limit()
            elapsed = int((time.perf_counter() - started) * 1000)
            rate = result.get("rate") or {}
            remaining = rate.get("remaining")
            message = "连接成功"
            if remaining is not None:
                message += f"，API 剩余 {remaining}/{rate.get('limit')} 次"
            return JsonResponse(
                {
                    "ok": True,
                    "message": message,
                    "latency_ms": elapsed,
                    "rate": rate,
                    "proxy": result.get("proxy"),
                    "authenticated": result.get("authenticated"),
                }
            )
        except (TransportError, GitHubError) as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            return JsonResponse(
                {"ok": False, "message": str(exc), "latency_ms": elapsed}
            )
        except Exception as exc:
            LOGGER.exception("Settings connection test failed")
            elapsed = int((time.perf_counter() - started) * 1000)
            return JsonResponse(
                {"ok": False, "message": f"测试失败：{exc}", "latency_ms": elapsed}
            )

    # ---------------------------------------------------------------------- logs
    def logs_list(self, request: Request) -> JsonResponse:
        limit = parse_int(
            request.query_one("limit", "100"), default=100, minimum=1,
            maximum=500, label="limit",
        )
        level = (request.query_one("level") or "").strip() or None
        if level and level not in {"info", "success", "warning", "error", "debug"}:
            raise ApiError(400, "无效的日志级别")
        project_id = request.query_one("project_id")
        pid = (
            parse_int(project_id, default=0, minimum=1, label="project_id")
            if project_id else None
        )
        before = request.query_one("before_id")
        before_id = (
            parse_int(before, default=0, minimum=1, label="before_id")
            if before else None
        )
        logs = self.db.list_logs(
            limit=limit, level=level, project_id=pid, before_id=before_id
        )
        return JsonResponse({"items": logs, "total": len(logs)})

    def logs_clear(self, request: Request) -> JsonResponse:
        self.db.clear_logs()
        self.db.log("info", "操作日志已清空")
        return JsonResponse({"ok": True})

    # -------------------------------------------------------------------- system
    def _disk_info(self) -> dict[str, Any]:
        try:
            usage = shutil.disk_usage(self.data_dir)
            stats = self.db.stats()
            return {
                "total": usage.total,
                "used": usage.used,
                "free": usage.free,
                "data_bytes": int(stats.get("storage_bytes", 0)),
            }
        except OSError:
            return {"total": 0, "used": 0, "free": 0, "data_bytes": 0}

    def _system_payload(self) -> dict[str, Any]:
        return {
            "app": APP_NAME,
            "version": VERSION,
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "uptime": int(time.time() - self.started_at),
            "data_dir": str(self.data_dir),
            "scheduler": self.manager.snapshot(),
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }

    def system_info(self, request: Request) -> JsonResponse:
        settings = self.db.get_settings()
        return JsonResponse(
            {
                "system": self._system_payload(),
                "disk": self._disk_info(),
                "stats": self.db.stats(),
                "settings": {
                    "auth_disabled": parse_bool(settings.get("auth_disabled")),
                    "proxy_enabled": parse_bool(settings.get("proxy_enabled")),
                    "proxy_url": settings.get("proxy_url") or "",
                },
            }
        )

    def health(self, request: Request) -> JsonResponse:
        try:
            self.db.query_one("SELECT 1 AS ok")
        except sqlite3.Error as exc:
            return JsonResponse(
                {"status": "error", "message": str(exc)}, status=503
            )
        return JsonResponse(
            {
                "status": "ok",
                "version": VERSION,
                "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
        )


def create_app(config: Config | None = None, **kwargs: Any) -> ReleaseHubApp:
    if config is None:
        config = Config.from_env()
    for key, value in kwargs.items():
        if not hasattr(config, key):
            raise TypeError(f"Unknown config field: {key}")
        setattr(config, key, value)
    return ReleaseHubApp(config)
