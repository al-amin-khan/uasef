import base64
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from examples.workorders import deploy_staging as stage
from examples.workorders import rehearse_release as release


ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "examples/workorders/app/__main__.py"


class HostedStagingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.target = self.directory / "staging"

    def bundle(self, name, source, *, drill=False):
        archive = self.directory / f"{name}.pyz"
        release.build_archive(archive, source)
        contents = archive.read_bytes()
        return {"schema_version": 1, "ci_run": 42, "deployment_run": 43, "actor": "maintainer", "rollback_drill": drill,
                "commit": "a" * 40, "policy_sha256": "b" * 64, "verification_sha256": "c" * 64,
                "artifact_sha256": release.sha256(contents), "artifact": base64.b64encode(contents).decode("ascii")}

    def receive(self, bundle):
        result = subprocess.run([sys.executable, "-m", "examples.workorders.deploy_staging", "receive",
                                 "--stage", str(self.target)], cwd=ROOT, input=json.dumps(bundle),
                                capture_output=True, text=True, timeout=30)
        return result, json.loads(result.stdout) if result.stdout else None

    def test_promotion_runs_on_installed_bytes_without_leaving_smoke_data(self):
        bundle = self.bundle("first", SOURCE.read_bytes())
        result, receipt = self.receive(bundle)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(receipt["outcome"], "PROMOTED")
        self.assertEqual(receipt["commit"], bundle["commit"])
        active = stage.current_release(self.target)
        self.assertEqual(active["artifact_sha256"], bundle["artifact_sha256"])
        installed = self.target / "releases" / f"{active['artifact_sha256']}.pyz"
        self.assertEqual(installed.read_bytes(), base64.b64decode(bundle["artifact"]))
        self.assertEqual(release.run(installed, self.target / "orders.sqlite3", "create", "Actual order")["id"], 1)

    def test_unhealthy_candidate_rolls_back_and_preserves_staging_data(self):
        stable = self.bundle("stable", SOURCE.read_bytes())
        self.assertEqual(self.receive(stable)[0].returncode, 0)
        installed = self.target / "releases" / f"{stable['artifact_sha256']}.pyz"
        database = self.target / "orders.sqlite3"
        release.run(installed, database, "create", "Actual order")
        bad = self.bundle("bad", b"raise SystemExit('unhealthy staging candidate')\n")
        result, receipt = self.receive(bad)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(receipt["outcome"], "ROLLED_BACK")
        self.assertEqual(stage.current_release(self.target)["artifact_sha256"], stable["artifact_sha256"])
        self.assertEqual(release.run(installed, database, "show", "1")["title"], "Actual order")
        with closing(sqlite3.connect(self.target / "deployments.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM receipts").fetchone()[0], 2)

    def test_approved_drill_rejects_distinct_healthy_candidate(self):
        stable = self.bundle("stable", SOURCE.read_bytes())
        self.assertEqual(self.receive(stable)[0].returncode, 0)
        candidate = self.bundle("candidate", SOURCE.read_bytes() + b"\n# Next release\n", drill=True)
        result, receipt = self.receive(candidate)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(receipt["outcome"], "ROLLED_BACK")
        self.assertTrue(receipt["rollback_drill"])
        self.assertEqual(stage.current_release(self.target)["artifact_sha256"], stable["artifact_sha256"])

    def test_tampered_archive_is_rejected_before_creating_staging_state(self):
        bundle = self.bundle("tampered", SOURCE.read_bytes())
        bundle["artifact_sha256"] = "0" * 64
        result, _ = self.receive(bundle)
        self.assertEqual(result.returncode, 1)
        self.assertIn("digest", result.stderr)
        self.assertFalse(self.target.exists())

    def test_candidate_is_hidden_from_readers_until_health_check_passes(self):
        stable = self.bundle("stable", SOURCE.read_bytes())
        self.assertTrue(stage.deploy(self.target, stable)[1])
        candidate = self.bundle("candidate", SOURCE.read_bytes() + b"\n# Next release\n")
        real_smoke = stage.smoke_staged

        def inspect_during_smoke(*args, **kwargs):
            self.assertEqual(stage.current_release(self.target)["artifact_sha256"], stable["artifact_sha256"])
            return real_smoke(*args, **kwargs)

        with patch.object(stage, "smoke_staged", side_effect=inspect_during_smoke):
            receipt, passed = stage.deploy(self.target, candidate)
        self.assertTrue(passed)
        self.assertEqual(receipt["active_release"]["artifact_sha256"], candidate["artifact_sha256"])

    def test_prepare_transfers_the_published_bytes_and_checks_the_manifest(self):
        bundle = self.bundle("workorders", SOURCE.read_bytes())
        identity = {name: bundle[name] for name in ("commit", "policy_sha256", "verification_sha256")}
        digest = bundle["artifact_sha256"]
        manifest = {**identity, "artifact": {"name": "workorders.pyz", "sha256": digest},
                    "environment": "disposable-staging", "requirement": "WO-001", "smoke": "PASS",
                    "failed_rollout": {"status": "ROLLED_BACK", "active_artifact_sha256": digest},
                    "database_restore": {"status": "PASS"}}
        path = self.directory / "release.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with patch.object(stage, "verified_inputs", return_value=(b"unused build source", identity)):
            prepared = stage.prepare(ROOT, self.directory, self.directory / "verification.json", 42, 43, "maintainer", False)
            self.assertEqual(prepared, bundle)
            (self.directory / "workorders.pyz").write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "artifact and rehearsal evidence"):
                stage.prepare(ROOT, self.directory, self.directory / "verification.json", 42, 43, "maintainer", False)
