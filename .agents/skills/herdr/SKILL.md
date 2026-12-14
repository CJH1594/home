---
name: herdr
description: Use when a native Codex lead needs to locate a project PM, reuse or start a specialist pane, send work, verify results or retire an owned Herdr session.
---

# Herdr project panes

Match the [active registry entry](../../../docs/operations.md#maintain-the-registry) to the project directory. Verify scope, revision and permissions in [project Markdown and Git](../../../docs/agents/project-recovery.md). Work directly when practical. Delegate only with explicit authority under [ADR-0003](../../../docs/adr/0003-delegated-orchestration.md). Role descriptions and pane names grant no authority. Only the owner confirms changes to approved terms.

1. **Locate.** Match `herdr workspace list`, `herdr pane list --workspace <id>` and `herdr agent list` to the project. Check `herdr agent get <target>` and `herdr pane process-info --pane <id>` against the expected PM or specialist, working directory and session. Stop on ambiguous identity.
2. **Choose.** Reuse an authorized idle session for compatible work. If a separate specialist is warranted and permitted, choose the matching workspace procedure.

   - **Project `Home/<project_id>`.** Verify one pane per tab, the recorded project directory and unique, exact labels `PM: <pm_id>` and `Specialist: <agent_id>`. Stop on unnamed or unrecognized panes. Confirm the PM has recorded the active specialist and current assignment first. If its pane is absent, run `herdr tab create --workspace <id> --cwd "<project-path>" --no-focus`. Use `herdr pane get <new-id>` to verify the workspace, new tab, pane and directory before `herdr pane rename <new-id> "Specialist: <agent_id>"`. Recheck the full layout.
   - **Standalone scratch only.** Use `herdr pane split --pane <scratch-pane> --cwd "<scratch-path>" --no-focus`.

   Verify the new shell and directory, then run `herdr agent start <unique-name> --kind codex --pane <new-id>`. Keep the configured sandbox and approval settings. Record the assignment in project Markdown. Keep private session pins out of Git. For Telegram speakers, have the authorized operator [verify or withdraw bindings](../../../docs/telegram-project-rooms.md#operator-transition) when sessions or assignments change.
3. **Send.** Recheck the target is idle. Use `herdr agent prompt <target> "<brief>" --wait --timeout 120000`. Include the assignment ID, scope, limits, success criteria, result location and any explicit delegation rights. Share only authorized context.
4. **Verify.** Read `herdr agent read <target> --lines 60`. Match the reply to the assignment and check the actual results against each criterion. Idle alone proves nothing. On timeout, inspect before retrying. If still working, use `herdr agent wait <target> --timeout 120000`. Escalate approval requests to the owner.
5. **Retire.** Preserve results, evidence and unresolved issues in the project record. Leave reused panes open. Only when retirement is authorized, recheck session identity, ownership, processes and inactivity. Close only the dedicated pane you created for this assignment with `herdr pane close <new-id>`. If any work could be lost, leave it open and report why.
