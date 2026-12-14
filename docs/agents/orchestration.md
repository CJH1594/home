# Home project panes

Before dispatch, verify the current revision and permissions in
[project Markdown and Git](project-recovery.md). Delegate only with explicit
authority under [ADR-0003](../adr/0003-delegated-orchestration.md).

1. **Identify the session.** Match `Home/<project_id>` and the working directory
   to the [active registry entry](../operations.md#maintain-the-registry).
   Require one pane per tab and unique, exact labels `PM: <pm_id>` and
   `Specialist: <agent_id>`. Verify the terminal, foreground process and
   session against the expected agent. Stop on any unnamed, unknown or
   ambiguous pane.
2. **Check the assignment.** Before creating or reusing a specialist pane,
   confirm the PM recorded the active specialist and current assignment.
   Reuse a compatible authorized idle session. If a pane is missing, create
   a separate tab, verify its directory and label, then recheck the layout.
   When a Telegram speaker’s session or assignment changes, have the operator
   [verify or withdraw bindings](../telegram-project-rooms.md#operator-transition).
   Keep private session pins out of Git.
3. **Dispatch and review.** Recheck that the target is idle. Send only authorized
   context, including the assignment ID, scope, limits, success criteria,
   result location and delegation rights. Inspect progress before retrying.
   Match the reply to the assignment and verify each criterion against the work.
4. **Retire.** Record results, evidence and open issues in the project. With
   retirement authority, close only a dedicated pane you created for this
   assignment. Recheck identity, ownership, processes and inactivity first.
   Leave reused panes open. If work could be lost, leave the pane open and
   report why.
