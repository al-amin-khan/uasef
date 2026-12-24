"""OpenCode CLI contract tests: no provider network or real model required."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from uasef import cli, opencode, orchestrator as orch


class StandaloneOpenCode(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.app = self.home / "app"
        self.app.mkdir()
        self.prompt = self.home / "prompt.md"
        self.prompt.write_text("Review this assignment")
        self.log = self.home / "runner.log"
        self.profile = {"agent": "plan", "type": "opencode", "standalone": True,
                        "argv": ["opencode"], "model": "provider/model"}
        self.answer = {"type": "text", "sessionID": "one", "part": {"type": "text", "text": "OK"}}
        self.stop = {"type": "step_finish", "sessionID": "one", "part": {"reason": "stop"}}

    def run_events(self, events, status=0):
        def run(cmd, cwd, env, timeout, log, **kwargs):
            self.assertEqual(cwd, self.app.resolve())
            self.assertEqual(Path(cmd[cmd.index("--file") + 1]), self.prompt.resolve())
            self.assertIn("--standalone", cmd)
            self.assertNotIn("--auto", cmd)
            self.assertNotIn("TEST_CREDENTIAL", env)
            rules = json.loads(env["OPENCODE_CONFIG_CONTENT"])["permissions"]
            self.assertEqual(rules[0], {"action": "*", "resource": "*", "effect": "deny"})
            self.assertFalse(any(r["action"] in ("shell", "edit") and r["effect"] == "allow" for r in rules))
            log.write_text("".join(json.dumps(item)+"\n" for item in events))
            return status, ""
        with patch("uasef.managed_process.run", side_effect=run), patch("os.environ", dict(os.environ, TEST_CREDENTIAL="private")):
            return opencode.execute_opencode("opencode-read", self.profile, self.prompt, self.log,
                                             self.app, "REVIEW-ART", 60)[0]

    def test_review_never_writes_prompt_or_configuration_into_checkout(self):
        self.assertEqual(self.run_events([{"type": "retry"}, self.answer, self.stop]), 0)
        self.assertEqual(list(self.app.iterdir()), [])
        summary = json.loads((self.home / "opencode-summary.json").read_text())
        self.assertEqual((summary["completed"], summary["retries"], summary["verified"]), (True, 1, False))

    def test_reject_incomplete_mixed_or_failed_session(self):
        for events in [[], [self.answer], [self.stop], [self.answer, self.stop, {"type": "step_start"}],
                       [self.answer, dict(self.stop, sessionID="two")],
                       [self.answer, dict(self.stop, part={"reason": "length"})],
                       [self.answer, self.stop, {"type": "error", "error": "secret"}]]:
            self.assertEqual(self.run_events(events), 1)
        self.assertEqual(self.run_events([{"type": "error", "error": "secret"}], 9), 9)
        self.assertNotIn("secret", (self.home / "opencode-summary.json").read_text())

    def test_live_failure_shapes_keep_only_category(self):
        for error, kind in [({"status": 429, "response": "secret"}, "usage_limit"),
                            ({"message": "Usage limit exceeded for secret"}, "usage_limit"),
                            ({"message": "Model unavailable: secret"}, "model_unavailable")]:
            self.assertEqual(self.run_events([{"type": "error", "error": error}], 1), 1)
            body = (self.home / "opencode-summary.json").read_text()
            self.assertEqual(json.loads(body)["failure_kind"], kind)
            self.assertNotIn("secret", body)

    def test_stop_requires_matching_answer_and_complete_stream(self):
        for events in [[dict(self.answer, sessionID=None), self.stop],
                       [self.answer, dict(self.stop, sessionID="")],
                       [self.answer, self.stop, self.stop],
                       [self.answer, self.stop, {"type": "unexpected"}],
                       [self.answer, self.stop, None]]:
            self.assertEqual(self.run_events(events), 1)
        self.log.write_text(json.dumps(self.answer) + "\n" + json.dumps(self.stop) + '\n{"type":')
        self.assertFalse(opencode._inspect_events(self.log, self.home / "summary.json")["completed"])

    def test_private_tool_progress_counts_survive_timeout(self):
        events = [{"type": "tool_use", "sessionID": "one",
                   "part": {"tool": tool, "state": {"status": status, "output": "private"}}}
                  for tool, status in [("read", "completed"), ("edit", "error"), ("write", "completed")]]
        self.assertEqual(self.run_events(events, 124), 124)
        body = (self.home / "opencode-summary.json").read_text()
        self.assertNotIn("private", body)
        summary = json.loads(body)
        self.assertEqual((summary["tools"], summary["failed_tools"], summary["edit_calls"]), (3, 1, 1))

    def test_offline_diagnosis_is_private_and_read_only(self):
        answer = dict(self.answer, sessionID="private", part={"type": "text", "text": "private"})
        stop = dict(self.stop, sessionID="private")
        for events, status in [([], "empty_output"), ([answer], "incomplete"),
                               ([answer, self.stop], "mixed_sessions"),
                               ([answer, stop], "response_complete"),
                               ([{"type": "error", "error": {"status": 429, "message": "private"}}], "usage_limit"),
                               ([answer, stop, None], "malformed_output")]:
            body = "".join(json.dumps(event) + "\n" for event in events)
            self.log.write_text(body)
            out = io.StringIO()
            with patch("subprocess.Popen", side_effect=AssertionError), contextlib.redirect_stdout(out):
                code = cli.main(["builder", "diagnose", str(self.log)])
            self.assertEqual(code, int(status != "response_complete"))
            self.assertNotIn("private", out.getvalue())
            row = json.loads(out.getvalue())
            self.assertEqual((row["status"], row["verified"]), (status, False))
            self.assertEqual(self.log.read_text(), body)
            self.assertFalse((self.home / "opencode-summary.json").exists())


MOCK_CLI = '''import json, os, pathlib, sys
args=sys.argv[1:]
if args == ['--version']:
    print('opencode mock-1.0')
    sys.exit(0)
if args == ['run', '--help']:
    print('Usage: run --file --format --agent --model')
    sys.exit(0)
if not args or args[0] != 'run':
    sys.exit(4)
if '--file' not in args or '--format' not in args or '--agent' not in args:
    sys.exit(5)
file=pathlib.Path(args[args.index('--file')+1])
text=file.read_text(encoding='utf-8')
if '# UASEF Scoped Task API-001' not in text or 'backend-engineer' not in text:
    sys.exit(6)
if not str(file.resolve()).startswith(str(pathlib.Path.cwd().resolve())):
    sys.exit(7)
if 'UASEF_TASK_ID' not in os.environ:
    sys.exit(8)
if 'UASEF_LEAK_TEST_SECRET' in os.environ:
    sys.exit(9)
if os.environ.get('UASEF_ALLOWED_TEST') != 'visible':
    sys.exit(10)
print(json.dumps({'type': 'text', 'sessionID': 'ses_mock123', 'part': {'type': 'text', 'text': 'Work done'}}))
if os.environ.get('UASEF_MOCK_ERROR') == 'yes':
    print(json.dumps({'type': 'error', 'error': 'provider unavailable'}))
'''


class OpenCodeIntegration(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project=Path(tmp.name)/'app'
        self.mock=Path(tmp.name)/'mock_opencode.py'
        self.mock.write_text(MOCK_CLI, encoding='utf-8')
        self.assertEqual(self.call('init',str(self.project),'--adapter','opencode'),0,self.output)
        from readiness_fixture import approved_inception
        approved_inception(self.project)
        self.assertEqual(self.call('task','add','API-001','--title','Implement endpoint',
            '--role','backend-engineer','--skill','feature-implementation',
            '--acceptance','Tests must pass','--project',str(self.project)),0,self.output)
        self.config={
            'profiles':{'manual':{'type':'manual'},'opencode':{
                'type':'opencode','argv':[sys.executable,str(self.mock)],
                'agent':'build','timeout_seconds':20,'env_allowlist':['UASEF_ALLOWED_TEST','UASEF_MOCK_ERROR']}},
            'routing':{'defaults':['opencode'],'by_role':{}}}
        self.write_config()

    def write_config(self):
        (self.project/'.uasef/runners.json').write_text(json.dumps(self.config),encoding='utf-8')

    def call(self,*args):
        buf=io.StringIO()
        with contextlib.redirect_stdout(buf),contextlib.redirect_stderr(buf):
            code=cli.main(list(args))
        self.output=buf.getvalue()
        return code

    def test_agent_export_and_skills(self):
        self.assertTrue((self.project/'.opencode/agents/backend-engineer.md').exists())
        self.assertIn('mode: subagent',(self.project/'.opencode/agents/backend-engineer.md').read_text())
        self.assertTrue((self.project/'.agents/skills/feature-implementation/SKILL.md').exists())
        self.assertFalse((self.project/'.opencode/skills').exists())
        self.assertEqual(self.call('validate','--project',str(self.project)),0,self.output)

    def test_preview_does_not_execute(self):
        self.assertEqual(self.call('dispatch','API-001','--profile','opencode','--project',str(self.project)),0,self.output)
        self.assertIn('Dry run only',self.output)
        with orch.db(self.project) as db:
            self.assertEqual(orch.task(db,'API-001')['status'],'queued')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM runs').fetchone()[0],0)

    def test_doctor(self):
        self.assertEqual(self.call('opencode','doctor','--project',str(self.project)),0,self.output)
        self.assertIn('flags verified',self.output)

    def test_execute_and_summary(self):
        # Clearing and repopulating the Windows environment loses empty Git config values.
        with patch("os.environ", dict(os.environ, UASEF_ALLOWED_TEST="visible", UASEF_LEAK_TEST_SECRET="private")):
            self.assertEqual(self.call('dispatch','API-001','--profile','auto','--execute','--project',str(self.project)),0,self.output)
        with orch.db(self.project) as db:
            self.assertEqual(orch.task(db,'API-001')['status'],'awaiting_review')
            log=Path(db.execute('SELECT log_path FROM runs').fetchone()[0])
        summary=json.loads(log.with_name('opencode-summary.json').read_text())
        self.assertEqual(summary['events'],1)
        self.assertEqual(summary['session_ids'],['ses_mock123'])
        self.assertEqual(summary['errors'],[])
        self.assertFalse(summary['verified'])
        self.assertIn('"type": "text"',log.read_text())
        self.assertTrue(log.with_name('runner.stderr.log').exists())

    def test_error_event_fails_run_even_exit_zero(self):
        with patch("os.environ", dict(os.environ, UASEF_ALLOWED_TEST="visible", UASEF_MOCK_ERROR="yes")):
            self.assertEqual(self.call('dispatch','API-001','--profile','opencode','--execute','--project',str(self.project)),1,self.output)
        with orch.db(self.project) as db:
            self.assertEqual(orch.task(db,'API-001')['status'],'failed')
            self.assertEqual(db.execute('SELECT exit_code FROM runs').fetchone()[0],1)

    def test_invalid_profile_does_not_claim_task(self):
        self.config['profiles']['opencode']['model']='not a valid model'
        self.write_config()
        self.assertEqual(self.call('dispatch','API-001','--profile','opencode','--execute','--project',str(self.project)),2)
        with orch.db(self.project) as db:
            self.assertEqual(orch.task(db,'API-001')['status'],'queued')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM runs').fetchone()[0],0)

    def test_missing_executable_does_not_claim_task(self):
        self.config['profiles']['opencode']['argv']=['opencode-unknown-binary-uasef-test']
        self.write_config()
        self.assertEqual(self.call('dispatch','API-001','--profile','opencode','--execute','--project',str(self.project)),2)
        self.assertIn('not found',self.output)
        with orch.db(self.project) as db:
            self.assertEqual(orch.task(db,'API-001')['status'],'queued')

    def test_git_worktree_prompt_is_inside_workspace(self):
        subprocess.run(['git','init','-q',str(self.project)],check=True)
        subprocess.run(['git','-C',str(self.project),'add','AGENTS.md','.agents','.opencode'],check=True)
        subprocess.run(['git','-C',str(self.project),'-c','user.name=Test','-c','user.email=test@example.com','commit','-qm','baseline'],check=True)
        with patch("os.environ", dict(os.environ, UASEF_ALLOWED_TEST="visible")):
            self.assertEqual(self.call('dispatch','API-001','--profile','opencode','--execute','--worktree','--project',str(self.project)),0,self.output)
        with orch.db(self.project) as db:
            self.assertEqual(orch.task(db,'API-001')['status'],'awaiting_review')
            run=db.execute('SELECT workspace FROM runs').fetchone()[0]
        self.assertTrue((Path(run)/'.opencode/agents/backend-engineer.md').exists())
        self.assertTrue(list((Path(run)/'.uasef/runs').glob('*/opencode-task.md')))


if __name__ == '__main__':
    unittest.main()
