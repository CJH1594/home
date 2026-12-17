"""One direct reply to one operation displayed in the personal chat."""
import json
from dataclasses import dataclass

from telegram.constants import MessageLimit


@dataclass
class Prompt:
    source: object
    key: object
    params: dict
    text: str
    choices: dict | None
    message_id: int | None = None
    attempted: bool = False
    submitted: bool = False

    def answer(self, text):
        if self.choices is not None:
            return self.choices.get(text.strip())
        questions = self.params["questions"]
        lines = text.splitlines()
        if len(lines) != len(questions):
            return
        answers = {}
        for question, line in zip(questions, lines):
            labels = [opt["label"] for opt in question.get("options") or []]
            if not line.strip() or (labels and line not in labels and not question.get("isOther")):
                return
            answers[question["id"]] = {"answers": [line]}
        if len(answers) == len(questions):
            return {"answers": answers}


def question_text(questions):
    if not questions or any(q.get("isSecret") for q in questions):
        return "Review this question in the terminal.", {}
    lines = ["Reply directly with one answer per line. Use the exact option label."]
    for q in questions:
        lines.extend([q["header"], q["question"]])
        for opt in q.get("options") or []:
            lines.append(f"- {opt['label']} — {opt['description']}")
        if q.get("isOther") or not q.get("options"):
            lines.append("You may use free text.")
    return "\n".join(lines), None


def operation(method, params, changes):
    if method == "item/tool/requestUserInput":
        return question_text(params["questions"])
    details = {key: params[key] for key in (
        "kind", "command", "cwd", "environmentId", "networkApprovalContext",
        "additionalPermissions", "reason", "permissions", "grantRoot") if params.get(key) is not None}
    if method == "item/permissions/requestApproval":
        text = "Permissions for this turn only\n" + json.dumps(details, indent=2, ensure_ascii=False)
        return text + "\nReply directly with accept / decline", {
            "accept": dict(permissions=params["permissions"], scope="turn"),
            "decline": dict(permissions={}, scope="turn")}
    allowed = params.get("availableDecisions")
    choices = {key: dict(decision=key) for key in ("accept", "decline", "cancel")
               if allowed is None or key in allowed}
    if method == "item/fileChange/requestApproval":
        title = "File approval"
        details["changes"] = changes.get(params["itemId"])
        reviewable = details["changes"] and not params.get("grantRoot")
    else:
        title = "Command approval"
        reviewable = params.get("command") and params.get("kind", "command") == "command"
    if not reviewable:
        choices.pop("accept", None)
    text = title + "\n" + json.dumps(details, indent=2, ensure_ascii=False)
    if "cancel" in choices:
        text += "\nThe cancel option interrupts this turn."
    return text + "\nReply directly for this operation only with " + " / ".join(choices), choices


class Requests:
    def __init__(self, chat):
        self.chat = chat
        self.session = chat.session
        self.session.on_disconnect = self.disconnect
        self.pending = {}
        self.changes = {}

    @property
    def blocking(self):
        return any(prompt.params.get("isBlocking", True) for prompt in self.pending.values())

    def event(self, packet):
        params = packet["params"]
        method = packet["method"]
        if method == "serverRequest/resolved":
            self.close(params["requestId"])
        elif method in ("turn/completed", "turn/started"):
            if method == "turn/started" or self.session.current is None:
                self.changes.clear()
            for key, prompt in list(self.pending.items()):
                if prompt.params["turnId"] != self.session.current:
                    self.close(key)
        elif method in ("item/started", "item/completed") and params["turnId"] == self.session.current:
            item = params["item"]
            if item["type"] == "fileChange":
                if method == "item/started":
                    self.changes[item["id"]] = item["changes"]
                else:
                    self.changes.pop(item["id"], None)
        elif method in ("item/commandExecution/requestApproval", "item/tool/requestUserInput",
                        "item/permissions/requestApproval", "item/fileChange/requestApproval"):
            if params["turnId"] != self.session.current:
                return
            key = packet["id"]
            prompt = Prompt(self.session.socket, key, params, *operation(method, params, self.changes))
            self.pending[key] = prompt
            self.chat.app.create_task(self.show(prompt))

    def show_pending(self, *, contacted=False):
        for prompt in self.pending.values():
            self.chat.app.create_task(self.show(prompt, contacted=contacted))

    def disconnect(self):
        self.changes.clear()
        for key in list(self.pending):
            self.close(key)

    def close(self, key):
        prompt = self.pending.pop(key, None)
        if prompt and prompt.message_id:
            self.chat.app.create_task(self.retire(prompt))

    async def retire(self, prompt):
        await self.chat.app.bot.edit_message_text("Request closed.", self.chat.owner_id, prompt.message_id)

    async def contact(self, update, context):
        self.show_pending(contacted=True)

    def current(self, prompt):
        return (self.pending.get(prompt.key) is prompt and self.session.ready.is_set()
                and self.session.socket is prompt.source and self.session.current == prompt.params["turnId"])

    async def show(self, prompt, contacted=False):
        if not contacted and not self.chat.telegram_active:
            return
        if prompt.attempted or not self.current(prompt):
            return
        if len(prompt.text) > MessageLimit.MAX_TEXT_LENGTH:
            prompt.text = "Review the full request in the terminal."
            prompt.choices = {}
        prompt.attempted = True
        sent = await self.chat.app.bot.send_message(self.chat.owner_id, prompt.text)
        prompt.message_id = sent.message_id
        if not self.current(prompt):
            await self.retire(prompt)

    async def reply(self, update, context):
        target = update.message.reply_to_message
        if not target.from_user or target.from_user.id != self.chat.app.bot.id:
            return
        for prompt in self.pending.values():
            if prompt.message_id == target.message_id and self.current(prompt):
                result = prompt.answer(update.message.text)
                if result and not prompt.submitted:
                    prompt.submitted = True
                    await self.session.respond(prompt.source, prompt.key, result)
                return
