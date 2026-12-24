# UASEF 1.0 completion audit

**2026-12-24 · Release candidate only. Hold the stable tag.**

Scope is the [Verified Delivery acceptance gate](VERIFIED-DELIVERY-MILESTONE.md#milestone-acceptance-gate).
The baseline is [7cc7db5](https://github.com/al-amin-khan/uasef/commit/7cc7db5b63039bdfd673f3e8e4fb974b183798b7).
This audit covers release readiness and functional evidence. It does not certify
an agent sandbox, every provider, every application or production operations.

| Gate | Evidence and decision |
| --- | --- |
| VD-00 integration | All changes through PR 40 are on main. [Framework CI](https://github.com/al-amin-khan/uasef/actions/runs/51563422904) and [application CI](https://github.com/al-amin-khan/uasef/actions/runs/51563422969) passed there. Require both again on the candidate. |
| VD-01 execution | Automated coverage includes mixed batches, dependency cycles, failure propagation, cancellation and interrupted work. A stopped worker requires inspection before reuse. |
| VD-02 verification | Tests reject missing evidence and changed commitments. Codex has completed real Prooflane work. OpenCode remains experimental. Its offline tests do not establish a live build, repair and review cycle. Keep that claim excluded pending owner review or provide live evidence later. |
| VD-03 governance | Branch audit passed for GitHub Actions app 15368. Both required checks apply to administrators. GitHub requires zero approving reviews, so record independent release review separately. |
| VD-04 deployment | Workorders CI publishes a rehearsed bundle and release manifest. The designated staging workflow had zero recorded runs. No persistent deployment receipt was available. |
| VD-05 recovery | Disposable alert, restore and rollback drills run in application CI. No hosted restore, acknowledged alert, operating targets or ownership record was supplied. |
| VD-06 web quality | The browser job exercises healthy and broken fixtures. It does not demonstrate real-user performance or manual accessibility acceptance on a hosted app. |
| VD-07 onboarding and traceability | The package suite covers isolated installation, guided setup, upgrade and restore. A single owner-approved requirement linked through review, checks, deployed digest and recovery on staging is still missing. |

## Candidate corrections

- A version change alone would reject newly initialized projects during upgrade
  and backup. Share the current version across those checks, retain old snapshot
  compatibility and compare the installed distribution, module, CLI and manifest.
- Resolve the backup parent before checking that the destination is outside
  the project. Preserve exclusive creation and reject a symlink at the destination.

## Release decision and evidence

Use the candidate commit's Actions runs as the versioned test record.
Run `python -m unittest discover -s tests` and `python scripts/test_package.py`
on Windows and Linux with Python 3.10 and 3.12. Retain the application
verification, browser quality, workorders release and operations artifacts.
Record archive hashes, the exact commit, and migration and rollback results.
Do not publish a stable artifact built from a different revision.

The release owner must designate staging and confirm the operational targets
in the [runbook](runbooks/workorders-staging.md). The GitHub environment
exists, but neither it nor the repository had the required staging variables
and secrets at audit time. No hosting or credential changes were attempted.
Promote the same tested artifact, record its digest, exercise the user journey,
rollback, restore and alert route, and collect the applicable web evidence.
Have the maintainer and an independent reviewer assess that evidence and any
explicit scope exclusions before tagging 1.0.0. Production is outside this gate.
