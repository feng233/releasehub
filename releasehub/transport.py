"""Minimal HTTPS client with HTTP CONNECT and SOCKS proxy support.

Only the standard library is used.  The implementation deliberately supports
just the pieces ReleaseHub needs: GET requests, redirects and streamed bodies.
"""

from __future__ import annotations

import base64
import http.client
import ipaddress
import socket
import ssl
import struct
from dataclasses import dataclass, field
from typing import BinaryIO, Iterator
from urllib.parse import unquote, urljoin, urlsplit

from .utils import parse_bool


class TransportError(Exception):
    """A network/proxy error with a message that is safe to show in the UI."""


DEFAULT_PORTS = {
    "http": 8080,
    "https": 443,
    "socks5": 1080,
    "socks5h": 1080,
    "socks4": 1080,
    "socks4a": 1080,
}


@dataclass(frozen=True)
class ProxyConfig:
    scheme: str
    host: str
    port: int
    username: str = ""
    password: str = ""
    raw: str = ""

    @property
    def label(self) -> str:
        return f"{self.scheme}://{self.host}:{self.port}"

    @property
    def has_auth(self) -> bool:
        return bool(self.username or self.password)


def parse_proxy(settings: dict) -> ProxyConfig | None:
    """Build a ProxyConfig from persisted settings.

    Supported schemes: ``http`` (CONNECT), ``socks5``/``socks5h`` and
    ``socks4``/``socks4a``.
    """
    enabled = parse_bool(settings.get("proxy_enabled"), False)
    raw = str(settings.get("proxy_url") or "").strip()
    if not enabled:
        return None
    if not raw:
        raise TransportError("已启用代理，但代理地址为空")

    candidate = raw if "://" in raw else "http://" + raw
    parsed = urlsplit(candidate)
    scheme = (parsed.scheme or "").lower()
    if scheme not in DEFAULT_PORTS:
        raise TransportError(
            "不支持的代理协议，请使用 http://、socks5://、socks5h:// 或 socks4://"
        )
    if scheme == "https":
        raise TransportError("暂不支持 HTTPS 代理，请使用 http:// 代理地址")
    try:
        host = parsed.hostname
        port = parsed.port or DEFAULT_PORTS[scheme]
    except ValueError:
        raise TransportError("代理地址格式不正确（端口无效）")
    if not host:
        raise TransportError("代理地址格式不正确（缺少主机名）")
    if not 1 <= int(port) <= 65535:
        raise TransportError("代理端口必须在 1-65535 之间")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise TransportError("代理地址不能包含路径或查询参数")

    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    explicit_user = str(settings.get("proxy_username") or "")
    explicit_pass = str(settings.get("proxy_password") or "")
    if explicit_user:
        username = explicit_user
    if explicit_pass:
        password = explicit_pass
    return ProxyConfig(
        scheme=scheme, host=host, port=int(port),
        username=username, password=password, raw=raw,
    )


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    chunks: list[bytes] = []
    remaining = count
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise TransportError("SOCKS 代理连接被提前关闭")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _resolve_ipv4(host: str, port: int) -> bytes:
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise TransportError(f"无法解析目标主机 {host}: {exc}") from exc
    if not infos:
        raise TransportError(f"无法解析目标主机 {host}")
    return socket.inet_aton(infos[0][4][0])


def _socks5_connect(
    sock: socket.socket, host: str, port: int, proxy: ProxyConfig
) -> None:
    methods = b"\x00\x02" if proxy.has_auth else b"\x00"
    sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
    reply = _recv_exact(sock, 2)
    if reply[0] != 0x05:
        raise TransportError("SOCKS5 代理响应无效")
    method = reply[1]
    if method == 0xFF:
        raise TransportError("SOCKS5 代理拒绝认证方式")
    if method == 0x02:
        user = proxy.username.encode("utf-8")
        password = proxy.password.encode("utf-8")
        if len(user) > 255 or len(password) > 255:
            raise TransportError("SOCKS5 用户名或密码过长")
        sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(password)]) + password)
        auth_reply = _recv_exact(sock, 2)
        if auth_reply[1] != 0x00:
            raise TransportError("SOCKS5 代理认证失败，请检查用户名和密码")

    remote_dns = proxy.scheme == "socks5h"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None

    if ip is not None:
        atyp = b"\x01" if ip.version == 4 else b"\x04"
        address = ip.packed
    elif remote_dns:
        encoded = host.encode("idna")
        if len(encoded) > 255:
            raise TransportError("目标主机名过长")
        atyp = b"\x03"
        address = bytes([len(encoded)]) + encoded
    else:
        atyp = b"\x01"
        address = _resolve_ipv4(host, port)

    request = b"\x05\x01\x00" + atyp + address + struct.pack("!H", port)
    sock.sendall(request)
    header = _recv_exact(sock, 4)
    if header[0] != 0x05:
        raise TransportError("SOCKS5 代理响应无效")
    if header[1] != 0x00:
        reasons = {
            1: "代理服务器内部错误",
            2: "代理规则不允许该连接",
            3: "网络不可达",
            4: "目标主机不可达",
            5: "目标拒绝连接",
            6: "TTL 过期",
            7: "代理不支持该命令",
            8: "代理不支持该地址类型",
        }
        raise TransportError(f"SOCKS5 连接失败：{reasons.get(header[1], '未知错误')}")
    atyp = header[3]
    if atyp == 0x01:
        _recv_exact(sock, 4 + 2)
    elif atyp == 0x04:
        _recv_exact(sock, 16 + 2)
    elif atyp == 0x03:
        length = _recv_exact(sock, 1)[0]
        _recv_exact(sock, length + 2)
    else:
        raise TransportError("SOCKS5 代理返回了无效地址类型")


def _socks4_connect(
    sock: socket.socket, host: str, port: int, proxy: ProxyConfig
) -> None:
    remote_dns = proxy.scheme == "socks4a"
    try:
        ip = ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError:
        if remote_dns:
            ip = ipaddress.IPv4Address("0.0.0.1")
        else:
            ip = ipaddress.IPv4Address(_resolve_ipv4(host, port))

    user = proxy.username.encode("utf-8") if proxy.username else b""
    request = b"\x04\x01" + struct.pack("!H", port) + ip.packed + user + b"\x00"
    if remote_dns and str(ip) == "0.0.0.1":
        request += host.encode("idna") + b"\x00"
    sock.sendall(request)
    reply = _recv_exact(sock, 8)
    if reply[0] not in (0x00, 0x04) or reply[1] != 0x5A:
        raise TransportError("SOCKS4 代理连接失败，目标不可达")


def _http_connect(sock: socket.socket, host: str, port: int, proxy: ProxyConfig) -> None:
    target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    lines = [
        f"CONNECT {target} HTTP/1.1",
        f"Host: {target}",
        "Proxy-Connection: Keep-Alive",
        "User-Agent: ReleaseHub/1.0",
    ]
    if proxy.has_auth:
        token = base64.b64encode(
            f"{proxy.username}:{proxy.password}".encode("utf-8")
        ).decode("ascii")
        lines.append(f"Proxy-Authorization: Basic {token}")
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
    buffer = b""
    while b"\r\n\r\n" not in buffer:
        chunk = sock.recv(4096)
        if not chunk:
            raise TransportError("HTTP 代理在建立隧道时断开连接")
        buffer += chunk
        if len(buffer) > 65536:
            raise TransportError("HTTP 代理响应头过长")
    header = buffer.split(b"\r\n\r\n", 1)[0]
    status_line = header.split(b"\r\n", 1)[0].decode("latin-1", "replace")
    parts = status_line.split()
    if len(parts) < 2 or not parts[1].isdigit():
        raise TransportError("HTTP 代理响应无效")
    status = int(parts[1])
    if status == 407:
        raise TransportError("HTTP 代理要求认证，请检查用户名和密码")
    if status != 200:
        raise TransportError(f"HTTP 代理拒绝建立隧道（HTTP {status}）")


def open_target_socket(
    host: str, port: int, proxy: ProxyConfig | None, timeout: float
) -> socket.socket:
    if proxy is None:
        try:
            return socket.create_connection((host, port), timeout=timeout)
        except socket.gaierror as exc:
            raise TransportError(f"无法解析 {host}: {exc}") from exc
        except OSError as exc:
            raise TransportError(f"无法连接 {host}:{port}: {exc}") from exc

    try:
        sock = socket.create_connection((proxy.host, proxy.port), timeout=timeout)
    except socket.gaierror as exc:
        raise TransportError(f"无法解析代理服务器 {proxy.host}: {exc}") from exc
    except OSError as exc:
        raise TransportError(f"无法连接代理服务器 {proxy.host}:{proxy.port}: {exc}") from exc

    try:
        sock.settimeout(timeout)
        if proxy.scheme == "http":
            _http_connect(sock, host, port, proxy)
        elif proxy.scheme in ("socks5", "socks5h"):
            _socks5_connect(sock, host, port, proxy)
        elif proxy.scheme in ("socks4", "socks4a"):
            _socks4_connect(sock, host, port, proxy)
        else:
            raise TransportError("不支持的代理协议")
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise
    return sock


class _TunnelHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self,
        host: str,
        port: int,
        *,
        proxy: ProxyConfig | None,
        timeout: float,
        context: ssl.SSLContext,
    ):
        super().__init__(host, port, timeout=timeout, context=context)
        self._proxy = proxy

    def connect(self) -> None:
        raw = open_target_socket(self.host, self.port, self._proxy, self.timeout or 60)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class _TunnelHTTPConnection(http.client.HTTPConnection):
    def __init__(
        self, host: str, port: int, *, proxy: ProxyConfig | None, timeout: float
    ):
        super().__init__(host, port, timeout=timeout)
        self._proxy = proxy

    def connect(self) -> None:
        self.sock = open_target_socket(self.host, self.port, self._proxy, self.timeout or 60)


@dataclass
class HttpResponse:
    status: int
    reason: str
    headers: dict[str, str]
    url: str
    _connection: http.client.HTTPConnection = field(repr=False)
    _response: http.client.HTTPResponse = field(repr=False)
    _closed: bool = field(default=False, repr=False)

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)

    @property
    def content_length(self) -> int | None:
        value = self.header("content-length")
        if not value:
            return None
        try:
            return int(value)
        except ValueError:
            return None

    def read(self, max_bytes: int = 16 * 1024 * 1024) -> bytes:
        try:
            data = self._response.read(max_bytes + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise TransportError(f"读取响应失败: {exc}") from exc
        if len(data) > max_bytes:
            raise TransportError("响应体过大")
        return data

    def iter_bytes(self, chunk_size: int = 256 * 1024) -> Iterator[bytes]:
        try:
            while True:
                chunk = self._response.read(chunk_size)
                if not chunk:
                    break
                yield chunk
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise TransportError(f"下载连接中断: {exc}") from exc

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._response.close()
        finally:
            try:
                self._connection.close()
            except OSError:
                pass

    def __enter__(self) -> "HttpResponse":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


class HttpClient:
    def __init__(
        self,
        *,
        proxy: ProxyConfig | None = None,
        timeout: float = 60.0,
        user_agent: str = "ReleaseHub/1.0",
        verify_tls: bool = True,
    ):
        self.proxy = proxy
        self.timeout = timeout
        self.user_agent = user_agent
        self.context = ssl.create_default_context()
        if not verify_tls:
            self.context.check_hostname = False
            self.context.verify_mode = ssl.CERT_NONE

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        redirects: int = 6,
    ) -> HttpResponse:
        current = url
        request_headers = {"User-Agent": self.user_agent}
        if headers:
            request_headers.update({k: v for k, v in headers.items() if v is not None})
        original_host = (urlsplit(url).hostname or "").lower()

        for _ in range(redirects + 1):
            parsed = urlsplit(current)
            if parsed.scheme not in ("http", "https"):
                raise TransportError("仅支持 HTTP/HTTPS 地址")
            host = parsed.hostname
            if not host:
                raise TransportError("无效的请求地址")
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if parsed.scheme == "http":
                if self.proxy is not None:
                    raise TransportError("通过代理仅支持 HTTPS 目标地址")
                conn: http.client.HTTPConnection = _TunnelHTTPConnection(
                    host, port, proxy=None, timeout=self.timeout
                )
            else:
                conn = _TunnelHTTPSConnection(
                    host, port, proxy=self.proxy, timeout=self.timeout,
                    context=self.context,
                )
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            try:
                conn.request(method, path, headers=request_headers)
                response = conn.getresponse()
            except ssl.SSLCertVerificationError as exc:
                conn.close()
                raise TransportError(f"TLS 证书验证失败: {exc}") from exc
            except ssl.SSLError as exc:
                conn.close()
                raise TransportError(f"TLS 连接失败: {exc}") from exc
            except socket.timeout as exc:
                conn.close()
                raise TransportError("连接超时，请检查网络或代理设置") from exc
            except (OSError, http.client.HTTPException) as exc:
                conn.close()
                raise TransportError(f"网络请求失败: {exc}") from exc

            status = response.status
            if status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location:
                    return HttpResponse(
                        status, response.reason,
                        {k.lower(): v for k, v in response.getheaders()},
                        current, conn, response,
                    )
                try:
                    response.read(1024 * 1024)
                except Exception:
                    pass
                conn.close()
                new_url = urljoin(current, location)
                new_host = (urlsplit(new_url).hostname or "").lower()
                if new_host != original_host:
                    request_headers.pop("Authorization", None)
                    request_headers.pop("authorization", None)
                    request_headers.pop("Cookie", None)
                    request_headers.pop("cookie", None)
                current = new_url
                if status == 303 and method != "HEAD":
                    method = "GET"
                continue

            return HttpResponse(
                status, response.reason,
                {k.lower(): v for k, v in response.getheaders()},
                current, conn, response,
            )

        raise TransportError("重定向次数过多")
