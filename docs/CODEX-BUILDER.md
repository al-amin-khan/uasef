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
Only a reviewed commit with passing application checks supplies verification
evidence. Review the test commands and changes before committing and running
`uasef verification ci`.

Installed virtual environments put their own CLI first on the Codex worker's
PATH. This lets a worker use the same builder even if another installation is
present. Existing managed projects continue to use the task queue below.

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
