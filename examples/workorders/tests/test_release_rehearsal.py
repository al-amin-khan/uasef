from pathlib import Path
import tempfile
import unittest

from examples.workorders import rehearse_release as release


SOURCE = Path(__file__).resolve().parents[1] / "app" / "__main__.py"


class ReleaseRehearsalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stage = Path(tmp.name)
        self.stable = self.stage / "workorders.pyz"
        release.build_archive(self.stable, SOURCE.read_bytes())
        self.stable_sha = release.sha256(self.stable.read_bytes())

    def test_bad_candidate_restores_the_previous_active_artifact(self):
        installed = release.activate(self.stage, self.stable, self.stable_sha)
        self.assertEqual(installed.read_bytes(), self.stable.read_bytes())
        bad = self.stage / "bad.pyz"
        release.build_archive(bad, b"raise SystemExit('unhealthy release fixture')\n")
        with self.assertRaisesRegex(RuntimeError, "unhealthy release fixture"):
            release.activate(self.stage, bad, release.sha256(bad.read_bytes()))
        self.assertEqual(release.active_artifact(self.stage), installed)

    def test_wrong_digest_leaves_the_active_pointer_unwritten(self):
        with self.assertRaisesRegex(ValueError, "digest"):
            release.activate(self.stage, self.stable, "0" * 64)
        self.assertIsNone(release.active_artifact(self.stage))

    def test_restore_recovers_the_backed_up_user_journey(self):
        recovered = release.rehearse_restore(self.stage, self.stable)
        self.assertEqual(recovered, {"id": 1, "title": "Replace filter", "assignee": "Sam"})
