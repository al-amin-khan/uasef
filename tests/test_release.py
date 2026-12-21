import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from uasef import cli, release, worker_lock


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = self.root / "releases"
        self.pointer = self.store / "release.json"

    def candidate(self, label, path="app.txt", passed=True):
        bundle = self.root / (label + ".zip")
        info = zipfile.ZipInfo(path)
        info.external_attr = 0o100644 << 16
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.comment = (label * 40).encode()
            archive.writestr(info, label)
        report = self.root / (label + ".json")
        report.write_text(json.dumps({
            "kind": "application_verification", "passed": passed, "unchanged": True, "commit": label * 40,
            "checks": [{"name": "unit", "status": "PASS", "exit_code": 0}],
            "bundle": {"files": [path], "bytes": bundle.stat().st_size,
                       "sha256": hashlib.sha256(bundle.read_bytes()).hexdigest()},
        }))
        return ["--bundle", str(bundle), "--report", str(report)]

    def command(self, action, options=(), smoke=None, code=0):
        args = ["release", action, "--store", str(self.store), *options]
        if smoke is not None:
            args += ["--smoke", sys.executable, "-c", smoke]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            actual = cli.main(args)
        self.assertEqual(actual, code, out.getvalue())
        return json.loads(out.getvalue()) if not code else None

    def test_promote_reject_failed_install_and_rollback(self):
        first, second = self.candidate("a"), self.candidate("b")
        smoke = "from pathlib import Path; assert Path('app.txt').read_text() == 'a'"
        before = self.command("promote", first, smoke)
        self.command("promote", second, "raise SystemExit(7)", 2)
        self.assertEqual(self.command("status"), before)
        self.command("promote", second, "pass")
        self.command("promote", second, "pass")
        state = self.command("rollback", smoke=smoke)
        self.assertEqual(state["current"], before["current"])
        self.assertEqual(state["previous"]["commit"], "b" * 40)
        self.assertFalse((self.store / "app.txt").exists())

    def test_unsafe_unverified_or_corrupt_artifacts_never_run(self):
        with patch.object(release.managed_process, "run") as runner:
            for label, path in (("a", "../app.txt"), ("b", "NUL.txt"), ("c", "data/user.db")):
                self.command("promote", self.candidate(label, path), "pass", 2)
            self.command("promote", self.candidate("d", passed=False), "pass", 2)
            options = self.candidate("e")
            bundle = Path(options[1])
            bundle.write_bytes(b"x" * bundle.stat().st_size)
            self.command("promote", options, "pass", 2)
            runner.assert_not_called()
            self.assertFalse(self.pointer.exists())

    def test_corrupt_previous_or_busy_store_cannot_change_selection(self):
        with patch.object(release.managed_process, "run", return_value=(0, "")):
            self.command("promote", self.candidate("a"), "pass")
            state = self.command("promote", self.candidate("b"), "pass")
        before = self.pointer.read_bytes()
        with worker_lock.own(self.store, "release"):
            self.command("rollback", smoke="pass", code=2)
        (self.store / (state["previous"]["sha256"] + ".zip")).write_bytes(b"damaged")
        self.command("rollback", smoke="pass", code=2)
        self.command("status", code=2)
        self.assertEqual(self.pointer.read_bytes(), before)
