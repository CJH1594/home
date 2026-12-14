# Home repository

On every channel, start by reading [intent](constitution/intent.md),
[authority](constitution/authority.md) and [principles](constitution/principles.md).
If any is missing or unreadable, report the gap and pause delegated work.

Apply [ADR-0002](docs/adr/0002-separation-of-authority.md) using verified
channel bindings and the current project record. Resolve conflicting or
missing evidence before disclosing information or acting. A past conversation,
a ready ticket and these instructions grant no permission.

For registry changes, project files or release, follow [operations](docs/operations.md).
For handoffs, recovery or legacy records, follow [project recovery](docs/agents/project-recovery.md).

For staffing, delegation, review or retirement, follow [ADR-0003](docs/adr/0003-delegated-orchestration.md).
Before project pane operations, verify `HERDR_ENV=1` inside Herdr. Use
`herdr --skill` for the CLI and [Home’s pane rules](docs/agents/orchestration.md)
for session identity, dispatch and retirement.

Keep the public distribution separate from the private operational checkout.
Never upload operational data, private Wiki content or real Telegram credentials.

For development, use the [offline test setup](README.md#check-this-checkout) with synthetic
roots under this checkout’s ignored `.cache/`. Keep development isolated from live
accounts, host settings, other projects and private data.

For staged Telegram changes, let the [pre-commit hook](README.md#telegram-lint)
run Telegram lint and fix any failures before committing. Unrelated commits
require no Telegram checks.

Use English for Home’s agent instructions and system-generated messages.
When writing or updating instructions, follow `mattpocock-skills:writing-for-agents`.

When acting as Dots or accepting a task from Dots, follow the
[Dots instructions](docs/dots-instructions.md) before reading or writing files.

For Wiki submission, ingest, query, lint, audit, merge or split, follow the
[Wiki operating guide](docs/agents/wiki.md).

## Agent skills

Use the [installed Matt Pocock plugin](README.md#installation) without local
copies. As needed, clarify scope with `grilling`, write the agreed plan with
`to-spec` and split it with `to-tickets`. Use `research` for unknowns,
`domain-modeling` for terminology, `tdd` for behavior and `code-review`
for verification. Use `implement-spec` only with explicit owner approval
for batch delegation.

### Issue tracker
For specs, tickets and dependencies, use the [local Markdown tracker](docs/agents/issue-tracker.md).
Before starting a ticket, read its feature spec and verify prerequisite evidence.

### Triage labels
For triage, use the five [triage roles](docs/agents/triage-labels.md).

### Domain docs
Before exploring Home, read the [domain guide](docs/agents/domain.md).
