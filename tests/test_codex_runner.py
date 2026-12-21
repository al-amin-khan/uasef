import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from readiness_fixture import approved_inception
from uasef import agent_cli, cli, codex_runner, executor, orchestrator, routing

MOCK = """
import sys, json
assert sys.argv[1:] == ["exec","--sandbox","workspace-write","--ephemeral","--json","-"]
assert "Implement review" in sys.stdin.read()
print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":"Ready for review"}}))
print(json.dumps({"type":"turn.completed"}))
"""


class CodexTests(unittest.TestCase):
    def test_interrupted_run_keeps_safe_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "runner.log"
            log.write_text('{"type":"item.completed","item":{"type":"command_execution","exit_code":0}}\n'
                           '{"type":"turn.failed","error":{"message":"Usage limit reached for PRIVATE"}}\n')
            with patch.object(codex_runner, "run", return_value=(1, "")), patch.object(
                    codex_runner, "environment", return_value={}):
                code, message = codex_runner.execute("codex", {"argv": ["codex"]}, None, log, tmp, "", 1, None)
            summary = json.loads(log.with_name("codex-summary.json").read_text())
            self.assertEqual(code, 1)
            self.assertIn("usage limit", message)
            self.assertEqual(summary["failure_kind"], "usage_limit")
            self.assertEqual(summary["commands"], 1)
            self.assertTrue(summary["failed"])
            self.assertFalse(summary["verified"])
            self.assertNotIn("PRIVATE", str(summary) + message)

    def test_timeout_preserves_process_error_and_partial_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "runner.log"
            log.write_text('{"type":"item.completed","item":{"type":"agent_message","text":"usage limit"}}\n{')
            with patch.object(codex_runner, "run", return_value=(124, "Runner timeout")), patch.object(
                    codex_runner, "environment", return_value={}):
                result = codex_runner.execute("codex", {"argv": ["codex"]}, None, log, tmp, "", 1, None)
            self.assertEqual(result, (124, "Runner timeout"))
            summary = json.loads(log.with_name("codex-summary.json").read_text())
            self.assertTrue(summary["failed"])
            self.assertEqual(summary["exit_code"], 124)
            self.assertNotIn("failure_kind", summary)

    def test_cli_contract(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp)
            self.assertEqual(cli.main(["init", temp, "--adapter", "codex", "--harness", "codex"]), 0)
            approved_inception(p)
            cfg = executor.load_runner_config(p)
            self.assertEqual(routing.select(cfg, {"role": "qa-engineer"}), "codex-read")
            with orchestrator.db(p) as conn:
                orchestrator.add_task(conn, p, "TASK-A", "Implement review", "backend-engineer",
                                      "feature-implementation", "Retain all revisions")
            self.assertEqual(agent_cli._dispatch(p, "TASK-A", "auto", False).exit_code, 0)
            command = codex_runner.command(cfg["profiles"]["codex"])
            with patch.object(codex_runner, "ensure_installed"), patch.object(
                    codex_runner, "command", return_value=[sys.executable, "-c", MOCK, *command[1:]]):
                result = agent_cli._dispatch(p, "TASK-A", "auto", True)
            self.assertEqual(result.exit_code, 0, result.message)
            with orchestrator.db(p) as conn:
                self.assertEqual(orchestrator.task(conn, "TASK-A")["status"], "awaiting_review")
            summary = next((p / ".uasef/runs").glob("*/codex-summary.json"))
            self.assertFalse(json.loads(summary.read_text())["verified"])

    def test_failed_events_and_sandbox(self):
        with self.assertRaises(ValueError):
            codex_runner.command({"argv": ["codex"], "sandbox": "danger-full-access"})
        with self.assertRaises(ValueError):
            codex_runner.command({"argv": ["codex", "--trust"]})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events"
            path.write_text('not JSON\n{"type":"turn.failed"}\n')
            result = codex_runner.inspect_log(path)
            self.assertTrue(result["failed"])
            self.assertFalse(result["completed"] or result["response"])
