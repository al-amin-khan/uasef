import contextlib
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

from readiness_fixture import approved_inception
from uasef import cli, memory, orchestrator


class RequiredVerificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name) / "project"
        self.assertEqual(self.command("init", str(self.project), "--idea", "Verified work orders", project=False)[0], 0)
        approved_inception(self.project)
        (self.project / "review.md").write_text("I checked work-order creation and assignment.", encoding="utf-8")
        for task_id in ("API-001", "API-002"):
            with orchestrator.db(self.project) as conn:
                orchestrator.add_task(conn, self.project, task_id, "Work orders", "backend-engineer",
                                      "feature-implementation", "Create and assign a work order", approval=True)
                orchestrator.submit_manual(conn, self.project, task_id, "developer", ["review.md"])
        self.policy = self.project / ".uasef/verification-policy.json"
        self.write_policy()
        self.git("init")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.commit()

    def write_policy(self, source="assert True"):
        self.policy.write_text(json.dumps({"required": True, "checks": {
            "unit": {"argv": [sys.executable, "-c", "assert 2 + 2 == 4"]},
            "integration": {"argv": [sys.executable, "-c", source]},
        }}), encoding="utf-8")

    def git(self, *args):
        result = subprocess.run(["git", "-C", str(self.project), *args], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-m", "test: save verification inputs")

    def command(self, *args, project=True):
        out, err = io.StringIO(), io.StringIO()
        if project:
            args = (*args, "--project", str(self.project))
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(list(args))
        return status, out.getvalue(), err.getvalue()

    def test_parallel_checks_overlap_and_keep_order(self):
        barrier = threading.Barrier(2, timeout=15)
        def check(project, argv, timeout):
            barrier.wait()
            return 0
        with patch("uasef.verification.run_command", side_effect=check):
            code, out, err = self.command("verification", "ci", "--jobs", "2")
        self.assertEqual(code, 0, err)
        self.assertEqual([row["name"] for row in json.loads(out)["checks"]], ["integration", "unit"])
        self.assertEqual(self.command("verification", "ci", "--jobs", "9")[0], 2)

    def test_parallel_mutation_blocks_bundle(self):
        self.write_policy("open('unexpected', 'w').close()")
        self.commit()
        target = self.project.parent / "unexpected.zip"
        code, out, err = self.command("verification", "ci", "--jobs", "2",
                                      "--bundle", str(target), "--include", "review.md")
        self.assertEqual(code, 1, err)
        self.assertFalse(json.loads(out)["unchanged"])
        self.assertFalse(target.exists())

    def test_bundle_uses_only_requested_committed_files_after_checks(self):
        target = self.project.parent / "app.zip"
        args = ("verification", "ci", "--bundle", str(target), "--include", "review.md")
        code, out, err = self.command(*args)
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(report["passed"])
        self.assertEqual(report["bundle"]["sha256"], hashlib.sha256(target.read_bytes()).hexdigest())
        with zipfile.ZipFile(target) as archive:
            self.assertEqual(archive.namelist(), ["review.md"])
            self.assertEqual(archive.comment.decode(), report["commit"])
            self.assertIn(b"work-order creation", archive.read("review.md"))
        self.assertEqual(self.command(*args)[0], 2)

    def test_bundle_rejects_bad_inputs_and_failed_checks(self):
        target = self.project.parent / "app.zip"
        args = ("verification", "ci", "--bundle", str(target))
        for name in ("../review.md", ".env", "data/private", "tests/*", "missing.md"):
            self.assertEqual(self.command(*args, "--include", name)[0], 2)
        self.assertEqual(self.command(*args)[0], 2)
        self.write_policy("raise SystemExit(1)")
        self.commit()
        self.assertEqual(self.command(*args, "--include", "review.md")[0], 1)
        self.assertFalse(target.exists())

    def run_checks(self, status=0):
        code, out, err = self.command("verification", "run", "--task", "API-001")
        self.assertEqual(code, status, err)
        return json.loads(out)

    def verify(self, task_id, receipt):
        return self.command("task", "verify", task_id, "--reviewer", "qa", "--evidence", "review.md",
                            "--verification", receipt)

    def approve(self):
        return self.command("task", "approve", "API-001", "--actor", "owner", "--note", "Reviewed the evidence")

    def test_required_suite_binds_receipt_to_task_and_checks(self):
        code, out, err = self.command("verification", "run", "--project", str(self.project),
                                      "--", sys.executable, "-c", "assert True", project=False)
        self.assertEqual(code, 0, err)
        self.assertNotEqual(self.verify("API-001", json.loads(out)["id"])[0], 0)
        receipt = self.run_checks()
        self.assertEqual({check["name"]: check["status"] for check in receipt["checks"]},
                         {"integration": "PASS", "unit": "PASS"})
        self.assertEqual(self.command("verification", "check", receipt["id"])[0], 0)
        self.assertNotEqual(self.verify("API-002", receipt["id"])[0], 0)
        self.assertEqual(self.verify("API-001", receipt["id"])[0], 0)

    def test_failing_check_blocks_review(self):
        self.write_policy("raise SystemExit(7)")
        self.commit()
        receipt = self.run_checks(status=1)
        self.assertEqual({check["name"]: check["status"] for check in receipt["checks"]},
                         {"integration": "FAIL", "unit": "PASS"})
        self.assertNotEqual(self.verify("API-001", receipt["id"])[0], 0)

    def test_deferred_execution_memory_keeps_review_receipt_fresh(self):
        policy = json.loads(self.policy.read_bytes())
        policy["defer_execution_memory"] = True
        self.policy.write_text(json.dumps(policy), encoding="utf-8")
        self.commit()
        receipt = self.run_checks()
        self.assertEqual(self.verify("API-001", receipt["id"])[0], 0)
        self.assertEqual(self.command("task", "show", "API-001")[0], 0)
        self.assertEqual(self.approve()[0], 0)
        self.assertEqual(self.command("verification", "check", receipt["id"])[0], 0)
        memory.sync(self.project)
        self.assertTrue(self.command("verification", "check", receipt["id"])[0])

    def test_changed_acceptance_invalidates_receipt(self):
        receipt = self.run_checks()
        with contextlib.closing(sqlite3.connect(orchestrator.database_path(self.project), isolation_level=None)) as conn:
            conn.execute("UPDATE tasks SET acceptance=? WHERE id=?", ("New criteria", "API-001"))
        code, _, err = self.command("verification", "check", receipt["id"])
        self.assertNotEqual(code, 0)
        self.assertIn("current acceptance criteria", err)
        self.assertNotEqual(self.verify("API-001", receipt["id"])[0], 0)

    def test_changed_commit_invalidates_receipt_and_empty_evidence_is_rejected(self):
        receipt = self.run_checks()
        (self.project / "review.md").write_text(" \n", encoding="utf-8")
        self.commit()
        self.assertNotEqual(self.verify("API-001", receipt["id"])[0], 0)
        fresh = self.run_checks()
        self.assertNotEqual(self.verify("API-001", fresh["id"])[0], 0)

    def test_deleted_or_downgraded_policy_cannot_bypass_review(self):
        self.policy.unlink()
        review = ("task", "verify", "API-001", "--reviewer", "qa", "--evidence", "review.md")
        self.assertNotEqual(self.command(*review)[0], 0)
        self.policy.write_text('{"required": false}', encoding="utf-8")
        self.assertNotEqual(self.command(*review)[0], 0)

    def test_mutating_check_leaves_remaining_checks_not_run(self):
        self.write_policy("from pathlib import Path; Path('changed.txt').touch()")
        self.commit()
        receipt = self.run_checks(status=1)
        self.assertEqual({check["name"]: check["status"] for check in receipt["checks"]},
                         {"integration": "FAIL", "unit": "NOT_RUN"})
        self.assertFalse(receipt["unchanged"])

    def test_approval_requires_review_of_new_commit(self):
        receipt = self.run_checks()
        code, _, err = self.verify("API-001", receipt["id"])
        self.assertEqual(code, 0, err)
        self.assertFalse(any(row["title"] == "verification_receipt" for row in memory.trace(self.project, "API-001")))
        (self.project / "implementation.py").write_text("VERSION = 2\n", encoding="utf-8")
        self.commit()
        code, _, err = self.approve()
        self.assertNotEqual(code, 0)
        self.assertIn("stale", err)
        fresh = self.run_checks()
        code, _, err = self.verify("API-001", fresh["id"])
        self.assertEqual(code, 0, err)
        code, _, err = self.approve()
        self.assertEqual(code, 0, err)
        self.assertTrue(any(row["title"] == "verification_receipt" for row in memory.trace(self.project, "API-001")))

    def test_approval_rejects_receipt_modified_after_review(self):
        receipt = self.run_checks()
        self.assertEqual(self.verify("API-001", receipt["id"])[0], 0)
        path = self.project / ".uasef/verification" / (receipt["id"] + ".json")
        with path.open("a", encoding="utf-8") as file:
            file.write("\n")
        code, _, err = self.approve()
        self.assertNotEqual(code, 0)
        self.assertIn("receipt changed after review", err)

    def test_approval_rejects_modified_ignored_review_evidence(self):
        self.git("rm", "--cached", "review.md")
        with (self.project / ".gitignore").open("a", encoding="utf-8") as file:
            file.write("\nreview.md\n")
        self.commit()
        receipt = self.run_checks()
        self.assertEqual(self.verify("API-001", receipt["id"])[0], 0)
        (self.project / "review.md").write_text("The review text changed.", encoding="utf-8")
        code, _, err = self.approve()
        self.assertNotEqual(code, 0)
        self.assertIn("evidence changed after review", err)
