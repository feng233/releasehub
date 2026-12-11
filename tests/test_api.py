from __future__ import annotations

import http.client
import json
import shutil
import threading
import unittest
import uuid
import zipfile
from pathlib import Path

from releasehub.app import ReleaseHubApp
from releasehub.config import BASE_DIR, Config
from releasehub.manager import DownloadControl
from releasehub.server import ReleaseHubServer

TEST_TMP_ROOT = Path(__file__).resolve().parent.parent / ".test-tmp"
TEST_TMP_ROOT.mkdir(exist_ok=True)


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.data = TEST_TMP_ROOT / f"api-{uuid.uuid4().hex}"
        self.data.mkdir(parents=False)
        config = Config(
            data_dir=self.data,
            web_dir=BASE_DIR / "web",
            host="127.0.0.1",
            port=0,
            admin_password="test-password",
            auth_disabled=False,
            scheduler_enabled=False,
        )
        self.app = ReleaseHubApp(config)
        self.server = ReleaseHubServer(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        self.cookie = ""

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.app.close()
        shutil.rmtree(self.data, ignore_errors=True)

    def request(self, method, path, body=None, *, cookie=None, csrf=True, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        request_headers = {"Accept": "application/json"}
        if csrf:
            request_headers["X-Requested-With"] = "ReleaseHub"
        if cookie:
            request_headers["Cookie"] = cookie
        if headers:
            request_headers.update(headers)
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=request_headers)
        response = conn.getresponse()
        data = response.read()
        result = {
            "status": response.status,
            "headers": dict(response.getheaders()),
            "body": data,
            "json": None,
        }
        try:
            result["json"] = json.loads(data.decode("utf-8")) if data else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
        conn.close()
        return result

    def login(self):
        response = self.request(
            "POST", "/api/auth/login", {"password": "test-password"}, csrf=False
        )
        self.assertEqual(response["status"], 200, response["body"])
        set_cookie = response["headers"].get("Set-Cookie", "")
        self.cookie = set_cookie.split(";", 1)[0]
        self.assertTrue(self.cookie.startswith("releasehub_session="))

    def test_health_and_auth(self):
        health = self.request("GET", "/healthz")
        self.assertEqual(health["status"], 200)
        self.assertEqual(health["json"]["status"], "ok")

        status = self.request("GET", "/api/auth/status")
        self.assertFalse(status["json"]["authenticated"])

        unauth = self.request("GET", "/api/projects")
        self.assertEqual(unauth["status"], 401)

        wrong = self.request(
            "POST", "/api/auth/login", {"password": "wrong"}, csrf=False
        )
        self.assertEqual(wrong["status"], 401)

        self.login()
        status = self.request("GET", "/api/auth/status", cookie=self.cookie)
        self.assertTrue(status["json"]["authenticated"])
        projects = self.request("GET", "/api/projects", cookie=self.cookie)
        self.assertEqual(projects["status"], 200)
        self.assertEqual(projects["json"]["total"], 0)

    def test_csrf_and_project_lifecycle(self):
        self.login()
        missing = self.request(
            "POST", "/api/projects", {"repo": "acme/tool"}, cookie=self.cookie, csrf=False
        )
        self.assertEqual(missing["status"], 403)

        invalid = self.request(
            "POST", "/api/projects", {"repo": "https://gitlab.com/a/b"},
            cookie=self.cookie,
        )
        self.assertEqual(invalid["status"], 400)

        created = self.request(
            "POST",
            "/api/projects",
            {"repo": "acme/tool", "check_now": False, "archive_format": "zip"},
            cookie=self.cookie,
        )
        self.assertEqual(created["status"], 201, created["body"])
        project = created["json"]["project"]
        self.assertEqual(project["full_name"], "acme/tool")
        self.assertEqual(project["archive_format"], "zip")
        project_id = project["id"]

        duplicate = self.request(
            "POST", "/api/projects", {"repo": "acme/tool", "check_now": False},
            cookie=self.cookie,
        )
        self.assertEqual(duplicate["status"], 409)

        updated = self.request(
            "PATCH",
            f"/api/projects/{project_id}",
            {"display_name": "My Tool", "keep_versions": 2, "check_interval": 120},
            cookie=self.cookie,
        )
        self.assertEqual(updated["status"], 200, updated["body"])
        self.assertEqual(updated["json"]["project"]["display_name"], "My Tool")
        self.assertEqual(updated["json"]["project"]["keep_versions"], 2)

        paused = self.request(
            "POST", f"/api/projects/{project_id}/pause", {}, cookie=self.cookie
        )
        self.assertEqual(paused["status"], 200)
        self.assertFalse(paused["json"]["project"]["enabled"])

        deleted = self.request(
            "DELETE", f"/api/projects/{project_id}", cookie=self.cookie
        )
        self.assertEqual(deleted["status"], 200)
        self.assertEqual(
            self.request("GET", "/api/projects", cookie=self.cookie)["json"]["total"], 0
        )

    def test_password_change_invalidates_old_session(self):
        self.login()
        old_cookie = self.cookie
        changed = self.request(
            "POST",
            "/api/auth/password",
            {"current_password": "test-password", "new_password": "new-password-1234"},
            cookie=old_cookie,
        )
        self.assertEqual(changed["status"], 200, changed["body"])
        new_cookie = changed["headers"].get("Set-Cookie", "").split(";", 1)[0]
        self.assertTrue(new_cookie)
        self.assertEqual(
            self.request("GET", "/api/projects", cookie=old_cookie)["status"], 401
        )
        self.assertEqual(
            self.request("GET", "/api/projects", cookie=new_cookie)["status"], 200
        )

    def test_settings_masking_and_validation(self):
        self.login()
        settings = self.request("GET", "/api/settings", cookie=self.cookie)
        self.assertEqual(settings["status"], 200)
        self.assertNotIn("github_token", settings["json"]["settings"])
        self.assertFalse(settings["json"]["settings"]["github_token_set"])
        self.assertEqual(settings["json"]["settings"]["username"], "admin")

        renamed = self.request(
            "PUT", "/api/settings", {"username": "operator"}, cookie=self.cookie
        )
        self.assertEqual(renamed["status"], 200, renamed["body"])
        self.assertEqual(renamed["json"]["settings"]["username"], "operator")
        status = self.request("GET", "/api/auth/status", cookie=self.cookie)
        self.assertEqual(status["json"]["username"], "operator")
        old_login = self.request(
            "POST", "/api/auth/login",
            {"username": "admin", "password": "test-password"}, csrf=False,
        )
        self.assertEqual(old_login["status"], 401)
        new_login = self.request(
            "POST", "/api/auth/login",
            {"username": "operator", "password": "test-password"}, csrf=False,
        )
        self.assertEqual(new_login["status"], 200)

        updated = self.request(
            "PUT",
            "/api/settings",
            {"github_token": "test-token-not-real", "compression_level": 1},
            cookie=self.cookie,
        )
        self.assertEqual(updated["status"], 200, updated["body"])
        self.assertEqual(updated["json"]["settings"]["compression_level"], 1)
        self.assertTrue(updated["json"]["settings"]["github_token_set"])
        self.assertNotIn("test-token-not-real", json.dumps(updated["json"]))

        bad_proxy = self.request(
            "PUT",
            "/api/settings",
            {"proxy_enabled": True, "proxy_url": "ftp://127.0.0.1:21"},
            cookie=self.cookie,
        )
        self.assertEqual(bad_proxy["status"], 400)

        disabled_auth = self.request(
            "PUT", "/api/settings", {"auth_disabled": True}, cookie=self.cookie
        )
        self.assertEqual(disabled_auth["status"], 400)

    def test_versions_overview_and_active_speed(self):
        self.login()
        created = self.request(
            "POST", "/api/projects",
            {"repo": "acme/tool", "check_now": False}, cookie=self.cookie,
        )
        project_id = created["json"]["project"]["id"]
        release_ids = []
        for index in range(8):
            release = self.app.db.create_release(
                project_id,
                {
                    "github_release_id": 500 + index,
                    "tag": f"v{index}",
                    "name": f"Version {index}",
                    "published_at": f"2026-01-{index + 1:02d}T00:00:00Z",
                    "assets_json": "[]",
                    "asset_fingerprint": f"fp-{index}",
                    "status": "available",
                },
            )
            release_ids.append(release["id"])
        overview = self.request(
            "GET", "/api/versions/overview?limit=6", cookie=self.cookie
        )
        self.assertEqual(overview["status"], 200)
        item = overview["json"]["items"][0]
        self.assertEqual(item["total_releases"], 8)
        self.assertEqual(len(item["releases"]), 6)
        self.app.manager._set_state(
            project_id, "downloading", release_id=release_ids[-1],
            project_name="Tool", progress=37, text="下载中 1/1",
            speed=12 * 1024 * 1024, downloaded=1000, total=8192,
        )
        active = self.request("GET", "/api/active", cookie=self.cookie)
        self.assertEqual(active["status"], 200)
        self.assertEqual(active["json"]["releases"][0]["speed"], 12 * 1024 * 1024)
        self.assertEqual(active["json"]["projects"][0]["state"], "downloading")
        pause = self.request(
            "POST", f"/api/releases/{release_ids[0]}/download/pause",
            {}, cookie=self.cookie,
        )
        self.assertEqual(pause["status"], 409)

        control = DownloadControl(project_id, release_ids[0], "Tool")
        self.app.manager._register_control(control)
        self.app.db.update_release(
            release_ids[0],
            {"status": "downloading", "progress": 10, "progress_text": "下载中"},
        )
        paused = self.request(
            "POST", f"/api/releases/{release_ids[0]}/download/pause",
            {}, cookie=self.cookie,
        )
        self.assertEqual(paused["status"], 200)
        resumed = self.request(
            "POST", f"/api/releases/{release_ids[0]}/download/resume",
            {}, cookie=self.cookie,
        )
        self.assertEqual(resumed["status"], 200)
        cancelled = self.request(
            "POST", f"/api/releases/{release_ids[0]}/download/cancel",
            {}, cookie=self.cookie,
        )
        self.assertEqual(cancelled["status"], 202)
        self.app.manager._unregister_control(control)
        self.app.manager._set_state(project_id, "idle")

    def test_release_archive_download(self):
        self.login()
        created = self.request(
            "POST", "/api/projects",
            {"repo": "acme/tool", "check_now": False}, cookie=self.cookie,
        )
        project_id = created["json"]["project"]["id"]
        archive_rel = "releases/test/tool.zip"
        archive_path = self.data / archive_rel
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("tool.txt", "hello archive")
        release = self.app.db.create_release(
            project_id,
            {
                "github_release_id": 99,
                "tag": "v9.9.9",
                "name": "v9.9.9",
                "assets_json": "[]",
                "asset_fingerprint": "fp",
                "status": "done",
            },
        )
        self.app.db.finish_release(
            int(release["id"]),
            {
                "downloaded_fingerprint": "fp",
                "revision": 1,
                "status": "done",
                "archive_format": "zip",
                "archive_path": archive_rel,
                "archive_size": archive_path.stat().st_size,
                "checksum": "abc",
                "asset_count": 1,
                "total_size": 13,
                "progress": 100,
                "progress_text": "已完成",
            },
            [{"name": "tool.txt", "size": 13, "sha256": "x"}],
        )
        response = self.request(
            "GET", f"/api/releases/{release['id']}/archive", cookie=self.cookie, csrf=False
        )
        self.assertEqual(response["status"], 200)
        self.assertIn("attachment", response["headers"].get("Content-Disposition", ""))
        self.assertEqual(response["body"], archive_path.read_bytes())

        detail = self.request(
            "GET", f"/api/releases/{release['id']}", cookie=self.cookie
        )
        self.assertEqual(detail["json"]["release"]["tag"], "v9.9.9")
        self.assertEqual(detail["json"]["release"]["files_mode"], "archive")
        self.assertEqual(detail["json"]["release"]["archive_files"][0]["name"], "tool.txt")
        self.assertEqual(detail["json"]["release"]["assets"][0]["name"], "tool.txt")

        online = self.app.db.create_release(
            project_id,
            {
                "github_release_id": 100,
                "tag": "v10.0.0",
                "name": "v10.0.0",
                "assets_json": json.dumps([
                    {
                        "id": 1, "name": "tool-online.zip", "size": 42,
                        "browser_download_url": "https://example.test/tool.zip",
                    }
                ]),
                "asset_fingerprint": "fp-online",
                "status": "available",
            },
        )
        online_detail = self.request(
            "GET", f"/api/releases/{online['id']}", cookie=self.cookie
        )
        online_release = online_detail["json"]["release"]
        self.assertEqual(online_release["files_mode"], "online")
        online_names = [item["name"] for item in online_release["online_files"]]
        self.assertIn("tool-online.zip", online_names)
        self.assertIn("source-code.zip", online_names)
        self.assertIn("source-code.tar.gz", online_names)

        queued = self.request(
            "POST", f"/api/releases/{online['id']}/download", {},
            cookie=self.cookie,
        )
        self.assertEqual(queued["status"], 202)
        self.assertTrue(queued["json"]["pinned"])
        self.assertTrue(self.app.db.get_release(int(online["id"]))["pinned"])
        for _ in range(100):
            if not self.app.manager.is_busy(project_id):
                break
            threading.Event().wait(0.02)
        threading.Event().wait(0.5)

        pinned = self.request(
            "POST", f"/api/releases/{release['id']}/pin", {"pinned": True},
            cookie=self.cookie,
        )
        self.assertEqual(pinned["status"], 200)
        self.assertTrue(pinned["json"]["release"]["pinned"])

        blocked_delete = self.request(
            "DELETE", f"/api/releases/{release['id']}", cookie=self.cookie
        )
        self.assertEqual(blocked_delete["status"], 400)

        failed = self.app.db.create_release(
            project_id,
            {
                "github_release_id": 101,
                "tag": "v10.0.1",
                "name": "v10.0.1",
                "assets_json": "[]",
                "status": "failed",
                "pinned": 1,
                "error": "download failed",
            },
        )
        unpinned_failed = self.request(
            "POST", f"/api/releases/{failed['id']}/pin", {"pinned": False},
            cookie=self.cookie,
        )
        self.assertEqual(unpinned_failed["status"], 200)
        self.assertFalse(unpinned_failed["json"]["release"]["pinned"])
        deleted_failed = self.request(
            "DELETE", f"/api/releases/{failed['id']}", cookie=self.cookie
        )
        self.assertEqual(deleted_failed["status"], 200)


if __name__ == "__main__":
    unittest.main()
