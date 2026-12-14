# Owner provisioning for Telegram

Run this optional command yourself on a trusted Mac. Home continues working
without a dedicated bot. Agents can review a synthetic plan. Never give an
agent the terminal, QR code, credentials, vault, passphrase or session.
Use a reviewed, persistent Home checkout with no screen sharing, session
recording or untrusted processes under your account.

## Review and enroll

Follow the [operator transition](telegram-project-rooms.md#operator-transition).
Confirm the current project record permits this specific management action.
Only the owner may apply it from the trusted terminal. Use one method per
creation. Keep the listener stopped under the approved cutover until the
handoff is complete. The helper takes its cursor lock and checks enrollment.

For a new identity add `"managed":{"username":"DemoPMBot","name":"Demo PM","after_update_id":50}`
to the enrolled group. Replace 50 with the last consumed update (offset minus
one). The default recipient is the PM. For a specialist include `agent_id`
matching an active roster entry inside `managed`. The manager speaks for the
other participants. Use the same private owner and manager throughout.

Preview the plan first. Repeat with `--apply` and type the displayed phrase
only after verifying every field. Preview opens no session. All examples use
synthetic names. Replace them locally.

- **Manual creation.** Run `python3 -IB homecore/telegram/provision_telegram.py demo --create`.
  Open the returned link once in Telegram as the owner. Verify the manager,
  username and display name. Invite only that child with no extra privileges.
  Verify exactly the owner, manager and child. Run the same helper with
  `demo --attest`, then `demo --attest --apply` to record the invitation.
- **Owner API.** Use the [optional session](#optional-api-session-setup).
  Run `.cache/telegram-owner/bin/python -IB homecore/telegram/provision_telegram.py demo --api`.
  For an enrolled basic group this creates the child and invites it without
  forwarding history. Verify the two original members first. To create a new
  basic group, stage `chat` as JSON `null` and add `--title 'Demo'` instead.
  Verify the returned child and negative group ID. The new group initially
  contains the owner and child. Invite the existing manager separately with
  owner permission. Replace only `chat` with that exact negative ID after
  verification. A staged group blocks listener startup.

After authorized startup the listener matches the real manager event to the
owner, cursor, child and room. It checks the child credential and private
membership before completing the binding. Keep the reviewed settings intact.
For later session or roster changes carry forward the independently verified
numeric child ID and username as an existing binding. A missing event or lost
receipt requires owner reconciliation. Never inject an event or switch methods.

## Maintain or withdraw

Use the same preview and confirmation procedure with the project ID and
one of these options. Verify the agent, project, bot and audience each time.

- Use `--name 'Demo PM' --request change1` or `--rotate --request change2`
  with a fresh operation ID. A lost reply blocks changes and dedicated delivery.
  Inspect Telegram independently before `--settle change2`. Settlement records
  reconciliation without repeating the operation.
- Use `--retire` for local cancellation or retirement, including after archive.
  Preserve the receipt. The creator must check for late creation, remove the
  child and revoke its credentials. Remove retired speakers from the roster.
  Verify the exact two-member audience before shared delivery resumes.
- A rejection before the creation write leaves no reservation. Correct the
  plan and preview again. After an uncertain API write inspect the private
  `creation` receipt in `homecore/telegram/.data/receipts/managed.sqlite`
  against Telegram. Preserve the original settings and IDs. Never repeat
  a write to discover its outcome.
  - For `creating` or `inviting`, independently confirm the child ID, creator,
    manager and exact three-member audience. For a new group replace only
    `chat` with its verified negative ID. Use `--reconcile 801` with the actual
    bot ID. Only a matching manager event can finish binding.
  - If the owner has verified no outstanding effects or completed removal
    and revocation, use `--reconcile retired` to close the local claim.
    This keeps the reservation and performs no provider action.
- A matching unresolved event can stop polling with the cursor unchanged.
  Restore the verified PM session and membership or reconcile the claim
  before restarting. Check the resulting identity. Never advance the cursor
  manually to skip an unresolved event.

## Optional API session setup

1. [Register your own Telegram application](https://core.telegram.org/api/obtaining_api_id).
   Keep its API ID and hash private. Enable management for your Home bot
   in BotFather and independently verify its numeric ID and username.
2. From the Home root, verify that Git ignores `homecore/telegram/.data/`.
   Reconcile any existing vault first. Setup creates a new session and never
   migrates an existing one. Install the optional client in the ignored cache.
   These commands use uv and the tested system Python 3.9. Core Home
   requires only the standard library.

   ```sh
   mkdir -p .cache
   export UV_CACHE_DIR="$PWD/.cache/mtproto-uv" TMPDIR="$PWD/.cache"
   uv venv --python /usr/bin/python3 .cache/telegram-owner
   uv pip install --python .cache/telegram-owner/bin/python -r homecore/telegram/telegram-owner-requirements.txt
   .cache/telegram-owner/bin/python -I -B homecore/telegram/provision_telegram.py setup
   ```

3. Type `AUTHORIZE` only when ready to open a Telegram user session. The
   prompts hide the API ID, hash, new vault passphrase and optional Telegram
   two-step password. Use a unique high-entropy passphrase of at least 16
   characters. Scan the temporary QR in Telegram under Devices. The script
   takes no phone number. Stop when it reports a saved session.

The session can act as your user account. Telethon uses an in-memory
StringSession. The CLI stores it with the application credentials in
`homecore/telegram/.data/telegram-owner.sealed` under this checkout.
Setup creates `.data/` with mode 0700 and the vault with mode 0600.
The source directories keep their existing permissions. AES-256-GCM
authenticates the data with a scrypt-derived key. Keep the passphrase separate. Encryption cannot protect an unlocked
process or a compromised Mac. Setup refuses to overwrite the vault. If setup
breaks after scanning, check Telegram Devices and revoke the incomplete
session before recovery. Revoke there also if the vault or passphrase is
lost. Deleting a file does not terminate a Telegram session.

Provider contracts include [managed bot creation](https://core.telegram.org/api/bots/managed-bots),
[createChat](https://core.telegram.org/method/messages.createChat),
[addChatUser](https://core.telegram.org/method/messages.addChatUser) and
[Telethon sessions](https://docs.telethon.dev/en/stable/concepts/sessions.html).
