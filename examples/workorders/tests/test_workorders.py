from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipapp


SOURCE = Path(__file__).resolve().parents[1] / "app"


class WorkOrdersTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stage = Path(tmp.name)
        self.artifact = self.stage / "workorders.pyz"
        self.database = self.stage / "orders.sqlite3"
        zipapp.create_archive(SOURCE, self.artifact)

    def invoke(self, *args):
        return subprocess.run([sys.executable, self.artifact, "--database", self.database, *args],
                              cwd=self.stage, capture_output=True, text=True, timeout=10)

    def command(self, *args):
        result = self.invoke(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_packaged_app_creates_assigns_and_reopens_an_order(self):
        self.assertEqual(self.command("migrate"), {"schema_version": 1})
        order = self.command("create", "Replace filter")
        self.assertEqual(order, {"id": 1, "title": "Replace filter", "assignee": None})
        self.assertEqual(self.command("assign", str(order["id"]), "Sam")["assignee"], "Sam")
        self.command("migrate")
        self.assertEqual(self.command("show", str(order["id"])),
                         {"id": 1, "title": "Replace filter", "assignee": "Sam"})

    def test_uninitialized_or_missing_order_leaves_data_untouched(self):
        self.assertNotEqual(self.invoke("show", "1").returncode, 0)
        self.assertFalse(self.database.exists())
        self.command("migrate")
        result = self.invoke("assign", "1", "Sam")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Work order 1 does not exist", result.stderr)
        self.assertEqual(self.command("create", "Replace filter")["assignee"], None)

    def test_blank_title_or_assignee_is_rejected(self):
        self.command("migrate")
        self.assertNotEqual(self.invoke("create", "  ").returncode, 0)
        order = self.command("create", "Replace filter")
        self.assertNotEqual(self.invoke("assign", str(order["id"]), "  ").returncode, 0)
        self.assertIsNone(self.command("show", str(order["id"]))["assignee"])

    def test_future_schema_is_left_for_a_compatible_release(self):
        self.command("migrate")
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA user_version = 99")
        result = self.invoke("migrate")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsupported database schema 99", result.stderr)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 99)
