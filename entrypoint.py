#!/usr/bin/env python3
"""Container entrypoint: fix /data ownership and drop root privileges.

The base image only needs CPython and its CA bundle.  Keeping this logic in
Python avoids installing gosu/tini with apt, which makes builds much faster and
smaller on small ARM boards.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        print(f"ERROR: {name} must be a numeric id (got {raw!r})", flush=True)
        raise SystemExit(1)
    if value < 0 or value > 2_147_483_647:
        print(f"ERROR: {name} is out of range", flush=True)
        raise SystemExit(1)
    return value


def chown_tree(root: Path, uid: int, gid: int) -> None:
    """Best-effort recursive chown that never follows symlinks."""
    try:
        os.chown(root, uid, gid)
    except OSError as exc:
        print(f"WARNING: cannot chown {root}: {exc}", flush=True)
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            path = Path(directory) / name
            try:
                os.chown(path, uid, gid, follow_symlinks=False)
            except OSError as exc:
                print(f"WARNING: cannot chown {path}: {exc}", flush=True)


def main() -> None:
    data_dir = Path(os.environ.get("DATA_DIR", "/data")).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)

    puid = env_int("PUID", 1000)
    pgid = env_int("PGID", 1000)
    force = os.environ.get("FORCE_CHOWN", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }

    if os.geteuid() == 0:
        marker = data_dir / f".releasehub-owner-{puid}-{pgid}"
        try:
            top = data_dir.stat()
            wrong_owner = top.st_uid != puid or top.st_gid != pgid
        except OSError:
            wrong_owner = True
        if force or wrong_owner or not marker.exists():
            print(f"Preparing {data_dir} for uid={puid} gid={pgid} ...", flush=True)
            chown_tree(data_dir, puid, pgid)
            try:
                marker.touch(exist_ok=True)
                os.chown(marker, puid, pgid)
            except OSError as exc:
                print(f"WARNING: cannot write ownership marker: {exc}", flush=True)

        os.environ.setdefault("HOME", "/tmp")
        try:
            os.setgroups([])
            os.setgid(pgid)
            os.setuid(puid)
        except OSError as exc:
            print(f"ERROR: cannot drop privileges to {puid}:{pgid}: {exc}", flush=True)
            print("Run the container with --user matching the data owner, or fix PUID/PGID.", flush=True)
            raise SystemExit(1)
        print(f"Running as uid={os.getuid()} gid={os.getgid()}", flush=True)
    elif os.getuid() != puid or os.getgid() != pgid:
        print(
            f"WARNING: container user is {os.getuid()}:{os.getgid()}, "
            f"but PUID/PGID is {puid}:{pgid}; cannot change ids without root",
            flush=True,
        )

    if len(sys.argv) < 2:
        raise SystemExit("No command supplied")
    try:
        os.execvp(sys.argv[1], sys.argv[1:])
    except OSError as exc:
        print(f"ERROR: cannot execute {sys.argv[1]}: {exc}", flush=True)
        raise SystemExit(127)


if __name__ == "__main__":
    main()
