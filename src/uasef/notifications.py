"""Opt-in delivery of release incidents. Persist events before making requests."""
import hashlib
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
import os
import re
import secrets
from urllib.parse import urlsplit


def destination():
    # The webhook path and query may contain a bearer secret. Never put either
    # in arguments, diagnostics, the request body or the observation store.
    raw = os.environ.get("UASEF_WATCH_WEBHOOK", "")
    try:
        url = urlsplit(raw)
        if (not raw.isascii() or len(raw) > 2048 or any(ord(c) <= 32 or ord(c) == 127 for c in raw)
                or "#" in raw or "\\" in raw or url.username is not None or url.port == 0
                or not re.fullmatch(r"[a-zA-Z0-9.-]+", url.hostname or "")
                or not (url.scheme == "https" or (url.scheme == "http" and url.hostname == "127.0.0.1"))):
            raise ValueError
    except ValueError:
        raise ValueError("Set UASEF_WATCH_WEBHOOK to a trusted HTTPS or loopback receiver") from None
    return url, hashlib.sha256(raw.encode()).hexdigest()


def resume(previous, target):
    old = previous.get("notifications")
    if old is not None:
        validate(old)
        if old["open"] or old["pending"]:
            if not target or target[1] != old["target"]:
                raise ValueError("Resume pending alerts with the original --notify destination")
            return old
    if target:
        return {"target": target[1], "open": False, "pending": [], "sent": 0,
                "failed_attempts": 0, "dropped": 0}


def validate(record):
    if (not isinstance(record, dict) or type(record.get("open")) is not bool
            or not isinstance(record.get("target"), str)
            or not re.fullmatch("[0-9a-f]{64}", record["target"])
            or not isinstance(record.get("pending"), list) or len(record["pending"]) > 64
            or any(type(record.get(k)) is not int or record[k] < 0
                   for k in ("sent", "failed_attempts", "dropped"))):
        raise ValueError("Invalid notification record")
    for row in record["pending"]:
        if (not isinstance(row, dict) or set(row) != {"id", "status", "reason", "at"}
                or not all(isinstance(v, str) for v in row.values())
                or not re.fullmatch("[0-9a-f]{32}", row["id"])
                or row["status"] not in ("down", "healthy")
                or not re.fullmatch("[a-z_]{1,32}", row["reason"])
                or not re.fullmatch(r"[0-9T:+.\-]{20,40}", row["at"])):
            raise ValueError("Invalid queued incident")


def enqueue(record, event):
    if not event or event["status"] == "degraded":
        return
    opening = event["status"] == "down"
    if opening == record["open"]:
        return
    record["open"] = opening
    pending = record["pending"]
    if len(pending) == 64:
        pending.pop(0)
        record["dropped"] += 1
    pending.append({"id": secrets.token_hex(16), "status": event["status"],
                    "reason": event["reason"], "at": event["at"]})


def deliver(url, state):
    record = state["notifications"]
    if not record["pending"]:
        return
    event = record["pending"][0]
    if send(url, event, state["origin"], state["commit"]):
        record["sent"] += 1
        record["pending"].pop(0)
    else:
        record["failed_attempts"] += 1


def send(url, event, origin, commit):
    payload = dict(event, origin=origin, commit=commit)
    path = (url.path or "/") + ("?" + url.query if url.query else "")
    client = (HTTPSConnection if url.scheme == "https" else HTTPConnection)(
        url.hostname, url.port, timeout=2)
    try:
        client.request("POST", path, json.dumps(payload).encode(),
                       {"Content-Type": "application/json", "Idempotency-Key": event["id"]})
        accepted = 200 <= client.getresponse().status < 300
    except (OSError, HTTPException, ValueError):
        accepted = False
    finally:
        client.close()
    return accepted


def outstanding(state):
    record = state.get("notifications")
    return bool(record and (record["pending"] or record["dropped"]))
