# Reliability and memory roadmap delivery

This change implements the remaining local tooling for the proposed v0.5-v0.7
milestones. Those labels are roadmap targets, not a claim that stable releases
were published. The provider-backed agent test remains a separate acceptance gate.

## v0.5: state backup, restore and migrations

```powershell
uasef backup ../project-state.zip --project .
uasef restore ../project-state.zip ../restored-state
uasef upgrade --project ../restored-state
```

Stop workers and other writers first. Backups contain inception state, a consistent
SQLite snapshot (tasks, sessions, events and audit), and project-memory records.
They deliberately exclude source code, Git history, runner credentials/configuration,
raw logs, generated session files, custom policies/skills and other documents.
Keep those files in Git or your normal project backup. This is a state backup,
not a full project backup. State and memory text can still contain private material:
archives are not encrypted; protect them and do not commit them publicly.

Restores require a new nonexistent directory, validate checksums, paths, schema and
database integrity before publishing the directory, and clear execution leases.
They do not execute archive contents or imported runner configuration. Review the
restored state, copy it into a matching source checkout deliberately, regenerate
default framework files with upgrade, and reconfigure runners before dispatching.
References to evidence/logs not included in the archive may need reconstruction.
Checksums detect accidental corruption, not an adversary replacing the archive.
The supported archive format is schema 1, up to 20,000 files and 100 MiB uncompressed.
Backup refuses running tasks; file-change detection cannot replace stopping writers.

Tests cover supported inception upgrades, migration of the pre-parent-column task
schema, repeated upgrades, session/history round trips and corrupt/unsafe archives.

## v0.6: verification and interruption recovery

```powershell
uasef verification run --project . --timeout 300 -- python -m unittest discover -s tests
uasef verification check VER-ID --project .
uasef task verify API-001 --reviewer qa --evidence docs/review.md --verification VER-ID
uasef task recover --actor owner
```

Verification requires a clean Git repository root and records the exact commit,
command arguments, times, exit code and whether HEAD/working-tree state remained
unchanged. Receipt output excludes command stdout/stderr. Never put credentials
in command arguments. Commands run with your privileges and may modify files or
contact networks; use only commands you authorize. Timeouts may leave child
processes; inspect workers before retrying. Passing a command is not proof that
its assertions adequately cover requirements.

Create `.uasef/verification-policy.json` with `{"required":true}` and commit it
to require a current passing receipt at task verification. Legacy projects remain
compatible without that policy. Receipts in `.uasef/verification/` are local and
ignored by Git; they are not signed or authenticated. A changed commit, dirty
working tree, failed check or missing required receipt blocks verification.
The gate applies when task review is recorded; use protected CI for merge/release
enforcement. Later memory exports can dirty the tree, requiring a new checkpoint
and verification before another gated review.

### Named required checks (VD-02)

For stricter task review, commit `.uasef/verification-policy.json` with a named
suite. Replace these example commands with checks that cover your application.

```json
{
  "required": true,
  "checks": {
    "unit": {"argv": ["python", "-m", "unittest", "discover", "-s", "tests/unit"]},
    "integration": {"argv": ["python", "-m", "unittest", "discover", "-s", "tests/integration"], "timeout": 120}
  }
}
```

```powershell
uasef verification run --task API-001
uasef verification check VER-ID
uasef task verify API-001 --reviewer qa --evidence docs/review.md --verification VER-ID
```

`--task` takes the suite exclusively from the committed policy and runs all
named checks in name order. Each command runs from the repository root with
a default timeout of 300 seconds. Review the policy as executable code before
running it. A repository change during a check stops subsequent checks, which
are recorded as `NOT_RUN`. The receipt records exit codes without command output.

Task review requires passing results for the entire suite, the same task and
acceptance criteria, the same policy and clean commit, and nonempty review
evidence. A receipt from an ad hoc command cannot satisfy a named suite.
Existing boolean-only policies continue to accept commit-bound ad hoc receipts.

At `uasef task approve`, the receipt must still match the current state and the
recorded review. For new reviews with a receipt, the evidence files must also
match the contents recorded at review. If approval is blocked, run the checks
again and use `task verify` with the new receipt and evidence. This refreshes
the independent review while the task is awaiting approval. The approver can
then retry `task approve`.

While receipt-backed review is awaiting approval, the review remains in the
local task audit and appears in `uasef task show`. UASEF exports the review to
Git-backed project memory after approval, so the export itself does not
invalidate the reviewed commit.

Receipts are local evidence. Protected CI and release promotion have their own
acceptance gates.

### Run the same checks in application CI (VD-03)

Run `uasef verification ci` after checking out the revision to test. It reads
the committed named suite and writes a JSON report to standard output. It can
run in an ordinary Git repository with no local UASEF task database. A failed
command produces a report and a nonzero exit code. Invalid configuration or a
dirty checkout fails before checks start. If redirecting the report to a file,
write outside the checkout to keep the revision clean.

The [GitHub Actions workflow](../.github/workflows/application-verification.yml)
demonstrates this with UASEF's own checks. Applications can use the same layout
with their installed UASEF release and their own named commands. The workflow
tests the checkout's exact SHA, including the synthetic merge revision when
GitHub supplies one, and publishes per-check statuses, exit codes and the policy
digest. The JSON report carries no command output, arguments or credentials.

### Audit GitHub merge protection

The UASEF repository exposes two stable check names. `application-verification`
covers the committed suite and staging rehearsal. `framework-verification`
requires every framework test, package and live Git job group to pass. The
aggregate job runs after its dependencies even when a group fails or is skipped.

After both checks have reported on GitHub, configure classic branch protection
for the target branch. Require a pull request, require both checks from GitHub
Actions, and require branches to be up to date before merging. Enforce the
protection for administrators, leave pull request bypass lists empty, and keep
force pushes and deletions disabled. A solo maintainer can require zero approving
reviews. Set a higher minimum when an independent reviewer is available.

Run the read-only audit using an authenticated `gh` session with Administration
read permission. The App ID in this example was observed on the reference
repository's successful GitHub Actions check. Teams can confirm their App ID in
the check-run API response before configuring it.

```bash
python scripts/audit_github_branch_protection.py --repo al-amin-khan/uasef --branch main --app-id 15368
```

The JSON report exits `0` for `PASS`, `1` for `FAIL`, and `2` for `UNVERIFIED`.
It audits classic protection on GitHub.com. If the repository uses rulesets,
inspect the effective rules and bypass actors separately. To demonstrate merge
blocking after setup, use a disposable PR with a deliberately failing named
test and confirm GitHub blocks merging. Review changes to the workflow and
verification policy as part of code review.

[GitHub branch protection API](https://docs.github.com/en/rest/branches/branch-protection)
· [Required status checks](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks)

### Interruption recovery and runner acceptance

Recovery already marks expired running leases failed instead of silently rerunning
work. Tests now exercise abrupt process exit, repeated recovery, rejecting stale
worker completion and issuing a new lease on retry. Inspect workers/worktrees
before retrying; recovery does not kill processes or merge worktrees.

Run a real agent acceptance test with an explicit configured model:

```powershell
python scripts/live_agent.py --model provider/model --execute
```

This invokes the real OpenCode adapter in a disposable directory and independently
checks the resulting JSON artifact. Global agent permissions/configuration apply;
the directory is not an OS sandbox and provider charges can apply. Pass provider
environment variable names with `--env NAME` only when necessary. Authentication
and permission errors fail the test; mock tests do not count as provider success.
No model ID was supplied during implementation, so this acceptance gate is pending.

## v0.7: history inspection and indexed retrieval

```powershell
uasef memory timeline --limit 100 --offset 0
uasef memory conflicts
uasef memory search "storage latency" --limit 10
uasef memory search "storage" --rebuild
```

The chronological timeline includes original ideas, requirements, decisions,
preferences and verification declarations, links, authors, claim types and whether
a record was superseded. Conflicts report missing references, revision cycles,
competing successors and different active records sharing a title/task. These are
structural or heuristic findings for human review, not semantic contradiction
proof. Nothing resolves or deletes decisions automatically.

Search uses a disposable SQLite FTS5 cache with ranked bounded excerpts, indexes
changed files and removes deleted records. Each query stats the source files;
unchanged documents avoid JSON parsing and full-text scans. This is not constant
time indexing or semantic retrieval. Timestamp/size-preserving edits require
`--rebuild`; authoritative records remain the JSON files. Search can include
superseded decisions; inspect the timeline/record before using one as current.
If FTS5 is unavailable use `memory list --search`. Do not share the derived cache.

Commit messages use Conventional Commit scopes and `Roadmap-Targets` trailers.
No stable v0.6/v0.7 release tag should imply the pending live-agent gate passed.
