"""Check hosted work-order staging or rehearse detection and recovery in isolation."""

import argparse
import base64
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from uuid import uuid4

from .deploy_staging import EXPECTED_ERRORS, artifact_path, current_release, deploy, smoke_staged
from .rehearse_release import measure_restore, sha256


ACTIONS = {
    "release_registry": "Inspect deployments.sqlite3 and retrieve the last successful deployment receipt.",
    "artifact_integrity": "Quarantine the affected archive during maintenance, redeploy its verified CI artifact, and rerun health.",
    "database_health": "Preserve the staging database and verify a backup in a separate database before restoring service.",
    "workorder_smoke": "Inspect the deployment receipt and verify the last known good release against a staging snapshot.",
}


def health(stage):
    report = {"schema_version": 1, "event": "workorders_staging_health", "check_id": uuid4().hex,
              "checked_at": datetime.now(timezone.utc).isoformat()}

    def fail(check):
        return {**report, "status": "FAIL", "alert": {"severity": "page", "code": check, "action": ACTIONS[check]}}

    try:
        release = current_release(stage)
    except EXPECTED_ERRORS:
        return fail("release_registry")
    if not isinstance(release, dict):
        return fail("release_registry")
    commit, digest = release.get("commit"), release.get("artifact_sha256")
    if not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}", commit):
        return fail("release_registry")
    report["commit"] = commit
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        return fail("release_registry")
    report["artifact_sha256"] = digest
    artifact = artifact_path(stage, digest)
    try:
        if sha256(artifact.read_bytes()) != digest:
            return fail("artifact_integrity")
    except OSError:
        return fail("artifact_integrity")
    database = (stage / "orders.sqlite3").resolve()
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                return fail("database_health")
    except EXPECTED_ERRORS:
        return fail("database_health")
    try:
        smoke_staged(artifact, stage)
    except EXPECTED_ERRORS:
        return fail("workorder_smoke")
    return {**report, "status": "PASS"}


def rehearse(release_dir):
    manifest = json.loads((release_dir / "release.json").read_bytes())
    if not isinstance(manifest, dict) or manifest.get("smoke") != "PASS":
        raise ValueError("A passing disposable release manifest is required")
    archive = (release_dir / "workorders.pyz").read_bytes()
    digest = sha256(archive)
    if manifest.get("artifact") != {"name": "workorders.pyz", "sha256": digest}:
        raise ValueError("The rehearsal archive differs from its release manifest")
    bundle = {key: manifest.get(key) for key in ("commit", "policy_sha256", "verification_sha256")}
    bundle.update(schema_version=1, ci_run=1, deployment_run=1, actor="operations-rehearsal",
                  rollback_drill=False, artifact_sha256=digest, artifact=base64.b64encode(archive).decode("ascii"))
    with tempfile.TemporaryDirectory() as temporary:
        stage = Path(temporary)
        if not deploy(stage, bundle)[1]:
            raise RuntimeError("Cannot initialize isolated operations stage")
        healthy = health(stage)
        artifact = artifact_path(stage, digest)
        artifact.write_bytes(b"deliberate integrity fault")
        alert = health(stage)
        artifact.write_bytes(archive)
        if (healthy["status"] != "PASS" or alert.get("alert", {}).get("code") != "artifact_integrity"
                or alert.get("artifact_sha256") != digest or health(stage)["status"] != "PASS"):
            raise RuntimeError("Operations rehearsal did not detect and recover from the expected fault")
        with tempfile.TemporaryDirectory(dir=stage) as recovery:
            _, metrics = measure_restore(Path(recovery), artifact)
    return {"schema_version": 1, "event": "workorders_operations_rehearsal", "status": "PASS",
            "health": healthy, "failure_probe": alert, "recovery": metrics}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("health").add_argument("--stage", type=Path, required=True)
    actions.add_parser("rehearse").add_argument("--release-dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = health(args.stage.resolve()) if args.action == "health" else rehearse(args.release_dir)
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "PASS" else 1
    except EXPECTED_ERRORS as exc:
        print(f"Operations {args.action} failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
