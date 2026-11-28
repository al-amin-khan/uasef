import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from uasef import cli


class ApplicationCiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.policy = self.project / ".uasef/verification-policy.json"
        self.policy.parent.mkdir()
        self.git("init")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.project), *args], text=True).strip()

    def commit_policy(self, check):
        self.policy.write_text(json.dumps({"required": True, "checks": {
            "application": {"argv": [sys.executable, "-c", check]},
        }}), encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-m", "test: declare application checks")

    def verify(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["verification", "ci", "--project", str(self.project)])
        return code, out.getvalue(), err.getvalue()

    def test_clean_checkout_reports_commit_and_checks_without_task_state(self):
        self.commit_policy("assert 2 + 2 == 4")
        code, out, err = self.verify()
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertEqual(report["commit"], self.git("rev-parse", "HEAD"))
        self.assertRegex(report["policy_sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(report["checks"], [{"name": "application", "status": "PASS", "exit_code": 0}])
        self.assertFalse((self.project / ".uasef/orchestration.sqlite3").exists())
        self.assertFalse((self.project / ".uasef/verification").exists())
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_failure_still_emits_a_report_and_returns_nonzero(self):
        self.commit_policy("print('diagnostic contents'); raise SystemExit(9)")
        code, out, err = self.verify()
        self.assertEqual(code, 1, err)
        self.assertEqual(json.loads(out)["checks"], [{"name": "application", "status": "FAIL", "exit_code": 9}])
        self.assertNotIn("diagnostic contents", out)

    def test_dirty_checkout_cannot_produce_a_passing_report(self):
        self.commit_policy("assert True")
        (self.project / "untracked.txt").touch()
        code, out, err = self.verify()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("working-tree changes", err)
