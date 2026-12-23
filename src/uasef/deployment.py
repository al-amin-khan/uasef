"""Compare an HTTPS service to a verified release without changing the service."""
import hashlib
from http.client import HTTPSConnection, HTTPException
import json
from pathlib import Path
import secrets
import tempfile
import time

from . import memory, notifications, release, watch, worker_lock


def asset(url, route, expected):
    client = HTTPSConnection(url.hostname, url.port, timeout=5)
    try:
        client.request("GET", route, headers={"Accept-Encoding": "identity", "Connection": "close"})
        response = client.getresponse()
        if response.status != 200:
            return "http_error"
        length = response.getheader("Content-Length")
        if length is not None and length != str(len(expected)):
            return "asset_mismatch"
        return "matched" if response.read(len(expected) + 1) == expected else "asset_mismatch"
    except (OSError, HTTPException, ValueError):
        return "unreachable"
    finally:
        client.close()


def verify(args, state):
    url = watch.endpoint(args.origin)
    if url.scheme != "https":
        raise ValueError("Deployment verification requires HTTPS")
    state["origin"] = args.origin
    target = notifications.destination()[0] if args.test_notification else None
    if target and target.scheme != "https":
        raise ValueError("The test receiver must use HTTPS")
    report = json.loads(Path(args.report).read_text(encoding="utf-8-sig"))
    entry = release.metadata(report)
    supervision = report.get("supervision")
    if (report.get("clean_install") != "PASS" or not isinstance(supervision, dict)
            or supervision.get("status") != "PASS"):
        raise ValueError("A clean installation and supervision check are required")
    if (not 1 <= len(args.asset) <= 16 or len(set(args.asset)) != len(args.asset)
            or any(name not in entry["files"] or not name.startswith("public/") for name in args.asset)):
        raise ValueError("Select 1 to 16 distinct public files from the release")

    commit = entry["commit"]
    state.update(commit=commit, bundle_sha256=entry["sha256"])
    with tempfile.TemporaryDirectory(prefix="uasef-deployment-") as tmp:
        root = Path(tmp) / "app"
        release.extract(release.checked_bytes(Path(args.bundle), entry), entry, root)
        for name in [None, *args.asset, None]:
            start = time.monotonic()
            if name is None:
                row = {"path": "/health", "result": watch.check(url, commit)}
            else:
                route = "/" if name == "public/index.html" else name[len("public"):]
                expected = (root / name).read_bytes()
                row = {"path": route, "sha256": hashlib.sha256(expected).hexdigest(),
                       "result": asset(url, route, expected)}
            row["latency_ms"] = round((time.monotonic() - start) * 1000)
            state["checks"].append(row)
            if row["result"] not in ("healthy", "matched"):
                return row["result"]
    if target:
        event = {"id": state["run"], "status": "test", "reason": "deployment_verification",
                 "at": memory.stamp()}
        if not notifications.send(target, event, args.origin, commit):
            state["notification"] = "failed"
            return "notification_failed"
        state["notification"] = "accepted"
    return "verified"


def run(args):
    store = Path(args.store).resolve()
    path = store / "deployment.json"
    state = {"schema": 1, "run": secrets.token_hex(16), "started_at": memory.stamp(),
             "passed": False, "reason": "incomplete", "checks": [],
             "notification": "pending" if args.test_notification else "disabled"}
    with worker_lock.own(store, "deployment"):
        if path.is_symlink() or path in (Path(args.report).resolve(), Path(args.bundle).resolve()):
            raise ValueError("Use a dedicated deployment evidence directory")
        release.atomic_write(path, json.dumps(state).encode())
        try:
            state["reason"] = verify(args, state)
            state["passed"] = state["reason"] == "verified"
        except (ValueError, OSError):
            state["reason"] = "invalid_input"
            raise
        finally:
            if state["notification"] == "pending":
                state["notification"] = "skipped"
            state["finished_at"] = memory.stamp()
            release.atomic_write(path, json.dumps(state, indent=2).encode())
    print(json.dumps(state, indent=2))
    return 0 if state["passed"] else 1


def attach(actions):
    parser = actions.add_parser("verify-deployment", help="Check an HTTPS service against a release")
    for name in ("origin", "store", "report", "bundle"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--asset", action="append", required=True, help="Bundled public file, repeatable")
    parser.add_argument("--test-notification", action="store_true",
                        help="Send one test event to UASEF_WATCH_WEBHOOK after successful checks")
    parser.set_defaults(func=run)
