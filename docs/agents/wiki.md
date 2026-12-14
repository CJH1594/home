# Operating the private Wiki

Work on demand. From Home, set `wiki` to the verified private Git root and
read its `AGENTS.md`. Check [access](../../constitution/principles.md) again
before following sources. [Dots](../dots-instructions.md) may only read needed,
permitted Wiki pages through native ChatGPT. The CLI steps exclude Dots.

## Upgrade and reconcile

From a clean, complete local history, run `python3 -B -m homecore.wiki upgrade "$wiki"`.
Read the findings even when setup succeeds. For each legacy page missing
metadata, verify the original records and revisions against `revisions.md`
and Git history. Preserve its body and links. Prepend the verified type
and sources as in the example below. Leave uncertain claims for Home review.
Run `python3 -B -m homecore.wiki concepts "$wiki"` and confirm each migrated
page appears. Run `check`, inspect the diff and commit only the reviewed edits.

## Submit and ingest

PMs and specialists send Home a lesson, linked evidence and exact revisions
via stdin to `python3 -B -m homecore.wiki submit "$wiki" atlas.md`.
Stop at the unique inbox path returned. Presence means pending.

Home alone interprets submissions and edits canonical content. Select one
path from `python3 -B -m homecore.wiki pending "$wiki"` as `item`.
If a submission stopped before returning a path, first inspect pending
items and `git -C "$wiki" log -p -- inbox/`. Avoid a second submission.
For a present item missing from HEAD, inspect its full history and both
staged and unstaged changes. A previous deletion requires decision review.
For an item with no history, compare its bytes with the verified original.
Preserve divergent drafts and resolve incomplete content at that path.
Home can then commit just that path under the Wiki lock with
`python3 -B -m homecore.wiki recover "$wiki" "$item" < "$original"`.
Confirm the commit contains the complete contribution before ingest.

Start with a clean checkout. Capture `base=$(git -C "$wiki" rev-parse HEAD)`
and read `git -C "$wiki" show "$base:$item"`. Compare the cited revisions
with existing pages before deciding what to retain.

In synthetic Atlas, the owner chose North in plan r7. Create
`pages/route.md` linking to `[Gate](gate.md)`. On `pages/gate.md`, cite
field r2 for the shut gate and label a possible delay on
`[North](/pages/route.md)` as Home's inference. Link both from `index.md`.
Give each page a descriptive YAML type and link claims to their sources
in the body. For example, start the route page with

```markdown
---
type: route
sources:
  - resource: project://atlas/plan.md
    x-home-revision: r7
---
# North route

The [owner decision](project://atlas/plan.md) selects North at r7. See [Gate](gate.md).
```

## Query

Start at `index.md`, follow North to Gate and answer “Did the owner predict
a delay?” Cite plan r7 for the choice and field r2 for the observation.
Neither establishes an owner prediction. Check original records for exact
wording, disputed claims or current authority. State any gaps. Send reusable
corrections through the inbox.

## Merge, split and lint

For each new proposal repeat the ingest review with fresh IDs.

- **Merge** when readers need one route brief. Move Gate's observation,
  inference and field r2 source into North alongside plan r7. Redirect
  inbound links, remove the redundant page and drop its index entry.
- **Split** when other routes need the observation independently. Move it
  with field r2 into `pages/access.md`. Keep the decision with plan r7.
  Link the pages both ways and index each.
- **Lint** with `python3 -B -m homecore.wiki check "$wiki"`. Inspect every
  reported path. Repair malformed metadata against the source. Replace
  stale `gate.md` targets with `access.md`, link orphaned pages from
  related material and fill index gaps. Rerun until clean.

## Audit

Trace each claim from the index through its page to the cited revision.
Use `git -C "$wiki" log -p -- log.md "$item"` and the log's
`commit:inbox/path` with `git show` to recover the original proposal.
Check attribution, dates and scope even when lint passes. Choosing North
doesn't establish that the gate opened.

If dispatch r3 says open and field r2 says shut at the same time, compare
the originals for corrections. Keep uncertainty explicit. Decline an
unsupported replacement with both citations, or leave the item pending
if evidence is missing. Seek owner clarification for disputed intent.

## Publish one reviewed decision

Stage only the intended pages, deletions and index edits with
`git -C "$wiki" add -- <paths>`. Lint again. Capture
`tree=$(git -C "$wiki" write-tree)` and inspect
`git -C "$wiki" diff "$base" "$tree"`. For the initial article run

```sh
python3 -B -m homecore.wiki curate "$wiki" "$item" accept \
  --base "$base" --tree "$tree" \
  --source project://atlas/plan.md@r7 --source project://atlas/field.md@r2
```

Choose `merge` or `split` for the corresponding edits. For `decline`, use
an unchanged tree and add `--reason 'Conflicting noon reports'`. Supply
one `--source` per actual revision for every decision.
Use durable sources. The published tree must resolve each local target
after removing the handled item. Cite the original project record or a
retained page. Use Git history to trace the temporary inbox path.
Keep other editors away from the proposal and log until publication finishes.

Inspect `git -C "$wiki" show HEAD` for the log entry, applicable page and
index changes and removal of only this item. Recheck pending and lint.
After interruption or a stale review, compare history, pending and local
diffs. Preserve independent edits. Review fresh IDs only if still pending
in Git. Never replay a recorded decision.
