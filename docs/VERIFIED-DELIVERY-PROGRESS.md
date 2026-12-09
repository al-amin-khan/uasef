# Verified Delivery progress

Milestone: **CORE-VD-001**. Overall status: **in progress**. Updated 2026-11-17.
This record distinguishes completed integration from individual implemented fixes
and remaining acceptance work. The full milestone is not complete.

| Phase | Status | Evidence / next action |
|---|---|---|
| VD-00 Consolidation | Complete | PR #8 merged; all 10 CI jobs passed at 87f9eb2 |
| VD-01 Coordinator correctness | Complete on acceptance of PR #11 | PR #9 failure/cycle fixes; PR #10 readiness; PR #11 cancellation, ownership, bounded attempts/output and environment restrictions |
| VD-02 Required verification | In progress | Named receipts bind checks to the task, acceptance, policy and commit. Local approval rechecks the reviewed receipt and evidence. Merge/release enforcement and real-provider acceptance remain open. |
| VD-03 Protected CI | In progress | Both GitHub Actions checks are required on `main`, including for administrators. [PR #18](https://github.com/al-amin-khan/uasef/pull/18) confirmed a failed application check blocks merging. Dependency and workflow maintenance remain ongoing. |
| VD-04 Release path | In progress | The [work-order reference application](../examples/workorders/README.md) publishes an artifact after the disposable rehearsal. A manual workflow can promote the same verified archive to a persistent Linux host. Configuring the host and proving a hosted rollout and rollback remain open. |
| VD-05 Operations | In progress | CI rehearses alerts and SQLite recovery. Inception updates are atomic, and the resources CLI reconciles reviewed instruction changes. The [staging runbook](runbooks/workorders-staging.md) proposes the operational baseline. Owner and target confirmation, hosted alert delivery and restore, and operating costs remain open. |
| VD-06 Web quality | In progress | [Web verification](WEB-QUALITY.md) covers HTTP routes and Chromium desktop and mobile views, with axe, keyboard, lab timing, and optional JSON-LD and language-alternate checks. Application CI publishes healthy and broken fixture results. Project-specific manual and deployed-site evidence remains open. |
| VD-07 Usability / final demonstration | In progress | Guided setup supports resumable drafts and targeted edits. Conditional questions and full reference-application acceptance remain open. |

## Completed baseline

[PR #8](https://github.com/al-amin-khan/uasef/pull/8) integrates PR #7, guided
initialization, the milestone plan, UI/UX gates and project-local workflow copying.
The main merge commit is 44cb05bcd08b69406d2d4ba2e73d5be179c7a58e.

[CI evidence](https://github.com/al-amin-khan/uasef/actions/runs/43861522709)
for source 87f9eb290a125448b79264b59dd530b46afeb575: full unit/integration tests
and isolated sdist-built-wheel checks on Windows/Linux with Python 3.10/3.12,
plus live Git-tool integration on both operating systems. Packaging now exercises
the guided interview, portable release workflow and customized-file preservation.
A separate legacy-schema memory-export regression also passed locally.

## First VD-01 increment: audit F01 and F03

- Dispatch now separates the message from its exit status. Runner failure, timeout
  or launch failure produces CLI exit 1, with the original exit retained in the run.
- Bulk dispatch attempts every independently selected task and reports the maximum
  outcome code; configuration/eligibility errors return 2 instead of false success.
- Combined dependency/delegation validation catches direct and transitive cycles.
  Validation, insertion and audit writes share a SQLite write transaction.
- Local command: `python -m unittest discover -s tests -p test_coordinator_regressions.py -v`.
  Initial result: 8 passed on Windows/Python 3.12; a ninth test covers large-prompt timeout and stdin delivery. Cases include real shell failure, serial
  and parallel mixed batches, timeouts, missing executables, blocked dispatch,
  rejected ancestor cycles, atomic rejection and valid sibling ordering.
- Windows/Python 3.10 CI exposed a blocking stdin-pipe write that could bypass the timeout. Generic runners now receive the prompt file directly as stdin; a large unread prompt must time out and a reader must still receive its complete contents.
- Existing OpenCode-error and failed-run tests now assert nonzero CLI results.
  Cross-platform CI must pass before merging this increment.

## VD-01 implementation sequence

Readiness was delivered in PR #10. Managed cancellation, retry ownership and
runner environment/attempt/output limits are implemented in the final increment
below; integration depends on its CI acceptance. Next phase: VD-02 required
verification tied to task acceptance and the current commit.

No production rollout, paid provider call, repository-protection mutation or
stable release tag is implied by these changes. Real-provider acceptance remains
pending a configured model; backup scope remains UASEF state, not production data.


## Readiness increment

Implementation gates now check all canonical inception steps, approval notes and
artifact availability. Planning tasks may target an eligible inception step;
a feasibility exception records its scope/reason, expires within seven days and
allows one attempt. Existing task statuses/history survive the additive migration.
Regression coverage includes real inception CLI transitions, malformed state,
missing approvals/artifacts, blocked claims/manual submissions, spike expiry and
attempt limits, delegation isolation and migration. Cross-platform checks are
required before integration. The subsequent managed execution increment is documented below.


## Managed execution increment and VD-01 acceptance

PR #10 merged readiness after all 10 CI jobs passed (91 tests in each test job):
https://github.com/al-amin-khan/uasef/actions/runs/44017952632 .

The final VD-01 increment implements cancellation, Windows Job Object/POSIX group
cleanup, worker ownership locks, audited inspection before uncertain recovery,
shared runner environment restrictions, bounded attempts and retained output.
Runtime regressions cover real descendant timeout/normal-exit cleanup, cancellation
ownership, output/environment limits, uncertain cleanup and Windows launch refusal. Final
cross-platform CI must pass before integration; only then is VD-01 accepted.

Remaining limitations are explicit in ORCHESTRATION.md: no OS sandbox, no rollback
of external effects, and interrupted POSIX workers/deliberately detached processes
require operator inspection. VD-02 required verification is the next phase.


Acceptance rule: this VD-01 completion entry takes effect when PR #11 is merged
with all ten CI jobs passing on its final commit (Windows/Linux tests and installed
package checks on Python 3.10/3.12, plus live Git-tool integration). The PR records
the immutable CI run and source commit. Subsequent milestones remain planned;
completion of VD-01 does not certify application or production readiness.
