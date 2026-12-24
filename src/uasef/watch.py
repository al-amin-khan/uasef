"""Read-only health checks for a running deployment independent of its launcher."""
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlsplit

from . import memory, notifications, release, worker_lock


def endpoint(origin):
    if len(origin) > 512 or any(ord(c) <= 32 for c in origin):
        raise ValueError("Invalid origin")
    url = urlsplit(origin)
    if (not url.hostname or url.username is not None or url.password is not None
            or url.path not in ("", "/") or url.query or url.fragment or url.port == 0
            or not re.fullmatch(r"[a-zA-Z0-9.-]+", url.hostname)
            or not (url.scheme == "https" or (url.scheme == "http" and url.hostname == "127.0.0.1"))):
        raise ValueError("Use an HTTPS origin or http://127.0.0.1:PORT without credentials or paths")
    return url


def check(url, commit):
    kind = HTTPSConnection if url.scheme == "https" else HTTPConnection
    client = kind(url.hostname, url.port, timeout=3)
    try:
        client.request("GET", "/health", headers={"Connection": "close", "Cache-Control": "no-cache"})
        response = client.getresponse()
        if response.status != 200:
            return "http_error"
        if commit and response.getheader("X-UASEF-Commit") != commit:
            return "wrong_release"
        raw = response.read(4097)
        if len(raw) > 4096:
            return "oversize"
        body = json.loads(raw)
        return "healthy" if isinstance(body, dict) and body.get("ok") is True else "unready"
    except (OSError, HTTPException):
        return "unreachable"
    except (ValueError, RecursionError):
        return "invalid_json"
    finally:
        client.close()


def read(store):
    path = store / "watch.json"
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 131072:
        raise ValueError("Missing or invalid watch record")
    state = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(state, dict) or state.get("schema") != 1
            or not isinstance(state.get("events"), list) or len(state["events"]) > 100
            or type(state.get("interval")) is not int or not 1 <= state["interval"] <= 3600
            or type(state.get("last_check")) not in (int, float)
            or not isinstance(state.get("run"), str)):
        raise ValueError("Invalid watch record")
    if "notifications" in state:
        notifications.validate(state["notifications"])
    return state


def inspect(args):
    store = Path(args.store).resolve()
    state = read(store)
    active = not state.get("finished_at") and worker_lock.active(store, "watch")
    if args.operation == "stop-watch":
        if not active:
            raise ValueError("No active watcher")
        release.atomic_write(store / "watch.stop", state["run"].encode())
        return 0
    state["active"] = active
    state["fresh"] = 0 <= time.time() - state["last_check"] <= state["interval"] + 5
    print(json.dumps(state, indent=2))
    return 0 if (active and state["fresh"] and state["status"] == "healthy"
                 and not notifications.outstanding(state)) else 1


def observe(state, reason, elapsed):
    state["checks"] += 1
    state["latency_ms"] = elapsed
    state["last_check"] = time.time()
    state["reason"] = reason
    if reason == "healthy":
        state["misses"] = 0
        status = "healthy"
    else:
        state["misses"] += 1
        state["failed_checks"] += 1
        status = "down" if state["misses"] >= state["threshold"] else "degraded"
    if status != state["status"]:
        if status == "down":
            state["incidents"] += 1
        state["status"] = status
        event = {"at": memory.stamp(), "status": status, "reason": reason,
                 "check": state["checks"], "latency_ms": elapsed}
        state["events"] = (state["events"] + [event])[-100:]
        return event


def run(args):
    from . import deployment

    url = endpoint(args.origin)
    target = notifications.destination() if args.notify else None
    if args.commit is not None and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", args.commit):
        raise ValueError("Expected a full lowercase Git commit")
    if not (1 <= args.interval <= 3600 and 1 <= args.failures <= 100 and 0 <= args.samples <= 86400):
        raise ValueError("Invalid interval, failure threshold or sample count")
    assets = []
    commit = args.commit
    if any(value is not None for value in (args.bundle, args.report, args.asset)):
        entry, assets = deployment.prepare(args, url)
        if commit and commit != entry["commit"]:
            raise ValueError("The expected commit differs from the verified release")
        commit = entry["commit"]
    store = Path(args.store).resolve()
    state = {"schema": 1, "run": secrets.token_hex(16), "origin": args.origin,
             "commit": commit, "started_at": memory.stamp(), "status": "starting",
             "interval": args.interval, "threshold": args.failures, "events": [],
             "checks": 0, "failed_checks": 0, "last_check": 0, "misses": 0, "incidents": 0}
    if assets:
        state["release"] = {"sha256": entry["sha256"], "paths": [route for route, _, _ in assets]}
    path, stop = store / "watch.json", store / "watch.stop"

    def save():
        release.atomic_write(path, json.dumps(state).encode())

    with worker_lock.own(store, "watch"):
        if path.is_symlink() or stop.is_symlink():
            raise ValueError("Unexpected watch link")
        previous = {}
        if path.exists():
            previous = read(store)
            if (previous.get("origin") != args.origin or previous.get("commit") != commit
                    or previous.get("release") != state.get("release")):
                raise ValueError("Use a separate watch directory for each origin, release and asset list")
        record = notifications.resume(previous, target)
        if record:
            state["notifications"] = record
        if previous:
            release.atomic_write(store / "watch.previous.json", path.read_bytes())
        save()
        try:
            while True:
                start = time.monotonic()
                if assets:
                    state["probes"] = []
                    reason = deployment.probe(url, commit, assets, state["probes"])
                else:
                    reason = check(url, commit)
                event = observe(state, reason, round((time.monotonic() - start) * 1000))
                if record:
                    notifications.enqueue(record, event)
                save()
                if record and record["pending"]:
                    notifications.deliver(target[0], state)
                    save()
                if event:
                    print(json.dumps(event), flush=True)
                if args.samples and state["checks"] >= args.samples:
                    break
                until = time.monotonic() + args.interval
                while time.monotonic() < until:
                    if stop.is_file() and stop.read_bytes() == state["run"].encode():
                        return 130
                    time.sleep(min(0.5, max(0, until - time.monotonic())))
        except KeyboardInterrupt:
            return 130
        finally:
            state["finished_at"] = memory.stamp()
            save()
    # A release gate must not turn green just because the final probe recovered.
    return 1 if state["failed_checks"] or notifications.outstanding(state) else 0


def attach(actions):
    parser = actions.add_parser("watch", help="Probe a deployed service and record health transitions")
    parser.add_argument("--origin", required=True)
    parser.add_argument("--store", required=True)
    parser.add_argument("--commit", help="Require this Git SHA in X-UASEF-Commit")
    parser.add_argument("--bundle", help="Verified runtime ZIP for continuous HTTPS asset checks")
    parser.add_argument("--report", help="Matching release verification receipt")
    parser.add_argument("--asset", action="append", help="Bundled public file to compare every sample")
    parser.add_argument("--interval", type=int, default=30)
    parser.add_argument("--failures", type=int, default=3)
    parser.add_argument("--samples", type=int, default=1, help="Use 0 for continuous monitoring")
    parser.add_argument("--notify", action="store_true",
                        help="POST incidents and recoveries to UASEF_WATCH_WEBHOOK")
    parser.set_defaults(func=run)
    for name in ("observations", "stop-watch"):
        parser = actions.add_parser(name)
        parser.add_argument("--store", required=True)
        parser.set_defaults(func=inspect)
