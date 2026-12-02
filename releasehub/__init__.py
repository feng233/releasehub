"""ReleaseHub - self-hosted GitHub release monitor.

The package intentionally has no third-party runtime dependencies so it can be
deployed on small ARM boards with nothing but CPython.
"""

from __future__ import annotations

from .version import APP_NAME, APP_NAME_CN, VERSION

__all__ = ["APP_NAME", "APP_NAME_CN", "VERSION"]
