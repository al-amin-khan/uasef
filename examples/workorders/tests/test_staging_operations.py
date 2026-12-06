import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from examples.workorders import operate_staging as ops
from examples.workorders import rehearse_release as release


SOURCE = Path(__file__).resolve().parents[1] / "app" / "__main__.py"


class StagingOperationsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.stage = Path(temporary.name)
        self.artifact = self.stage / "workorders.pyz"
        release.build_archive(self.artifact, SOURCE.read_bytes())
        digest = release.sha256(self.artifact.read_bytes())
        self.manifest = {"commit": "a" * 40, "policy_sha256": "b" * 64, "verification_sha256": "c" * 64,
                         "artifact": {"name": self.artifact.name, "sha256": digest}, "smoke": "PASS"}
        (self.stage / "release.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def test_rehearsal_records_an_actionable_alert_and_measured_restore(self):
        result = ops.rehearse(self.stage)
        self.assertEqual(result["health"]["status"], "PASS")
        alert = result["failure_probe"]
        self.assertEqual(alert["alert"]["code"], "artifact_integrity")
        self.assertEqual(alert["commit"], self.manifest["commit"])
        self.assertTrue(alert["alert"]["action"])
        self.assertEqual(result["recovery"]["verified_order_id"], 1)
        self.assertEqual(result["recovery"]["post_backup_orders_absent"], 1)
        self.assertGreaterEqual(result["recovery"]["restore_seconds"], 0)
        self.assertGreaterEqual(result["recovery"]["snapshot_age_at_failure_seconds"], 0)
        self.assertFalse((self.stage / "orders.sqlite3").exists())

    def test_invalid_active_digest_is_reported_before_invoking_the_app(self):
        with patch.object(ops, "current_release", return_value={"commit": "a" * 40, "artifact_sha256": "../escape"}), \
                patch.object(ops, "smoke_staged", side_effect=AssertionError("Unsafe artifact ran")):
            result = ops.health(self.stage)
        self.assertEqual(result["alert"]["code"], "release_registry")

    def test_missing_release_is_an_actionable_failure(self):
        result = ops.health(self.stage)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["alert"]["code"], "release_registry")
