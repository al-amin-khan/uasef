"""Use a real disposable Git checkout without accessing a model or user data."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from uasef import assignment_run, assignment_review, cli, codex_runner, opencode, verification, worker_lock


@unittest.skipUnless(shutil.which("git"), "Git required")
class AssignmentRun(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / ".git" / "test-run"
        self.git("init", "-q")
        spec = {"name": "Example", "goal": "Review artwork", "design": "Responsive",
                "features": [{"id": "ART", "title": "Feedback", "acceptance": "Save comments"}]}
        (self.root / "assignment.json").write_text(json.dumps(spec))
        self.git("add", "assignment.json")
        self.git("-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-qm", "base")
        self.log.mkdir()
        self.out = io.StringIO()
        self.runner = patch.object(assignment_run.executor, "execute").start()
        self.addCleanup(patch.stopall)
        patch.object(codex_runner, "ensure_installed").start()
        patch.object(assignment_run.tempfile, "mkdtemp", return_value=str(self.log)).start()

    def git(self, *args):
        process = subprocess.run(["git", *args], cwd=self.root, capture_output=True)
        self.assertEqual(process.returncode, 0, process.stderr.decode(errors="replace"))

    def invoke(self, *args, feature="ART"):
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.out):
            return cli.main(["builder", "implement", feature, "--request", "Add replies",
                             "--project", str(self.root), *args])

    def candidate(self, status=0):
        policy = self.root / ".uasef/verification-policy.json"
        policy.parent.mkdir()
        policy.write_text(json.dumps({"required": True, "checks": {
            "unit": {"argv": [sys.executable, "-c", f"raise SystemExit({status})"]}}}))
        self.git("add", ".uasef/verification-policy.json")
        self.git("-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-qm", "policy")
        self.base = verification.revision(self.root)
        (self.root / "app.txt").write_text("new feature")
        self.git("add", "app.txt")
        self.git("-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-qm", "candidate")
        self.head = verification.revision(self.root)

    def review(self, *args):
        with contextlib.redirect_stdout(self.out), contextlib.redirect_stderr(self.out):
            return cli.main(["builder", "review", "ART", "--request", "Add replies", "--base=" + self.base,
                             "--project", str(self.root), *args])

    def report(self, *findings):
        payload = {"commit": self.head, "summary": "Inspected the change", "findings": findings}
        item = {"type": "agent_message", "text": json.dumps(payload)}
        (self.log / "runner.log").write_text(json.dumps({"type": "item.completed", "item": item}) + "\n")
        self.runner.return_value = (0, "")

    def test_review_runs_named_checks_before_separate_read_only_session(self):
        self.candidate()
        with patch.object(verification, "execute_suite") as suite:
            self.assertEqual(self.review(), 0)
            self.assertIn(self.head, self.out.getvalue())
            suite.assert_not_called()
            self.runner.assert_not_called()
        self.report()
        self.assertEqual(self.review("--model", "review-model", "--execute"), 0, self.out.getvalue())
        profile = self.runner.call_args.args[2]
        self.assertEqual((profile["sandbox"], profile["model"]), ("read-only", "review-model"))
        result = json.loads((self.log / "result.json").read_text())
        self.assertEqual(result["status"], "no_findings")
        self.assertEqual(result["verification"]["commit"], self.head)
        self.assertTrue(result["verification"]["passed"])
        self.assertFalse(result["approved"])
        self.assertEqual(verification.revision(self.root), self.head)

    def test_follow_up_requires_matching_findings_and_new_committed_changes(self):
        self.candidate()
        self.report("app.txt:1 Missing feedback link")
        self.assertEqual(self.review("--execute"), 1)
        prior = self.log / "result.json"
        record = json.loads(prior.read_text())
        self.assertEqual(self.review("--follow-up", str(prior)), 2)
        (self.root / "app.txt").write_text("added link")
        self.git("add", "app.txt")
        self.git("-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "-qm", "fix")
        self.head = verification.revision(self.root)
        for key, value in (("base", self.head), ("status", "stale"), ("feature", "OTHER")):
            prior.write_text(json.dumps(dict(record, **{key: value})))
            self.assertEqual(self.review("--follow-up", str(prior)), 2)
        self.assertEqual(self.runner.call_count, 1)
        prior.write_text(json.dumps(record))
        self.report()
        with patch.object(verification, "execute_suite", wraps=verification.execute_suite) as checks:
            self.assertEqual(self.review("--jobs", "2", "--follow-up", str(prior), "--execute"), 0)
            self.assertEqual(checks.call_args.kwargs["jobs"], 2)
        self.assertIn("Missing feedback link", (self.log / "prompt.md").read_text(encoding="utf-8"))
        self.assertFalse(json.loads(prior.read_text())["approved"])

    def test_findings_invalid_output_and_provider_failure_stop_review(self):
        self.candidate()
        self.report("app.txt:1 Incorrect version")
        self.assertEqual(self.review("--execute"), 1)
        self.assertEqual(json.loads((self.log / "result.json").read_text())["status"], "findings")
        self.report()
        log = self.log / "runner.log"
        log.write_text(log.read_text().replace(self.head, self.base))
        self.assertEqual(self.review("--execute"), 1)
        log.write_text("not a report")
        self.assertEqual(self.review("--execute"), 1)
        self.runner.return_value = (124, "timeout")
        self.assertEqual(self.review("--execute"), 124)

    def test_failed_checks_invalid_base_and_policy_edits_skip_reviewer(self):
        initial = verification.revision(self.root)
        self.candidate(1)
        self.assertEqual(self.review("--execute"), 1)
        for self.base in (initial, self.head, "--help", "0" * 40):
            self.assertEqual(self.review("--execute"), 2)
        self.runner.assert_not_called()

    def test_stale_review_is_discarded(self):
        self.candidate()
        self.report()
        def mutate(*args):
            (self.root / "app.txt").write_text("unexpected change")
            return 0, ""
        self.runner.side_effect = mutate
        self.assertEqual(self.review("--execute"), 1)
        result = json.loads((self.log / "result.json").read_text())
        self.assertEqual(result["status"], "stale")
        self.assertNotIn("review", result)

    def test_opt_in_repair_runs_once_and_still_requires_new_review(self):
        self.candidate()
        self.report("app.txt:1 Wrong revision")
        repair_dir = self.log / "repair"
        repair_dir.mkdir()
        with patch.object(assignment_run.tempfile, "mkdtemp", side_effect=[str(self.log), str(repair_dir)]):
            def run(root, name, profile, prompt, log, cwd, task):
                if name == "codex-read":
                    return 0, ""
                self.assertEqual(profile["sandbox"], "workspace-write")
                self.assertIn("Wrong revision", prompt.read_text(encoding="utf-8"))
                (root / "app.txt").write_text("corrected")
                return 0, ""
            self.runner.side_effect = run
            self.assertEqual(self.review("--repair", "--execute"), 1)
        self.assertEqual(self.runner.call_count, 2)
        result = json.loads((self.log / "result.json").read_text())
        self.assertEqual(result["status"], "repair_pending")
        self.assertFalse(result["approved"])
        self.assertFalse(json.loads((repair_dir / "result.json").read_text())["verified"])

    def test_preview_includes_each_layer_without_launch(self):
        self.assertEqual(self.invoke(), 0)
        for suffix in ("API", "UI", "QA"):
            self.assertIn("BUILD-ART-" + suffix, self.out.getvalue())
        self.assertEqual(self.invoke("--execute", feature="UNKNOWN"), 2)
        self.runner.assert_not_called()

    def test_opencode_requires_explicit_provider_model_even_in_preview(self):
        for options in [[], ["--model", "missing-provider"], ["--model", "test/x --auto"]]:
            self.assertEqual(self.invoke("--harness", "opencode", *options), 2)
        self.assertEqual(self.invoke("--harness", "opencode", "--model", "test/x:free"), 0)
        self.runner.assert_not_called()

    @patch.object(opencode, "ensure_installed")
    def test_opencode_review_and_repair_use_same_provider_without_approval(self, installed):
        self.candidate()
        repair = self.log / "repair"
        repair.mkdir()

        def run(root, name, profile, prompt, log, cwd, task):
            self.assertEqual(profile["model"], "provider/model")
            self.assertTrue(profile["standalone"])
            source = prompt.read_text(encoding="utf-8")
            if name == "opencode-read":
                self.assertEqual(profile["agent"], "plan")
                self.assertIn("+new feature", source)
                report = {"commit": self.head, "summary": "Checked", "findings": ["app.txt:1 Missing flag"]}
                log.write_text(json.dumps({"type": "text", "part": {"type": "text", "text": json.dumps(report)}}))
            else:
                self.assertEqual((name, profile["agent"]), ("opencode", "build"))
                self.assertIn("Missing flag", source)
                (root / "app.txt").write_text("fixed")
            return 0, ""

        self.runner.side_effect = run
        with patch.object(assignment_run.tempfile, "mkdtemp", side_effect=[str(self.log), str(repair)]):
            self.assertEqual(self.review("--harness", "opencode", "--model", "provider/model",
                                         "--repair", "--execute"), 1, self.out.getvalue())
        self.assertEqual(installed.call_count, 2)
        row = json.loads((self.log / "result.json").read_text())
        self.assertEqual((row["status"], row["harness"], row["approved"]), ("repair_pending", "opencode", False))
        self.assertFalse(json.loads((repair / "result.json").read_text())["verified"])

    def test_opencode_review_ignores_tool_output_and_rejects_stale_or_duplicate_fields(self):
        log = self.log / "runner.log"
        head = "a" * 40
        valid = json.dumps({"commit": head, "summary": "Reviewed", "findings": []})
        def text(body):
            return json.dumps({"type": "text", "part": {"type": "text", "text": body}})
        for bad in [valid.replace(head, "b"*40), valid[:-1] + ', "findings":[]}', ""]:
            log.write_text(text(valid) + "\n" + text(bad))
            with self.assertRaises(ValueError):
                assignment_review.read_report(log, head, "opencode")
        log.write_text(text(valid) + '\n{"type":"step_start"}\n' + text(valid).replace('"text"', '"tool_use"', 1))
        with self.assertRaises(ValueError):
            assignment_review.read_report(log, head, "opencode")

    def test_no_managed_or_dirty_or_concurrent_run(self):
        with worker_lock.own(self.root / ".git", "standalone"):
            self.assertEqual(self.invoke("--execute"), 2)
        (self.root / "pending.txt").write_text("uncommitted")
        self.assertEqual(self.invoke("--execute"), 2)
        (self.root / ".uasef").mkdir()
        (self.root / ".uasef/state.json").write_text("{}")
        self.assertEqual(self.invoke(), 2)
        self.assertIn("Managed project", self.out.getvalue())
        self.runner.assert_not_called()

    def test_no_change_or_failed_run_is_not_success(self):
        self.runner.return_value = (0, "")
        self.assertEqual(self.invoke("--execute"), 1)
        self.runner.return_value = (124, "timeout")
        self.assertEqual(self.invoke("--execute"), 124)
        self.assertEqual(self.runner.call_count, 2)

    def test_limited_run_hands_off_original_scope_without_provider_log(self):
        def interrupt(*args):
            (self.root / "app.txt").write_text("partial")
            (self.log / "codex-summary.json").write_text(json.dumps(
                {"failure_kind": "usage_limit", "message": "private provider detail"}))
            return 1, "limit"
        self.runner.side_effect = interrupt
        self.assertEqual(self.invoke("--execute"), 1)
        result = json.loads((self.log / "result.json").read_text())
        self.assertEqual(result["failure_kind"], "usage_limit")
        handoff = (self.log / "handoff.md").read_text(encoding="utf-8")
        self.assertIn(result["base"], handoff)
        self.assertIn("app.txt", handoff)
        self.assertIn("Requested change:", handoff)
        self.assertNotIn("private provider detail", handoff)
        self.assertEqual(self.runner.call_count, 1)

    def test_resume_only_an_unchanged_partial_diff_after_failure(self):
        source = self.root / "app.txt"
        def interrupt(*args):
            source.write_text("partial")
            return 124, "timeout"
        self.runner.side_effect = interrupt
        self.assertEqual(self.invoke("--execute"), 124)
        result = str(self.log / "result.json")
        self.assertEqual(self.invoke("--resume", result), 0)
        self.assertIn("interrupted implementation", self.out.getvalue())
        self.assertEqual(self.invoke("--resume", result, "--execute", feature="OTHER"), 2)
        source.write_text("another")
        self.assertEqual(self.invoke("--resume", result, "--execute"), 2)
        source.write_text("partial")
        self.git("add", "app.txt")
        self.assertEqual(self.invoke("--resume", result, "--execute"), 2)
        self.git("restore", "--staged", "app.txt")
        self.assertEqual(self.runner.call_count, 1)
        def resume(*args):
            self.assertEqual(source.read_text(), "partial")
            source.write_text("complete")
            return 0, ""
        self.runner.side_effect = resume
        self.assertEqual(self.invoke("--resume", result, "--execute"), 0, self.out.getvalue())
        self.assertEqual(source.read_text(), "complete")

    def test_workflow_changes_are_never_resumable(self):
        def interrupt(*args):
            (self.root / ".github").mkdir()
            (self.root / ".github/config").write_text("test")
            return 1, "error"
        self.runner.side_effect = interrupt
        self.assertEqual(self.invoke("--execute"), 1)
        self.assertNotIn("checkpoint", json.loads((self.log / "result.json").read_text()))

    def test_unexpected_workflow_edit_is_reported(self):
        def edit(*args):
            folder = self.root / ".github/workflows"
            folder.mkdir(parents=True)
            (folder / "ci.yml").write_text("changed")
            return 0, ""
        self.runner.side_effect = edit
        self.assertEqual(self.invoke("--execute"), 1)
        self.assertIn("Unexpected workflow", self.out.getvalue())

    def test_success_records_unverified_diff(self):
        def edit(root, name, profile, source, log, cwd, task_id):
            self.assertEqual(profile["sandbox"], "workspace-write")
            self.assertEqual(task_id, "BUILD-ART")
            self.assertIn("Add replies", source.read_text(encoding="utf-8"))
            (root / "notes.txt").write_text("changes")
            return 0, ""
        self.runner.side_effect = edit
        self.assertEqual(self.invoke("--execute"), 0, self.out.getvalue())
        result = json.loads((self.log / "result.json").read_text())
        self.assertFalse(result["verified"])
        self.assertEqual(result["files"], ["notes.txt"])

    def test_venv_launcher_precedes_stale_install(self):
        scripts = self.root / "scripts"
        scripts.mkdir()
        (scripts / ("uasef.exe" if os.name == "nt" else "uasef")).touch()
        with patch.object(sys, "prefix", str(self.root)), patch.object(sys, "executable", str(scripts / "python")):
            env = codex_runner.environment({}, "BUILD-ART", "codex", "prompt.md")
        self.assertEqual(env["PATH"].split(os.pathsep)[0], str(scripts))

    def test_windows_cache_locations_survive_environment_filter(self):
        # Restoring os.environ in place can drop empty Git config values on Windows.
        with patch.object(os, "environ", {**os.environ, "SYSTEMDRIVE": "C:", "PROGRAMDATA": "C:/ProgramData",
                                          "PRIVATE_TEST_TOKEN": "private"}):
            env = codex_runner.environment({}, "BUILD-ART", "codex", "prompt.md")
        self.assertEqual(env["SYSTEMDRIVE"], "C:")
        self.assertEqual(env["PROGRAMDATA"], "C:/ProgramData")
        self.assertNotIn("PRIVATE_TEST_TOKEN", env)

    def test_recovered_command_failure_is_not_turn_failure(self):
        path = self.log / "runner.log"
        events = [{"type": "item.completed", "item": {"type": "command_execution", "exit_code": code}}
                  for code in (1, 0)]
        events.extend([{"type": "item.completed", "item": {"type": "agent_message", "text": "Done"}},
                       {"type": "turn.completed"}])
        path.write_text("\n".join(map(json.dumps, events)))
        summary = codex_runner.inspect_log(path)
        self.assertEqual((summary["commands"], summary["unsuccessful_commands"]), (2, 1))
        self.assertFalse(summary["failed"] or summary["verified"])
