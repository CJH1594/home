import asyncio, contextlib, telegram
from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler, filters
from . import commands, feedback, media, requests
class Chat:
    def __init__(self, app, owner_id, session, *, progress_header=True, output_root=None, voice=None):
        self.app, self.owner_id, self.session = app, owner_id, session
        self.voice, self.header, self.output_root = voice, progress_header, output_root
        self.requests, self.turn, self.progress = requests.Requests(self), None, None
        self.lock, self.queued, self.checks = asyncio.Lock(), set(), {}
        session.on_event, session.on_ready = self.event, self.synchronized
        session.on_queued_start = lambda key, turn: app.create_task(self.output(turn, queued=key))
        session.on_complete = lambda *args: app.create_task(self.output(*args))
        private = filters.UpdateType.MESSAGE & filters.ChatType.PRIVATE & filters.User(owner_id) & filters.Chat(owner_id)
        contact = private & filters.TEXT & ~filters.REPLY & ~filters.Regex(r"(?i)^/voice(?:@\w+)?(?:\s|$)")
        app.add_handler(MessageHandler(contact, self.requests.contact), group=-1)
        app.add_handler(MessageHandler(private & filters.TEXT & filters.REPLY, self.requests.reply))
        picker = commands.ModelPicker(session, owner_id).select
        app.add_handler(CallbackQueryHandler(picker, pattern="^model:"))
        app.add_handler(CommandHandler("model", picker, private))
        app.add_handler(CommandHandler([*commands.SKILLS, *commands.CONTROLS, "voice"], self.input, private))
        ordinary = (filters.TEXT & ~filters.COMMAND) | filters.PHOTO | filters.Document.ALL
        app.add_handler(MessageHandler(private & ordinary, self.input))
    @property
    def telegram_active(self): return self.turn is not None and self.turn == self.session.current
    def synchronized(self):
        self.requests.show_pending()
        if self.progress and not self.telegram_active: self.app.create_task(self.progress.close())
    def event(self, packet):
        self.requests.event(packet)
        method, params = packet["method"], packet["params"]
        if self.voice and self.voice.phone: self.voice.phone.event(method, params)
        match method, params:
            case "item/completed", {"turnId": turn, "item": {"type": "agentMessage", "phase": "commentary", "text": text}}:
                if turn == self.session.current and text: self.app.create_task(self.output(turn, text=text))
    async def input(self, update, context):
        msg, text, session, inbox = update.message, update.message.text, self.session, self.app.update_queue
        token = text.split(maxsplit=1)[0] if text and filters.COMMAND.check_update(update) else ""
        cmd = token[1:].partition("@")[0].lower()
        ready = inbox.available and session.ready.is_set()
        if cmd == "voice":
            if ready and self.voice and (url := self.voice.issue(self)): return await self.voice.link.publish(msg, url)
            return await msg.reply_text("Voice unavailable.")
        if not ready: return await msg.reply_text("Session unavailable.") if cmd in commands.CONTROLS else None
        if cmd == "status": return await msg.reply_text("Active." if session.current else "Idle.")
        if cmd in commands.SKILLS: text = "$" + commands.SKILLS[cmd] + text[len(token):]
        if cmd in ("queue", "steer"):
            text = text[len(token)+1:]
            if not text.strip(): return await msg.reply_text(f"Usage: /{cmd} text")
        if cmd in ("stop", "steer") and not inbox.target: return await msg.reply_text("No active turn.")
        try:
            if text is None: text = await media.receive(msg)
            if cmd == "stop": return await session.stop(inbox.target)
            async with self.lock:
                if not session.ready.is_set(): return
                if cmd == "queue": return self.queued.add(await session.queue(text))
                self.accept(await session.send(text, inbox.target if cmd == "steer" else None))
        except RuntimeError:
            if cmd in commands.CONTROLS: await msg.reply_text("Command rejected.")
        except (OSError, telegram.error.TelegramError, ValueError):
            if cmd in commands.CONTROLS: await msg.reply_text("Command outcome unknown. Check the terminal.")
    def accept(self, turn, before_call=None):
        if self.turn != turn:
            if self.progress: self.app.create_task(self.progress.close())
            self.turn, self.progress = turn, feedback.Progress(self.app, self.owner_id, header=self.header)
            for key, prompt in self.requests.pending.items():
                if not before_call or before_call.get(key) is not prompt: self.app.create_task(self.requests.show(prompt))
    async def show_typing(self, sleep):
        while True:
            await sleep(2)
            if self.session.ready.is_set() and self.telegram_active and not self.session.waiting and not self.requests.blocking:
                self.progress.update()
                with contextlib.suppress(telegram.error.TelegramError): await self.app.bot.send_chat_action(self.owner_id, "typing")
    async def output(self, turn, status=None, text=None, *, queued=None, before_call=None):
        async with self.lock:
            if before_call is not None or queued is not None:
                if before_call is not None or queued in self.queued: self.accept(turn, before_call)
                return self.queued.discard(queued)
            if status is None:
                if turn == self.turn and self.session.ready.is_set() and self.telegram_active: self.progress.update(text)
                return
            check, progress = self.checks.pop(turn, None), None
            if turn == self.turn: progress, self.progress, self.turn = self.progress, None, None
        if progress: await progress.close()
        elif not check or not await check: return
        if status == "completed" and text:
            bot, owner, ready = self.app.bot, self.owner_id, self.session.ready.is_set
            if await media.deliver(bot, owner, text, ready) and self.output_root:
                await media.deliver_outputs(bot, owner, text, self.output_root, ready)
