import contextlib
import hashlib
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from uasef import cli, release, supervisor, worker_lock


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = self.root / "releases"
        self.pointer = self.store / "release.json"

    def candidate(self, label, path="app.txt", passed=True):
        bundle = self.root / (label + ".zip")
        info = zipfile.ZipInfo(path)
        info.external_attr = 0o100644 << 16
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.comment = (label * 40).encode()
            archive.writestr(info, label)
        report = self.root / (label + ".json")
        report.write_text(json.dumps({
            "kind": "application_verification", "passed": passed, "unchanged": True, "commit": label * 40,
            "checks": [{"name": "unit", "status": "PASS", "exit_code": 0}],
            "bundle": {"files": [path], "bytes": bundle.stat().st_size,
                       "sha256": hashlib.sha256(bundle.read_bytes()).hexdigest()},
        }))
        return ["--bundle", str(bundle), "--report", str(report)]

    def command(self, action, options=(), smoke=None, code=0):
        args = ["release", action, "--store", str(self.store), *options]
        if smoke is not None:
            args += ["--smoke", sys.executable, "-c", smoke]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            actual = cli.main(args)
        self.assertEqual(actual, code, out.getvalue())
        return json.loads(out.getvalue()) if not code else None

    def test_promote_reject_failed_install_and_rollback(self):
        first, second = self.candidate("a"), self.candidate("b")
        smoke = "from pathlib import Path; assert Path('app.txt').read_text() == 'a'"
        before = self.command("promote", first, smoke)
        self.command("promote", second, "raise SystemExit(7)", 2)
        self.assertEqual(self.command("status"), before)
        self.command("promote", second, "pass")
        self.command("promote", second, "pass")
        state = self.command("rollback", smoke=smoke)
        self.assertEqual(state["current"], before["current"])
        self.assertEqual(state["previous"]["commit"], "b" * 40)
        self.assertFalse((self.store / "app.txt").exists())

    def test_unsafe_unverified_or_corrupt_artifacts_never_run(self):
        with patch.object(release.managed_process, "run") as runner:
            for label, path in (("a", "../app.txt"), ("b", "NUL.txt"), ("c", "data/user.db")):
                self.command("promote", self.candidate(label, path), "pass", 2)
            self.command("promote", self.candidate("d", passed=False), "pass", 2)
            options = self.candidate("e")
            bundle = Path(options[1])
            bundle.write_bytes(b"x" * bundle.stat().st_size)
            self.command("promote", options, "pass", 2)
            runner.assert_not_called()
            self.assertFalse(self.pointer.exists())

    def test_corrupt_previous_or_busy_store_cannot_change_selection(self):
        with patch.object(release.managed_process, "run", return_value=(0, "")):
            self.command("promote", self.candidate("a"), "pass")
            state = self.command("promote", self.candidate("b"), "pass")
        before = self.pointer.read_bytes()
        with worker_lock.own(self.store, "release"):
            self.command("rollback", smoke="pass", code=2)
        (self.store / (state["previous"]["sha256"] + ".zip")).write_bytes(b"damaged")
        self.command("rollback", smoke="pass", code=2)
        self.command("status", code=2)
        self.assertEqual(self.pointer.read_bytes(), before)

    def serve(self, script, *options, expected=0, port=None):
        if port is None:
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
        args = ["release", "serve", "--store", str(self.store), "--port", str(port),
                "--duration", "1", "--interval", "1", "--startup", "8", *options,
                "--launch", sys.executable, "-c", script]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(cli.main(args), expected, out.getvalue())
        return out.getvalue()

    def prepare(self):
        with patch.object(release.managed_process, "run", return_value=(0, "")):
            for label in "ab":
                self.command("promote", self.candidate(label), "pass")
        return self.pointer.read_bytes()

    def test_live_unhealthy_instance_falls_back_without_changing_selection(self):
        before = self.prepare()
        output = self.serve(SERVICE, "--failures", "2", "--fallback")
        states = [json.loads(line) for line in output.splitlines()]
        self.assertEqual([s["status"] for s in states],
                         ["starting", "ready", "degraded", "unhealthy", "starting", "ready", "complete"])
        self.assertEqual(states[-1]["slot"], "previous")
        self.assertEqual(states[-1]["fallback_from"]["commit"], "b" * 40)
        self.assertEqual(states[3]["misses"], 2)
        self.assertNotIn("instance", states[-1])
        self.assertEqual(self.pointer.read_bytes(), before)
        self.command("health", code=1)

    def test_crash_or_wrong_instance_never_reports_success(self):
        before = self.prepare()
        output = self.serve("raise SystemExit(0)", "--fallback", expected=1)
        self.assertEqual([json.loads(line)["status"] for line in output.splitlines()],
                         ["starting", "process_exit", "starting", "process_exit"])
        output = self.serve(SERVICE.replace("os.environ['UASEF_INSTANCE']", "'wrong'"),
                            "--startup", "2", expected=1)
        self.assertIn("startup_timeout", output)
        self.assertNotIn("ready", output)
        self.assertEqual(self.pointer.read_bytes(), before)

    def test_busy_port_or_damaged_zip_never_starts_a_service(self):
        before = self.prepare()
        with patch.object(release.managed_process, "run") as runner:
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                self.serve("pass", "--fallback", port=listener.getsockname()[1], expected=2)
            current = json.loads(before)["current"]
            (self.store / (current["sha256"] + ".zip")).write_bytes(b"broken")
            self.serve("pass", "--fallback", expected=2)
            runner.assert_not_called()

    def test_live_health_requires_both_active_lock_and_matching_probe(self):
        self.prepare()
        state = {"status": "ready", "instance": "abc", "port": 4381}
        (self.store / "health.json").write_text(json.dumps(state))
        with patch.object(supervisor, "probe", return_value=True) as check:
            self.command("health", code=1)
            check.assert_not_called()
            with worker_lock.own(self.store, "release"):
                self.assertTrue(self.command("health")["live"])
                check.assert_called_once_with(4381, "abc")
                check.return_value = False
                self.command("health", code=1)


SERVICE = """
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import os
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        assert self.path == '/health'
        self.send_response(200)
        self.send_header('X-UASEF-Instance', os.environ['UASEF_INSTANCE'])
        self.end_headers()
        self.wfile.write(b'{"ok":true}' if self.server.ok else b'{"ok":false}')
        self.server.ok = Path('app.txt').read_text() == 'a'
server = HTTPServer((os.environ['HOST'], int(os.environ['PORT'])), Handler)
server.ok = True
server.serve_forever()
"""
