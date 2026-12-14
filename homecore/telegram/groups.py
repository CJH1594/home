"""Project conversations on the trusted Home poller."""

def _from_bot(message, bot_id):
    sender = message.get("from") if isinstance(message, dict) else None
    return (isinstance(sender, dict) and sender.get("is_bot") is True
            and type(sender.get("id")) is int and sender["id"] == bot_id)


def group_text(message, username, bot_id, *, room=False):
    """Select the addressed body. Leave private commands on the DM route."""
    text = message.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 4096:
        return None
    reply = message.get("reply_to_message")
    if reply is not None and not _from_bot(reply, bot_id):
        return None
    if not text.startswith(("/", "@")):
        return text
    parts = text.split(maxsplit=1)
    command, addressed, target = parts[0].partition("@")
    if addressed and target.casefold() != username.casefold():
        if room and not command and target and "@" not in target:
            return text
        return None
    body = parts[1].strip() if len(parts) == 2 else ""
    if room and command == "/team" and not body:
        return command
    if room and command in ("", "/ask", "/chat") and body.startswith("@"):
        return body
    if command in ("/project", "/stop", "/status") and not body:
        return command
    if command == "/steer" and body:
        return "/steer " + body
    if command in ("", "/ask", "/chat") and body and not body.startswith(("/", "@")):
        return body
    return None


class PrivateGroup:
    """Require the owner, manager and only the selected child when distinct."""

    def __init__(self, manager, *, owner_id, chat_id, sender=None, child=None):
        if (type(chat_id) is not int or chat_id >= 0 or type(owner_id) is not int
                or owner_id <= 0 or owner_id == int(manager.bot_id)):
            raise ValueError("Invalid private group binding")
        self.chat_id = chat_id
        self.owner = owner_id
        self.bot = int(manager.bot_id)
        sender = manager if sender is None else sender
        self.speaker = int(sender.bot_id)
        if self.speaker <= 0 or self.speaker == owner_id:
            raise ValueError("Invalid group speaker")
        self.child = int(child.bot_id) if child else self.speaker
        if self.child == owner_id or self.speaker not in (self.bot, self.child):
            raise ValueError("Unverified group speaker")
        self._post = sender._api._post

    def matches(self, chat):
        return (isinstance(chat, dict) and type(chat.get("id")) is int
                and chat["id"] == self.chat_id and chat.get("type") in ("group", "supergroup")
                and not {"username", "active_usernames", "linked_chat_id"}.intersection(chat))

    def verify(self):
        target = dict(chat_id=self.chat_id)
        chat = self._post("getChat", target)
        if not self.matches(chat):
            raise PermissionError("Unverified private group")
        members = (self.owner, self.bot)
        if self.child != self.bot:
            members += (self.child,)
        for user in members:
            row = self._post("getChatMember", dict(target, user_id=user))
            account = row.get("user") if isinstance(row, dict) else None
            if (not isinstance(account, dict) or type(account.get("id")) is not int
                    or account["id"] != user or account.get("is_bot") is not (user != self.owner)
                    or row.get("status") not in ("creator", "administrator", "member")):
                raise PermissionError("Group membership changed")
        count = self._post("getChatMemberCount", target)
        if type(count) is not int or count != len(members):
            raise PermissionError("Unexpected group audience")
        return chat["type"]

    def send(self, text, *, guard=None):
        from homecore.telegram.transport import TelegramError

        kind = self.verify()
        if guard is not None and guard() is False:
            raise PermissionError("Group delivery no longer authorized")
        receipt = self._post("sendMessage", dict(chat_id=self.chat_id, text=text,
                             protect_content=True, link_preview_options={"is_disabled": True}))
        if not (isinstance(receipt, dict) and self.matches(receipt.get("chat"))
                and ("from" not in receipt or _from_bot(receipt, self.speaker))
                and receipt["chat"]["type"] == kind and receipt.get("text") == text
                and type(receipt.get("message_id")) is int and receipt["message_id"] > 0):
            raise TelegramError("Unconfirmed private group delivery")
        return receipt["message_id"]
