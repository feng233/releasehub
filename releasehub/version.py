"""Application identity and version information."""

from __future__ import annotations

import os

APP_NAME = "ReleaseHub"
APP_NAME_CN = "版本港"
VERSION = os.environ.get("APP_VERSION", "1.2.1")
USER_AGENT = f"ReleaseHub/{VERSION} (+https://github.com/)"
