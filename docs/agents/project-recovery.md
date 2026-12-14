# Recover project work

1. Verify access under the [principles](../../constitution/principles.md).
   Resolve the project through the registry. Keep only stable `project_id`,
   `location` and lifecycle `status` there. Verify the destination and match
   the project identity. Pause execution for a mismatch or inactive project.
   Check the agreed branch and tip with `git status -sb` and `git log -1`.
   Resolve missing history, uncommitted work or a disputed tip with the PM
   before treating the checkout as current.
2. Read project instructions and follow links from the existing tracker.
   Trace changes with `git log -p -- <path>` and recover earlier context
   with `git show <commit>:<path>`. Match each owner decision to its
   commitment and revision. A store revision can span several commitments.
   Apply [authority](../../constitution/authority.md) to the latest terms.
   Stop superseded or revoked work even if its ticket still says ready.
3. For each current ticket, identify the assignee, dependencies, result
   evidence and remaining work. Reconcile uncertain effects before retrying.
   Report the next permitted step with source paths and commits. Leave
   unresolved work paused. Use installed Matt Pocock skills where relevant,
   such as `grilling` for unresolved scope or `tdd` for approved implementation.
4. Record changes in the project's existing Markdown. Link decisions to
   terms and tickets to results. Recheck the tip and reconcile concurrent
   edits before committing. From a fresh checkout, repeat steps 1–3 without
   chat history or local caches. Handoff is complete when the next PM can
   account for every decision and ticket.

## When records predate this workflow

Before handoff, inventory authorized sources, including ignored records that
a clone omits. Record the original tip, tracked paths and history, and compare
private file hashes locally. Preserve originals in place and keep private
data out of Git. If access or provenance is unclear, pause the affected work.

Reconcile each old entry against project Markdown. Add only missing,
shareable facts with source references. Flag ambiguous decisions in the
affected ticket for owner review and withhold execution. Leave the old
store as historical evidence. Maintain subsequent changes in Markdown alone.

Check that the original tip remains an ancestor, original paths have identical
content and history, and private hashes still match. Compare the fresh
checkout's conclusions with the inventory. Resolve omissions before handoff.
