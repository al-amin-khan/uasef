# Work orders reference application

**WO-001** requires an operator to create a work order, assign it to a staff
member, and read the same assignment in a new process. An uninitialized
database, a missing order, or a blank title or assignee must yield a failing
command without creating an assignment. Python and SQLite keep this pilot small
enough to exercise the delivery workflow with only standard-library tools.

From the repository root, build and try the artifact in a disposable directory
using Bash:

```bash
stage=$(mktemp -d)
python -m zipapp examples/workorders/app -o "$stage/workorders.pyz"
python "$stage/workorders.pyz" --database "$stage/orders.sqlite3" migrate
python "$stage/workorders.pyz" --database "$stage/orders.sqlite3" create "Replace filter"
python "$stage/workorders.pyz" --database "$stage/orders.sqlite3" assign 1 "Sam"
python "$stage/workorders.pyz" --database "$stage/orders.sqlite3" show 1
```

The `workorders-e2e` check in the committed verification policy builds the
artifact and runs the workflow from outside the source checkout. It also checks
input failures and refusal to migrate a newer database schema.

```bash
python -m unittest discover -s examples/workorders/tests -v
```

## Release rehearsal

From a clean checkout with this version of UASEF installed, run the committed
application checks, then build and promote the work-order artifact into a new
disposable staging directory:

```bash
output=$(mktemp -d)
uasef verification ci > "$output/application-verification.json"
python examples/workorders/rehearse_release.py \
  --report "$output/application-verification.json" --output "$output/staging"
```

The script requires the verification report for the current commit and policy.
It builds the artifact from that commit, verifies the copied bytes, and runs
WO-001. It attempts a deliberately unhealthy rollout and restores the previous
active artifact, then restores a SQLite backup to a separate database and
checks which records survived. `release.json` binds the checked commit,
verification report and artifact digest to those results.

The GitHub workflow publishes the runnable archive and release manifest from
an isolated runner. The hosted workflow uses those published files to promote
the same archive.

## Hosted staging

Use a dedicated Linux staging account with SSH on port 22 and Python 3.10 or
later. The work-order application runs as a CLI on this host. It keeps its data
under `$HOME/.local/share/uasef/workorders-staging` between deployments.

1. Install the receiver on the host from the reviewed `main` branch. Run these
   commands as the staging account after the hosted workflow has merged.

   ```bash
   install -d -m 700 "$HOME/.local/lib"
   git clone --branch main --single-branch https://github.com/al-amin-khan/uasef.git \
     "$HOME/.local/lib/uasef-workorders"
   ```

   Use a dedicated deployment key. Restrict the key to the staging account and
   the documented receiver command in `.github/workflows/workorders-staging.yml`.
   Update the receiver from reviewed commits using fast-forward-only pulls.

2. Use the `workorders-staging` GitHub Actions environment restricted to `main`.
   When adopting this workflow in another repository, create the same
   environment and branch restriction. Set environment variables
   `WORKORDERS_STAGING_HOST` and `WORKORDERS_STAGING_USER`. Store the deployment
   private key in `WORKORDERS_STAGING_SSH_KEY` and the host's verified
   known-hosts entry in `WORKORDERS_STAGING_KNOWN_HOSTS`. Configure required
   environment reviewers if an independent approver is available. The manual
   dispatch is the release authorization for the solo-maintainer setup.

3. Run **Work orders hosted staging** on `main`. Supply the successful
   **Application verification** run ID for the selected commit. The workflow
   also requires a successful **UASEF tests** run for that commit. It downloads
   the archive and report by CI run ID, checks their hashes against the release
   manifest, transfers the archive over pinned SSH, and publishes the host's
   deployment receipt.

The host serializes deployments in SQLite. It runs the installed archive's
create, assign, and show journey against a snapshot, keeping smoke-test writes
out of the persistent work-order database. A failed candidate leaves the last
committed release active. For a controlled rollback drill, deploy a stable
release first, then dispatch with a different verified candidate and enable
`rollback_drill`. The host exercises that candidate and confirms the previous
artifact still passes its smoke check after rollback.

Inspect the active release on the host:

```bash
cd "$HOME/.local/lib/uasef-workorders"
python3 -m examples.workorders.deploy_staging status \
  --stage "$HOME/.local/share/uasef/workorders-staging"
```

Use the reported `artifact_path` with `python3 ... --database .../orders.sqlite3`
to operate the deployed CLI. The host keeps a history of deployment receipts in
`deployments.sqlite3`, including the application commit, verification and
deployment run IDs, workflow actor, artifact hash, active release, and rollout
result.

## Operations and recovery

See the [staging operations runbook](../../docs/runbooks/workorders-staging.md)
for pilot targets, alert response, backup handling, and hosted drill evidence.

Run the health command on the staging host from the receiver checkout:

```bash
python3 -m examples.workorders.operate_staging health \
  --stage "$HOME/.local/share/uasef/workorders-staging"
```

The check identifies the active release, verifies the archive digest before
executing it, checks SQLite, and runs WO-001 on a database snapshot. A failure
returns exit status `1` and a JSON alert with its check ID, release identity
when available, and the first recovery action. The staging maintainer owns the
response. Wire this command into the host's monitoring when the staging target
is configured, and route failing results to that maintainer.

For an integrity alert, pause deployment and application use during maintenance.
Match the reported commit and digest to the successful deployment receipt.
Preserve the affected archive separately, then redeploy the verified CI archive
and rerun health. For a database alert, preserve the live database and validate
a backup in a separate database before replacing any live data.

Application CI publishes `workorders-operations.json`. The drill corrupts an
archive in a disposable stage, checks the alert, and restores the verified bytes.
It then demonstrates SQLite recovery in a separate database. The report measures
restore plus verification time and elapsed time from snapshot start to the
simulated failure. It verifies the assigned order survived and records that one
post-backup order was absent. These observations apply to the synthetic drill.
