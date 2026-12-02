"""Threaded HTTP server and static file delivery."""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from .app import (
    ApiError,
    EmptyResponse,
    FileResponse,
    JsonResponse,
    ReleaseHubApp,
    Request,
)
from .auth import parse_cookies

LOGGER = logging.getLogger(__name__)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors 'none'"
    ),
}

_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class ReleaseHubServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, address: tuple[str, int], app: ReleaseHubApp):
        self.app = app
        self.web_dir = app.web_dir
        self._index_cache: tuple[float, bytes] | None = None
        self._index_lock = threading.Lock()
        super().__init__(address, ReleaseHubHandler)

    def index_bytes(self) -> bytes:
        path = self.web_dir / "index.html"
        mtime = path.stat().st_mtime
        with self._index_lock:
            if self._index_cache and self._index_cache[0] == mtime:
                return self._index_cache[1]
            data = path.read_bytes()
            self._index_cache = (mtime, data)
            return data

    def handle_error(self, request, client_address) -> None:
        """Client disconnects during keep-alive are normal; don't log tracebacks."""
        error = sys.exc_info()[1]
        if isinstance(
            error,
            (BrokenPipeError, ConnectionResetError, ConnectionAbortedError),
        ):
            return
        LOGGER.exception("Unhandled connection error from %s", client_address)


class ReleaseHubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ReleaseHub"
    sys_version = ""
    timeout = 120

    # ------------------------------------------------------------------ methods
    def do_GET(self) -> None:
        self._handle("GET")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_PATCH(self) -> None:
        self._handle("PATCH")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._common_headers()
        self.send_header("Allow", "GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ------------------------------------------------------------------- router
    def _handle(self, method: str) -> None:
        parsed = urlsplit(self.path)
        path = unquote(parsed.path)
        try:
            if path.startswith("/static/") or path in ("/favicon.svg", "/favicon.ico"):
                self._serve_static(path, method)
                return
            if path in ("/", "/index.html"):
                self._serve_index(method)
                return
            if not path.startswith("/api/") and path != "/healthz":
                self._send_text(404, "Not Found")
                return

            try:
                request = self._build_request(method, path, parsed.query)
                response = self.server.app.dispatch(request)
            except ApiError as exc:
                self._send_json(
                    exc.status, {"error": exc.message, "code": exc.code}
                )
                return
            self._send_response(response, method)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            LOGGER.exception("Unhandled HTTP error for %s %s", method, self.path)
            try:
                self._send_json(500, {"error": "服务器内部错误", "code": "internal"})
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

    def _build_request(self, method: str, path: str, query: str) -> Request:
        headers = {key.lower(): value for key, value in self.headers.items()}
        length_raw = headers.get("content-length")
        if headers.get("transfer-encoding"):
            raise ApiError(411, "不支持分块请求体")
        try:
            length = int(length_raw or 0)
        except ValueError:
            raise ApiError(400, "Content-Length 无效")
        if length < 0 or length > 2 * 1024 * 1024:
            raise ApiError(413, "请求体过大")
        body = self.rfile.read(length) if length else b""
        return Request(
            method=method,
            path=path,
            query=parse_qs(query, keep_blank_values=True),
            headers=headers,
            body=body,
            client_ip=self.client_address[0],
            cookies=parse_cookies(headers.get("cookie")),
        )

    def _send_response(self, response: Any, method: str) -> None:
        if isinstance(response, JsonResponse):
            self._send_json(response.status, response.payload, response.headers)
        elif isinstance(response, EmptyResponse):
            self.send_response(response.status)
            self._common_headers()
            self._extra_headers(response.headers)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif isinstance(response, FileResponse):
            self._send_file(response, method)
        else:
            raise TypeError(f"Unknown response type: {type(response)!r}")

    # -------------------------------------------------------------------- JSON
    def _send_json(
        self, status: int, payload: dict[str, Any], headers: dict[str, str] | None = None
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        self.send_response(status)
        self._common_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self._extra_headers(headers or {})
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_text(self, status: int, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self._common_headers()
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # ------------------------------------------------------------------- static
    def _serve_index(self, method: str) -> None:
        try:
            body = self.server.index_bytes()
        except OSError:
            self._send_text(500, "Web UI is missing")
            return
        self.send_response(200)
        self._common_headers()
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(body)

    def _serve_static(self, path: str, method: str) -> None:
        if path == "/favicon.ico":
            self.send_response(204)
            self._common_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/favicon.svg":
            relative = "favicon.svg"
        else:
            relative = path[len("/static/"):]
        try:
            target = (self.server.web_dir / "static" / relative).resolve()
        except OSError:
            self._send_text(404, "Not Found")
            return
        web_root = self.server.web_dir.resolve()
        if not target.is_file() or (target != web_root and web_root not in target.parents):
            self._send_text(404, "Not Found")
            return
        try:
            body = target.read_bytes()
        except OSError:
            self._send_text(404, "Not Found")
            return
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in (
            "application/javascript", "application/json"
        ):
            content_type += "; charset=utf-8"
        self.send_response(200)
        self._common_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(body)

    # -------------------------------------------------------------------- files
    def _send_file(self, response: FileResponse, method: str) -> None:
        path = response.path
        try:
            size = path.stat().st_size
            handle = open(path, "rb")
        except OSError:
            self._send_json(404, {"error": "文件不存在", "code": "not_found"})
            return
        with handle:
            start = 0
            end = size - 1
            status = response.status
            range_header = self.headers.get("Range")
            if range_header:
                match = _RANGE_RE.match(range_header.strip())
                if not match:
                    self._range_error(size)
                    return
                first, last = match.groups()
                if first:
                    start = int(first)
                    if last:
                        end = min(int(last), size - 1)
                elif last:
                    # Suffix range: the last N bytes.
                    suffix = int(last)
                    if suffix <= 0:
                        self._range_error(size)
                        return
                    start = max(0, size - suffix)
                    end = size - 1
                else:
                    self._range_error(size)
                    return
                if start > end or start >= size or size == 0:
                    self._range_error(size)
                    return
                status = 206
            length = max(0, end - start + 1) if size else 0
            self.send_response(status)
            self._common_headers()
            self.send_header("Content-Type", response.content_type)
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header(
                    "Content-Range", f"bytes {start}-{end}/{size}"
                )
            disposition = self._content_disposition(response.download_name)
            self.send_header("Content-Disposition", disposition)
            self.send_header("Cache-Control", "private, max-age=0")
            self._extra_headers(response.headers)
            self.end_headers()
            if method == "HEAD":
                return
            handle.seek(start)
            remaining = length
            try:
                while remaining > 0:
                    chunk = handle.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

    def _range_error(self, size: int) -> None:
        self.send_response(416)
        self._common_headers()
        self.send_header("Content-Range", f"bytes */{size}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    @staticmethod
    def _content_disposition(filename: str) -> str:
        ascii_name = (
            filename.encode("ascii", "replace").decode("ascii").replace('"', "_")
        )
        quoted = quote(filename, safe="")
        return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}"

    # ------------------------------------------------------------------ headers
    def _common_headers(self) -> None:
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)

    def _extra_headers(self, headers: dict[str, str]) -> None:
        for key, value in headers.items():
            self.send_header(key, value)

    # -------------------------------------------------------------------- logs
    def log_message(self, fmt: str, *args: Any) -> None:
        LOGGER.debug("%s - %s", self.address_string(), fmt % args)


def make_server(app: ReleaseHubApp) -> ReleaseHubServer:
    return ReleaseHubServer((app.config.host, app.config.port), app)
