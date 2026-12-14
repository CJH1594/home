# ADR-0001 Single writer per store

## Project records

A PM must be able to [resume work](../agents/project-recovery.md)
from the project’s Markdown and Git history using installed
Matt Pocock skills, without a state service. Preserve original records.
Check the current revision before writing and reconcile concurrent edits
before committing. Apply [ADR-0002](0002-separation-of-authority.md) when
recording owner decisions.

## Private Wiki

PMs and specialists submit unique Markdown files to the [Wiki inbox](../agents/wiki.md).
Serialize Wiki Git writes so concurrent contributions survive. Home alone
edits canonical pages, checks for duplicates by source and revision,
reconciles conflicts and links pages to the original records.
