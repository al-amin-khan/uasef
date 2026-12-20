import io
import json
import tempfile
import unittest
from pathlib import Path

from readiness_fixture import approved_inception
from uasef import agent_cli, builder, builder_mcp, cli, orchestrator as orch


class AssignmentTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.spec = self.root / "assignment.json"
        self.data = dict(name="Prooflane", goal="Review art", design="Gallery",
                         features=[dict(id="ART", title="Versioning", acceptance="Preserve versions")])
        self.spec.write_text(json.dumps(self.data))

    def init(self):
        self.assertEqual(cli.main(["init", str(self.root), "--existing", "--adapter", "codex"]), 0)

    def test_read_only_tools(self):
        graph = builder.plan(self.root)
        self.assertEqual(len(graph["tasks"]), 7)
        self.assertIn("BUILD-UX", graph["tasks"][3]["depends"])
        messages = [
            ("initialize", {}), ("notifications/initialized", {}), ("tools/list", {}),
            ("tools/call", {"name": "role_brief", "arguments": {"task_id": "BUILD-ART-UI"}}),
            ("tools/call", {"name": "role_brief", "arguments": {"task_id": "../.env"}}),
            ("tools/call", {"name": "assignment_plan"})]
        source = io.StringIO("\n".join(json.dumps(dict(jsonrpc="2.0", method=m, params=p,
                            **({} if i == 1 else {"id": i}))) for i, (m, p) in enumerate(messages)))
        out = io.StringIO()
        builder_mcp.serve(graph, source, out)
        rows = list(map(json.loads, out.getvalue().splitlines()))
        self.assertEqual(len(rows[1]["result"]["tools"]), 2)
        self.assertIn("Preserve versions", rows[2]["result"]["content"][0]["text"])
        self.assertIn("error", rows[3])
        self.assertEqual(json.loads(rows[4]["result"]["content"][0]["text"]), graph)
        self.assertFalse((self.root / ".uasef").exists())

    def test_work_resumes_one_planning_step_without_approving(self):
        self.assertEqual(cli.main(["init", str(self.root), "--existing", "--adapter", "codex",
                                   "--harness", "codex", "--idea", "Collect feedback"]), 0)
        work = ["builder", "work", "--project", str(self.root)]
        self.assertEqual(cli.main(work), 0)
        self.assertEqual(cli.main(work), 0)
        with orch.db(self.root) as conn:
            self.assertEqual([t["id"] for t in orch.list_tasks(conn)], ["PLAN-INIT-001"])
            self.assertEqual(conn.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
        self.assertEqual(cli.load(self.root)["tasks"][0]["status"], "in_progress")
        prompt = self.root / ".uasef/runs/preview-plan-init-001/prompt.md"
        self.assertIn("idea-brief.md", prompt.read_text(encoding="utf-8"))

    def test_headless_and_invalid_input(self):
        del self.data["design"]
        self.spec.write_text(json.dumps(self.data))
        self.assertEqual(len(builder.plan(self.root)["tasks"]), 5)
        self.data["features"] *= 2
        self.spec.write_text(json.dumps(self.data))
        with self.assertRaises(ValueError):
            builder.plan(self.root)

    def test_queue_rolls_back_and_obeys_readiness(self):
        self.init()
        graph = builder.plan(self.root)
        with orch.db(self.root) as conn:
            orch.add_task(conn, self.root, "BUILD-SHIP", "conflict", "devops-sre", "release-operations", "Test")
        with self.assertRaises(ValueError):
            builder.queue(self.root, graph)
        with orch.db(self.root) as conn:
            self.assertEqual(len(orch.list_tasks(conn)), 1)
            self.assertFalse(orch.ready_tasks(conn))

    def test_review_feedback_and_budget(self):
        self.init()
        builder.queue(self.root, builder.plan(self.root))
        with orch.db(self.root) as conn:
            self.assertFalse(orch.ready_tasks(conn))
        approved_inception(self.root)
        key = "BUILD-ARCH"
        with orch.db(self.root) as conn:
            self.assertEqual([t["id"] for t in orch.ready_tasks(conn)], [key])
        for attempt in range(3):
            with orch.db(self.root) as conn:
                orch.submit_manual(conn, self.root, key, "dev", ["assignment.json"])
            if attempt < 2:
                builder.revise(self.root, key, "Document recovery steps", "QA")
                agent_cli._dispatch(self.root, key, "manual", False)
                path = self.root / ".uasef/runs/manual-build-arch/prompt.md"
                self.assertIn("Document recovery steps", path.read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            builder.revise(self.root, key, "Document recovery steps", "QA")
