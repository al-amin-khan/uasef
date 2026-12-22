"""Foreground supervision of verified loopback services, with one optional fallback."""
import argparse
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import secrets
import socket
import tempfile
import time

from . import managed_process, memory, release, worker_lock
from .opencode import _environment


def probe(port, instance):
    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/health", headers={"Connection": "close"})
        response = connection.getresponse()
        if response.status != 200 or response.getheader("X-UASEF-Instance") != instance:
            return False
        body = response.read(4097)
        if len(body) > 4096:
            return False
        data = json.loads(body)
        return isinstance(data, dict) and data.get("ok") is True
    except (OSError, HTTPException, ValueError, RecursionError):
        return False
    finally:
        connection.close()


def health(args):
    store = Path(args.store).resolve()
    state = json.loads((store / "health.json").read_text(encoding="utf-8"))
    if not isinstance(state, dict) or type(state.get("port")) is not int or not 1024 <= state["port"] <= 65535:
        raise ValueError("Invalid health record")
    instance = state.pop("instance", None)
    state["live"] = bool(state.get("status") == "ready" and instance
                         and worker_lock.active(store, "release") and probe(state["port"], instance))
    print(json.dumps(state))
    return 0 if state["live"] else 1


def serve(args):
    if (not args.launch or not 1024 <= args.port <= 65535 or not 1 <= args.interval <= 300
            or not 1 <= args.failures <= 20 or not 1 <= args.startup <= 1800
            or not 0 <= args.duration <= 86400):
        raise ValueError("Invalid server command, port, duration or probe settings")
    store = Path(args.store).resolve()
    pointer = store / "release.json"
    if pointer.is_symlink() or not pointer.is_file():
        raise ValueError("Missing or invalid release selection")
    with worker_lock.own(store, "release"):
        selection = json.loads(pointer.read_text(encoding="utf-8"))
        if not isinstance(selection, dict):
            raise ValueError("Invalid release selection")
        failed = None
        for slot in (["current", "previous"] if args.fallback else ["current"]):
            entry = selection.get(slot)
            if slot == "previous" and not entry:
                break
            release.validate(entry)
            content = release.checked_bytes(store / (entry["sha256"] + ".zip"), entry)
            with tempfile.TemporaryDirectory(prefix="uasef-serve-") as tmp:
                root = Path(tmp) / "app"
                release.extract(content, entry, root)
                with socket.socket() as available:
                    # A recently stopped listener may have connections in TIME_WAIT.
                    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                        available.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    else:
                        available.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    available.bind(("127.0.0.1", args.port))
                outcome = supervise(args, store, root, entry, slot, failed)
                if outcome == "complete":
                    return 0
                if outcome == "interrupted":
                    return 130
                failed = {"commit": entry["commit"], "reason": outcome}
        return 1


def supervise(args, store, root, entry, slot, failed):
    instance = secrets.token_hex(16)
    env = _environment({}, "SERVE", "release", "")
    env.update(HOST="127.0.0.1", PORT=str(args.port), UASEF_INSTANCE=instance,
               UASEF_FALLBACK="1" if args.fallback else "0")
    record = {"slot": slot, "commit": entry["commit"], "port": args.port,
              "fallback_from": failed, "checks": 0, "misses": 0}
    started = time.monotonic()
    ready = None
    # managed_process also checks for cancellation before starting the child.
    next_check = started + 0.25
    reason = None

    def publish(status):
        changed = record.get("status") != status
        record.update(status=status, updated_at=memory.stamp())
        release.atomic_write(store / "health.json", json.dumps(dict(record, instance=instance)).encode())
        if changed:
            print(json.dumps(record), flush=True)

    def monitor():
        nonlocal ready, next_check, reason
        now = time.monotonic()
        if now < next_check:
            return False
        ok = probe(args.port, instance)
        now = time.monotonic()
        record["checks"] += 1
        next_check = now + args.interval
        if ready is None and now - started >= args.startup:
            reason = "startup_timeout"
        elif ok:
            record["misses"] = 0
            if ready is None:
                ready = now
            publish("ready")
            if args.duration and now - ready >= args.duration:
                reason = "complete"
        elif ready is not None:
            record["misses"] += 1
            publish("degraded")
            if record["misses"] >= args.failures:
                reason = "unhealthy"
        if ready is None:
            next_check = min(next_check, now + 0.5, started + args.startup)
        return reason is not None

    publish("starting")
    code, error = managed_process.run(args.launch, root, env, float("inf"),
                                      root.parent / "service.log", cancel_check=monitor)
    if code == 125 or (code == 127 and error):
        publish("runner_error")
        raise ValueError("Managed service failed to launch or stop safely")
    if code == 130 and reason is None:
        reason = "interrupted"
    reason = reason or "process_exit"
    publish(reason)
    return reason


def attach(actions):
    command = actions.add_parser("serve", help="Supervise a selected release on loopback")
    command.add_argument("--store", required=True)
    command.add_argument("--port", type=int, required=True)
    command.add_argument("--startup", type=int, default=120, help="Startup deadline in seconds")
    command.add_argument("--interval", type=int, default=5, help="Seconds between live probes")
    command.add_argument("--failures", type=int, default=3, help="Consecutive misses before stopping")
    command.add_argument("--duration", type=int, default=0, help="Seconds after readiness, zero runs continuously")
    command.add_argument("--fallback", action="store_true", help="Try the previous ZIP once on service failure")
    command.add_argument("--launch", nargs=argparse.REMAINDER, required=True, help="Trusted foreground command, last")
    command.set_defaults(func=serve)
    command = actions.add_parser("health", help="Check the supervised instance and print live JSON")
    command.add_argument("--store", required=True)
    command.set_defaults(func=health)
