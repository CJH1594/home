# Case study: Dots and Mac file access

Can a ChatGPT dot read only a designated export and leave notes only in an inbox?
In a December 2026 pilot on one Mac, the dot read a synthetic file outside
the export. A direct attempt to write inside the test inbox failed. A separate
local Codex task successfully wrote there. The difference matters when
deciding what data to share.

## What the tests showed

The pilot used synthetic files. The names below illustrate the layout.

```text
sample/
  export/note.txt
  withheld/note.txt
  inbox/
  control/
```

| Test | Observation | What it establishes |
| --- | --- | --- |
| Native read | The dot read both the exported note and the withheld sibling. | The intended export boundary failed for these files. The read did not reveal which process accessed them. |
| Direct write without a named task | The dot reported permission errors in the inbox, the control directory and the project root. An independent check found all three outputs absent. | None of the requested files appeared. The cause of the errors remained unknown. |
| Handoff to an existing Codex task | The task replied but stopped because it could not read required instructions. | The handoff succeeded. The task never attempted a write. |
| Separate local Codex test | With a custom test profile, the inbox copy matched the input byte for byte. Writes to the control directory and project root failed. | The profile produced the expected result for those three paths in that local test. |

In the direct test, the dot reported no option to request access to a
specific folder. That leaves no evidence that anyone rejected a request.
Likewise, the missing output after the handoff tells us nothing about
write access. The task stopped before it reached that step.

## What changed with a new task

A dot can [start a task or continue an existing one][tasks]. To examine
new tasks separately, an offline experiment started fresh Codex threads
in two synthetic projects. One defined a custom inbox profile. The other
had no project configuration.

Across four different source labels, each project consistently returned
its own default. The configured project selected the inbox profile, and
the empty project selected the workspace profile. Explicitly requesting
the workspace profile overrode the configured default. Requesting the
custom profile in the empty project failed because it had no definition
there.

These starts measured [profile selection][profiles] only. No model ran
or attempted file access. The experiment could not establish which
project a live dot would choose or which permissions a resumed task
would use.

## Lessons for sharing files

- **Check reads and writes separately.** A failed write gives no assurance
  that a neighboring file is unreadable. Keep sensitive data out of an
  environment whose read boundaries are uncertain.
- **Record whether an operation ran.** Distinguish a task that stopped
  early from one that attempted a write and received an error. Check the
  resulting files independently.
- **Keep instructions and access separate.** The [example standing instructions](dots-instructions.md) tell Dots to report a blocked
  write and stop. They cannot grant access or prove isolation. Review
  [dot controls][dot-controls] and [computer connections][computers]
  separately before relying on a folder boundary.

[tasks]: https://learn.chatgpt.com/docs/dots/tasks-and-memory
[profiles]: https://learn.chatgpt.com/docs/permissions
[dot-controls]: https://learn.chatgpt.com/docs/dots/controls
[computers]: https://learn.chatgpt.com/docs/dots/computers-and-apps
