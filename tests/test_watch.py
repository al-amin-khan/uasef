import contextlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from uasef import cli, notifications, release, watch, worker_lock


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.paths.append(self.path)
        self.send_response(self.server.code)
        self.send_header("X-UASEF-Commit", "a" * 40)
        self.end_headers()
        self.wfile.write(self.server.body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.posts.append((self.path, self.headers["Idempotency-Key"], body))
        self.send_response(self.server.response)
        self.send_header("Location", "/should-not-follow")
        self.end_headers()


class DeploymentWatch(unittest.TestCase):
    def setUp(self):
        # Restoring all of os.environ drops inherited empty Git settings on Windows.
        env = patch("uasef.notifications.os")
        self.addCleanup(env.stop)
        self.env = {}
        env.start().environ = self.env
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name)
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(self.server.server_close)
        self.server.paths = []
        self.server.posts = []
        self.server.response = 204
        self.server.code = 200
        self.server.body = b'{"ok":true, "detail":"private body"}'
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)

    def command(self, *args, action="watch", code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            result = cli.main(["release", action, "--store", str(self.store), *args])
        self.assertEqual(result, code, out.getvalue())
        return out.getvalue()

    def test_health_bound_to_commit_and_process_lifetime(self):
        self.command("--origin", self.origin, "--commit", "a" * 40)
        self.assertEqual(self.server.paths, ["/health"])
        state = watch.read(self.store)
        self.assertNotIn("private body", json.dumps(state))
        self.assertEqual(state["status"], "healthy")
        self.assertFalse(json.loads(self.command(action="observations", code=1))["active"])
        with worker_lock.own(self.store, "watch"):
            self.command("--origin", self.origin, code=2)
            self.command(action="stop-watch", code=2)
            del state["finished_at"]
            path = self.store / "watch.json"
            path.write_text(json.dumps(state))
            self.assertTrue(json.loads(self.command(action="observations"))["fresh"])
            state["last_check"] = 1
            path.write_text(json.dumps(state))
            self.assertFalse(json.loads(self.command(action="observations", code=1))["fresh"])
        self.command("--origin", self.origin, "--commit", "b" * 40, code=2)
        self.assertEqual(watch.check(watch.endpoint(self.origin), "b" * 40), "wrong_release")

    def test_outage_recovery_retains_incident_and_fails_gate(self):
        with patch.object(watch, "check", side_effect=["unready", "http_error", "healthy"]):
            self.command("--origin", self.origin, "--samples", "3", "--interval", "1", "--failures", "2", code=1)
        state = watch.read(self.store)
        self.assertEqual(state["incidents"], 1)
        self.assertEqual([row["status"] for row in state["events"]], ["degraded", "down", "healthy"])
        self.command("--origin", self.origin)
        self.assertEqual(json.loads((self.store / "watch.previous.json").read_text()), state)
        for i in range(120):
            watch.observe(state, "unready" if i % 2 else "healthy", 2)
        self.assertEqual(len(state["events"]), 100)

    def test_bad_response_redirect_and_origin_are_rejected(self):
        for url in ("http://example.org", "https://x@host", "https://host/token",
                    "https://host?a=1", "file:///tmp", "https://host:0", "https://host#secret"):
            self.command("--origin", url, code=2)
        self.assertEqual(self.server.paths, [])
        target = watch.endpoint(self.origin)
        for body, reason in ((b'{"ok":1}', "unready"), (b"?", "invalid_json"), (b"x" * 4097, "oversize")):
            self.server.body = body
            self.assertEqual(watch.check(target, None), reason)
        self.server.code = 302
        self.assertEqual(watch.check(target, None), "http_error")
        self.assertEqual(len(self.server.paths), 4)

    def test_stop_signal_does_not_cancel_the_next_run(self):
        def stop(*args):
            self.command(action="stop-watch")
            return "healthy"
        with patch.object(watch, "check", side_effect=stop):
            self.command("--origin", self.origin, "--samples", "0", code=130)
        self.command("--origin", self.origin, "--samples", "2", "--interval", "1")
        self.assertEqual(watch.read(self.store)["checks"], 2)

    def test_notifications_only_on_confirmed_outage_and_recovery(self):
        responses = ["healthy", "http_error", "healthy", "unready", "unready", "unready", "healthy"]
        with patch.dict(self.env, UASEF_WATCH_WEBHOOK=self.origin + "/alert?key=private"), \
                patch.object(watch, "check", side_effect=responses):
            output = self.command("--notify", "--origin", self.origin, "--commit", "a" * 40,
                                  "--samples", "7", "--interval", "1", "--failures", "2", code=1)
        self.assertEqual([body["status"] for _, _, body in self.server.posts], ["down", "healthy"])
        for path, key, body in self.server.posts:
            self.assertEqual(path, "/alert?key=private")
            self.assertEqual(key, body["id"])
            self.assertEqual(body["origin"], self.origin)
            self.assertEqual(body["commit"], "a" * 40)
            self.assertNotIn("private", json.dumps(body))
        self.assertNotIn("private", output + (self.store / "watch.json").read_text())
        self.assertEqual(watch.read(self.store)["notifications"]["sent"], 2)

    def test_delivery_survives_restart_and_does_not_follow_redirects(self):
        args = ("--origin", self.origin, "--notify", "--failures", "1")
        self.server.code = 503
        self.server.response = 307
        with patch.dict(self.env, UASEF_WATCH_WEBHOOK=self.origin + "/notify"):
            self.command(*args, code=1)
            self.assertEqual(len(self.server.posts), 1)
            self.assertEqual(self.server.paths, ["/health"])
            self.command("--origin", self.origin, code=2)
            with patch.dict(self.env, UASEF_WATCH_WEBHOOK=self.origin + "/different"):
                self.command(*args, code=2)
            self.command(*args, code=1)
            self.server.code = 200
            self.command(*args, code=1)
            self.server.response = 204
            self.command(*args, "--interval", "1", "--samples", "2")
        posts = self.server.posts
        self.assertEqual([body["status"] for _, _, body in posts], ["down"] * 4 + ["healthy"])
        self.assertEqual(len(set(key for _, key, _ in posts[:4])), 1)
        self.assertNotEqual(posts[0][1], posts[-1][1])
        self.assertFalse(watch.read(self.store)["notifications"]["pending"])

    def test_notification_target_is_opt_in_and_private(self):
        for value in ("", "https://user:secret@host", "http://example.org/key", "https://host/#secret",
                      "https://host:secret", "https://host/secret\nheader", "https://[secret"):
            with patch.dict(self.env, UASEF_WATCH_WEBHOOK=value):
                output = self.command("--origin", self.origin, "--notify", code=2)
                self.assertNotIn("secret", output)
        self.assertEqual(self.server.paths, [])
        with patch.dict(self.env, UASEF_WATCH_WEBHOOK=self.origin + "/alerts"):
            self.server.code = 503
            self.command("--origin", self.origin, "--failures", "1", code=1)
        self.assertFalse(self.server.posts)

    def test_bounded_backlog_and_invalid_saved_event(self):
        with patch.dict(self.env, UASEF_WATCH_WEBHOOK=self.origin + "/alerts"):
            record = notifications.resume({}, notifications.destination())
            for i in range(1000):
                status = "healthy" if i % 2 else "down"
                notifications.enqueue(record, {"status": status, "reason": "healthy" if i % 2 else "unready",
                                                "at": "2026-01-01T00:00:00+00:00"})
            self.assertEqual(len(record["pending"]), 64)
            self.assertEqual(record["dropped"], 936)
            self.assertTrue(notifications.outstanding({"notifications": record}))
            self.command("--origin", self.origin, "--notify")
            state = watch.read(self.store)
            record["pending"][0]["extra"] = "private value"
            state["notifications"] = record
            (self.store / "watch.json").write_text(json.dumps(state))
            self.command("--origin", self.origin, "--notify", code=2)
            self.assertFalse(self.server.posts)

    def test_atomic_write_retries_windows_reader_but_preserves_previous_on_failure(self):
        path = self.store / "watch.json"
        path.write_bytes(b"old")
        replace = os.replace
        blocked = PermissionError("sharing violation")
        blocked.winerror = 5
        def retry(src, dst):
            self.assertEqual(path.read_bytes(), b"old")
            if mocked.call_count == 1:
                raise blocked
            replace(src, dst)
        with patch.object(os, "replace", side_effect=retry) as mocked:
            release.atomic_write(path, b"new")
        self.assertEqual(path.read_bytes(), b"new")
        with patch.object(os, "replace", side_effect=blocked) as mocked:
            with self.assertRaises(PermissionError):
                release.atomic_write(path, b"failed")
            self.assertEqual(mocked.call_count, 6)
        self.assertEqual(path.read_bytes(), b"new")
        self.assertEqual(list(self.store.iterdir()), [path])
