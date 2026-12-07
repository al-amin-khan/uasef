"""Coordinate local inception writers while keeping the portable JSON snapshot."""

from contextlib import closing, contextmanager
from functools import wraps
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import time


LOCK_FILE = "inception-lock.sqlite3"
LOCAL_IGNORES = (LOCK_FILE + "*", ".state-*.tmp")


def state_path(project):
    return Path(project).resolve() / ".uasef" / "state.json"


def require_state(target):
    if not target.is_file():
        raise ValueError(f"Not a UASEF project: {target.parent}. Run 'uasef init <path>' first.")


@contextmanager
def writer_lock(target, *, lock_name=LOCK_FILE, description="inception state"):
    target.parent.mkdir(parents=True, exist_ok=True)
    # SQLite releases the OS lock when the connection closes or the process dies.
    # This file holds no project state and must keep the same identity for all writers.
    try:
        connection = sqlite3.connect(target.with_name(lock_name), isolation_level=None, timeout=15)
    except sqlite3.Error as exc:
        raise ValueError(f"Cannot open {description} lock: {exc}") from exc
    with closing(connection) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as exc:
            if getattr(exc, "sqlite_errorname", None) == "SQLITE_BUSY" or str(exc) == "database is locked":
                raise ValueError(f"Another command is updating {description}. Retry when it finishes.") from exc
            raise ValueError(f"Cannot lock {description}: {exc}") from exc
        yield


def serialize_update(command):
    @wraps(command)
    def run(args):
        target = state_path(args.project)
        # Reject missing projects before creating the lock directory.
        require_state(target)
        with writer_lock(target):
            return command(args)

    return run


def write_json(path, data):
    content = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    atomic_write(path, content.replace("\n", os.linesep).encode("utf-8"))


def atomic_write(path, content, *, expected=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(
        mode="wb", dir=path.parent, prefix=".state-", suffix=".tmp", delete=False
    )
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(content)
            stream.flush()
            if os.name != "nt" and path.exists():
                os.fchmod(stream.fileno(), stat.S_IMODE(path.stat().st_mode))
            os.fsync(stream.fileno())
        # A Windows reader may briefly hold the destination without delete sharing.
        deadline = time.monotonic() + 1
        while True:
            try:
                if expected is not None and path.read_bytes() != expected:
                    raise ValueError(f"File changed during the update. Review it and retry: {path}")
                os.replace(temporary, path)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
    finally:
        temporary.unlink(missing_ok=True)
