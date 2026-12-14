# Local Markdown tracker

Publish each feature spec at `.scratch/<feature>/spec.md`. Give each ticket
its own `.scratch/<feature>/issues/NN-slug.md`, starting at `01`.

Fetch a ticket by path or by number within its feature. Read the spec and
follow **Blocked by:** to the listed ticket numbers. Use `None` for no
dependencies. Check each prerequisite’s evidence for the result you need.

Record [triage](triage-labels.md) under **Triage:**. Preserve **Status:**
and completion evidence during triage. For completion, record the commands
run, observed results and remaining gaps against the acceptance criteria.
Distinguish synthetic checks from live verification.
