"""Guided intake behavior, cancellation, and compatibility."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uasef import cli


class IntakeTests(unittest.TestCase):
    def run_setup(self, target, responses, *flags):
        with patch('builtins.input', side_effect=responses), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return cli.main(['init', str(target), '-i', *flags])

    def test_create_persists_answers_without_approving_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'demo'
            answers = ['', 'Demo', 'Track stock', 'Store owners', 'Stock entry', 'Billing', 'Help me choose', 'No budget', 'Accurate counts', 'codex', 'create']
            self.assertEqual(self.run_setup(target, answers), 0)
            state = cli.load(target)
            self.assertIn('Store owners', state['idea'])
            self.assertIn('No budget', (target / 'docs/00-inception/idea-brief.md').read_text(encoding='utf-8'))
            self.assertTrue(all(t['status'] == 'pending' for t in state['tasks']))

    def test_cancel_interrupt_and_eof_create_nothing(self):
        for ending in ('cancel', EOFError(), KeyboardInterrupt()):
            with self.subTest(ending=ending), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / 'demo'
                self.assertEqual(self.run_setup(target, ['', '', 'Idea'] + [''] * 7 + [ending]), 0)
                self.assertFalse(target.exists())

    def test_edit_and_invalid_adapter(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'demo'
            first = ['', '', 'Old idea'] + [''] * 6 + ['invalid', 'codex', 'edit']
            second = ['', '', 'New idea'] + [''] * 7 + ['create']
            self.assertEqual(self.run_setup(target, first + second), 0)
            self.assertTrue(cli.load(target)['idea'].startswith('New idea'))

    def test_existing_files_remain_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            keep = target / 'README.md'
            keep.write_text('Keep this', encoding='utf-8')
            self.assertEqual(self.run_setup(target, ['']), 2)
            self.assertFalse((target / '.uasef').exists())
            self.assertEqual(self.run_setup(target, ['', '', 'Idea'] + [''] * 7 + ['create'], '--existing'), 0)
            self.assertEqual(keep.read_text(encoding='utf-8'), 'Keep this')

    def test_interrupted_draft_resumes_and_edits_only_the_selected_answer(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "demo"
            draft = Path(tmp) / "intake.json"
            options = ("--draft", str(draft))
            self.assertEqual(self.run_setup(target, ["", "Pilot", "Track stock", "Managers", EOFError()], *options), 0)
            self.assertFalse(target.exists())
            self.assertEqual(json.loads(draft.read_bytes())["answers"]["users"], "Managers")

            responses = ["Stock checks", "Billing", "", "No budget", "Accurate counts", "codex",
                         "edit-answer", "users", "Store operators", "create"]
            self.assertEqual(self.run_setup(target, responses, *options), 0)
            state = cli.load(target)
            self.assertEqual(state["name"], "Pilot")
            self.assertIn("Store operators", state["idea"])
            self.assertNotIn("Managers", state["idea"])
            self.assertIn("Stock checks", state["idea"])
            self.assertTrue(all(task["status"] == "pending" for task in state["tasks"]))

    def test_draft_cannot_create_project_directory_or_clobber_an_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "demo"
            self.assertEqual(self.run_setup(target, [""], "--draft", str(target / "draft.json")), 2)
            self.assertFalse(target.exists())
            draft = Path(tmp) / "existing.json"
            contents = b'{"notes":"keep this"}'
            draft.write_bytes(contents)
            self.assertEqual(self.run_setup(target, [], "--draft", str(draft)), 2)
            self.assertEqual(draft.read_bytes(), contents)
            self.assertFalse(target.exists())

    def test_older_session_cannot_overwrite_a_newer_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "demo"
            draft = Path(tmp) / "intake.json"
            options = ("--draft", str(draft))
            self.assertEqual(self.run_setup(target, ["", "", EOFError()], *options), 0)
            updated = json.loads(draft.read_bytes())
            updated["answers"]["name"] = "Newer project name"

            def enter_idea():
                draft.write_text(json.dumps(updated), encoding="utf-8")
                yield "Track stock"

            self.assertEqual(self.run_setup(target, enter_idea(), *options), 2)
            self.assertEqual(json.loads(draft.read_bytes()), updated)
            self.assertFalse(target.exists())

    def test_completed_draft_returns_to_review_and_rejects_stale_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "demo"
            draft = Path(tmp) / "intake.json"
            options = ("--draft", str(draft))
            self.assertEqual(self.run_setup(target, ["", "", "Track stock"] + [""] * 7 + ["cancel"], *options), 0)
            updated = json.loads(draft.read_bytes())
            updated["answers"]["idea"] = "Track perishable stock"

            def confirm_stale_review():
                draft.write_text(json.dumps(updated), encoding="utf-8")
                yield "create"

            self.assertEqual(self.run_setup(target, confirm_stale_review(), *options), 2)
            self.assertFalse(target.exists())
            self.assertEqual(self.run_setup(target, ["create"], *options), 0)
            self.assertTrue(cli.load(target)["idea"].startswith("Track perishable stock"))
