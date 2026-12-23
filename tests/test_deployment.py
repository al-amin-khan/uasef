from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from uasef import cli


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bundle = self.root / "runtime.zip"
        self.report = self.root / "receipt.json"
        self.origin = "https://proof.example"
        files = ["public/index.html", "public/assets/app.js", "server.js"]
        with zipfile.ZipFile(self.bundle, "w") as archive:
            archive.comment = b"a" * 40
            for name in files:
                info = zipfile.ZipInfo(name)
                info.external_attr = 0o100644 << 16
                archive.writestr(info, b"app")
        self.receipt = dict(kind="application_verification", passed=True, unchanged=True,
                            clean_install="PASS", supervision={"status": "PASS"}, commit="a" * 40,
                            checks=[dict(status="PASS", exit_code=0)],
                            bundle=dict(files=files, bytes=self.bundle.stat().st_size,
                                        sha256=hashlib.sha256(self.bundle.read_bytes()).hexdigest()))
        self.health = self.enter_patch("uasef.watch.check", return_value="healthy")
        self.http = self.enter_patch("uasef.deployment.HTTPSConnection")
        self.reply = self.http.return_value.getresponse.return_value
        self.reply.status = 200
        self.reply.getheader.return_value = None
        self.reply.read.return_value = b"app"
        self.send = self.enter_patch("uasef.notifications.send", return_value=True)
        self.env = {"UASEF_WATCH_WEBHOOK": "https://example.test/secret-token"}
        self.enter_patch("uasef.notifications.os").environ = self.env

    def enter_patch(self, name, **kwargs):
        helper = patch(name, **kwargs)
        self.addCleanup(helper.stop)
        return helper.start()

    def invoke(self, *args, code=0):
        self.report.write_text(json.dumps(self.receipt))
        output = io.StringIO()
        with redirect_stderr(output), redirect_stdout(output):
            result = cli.main(["release", "verify-deployment", "--origin", self.origin,
                               "--store", str(self.root), "--bundle", str(self.bundle),
                               "--report", str(self.report), "--asset", "public/index.html", *args])
        self.assertEqual(result, code, output.getvalue())
        raw = (self.root / "deployment.json").read_text()
        self.assertNotIn("secret-token", raw + output.getvalue())
        state = json.loads(raw)
        self.assertEqual(state["passed"], code == 0)
        return state

    def test_receipt_binds_assets_and_both_health_checks(self):
        data = self.invoke("--asset", "public/assets/app.js")
        self.assertEqual(data["notification"], "disabled")
        self.send.assert_not_called()
        self.assertEqual([x["path"] for x in data["checks"]], ["/health", "/", "/assets/app.js", "/health"])
        self.assertEqual(self.health.call_count, 2)
        self.assertTrue(all(c.args[1] == "a" * 40 for c in self.health.call_args_list))
        self.reply.read.assert_called_with(4)
        self.health.side_effect = ["healthy", "wrong_release"]
        self.assertEqual(self.invoke("--test-notification", code=1)["reason"], "wrong_release")
        self.send.assert_not_called()

    def test_bad_content_redirect_and_connection_failure(self):
        self.reply.read.return_value = b"old"
        self.assertEqual(self.invoke("--test-notification", code=1)["reason"], "asset_mismatch")
        self.reply.status = 302
        self.assertEqual(self.invoke("--test-notification", code=1)["reason"], "http_error")
        self.http.return_value.request.side_effect = TimeoutError("secret-token")
        self.assertEqual(self.invoke("--test-notification", code=1)["reason"], "unreachable")
        self.send.assert_not_called()

    def test_test_event_is_explicit_and_isolated(self):
        data = self.invoke("--test-notification")
        self.assertEqual(data["notification"], "accepted")
        event = self.send.call_args.args[1]
        self.assertEqual((event["id"], event["status"]), (data["run"], "test"))
        self.send.return_value = False
        self.assertEqual(self.invoke("--test-notification", code=1)["reason"], "notification_failed")
        self.assertFalse((self.root / "watch.json").exists())

    def test_invalid_inputs_invalidate_old_success_before_network(self):
        self.invoke()
        self.health.reset_mock()
        for name in ["server.js", "public/../server.js", "public/missing", "public/index.html"]:
            self.invoke("--asset", name, code=2)
        for key in ["supervision", "clean_install"]:
            value = self.receipt.pop(key)
            self.invoke(code=2)
            self.receipt[key] = value
        self.receipt["commit"] = "b" * 40
        self.invoke(code=2)
        self.receipt["commit"] = "a" * 40
        self.bundle.write_bytes(b"x" * self.bundle.stat().st_size)
        self.invoke(code=2)
        self.health.assert_not_called()

    def test_https_only(self):
        with patch.dict(self.env, UASEF_WATCH_WEBHOOK="http://127.0.0.1/secret-token"):
            self.invoke("--test-notification", code=2)
        for origin in ("http://127.0.0.1", "https://example.org/secret-token"):
            self.origin = origin
            self.invoke(code=2)
        self.health.assert_not_called()

    def monitor(self, *args, code=0, files=True):
        self.report.write_text(json.dumps(self.receipt))
        command = ["release", "watch", "--origin", self.origin, "--store", str(self.root)]
        if files:
            command.extend(["--bundle", str(self.bundle), "--report", str(self.report),
                            "--asset", "public/index.html"])
        output = io.StringIO()
        with redirect_stderr(output), redirect_stdout(output):
            result = cli.main([*command, *args])
        self.assertEqual(result, code, output.getvalue())
        self.assertNotIn("secret-token", output.getvalue())

    def test_continuous_drift_detection_and_recovery(self):
        self.reply.read.side_effect = [b"old", b"old", b"app"]
        self.monitor("--samples", "3", "--interval", "1", "--failures", "2", "--notify", code=1)
        raw = (self.root / "watch.json").read_text()
        self.assertNotIn("secret-token", raw)
        state = json.loads(raw)
        self.assertEqual(state["commit"], "a" * 40)
        self.assertEqual(state["release"]["sha256"], self.receipt["bundle"]["sha256"])
        self.assertEqual([p["result"] for p in state["probes"]], ["healthy", "matched", "healthy"])
        self.assertEqual([event["status"] for event in state["events"]], ["degraded", "down", "healthy"])
        self.assertEqual(state["failed_checks"], 2)
        self.assertEqual([(c.args[1]["status"], c.args[1]["reason"]) for c in self.send.call_args_list],
                         [("down", "asset_mismatch"), ("healthy", "healthy")])

    def test_resume_cannot_weaken_asset_checks(self):
        self.reply.read.return_value = b"old"
        self.monitor("--failures", "1", "--notify", code=1)
        path = self.root / "watch.json"
        failed = path.read_bytes()
        self.assertEqual(json.loads(failed)["probes"][-1]["result"], "asset_mismatch")
        self.monitor("--commit", "a" * 40, "--notify", files=False, code=2)
        self.monitor("--asset", "public/assets/app.js", "--notify", code=2)
        self.assertEqual(path.read_bytes(), failed)
        self.reply.read.return_value = b"app"
        self.monitor("--notify")
        self.assertEqual(self.send.call_args.args[1]["status"], "healthy")

    def test_asset_watch_rejects_mismatched_or_partial_inputs_before_network(self):
        self.monitor("--commit", "b" * 40, code=2)
        for flag in ("--asset", "--report", "--bundle"):
            self.monitor(flag, "value", files=False, code=2)
        self.origin = "http://127.0.0.1"
        self.monitor(code=2)
        self.health.assert_not_called()
        self.assertFalse((self.root / "watch.json").exists())

    def test_watch_keeps_snapshot_and_rechecks_revision_after_assets(self):
        def remove_inputs(size):
            self.report.unlink(missing_ok=True)
            self.bundle.unlink(missing_ok=True)
            return b"app"

        self.reply.read.side_effect = remove_inputs
        self.health.side_effect = ["healthy", "healthy", "healthy", "wrong_release"]
        self.monitor("--interval", "1", "--samples", "2", code=1)
        state = json.loads((self.root / "watch.json").read_text())
        self.assertEqual(state["checks"], 2)
        self.assertEqual(state["reason"], "wrong_release")
