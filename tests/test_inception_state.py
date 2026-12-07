"""Regression tests for interrupted and concurrent inception state updates."""

from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from uasef import cli


class InceptionStateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name) / "project"
        self.assertEqual(self.run_cli("init", str(self.project), "--adapter", "codex")[0], 0)

    def run_cli(self, *args):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            result = cli.main(list(args))
        return result, output.getvalue(), errors.getvalue()

    def wait_for_file(self, path, process):
        deadline = time.monotonic() + 15
        while not path.exists():
            if process.poll() is not None:
                self.fail(f"Child exited before {path.name}: {process.communicate()}")
            if time.monotonic() >= deadline:
                self.fail(f"Child did not reach {path.name}")
            time.sleep(0.02)

    def launch(self, source):
        process = subprocess.Popen(
            [sys.executable, "-c", source, str(self.project)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        def cleanup():
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=10)

        self.addCleanup(cleanup)
        return process

    def test_overlapping_starts_only_record_one_transition(self):
        first = self.launch("""
from pathlib import Path
import sys
import time
from uasef import cli

project = Path(sys.argv[1])
save = cli.save

def pause_before_save(target, state):
    (project / 'first-ready').touch()
    deadline = time.monotonic() + 15
    while not (project / 'release-first').exists():
        if time.monotonic() >= deadline:
            raise RuntimeError('First writer was not released')
        time.sleep(0.02)
    save(target, state)

cli.save = pause_before_save
sys.exit(cli.main(['start', 'INIT-001', '--project', str(project)]))
""")
        self.wait_for_file(self.project / "first-ready", first)
        second = self.launch("""
from pathlib import Path
import sys
from uasef import cli

project = Path(sys.argv[1])
(project / 'second-ready').touch()
sys.exit(cli.main(['start', 'INIT-001', '--project', str(project)]))
""")
        self.wait_for_file(self.project / "second-ready", second)
        try:
            second.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        self.assertEqual(cli.load(self.project)["tasks"][0]["status"], "pending")
        (self.project / "release-first").touch()
        first_result = first.communicate(timeout=15)
        second_result = second.communicate(timeout=15)
        self.assertEqual(first.returncode, 0, first_result)
        self.assertEqual(second.returncode, 2, second_result)
        self.assertIn("Cannot start INIT-001: in_progress", second_result[1])
        state = cli.load(self.project)
        self.assertEqual([e["action"] for e in state["audit"]], ["init", "start"])

    def test_failed_replace_preserves_state_and_releases_writer(self):
        target = cli.state_path(self.project)
        before = target.read_bytes()
        with patch("os.replace", side_effect=OSError("simulated write failure")):
            code, output, errors = self.run_cli("start", "INIT-001", "--project", str(self.project))
        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        self.assertIn("simulated write failure", errors)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(list(target.parent.glob(".state-*.tmp")), [])
        self.assertEqual(self.run_cli("start", "INIT-001", "--project", str(self.project))[0], 0)

    def test_interrupted_writer_does_not_leave_the_project_locked(self):
        target = cli.state_path(self.project)
        before = target.read_bytes()
        interrupted = self.launch("""
import os
import sys
from uasef import cli

def interrupt_before_replace(source, destination):
    os._exit(47)

os.replace = interrupt_before_replace
sys.exit(cli.main(['start', 'INIT-001', '--project', sys.argv[1]]))
""")
        result = interrupted.communicate(timeout=15)
        self.assertEqual(interrupted.returncode, 47, result)
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(self.run_cli("start", "INIT-001", "--project", str(self.project))[0], 0)

    def test_upgrade_preserves_legacy_work_and_rejects_unknown_schema(self):
        state = cli.load(self.project)
        state["framework_version"] = "0.1.0"
        original_task = state["tasks"][0]
        original_task.update(status="completed", evidence=["notes.md"], finished_at="2025-01-01T00:00:00+00:00")
        state["audit"].append({"action": "complete", "task": original_task["id"],
                               "at": original_task["finished_at"], "note": "legacy decision"})
        target = cli.state_path(self.project)
        cli.write_json(target, state)
        (target.parent / "inception-lock.sqlite3").unlink()
        ignored = target.parent / ".gitignore"
        ignored.write_text("project-local-pattern\n", encoding="utf-8")
        instructions = self.project / "AGENTS.md"
        instructions.write_text("Project-specific guidance\n", encoding="utf-8")

        result = self.run_cli("upgrade", "--project", str(self.project), "--adapter", "codex")
        self.assertEqual(result[0], 0, result)
        upgraded = cli.load(self.project)
        self.assertEqual(upgraded["framework_version"], cli.VERSION)
        self.assertEqual(upgraded["schema_version"], 1)
        self.assertEqual(upgraded["tasks"], state["tasks"])
        self.assertEqual(upgraded["audit"][:-1], state["audit"])
        self.assertEqual(upgraded["audit"][-1]["action"], "framework_upgrade")
        self.assertEqual(instructions.read_text(encoding="utf-8"), "Project-specific guidance\n")
        self.assertIn("project-local-pattern", ignored.read_text(encoding="utf-8").splitlines())
        self.assertIn("inception-lock.sqlite3*", ignored.read_text(encoding="utf-8").splitlines())

        upgraded["schema_version"] = 999
        cli.write_json(target, upgraded)
        before = target.read_bytes()
        hook = self.project / "lefthook.yml"
        self.assertFalse(hook.exists())
        result = self.run_cli("upgrade", "--project", str(self.project), "--git-hooks")
        self.assertEqual(result[0], 2, result)
        self.assertEqual(target.read_bytes(), before)
        self.assertFalse(hook.exists())
