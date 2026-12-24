import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from uasef import check_diagnostics, cli, managed_process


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

    def verify(self, *options):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["verification", "ci", "--project", str(self.project), *options])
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

    def test_diagnose_parallel_failures_without_retaining_output(self):
        (self.project / "test.py").write_text("print('private-test-value')\nassert False, 'private-assertion'\n")
        checks = {"unit": {"argv": [sys.executable, "test.py"]},
                  "other": {"argv": [sys.executable, "-c", "print('private-output');exit(7)"]}}
        self.policy.write_text(json.dumps({"required": True, "checks": checks}))
        self.git("add", ".")
        self.git("commit", "-m", "checks")
        target = self.project.parent / (self.project.name + ".zip")
        code, out, err = self.verify("--diagnostics", "--jobs", "2", "--bundle", str(target),
                                     "--include", "test.py")
        self.assertEqual(code, 1, err)
        self.assertFalse(target.exists())
        other, unit = json.loads(out)["checks"]
        self.assertEqual(unit["diagnostic"], {"kind": "assertion", "file": "test.py", "line": 2})
        self.assertEqual(other["diagnostic"], {"kind": "exit"})
        self.assertNotIn("private-", out + err)
        self.assertNotIn(self.project.name, out + err)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_script_location_requires_both_commit_and_command(self):
        script = self.project / "ui.mjs"
        script.write_text("throw Error();")
        self.commit_policy("pass")
        head = self.git("rev-parse", "HEAD")
        path = script.resolve().as_uri()
        def locate(output, arg="ui.mjs"):
            return check_diagnostics.location(self.project, head, ["node", arg], output)
        self.assertEqual(locate("    at async " + path + ":1428:72"), {"file": "ui.mjs", "line": 1428})
        self.assertEqual(locate("    at " + path + ":3:8 {\r\n  generatedMessage: true,"),
                         {"file": "ui.mjs", "line": 3})
        self.assertEqual(locate("    at click (" + str(script.resolve()) + ":21:3)"),
                         {"file": "ui.mjs", "line": 21})
        self.assertEqual(locate("    at " + path + ":12:1", "another.js"), {})
        self.assertEqual(locate("    at " + path.replace("ui.mjs", "private.js") + ":12:1", "private.js"), {})
        self.assertEqual(locate("    at file:///outside/ui.mjs:12:1"), {})

    def test_noisy_check_does_not_fill_disk_or_change_success(self):
        tail = bytearray()
        code, error = managed_process.run(
            [sys.executable, "-c", "import sys;sys.stdout.buffer.write(b'x'*2000000+b'end')"],
            self.project, None, 30, None, output_tail=tail)
        self.assertEqual(code, 0, error)
        self.assertEqual(len(tail), 32768)
        self.assertTrue(tail.endswith(b"end"))
        self.commit_policy("print('private-value')")
        code, out, err = self.verify("--diagnostics")
        self.assertEqual(code, 0, err)
        self.assertNotIn("diagnostic", out)
        self.assertNotIn("private-value", out + err)

    def test_timeout_and_repository_change_are_distinct(self):
        code, hint = check_diagnostics.run(self.project, "", [sys.executable, "-c", "import time;time.sleep(15)"], 1)
        self.assertEqual((code, hint), (124, {"kind": "timeout"}))
        self.commit_policy("open('unexpected','w').close()")
        code, out, err = self.verify("--diagnostics")
        self.assertEqual(code, 1, err)
        self.assertEqual(json.loads(out)["checks"][0]["diagnostic"], {"kind": "repository_changed"})

    def test_dirty_checkout_cannot_produce_a_passing_report(self):
        self.commit_policy("assert True")
        (self.project / "untracked.txt").touch()
        code, out, err = self.verify()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("working-tree changes", err)
