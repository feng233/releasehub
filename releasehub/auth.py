"""Password hashing, signed cookie sessions and login throttling."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections import defaultdict, deque
from http.cookies import SimpleCookie
from typing import Deque

PBKDF2_ITERATIONS = 260_000
SESSION_MAX_AGE = 30 * 24 * 3600
COOKIE_NAME = "releasehub_session"


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return (
        f"pbkdf2_sha256${PBKDF2_ITERATIONS}$"
        f"{_b64encode(salt)}${_b64encode(digest)}"
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, iterations, salt_b64, digest_b64 = (stored or "").split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        salt = _b64decode(salt_b64)
        expected = _b64decode(digest_b64)
        actual = hashlib.pbkdf2_hmac(
            "sha256", (password or "").encode("utf-8"), salt, int(iterations)
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def password_fingerprint(stored_hash: str) -> str:
    """Short value embedded in sessions so password changes revoke sessions."""
    return hashlib.sha256((stored_hash or "").encode("utf-8")).hexdigest()[:16]


def parse_cookies(header: str | None) -> dict[str, str]:
    if not header:
        return {}
    cookie = SimpleCookie()
    try:
        cookie.load(header)
    except Exception:  # malformed cookies should never crash a request
        return {}
    return {key: morsel.value for key, morsel in cookie.items()}


class SessionManager:
    """Stateless, HMAC-signed session cookies."""

    def __init__(self, secret: bytes, *, secure: bool = False, max_age: int = SESSION_MAX_AGE):
        self.secret = secret
        self.secure = secure
        self.max_age = max_age

    def _sign(self, payload: str) -> str:
        return _b64encode(
            hmac.new(self.secret, payload.encode("ascii"), hashlib.sha256).digest()
        )

    def issue(self, password_hash: str) -> str:
        now = int(time.time())
        payload = _b64encode(
            json.dumps(
                {
                    "v": 1,
                    "iat": now,
                    "exp": now + self.max_age,
                    "pv": password_fingerprint(password_hash),
                },
                separators=(",", ":"),
            ).encode("utf-8")
        )
        return f"{payload}.{self._sign(payload)}"

    def verify(self, token: str | None, password_hash: str) -> bool:
        if not token or "." not in token:
            return False
        payload, signature = token.rsplit(".", 1)
        expected = self._sign(payload)
        if not hmac.compare_digest(signature, expected):
            return False
        try:
            data = json.loads(_b64decode(payload))
        except Exception:
            # A malformed cookie must simply be treated as unauthenticated.
            return False
        if data.get("v") != 1:
            return False
        if int(data.get("exp", 0)) < int(time.time()):
            return False
        return hmac.compare_digest(
            str(data.get("pv", "")), password_fingerprint(password_hash)
        )

    def cookie_header(self, token: str) -> str:
        parts = [
            f"{COOKIE_NAME}={token}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={self.max_age}",
        ]
        if self.secure:
            parts.append("Secure")
        return "; ".join(parts)

    def clear_cookie_header(self) -> str:
        parts = [
            f"{COOKIE_NAME}=",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            "Max-Age=0",
        ]
        if self.secure:
            parts.append("Secure")
        return "; ".join(parts)


class LoginRateLimiter:
    """Small in-memory failed-login limiter (per client address)."""

    def __init__(self, *, attempts: int = 8, window: int = 300):
        self.attempts = attempts
        self.window = window
        self._events: dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _trim(self, key: str, now: float) -> Deque[float]:
        events = self._events[key]
        cutoff = now - self.window
        while events and events[0] < cutoff:
            events.popleft()
        return events

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._trim(key, time.time())) >= self.attempts

    def retry_after(self, key: str) -> int:
        with self._lock:
            events = self._trim(key, time.time())
            if len(events) < self.attempts:
                return 0
            return max(1, int(self.window - (time.time() - events[0])))

    def fail(self, key: str) -> None:
        with self._lock:
            self._trim(key, time.time()).append(time.time())

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)
