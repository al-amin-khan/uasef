import contextlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from uasef import cli, watch, worker_lock


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.paths.append(self.path)
        self.send_response(self.server.code)
        self.send_header("X-UASEF-Commit", "a" * 40)
        self.end_headers()
        self.wfile.write(self.server.body)


class DeploymentWatch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name)
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(self.server.server_close)
        self.server.paths = []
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
