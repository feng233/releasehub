"""SQLite persistence layer. One short-lived connection per operation."""

from __future__ import annotations

import logging
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from .auth import hash_password
from .utils import json_dumps, now_iso

LOGGER = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS projects (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    owner                TEXT NOT NULL COLLATE NOCASE,
    repo                 TEXT NOT NULL COLLATE NOCASE,
    display_name         TEXT NOT NULL DEFAULT '',
    enabled              INTEGER NOT NULL DEFAULT 1,
    include_prerelease   INTEGER NOT NULL DEFAULT 0,
    asset_include        TEXT NOT NULL DEFAULT '',
    asset_exclude        TEXT NOT NULL DEFAULT '',
    archive_format       TEXT NOT NULL DEFAULT 'zip',
    keep_versions        INTEGER NOT NULL DEFAULT 5,
    check_interval       INTEGER NOT NULL DEFAULT 3600,
    auto_download        INTEGER NOT NULL DEFAULT 1,
    token                TEXT NOT NULL DEFAULT '',
    etag                 TEXT NOT NULL DEFAULT '',
    initialized          INTEGER NOT NULL DEFAULT 0,
    last_checked_at      TEXT,
    next_check_at        REAL,
    last_error           TEXT NOT NULL DEFAULT '',
    latest_tag           TEXT NOT NULL DEFAULT '',
    current_release_id   INTEGER,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    UNIQUE (owner, repo)
);

CREATE TABLE IF NOT EXISTS releases (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id            INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    github_release_id     INTEGER NOT NULL,
    tag                   TEXT NOT NULL,
    name                  TEXT NOT NULL DEFAULT '',
    body                  TEXT NOT NULL DEFAULT '',
    html_url              TEXT NOT NULL DEFAULT '',
    prerelease            INTEGER NOT NULL DEFAULT 0,
    published_at          TEXT,
    discovered_at         TEXT NOT NULL,
    assets_json           TEXT NOT NULL DEFAULT '[]',
    asset_fingerprint     TEXT NOT NULL DEFAULT '',
    downloaded_fingerprint TEXT NOT NULL DEFAULT '',
    revision              INTEGER NOT NULL DEFAULT 0,
    status                TEXT NOT NULL DEFAULT 'available',
    archive_format        TEXT NOT NULL DEFAULT '',
    archive_path          TEXT NOT NULL DEFAULT '',
    archive_size          INTEGER NOT NULL DEFAULT 0,
    checksum              TEXT NOT NULL DEFAULT '',
    asset_count           INTEGER NOT NULL DEFAULT 0,
    total_size            INTEGER NOT NULL DEFAULT 0,
    error                 TEXT NOT NULL DEFAULT '',
    progress              INTEGER NOT NULL DEFAULT 0,
    progress_text         TEXT NOT NULL DEFAULT '',
    download_speed        INTEGER NOT NULL DEFAULT 0,
    download_bytes        INTEGER NOT NULL DEFAULT 0,
    pinned                INTEGER NOT NULL DEFAULT 0,
    is_current            INTEGER NOT NULL DEFAULT 0,
    completed_at          TEXT,
    UNIQUE (project_id, github_release_id)
);

CREATE TABLE IF NOT EXISTS release_assets (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    release_id INTEGER NOT NULL REFERENCES releases(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    size       INTEGER NOT NULL DEFAULT 0,
    sha256     TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS logs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT NOT NULL,
    level        TEXT NOT NULL DEFAULT 'info',
    project_id   INTEGER,
    project_name TEXT NOT NULL DEFAULT '',
    message      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_projects_due
    ON projects (enabled, next_check_at);
CREATE INDEX IF NOT EXISTS idx_releases_project
    ON releases (project_id, status, published_at DESC);
CREATE INDEX IF NOT EXISTS idx_releases_created
    ON releases (published_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_release_assets_release
    ON release_assets (release_id);
CREATE INDEX IF NOT EXISTS idx_logs_created
    ON logs (id DESC);
"""

DEFAULT_SETTINGS: dict[str, str] = {
    "auth_disabled": "0",
    "username": "admin",
    "password_hash": "",
    "password_is_default": "1",
    "proxy_enabled": "0",
    "proxy_url": "",
    "proxy_username": "",
    "proxy_password": "",
    "github_token": "",
    "default_check_interval": "3600",
    "default_keep_versions": "5",
    "default_archive_format": "zip",
    "default_auto_download": "1",
    "default_include_prerelease": "0",
    "compression_level": "6",
    "request_timeout": "60",
    "max_parallel_downloads": "2",
    "log_limit": "500",
}


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        try:
            yield conn
        finally:
            conn.close()

    def initialize(
        self,
        *,
        admin_password: str | None = None,
        reset_password: bool = False,
        auth_disabled: bool = False,
    ) -> str | None:
        """Create schema/settings. Returns a generated password (if any)."""
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.executescript(SCHEMA)
            # Lightweight in-place migrations for databases created by older
            # images. SQLite cannot add several columns in one statement.
            columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(releases)")
            }
            for name, ddl in {
                "download_speed": "INTEGER NOT NULL DEFAULT 0",
                "download_bytes": "INTEGER NOT NULL DEFAULT 0",
            }.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE releases ADD COLUMN {name} {ddl}")
            # Failed/cancelled records without an archive have nothing to keep;
            # unpin legacy rows that were auto-pinned by an older manual-download
            # implementation. This makes them deletable again.
            conn.execute(
                "UPDATE releases SET pinned=0 "
                "WHERE pinned=1 AND status IN ('failed','cancelled') "
                "AND COALESCE(archive_path,'')=''"
            )
            conn.commit()
            first_run = (
                conn.execute("SELECT COUNT(*) AS n FROM settings").fetchone()["n"] == 0
            )
            for key, value in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                    (key, value),
                )
            if first_run:
                conn.execute(
                    "UPDATE settings SET value=? WHERE key='auth_disabled'",
                    ("1" if auth_disabled else "0",),
                )
            conn.commit()
            current_hash = conn.execute(
                "SELECT value FROM settings WHERE key='password_hash'"
            ).fetchone()["value"]

            generated: str | None = None
            needs_password = first_run or not current_hash or reset_password
            if needs_password:
                password = admin_password
                if not password:
                    password = secrets.token_urlsafe(12)
                    generated = password
                conn.execute(
                    "UPDATE settings SET value=? WHERE key='password_hash'",
                    (hash_password(password),),
                )
                conn.execute(
                    "UPDATE settings SET value='1' WHERE key='password_is_default'"
                )
                conn.commit()
            return generated

    # ------------------------------------------------------------------ basics
    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self.connection() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(sql, params).fetchone()
            return dict(row) if row else None

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self.connection() as conn, conn:
            cursor = conn.execute(sql, params)
            return int(cursor.lastrowid or 0)

    def get_settings(self) -> dict[str, str]:
        with self.connection() as conn:
            return {
                row["key"]: row["value"]
                for row in conn.execute("SELECT key, value FROM settings")
            }

    def get_setting(self, key: str, default: str = "") -> str:
        row = self.query_one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    def update_settings(self, values: dict[str, Any]) -> None:
        if not values:
            return
        with self.connection() as conn, conn:
            for key, value in values.items():
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, str(value)),
                )

    # ------------------------------------------------------------------ logging
    def log(
        self,
        level: str,
        message: str,
        *,
        project_id: int | None = None,
        project_name: str = "",
    ) -> None:
        try:
            with self.connection() as conn, conn:
                conn.execute(
                    "INSERT INTO logs(ts, level, project_id, project_name, message) "
                    "VALUES(?, ?, ?, ?, ?)",
                    (now_iso(), level, project_id, project_name, str(message)[:4000]),
                )
                row = conn.execute(
                    "SELECT value FROM settings WHERE key='log_limit'"
                ).fetchone()
                try:
                    limit = max(100, int(row["value"])) if row else 500
                except (TypeError, ValueError):
                    limit = 500
                conn.execute(
                    "DELETE FROM logs WHERE id NOT IN "
                    "(SELECT id FROM logs ORDER BY id DESC LIMIT ?)",
                    (limit,),
                )
        except sqlite3.Error:
            LOGGER.exception("Failed to write application log")

    def list_logs(
        self,
        *,
        limit: int = 100,
        level: str | None = None,
        project_id: int | None = None,
        before_id: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if level:
            clauses.append("level = ?")
            params.append(level)
        if project_id:
            clauses.append("project_id = ?")
            params.append(project_id)
        if before_id:
            clauses.append("id < ?")
            params.append(before_id)
        params.append(limit)
        return self.query(
            "SELECT * FROM logs WHERE " + " AND ".join(clauses) +
            " ORDER BY id DESC LIMIT ?",
            params,
        )

    def clear_logs(self) -> None:
        self.execute("DELETE FROM logs")

    # ----------------------------------------------------------------- projects
    def list_projects(self) -> list[dict[str, Any]]:
        return self.query(
            """
            SELECT p.*,
                   COUNT(CASE WHEN r.status IN ('done','empty') THEN 1 END) AS version_count,
                   COALESCE(SUM(CASE WHEN r.status IN ('done','empty')
                                     THEN r.archive_size ELSE 0 END), 0) AS storage_bytes,
                   COUNT(CASE WHEN r.status='available' THEN 1 END) AS available_count,
                   COUNT(CASE WHEN r.status='failed' THEN 1 END) AS failed_count
            FROM projects p
            LEFT JOIN releases r ON r.project_id = p.id
            GROUP BY p.id
            ORDER BY p.display_name COLLATE NOCASE, p.id
            """
        )

    def get_project(self, project_id: int) -> dict[str, Any] | None:
        return self.query_one(
            """
            SELECT p.*,
                   (SELECT COUNT(*) FROM releases r
                    WHERE r.project_id=p.id AND r.status IN ('done','empty')) AS version_count,
                   (SELECT COALESCE(SUM(r.archive_size),0) FROM releases r
                    WHERE r.project_id=p.id AND r.status IN ('done','empty')) AS storage_bytes,
                   (SELECT COUNT(*) FROM releases r
                    WHERE r.project_id=p.id AND r.status='available') AS available_count,
                   (SELECT COUNT(*) FROM releases r
                    WHERE r.project_id=p.id AND r.status='failed') AS failed_count
            FROM projects p WHERE p.id=?
            """,
            (project_id,),
        )

    def get_project_by_repo(self, owner: str, repo: str) -> dict[str, Any] | None:
        return self.query_one(
            "SELECT * FROM projects WHERE owner=? COLLATE NOCASE AND repo=? COLLATE NOCASE",
            (owner, repo),
        )

    def create_project(self, data: dict[str, Any]) -> dict[str, Any]:
        stamp = now_iso()
        project_id = self.execute(
            """
            INSERT INTO projects(
                owner, repo, display_name, enabled, include_prerelease,
                asset_include, asset_exclude, archive_format, keep_versions,
                check_interval, auto_download, token, initialized,
                next_check_at, created_at, updated_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
            """,
            (
                data["owner"], data["repo"], data["display_name"],
                int(data["enabled"]), int(data["include_prerelease"]),
                data["asset_include"], data["asset_exclude"], data["archive_format"],
                int(data["keep_versions"]), int(data["check_interval"]),
                int(data["auto_download"]), data.get("token", ""), stamp, stamp,
            ),
        )
        project = self.get_project(project_id)
        assert project is not None
        return project

    def update_project(self, project_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {
            "display_name", "enabled", "include_prerelease", "asset_include",
            "asset_exclude", "archive_format", "keep_versions", "check_interval",
            "auto_download", "token", "etag", "initialized", "last_checked_at",
            "next_check_at", "last_error", "latest_tag", "current_release_id",
        }
        cleaned = {k: v for k, v in fields.items() if k in allowed}
        if not cleaned:
            return self.get_project(project_id)
        cleaned["updated_at"] = now_iso()
        assignments = ", ".join(f"{key}=?" for key in cleaned)
        values = list(cleaned.values()) + [project_id]
        self.execute(f"UPDATE projects SET {assignments} WHERE id=?", values)
        return self.get_project(project_id)

    def delete_project(self, project_id: int) -> None:
        self.execute("DELETE FROM projects WHERE id=?", (project_id,))

    def due_projects(self, now: float, limit: int = 20) -> list[dict[str, Any]]:
        return self.query(
            """
            SELECT * FROM projects
            WHERE enabled=1 AND (next_check_at IS NULL OR next_check_at <= ?)
            ORDER BY COALESCE(next_check_at, 0) ASC, id ASC LIMIT ?
            """,
            (now, limit),
        )

    # ----------------------------------------------------------------- releases
    def get_release(self, release_id: int) -> dict[str, Any] | None:
        return self.query_one("SELECT * FROM releases WHERE id=?", (release_id,))

    def get_release_with_project(self, release_id: int) -> dict[str, Any] | None:
        return self.query_one(
            """
            SELECT r.*, p.owner, p.repo, p.display_name AS project_name,
                   p.keep_versions, p.archive_format AS project_archive_format
            FROM releases r JOIN projects p ON p.id=r.project_id
            WHERE r.id=?
            """,
            (release_id,),
        )

    def find_release(self, project_id: int, github_release_id: int) -> dict[str, Any] | None:
        return self.query_one(
            "SELECT * FROM releases WHERE project_id=? AND github_release_id=?",
            (project_id, github_release_id),
        )

    def create_release(self, project_id: int, data: dict[str, Any]) -> dict[str, Any]:
        release_id = self.execute(
            """
            INSERT INTO releases(
                project_id, github_release_id, tag, name, body, html_url,
                prerelease, published_at, discovered_at, assets_json,
                asset_fingerprint, status, progress_text
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                project_id, int(data["github_release_id"]), data["tag"],
                data.get("name", ""), data.get("body", ""), data.get("html_url", ""),
                int(bool(data.get("prerelease"))), data.get("published_at"),
                data.get("discovered_at") or now_iso(),
                data.get("assets_json", "[]"), data.get("asset_fingerprint", ""),
                data.get("status", "available"), data.get("progress_text", "等待下载"),
            ),
        )
        release = self.get_release(release_id)
        assert release is not None
        return release

    def update_release(self, release_id: int, fields: dict[str, Any]) -> None:
        allowed = {
            "tag", "name", "body", "html_url", "prerelease", "published_at",
            "assets_json", "asset_fingerprint", "downloaded_fingerprint", "revision",
            "status", "archive_format", "archive_path", "archive_size", "checksum",
            "asset_count", "total_size", "error", "progress", "progress_text",
            "download_speed", "download_bytes", "pinned", "is_current", "completed_at",
        }
        cleaned = {k: v for k, v in fields.items() if k in allowed}
        if not cleaned:
            return
        assignments = ", ".join(f"{key}=?" for key in cleaned)
        values = list(cleaned.values()) + [release_id]
        self.execute(f"UPDATE releases SET {assignments} WHERE id=?", values)

    def set_release_progress(
        self,
        release_id: int,
        progress: int,
        text: str,
        status: str | None = None,
        *,
        speed: int | None = None,
        downloaded: int | None = None,
    ) -> None:
        fields: dict[str, Any] = {
            "progress": max(0, min(100, int(progress))),
            "progress_text": text,
        }
        if status:
            fields["status"] = status
        if speed is not None:
            fields["download_speed"] = max(0, int(speed))
        if downloaded is not None:
            fields["download_bytes"] = max(0, int(downloaded))
        self.update_release(release_id, fields)

    def finish_release(
        self,
        release_id: int,
        fields: dict[str, Any],
        assets: Iterable[dict[str, Any]],
    ) -> None:
        with self.connection() as conn, conn:
            conn.execute("DELETE FROM release_assets WHERE release_id=?", (release_id,))
            for asset in assets:
                conn.execute(
                    "INSERT INTO release_assets(release_id, name, size, sha256) "
                    "VALUES(?, ?, ?, ?)",
                    (
                        release_id, asset.get("name", ""),
                        int(asset.get("size", 0)), asset.get("sha256", ""),
                    ),
                )
            allowed = {
                "downloaded_fingerprint", "revision", "status", "archive_format",
                "archive_path", "archive_size", "checksum", "asset_count",
                "total_size", "error", "progress", "progress_text",
                "download_speed", "download_bytes", "completed_at",
            }
            cleaned = {k: v for k, v in fields.items() if k in allowed}
            assignments = ", ".join(f"{key}=?" for key in cleaned)
            conn.execute(
                f"UPDATE releases SET {assignments} WHERE id=?",
                list(cleaned.values()) + [release_id],
            )

    def get_release_assets(self, release_id: int) -> list[dict[str, Any]]:
        return self.query(
            "SELECT id, name, size, sha256 FROM release_assets "
            "WHERE release_id=? ORDER BY id",
            (release_id,),
        )

    def list_releases(
        self,
        *,
        project_id: int | None = None,
        statuses: Sequence[str] | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if project_id:
            clauses.append("r.project_id=?")
            params.append(project_id)
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            clauses.append(f"r.status IN ({placeholders})")
            params.extend(statuses)
        if search:
            clauses.append("(r.tag LIKE ? OR r.name LIKE ? OR p.owner LIKE ? OR p.repo LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like, like, like])
        params.extend([limit, offset])
        return self.query(
            f"""
            SELECT r.*, p.owner, p.repo, p.display_name AS project_name
            FROM releases r JOIN projects p ON p.id=r.project_id
            WHERE {' AND '.join(clauses)}
            ORDER BY COALESCE(r.published_at, r.discovered_at) DESC, r.id DESC
            LIMIT ? OFFSET ?
            """,
            params,
        )

    def count_releases(
        self,
        *,
        project_id: int | None = None,
        statuses: Sequence[str] | None = None,
        search: str | None = None,
    ) -> int:
        clauses = ["1=1"]
        params: list[Any] = []
        if project_id:
            clauses.append("r.project_id=?")
            params.append(project_id)
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            clauses.append(f"r.status IN ({placeholders})")
            params.extend(statuses)
        if search:
            clauses.append("(r.tag LIKE ? OR r.name LIKE ? OR p.owner LIKE ? OR p.repo LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like, like, like])
        row = self.query_one(
            f"SELECT COUNT(*) AS n FROM releases r JOIN projects p ON p.id=r.project_id "
            f"WHERE {' AND '.join(clauses)}",
            params,
        )
        return int(row["n"]) if row else 0

    def latest_releases(self, limit: int = 8) -> list[dict[str, Any]]:
        return self.query(
            """
            SELECT r.*, p.owner, p.repo, p.display_name AS project_name
            FROM releases r JOIN projects p ON p.id=r.project_id
            WHERE r.status IN ('done','empty','downloading','failed','available')
            ORDER BY COALESCE(r.completed_at, r.published_at, r.discovered_at) DESC, r.id DESC
            LIMIT ?
            """,
            (limit,),
        )

    def current_release(self, project_id: int) -> dict[str, Any] | None:
        return self.query_one(
            "SELECT * FROM releases WHERE project_id=? AND is_current=1 LIMIT 1",
            (project_id,),
        )

    def set_current_release(self, project_id: int, release_id: int | None) -> None:
        with self.connection() as conn, conn:
            conn.execute(
                "UPDATE releases SET is_current=0 WHERE project_id=?", (project_id,)
            )
            if release_id is not None:
                conn.execute(
                    "UPDATE releases SET is_current=1 WHERE id=? AND project_id=?",
                    (release_id, project_id),
                )
            conn.execute(
                "UPDATE projects SET current_release_id=?, updated_at=? WHERE id=?",
                (release_id, now_iso(), project_id),
            )

    def delete_release(self, release_id: int) -> None:
        self.execute("DELETE FROM releases WHERE id=?", (release_id,))

    def release_counts(self, project_id: int) -> dict[str, int]:
        rows = self.query(
            "SELECT status, COUNT(*) AS n FROM releases WHERE project_id=? GROUP BY status",
            (project_id,),
        )
        return {row["status"]: int(row["n"]) for row in rows}

    # -------------------------------------------------------------------- stats
    def stats(self) -> dict[str, int]:
        row = self.query_one(
            """
            SELECT
              (SELECT COUNT(*) FROM projects) AS projects,
              (SELECT COUNT(*) FROM projects WHERE enabled=1) AS enabled_projects,
              (SELECT COUNT(*) FROM releases WHERE status IN ('done','empty')) AS versions,
              (SELECT COUNT(*) FROM releases WHERE status='available') AS available,
              (SELECT COUNT(*) FROM releases WHERE status='failed') AS failed,
              (SELECT COUNT(*) FROM releases WHERE status='downloading') AS downloading,
              (SELECT COALESCE(SUM(archive_size),0) FROM releases
               WHERE status IN ('done','empty')) AS storage_bytes
            """
        )
        return {key: int(value or 0) for key, value in (row or {}).items()}

    def reset_stuck_downloads(self) -> int:
        row = self.query_one(
            "SELECT COUNT(*) AS n FROM releases WHERE status='downloading'"
        )
        count = int(row["n"]) if row else 0
        if count:
            self.execute(
                "UPDATE releases SET status='failed', progress=0, "
                "download_speed=0, download_bytes=0, "
                "error='服务重启，下载任务已中断', progress_text='已中断' "
                "WHERE status='downloading'"
            )
        return count

    def recent_projects(self, limit: int = 6) -> list[dict[str, Any]]:
        return self.query(
            """
            SELECT p.*, COUNT(CASE WHEN r.status IN ('done','empty') THEN 1 END) AS version_count,
                   COALESCE(SUM(CASE WHEN r.status IN ('done','empty')
                                     THEN r.archive_size ELSE 0 END), 0) AS storage_bytes
            FROM projects p LEFT JOIN releases r ON r.project_id=p.id
            GROUP BY p.id
            ORDER BY COALESCE(p.last_checked_at, '') DESC, p.id DESC LIMIT ?
            """,
            (limit,),
        )
