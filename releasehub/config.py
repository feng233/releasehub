"""Environment configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .utils import parse_bool, parse_int

BASE_DIR = Path(__file__).resolve().parent.parent


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return parse_bool(value, default)


@dataclass
class Config:
    data_dir: Path
    web_dir: Path
    host: str = "0.0.0.0"
    port: int = 8080
    admin_password: str | None = None
    reset_password: bool = False
    auth_disabled: bool = False
    cookie_secure: bool = False
    scheduler_enabled: bool = True
    app_version: str = "1.3.1"
    log_level: str = "INFO"
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls, base_dir: Path | None = None) -> "Config":
        base = Path(base_dir) if base_dir else BASE_DIR
        data_dir = Path(os.environ.get("DATA_DIR", str(base / "data"))).expanduser()
        web_dir = Path(os.environ.get("WEB_DIR", str(base / "web"))).expanduser()
        try:
            port = parse_int(
                os.environ.get("PORT", "8080"), default=8080, minimum=1, maximum=65535,
                label="PORT",
            )
        except ValueError:
            port = 8080
        return cls(
            data_dir=data_dir,
            web_dir=web_dir,
            host=os.environ.get("HOST", "0.0.0.0"),
            port=port,
            admin_password=os.environ.get("ADMIN_PASSWORD") or None,
            reset_password=_env_bool("RESET_PASSWORD", False),
            auth_disabled=_env_bool("AUTH_DISABLED", False),
            cookie_secure=_env_bool("COOKIE_SECURE", False),
            scheduler_enabled=_env_bool("SCHEDULER_ENABLED", True),
            app_version=os.environ.get("APP_VERSION", "1.3.1"),
            log_level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        )
