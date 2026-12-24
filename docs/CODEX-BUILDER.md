# Build a project with Codex

Write a short assignment in the project root. Start with [the example](../examples/assignment.json).
A Codex session can draft the file from an idea. Give each feature a unique uppercase
alphanumeric ID, a title and testable acceptance criteria. Include design direction for
a visual project. Omit the design field for a service without a UI. Keep private data
out of the assignment.

## Use from Codex or ChatGPT

Run these commands from the app repository with UASEF installed.

```sh
uasef builder plan
uasef builder brief BUILD-ARCH
uasef builder brief BUILD-ART-API
```

The planner expands features into a dependency graph. These commands also work in
a repository without an execution database. They use the installed role and skill
contracts. They do not read private project state, launch models or assert approval.
Use the planning brief in the current Codex session, then verify the implementation
in the actual repository. The planner does not interpret arbitrary prose as a spec.

For a local MCP client with stdio support, configure the executable `uasef` and
arguments `["builder","mcp","--project","/absolute/path/to/app"]`.
For Codex CLI the corresponding local configuration is

```toml
[mcp_servers.uasef]
command = "uasef"
args = ["builder", "mcp", "--project", "/absolute/path/to/app"]
```

Restart after editing the assignment. The server speaks MCP 2025-11-25 over
stdio. It exposes only `assignment_plan` and `role_brief` with a `task_id`.
It has no network listener, arbitrary file reads, dispatch or write tools.
Hosted clients without local stdio support can use exported briefs instead.

## Select OpenCode

Codex remains the default. For a standalone assignment in a clean Git app,
select OpenCode explicitly on each command. Choose a provider/model available
to your local OpenCode installation. Use a CLI with support for `run --standalone`,
`--file`, JSON events, and inline permissions. The examples below use placeholders.

```sh
uasef builder implement NOTES --harness opencode --model provider/model --request "Add a reply action"
uasef builder implement NOTES --harness opencode --model provider/model --request "Add a reply action" --execute
```

Inspect and commit the changes. Supply the full original commit ID for review.

```sh
uasef builder review NOTES --harness opencode --model provider/model --base ORIGINAL_SHA --request "Check reply scope and drafts" --execute
```

The host runs the committed verification checks first. A separate plan session
receives the committed diff (up to 128 KiB) and read tools. Review denies shell
and edit tools. Only a final structured answer for the exact commit is accepted.
With `--repair`, findings can start one build session on the chosen harness.
Inspect the repair, commit it and review again. No result grants approval.

Use a trusted, disposable checkout without private data. OpenCode permissions
are tool rules, not filesystem isolation. The build session can edit files and
run the allowed test scripts and Git inspection commands. The local CLI may
retain session history and providers may charge for model use. Keep prompts,
diffs, and runner logs private. Standalone runs leave no prompt or configuration
file in the checkout. Managed inception projects still use runner profiles.

For a standalone run the final answer and stop event must carry the same
session ID. Truncated output and extra events after the stop invalidate it.
The summary counts tool calls, failed tools and completed edit calls without
copying arguments or results. Check the Git diff to confirm actual edits.

A provider error, incomplete response, mixed session IDs or missing diff fails
the run. Check the private result and `opencode-summary.json` before retrying.
When quota runs out, UASEF stops without switching providers. To resume partial
work, use `--resume PATH_TO_RESULT` with the original request in the same
unchanged checkout. This validates a file checkpoint and starts a fresh session.
It does not restore provider conversation state.

### Inspect a previous OpenCode run offline

Run `uasef builder diagnose PATH_TO_RUNNER_LOG` on a saved OpenCode
`runner.log` (up to 10 MiB). The command reads the log locally without
starting OpenCode, contacting a provider or writing files. It reports counts
and a status, omitting session identifiers, messages and tool contents.
Exit 0 means the response stream completed, 1 indicates failed or incomplete
output and 2 indicates an invalid input. Always verify the actual code separately.

## Change a feature in an existing app

For a Git app with a committed assignment.json and no UASEF inception database,
use a clean checkout with the application dependencies installed. Choose a
feature ID from the assignment. The example file uses ART and NOTES.

```sh
uasef builder implement NOTES --request "Let reviewers reply to an open note. Test replies on old revisions."
uasef builder implement NOTES --request "Let reviewers reply to an open note. Test replies on old revisions." --execute
```

The first command previews the prompt. The second invokes the signed-in Codex
CLI using the workspace-write sandbox. It combines service, interface (if
applicable) and acceptance criteria with the corresponding bundled skills.
It asks one Codex session to implement, test, repair and retest. It does not
run a separate provider retry on timeout or failure. Provider usage can incur
charges. Leave live databases, credentials and private exports out of the
checkout. Execute only in a trusted repository.

One standalone run may own the checkout at a time. A run requires a clean Git
baseline. It reports failure for an empty diff, a changed commit, or unexpected
edits to workflows or .uasef. These are post-run checks. They do not prevent
writes or undo them. Inspect the diff even after a failure. The printed local
temporary directory contains the prompt, output logs, and a result with the base
commit and changed paths. Keep these private. An unsuccessful command in
codex-summary.json can represent a problem that Codex subsequently fixed.
When Codex exits early with a log, the summary retains its process exit code
and command counts. A reported usage limit appears as `failure_kind: usage_limit`
without copying the provider's message. Review partial work before retrying.

When an interrupted run qualifies for recovery, its private `handoff.md`
lists the base, changed paths and original prompt. This lets the current
Codex session continue without an automatic provider retry. A reported
usage limit is also recorded in `result.json`. Keep the handoff private.
If a failed run printed a checkpoint, inspect its diff first. Supply its private
`result.json` and repeat the original feature and scope to start a fresh session.
Preview first, then add `--execute` to continue. There is no background retry.

```sh
uasef builder implement NOTES --resume "$RESULT" --request "Finish reviewer replies and rerun the tests"
```

Recovery checks the feature, checkout path, base commit, file list and a digest
of the partial edits. Changing the files or staging anything stops recovery.
Only ordinary unstaged files up to 1 MiB each and 200 paths qualify. Deleted
files, links, hidden paths, assignment changes and selected private paths are
ineligible. Ignored files are outside this check. Use only your own trusted
run reports. A checkpoint is a local comparison, not a backup or a signature.
Only a reviewed commit with passing application checks supplies verification
evidence. Review the test commands and changes before committing and running
`uasef verification ci`.

Installed virtual environments put their own CLI first on the Codex worker's
PATH. This lets a worker use the same builder even if another installation is
present. Existing managed projects continue to use the task queue below.

## Review a committed change

Save the full starting commit from `git rev-parse HEAD` before implementation.
Review the changes locally and commit them on a feature branch. Use the same
request in a fresh review. Activate the environment containing UASEF first so
that checks invoking `python` can import the same installation.

```sh
uasef builder review NOTES --base "$BASE" --request "Let reviewers reply to an open note"
uasef builder review NOTES --base "$BASE" --request "Let reviewers reply to an open note" --execute
```

Preview reads the local assignment and Git history. Execution requires a clean
standalone repository and a trusted, committed verification policy. UASEF runs
the named checks locally with your permissions. If they pass, a separate
ephemeral Codex session inspects the diff in read-only mode. Both review and
implementation accept an optional `--model` supported by your Codex account.
Each execution may consume provider usage. Keep private data out of the checkout.

The printed private directory contains `result.json` with the exact commit,
check results and review findings. A nonzero exit means stop. Repair findings
on the branch and repeat with the original base. A changed checkout, invalid
response, empty diff or changes to workflow or UASEF configuration cannot
pass this review. Review infrastructure changes separately. A successful
review records no approval and cannot authorize a release.

Add `--repair` to `builder review` to request one extra Codex session only
when the reviewer returns valid findings. This session can write to the
workspace. It receives the original assignment and the findings, runs under
the same checkout lock and leaves a diff. The command still exits nonzero
with `repair_pending` on a successful repair. Inspect and commit it before
reviewing again. Failed checks, provider errors and stale reports never
trigger automatic repair. There is no retry loop or automatic commit.

After committing fixes, pass the earlier private result to a fresh review.
Keep the same feature and original baseline. The earlier commit must be an
ancestor of the new work with a real change since that review. The reviewer
receives the previous findings as untrusted observations. Only the new
verification and review count for the new commit. Use `--jobs` for checks
that can run independently, with one worker by default and at most eight.

```sh
uasef builder review NOTES --base "$BASE" --request "Let reviewers reply to an open note" --follow-up "$PRIOR_RESULT" --jobs 3 --execute
```

## Package a checked commit

```sh
uasef verification ci --bundle ../service.zip --include server.js --include package.json --include package-lock.json
```

The optional ZIP is created only after the named checks pass on a clean commit.
Choose an unused path outside the repository. Repeat `--include` for every
required regular file using its exact Git path, including any nested assets.
Directories, links, glob patterns and hidden paths are rejected. Review this
list for sensitive content. File names cannot establish that contents are safe.
UASEF reads committed bytes directly, without local edits or generated outputs.
The report lists the files, byte count and SHA-256. The ZIP comment identifies
the commit. Rehearse installation and startup in a disposable directory before
deploying. Packaging does not install dependencies or contact a hosting provider.

For independent checks, `uasef verification ci --jobs 3` can run three checks
at a time in the same checkout. The default remains sequential. Use separate
temporary databases and output paths. Commands that depend on each other
should remain sequential. A changed checkout blocks packaging in either mode.

### Find the failing test without storing its output

Run `uasef verification ci --jobs 3 --diagnostics` to include a short
`diagnostic` object on failed checks. Builder reviews use this mode during
their initial checks. A failure still blocks review and packaging. Inspect
the named check in the report to find the failure category and, where
available, the test script and line to inspect.

The runner keeps only the last 32 KiB of combined output per check in
memory. It discards the buffer after classification. Reports contain no
raw messages, arguments, environment values or absolute paths. A location
requires a Python or JavaScript stack frame matching a relative script
argument tracked by the verified commit. A wrapper that invokes a separate
test file may therefore produce only a category. Categories and locations
are hints derived from test output. Exit status and repository checks still
decide whether a run passed. The default CI command keeps its original
status-only output.

## Rehearse promotion and rollback

Save the JSON output from `verification ci --bundle` with the corresponding
archive. Use a private store outside the checkout, one per application. Use
only bundles and reports from trusted builds. Pass a trusted smoke command
last. It runs with local user permissions inside a fresh extraction and should
check startup with disposable data. It receives a restricted environment.

```sh
uasef release promote --store ../candidates --bundle ../service.zip --report ../service.json --smoke node smoke.js
uasef release status --store ../candidates
uasef release rollback --store ../candidates --smoke node smoke.js
```

Include `smoke.js` in the ZIP for this example or pass an absolute path to
your own test script. The script must install any dependencies it needs.
Promotion checks the passing receipt, size, checksum, commit and file list.
The archive and its expanded contents must each fit within 256 MiB.
Only after a passing smoke test does UASEF atomically update `release.json`.
The current and prior ZIPs are addressed by SHA-256. Repeating a promotion
preserves the prior selection. Rollback rechecks and smoke-tests the prior
archive before switching. Status verifies both stored checksums. Protect
the directory and retain an external backup. This selects local artifacts
only. Deployment, process restarts and database restores are separate steps.

### Supervise a local release

For a trusted loopback service with a foreground launcher, start the checked
ZIP in a fresh temporary directory. Check liveness from a second terminal.

```sh
uasef release serve --store ../candidates --port 4381 --duration 60 --fallback --launch python /absolute/path/launch.py
uasef release health --store ../candidates
```

The launcher installs runtime dependencies and starts the service using
`HOST` (127.0.0.1) and `PORT`. Return HTTP 200, a JSON body up to 4096 bytes
with `{"ok":true}`, and the value of `UASEF_INSTANCE` in the
`X-UASEF-Instance` response header on GET /health. The per-launch identifier
distinguishes processes sharing a port over time. It is public and grants no access.
Child output is temporary, capped at 1 MiB per launch. Keep launchers quiet.

The default startup deadline is 120 seconds. After readiness the default
probe interval is five seconds with three consecutive misses tolerated
before stopping the process tree. Adjust with `--startup`, `--interval`
and `--failures`. A positive duration runs through the first passing probe
at or after that many seconds of service. Omit it for continuous supervision.
Use Ctrl+C to stop. A single supervisor owns the store until exit.

With `--fallback`, a crash, startup timeout or unhealthy service triggers
one attempt with the previous checked ZIP. Each launch has its own directory.
The selected ZIP stays unchanged. Inspect the JSON events for the active slot
and failure reason. A successful bounded fallback exits zero with
`slot=previous`. A failed service exits one. Health checks require the
ownership lock and a matching live response, even after an abrupt shutdown.
The latest record is kept in `health.json`. No request bodies are recorded.

Files inside the extraction are disposable. Keep persistent storage separate.
Only enable fallback for disposable data or schemas verified to work with both
versions. The launcher receives `UASEF_FALLBACK=1` when enabled. It can reject
unsafe configurations. The supervisor never restores databases or exposes a
public endpoint. Use a service manager for host restarts.

### Check an already deployed release

Use a private directory for each target and commit. The health probe sends
GET /health to the specified origin. It accepts HTTPS or plain HTTP on
127.0.0.1. It does not send credentials, follow redirects or store bodies.
Use only trusted service origins. The response must contain JSON with
`ok` set to true in at most 4096 bytes. An optional full `--commit` must
match the X-UASEF-Commit response header. This detects an unintended version.
The header is self-reported by the service.

```sh
uasef release watch --store ../health --origin http://127.0.0.1:4380 --commit "$HEAD_SHA" --samples 3 --interval 2
uasef release watch --store ../health --origin http://127.0.0.1:4380 --commit "$HEAD_SHA" --samples 0
```

The first command runs a deployment check. Any failed sample exits the
bounded run with code 1, even after recovery. The default is one sample.
The second monitors continuously until interrupted or stopped from another
terminal. The default interval is 30 seconds. One miss marks the service
degraded. Three consecutive misses open one incident by default. Set
`--failures` to change the threshold. Each transition emits one JSON line.
Forward that stream to an existing incident system if alerts are needed.

```sh
uasef release observations --store ../health
uasef release stop-watch --store ../health
```

Observations exit zero only for a fresh, healthy, running watcher.
`watch.json` stores check counts, latency, failure category and the last 100
transitions. A new run preserves the previous record in `watch.previous.json`.
Stopping targets the running watcher only. It leaves the application running.

### Notify an incident receiver

Configure `UASEF_WATCH_WEBHOOK` in the watcher's protected environment with
an approved HTTPS endpoint. Plain HTTP is limited to 127.0.0.1 for tests.
Use a receiver dedicated to this service. The endpoint can contain a private
path or query. Keep it out of command lines, source files and issue reports.
The watcher ignores this variable until you add `--notify`.

```sh
uasef release watch --store ../health --origin "$SERVICE_ORIGIN" --commit "$HEAD_SHA" --samples 0 --interval 30 --failures 3 --notify
```

After three consecutive failed checks this example sends a JSON POST with
`status` set to `down`. The first subsequent success sends `healthy`.
Initial success and short failures remain local. The receiver also gets
`origin`, `commit`, `reason`, UTC `at` and an event `id`. Authorize this
disclosure before enabling delivery. Health response bodies stay private.
Return a 2xx response and deduplicate retries by the `Idempotency-Key`
header, which matches the event ID. Redirects are never followed.

One queued message is attempted per check, oldest first. The watcher saves
the event before sending it. Restart with the same store, origin, revision
and destination to resume an open incident or pending delivery. A destination
fingerprint binds that queue to its original receiver. The 64 most recent
pending alerts survive a prolonged outage. Overflow increments `dropped`.
Inspect `notifications` in the observations for failed attempts, pending
events and lost messages. Pending or dropped messages also cause a nonzero
exit from observations and bounded runs. A watcher cannot report its own
host going offline. Run it on a separate host for production monitoring.

## Check what a deployment actually serves

After a rollout, use the trusted runtime ZIP and matching verification report
from that release. Keep them together and verify their provenance separately.
The report must show passing clean installation and supervision checks.

```sh
uasef release verify-deployment --origin "$SERVICE_ORIGIN" --store ../deployment \
  --bundle ../runtime.zip --report ../receipt.json \
  --asset public/index.html --asset public/app.js --asset public/style.css
```

Use a bare HTTPS origin. Select 1 to 16 distinct files. The command compares
`public/index.html` with `/` and other public files with their paths minus
`public`. It requests identity encoding and expects exact file bytes, so
select static files the server leaves unchanged. Redirects fail. Before and
after fetching the assets, the command requires a healthy `/health` response
with the report's exact commit in `X-UASEF-Commit`.

Add `--test-notification` only with an authorized HTTPS receiver configured
in `UASEF_WATCH_WEBHOOK`. After all checks pass it sends one event with
`status=test`, `reason=deployment_verification` and the run ID as its
idempotency key. A 2xx response confirms receiver acceptance. Verify any
downstream routing separately. No incidents are opened or retried.

Require exit code zero and retain the matching `deployment.json` from the
dedicated store. Each run replaces the previous record. The record includes
the origin, release and bundle identities, expected file hashes, per-request
results and timings. This point-in-time check complements continuous monitoring.

### Monitor deployed files after rollout

To detect stale files even while the API is healthy, start a watcher with
the same release inputs. Run it on a separate host with access to the HTTPS
origin. Choose an interval that accounts for bandwidth and request volume.

```sh
uasef release watch --origin "$SERVICE_ORIGIN" --store ../asset-watch \
  --bundle ../runtime.zip --report ../receipt.json \
  --asset public/index.html --asset public/app.js --asset public/style.css \
  --interval 60 --failures 2 --samples 0
```

The watcher takes an in-memory snapshot of the selected files at startup.
It uses the report's commit and rejects a conflicting `--commit`. Every
sample checks health, downloads each selected file and checks health again.
The first failed request ends the sample. A mismatch counts toward the
same incident threshold as an outage. Add `--notify` to deliver incidents
and recoveries to the configured receiver. Only a fully passing sample
can close an incident. Bounded runs fail if any sample failed.

Use `uasef release observations --store ../asset-watch` to check the live
watcher. Inspect `release` for the bundle digest and paths, and `probes`
for the latest per-request results. Restart with the same inputs to
resume queued alerts. Use a new directory when changing the origin,
release or ordered file list. A health-only watcher cannot take over a
file watcher's history.

## Run tasks through Codex CLI

For a new Git project, install the explicit runner preset. If copying the example
into a nonempty repository, add `--existing`. Preserve customized profiles by
merging [the preset](../templates/runners.codex.json) manually for existing installs.

```sh
uasef init . --adapter codex --harness codex --delivery github --idea "Review artwork across versions"
uasef builder work
uasef next
uasef task list
```

`builder work` starts the next planning step, registers a scoped planning
task and prepares a prompt without calling the model. Repeating it resumes
the same task. Inspect the prompt, then use `uasef builder work --execute`
to run one task in place. This calls the configured provider and can incur
charges. Alternatively use `--profile manual` and work in the current session.
Submit manual work, obtain an independent task review, then use `uasef complete`
on the corresponding inception step. Owner approval is still required where
specified. The planning task for INIT-014 drafts assignment.json.

Review `uasef builder plan` and run `uasef builder queue` once. After inception,
`builder work` selects an eligible BUILD task via configured role routing.
Use explicit dispatch for a particular ID or an isolated Git worktree.

Queueing is atomic and refuses duplicate IDs. Treat each assignment as one
baseline per project. After queueing, review any changes to assignment.json
against queued acceptance criteria. Complete inception and record actual owner
decisions before dispatch. Review the local runner configuration, skills and
project verification commands. Install and sign in to Codex CLI separately.

```sh
uasef dispatch BUILD-ARCH --profile auto
uasef dispatch BUILD-ARCH --profile auto --execute --worktree
```

Use a committed Git baseline for worktrees. Review and integrate the branch
yourself. The runner uses `codex exec --sandbox workspace-write --ephemeral --json -`
with prompt input from stdin. QA and security route to a read-only profile. A
custom Codex profile defaults to read-only. No trust, forced approval or sandbox
bypass flags are added. Provider calls may incur charges. Protect local logs.
A successful process must emit a completed response without error events. It
still needs review. This does not establish provider identity or human approval.

After integration, run named checks against a clean commit and have a separate
reviewer examine evidence. If changes are needed, send specific feedback.

```sh
uasef builder revise BUILD-ARCH --reviewer Reviewer --feedback "Document how to restore previous versions."
uasef dispatch BUILD-ARCH --profile auto
```

Revisions count toward the existing attempt limit. Failed runs still use inspected
recovery. Only tasks awaiting review can be sent back. Use the existing
[task review and approval flow](ORCHESTRATION.md) for acceptance, then preview
`uasef dispatch-ready --profile auto`. Do not use a second profile on the same
account as proof of independent human review. For actual release evidence see
[Verified Delivery](VERIFIED-DELIVERY-MILESTONE.md).
