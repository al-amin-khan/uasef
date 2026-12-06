"""Promote a CI-built work-order archive on a persistent staging host."""

import argparse
import base64
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile

from .rehearse_release import copy_database, run, sha256, smoke, verified_inputs


MAX_BUNDLE_BYTES = 2 * 1024 * 1024
DIGEST_KEYS = {"commit": 40, "policy_sha256": 64, "verification_sha256": 64, "artifact_sha256": 64}
EXPECTED_ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError)


def prepare(project, release_dir, report, ci_run, deployment_run, actor, drill):
    _, identity = verified_inputs(project, report)
    manifest = json.loads((release_dir / "release.json").read_bytes())
    if not isinstance(manifest, dict) or any(manifest.get(key) != value for key, value in identity.items()):
        raise ValueError("The release manifest does not match the verified checkout and report")
    contents = (release_dir / "workorders.pyz").read_bytes()
    digest = sha256(contents)
    if (manifest.get("artifact") != {"name": "workorders.pyz", "sha256": digest}
            or manifest.get("environment") != "disposable-staging" or manifest.get("requirement") != "WO-001"
            or manifest.get("smoke") != "PASS" or manifest.get("failed_rollout") != {
                "status": "ROLLED_BACK", "active_artifact_sha256": digest}
            or not isinstance(manifest.get("database_restore"), dict)
            or manifest["database_restore"].get("status") != "PASS"):
        raise ValueError("The release artifact and rehearsal evidence must all match and pass")
    bundle = {**identity, "schema_version": 1, "ci_run": ci_run, "deployment_run": deployment_run,
              "actor": actor, "rollback_drill": drill, "artifact_sha256": digest,
              "artifact": base64.b64encode(contents).decode("ascii")}
    validate_bundle(bundle)
    return bundle


def validate_bundle(bundle):
    if (not isinstance(bundle, dict) or bundle.get("schema_version") != 1
            or any(type(bundle.get(key)) is not int or bundle[key] < 1 for key in ("ci_run", "deployment_run"))
            or not isinstance(bundle.get("actor"), str) or not re.fullmatch(r"[A-Za-z0-9-]+(?:\[bot\])?", bundle["actor"])
            or type(bundle.get("rollback_drill")) is not bool or not isinstance(bundle.get("artifact"), str)):
        raise ValueError("Invalid staging bundle")
    for key, length in DIGEST_KEYS.items():
        value = bundle.get(key)
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{%d}" % length, value):
            raise ValueError(f"Invalid bundle {key}")
    contents = base64.b64decode(bundle["artifact"], validate=True)
    if not contents or sha256(contents) != bundle["artifact_sha256"]:
        raise ValueError("The staging artifact digest does not match the verified release")
    return contents


def artifact_path(stage, digest):
    return stage / "releases" / f"{digest}.pyz"


def install(stage, contents, digest):
    artifact = artifact_path(stage, digest)
    artifact.parent.mkdir(exist_ok=True)
    if not artifact.exists():
        with tempfile.TemporaryDirectory(dir=artifact.parent) as temporary:
            incoming = Path(temporary) / artifact.name
            incoming.write_bytes(contents)
            incoming.replace(artifact)
    if sha256(artifact.read_bytes()) != digest:
        raise ValueError("The installed staging artifact digest does not match")
    return artifact


def active_release(db):
    record = db.execute("SELECT release FROM active WHERE slot = 1").fetchone()
    return json.loads(record[0]) if record else None


def current_release(stage):
    registry = (stage / "deployments.sqlite3").resolve()
    if not registry.is_file():
        return None
    with closing(sqlite3.connect(registry.as_uri() + "?mode=ro", uri=True)) as db:
        return active_release(db)


def smoke_staged(artifact, stage, initialize=False):
    data = stage / "orders.sqlite3"
    with tempfile.TemporaryDirectory(dir=stage) as temporary:
        snapshot = Path(temporary) / "smoke.sqlite3"
        if data.exists():
            copy_database(data, snapshot)
        smoke(artifact, snapshot)
        if initialize and not data.exists():
            empty = Path(temporary) / "initial.sqlite3"
            run(artifact, empty, "migrate")
            empty.replace(data)


def deploy(stage, bundle):
    contents = validate_bundle(bundle)
    stage.mkdir(mode=0o700, parents=True, exist_ok=True)
    identity = {key: bundle[key] for key in (*DIGEST_KEYS, "ci_run", "deployment_run", "actor")}
    drill = bundle["rollback_drill"]
    with closing(sqlite3.connect(stage / "deployments.sqlite3", timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS active (slot INTEGER PRIMARY KEY, release TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS receipts (id INTEGER PRIMARY KEY, receipt TEXT NOT NULL)")
        before = active_release(db)
        if drill and (before is None or before["artifact_sha256"] == identity["artifact_sha256"]):
            raise ValueError("A rollback drill requires a previous release and a different verified candidate")
        db.execute("SAVEPOINT candidate")
        smoke_status = "FAIL"
        error = None
        try:
            artifact = install(stage, contents, identity["artifact_sha256"])
            db.execute("INSERT OR REPLACE INTO active (slot, release) VALUES (1, ?)", (json.dumps(identity),))
            smoke_staged(artifact, stage, initialize=not drill)
            smoke_status = "PASS"
        except EXPECTED_ERRORS as exc:
            error = type(exc).__name__
        if drill or error:
            db.execute("ROLLBACK TO candidate")
            outcome = "FAILED"
            if before is not None:
                try:
                    previous = artifact_path(stage, before["artifact_sha256"])
                    if sha256(previous.read_bytes()) != before["artifact_sha256"]:
                        raise ValueError("Previous release digest mismatch")
                    smoke_staged(previous, stage)
                    outcome = "ROLLED_BACK"
                except EXPECTED_ERRORS as exc:
                    error = type(exc).__name__
                    outcome = "ROLLBACK_UNVERIFIED"
        else:
            outcome = "PROMOTED"
        db.execute("RELEASE candidate")
        receipt = {**identity, "schema_version": 1, "environment": "hosted-staging", "requirement": "WO-001",
                   "time": datetime.now(timezone.utc).isoformat(), "outcome": outcome, "smoke": smoke_status,
                   "rollback_drill": drill, "active_release": active_release(db)}
        if error:
            receipt["error_kind"] = error
        db.execute("INSERT INTO receipts (receipt) VALUES (?)", (json.dumps(receipt),))
    passed = outcome == "PROMOTED" or (drill and outcome == "ROLLED_BACK" and error is None)
    return receipt, passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    sender = actions.add_parser("prepare")
    sender.add_argument("--release-dir", type=Path, required=True)
    sender.add_argument("--report", type=Path, required=True)
    sender.add_argument("--ci-run", type=int, required=True)
    sender.add_argument("--deployment-run", type=int, required=True)
    sender.add_argument("--actor", required=True)
    sender.add_argument("--rollback-drill", action="store_true")
    for name in ("receive", "status"):
        command = actions.add_parser(name)
        command.add_argument("--stage", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            bundle = prepare(Path.cwd(), args.release_dir, args.report, args.ci_run,
                             args.deployment_run, args.actor, args.rollback_drill)
            sys.stdout.write(json.dumps(bundle))
            return 0
        if args.action == "status":
            active = current_release(args.stage)
            if active is None:
                raise ValueError("Staging has no active release")
            print(json.dumps({**active, "artifact_path": str(artifact_path(args.stage, active["artifact_sha256"]))}))
            return 0
        raw = sys.stdin.buffer.read(MAX_BUNDLE_BYTES + 1)
        if len(raw) > MAX_BUNDLE_BYTES:
            raise ValueError("Staging bundle is too large")
        receipt, passed = deploy(args.stage.resolve(), json.loads(raw))
        print(json.dumps(receipt, indent=2))
        return 0 if passed else 1
    except EXPECTED_ERRORS as exc:
        print(f"Staging {args.action} failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
