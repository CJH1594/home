# Telegram project rooms

Each project has one room for the owner, Home, the PM and project experts.
Within the owner’s delegation, the PM chooses the team and who speaks.
Home coordinates cross-project strategy. The owner confirms the decision.

For speaker changes, update the [private bindings](#operator-transition).
Verify the existing session and assignment before changing the roster.

## Address the room

- Use `/team` to see the currently reachable agents and their stable role
  labels. Build the list from verified project assignments and available
  routes. Omit unavailable agents.
- Address `@role` or reply to a participant’s answer to select that speaker.
  For a shared bot reply, use the original answer’s verified role. If the
  target cannot be verified or reached, do not substitute another speaker.
- Send an ordinary question to let the PM answer or silently select the
  most relevant agent. Show one answer, without a routing announcement.
  Allow multiple answers only when the owner explicitly asks for them or
  a concrete conflict requires different views. Bot messages never trigger
  automatic exchanges.

Telegram group privacy can prevent ordinary text or a role mention from
reaching the bot. Use `/ask@BotName question` with the bot’s actual username
or reply directly to its message. A role label alone cannot ensure delivery.
An undelivered message gives the PM nothing to route.

## Identity and privacy

The shared Home bot identifies each speaker with a stable role label.
Separate Telegram identities require [provisioning](telegram-provisioning.md)
and manual creator confirmation. Keep the shared bot available while
provisioning is pending or unavailable.

Use only the verified room’s project context. Keep DM content and other
projects’ conversations private, including when Home speaks. Apply the
[chat controls](operations.md#telegram-chat) and [authority rules](../constitution/authority.md)
to every turn. Speaker selection grants no approval. The PM makes the
routing decision without a separate detector. Keep only minimal bindings,
cursor and receipts in Home. Do not store message bodies.

Group `/steer` and `/stop` require an active turn tied to an originating
input in the same room and assignment. Wait for queued input to appear
in Codex before steering. A local turn or a steer alone cannot establish
group ownership. The owner DM retains local controls on its verified pin.
After interruption, the listener reconciles ordinary input by update and
client ID. Check the current turn before issuing a fresh control.

## Operator transition

Only an authorized operator handles private inputs. Keep them out of Git,
agent prompts and logs. Leave the current listener untouched during review.

1. Before enabling Telegram, reconcile each binding and thread pin with the
   current project record, registry and owner. Preserve original records,
   approvals, sealed sessions, managed IDs and receipts. Resolve pending
   decisions, sends, bot changes and unfinished turns. No command migrates
   previous state or starts a listener automatically.
2. Verify Git ignores `homecore/telegram/.data/` in the trusted checkout.
   Leave source directories at their normal permissions. Use owner-only
   0700 for `.data/` and all directories beneath it, including `receipts/`
   and `offsets/`. Use 0600 regular single-link files. Reject symlinks at
   every level. Prepare `homecore/telegram/.data/bindings.json` privately
   with exactly these fields.

   - `owner` is a positive integer. `bot` is the manager's decimal string ID.
     Keep its exact `username` and the distinct foreground `listener` pane.
     `home` is the Home session pin. `groups` is an array, empty for DM only.
   - Each enrolled group holds negative integer `chat`, registry ID `project`,
     assigned `pm`, positive commitment `revision`, PM `pin` and `roster`.
     Omit unenrolled groups. For a verified existing child add
     `"managed":{"id":801,"username":"DemoPMBot"}` using its actual identity.
     For creation and specialist identities see [provisioning](telegram-provisioning.md).
   - Use an empty object for a PM-only roster. Otherwise map lowercase role
     names to `agent_id`, short printable `description`, current `assignment`
     ID and `pin`. Use a separate project liaison for the Home role.
   - Every pin contains `pane`, `terminal`, absolute `cwd`, integer `pid`,
     `start` (C-locale ps lstart), absolute kernel `executable` and lowercase
     UUID `thread_id`. Match the thread to the actual Codex session independently.
     For explicit resume use `codex resume <thread_id>` with the pin as
     the first operand. Options before the ID and `--last` fail verification.
     Check the workspace, unique role label, terminal and foreground process
     through Herdr. Use Home in the Home workspace and `PM: <pm>` or
     `Specialist: <agent_id>` in `Home/<project>`. Keep pins distinct.
3. Check the Home working directory against the trusted checkout and each
   project directory against the [registry](operations.md#maintain-the-registry) with exactly
   `project_id`, `location`, and active `status`. Verify the owner, manager and
   optional child are the entire private audience. Reconcile every discrepancy
   before enabling that route. The operator maintains revision, PM and assignment
   pins from the project record. Withdraw stale bindings immediately on changes.
4. At approved cutover, stop the previous listener and confirm exclusive
   ownership. Reconcile the last consumed update with all prior cursors,
   including any in `work/ops/.cache/` or `.cache/`. Preserve evidence and
   resolve cache conflicts before polling. Install the verified next positive
   update ID as decimal digits without a newline in
   `homecore/telegram/.data/offsets/telegram-<id>.offset`. Use the manager bot ID.
   A missing cursor blocks polling.
5. Reconcile managed, native and room receipts and SQLite sidecars against
   original updates, client IDs and message IDs. Preserve the reviewed stores
   under `homecore/telegram/.data/receipts/`. Receipts without matching
   session scope cannot authorize delivery or directed replies. Verify the
   optional owner vault at `homecore/telegram/.data/telegram-owner.sealed`.
   Resolve outstanding effects, install the reviewed binding atomically
   and follow the
   [foreground command](operations.md#telegram-chat).
   Verify an authorized DM, group `/project` and `/team` on their original
   threads. Reply only to newly verified role messages. Never reset the cursor,
   recreate a missing thread or retry an uncertain send. On discrepancy stop
   and reconcile Telegram message IDs and Codex client IDs before resuming.
