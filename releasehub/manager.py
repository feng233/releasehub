"""Scheduler, release discovery, downloading and retention."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from .archive import archive_extension, build_archive
from .database import Database
from .github import GitHubClient, GitHubError
from .utils import (
    ensure_within,
    filter_assets,
    format_bytes,
    json_dumps,
    now_iso,
    sanitize_filename,
    safe_rmtree,
    safe_unlink,
    sha256_file,
    unique_name,
)

LOGGER = logging.getLogger(__name__)

ReleaseStates = (
    "available", "ignored", "downloading", "done", "empty", "failed", "cancelled"
)


class DownloadCancelled(Exception):
    """Raised from a download worker when the user cancels the task."""


class DownloadControl:
    """Pause/cancel signal shared between the HTTP API and download worker."""

    def __init__(self, project_id: int, release_id: int, project_name: str = ""):
        self.project_id = project_id
        self.release_id = release_id
        self.project_name = project_name
        self._resume = threading.Event()
        self._resume.set()
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self.paused = False

    def pause(self) -> bool:
        with self._lock:
            if self._cancel.is_set():
                return False
            self.paused = True
            self._resume.clear()
            return True

    def resume(self) -> bool:
        with self._lock:
            if self._cancel.is_set():
                return False
            self.paused = False
            self._resume.set()
            return True

    def cancel(self) -> bool:
        with self._lock:
            if self._cancel.is_set():
                return False
            self._cancel.set()
            self.paused = False
            self._resume.set()
            return True

    def wait(self) -> None:
        """Block while paused; raise once the task has been cancelled."""
        while not self._resume.wait(0.5):
            if self._cancel.is_set():
                raise DownloadCancelled()
        if self._cancel.is_set():
            raise DownloadCancelled()


class ReleaseManager:
    def __init__(
        self,
        db: Database,
        data_dir: str | Path,
        *,
        scheduler_enabled: bool = True,
        github_factory: Callable[..., Any] | None = None,
        max_workers: int = 4,
    ):
        self.db = db
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.releases_dir = self.data_dir / "releases"
        self.tmp_dir = self.data_dir / "tmp"
        self.releases_dir.mkdir(parents=True, exist_ok=True)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self.scheduler_enabled = scheduler_enabled
        self.github_factory = github_factory or GitHubClient
        self.executor = ThreadPoolExecutor(
            max_workers=max(1, max_workers), thread_name_prefix="releasehub-worker"
        )
        self._locks: dict[int, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._states: dict[int, dict[str, Any]] = {}
        self._states_guard = threading.Lock()
        self._controls: dict[int, DownloadControl] = {}
        self._controls_guard = threading.Lock()
        self._manual_pins: dict[int, bool] = {}
        self._manual_pins_guard = threading.Lock()
        self._stop = threading.Event()
        self._scheduler_thread: threading.Thread | None = None
        self._started = False
        self.rate_limit: dict[str, Any] = {}
        self.started_at = time.time()

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        reset = self.db.reset_stuck_downloads()
        if reset:
            self.db.log("warning", f"服务重启：{reset} 个中断的下载任务已标记为失败")
        self._cleanup_temp()
        self.db.log("info", "ReleaseHub 监控服务已启动")
        if self.scheduler_enabled:
            self._scheduler_thread = threading.Thread(
                target=self._scheduler_loop, name="releasehub-scheduler", daemon=True
            )
            self._scheduler_thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._scheduler_thread
        if thread and thread.is_alive():
            thread.join(timeout=2.0)
        self.executor.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------- states
    def _get_lock(self, project_id: int) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(project_id)
            if lock is None:
                lock = threading.Lock()
                self._locks[project_id] = lock
            return lock

    def _set_state(self, project_id: int, state: str, **extra: Any) -> None:
        with self._states_guard:
            current = self._states.get(project_id, {})
            current.update({"state": state, "updated_at": time.time(), **extra})
            self._states[project_id] = current

    def get_state(self, project_id: int) -> dict[str, Any]:
        with self._states_guard:
            return dict(self._states.get(project_id, {}))

    def active_states(self) -> list[dict[str, Any]]:
        """Return a snapshot of queued/checking/downloading projects."""
        with self._states_guard:
            return [
                {**dict(state), "project_id": project_id}
                for project_id, state in self._states.items()
                if state.get("state") not in (None, "idle")
            ]

    def _get_control(self, release_id: int) -> DownloadControl | None:
        with self._controls_guard:
            return self._controls.get(release_id)

    def _register_control(self, control: DownloadControl) -> None:
        with self._controls_guard:
            self._controls[control.release_id] = control

    def _unregister_control(self, control: DownloadControl) -> None:
        with self._controls_guard:
            if self._controls.get(control.release_id) is control:
                self._controls.pop(control.release_id, None)

    def _finish_manual_pin(self, release_id: int, success: bool) -> None:
        with self._manual_pins_guard:
            auto_pinned = self._manual_pins.pop(release_id, False)
        if not auto_pinned or success:
            return
        release = self.db.get_release(release_id)
        self.db.update_release(release_id, {"pinned": 0})
        if release:
            project = self.db.get_project(int(release["project_id"]))
            self.db.log(
                "info",
                f"{release['tag']} 手动下载失败，已自动取消固定",
                project_id=int(release["project_id"]),
                project_name=project["display_name"] if project else "",
            )

    def pause_download(self, release_id: int) -> bool:
        control = self._get_control(release_id)
        release = self.db.get_release(release_id)
        if (
            not control or not release
            or int(release.get("progress") or 0) >= 94
            or not control.pause()
        ):
            return False
        progress = int(release.get("progress") or 0)
        text = "已暂停，可继续或取消"
        self.db.set_release_progress(
            release_id, progress, text, speed=0,
            downloaded=int(release.get("download_bytes") or 0),
        )
        self._set_state(
            control.project_id, "downloading", release_id=release_id,
            project_name=control.project_name, progress=progress, text=text,
            speed=0, downloaded=int(release.get("download_bytes") or 0),
            total=int(release.get("total_size") or 0), paused=True,
        )
        self.db.log(
            "info", f"{release['tag']} 下载已暂停",
            project_id=control.project_id, project_name=control.project_name,
        )
        return True

    def resume_download(self, release_id: int) -> bool:
        control = self._get_control(release_id)
        release = self.db.get_release(release_id)
        if not control or not release or not control.resume():
            return False
        progress = int(release.get("progress") or 0)
        text = "继续下载..."
        self.db.set_release_progress(release_id, progress, text, speed=0)
        self._set_state(
            control.project_id, "downloading", release_id=release_id,
            project_name=control.project_name, progress=progress, text=text,
            speed=0, downloaded=int(release.get("download_bytes") or 0),
            total=int(release.get("total_size") or 0), paused=False,
        )
        self.db.log(
            "info", f"{release['tag']} 下载已继续",
            project_id=control.project_id, project_name=control.project_name,
        )
        return True

    def cancel_download(self, release_id: int) -> bool:
        control = self._get_control(release_id)
        release = self.db.get_release(release_id)
        if (
            not control or not release
            or int(release.get("progress") or 0) >= 94
            or not control.cancel()
        ):
            return False
        progress = int(release.get("progress") or 0)
        text = "正在取消下载..."
        self.db.set_release_progress(release_id, progress, text, speed=0)
        self._set_state(
            control.project_id, "downloading", release_id=release_id,
            project_name=control.project_name, progress=progress, text=text,
            speed=0, downloaded=int(release.get("download_bytes") or 0),
            total=int(release.get("total_size") or 0), paused=False,
            cancelling=True,
        )
        self.db.log(
            "warning", f"{release['tag']} 下载取消请求已发送",
            project_id=control.project_id, project_name=control.project_name,
        )
        return True

    def is_busy(self, project_id: int) -> bool:
        lock = self._get_lock(project_id)
        return lock.locked()

    def active_downloads(self) -> int:
        with self._states_guard:
            return sum(
                1 for state in self._states.values()
                if state.get("state") in ("downloading", "queued")
            )

    # ------------------------------------------------------------------ checks
    def submit_check(self, project_id: int, manual: bool = False) -> bool:
        project = self.db.get_project(project_id)
        if not project:
            return False
        lock = self._get_lock(project_id)
        if not lock.acquire(blocking=False):
            return False
        self._set_state(project_id, "queued", manual=manual, progress=0)
        try:
            interval = max(60, int(project.get("check_interval") or 3600))
            self.db.update_project(
                project_id, {"next_check_at": time.time() + interval}
            )
            self.executor.submit(self._run_check, project_id, manual)
            return True
        except Exception:
            lock.release()
            self._set_state(project_id, "idle")
            raise

    def _run_check(self, project_id: int, manual: bool) -> None:
        try:
            self.check_project(project_id, manual=manual)
        except Exception as exc:  # defensive: a worker must never die silently
            LOGGER.exception("Unhandled error while checking project %s", project_id)
            project = self.db.get_project(project_id)
            name = project["display_name"] if project else ""
            self.db.log(
                "error", f"检查任务异常：{exc}", project_id=project_id,
                project_name=name,
            )
            if project:
                self.db.update_project(
                    project_id,
                    {
                        "last_error": f"内部错误: {exc}",
                        "next_check_at": time.time()
                        + max(60, int(project.get("check_interval") or 3600)),
                    },
                )
        finally:
            self._set_state(project_id, "idle")
            try:
                self._get_lock(project_id).release()
            except RuntimeError:
                pass

    def check_project(self, project_id: int, manual: bool = False) -> None:
        """Synchronously check one project. Caller must already hold its lock."""
        project = self.db.get_project(project_id)
        if not project:
            return
        name = project["display_name"]
        settings = self.db.get_settings()
        interval = max(60, int(project.get("check_interval") or 3600))
        self._set_state(project_id, "checking", manual=manual, progress=0)
        if manual:
            self.db.log(
                "info", "手动检查已开始", project_id=project_id, project_name=name
            )
        try:
            client = self.github_factory(
                settings, project_token=project.get("token") or ""
            )
            result = client.list_releases(
                project["owner"], project["repo"], etag=project.get("etag") or None
            )
            self.rate_limit = result.get("rate") or {}
            self._log_rate_hint(name, project_id)
            if result.get("not_modified"):
                next_at = time.time() + interval
                self.db.update_project(
                    project_id,
                    {
                        "last_checked_at": now_iso(),
                        "next_check_at": next_at,
                        "last_error": "",
                    },
                )
                if manual:
                    self.db.log(
                        "info", "检查完成：GitHub 返回 304，没有变化",
                        project_id=project_id, project_name=name,
                    )
                return

            releases = result.get("releases") or []
            eligible: list[dict[str, Any]] = []
            for release in releases:
                if not isinstance(release, dict) or release.get("draft"):
                    continue
                if release.get("prerelease") and not project["include_prerelease"]:
                    continue
                if not release.get("tag_name"):
                    continue
                eligible.append(release)

            if not eligible:
                self.db.update_project(
                    project_id,
                    {
                        "initialized": 1,
                        "etag": result.get("etag") or project.get("etag") or "",
                        "last_checked_at": now_iso(),
                        "next_check_at": time.time() + interval,
                        "last_error": "",
                        "latest_tag": "",
                    },
                )
                self.db.log(
                    "warning", "仓库没有符合条件的 Release（可能需要 Token 或尚未发布）",
                    project_id=project_id, project_name=name,
                )
                return

            latest_id = eligible[0].get("id")
            new_count = 0
            updated_count = 0
            auto_download = bool(project.get("auto_download"))
            # 本次检查中需要自动下载的版本 id。只有本次新发现的最新版本，
            # 以及资源文件发生变化的已下载版本，才会加入。
            download_queue: list[int] = []

            for release in eligible:
                try:
                    assets = self._collect_assets(client, project, release)
                except GitHubError as exc:
                    self.db.log(
                        "warning",
                        f"读取 {release.get('tag_name')} 的资源列表失败：{exc.message}",
                        project_id=project_id, project_name=name,
                    )
                    assets = self._normalize_assets(release.get("assets") or [])
                fingerprint = self._asset_fingerprint(assets)
                existing = self.db.find_release(project_id, int(release["id"]))
                if existing is None:
                    # 只把“当前最新版本”标记为待自动下载；其余新发现的历史版本
                    # 直接标记为 ignored，避免一次检查触发大量历史版本下载。
                    status = (
                        "available"
                        if release.get("id") == latest_id
                        else "ignored"
                    )
                    created = self.db.create_release(
                        project_id,
                        {
                            "github_release_id": release["id"],
                            "tag": release["tag_name"],
                            "name": release.get("name") or release["tag_name"],
                            "body": release.get("body") or "",
                            "html_url": release.get("html_url") or "",
                            "prerelease": bool(release.get("prerelease")),
                            "published_at": release.get("published_at")
                            or release.get("created_at"),
                            "assets_json": json_dumps(assets),
                            "asset_fingerprint": fingerprint,
                            "status": status,
                            "progress_text": "已发现，等待下载"
                            if status == "available" else "历史版本，未自动下载",
                        },
                    )
                    if status == "available" and auto_download:
                        download_queue.append(int(created["id"]))
                    new_count += 1
                else:
                    changed = bool(
                        existing.get("downloaded_fingerprint")
                        and existing.get("asset_fingerprint")
                        and existing["asset_fingerprint"] != fingerprint
                    )
                    fields: dict[str, Any] = {
                        "tag": release["tag_name"],
                        "name": release.get("name") or release["tag_name"],
                        "body": release.get("body") or "",
                        "html_url": release.get("html_url") or "",
                        "prerelease": int(bool(release.get("prerelease"))),
                        "published_at": release.get("published_at")
                        or release.get("created_at"),
                        "assets_json": json_dumps(assets),
                        "asset_fingerprint": fingerprint,
                    }
                    if changed and existing["status"] in ("done", "empty"):
                        updated_count += 1
                        if auto_download:
                            fields.update(
                                status="available",
                                progress=0,
                                progress_text="检测到资源文件更新，等待重新下载",
                            )
                            download_queue.append(int(existing["id"]))
                        self.db.log(
                            "warning",
                            f"{release['tag_name']} 的资源文件发生变化"
                            + ("，将自动重新下载" if auto_download else "，请手动重新下载"),
                            project_id=project_id, project_name=name,
                        )
                    self.db.update_release(existing["id"], fields)

            self.db.update_project(
                project_id,
                {
                    "initialized": 1,
                    "latest_tag": eligible[0]["tag_name"],
                    "etag": result.get("etag") or project.get("etag") or "",
                },
            )

            if auto_download and not download_queue:
                # 本次没有新发现或更新的版本：如果“最新版本”本身还处于待下载
                # 状态，就补偿下载它，保证最新版最终会被下载。每轮最多 1 个，
                # 不会批量拉取历史版本。
                latest = self.db.find_release(project_id, int(latest_id))
                if latest and latest.get("status") == "available":
                    download_queue.append(int(latest["id"]))

            target_count = 0
            # 只下载本次检查产生的任务，不再扫描历史遗留的 available 记录，
            # 避免积压的旧版本在后续检查中被逐个自动下载。
            for release_id in download_queue:
                target_count += 1
                release = self.db.get_release(release_id)
                if not release:
                    continue
                try:
                    self._download_release(project_id, release_id, client, settings)
                except DownloadCancelled:
                    self.db.log(
                        "info", f"{release['tag']} 下载已取消",
                        project_id=project_id, project_name=name,
                    )
                except Exception as exc:
                    LOGGER.warning(
                        "Download failed for release %s: %s", release["id"], exc
                    )
                    self.db.log(
                        "error",
                        f"下载 {release['tag']} 失败：{exc}",
                        project_id=project_id, project_name=name,
                    )

            try:
                self.prune(project_id)
            except Exception:
                LOGGER.warning("Retention cleanup failed for project %s", project_id)
            self._ensure_current_if_missing(project_id)
            self.db.update_project(
                project_id,
                {
                    "last_checked_at": now_iso(),
                    "next_check_at": time.time() + interval,
                    "last_error": "",
                },
            )
            summary = f"检查完成：发现 {new_count} 个新版本"
            if updated_count:
                summary += f"，{updated_count} 个资源有更新"
            if target_count:
                summary += f"，已处理 {target_count} 个下载任务"
            elif not auto_download:
                summary += "，自动下载已关闭"
            self.db.log(
                "success", summary, project_id=project_id, project_name=name
            )
        except GitHubError as exc:
            self.db.update_project(
                project_id,
                {
                    "last_error": exc.message,
                    "last_checked_at": now_iso(),
                    "next_check_at": time.time() + interval,
                },
            )
            self.db.log(
                "error", f"检查失败：{exc.message}",
                project_id=project_id, project_name=name,
            )
        except Exception as exc:
            LOGGER.warning("Check failed for project %s: %s", project_id, exc)
            self.db.update_project(
                project_id,
                {
                    "last_error": f"检查异常：{exc}",
                    "last_checked_at": now_iso(),
                    "next_check_at": time.time() + interval,
                },
            )
            self.db.log(
                "error", f"检查异常：{exc}", project_id=project_id, project_name=name
            )
        finally:
            self._set_state(project_id, "idle")

    def _log_rate_hint(self, name: str, project_id: int) -> None:
        remaining = self.rate_limit.get("remaining")
        try:
            remaining_int = int(remaining) if remaining is not None else None
        except (TypeError, ValueError):
            remaining_int = None
        if remaining_int is not None and remaining_int <= 5:
            self.db.log(
                "warning",
                f"GitHub API 剩余额度仅 {remaining_int} 次，请配置 Token 或增大检查间隔",
                project_id=project_id, project_name=name,
            )

    def _collect_assets(
        self, client: Any, project: dict[str, Any], release: dict[str, Any]
    ) -> list[dict[str, Any]]:
        raw_assets = release.get("assets") or []
        if len(raw_assets) >= 30 and hasattr(client, "list_all_assets"):
            raw_assets = client.list_all_assets(
                project["owner"], project["repo"], int(release["id"]), raw_assets
            )
        return self._normalize_assets(raw_assets)

    @staticmethod
    def _normalize_assets(assets: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").strip()
            if not name:
                continue
            result.append(
                {
                    "id": asset.get("id"),
                    "name": name,
                    "size": int(asset.get("size") or 0),
                    "content_type": asset.get("content_type") or "",
                    "url": asset.get("url") or "",
                    "browser_download_url": asset.get("browser_download_url") or "",
                    "updated_at": asset.get("updated_at") or "",
                }
            )
        result.sort(key=lambda item: str(item.get("name", "")).lower())
        return result

    @staticmethod
    def _asset_fingerprint(assets: list[dict[str, Any]]) -> str:
        signature = [
            [asset.get("id"), asset.get("name"), asset.get("size"), asset.get("updated_at")]
            for asset in assets
        ]
        return hashlib.sha256(json_dumps(signature).encode("utf-8")).hexdigest()

    # ---------------------------------------------------------------- downloads
    def submit_download(self, release_id: int, *, pin: bool = False) -> bool:
        release = self.db.get_release(release_id)
        if not release:
            return False
        project = self.db.get_project(int(release["project_id"]))
        if not project:
            return False
        lock = self._get_lock(int(project["id"]))
        if not lock.acquire(blocking=False):
            return False
        if pin:
            auto_pinned = not bool(release.get("pinned"))
            if auto_pinned:
                with self._manual_pins_guard:
                    self._manual_pins[release_id] = True
            self.db.update_release(release_id, {"pinned": 1})
            self.db.log(
                "info", f"{release['tag']} 手动下载，已自动固定",
                project_id=int(project["id"]), project_name=project["display_name"],
            )
        self._set_state(
            int(project["id"]), "queued", release_id=release_id,
            project_name=project["display_name"], progress=0,
        )
        try:
            self.executor.submit(self._run_download, release_id)
            return True
        except Exception:
            self._finish_manual_pin(release_id, False)
            lock.release()
            self._set_state(int(project["id"]), "idle")
            raise

    def _run_download(self, release_id: int) -> None:
        release = self.db.get_release(release_id)
        if not release:
            return
        project_id = int(release["project_id"])
        success = False
        try:
            project = self.db.get_project(project_id)
            if not project:
                return
            settings = self.db.get_settings()
            client = self.github_factory(
                settings, project_token=project.get("token") or ""
            )
            self._download_release(project_id, release_id, client, settings)
            success = True
        except DownloadCancelled:
            LOGGER.info("Download cancelled for release %s", release_id)
            project = self.db.get_project(project_id)
            name = project["display_name"] if project else ""
            self.db.log(
                "info", "下载任务已取消", project_id=project_id, project_name=name
            )
        except Exception as exc:
            LOGGER.warning("Download failed for release %s: %s", release_id, exc)
            project = self.db.get_project(project_id)
            name = project["display_name"] if project else ""
            self.db.update_release(
                release_id,
                {
                    "status": "failed",
                    "error": str(exc),
                    "progress": 0,
                    "progress_text": "下载失败",
                    "download_speed": 0,
                    "download_bytes": 0,
                },
            )
            self.db.log(
                "error", f"下载任务失败：{exc}", project_id=project_id,
                project_name=name,
            )
        finally:
            self._finish_manual_pin(release_id, success)
            self._set_state(project_id, "idle")
            try:
                self._get_lock(project_id).release()
            except RuntimeError:
                pass

    def _download_release(
        self,
        project_id: int,
        release_id: int,
        client: Any,
        settings: dict[str, Any],
    ) -> None:
        """Download one release and always leave a terminal status on failure."""
        previous = self.db.get_release(release_id)
        try:
            self._download_release_inner(project_id, release_id, client, settings)
        except DownloadCancelled:
            has_old_archive = bool(previous and previous.get("archive_path"))
            self.db.update_release(
                release_id,
                {
                    "status": "done" if has_old_archive else "cancelled",
                    "progress": 100 if has_old_archive else 0,
                    "progress_text": (
                        "已取消更新，保留旧归档" if has_old_archive else "已取消"
                    ),
                    "download_speed": 0,
                    "download_bytes": 0,
                    "error": "",
                },
            )
            raise
        except Exception as exc:
            self.db.update_release(
                release_id,
                {
                    "status": "failed",
                    "error": str(exc),
                    "progress": 0,
                    "progress_text": "下载失败",
                    "download_speed": 0,
                    "download_bytes": 0,
                },
            )
            raise

    def _source_asset(
        self, project: dict[str, Any], release: dict[str, Any], fmt: str
    ) -> dict[str, Any] | None:
        owner = str(project.get("owner") or "").strip()
        repo = str(project.get("repo") or "").strip()
        tag = str(release.get("tag") or "").strip()
        if not owner or not repo or not tag:
            return None
        source_zip = fmt != "tar.gz"
        return {
            "id": f"source:{release['id']}:{fmt}",
            "name": "source-code.zip" if source_zip else "source-code.tar.gz",
            "size": 0,
            "content_type": "application/zip" if source_zip else "application/gzip",
            "url": (
                f"https://api.github.com/repos/{quote(owner)}/{quote(repo)}/"
                f"{'zipball' if source_zip else 'tarball'}/{quote(tag, safe='')}"
            ),
            "browser_download_url": (
                f"https://github.com/{owner}/{repo}/archive/refs/tags/"
                f"{quote(tag, safe='')}{'.zip' if source_zip else '.tar.gz'}"
            ),
            "accept": "application/vnd.github+json",
            "source": True,
        }

    def _download_release_inner(
        self,
        project_id: int,
        release_id: int,
        client: Any,
        settings: dict[str, Any],
    ) -> None:
        project = self.db.get_project(project_id)
        release = self.db.get_release(release_id)
        if not project or not release:
            return
        name = project["display_name"]
        self._set_state(
            project_id, "downloading", release_id=release_id,
            project_name=name, progress=0, speed=0, downloaded=0, total=0,
        )
        self.db.update_release(
            release_id,
            {
                "status": "downloading",
                "progress": 0,
                "progress_text": "准备下载...",
                "download_speed": 0,
                "download_bytes": 0,
                "error": "",
            },
        )
        self.db.log(
            "info",
            f"开始下载 {release['tag']}" + (
                f"（修订 r{int(release.get('revision') or 0) + 1}）"
                if release.get("revision") else ""
            ),
            project_id=project_id, project_name=name,
        )

        try:
            assets = json.loads(release.get("assets_json") or "[]")
        except (TypeError, json.JSONDecodeError):
            assets = []
        assets = filter_assets(
            assets, project.get("asset_include"), project.get("asset_exclude")
        )
        if not assets:
            status = "done" if release.get("archive_path") else "empty"
            self.db.update_release(
                release_id,
                {
                    "status": status,
                    "progress": 100 if status == "done" else 0,
                    "progress_text": "没有匹配的资源文件",
                    "download_speed": 0,
                    "download_bytes": 0,
                    "error": "",
                },
            )
            self.db.log(
                "warning",
                f"{release['tag']} 没有匹配资源过滤规则的附件",
                project_id=project_id, project_name=name,
            )
            return

        fmt = project.get("archive_format") or "zip"
        source_asset = self._source_asset(project, release, fmt)
        if source_asset:
            assets.insert(0, source_asset)

        total_size = sum(int(asset.get("size") or 0) for asset in assets)
        free = shutil.disk_usage(self.data_dir).free
        # The raw attachments and the new archive coexist until the archive has
        # been written successfully, so reserve roughly twice the download size.
        if total_size and total_size * 2 > free - 64 * 1024 * 1024:
            raise RuntimeError(
                f"磁盘空间不足：下载并压缩约需 {format_bytes(total_size * 2)}，"
                f"当前可用 {format_bytes(free)}。可在项目设置中排除部分附件或清理旧版本"
            )

        tmp_path = self._make_temp_dir(release_id)
        control = DownloadControl(project_id, release_id, name)
        self._register_control(control)
        used_names: set[str] = set()
        downloaded_assets: list[dict[str, Any]] = []
        downloaded_bytes = 0
        last_update = 0.0
        last_sample_time = time.monotonic()
        last_sample_bytes = 0
        speed_bps = 0.0
        asset_count = len(assets)
        compression_level = int(settings.get("compression_level") or 6)

        def progress(delta: int) -> None:
            nonlocal downloaded_bytes, last_update
            nonlocal last_sample_time, last_sample_bytes, speed_bps
            control.wait()
            downloaded_bytes += max(0, int(delta))
            now = time.monotonic()
            elapsed = now - last_sample_time
            if elapsed >= 0.45:
                instant = (downloaded_bytes - last_sample_bytes) / elapsed
                speed_bps = (
                    instant
                    if speed_bps <= 0
                    else speed_bps * 0.55 + instant * 0.45
                )
                last_sample_time = now
                last_sample_bytes = downloaded_bytes
            if now - last_update < 0.7:
                return
            last_update = now
            if total_size:
                percent = min(92, int(downloaded_bytes * 90 / total_size))
            else:
                percent = 45
            speed = max(0, int(speed_bps))
            text = f"下载中 {min(asset_count, len(downloaded_assets) + 1)}/{asset_count}"
            self.db.set_release_progress(
                release_id, percent, text, speed=speed, downloaded=downloaded_bytes
            )
            self._set_state(
                project_id, "downloading", release_id=release_id,
                project_name=name, progress=percent, text=text,
                speed=speed, downloaded=downloaded_bytes, total=total_size,
            )

        try:
            for index, asset in enumerate(assets, start=1):
                control.wait()
                filename = unique_name(str(asset.get("name") or "asset.bin"), used_names)
                destination = tmp_path / filename
                self._set_state(
                    project_id, "downloading", release_id=release_id,
                    project_name=name,
                    progress=min(92, int((index - 1) * 90 / asset_count)),
                    text=f"下载中 {index}/{asset_count}：{filename}",
                    speed=max(0, int(speed_bps)), downloaded=downloaded_bytes,
                    total=total_size,
                )
                client.download_asset(asset, destination, progress)
                size = destination.stat().st_size
                checksum = sha256_file(destination)
                downloaded_assets.append(
                    {
                        "name": filename,
                        "original_name": asset.get("name"),
                        "size": size,
                        "sha256": checksum,
                    }
                )
                self.db.set_release_progress(
                    release_id,
                    min(92, int(index * 90 / asset_count)),
                    f"已下载 {index}/{asset_count}",
                    speed=max(0, int(speed_bps)),
                    downloaded=downloaded_bytes,
                )

            control.wait()
            self.db.set_release_progress(
                release_id, 94, "正在压缩归档...", speed=0,
                downloaded=downloaded_bytes,
            )
            self._set_state(
                project_id, "downloading", release_id=release_id,
                project_name=name, progress=94, text="正在压缩归档...",
                speed=0, downloaded=downloaded_bytes, total=total_size,
            )
            ext = archive_extension(fmt)
            tag = sanitize_filename(release["tag"], fallback="release", max_length=80)
            folder = self._project_folder(project)
            version_dir = self.releases_dir / folder / f"{tag}-{release['github_release_id']}"
            version_dir.mkdir(parents=True, exist_ok=True)
            archive_name = sanitize_filename(
                f"{project['repo']}-{release['tag']}{ext}",
                fallback=f"release{ext}",
                max_length=180,
            )
            archive_path = version_dir / archive_name
            build_archive(tmp_path, archive_path, fmt, compression_level)
            archive_size = archive_path.stat().st_size
            checksum = sha256_file(archive_path)
            archive_rel = archive_path.relative_to(self.data_dir).as_posix()
            old_archive = release.get("archive_path") or ""

            revision = int(release.get("revision") or 0) + 1
            self.db.finish_release(
                release_id,
                {
                    "downloaded_fingerprint": release.get("asset_fingerprint") or "",
                    "revision": revision,
                    "status": "done",
                    "archive_format": fmt,
                    "archive_path": archive_rel,
                    "archive_size": archive_size,
                    "checksum": checksum,
                    "asset_count": len(downloaded_assets),
                    "total_size": max(total_size, downloaded_bytes),
                    "error": "",
                    "progress": 100,
                    "progress_text": "已完成",
                    "download_speed": 0,
                    "download_bytes": 0,
                    "completed_at": now_iso(),
                },
                downloaded_assets,
            )

            current = self.db.current_release(project_id)
            release_published = release.get("published_at") or ""
            current_published = (current or {}).get("published_at") or ""
            if current is None or release_published >= current_published:
                self.db.set_current_release(project_id, release_id)

            if old_archive and old_archive != archive_rel:
                try:
                    old_path = ensure_within(self.data_dir, self.data_dir / old_archive)
                    old_path.unlink(missing_ok=True)
                except (ValueError, OSError):
                    pass

            self.db.log(
                "success",
                f"{release['tag']} 已保存（{len(downloaded_assets)} 个文件，"
                f"{format_bytes(archive_size)}，{fmt}，含源码）",
                project_id=project_id, project_name=name,
            )
            try:
                self.prune(project_id)
            except Exception:
                LOGGER.warning("Retention cleanup failed for project %s", project_id)
        finally:
            self._unregister_control(control)
            safe_rmtree(tmp_path)

    # ------------------------------------------------------------------ current
    def _ensure_current_if_missing(self, project_id: int) -> None:
        project = self.db.get_project(project_id)
        if not project or project.get("current_release_id"):
            return
        releases = self.db.list_releases(
            project_id=project_id, statuses=["done"], limit=50
        )
        releases.sort(
            key=lambda item: item.get("published_at") or item.get("discovered_at") or "",
            reverse=True,
        )
        if releases:
            self.db.set_current_release(project_id, int(releases[0]["id"]))

    def activate_release(self, release_id: int) -> dict[str, Any]:
        release = self.db.get_release_with_project(release_id)
        if not release:
            raise ValueError("版本不存在")
        if release["status"] != "done":
            raise ValueError("只有已下载完成的版本才能设为当前版本")
        self.db.set_current_release(int(release["project_id"]), release_id)
        self.db.log(
            "info",
            f"已将 {release['tag']} 设为当前版本",
            project_id=int(release["project_id"]),
            project_name=release["project_name"],
        )
        return release

    # ------------------------------------------------------------------ pruning
    def prune(self, project_id: int, keep_override: int | None = None) -> int:
        project = self.db.get_project(project_id)
        if not project:
            return 0
        try:
            keep = int(
                project["keep_versions"] if keep_override is None else keep_override
            )
        except (TypeError, ValueError):
            keep = 5
        if keep <= 0:
            return 0
        rows = self.db.list_releases(
            project_id=project_id, statuses=["done", "empty"], limit=500
        )
        rows.sort(
            key=lambda item: item.get("published_at") or item.get("discovered_at") or "",
            reverse=True,
        )
        keep_ids = {int(row["id"]) for row in rows[:keep]}
        deleted = 0
        for row in rows:
            if int(row["id"]) in keep_ids:
                continue
            if row.get("pinned") or row.get("is_current"):
                continue
            if row.get("archive_path"):
                self._remove_archive_file(row["archive_path"])
            self.db.delete_release(int(row["id"]))
            deleted += 1
        if deleted:
            self.db.log(
                "info",
                f"版本保留策略已清理 {deleted} 个旧版本（保留最近 {keep} 个，固定/当前版本除外）",
                project_id=project_id, project_name=project["display_name"],
            )
        return deleted

    # ------------------------------------------------------------------- delete
    def delete_release(self, release_id: int, *, force: bool = False) -> None:
        release = self.db.get_release_with_project(release_id)
        if not release:
            raise ValueError("版本不存在")
        if release["status"] == "downloading":
            raise ValueError("该版本正在下载，无法删除")
        if release["is_current"]:
            raise ValueError("当前版本不能删除，请先将其他版本设为当前")
        if release["pinned"] and not force:
            raise ValueError("该版本已固定，请先取消固定")
        if release.get("archive_path"):
            self._remove_archive_file(release["archive_path"])
        self.db.delete_release(release_id)
        self.db.log(
            "info",
            f"已删除版本 {release['tag']}",
            project_id=int(release["project_id"]),
            project_name=release["project_name"],
        )

    def delete_project(self, project_id: int, *, delete_files: bool = True) -> None:
        project = self.db.get_project(project_id)
        if not project:
            return
        lock = self._get_lock(project_id)
        if not lock.acquire(blocking=False):
            raise ValueError("项目正在检查或下载，请稍后再删除")
        try:
            if delete_files:
                safe_rmtree(self.releases_dir / self._project_folder(project))
            self.db.delete_project(project_id)
            self.db.log(
                "warning",
                f"项目 {project['display_name']} 已删除"
                + ("，归档文件已清理" if delete_files else "，归档文件已保留"),
            )
        finally:
            lock.release()
            self._set_state(project_id, "idle")

    # ------------------------------------------------------------------- helpers
    def _cleanup_temp(self) -> None:
        try:
            children = list(self.tmp_dir.iterdir())
        except OSError:
            return
        for child in children:
            if child.is_dir():
                safe_rmtree(child)
            else:
                safe_unlink(child)

    def _remove_archive_file(self, archive_path: str) -> None:
        try:
            path = ensure_within(self.data_dir, self.data_dir / archive_path)
        except ValueError:
            return
        safe_unlink(path)
        try:
            parent = path.parent
            if parent != self.releases_dir and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
                if parent.parent != self.releases_dir and parent.parent.is_dir() and not any(parent.parent.iterdir()):
                    parent.parent.rmdir()
        except OSError:
            pass

    def _make_temp_dir(self, release_id: int) -> Path:
        """Create a private scratch directory.

        ``Path.mkdir`` is used instead of ``tempfile.mkdtemp`` so the directory
        is writable on Windows development machines (some Windows sandboxes
        reject the 0700 directory mode used by tempfile).  On POSIX the mode is
        tightened explicitly.
        """
        path = self.tmp_dir / f"rel-{release_id}-{secrets.token_hex(8)}"
        path.mkdir(parents=False, exist_ok=False)
        if os.name != "nt":
            try:
                path.chmod(0o700)
            except OSError:
                pass
        return path

    def _project_folder(self, project: dict[str, Any]) -> str:
        return sanitize_filename(
            f"{project['id']}-{project['owner']}-{project['repo']}",
            fallback=f"project-{project['id']}",
            max_length=140,
        )

    def resolve_archive(self, release: dict[str, Any]) -> Path | None:
        relative = release.get("archive_path")
        if not relative:
            return None
        try:
            path = ensure_within(self.data_dir, self.data_dir / relative)
        except ValueError:
            return None
        if path.is_file():
            return path
        return None

    def archive_path_for(
        self, project: dict[str, Any], release: dict[str, Any], fmt: str
    ) -> Path:
        ext = archive_extension(fmt)
        tag = sanitize_filename(release["tag"], fallback="release", max_length=80)
        folder = self._project_folder(project)
        version_dir = self.releases_dir / folder / f"{tag}-{release['github_release_id']}"
        return version_dir / sanitize_filename(
            f"{project['repo']}-{release['tag']}{ext}",
            fallback=f"release{ext}", max_length=180,
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "scheduler_running": bool(
                self._scheduler_thread and self._scheduler_thread.is_alive()
            ),
            "scheduler_enabled": self.scheduler_enabled,
            "active_downloads": self.active_downloads(),
            "rate_limit": dict(self.rate_limit or {}),
            "started_at": self.started_at,
        }

    # ---------------------------------------------------------------- scheduler
    def _scheduler_loop(self) -> None:
        # Give the HTTP server a moment to start before the first API call.
        if self._stop.wait(3.0):
            return
        while not self._stop.wait(5.0):
            try:
                due = self.db.due_projects(time.time(), limit=8)
                for project in due:
                    if self._stop.is_set():
                        return
                    if not self.submit_check(int(project["id"]), manual=False):
                        self.db.update_project(
                            int(project["id"]),
                            {"next_check_at": time.time() + 30},
                        )
            except Exception:
                LOGGER.exception("Scheduler iteration failed")
                self.db.log("error", "调度器执行异常，请查看容器日志")
