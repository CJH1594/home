"""In-memory Bot API transport for python-telegram-bot, including getUpdates."""
import asyncio
import json

from telegram.error import TimedOut
from telegram.ext import ExtBot
from telegram.request import BaseRequest


class Phone(BaseRequest):
    read_timeout = 1

    def __init__(self, bot_id=42, owner=7):
        self.me = dict(id=bot_id, is_bot=True, first_name="Test", username=f"bot{bot_id}")
        self.chat = dict(id=owner, type="private", first_name="Owner")
        self.bot = ExtBot(f"{bot_id}:fixture", request=self, get_updates_request=self)
        self.updates = asyncio.Queue()
        self.polling = asyncio.Event()
        self.attempts = asyncio.Queue()
        self.answers = asyncio.Queue()
        self.send_errors = {}
        self.timeout_once = False
        self.actions = []
        self.reactions = asyncio.Queue()
        self.webhook = ""
        self.rich_attempt = asyncio.Event()
        self.edits = asyncio.Queue()
        self.progress = asyncio.Queue()
        self.silent = asyncio.Queue()
        self.deleted = asyncio.Queue()
        self.sent = {}
        self.hold_prompt = None
        self.serial = 0
        self.rich = []
        self.rich_error = None
        self.files = {}
        self.uploads = asyncio.Queue()
        self.menu = {}
        self.buttons = {}
        self.popups = []

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    def send(self, text, *, sender=7, kind="message", chat=None, **extra):
        self.serial += 1
        user = dict(id=sender, first_name="User", is_bot=False)
        message = dict(message_id=self.serial, text=text, date=100, chat=chat or self.chat,
                       **{"from": user}, **extra)
        self.updates.put_nowait({"update_id": self.serial, kind: message})

    def click(self, label, *, sender=7, chat=None, message_id=None):
        self.serial += 1
        user = dict(id=sender, first_name="User", is_bot=False)
        message = dict(message_id=message_id or self.button_message, text="Menu", date=100,
                       chat=chat or self.chat, **{"from": self.me})
        query = dict(id=str(self.serial), chat_instance="chat", data=self.buttons[label],
                     message=message, **{"from": user})
        self.updates.put_nowait(dict(update_id=self.serial, callback_query=query))

    async def do_request(self, url, method, request_data=None, **timeouts):
        api = url.rsplit("/", 1)[1]
        params = request_data.parameters if request_data else {}
        if params.get("reply_markup"):
            self.buttons = {b["text"]: b["callback_data"] for row in params["reply_markup"]["inline_keyboard"]
                            for b in row}
            self.button_message = params.get("message_id", 99 + len(self.sent))
        if api == "answerCallbackQuery":
            self.popups.append(params.get("text", ""))
            result = True
        elif api == "getMe":
            result = self.me
        elif api == "getWebhookInfo":
            result = dict(url=self.webhook, has_custom_certificate=False, pending_update_count=0)
        elif api == "deleteWebhook":
            result = True
        elif api == "getMyCommands":
            result = self.menu.get("commands", [])
        elif api == "setMyCommands":
            self.menu = params
            result = True
        elif api == "getUpdates":
            self.allowed = params.get("allowed_updates")
            self.polling.set()
            result = [await self.updates.get()] if params.get("timeout") else []
        elif api == "sendChatAction":
            self.actions.append((params["chat_id"], params["action"]))
            result = True
        elif api == "setMessageReaction":
            emojis = [entry["emoji"] for entry in params["reaction"]]
            self.reactions.put_nowait((params["chat_id"], params["message_id"], emojis))
            result = True
        elif api == "getFile":
            key = params["file_id"]
            result = dict(file_id=key, file_unique_id=key, file_path="files/" + key,
                          file_size=len(self.files[key]))
        elif method == "GET" and api in self.files:
            return 200, self.files[api]
        elif api in ("sendDocument", "sendPhoto"):
            self.uploads.put_nowait((api, params["chat_id"], request_data.multipart_data))
            result = {"date": 100, "message_id": 102, "chat": self.chat}
        elif api == "sendRichMessage":
            self.rich.append(params)
            self.rich_attempt.set()
            if self.rich_error == "timeout":
                raise TimedOut()
            if self.rich_error:
                return 400, b'{"ok":false,"error_code":400,"description":"Bad Request: cannot parse"}'
            self.answers.put_nowait((params["chat_id"], params["rich_message"]["markdown"]))
            result = {"date": 100, "message_id": 101, "chat": self.chat}
        elif api == "deleteMessage":
            self.deleted.put_nowait((params["chat_id"], params["message_id"]))
            result = True
        elif api == "sendMessage" and params.get("disable_notification"):
            self.silent.put_nowait(params)
            key = 99 + len(self.sent)
            self.sent[key] = params["text"]
            self.progress.put_nowait((key, params["text"]))
            if self.hold_prompt:
                await self.hold_prompt.wait()
            if self.timeout_once:
                self.timeout_once = False
                raise TimedOut()
            result = {"date": 100, "message_id": key, "chat": self.chat, "text": params["text"]}
        elif api == "sendMessage":
            self.attempts.put_nowait(params["text"])
            if self.timeout_once:
                self.timeout_once = False
                raise TimedOut()
            if code := self.send_errors.get(params["text"]):
                return code, json.dumps({"ok": False, "error_code": code}).encode()
            if self.hold_prompt:
                await self.hold_prompt.wait()
            self.answers.put_nowait((params["chat_id"], params["text"]))
            key = 99 + len(self.sent)
            self.sent[key] = params["text"]
            result = {"date": 100, "message_id": key, "chat": self.chat, "text": params["text"]}
        elif api == "editMessageText":
            self.edits.put_nowait((params["message_id"], params["text"]))
            result = {"date": 100, "message_id": params["message_id"], "chat": self.chat, "text": params["text"]}
        else:
            raise AssertionError(api)
        return 200, json.dumps({"ok": True, "result": result}).encode()
