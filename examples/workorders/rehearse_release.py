"""Build and rehearse a work-order release in a new disposable directory."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
from time import monotonic
from zipfile import ZipFile, ZipInfo


def sha256(contents):
    return hashlib.sha256(contents).hexdigest()


def build_archive(output, source):
    entry = ZipInfo("__main__.py")
    entry.create_system = 3
    entry.external_attr = 0o644 << 16
    with ZipFile(output, "x") as archive:
        archive.writestr(entry, source)


def verified_inputs(project, report_path):
    from uasef import verification

    commit = verification.revision(project)
    policy, policy_hash = verification.read_policy(project)
    verification.require_committed_policy(project, policy)
    if "workorders-e2e" not in policy.get("checks", {}):
        raise ValueError("The committed policy must require workorders-e2e")
    raw = report_path.read_bytes()
    report = json.loads(raw)
    expected = [{"name": name, "status": "PASS", "exit_code": 0} for name in sorted(policy["checks"])]
    if (not isinstance(report, dict) or report.get("schema_version") != 1
            or report.get("kind") != "application_verification" or report.get("commit") != commit
            or report.get("policy_sha256") != policy_hash or report.get("checks") != expected
            or report.get("passed") is not True or report.get("unchanged") is not True):
        raise ValueError("Release needs a passing application report for the current commit and policy")
    source = subprocess.check_output(
        ["git", "-C", project, "show", f"{commit}:examples/workorders/app/__main__.py"], timeout=30,
    )
    if verification.revision(project) != commit:
        raise ValueError("The repository changed while preparing the release")
    return source, {"commit": commit, "policy_sha256": policy_hash, "verification_sha256": sha256(raw)}


def invoke(artifact, database, *args):
    return subprocess.run([sys.executable, artifact, "--database", database, *args], cwd=database.parent,
                          capture_output=True, text=True, timeout=20)


def run(artifact, database, *args):
    result = invoke(artifact, database, *args)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed ({result.returncode}): {result.stderr.strip()}")
    return json.loads(result.stdout)


def smoke(artifact, database):
    if run(artifact, database, "migrate") != {"schema_version": 1}:
        raise RuntimeError("Unexpected work-order schema")
    order = run(artifact, database, "create", "Replace filter")
    if not isinstance(order, dict) or type(order.get("id")) is not int or order["id"] < 1:
        raise RuntimeError("The staged artifact did not return a work-order ID")
    order_id = str(order["id"])
    run(artifact, database, "assign", order_id, "Sam")
    expected = {"id": order["id"], "title": "Replace filter", "assignee": "Sam"}
    if run(artifact, database, "show", order_id) != expected:
        raise RuntimeError("The staged artifact did not persist the assigned work order")
    return expected


def active_artifact(stage):
    active = stage / "active-sha256"
    if not active.exists():
        return None
    digest = active.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Invalid active release digest")
    return stage / "releases" / (digest + ".pyz")


def set_active(stage, artifact):
    active = stage / "active-sha256"
    if artifact is None:
        active.unlink(missing_ok=True)
    else:
        next_active = stage / "active-sha256.tmp"
        next_active.write_text(artifact.stem + "\n", encoding="ascii")
        next_active.replace(active)


def activate(stage, candidate, expected_digest):
    contents = candidate.read_bytes()
    if sha256(contents) != expected_digest:
        raise ValueError("The candidate artifact digest did not match")
    previous = active_artifact(stage)
    installed = stage / "releases" / (expected_digest + ".pyz")
    installed.parent.mkdir(exist_ok=True)
    if not installed.exists():
        installed.write_bytes(contents)
    if sha256(installed.read_bytes()) != expected_digest:
        raise ValueError("The installed artifact digest did not match")
    set_active(stage, installed)
    try:
        with tempfile.TemporaryDirectory(dir=stage) as temporary:
            smoke(installed, Path(temporary) / "smoke.sqlite3")
    except Exception:
        set_active(stage, previous)
        raise
    return installed


def copy_database(source, destination):
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
        with destination.open("xb"):
            pass
        with closing(sqlite3.connect(destination)) as copy:
            original.backup(copy)


def measure_restore(stage, artifact):
    source = stage / "orders.sqlite3"
    backup = stage / "backup.sqlite3"
    restored = stage / "restored.sqlite3"
    expected = smoke(artifact, source)
    snapshot_started = monotonic()
    copy_database(source, backup)
    newer = run(artifact, source, "create", "Added after backup")
    failure_at = monotonic()
    copy_database(backup, restored)
    recovered = run(artifact, restored, "show", str(expected["id"]))
    absent = invoke(artifact, restored, "show", str(newer["id"]))
    if (recovered != expected or absent.returncode == 0
            or f"Work order {newer['id']} does not exist" not in absent.stderr):
        raise RuntimeError("Database restore did not recover the expected snapshot")
    return recovered, {"status": "PASS", "restore_seconds": round(monotonic() - failure_at, 6),
                       "snapshot_age_at_failure_seconds": round(failure_at - snapshot_started, 6),
                       "verified_order_id": recovered["id"], "post_backup_orders_absent": 1}


def rehearse_restore(stage, artifact):
    return measure_restore(stage, artifact)[0]


def rehearse(stage, source, inputs):
    artifact = stage / "workorders.pyz"
    build_archive(artifact, source)
    digest = sha256(artifact.read_bytes())
    stable = activate(stage, artifact, digest)

    bad = stage / "unhealthy.pyz"
    build_archive(bad, b"raise SystemExit('unhealthy release fixture')\n")
    try:
        activate(stage, bad, sha256(bad.read_bytes()))
    except RuntimeError as exc:
        if "unhealthy release fixture" not in str(exc) or active_artifact(stage) != stable:
            raise
    else:
        raise RuntimeError("An unhealthy artifact unexpectedly passed staging")

    recovered = rehearse_restore(stage, stable)
    return {**inputs, "environment": "disposable-staging", "requirement": "WO-001",
            "artifact": {"name": artifact.name, "sha256": digest}, "smoke": "PASS",
            "failed_rollout": {"status": "ROLLED_BACK", "active_artifact_sha256": digest},
            "database_restore": {"status": "PASS", "recovered_order_id": recovered["id"]}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path, help="New staging directory outside the repository")
    args = parser.parse_args()
    try:
        project = Path(__file__).resolve().parents[2]
        stage = args.output.resolve()
        if stage.is_relative_to(project):
            raise ValueError("Choose an output directory outside the repository")
        source, inputs = verified_inputs(project, args.report)
        stage.mkdir()
        manifest = rehearse(stage, source, inputs)
        rendered = json.dumps(manifest, indent=2) + "\n"
        (stage / "release.json").write_text(rendered, encoding="utf-8")
        print(rendered, end="")
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"Release rehearsal failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
