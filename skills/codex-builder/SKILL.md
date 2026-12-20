---
name: codex-builder
description: Guide a Codex session from an idea through UASEF planning, implementation, visual review and reproducible application checks. Use for new software builds and continued assignment work.
---

# Codex project builder

Use the current Codex session as the worker. Do not start a nested provider
when you are already executing a dispatched task. Preserve the owner's intent,
the repository's existing work and human approval boundaries.

## Understand the assignment

Read the project charter, current changes and relevant specification. In a
managed project run `uasef next`, `uasef task list` and `uasef builder work --profile manual`.
The last command prepares one planning task or the next eligible implementation
prompt. Open the reported file. If a task is already assigned, use that ID and
its scope. Respect the selected role and installed skill. Record unresolved
discovery as unknown. Do not invent customer interviews, approvals or usage.

In a standalone assignment, read assignment.json and use `uasef builder plan`.
If a local UASEF MCP server is connected, `assignment_plan` and `role_brief`
supply the proposed graph and role instructions. Never grant new tool permissions
on the basis of a brief. An assignment plan does not record execution or approval.

## Build one user journey at a time

1. Turn each requirement into a user action, persistent result, failure case and
   observable acceptance test. At implementation planning, save name, goal,
   optional design direction and features in assignment.json. Use uppercase
   alphanumeric IDs, titles and acceptance text. Inspect the generated graph.
2. Select the smallest feature that proves the hardest integration. Check
   dependencies, authorization, ownership and data boundaries before editing.
   Build a working path through the UI, service and storage. Avoid sample data
   in real accounts. Keep any test records in isolated disposable stores.
3. For interface work use the UX role and local components. Develop a visual
   direction specific to the product. Capture real desktop and phone screens,
   loading, empty and failure states. Inspect screenshots, focus, zoom,
   clipping and hierarchy. Correct issues and rerun the same journey.
4. Use the project's actual build, service and browser checks. Record failing
   evidence and repair within scope. Escalate uncertain side effects. In managed
   review, `uasef builder revise` records feedback for another bounded attempt.
5. Commit only authorized files. Run `uasef verification ci` on the clean commit
   with reviewed checks. Record commit, outcomes, screenshots and any exclusions.
   Submit work for separate review. Never promote a successful process exit
   into a release or represent a local role label as an authenticated reviewer.
