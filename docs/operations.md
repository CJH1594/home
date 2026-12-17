# Home operations

## Maintain the registry

Home maintains [projects/](../projects/) manually in the trusted checkout.
For an approved registration or change, verify the stable ID and actual
absolute directory with the PM under the [access rules](../constitution/principles.md).
Stop on ambiguous mappings, symlinks or conflicting edits. Preserve existing
records. Record the decision and revision in the project's Markdown.

Create or update only `projects/<id>/registry.json`. For example, a synthetic
project named demo uses this shape with its own absolute location.

```json
{"project_id":"demo","location":"/example/developer/demo","status":"active"}
```

Use an owner-only ID directory (0700) and regular single-link file (0600).
Review the previous contents and replace the file atomically in that directory.
Read it back, matching the ID to the directory name and location to the
verified project root. Recheck permissions after checkout. Keep assignments,
commitments and results in the project. Reconcile [Telegram pins](telegram-project-rooms.md#operator-transition)
before routing after a change.

- Only `active` permits consideration for dispatch. Follow [project recovery](agents/project-recovery.md)
  and verify current authority first. A registry edit starts no work.
- Set `paused` to withhold dispatch. Stop affected work and reconcile pending
  effects with the PM. Record unresolved cleanup locally.
- For archive, preserve results and history, verify work has stopped and
  cleanup is complete, then mark `archived`. Retain the locator. Leave
  interrupted or disputed transitions paused for review.

## Project files

Preserve existing layouts. Choose a root for new work by ownership and scope.

- Small side projects owned by Home belong in `~/home/work/<project>/`.
- Independent development projects belong in `~/developer/<project>/`.
- One-off development experiments belong in `~/developer/temp/<project>/`.

Each project owns its own `release/` directory. Home has no shared release directory.

Keep build outputs, temporary files and test roots in the owning checkout's
ignored `.cache/`. Verify exclusion with `git check-ignore .cache/`. Keep private state
in the selected client's `.data/` directory. Before setup, verify that
`git check-ignore homecore/telegram/.data/ homecore/telegram_dm_client/.data/`
lists both paths. Preserve both directories outside cache cleanup.

Place finished deliverables in the project’s `release/` and link each from
`docs/` with its purpose and usage. Check the relative link and open the
artifact from the project before recording the result. Preserve previous
versions and review the Git diff for private material. External publication
requires explicit permission.

## Telegram chat

For [personal DMs](../homecore/telegram_dm_client/README.md), bind each bot
to one session. Ordinary text starts an idle turn or steers active work.
Use `/queue` for a separate follow-up. The client forwards the final reply
and [marked outputs](../homecore/telegram_dm_client/README.md#attachments)
automatically for participating turns. Never send a second copy manually.
Stop the previous listener before switching clients for the same bot.

### Legacy group listener

Send ordinary text in the Home DM. In a privacy-enabled project group,
reply directly to the bot’s message or send `/ask@BotName question`.
Replace `BotName` with the bot’s username. An idle thread starts a turn.
A busy thread queues ordinary messages in Codex. The final answer returns
automatically to the originating chat.

| DM | Group | Action |
| --- | --- | --- |
| `/status` | `/status@BotName` | Check whether Codex is idle or busy. |
| `/steer instruction` | `/steer@BotName instruction` | Redirect the active turn. |
| `/stop` | `/stop@BotName` | Interrupt the active turn. |

Chat and controls grant no execution approval. Reconcile bindings, receipts
and the cursor before enabling the listener. Follow
[the operator transition and enrollment checks](telegram-project-rooms.md#operator-transition).
Only the authorized operator runs the single listener from the trusted Home checkout.

```sh
/usr/bin/python3 -IB homecore/telegram/home_telegram.py --live keychain
```

See [project rooms](telegram-project-rooms.md) for speaker selection
and enrollment and [owner provisioning](telegram-provisioning.md)
for dedicated bots.

## Wiki

Follow the [Wiki guide](agents/wiki.md).
