"""GitHub REST API client built on the stdlib transport."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .transport import HttpClient, TransportError, parse_proxy
from .version import USER_AGENT, VERSION

API_BASE = "https://api.github.com"
ProgressCallback = Callable[[int], None]


class GitHubError(Exception):
    def __init__(self, message: str, *, status: int = 0, rate: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.rate = rate or {}


class GitHubClient:
    def __init__(self, settings: dict[str, Any], *, project_token: str = ""):
        self.settings = settings
        self.token = (project_token or settings.get("github_token") or "").strip()
        self.proxy = parse_proxy(settings)
        try:
            self.timeout = float(settings.get("request_timeout") or 60)
        except (TypeError, ValueError):
            self.timeout = 60.0
        self.timeout = max(10.0, min(600.0, self.timeout))
        self.http = HttpClient(
            proxy=self.proxy,
            timeout=self.timeout,
            user_agent=USER_AGENT,
        )
        self.rate: dict[str, Any] = {}
        self.proxy_description = self.proxy.label if self.proxy else "直连"

    # ----------------------------------------------------------------- headers
    def _headers(self, accept: str = "application/vnd.github+json") -> dict[str, str]:
        headers = {
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": USER_AGENT,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _update_rate(self, headers: dict[str, str]) -> None:
        limit = headers.get("x-ratelimit-limit")
        remaining = headers.get("x-ratelimit-remaining")
        reset = headers.get("x-ratelimit-reset")
        if limit or remaining:
            try:
                self.rate = {
                    "limit": int(limit) if limit is not None else None,
                    "remaining": int(remaining) if remaining is not None else None,
                    "reset": int(reset) if reset is not None else None,
                }
            except ValueError:
                pass

    def _api_json(
        self, path: str, *, etag: str | None = None, timeout: float | None = None
    ) -> tuple[dict[str, Any], str, bool]:
        headers = self._headers()
        if etag:
            headers["If-None-Match"] = etag
        url = API_BASE + path
        try:
            with self.http.request("GET", url, headers=headers) as response:
                self._update_rate(response.headers)
                if response.status == 304:
                    return {}, response.header("etag") or (etag or ""), True
                if response.status < 200 or response.status >= 300:
                    self._raise(response)
                raw = response.read(32 * 1024 * 1024)
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise GitHubError(f"GitHub 返回了无效的 JSON 响应: {exc}") from exc
                return data, response.header("etag"), False
        except TransportError as exc:
            raise GitHubError(str(exc)) from exc

    def _raise(self, response: Any) -> None:
        status = response.status
        message = ""
        try:
            body = response.read(1024 * 1024)
            payload = json.loads(body.decode("utf-8"))
            message = str(payload.get("message") or "")
        except Exception:
            pass

        rate = dict(self.rate or {})
        remaining = rate.get("remaining")
        reset = rate.get("reset")
        reset_hint = ""
        if reset:
            try:
                reset_hint = time.strftime("%H:%M", time.localtime(int(reset)))
            except (ValueError, OSError):
                reset_hint = ""
        if status == 401:
            raise GitHubError("GitHub Token 无效或已过期，请检查 Token", status=401, rate=rate)
        if status == 403:
            if remaining == 0:
                suffix = f"，将于 {reset_hint} 重置" if reset_hint else ""
                raise GitHubError(
                    f"GitHub API 速率限制已用尽{suffix}。请配置 Token 或增大检查间隔",
                    status=403, rate=rate,
                )
            raise GitHubError(
                f"GitHub 拒绝访问（403）{('：' + message) if message else ''}。"
                "请检查 Token 权限",
                status=403, rate=rate,
            )
        if status == 404:
            raise GitHubError(
                "仓库或 Release 不存在，或 Token 没有访问权限", status=404, rate=rate
            )
        if status in (429, 503):
            raise GitHubError(
                f"GitHub 暂时不可用（HTTP {status}），请稍后重试", status=status, rate=rate
            )
        detail = f"：{message}" if message else ""
        raise GitHubError(f"GitHub API 请求失败（HTTP {status}）{detail}", status=status, rate=rate)

    # -------------------------------------------------------------------- API
    def list_releases(
        self, owner: str, repo: str, *, etag: str | None = None
    ) -> dict[str, Any]:
        data, new_etag, not_modified = self._api_json(
            f"/repos/{owner}/{repo}/releases?per_page=30&page=1", etag=etag
        )
        if not_modified:
            return {
                "releases": [], "etag": new_etag, "not_modified": True,
                "rate": dict(self.rate or {}),
            }
        if not isinstance(data, list):
            raise GitHubError("GitHub Releases 响应格式异常")
        return {
            "releases": data,
            "etag": new_etag or "",
            "not_modified": False,
            "rate": dict(self.rate or {}),
        }

    def list_all_assets(
        self, owner: str, repo: str, release_id: int, initial: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Release list objects cap their asset array; paginate when needed."""
        if len(initial) < 30:
            return initial
        merged: dict[Any, dict[str, Any]] = {}
        for asset in initial:
            merged[asset.get("id") or asset.get("name")] = asset
        for page in range(1, 6):
            data, _, _ = self._api_json(
                f"/repos/{owner}/{repo}/releases/{release_id}/assets"
                f"?per_page=100&page={page}"
            )
            if not isinstance(data, list) or not data:
                break
            for asset in data:
                merged[asset.get("id") or asset.get("name")] = asset
            if len(data) < 100:
                break
        return list(merged.values())

    def rate_limit(self) -> dict[str, Any]:
        data, _, _ = self._api_json("/rate_limit")
        core = data.get("core") if isinstance(data, dict) else None
        if isinstance(core, dict):
            self.rate = {
                "limit": core.get("limit"),
                "remaining": core.get("remaining"),
                "reset": core.get("reset"),
            }
        return {
            "rate": dict(self.rate or {}),
            "resources": data.get("resources", {}) if isinstance(data, dict) else {},
            "proxy": self.proxy_description,
            "authenticated": bool(self.token),
        }

    # --------------------------------------------------------------- download
    def download_asset(
        self,
        asset: dict[str, Any],
        destination: Path,
        progress: ProgressCallback | None = None,
    ) -> None:
        url = str(asset.get("url") or asset.get("browser_download_url") or "")
        if not url:
            raise GitHubError(f"资源 {asset.get('name', '')} 缺少下载地址")
        expected_size = int(asset.get("size") or 0)
        destination.parent.mkdir(parents=True, exist_ok=True)
        part = destination.with_name(destination.name + ".part")

        headers = self._headers(str(asset.get("accept") or "application/octet-stream"))
        if (urlsplit(url).hostname or "").lower() != "api.github.com":
            headers.pop("Authorization", None)

        last_error: Exception | None = None
        for attempt in range(1, 4):
            offset = part.stat().st_size if part.exists() else 0
            if expected_size and offset >= expected_size:
                os.replace(part, destination)
                return
            request_headers = dict(headers)
            if offset:
                request_headers["Range"] = f"bytes={offset}-"
            try:
                with self.http.request("GET", url, headers=request_headers) as response:
                    self._update_rate(response.headers)
                    if response.status == 416:
                        part.unlink(missing_ok=True)
                        continue
                    if response.status not in (200, 206):
                        self._raise(response)
                    append = response.status == 206 and offset > 0
                    mode = "ab" if append else "wb"
                    if not append:
                        offset = 0
                    with open(part, mode) as handle:
                        for chunk in response.iter_bytes():
                            handle.write(chunk)
                            offset += len(chunk)
                            if progress:
                                progress(len(chunk))
                    actual = part.stat().st_size
                    if expected_size and actual != expected_size:
                        if actual > expected_size:
                            part.unlink(missing_ok=True)
                        raise GitHubError(
                            f"资源 {asset.get('name', '')} 大小不匹配"
                            f"（期望 {expected_size}，实际 {actual}）"
                        )
                    os.replace(part, destination)
                    return
            except GitHubError as exc:
                last_error = exc
                if exc.status in (401, 403, 404):
                    break
            except TransportError as exc:
                last_error = exc
            except OSError as exc:
                last_error = exc
            if attempt < 3:
                time.sleep(1.2 * attempt)

        if isinstance(last_error, GitHubError):
            raise last_error
        raise GitHubError(
            f"下载 {asset.get('name', '')} 失败: {last_error or '未知错误'}"
        )


__all__ = ["GitHubClient", "GitHubError", "API_BASE", "VERSION"]
