from __future__ import annotations

import http.server
import json
import shutil
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from releasehub.github import GitHubClient, GitHubError

TEST_TMP_ROOT = Path(__file__).resolve().parent.parent / ".test-tmp"
TEST_TMP_ROOT.mkdir(exist_ok=True)
ASSET_BYTES = bytes(range(256)) * 400  # 102400 bytes


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, body: bytes, content_type="application/json", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/repos/acme/tool/releases"):
            if self.headers.get("If-None-Match") == '"release-etag"':
                self._send(304, b"", headers={"ETag": '"release-etag"'})
                return
            payload = [
                {
                    "id": 7,
                    "tag_name": "v7",
                    "name": "v7",
                    "body": "notes",
                    "draft": False,
                    "prerelease": False,
                    "published_at": "2026-01-01T00:00:00Z",
                    "html_url": "http://example/release",
                    "assets": [
                        {
                            "id": 1,
                            "name": "asset.bin",
                            "size": len(ASSET_BYTES),
                            "updated_at": "2026-01-01T00:00:00Z",
                            "url": f"http://127.0.0.1:{self.server.server_address[1]}/asset.bin",
                            "browser_download_url": "",
                        }
                    ],
                }
            ]
            self._send(
                200, json.dumps(payload).encode(),
                headers={
                    "ETag": '"release-etag"',
                    "X-RateLimit-Limit": "60",
                    "X-RateLimit-Remaining": "59",
                    "X-RateLimit-Reset": "2000000000",
                },
            )
            return
        if self.path == "/asset.bin":
            start = 0
            range_header = self.headers.get("Range", "")
            if range_header.startswith("bytes="):
                start = int(range_header[6:].split("-", 1)[0])
                body = ASSET_BYTES[start:]
                self._send(
                    206, body, "application/octet-stream",
                    {"Content-Range": f"bytes {start}-{len(ASSET_BYTES) - 1}/{len(ASSET_BYTES)}"},
                )
            else:
                self._send(200, ASSET_BYTES, "application/octet-stream")
            return
        if self.path == "/rate_limit":
            self._send(
                200,
                json.dumps(
                    {"core": {"limit": 60, "remaining": 58, "reset": 2000000000}}
                ).encode(),
            )
            return
        self._send(404, json.dumps({"message": "Not Found"}).encode())

    def log_message(self, fmt, *args):
        pass


class GitHubClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.patcher = patch("releasehub.github.API_BASE", cls.base)
        cls.patcher.start()

    @classmethod
    def tearDownClass(cls):
        cls.patcher.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        self.data = TEST_TMP_ROOT / f"github-{uuid.uuid4().hex}"
        self.data.mkdir()
        self.settings = {
            "proxy_enabled": "0",
            "request_timeout": "10",
            "github_token": "",
        }

    def tearDown(self):
        shutil.rmtree(self.data, ignore_errors=True)

    def test_list_releases_and_etag(self):
        client = GitHubClient(self.settings)
        result = client.list_releases("acme", "tool")
        self.assertFalse(result["not_modified"])
        self.assertEqual(result["releases"][0]["tag_name"], "v7")
        self.assertEqual(result["etag"], '"release-etag"')
        second = client.list_releases("acme", "tool", etag='"release-etag"')
        self.assertTrue(second["not_modified"])

    def test_download_asset(self):
        client = GitHubClient(self.settings)
        result = client.list_releases("acme", "tool")
        asset = result["releases"][0]["assets"][0]
        destination = self.data / "asset.bin"
        received = []
        client.download_asset(asset, destination, received.append)
        self.assertEqual(destination.read_bytes(), ASSET_BYTES)
        self.assertEqual(sum(received), len(ASSET_BYTES))

    def test_resume_download(self):
        client = GitHubClient(self.settings)
        result = client.list_releases("acme", "tool")
        asset = result["releases"][0]["assets"][0]
        destination = self.data / "resume.bin"
        part = destination.with_name(destination.name + ".part")
        part.write_bytes(ASSET_BYTES[:1000])
        client.download_asset(asset, destination)
        self.assertEqual(destination.read_bytes(), ASSET_BYTES)
        self.assertFalse(part.exists())

    def test_rate_limit(self):
        client = GitHubClient(self.settings)
        result = client.rate_limit()
        self.assertEqual(result["rate"]["remaining"], 58)
        self.assertFalse(result["authenticated"])

    def test_http_error(self):
        client = GitHubClient(self.settings)
        with self.assertRaises(GitHubError) as context:
            client._api_json("/not-found")
        self.assertEqual(context.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
