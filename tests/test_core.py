from __future__ import annotations

import json
import shutil
import sqlite3
import tarfile
import threading
import time
import unittest
import uuid
import zipfile
from pathlib import Path

from releasehub.archive import build_archive
from releasehub.database import Database
from releasehub.manager import DownloadCancelled, DownloadControl, ReleaseManager
from releasehub.transport import TransportError, parse_proxy
from releasehub.utils import filter_assets, parse_repo_input, sanitize_filename

TEST_TMP_ROOT = Path(__file__).resolve().parent.parent / ".test-tmp"
TEST_TMP_ROOT.mkdir(exist_ok=True)


def make_case_dir(prefix: str) -> Path:
    path = TEST_TMP_ROOT / f"{prefix}-{uuid.uuid4().hex}"
    path.mkdir(parents=False)
    return path


class UtilsTest(unittest.TestCase):
    def test_parse_repo_input(self):
        cases = {
            "owner/repo": ("owner", "repo"),
            "https://github.com/owner/repo": ("owner", "repo"),
            "https://github.com/owner/repo.git": ("owner", "repo"),
            "https://github.com/owner/repo/releases": ("owner", "repo"),
            "git@github.com:owner/repo.git": ("owner", "repo"),
        }
        for raw, expected in cases.items():
            self.assertEqual(parse_repo_input(raw), expected)
        with self.assertRaises(ValueError):
            parse_repo_input("not a repo")
        with self.assertRaises(ValueError):
            parse_repo_input("https://gitlab.com/a/b")

    def test_sanitize_filename(self):
        self.assertEqual(sanitize_filename("../../etc/passwd"), "passwd")
        self.assertNotIn("/", sanitize_filename("a/b.zip"))
        self.assertTrue(sanitize_filename("CON.txt").startswith("_"))
        self.assertEqual(sanitize_filename("", fallback="x.bin"), "x.bin")

    def test_filter_assets(self):
        assets = [{"name": "app-linux.zip"}, {"name": "app-win.zip"}, {"name": "checksums.txt"}]
        result = filter_assets(assets, "*.zip", "*win*")
        self.assertEqual([a["name"] for a in result], ["app-linux.zip"])

    def test_proxy_parser(self):
        proxy = parse_proxy(
            {"proxy_enabled": "1", "proxy_url": "socks5h://user:p%40ss@127.0.0.1:1080"}
        )
        self.assertEqual(proxy.scheme, "socks5h")
        self.assertEqual(proxy.username, "user")
        self.assertEqual(proxy.password, "p@ss")
        with self.assertRaises(TransportError):
            parse_proxy({"proxy_enabled": "1", "proxy_url": "ftp://127.0.0.1:21"})
        self.assertIsNone(parse_proxy({"proxy_enabled": "0", "proxy_url": "http://x:1"}))


class DatabaseMigrationTest(unittest.TestCase):
    def test_speed_columns_are_added_to_old_database(self):
        data = make_case_dir("migration")
        try:
            db = Database(data / "releasehub.db")
            db.initialize(admin_password="test-password", auth_disabled=True)
            conn = sqlite3.connect(data / "releasehub.db")
            try:
                conn.execute("ALTER TABLE releases DROP COLUMN download_speed")
                conn.execute("ALTER TABLE releases DROP COLUMN download_bytes")
                conn.commit()
            finally:
                conn.close()
            db.initialize(admin_password="test-password", auth_disabled=True)
            with db.connection() as check:
                columns = {
                    row["name"] for row in check.execute("PRAGMA table_info(releases)")
                }
            self.assertIn("download_speed", columns)
            self.assertIn("download_bytes", columns)
        finally:
            shutil.rmtree(data, ignore_errors=True)


class ArchiveTest(unittest.TestCase):
    def test_zip_and_targz(self):
        root = make_case_dir("archive")
        try:
            source = root / "source"
            source.mkdir()
            (source / "a.txt").write_text("hello", encoding="utf-8")
            (source / "b.bin").write_bytes(b"world" * 100)
            zip_path = root / "out.zip"
            build_archive(source, zip_path, "zip", 6)
            self.assertTrue(zip_path.exists())
            with zipfile.ZipFile(zip_path) as archive:
                self.assertEqual(sorted(archive.namelist()), ["a.txt", "b.bin"])
            tgz_path = root / "out.tar.gz"
            build_archive(source, tgz_path, "tar.gz", 3)
            self.assertTrue(tgz_path.exists())
            self.assertGreater(tgz_path.stat().st_size, 0)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class FakeGitHub:
    """Deterministic GitHub client used by manager tests."""

    releases: list[dict] = []
    contents: dict[int, bytes] = {}

    def __init__(self, settings, *, project_token=""):
        self.settings = settings
        self.project_token = project_token

    def list_releases(self, owner, repo, *, etag=None):
        return {
            "releases": json.loads(json.dumps(self.__class__.releases)),
            "etag": "etag-1",
            "not_modified": False,
            "rate": {"limit": 60, "remaining": 59, "reset": 0},
        }

    def download_asset(self, asset, destination, progress=None):
        content = self.content_for(asset)
        destination.write_bytes(content)
        if progress:
            progress(len(content))

    @classmethod
    def content_for(cls, asset):
        if asset.get("source"):
            return f"source-code:{asset.get('name')}".encode("utf-8")
        return cls.contents[int(asset["id"])]

    @classmethod
    def set_releases(cls, releases, contents):
        cls.releases = releases
        cls.contents = contents


def fake_release(release_id: int, tag: str, published: str, asset_id: int, name: str, size: int, updated: str = "2026-01-01T00:00:00Z"):
    return {
        "id": release_id,
        "tag_name": tag,
        "name": f"Release {tag}",
        "body": "notes",
        "html_url": f"https://github.com/acme/tool/releases/tag/{tag}",
        "prerelease": False,
        "draft": False,
        "published_at": published,
        "assets": [
            {
                "id": asset_id,
                "name": name,
                "size": size,
                "content_type": "application/octet-stream",
                "url": f"https://api.github.com/assets/{asset_id}",
                "browser_download_url": "",
                "updated_at": updated,
            }
        ],
    }


class ManagerTest(unittest.TestCase):
    def setUp(self):
        self.data = make_case_dir("manager")
        self.db = Database(self.data / "releasehub.db")
        self.db.initialize(admin_password="test-password", auth_disabled=True)
        self.project = self.db.create_project(
            {
                "owner": "acme", "repo": "tool", "display_name": "Tool",
                "enabled": 1, "include_prerelease": 0, "asset_include": "",
                "asset_exclude": "", "archive_format": "zip", "keep_versions": 5,
                "check_interval": 3600, "auto_download": 1, "token": "",
            }
        )
        self.manager = ReleaseManager(
            self.db, self.data, scheduler_enabled=False, github_factory=FakeGitHub
        )

    def tearDown(self):
        self.manager.stop()
        shutil.rmtree(self.data, ignore_errors=True)

    def test_first_sync_and_download(self):
        FakeGitHub.set_releases(
            [
                fake_release(2, "v2.0.0", "2026-02-01T00:00:00Z", 22, "tool.zip", 5),
                fake_release(1, "v1.0.0", "2026-01-01T00:00:00Z", 11, "tool-old.zip", 5),
            ],
            {22: b"v2!!!", 11: b"v1!!!"},
        )
        self.manager.check_project(int(self.project["id"]), manual=True)
        releases = self.db.list_releases(project_id=int(self.project["id"]), limit=20)
        self.assertEqual(len(releases), 2)
        by_tag = {release["tag"]: release for release in releases}
        self.assertEqual(by_tag["v2.0.0"]["status"], "done")
        self.assertEqual(by_tag["v1.0.0"]["status"], "ignored")
        archive = self.data / by_tag["v2.0.0"]["archive_path"]
        self.assertTrue(archive.exists())
        with zipfile.ZipFile(archive) as handle:
            self.assertEqual(handle.namelist(), ["source-code.zip", "tool.zip"])
            self.assertEqual(handle.read("tool.zip"), b"v2!!!")
            self.assertTrue(handle.read("source-code.zip").startswith(b"source-code:"))
        project = self.db.get_project(int(self.project["id"]))
        self.assertEqual(project["current_release_id"], by_tag["v2.0.0"]["id"])
        self.assertEqual(project["last_error"], "")
        with self.assertRaises(ValueError):
            self.manager.delete_release(int(by_tag["v2.0.0"]["id"]))

    def test_only_latest_new_release_is_auto_downloaded(self):
        """一次检查发现多个新版本时，只自动下载最新的那一个。"""
        FakeGitHub.set_releases(
            [fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "v1.zip", 3)],
            {11: b"111"},
        )
        self.manager.check_project(int(self.project["id"]), manual=True)

        # 项目已初始化后，一次性多出 5 个新版本
        FakeGitHub.set_releases(
            [
                fake_release(6, "v6", "2026-06-01T00:00:00Z", 66, "v6.zip", 3),
                fake_release(5, "v5", "2026-05-01T00:00:00Z", 55, "v5.zip", 3),
                fake_release(4, "v4", "2026-04-01T00:00:00Z", 44, "v4.zip", 3),
                fake_release(3, "v3", "2026-03-01T00:00:00Z", 33, "v3.zip", 3),
                fake_release(2, "v2", "2026-02-01T00:00:00Z", 22, "v2.zip", 3),
                fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "v1.zip", 3),
            ],
            {66: b"666", 55: b"555", 44: b"444", 33: b"333", 22: b"222", 11: b"111"},
        )
        self.manager.check_project(int(self.project["id"]), manual=True)

        by_tag = {
            r["tag"]: r
            for r in self.db.list_releases(project_id=int(self.project["id"]), limit=20)
        }
        self.assertEqual(by_tag["v6"]["status"], "done")
        for tag in ("v2", "v3", "v4", "v5"):
            self.assertEqual(by_tag[tag]["status"], "ignored", tag)
        # 再次检查不应把历史 ignored 版本重新下载
        self.manager.check_project(int(self.project["id"]), manual=True)
        by_tag = {
            r["tag"]: r
            for r in self.db.list_releases(project_id=int(self.project["id"]), limit=20)
        }
        for tag in ("v2", "v3", "v4", "v5"):
            self.assertEqual(by_tag[tag]["status"], "ignored", tag)

    def test_manual_failed_download_is_unpinned(self):
        FakeGitHub.set_releases([], {})
        assets = fake_release(
            1, "v-fail", "2026-01-01T00:00:00Z", 11, "tool.zip", 3
        )["assets"]
        release = self.db.create_release(
            int(self.project["id"]),
            {
                "github_release_id": 991,
                "tag": "v-fail",
                "name": "v-fail",
                "assets_json": json.dumps(assets),
                "asset_fingerprint": "fp-fail",
                "status": "available",
            },
        )
        self.assertTrue(
            self.manager.submit_download(int(release["id"]), pin=True)
        )
        deadline = time.time() + 8
        while time.time() < deadline:
            current = self.db.get_release(int(release["id"]))
            if current and current["status"] != "downloading" and not self.manager.is_busy(
                int(self.project["id"])
            ):
                break
            time.sleep(0.05)
        current = self.db.get_release(int(release["id"]))
        self.assertEqual(current["status"], "failed")
        self.assertFalse(current["pinned"])

    def test_legacy_failed_pin_is_cleared(self):
        release = self.db.create_release(
            int(self.project["id"]),
            {
                "github_release_id": 992,
                "tag": "v-old-fail",
                "assets_json": "[]",
                "status": "failed",
                "pinned": 1,
            },
        )
        self.db.initialize(admin_password="test-password", auth_disabled=True)
        self.assertFalse(self.db.get_release(int(release["id"]))["pinned"])

    def test_targz_archive_includes_source(self):
        self.db.update_project(int(self.project["id"]), {"archive_format": "tar.gz"})
        FakeGitHub.set_releases(
            [fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "tool.zip", 3)],
            {11: b"abc"},
        )
        self.manager.check_project(int(self.project["id"]), manual=True)
        release = self.db.list_releases(project_id=int(self.project["id"]))[0]
        archive = self.data / release["archive_path"]
        with tarfile.open(archive, "r:gz") as handle:
            self.assertEqual(
                sorted(handle.getnames()), ["source-code.tar.gz", "tool.zip"]
            )

    def test_retention_pin_and_rollback(self):
        FakeGitHub.set_releases(
            [fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "v1.zip", 3)],
            {11: b"111"},
        )
        self.manager.check_project(int(self.project["id"]), manual=True)
        first = [r for r in self.db.list_releases(project_id=int(self.project["id"])) if r["tag"] == "v1"][0]
        self.db.update_release(int(first["id"]), {"pinned": 1})
        self.db.update_project(int(self.project["id"]), {"keep_versions": 1})
        FakeGitHub.set_releases(
            [
                fake_release(3, "v3", "2026-03-01T00:00:00Z", 33, "v3.zip", 3),
                fake_release(2, "v2", "2026-02-01T00:00:00Z", 22, "v2.zip", 3),
                fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "v1.zip", 3),
            ],
            {33: b"333", 22: b"222", 11: b"111"},
        )
        self.manager.check_project(int(self.project["id"]), manual=True)
        releases = self.db.list_releases(project_id=int(self.project["id"]))
        by_tag = {r["tag"]: r for r in releases}
        self.assertIn("v3", by_tag)
        self.assertIn("v1", by_tag)  # pinned survives
        # 一次检查只自动下载最新的 v3；v2 作为历史版本保留但不下载。
        self.assertEqual(by_tag["v3"]["status"], "done")
        self.assertEqual(by_tag["v2"]["status"], "ignored")
        done_tags = {
            r["tag"] for r in releases if r["status"] in ("done", "empty")
        }
        self.assertEqual(done_tags, {"v1", "v3"})  # retention 仅保留 v3 + 固定的 v1
        done = [r for r in self.db.list_releases(project_id=int(self.project["id"])) if r["tag"] == "v1"][0]
        self.manager.activate_release(int(done["id"]))
        project = self.db.get_project(int(self.project["id"]))
        self.assertEqual(project["current_release_id"], int(done["id"]))

    def test_pause_and_cancel_during_real_download(self):
        class SlowDownload(FakeGitHub):
            def download_asset(self, asset, destination, progress=None):
                content = self.content_for(asset)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with open(destination, "wb") as handle:
                    for offset in range(0, len(content), 64):
                        chunk = content[offset:offset + 64]
                        handle.write(chunk)
                        if progress:
                            progress(len(chunk))
                        time.sleep(0.25)

        SlowDownload.set_releases(
            [fake_release(5, "v5", "2026-01-01T00:00:00Z", 55, "slow.bin", 1280)],
            {55: b"z" * 1280},
        )
        self.manager.github_factory = SlowDownload
        thread = threading.Thread(
            target=lambda: self.manager.check_project(
                int(self.project["id"]), manual=True
            )
        )
        thread.start()
        release = None
        deadline = time.time() + 8
        while time.time() < deadline:
            releases = self.db.list_releases(project_id=int(self.project["id"]))
            if releases:
                release = releases[0]
                if self.manager._get_control(int(release["id"])):
                    break
            time.sleep(0.05)
        self.assertIsNotNone(release)
        self.assertTrue(self.manager._get_control(int(release["id"])))
        self.assertTrue(self.manager.pause_download(int(release["id"])))
        time.sleep(0.5)
        paused_progress = self.db.get_release(int(release["id"]))["progress"]
        time.sleep(0.6)
        self.assertEqual(
            self.db.get_release(int(release["id"]))["progress"], paused_progress
        )
        self.assertTrue(self.manager.resume_download(int(release["id"])))
        time.sleep(0.2)
        self.assertTrue(self.manager.cancel_download(int(release["id"])))
        thread.join(timeout=8)
        self.assertFalse(thread.is_alive())
        final = self.db.get_release(int(release["id"]))
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(final["progress"], 0)

    def test_pause_resume_cancel_download_control(self):
        release = self.db.create_release(
            int(self.project["id"]),
            {
                "github_release_id": 77,
                "tag": "v77",
                "assets_json": "[]",
                "status": "downloading",
                "progress": 20,
                "progress_text": "下载中",
            },
        )
        control = DownloadControl(int(self.project["id"]), int(release["id"]), "Tool")
        self.manager._register_control(control)
        self.assertTrue(self.manager.pause_download(int(release["id"])))
        self.assertTrue(self.manager.get_state(int(self.project["id"]))["paused"])
        self.assertTrue(self.manager.resume_download(int(release["id"])))
        self.assertFalse(self.manager.get_state(int(self.project["id"])).get("paused", False))
        self.assertTrue(self.manager.cancel_download(int(release["id"])))
        with self.assertRaises(DownloadCancelled):
            control.wait()
        self.manager._unregister_control(control)
        self.manager._set_state(int(self.project["id"]), "idle")

    def test_download_speed_is_reported(self):
        class SlowFake(FakeGitHub):
            def download_asset(self, asset, destination, progress=None):
                content = self.content_for(asset)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with open(destination, "wb") as handle:
                    for offset in range(0, len(content), 256):
                        chunk = content[offset:offset + 256]
                        handle.write(chunk)
                        if progress:
                            progress(len(chunk))
                        time.sleep(0.2)

        SlowFake.set_releases(
            [fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "tool.zip", 1024)],
            {11: b"x" * 1024},
        )
        speeds = []
        original = self.db.set_release_progress

        def capture(release_id, progress, text, status=None, **kwargs):
            if kwargs.get("speed"):
                speeds.append(int(kwargs["speed"]))
            return original(release_id, progress, text, status, **kwargs)

        self.db.set_release_progress = capture
        self.manager.github_factory = SlowFake
        self.manager.check_project(int(self.project["id"]), manual=True)
        self.assertTrue(speeds and max(speeds) > 0)

    def test_background_check_worker(self):
        FakeGitHub.set_releases(
            [fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "tool.zip", 3)],
            {11: b"abc"},
        )
        self.assertTrue(self.manager.submit_check(int(self.project["id"]), manual=True))
        deadline = time.time() + 10
        while self.manager.is_busy(int(self.project["id"])) and time.time() < deadline:
            time.sleep(0.05)
        self.assertFalse(self.manager.is_busy(int(self.project["id"])))
        release = self.db.list_releases(project_id=int(self.project["id"]))[0]
        self.assertEqual(release["status"], "done")

    def test_asset_update_is_redownloaded(self):
        FakeGitHub.set_releases(
            [fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "tool.zip", 3, "2026-01-01T00:00:00Z")],
            {11: b"old"},
        )
        self.manager.check_project(int(self.project["id"]), manual=True)
        release = self.db.list_releases(project_id=int(self.project["id"]))[0]
        self.assertEqual(release["revision"], 1)
        old_checksum = release["checksum"]
        FakeGitHub.set_releases(
            [fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "tool.zip", 4, "2026-01-02T00:00:00Z")],
            {11: b"new!"},
        )
        self.manager.check_project(int(self.project["id"]), manual=True)
        release = self.db.list_releases(project_id=int(self.project["id"]))[0]
        self.assertEqual(release["status"], "done")
        self.assertEqual(release["revision"], 2)
        self.assertNotEqual(release["checksum"], old_checksum)
        archive = self.data / release["archive_path"]
        with zipfile.ZipFile(archive) as handle:
            self.assertEqual(handle.read("tool.zip"), b"new!")

    def test_filtered_empty_and_delete(self):
        release = fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "tool.exe", 3)
        FakeGitHub.set_releases([release], {11: b"exe"})
        self.db.update_project(int(self.project["id"]), {"asset_include": "*.zip"})
        self.manager.check_project(int(self.project["id"]), manual=True)
        row = self.db.list_releases(project_id=int(self.project["id"]))[0]
        self.assertEqual(row["status"], "empty")
        self.manager.delete_release(int(row["id"]))
        self.assertIsNone(self.db.get_release(int(row["id"])))

    def test_failed_download_marks_release_failed(self):
        FakeGitHub.set_releases(
            [fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "tool.zip", 3)],
            {},  # missing content makes the fake downloader raise
        )
        self.manager.check_project(int(self.project["id"]), manual=True)
        release = self.db.list_releases(project_id=int(self.project["id"]))[0]
        self.assertEqual(release["status"], "failed")
        self.assertTrue(release["error"])

    def test_delete_available_release(self):
        release = fake_release(1, "v1", "2026-01-01T00:00:00Z", 11, "tool.exe", 3)
        FakeGitHub.set_releases([release], {11: b"exe"})
        self.db.update_project(int(self.project["id"]), {"auto_download": 0})
        self.manager.check_project(int(self.project["id"]), manual=True)
        row = self.db.list_releases(project_id=int(self.project["id"]))[0]
        self.assertEqual(row["status"], "available")
        self.manager.delete_release(int(row["id"]))
        self.assertIsNone(self.db.get_release(int(row["id"])))


if __name__ == "__main__":
    unittest.main()
