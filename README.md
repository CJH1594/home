# Home 0.1

Home coordinates work across projects in Codex. Each project keeps its
decisions and results in Markdown and Git. Home curates reusable knowledge
in a separate private Wiki.

**Example.** You ask Home to speed up a monthly report. Home routes the
request to the project manager (PM), who agrees on a time target and scope
with you. Once you approve the work, the PM runs the benchmark or, with
your permission, delegates it to a specialist. The PM verifies the result
and records it in the project. Home reviews the evidence and adds the
lesson to the Wiki with a link to the source revision.

## Installation

Keep the public distribution separate from your private operational checkout
at `~/home` on macOS. Never upload operational data, private Wiki content or
real Telegram credentials to the public repository. Read [AGENTS.md](AGENTS.md)
and the [constitution](constitution/intent.md) before starting work.

If you already use Home, keep your current checkout. For a first install
on macOS, start with Git and the Codex CLI installed and an unused `~/home`.
This example reserves a private directory and removes the new clone’s
`origin` after a successful clone to prevent accidental pushes.

```sh
(
  umask 077
  if [ -e "$HOME/home" ] || [ -L "$HOME/home" ]; then
    echo "Path already exists: $HOME/home" >&2
    exit 1
  fi
  mkdir "$HOME/home" &&
    git clone https://github.com/CJH1594/home.git "$HOME/home" &&
    git -C "$HOME/home" remote remove origin
)
```

Install Matt Pocock’s official skills plugin once in Codex. Use the installed
skills directly without copying them into Home.

```sh
codex plugin marketplace add mattpocock/skills
codex plugin add mattpocock-skills@mattpocock
```

### Optional Herdr setup

Home Voice, PM bot registration and the group listener require Herdr.
The standalone DM client, offline tests and Wiki work without it. Install Herdr separately with Homebrew.

```sh
brew install herdr
```

Open a shell inside Herdr. Verify `HERDR_ENV=1` and read the CLI instructions.

```sh
test "$HERDR_ENV" = 1 && herdr --skill
```

If the check fails, reopen the shell inside Herdr. Follow
[Home’s pane rules](docs/agents/orchestration.md) for project sessions.

## Check this checkout

Use Git, Python 3.9 or later and Ruby with its standard YAML, Date and JSON
libraries. Run the offline checks with synthetic records and fake transports.
No credentials or running services are required.

```sh
cd ~/home
git --version
python3 --version
ruby --disable-gems -ryaml -rdate -rjson -e 'puts RUBY_VERSION'
mkdir -p .cache
TMPDIR="$PWD/.cache" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
  python3 -B -m unittest discover -s tests
```

Optional Telegram API tests may skip. If the [owner environment](docs/telegram-provisioning.md#optional-api-session-setup)
already exists, substitute `.cache/telegram-owner/bin/python` for `python3`
in the test command to include them.

### Telegram lint

For staged Telegram changes, the pre-commit hook automatically runs
`python3 -B tools/lint_telegram.py --staged`. The checks must pass before
commit. Unrelated commits require no Telegram checks.

To install the local pre-commit hook, check `git config --get core.hooksPath`
and look for an existing pre-commit hook. If neither exists, run
`git config --local core.hooksPath .githooks`. Otherwise, keep the existing
setup and include the staged check in its pre-commit hook.

To check the working tree manually, run `python3 -B tools/lint_telegram.py`
from the repository root. This step is optional.

## Work on a project

Find or register the project in the [registry](docs/operations.md#maintain-the-registry). Keep commitments,
decisions and results in the project’s Markdown and Git history. Follow
[project recovery](docs/agents/project-recovery.md) before dispatch and
[ADR-0003](docs/adr/0003-delegated-orchestration.md) for delegation and review.
Use the [local tracker](docs/agents/issue-tracker.md) for new specs and tickets.
Each project owns its [files and releases](docs/operations.md#project-files).

For work that needs planning, use `grilling` to clarify the goal, `to-spec`
to capture the agreed approach and `to-tickets` to split it into reviewable
tasks. Skip steps already covered by the project record.

Use `research` for open questions, `domain-modeling` to agree on terms,
`tdd` for behavior changes, `code-review` to review the result and
`writing-for-agents` for instructions. Use `implement-spec` only when
the owner explicitly authorizes batch delegation.

## Private Markdown Wiki

Home curates a separate, owner-only Git repository. For a new Wiki, verify
that `~/wiki` is unused and Git has a commit identity. From `~/home`, run
the following commands to create the repository, commit its initial files
and check the result.

```sh
python3 -B -m homecore.wiki init "$HOME/wiki"
python3 -B -m homecore.wiki check "$HOME/wiki"
```

For an existing Wiki, follow the [Wiki guide](docs/agents/wiki.md) for
upgrades, submissions and curation.

## Optional Telegram

Use the [personal DM client](homecore/telegram_dm_client/README.md) to
connect one dedicated bot to one Codex session. It supports steering,
queued follow-ups, model selection, progress, attachments and an opt-in
Home Voice preview. Run its [offline tests](homecore/telegram_dm_client/README.md#one-personal-chat)
separately from the legacy Telegram suite. Use only one listener per bot.

For the legacy group listener, after [Herdr setup](#optional-herdr-setup), verify Codex sessions, private bindings and
Keychain credentials. An authorized operator must [verify enrollment](docs/telegram-project-rooms.md#operator-transition)
before starting the [single listener](docs/operations.md#telegram-chat).
[Dedicated bots](docs/telegram-provisioning.md) are optional.

## Dots

[Standing instructions](docs/dots-instructions.md) govern native ChatGPT
access and optional Codex delegation. Home runs no Dots integration.
Git ignores `dots_inbox/`. Instructions alone provide no technical confinement.

See [Dots and Mac file access](docs/dots-permissions-research.md) for an
English case study on file permissions and the limits of instructions.

## Inspiration

Home draws on Matt Pocock’s home repo approach and
[skills](https://github.com/mattpocock/skills), Andrej Karpathy’s
[LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
and Google’s [Open Knowledge Format](https://github.com/GoogleCloudPlatform/open-knowledge-format).
