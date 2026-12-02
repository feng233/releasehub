"""Create release archives without external tools."""

from __future__ import annotations

import os
import tarfile
import zipfile
from pathlib import Path

ARCHIVE_FORMATS = {"zip": ".zip", "tar.gz": ".tar.gz"}


def archive_extension(fmt: str) -> str:
    if fmt not in ARCHIVE_FORMATS:
        raise ValueError("不支持的压缩格式")
    return ARCHIVE_FORMATS[fmt]


def build_archive(
    source_dir: str | Path,
    destination: str | Path,
    fmt: str,
    compression_level: int = 6,
) -> None:
    """Compress all regular files directly inside ``source_dir``.

    The archive is written to a temporary file first and atomically renamed, so
    a failed archive never replaces a good previous one.
    """
    source = Path(source_dir)
    dest = Path(destination)
    if fmt not in ARCHIVE_FORMATS:
        raise ValueError("不支持的压缩格式")
    level = max(0, min(9, int(compression_level)))
    files = sorted(
        (path for path in source.rglob("*") if path.is_file()),
        key=lambda path: path.relative_to(source).as_posix().lower(),
    )
    if not files:
        raise ValueError("没有可压缩的文件")

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    part.unlink(missing_ok=True)
    try:
        if fmt == "zip":
            compression = zipfile.ZIP_STORED if level == 0 else zipfile.ZIP_DEFLATED
            with zipfile.ZipFile(
                part, "w", compression=compression, compresslevel=level, allowZip64=True
            ) as archive:
                for path in files:
                    archive.write(path, arcname=path.relative_to(source).as_posix())
        else:
            with tarfile.open(part, "w:gz", compresslevel=level) as archive:
                for path in files:
                    archive.add(
                        path,
                        arcname=path.relative_to(source).as_posix(),
                        recursive=False,
                    )
        os.replace(part, dest)
    except Exception:
        part.unlink(missing_ok=True)
        raise


def archive_mime(fmt: str) -> str:
    return "application/zip" if fmt == "zip" else "application/gzip"
