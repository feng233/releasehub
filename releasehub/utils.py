"""Small helpers shared by the server, scheduler and tests."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence
from urllib.parse import urlparse

_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_UNSAFE_FILE_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    """UTC timestamp in a stable, lexicographically sortable format."""
    return utcnow().replace(microsecond=0).isoformat().replace("+00:00", "Z")


def iso_from_ts(value: float | int | None) -> str | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(float(value), timezone.utc).replace(
            microsecond=0
        ).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OSError):
        return None


def ts_from_iso(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def parse_repo_input(raw: str) -> tuple[str, str]:
    """Parse ``owner/repo``, a GitHub URL or a git@ URL.

    Raises ``ValueError`` with a user-facing Chinese message.
    """
    text = (raw or "").strip()
    if not text:
        raise ValueError("请输入 GitHub 仓库，例如 owner/repo")

    # git@github.com:owner/repo.git
    git_match = re.match(
        r"^(?:git@)?github\.com[:/]([^/\s]+)/([^/\s#?]+?)(?:\.git)?/?$",
        text,
        re.IGNORECASE,
    )
    if git_match:
        return _validate_repo(git_match.group(1), git_match.group(2))

    if "github.com/" in text.lower() or text.lower().startswith("www.github.com"):
        candidate = text
        if not re.match(r"^[a-z][a-z0-9+.-]*://", candidate, re.IGNORECASE):
            candidate = "https://" + candidate.lstrip("/")
        parsed = urlparse(candidate)
        if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
            raise ValueError("只支持 github.com 上的仓库")
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) < 2:
            raise ValueError("GitHub 地址中缺少仓库名")
        return _validate_repo(parts[0], parts[1])

    if text.count("/") == 1:
        owner, repo = text.split("/", 1)
        return _validate_repo(owner, repo)

    raise ValueError("格式不正确，请输入 owner/repo 或 GitHub 仓库链接")


def _validate_repo(owner: str, repo: str) -> tuple[str, str]:
    owner = owner.strip()
    repo = repo.strip()
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if not _OWNER_RE.match(owner):
        raise ValueError("GitHub 用户名格式不正确")
    if not _REPO_RE.match(repo) or repo in {".", ".."}:
        raise ValueError("GitHub 仓库名格式不正确")
    return owner, repo


def split_patterns(value: str | None) -> list[str]:
    if not value:
        return []
    parts = re.split(r"[\n,;]+", value)
    return [p.strip().lower() for p in parts if p.strip()]


def filter_assets(
    assets: Sequence[dict[str, Any]], include: str | None, exclude: str | None
) -> list[dict[str, Any]]:
    """Filter GitHub assets by shell-style glob patterns."""
    includes = split_patterns(include)
    excludes = split_patterns(exclude)

    def matches(name: str, pattern: str) -> bool:
        return fnmatch.fnmatchcase(name.lower(), pattern)

    result: list[dict[str, Any]] = []
    for asset in assets:
        name = str(asset.get("name") or "")
        if not name:
            continue
        if includes and not any(matches(name, p) for p in includes):
            continue
        if excludes and any(matches(name, p) for p in excludes):
            continue
        result.append(asset)
    return result


def sanitize_filename(name: str, fallback: str = "asset.bin", max_length: int = 160) -> str:
    """Return a safe single path component suitable for Linux and Windows."""
    name = (name or "").strip()
    name = name.replace("\\", "/").split("/")[-1]
    name = _UNSAFE_FILE_CHARS.sub("_", name)
    name = name.strip(" .")
    if not name:
        name = fallback
    stem, dot, suffix = name.rpartition(".")
    if dot and stem and len(suffix) <= 20:
        stem = stem[: max(1, max_length - len(suffix) - 1)]
        name = f"{stem}.{suffix}"
    else:
        name = name[:max_length]
    if name.upper().split(".")[0] in _WINDOWS_RESERVED:
        name = "_" + name
    return name or fallback


def unique_name(name: str, used: set[str]) -> str:
    """Make a filename unique inside one directory, case-insensitively."""
    candidate = sanitize_filename(name)
    base, dot, suffix = candidate.rpartition(".")
    if not dot:
        base, suffix = candidate, ""
    counter = 2
    while candidate.lower() in used:
        candidate = f"{base}-{counter}{'.' + suffix if suffix else ''}"
        counter += 1
    used.add(candidate.lower())
    return candidate


def sha256_file(path: str | os.PathLike[str], chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def mask_secret(value: str | None) -> str:
    if not value:
        return ""
    value = str(value)
    if len(value) <= 4:
        return "••••"
    return "••••" + value[-4:]


def format_bytes(value: int | float | None) -> str:
    number = float(value or 0)
    units = ["B", "KB", "MB", "GB", "TB"]
    index = 0
    while number >= 1024 and index < len(units) - 1:
        number /= 1024
        index += 1
    if index == 0:
        return f"{int(number)} {units[index]}"
    return f"{number:.1f} {units[index]}"


def parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y"}


def parse_int(
    value: Any,
    *,
    default: int,
    minimum: int | None = None,
    maximum: int | None = None,
    label: str = "数值",
) -> int:
    if value is None or value == "":
        result = default
    else:
        try:
            result = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{label}必须是整数")
    if minimum is not None and result < minimum:
        raise ValueError(f"{label}不能小于 {minimum}")
    if maximum is not None and result > maximum:
        raise ValueError(f"{label}不能大于 {maximum}")
    return result


def ensure_within(base: Path, candidate: Path) -> Path:
    """Resolve ``candidate`` and ensure it stays below ``base``."""
    base_resolved = base.resolve()
    candidate_resolved = candidate.resolve()
    if candidate_resolved != base_resolved and base_resolved not in candidate_resolved.parents:
        raise ValueError("非法文件路径")
    return candidate_resolved


def safe_unlink(path: Path) -> None:
    try:
        if path.is_file() or path.is_symlink():
            path.unlink()
    except OSError:
        pass


def safe_rmtree(path: Path) -> None:
    import shutil

    try:
        shutil.rmtree(path)
    except OSError:
        pass


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def utc_stamp_for_filename() -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime())


def truncate(text: str | None, length: int = 240) -> str:
    text = text or ""
    if len(text) <= length:
        return text
    return text[: max(0, length - 1)] + "…"


def iter_chunks(data: bytes, size: int = 64 * 1024) -> Iterable[bytes]:
    for offset in range(0, len(data), size):
        yield data[offset : offset + size]
