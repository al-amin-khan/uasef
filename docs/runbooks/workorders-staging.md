# Work-order staging operations

This baseline covers the persistent, synthetic-data work-order staging pilot.
The targets are proposed for the repository maintainer to confirm. Hosted
deployment, alert delivery, and recovery acceptance are **NOT RUN**. The
`workorders-staging` GitHub environment has no deployment variables or secrets
configured as of 2026-12-07.

## Ownership and targets

| Area | Proposed pilot baseline |
|---|---|
| Ownership | The repository maintainer authorizes deployments and recovery and reviews costs. Before enabling the pilot, record the named operator, backup owner, incident contact, and coverage hours in the private operator record. |
| User journey | WO-001 creates an order, assigns it, and reads the assignment from a new process. Check every 5 minutes with a 60-second timeout. Target 99% passing scheduled checks over a rolling 30 days during coverage hours. Count failures, timeouts, and missing results. Report predeclared maintenance separately. |
| Alerting | Route the first failure or timeout to the operator. Alert if no result arrives for 10 minutes. Include environment, UTC time, check ID, alert code, release identity when present, and this runbook. |
| Recovery time objective (RTO) | At most 60 minutes from a simulated outage to a passing WO-001 check on the recovered database. Record notification and acknowledgement times separately. |
| Recovery point objective (RPO) | At most 24 hours from the latest valid snapshot's recorded source cutoff to the outage. Take a backup every 12 hours and alert when the last verified snapshot is more than 18 hours old. |
| Retention | Retain verified synthetic SQLite snapshots for 7 days and redacted probe, deployment, and drill receipts for 30 days. The operator reviews expired snapshots and any remaining copies. |
| Capacity and cost | Start with a dedicated staging account and at most one probe and one backup job at a time. Alert at 80% disk use and verify space for backup, restore, and smoke copies before a drill. Host, disk, backup storage, monitoring, and Actions costs are unmeasured. Record estimated and actual costs and agreed spend limits when those services are selected. |

The targets apply during agreed coverage hours. Before scheduling checks, record
coverage, the alert destination, the protected backup location, and the billing
owner. There is no confirmed after-hours responder.

## Probe and respond

Run from the reviewed receiver checkout on the staging host. Configure the
timeout in the scheduler so a stalled check is recorded.

```bash
stage="$HOME/.local/share/uasef/workorders-staging"
cd "$HOME/.local/lib/uasef-workorders"
python3 -m examples.workorders.operate_staging health --stage "$stage"
```

Treat a nonzero exit or missing JSON as a failed probe. Keep work-order
records, raw logs, and credentials out of alert notifications.

| Alert code | First response |
|---|---|
| `release_registry` | Verify the staging path. Run `python3 -m examples.workorders.deploy_staging status --stage "$stage"` and locate the last successful hosted receipt in Actions. Preserve the registry before repairing it. |
| `artifact_integrity` | Pause staging use and deployments. Match the reported digest to the receipt. Quarantine the affected archive outside the active release path, then redeploy the same verified artifact or the last verified release. Run health before resuming. |
| `database_health` | Pause writers. Preserve the original database and SQLite sidecars. Verify an approved backup in a separate directory. Record the operator's recovery decision before promoting recovered data. |
| `workorder_smoke` | Check the hosted receipt, available disk space, and database state. Check the last known good release on a snapshot. If appropriate, redeploy it and rerun health. |
| Missing result or timeout | Check scheduler health, the receiver checkout, free disk space, and host access. Run the probe manually and record the result. |

To test delivery, run a single probe through the configured monitor against
a new empty private directory. Confirm the `release_registry` failure reaches
the operator with the same check ID, code, and runbook link. Record the
acknowledgement and a passing result from the normal staging path. Remove the
empty drill directory when closing the exercise.

## Back up and verify in a separate database

Git stores source and instructions. `uasef backup` archives UASEF project state.
The application SQLite database has its own backup and restore procedure.

For each snapshot, record the UTC source cutoff (backup start, a conservative
bound on snapshot freshness), release and deployment receipt IDs, and the
snapshot digest. Store verified snapshots in an access-restricted location
that survives loss of the staging host. Retain the matching verified CI archive
or valid artifact references for the backup retention period.

Run the following from the receiver checkout with `source_db` set to the
database or backup to copy and `new_db` set to a new path in an existing private
directory. SQLite reads the input and creates the output exclusively. Record
only successful copies in the backup inventory.

```bash
python3 - "$source_db" "$new_db" <<'PY'
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

from examples.workorders.rehearse_release import copy_database

source, target = (Path(value).resolve() for value in sys.argv[1:])
copy_database(source, target)
with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as db:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise SystemExit("SQLite integrity check failed")
PY
```

For the hosted drill, use a backup containing an assigned synthetic order.
Record the simulated outage time and start timing before retrieving the
backup. Verify its recorded digest and use a new path outside the live stage.

1. Restore to the new path using the copy procedure and require the integrity check to pass.
2. Run `python3 "$artifact" --database "$new_db" show "$order_id"` with the verified archive. Compare the ID and assignment with the pre-backup fixture. If a known order was added after the backup, verify its ID is absent before running any new writes against the copy.
3. Run the WO-001 smoke check against the restored database with the command below. Record elapsed time from the outage to successful verification and the recovered snapshot's age at the outage. Compare both measurements with the agreed targets.
4. Leave the live database in place. Preserve any failed copies in restricted storage until the operator reviews them. Remove drill databases and extracted artifacts at closeout.

```bash
python3 - "$artifact" "$new_db" <<'PY'
from pathlib import Path
import sys

from examples.workorders.rehearse_release import smoke

artifact, restored = (Path(value).resolve(strict=True) for value in sys.argv[1:])
smoke(artifact, restored)
print("WO-001 passed on the restored database")
PY
```

Publish a redacted receipt with the environment, operator, release commit and
artifact digest, backup ID and digest, source cutoff, failure and verification
times, elapsed recovery time, snapshot age, fixture result, and target
comparison. CI rehearses recovery against synthetic data. Hosted results are
measured separately.

## Data and cleanup

The database contains work-order IDs, titles, and assignees. Use synthetic
titles and assignees in staging. Restrict database and snapshot access to
staging and backup operators. Keep credentials in the staging secret store
and keep databases out of Git and Actions artifacts. Operators export approved
snapshots through the restricted backup location and track deletion of expired
snapshots and temporary restored or exported copies. Review data handling
separately before introducing personal data.

CI disposable environments expire with their runners. Record the operator
and teardown date when creating any separate preview or drill environment.
At closeout, remove its temporary storage, runners, copied credentials, and
notification configuration and confirm metered resources have stopped.

## Evidence to close VD-05

- Record the named owners, coverage, confirmed targets, backup location and retention, and actual or estimated operating costs.
- Link a successful persistent staging promotion and rollback receipt.
- Record an acknowledged notification through the configured route and a passing normal probe.
- Attach a hosted restore receipt with verified recovered data and measured recovery against the targets.
