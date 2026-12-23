"""Smoke-test release bundles and atomically select a local deployment candidate."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
import zipfile

from . import managed_process, memory, release_bundle, worker_lock
from .opencode import _environment

LIMIT = 256 * 1024 * 1024


def metadata(report):
    if not isinstance(report, dict) or report.get("kind") != "application_verification":
        raise ValueError("Expected an application verification report")
    checks = report.get("checks")
    if (report.get("passed") is not True or report.get("unchanged") is not True
            or report.get("clean_install", "PASS") != "PASS"
            or not isinstance(checks, list) or not checks
            or any(not isinstance(c, dict) or c.get("status") != "PASS" or c.get("exit_code") != 0
                   for c in checks)):
        raise ValueError("A passing, unchanged verification report is required")
    bundle = report.get("bundle")
    if not isinstance(bundle, dict):
        raise ValueError("Report has no bundle")
    entry = {key: bundle.get(key) for key in ("sha256", "bytes", "files")}
    entry["commit"] = report.get("commit")
    validate(entry)
    return entry


def validate(entry):
    if (not isinstance(entry, dict) or not isinstance(entry.get("files"), list)
            or type(entry.get("bytes")) is not int or not 0 < entry["bytes"] <= LIMIT
            or not isinstance(entry.get("sha256"), str) or not isinstance(entry.get("commit"), str)
            or not re.fullmatch("[a-f0-9]{64}", entry["sha256"])
            or not re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}", entry["commit"])):
        raise ValueError("Invalid release identity or size")
    release_bundle.validate_files(entry["files"])


def checked_bytes(path, entry):
    validate(entry)
    if path.is_symlink() or not path.is_file() or path.stat().st_size != entry["bytes"]:
        raise ValueError("Missing or unexpected bundle")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != entry["sha256"]:
        raise ValueError("Release checksum mismatch")
    return content


def extract(content, entry, root):
    root.mkdir()
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if (archive.comment != entry["commit"].encode("ascii")
                    or sorted(archive.namelist()) != sorted(entry["files"])
                    or sum(i.file_size for i in archive.infolist()) > LIMIT
                    or any(not stat.S_ISREG(i.external_attr >> 16) for i in archive.infolist())):
                raise ValueError("Unexpected archive contents or commit")
            archive.extractall(root)
    except (zipfile.BadZipFile, NotImplementedError) as exc:
        raise ValueError("Invalid release archive") from exc


def rehearse(content, entry, argv, timeout):
    with tempfile.TemporaryDirectory(prefix="uasef-smoke-") as tmp:
        root = Path(tmp) / "app"
        extract(content, entry, root)
        env = _environment({}, "SMOKE", "release", "")
        code, error = managed_process.run(argv, root, env, timeout, Path(tmp) / "smoke.log")
        if code:
            raise ValueError(f"Smoke check failed ({code}). Release selection unchanged. {error}")


def atomic_write(path, content):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        # A concurrent reader can briefly block replacement on Windows.
        # Keep the previous file intact and bound the wait to 310 ms.
        for attempt in range(6):
            try:
                os.replace(temp, path)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32) or attempt == 5:
                    raise
                time.sleep(0.01 * 2 ** attempt)
    finally:
        temp.unlink(missing_ok=True)


def run(args):
    store = Path(args.store).resolve()
    pointer = store / "release.json"
    if args.operation != "promote" and not pointer.is_file():
        raise ValueError("No local release selection")
    with worker_lock.own(store, "release"):
        if pointer.is_symlink():
            raise ValueError("Unexpected release pointer")
        state = json.loads(pointer.read_text(encoding="utf-8")) if pointer.exists() else {}
        if not isinstance(state, dict):
            raise ValueError("Invalid release state")
        current = state.get("current")
        if current is not None:
            validate(current)
        if args.operation == "status":
            for key in ("current", "previous"):
                entry = state.get(key)
                if entry is not None:
                    validate(entry)
                    checked_bytes(store / (entry["sha256"] + ".zip"), entry)
            print(json.dumps(state, indent=2))
            return 0
        if not args.smoke or not 1 <= args.timeout <= 1800:
            raise ValueError("Specify a smoke command and a timeout between 1 and 1800 seconds")
        if args.operation == "promote":
            entry = metadata(json.loads(Path(args.report).read_text(encoding="utf-8-sig")))
            content = checked_bytes(Path(args.bundle), entry)
        else:
            entry = state.get("previous")
            if not entry:
                raise ValueError("No previous bundle for rollback")
            validate(entry)
            content = checked_bytes(store / (entry["sha256"] + ".zip"), entry)
        rehearse(content, entry, args.smoke, args.timeout)
        archive = store / (entry["sha256"] + ".zip")
        if archive.exists():
            checked_bytes(archive, entry)
        else:
            atomic_write(archive, content)
        if current != entry:
            state = {"current": entry, "previous": current, "operation": args.operation,
                     "selected_at": memory.stamp()}
            atomic_write(pointer, json.dumps(state, indent=2).encode("utf-8"))
        print(json.dumps(state, indent=2))
    return 0


def attach(sub):
    from . import deployment, supervisor, watch
    actions = sub.add_parser("release", help="Manage local checked release bundles").add_subparsers(
        dest="operation", required=True)
    supervisor.attach(actions)
    watch.attach(actions)
    deployment.attach(actions)
    for name in ("promote", "rollback", "status"):
        parser = actions.add_parser(name)
        parser.add_argument("--store", required=True, help="Dedicated release directory for this app")
        if name == "promote":
            parser.add_argument("--bundle", required=True)
            parser.add_argument("--report", required=True)
        if name != "status":
            parser.add_argument("--timeout", type=int, default=300)
            parser.add_argument("--smoke", nargs=argparse.REMAINDER, required=True,
                                help="Trusted command to run in a new install directory, put last")
        parser.set_defaults(func=run)
