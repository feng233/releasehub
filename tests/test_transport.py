from __future__ import annotations

import http.server
import select
import socket
import socketserver
import ssl
import threading
import unittest
from pathlib import Path

from releasehub.transport import HttpClient, ProxyConfig

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class _BodyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/ping")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b"pong" * 100
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _LocalTLSServer:
    def __init__(self):
        self.server = _ThreadingHTTPServer(("127.0.0.1", 0), _BodyHandler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(
            str(FIXTURES / "localhost.crt"), str(FIXTURES / "localhost.key")
        )
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class _RelayMixin:
    @staticmethod
    def _relay(left: socket.socket, right: socket.socket) -> None:
        sockets = [left, right]
        try:
            while True:
                readable, _, _ = select.select(sockets, [], [], 10)
                if not readable:
                    return
                for source in readable:
                    data = source.recv(65536)
                    if not data:
                        return
                    target = right if source is left else left
                    target.sendall(data)
        except OSError:
            return


class _HTTPProxyHandler(socketserver.BaseRequestHandler, _RelayMixin):
    def handle(self):
        self.request.settimeout(10)
        buffer = b""
        while b"\r\n\r\n" not in buffer:
            chunk = self.request.recv(4096)
            if not chunk:
                return
            buffer += chunk
        first_line = buffer.split(b"\r\n", 1)[0].decode("latin-1")
        parts = first_line.split()
        if len(parts) < 2 or parts[0].upper() != "CONNECT":
            self.request.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
            return
        host, _, port_text = parts[1].rpartition(":")
        host = host.strip("[]")
        try:
            upstream = socket.create_connection((host, int(port_text)), timeout=10)
        except OSError:
            self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            return
        try:
            self.request.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            self._relay(self.request, upstream)
        finally:
            upstream.close()


class _SOCKS5ProxyHandler(socketserver.BaseRequestHandler, _RelayMixin):
    def _read_exact(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self.request.recv(n - len(data))
            if not chunk:
                raise OSError("closed")
            data += chunk
        return data

    def handle(self):
        self.request.settimeout(10)
        try:
            version, count = self._read_exact(2)
            if version != 5:
                return
            self._read_exact(count)
            self.request.sendall(b"\x05\x00")
            header = self._read_exact(4)
            if header[0] != 5 or header[1] != 1:
                return
            atyp = header[3]
            if atyp == 1:
                host = socket.inet_ntoa(self._read_exact(4))
            elif atyp == 3:
                length = self._read_exact(1)[0]
                host = self._read_exact(length).decode("idna")
            elif atyp == 4:
                host = socket.inet_ntop(socket.AF_INET6, self._read_exact(16))
            else:
                return
            port = int.from_bytes(self._read_exact(2), "big")
            upstream = socket.create_connection((host, port), timeout=10)
            self.request.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            try:
                self._relay(self.request, upstream)
            finally:
                upstream.close()
        except OSError:
            return


class _ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


class _ProxyServer:
    def __init__(self, handler):
        self.server = _ThreadingTCPServer(("127.0.0.1", 0), handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class TransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tls = _LocalTLSServer()
        cls.http_proxy = _ProxyServer(_HTTPProxyHandler)
        cls.socks_proxy = _ProxyServer(_SOCKS5ProxyHandler)

    @classmethod
    def tearDownClass(cls):
        for server in (cls.http_proxy, cls.socks_proxy, cls.tls):
            server.close()

    def client(self, proxy=None):
        return HttpClient(proxy=proxy, timeout=8, verify_tls=False)

    def get(self, proxy=None, path="/ping"):
        url = f"https://localhost:{self.tls.port}{path}"
        with self.client(proxy).request("GET", url) as response:
            self.assertEqual(response.status, 200)
            return response.read().decode()

    def test_direct_https(self):
        self.assertEqual(len(self.get()), 400)

    def test_http_connect_proxy(self):
        proxy = ProxyConfig("http", "127.0.0.1", self.http_proxy.port)
        self.assertEqual(len(self.get(proxy)), 400)

    def test_socks5_proxy(self):
        proxy = ProxyConfig("socks5h", "127.0.0.1", self.socks_proxy.port)
        self.assertEqual(len(self.get(proxy)), 400)

    def test_redirect(self):
        self.assertEqual(len(self.get(path="/redirect")), 400)


if __name__ == "__main__":
    unittest.main()
