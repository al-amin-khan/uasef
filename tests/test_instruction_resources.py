"""Exercise resource tracking through the installed CLI entry points."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from uasef import cli, instruction_resources


class InstructionResourceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.project = base / "project"
        self.root = base / "framework"
        source_root = cli.framework_root()
        for directory in ("agents", "policies", "skills", "templates", "workflows"):
            shutil.copytree(source_root / directory, self.root / directory)
        framework = patch.object(cli, "framework_root", return_value=self.root)
        framework.start()
        self.addCleanup(framework.stop)
        policy = sorted((self.root / "policies").glob("*.md"))[0]
        self.source = policy
        self.resource = f".uasef/policies/{policy.name}"
        self.local = self.project / self.resource
        self.manifest = self.project / ".uasef/instruction-resources.json"

    def command(self, *args, code=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = cli.main(list(args))
        self.assertEqual(result, code, (stdout.getvalue(), stderr.getvalue()))
        return stdout.getvalue(), stderr.getvalue()

    def init(self):
        self.command("init", str(self.project), "--adapter", "claude")

    def resources(self, *args, code=0):
        return self.command("resources", *args, "--project", str(self.project), code=code)

    def row(self):
        stdout, _ = self.resources("status", "--json")
        return next(row for row in json.loads(stdout)["resources"] if row["path"] == self.resource)

    def test_reviewed_update_is_pinned_to_exact_bytes(self):
        self.init()
        initial = self.local.read_bytes()
        self.assertEqual(self.row()["status"], "current")
        records = json.loads(self.manifest.read_text(encoding="utf-8"))["files"]
        for adapter in (".agents", ".claude"):
            skill = f"{adapter}/skills/project-inception/SKILL.md"
            self.assertEqual(records[skill]["sha256"], hashlib.sha256((self.project / skill).read_bytes()).hexdigest())
            self.assertEqual(records[skill]["framework_version"], cli.VERSION)

        upstream = initial + b"\nNew release guidance.\n"
        self.source.write_bytes(upstream)
        row = self.row()
        self.assertEqual(row["status"], "update_available")
        reviewed = row["bundled_sha256"]
        self.assertIn("+New release guidance.", self.resources("diff", self.resource)[0])
        self.assertEqual(self.local.read_bytes(), initial)

        self.source.write_bytes(upstream + b"\nChanged since review.\n")
        self.resources("apply", self.resource, "--sha256", reviewed, code=2)
        self.assertEqual(self.local.read_bytes(), initial)
        self.source.write_bytes(upstream)
        self.resources("apply", self.resource, "--sha256", reviewed)
        self.resources("apply", self.resource, "--sha256", reviewed)
        self.assertEqual(self.local.read_bytes(), upstream)
        self.assertEqual(self.row()["status"], "current")
        self.assertEqual(self.row()["baseline_sha256"], reviewed)

    def test_local_customization_and_retired_resources_are_preserved(self):
        self.init()
        local = b"Project-specific policy.\n"
        self.local.write_bytes(local)
        self.assertEqual(self.row()["status"], "locally_modified")
        self.source.write_bytes(b"New upstream policy.\n")
        row = self.row()
        self.assertEqual(row["status"], "conflict")
        self.resources("apply", self.resource, "--sha256", row["bundled_sha256"], code=2)
        self.source.unlink()
        self.assertEqual(self.row()["status"], "retired")
        self.assertEqual(self.local.read_bytes(), local)

    def test_legacy_upgrade_adopts_only_matching_files(self):
        self.init()
        self.manifest.unlink()
        local = b"Customized before resource tracking.\n"
        self.local.write_bytes(local)
        previous = self.row()
        self.assertEqual(previous["status"], "untracked")
        self.assertFalse(self.manifest.exists())
        self.command("upgrade", "--project", str(self.project), "--adapter", "claude")
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        self.assertNotIn(self.resource, manifest["files"])
        self.assertIn(".agents/skills/project-inception/SKILL.md", manifest["files"])
        self.resources("apply", self.resource, "--sha256", previous["bundled_sha256"], code=2)
        self.assertEqual(self.local.read_bytes(), local)

    def test_apply_refuses_unmanaged_paths_and_missing_files(self):
        self.init()
        self.local.unlink()
        row = self.row()
        self.assertEqual(row["status"], "missing")
        for name in (self.resource, "README.md", "../outside.md"):
            self.resources("apply", name, "--sha256", row["bundled_sha256"], code=2)
        self.assertFalse(self.local.exists())

    def test_apply_refuses_a_symlink_to_an_unchanged_file(self):
        self.init()
        original = self.local.read_bytes()
        self.source.write_bytes(original + b"\nUpdated policy.\n")
        sha = self.row()["bundled_sha256"]
        outside = self.project.parent / "outside.md"
        outside.write_bytes(original)
        self.local.unlink()
        try:
            self.local.symlink_to(outside)
        except OSError as exc:
            self.skipTest(f"Symlinks unavailable: {exc}")
        self.resources("apply", self.resource, "--sha256", sha, code=2)
        self.assertTrue(self.local.is_symlink())
        self.assertEqual(outside.read_bytes(), original)

    def test_retry_after_manifest_write_failure_keeps_the_reviewed_file(self):
        self.init()
        updated = self.local.read_bytes() + b"\nUpdated policy.\n"
        self.source.write_bytes(updated)
        sha = self.row()["bundled_sha256"]
        with patch("uasef.instruction_resources.save_manifest", side_effect=OSError("manifest unavailable")):
            self.resources("apply", self.resource, "--sha256", sha, code=2)
        self.assertEqual(self.local.read_bytes(), updated)
        self.resources("apply", self.resource, "--sha256", sha)
        self.assertEqual(self.row()["baseline_sha256"], sha)

    def test_apply_rechecks_the_local_copy_before_replacing_it(self):
        self.init()
        self.source.write_bytes(self.local.read_bytes() + b"\nUpdated policy.\n")
        sha = self.row()["bundled_sha256"]
        saved_write = instruction_resources.atomic_write
        customized = b"Edited while applying the reviewed update.\n"

        def edit_before_write(path, content, **kwargs):
            path.write_bytes(customized)
            saved_write(path, content, **kwargs)

        with patch.object(instruction_resources, "atomic_write", side_effect=edit_before_write):
            self.resources("apply", self.resource, "--sha256", sha, code=2)
        self.assertEqual(self.local.read_bytes(), customized)
        self.assertEqual(self.row()["status"], "conflict")
