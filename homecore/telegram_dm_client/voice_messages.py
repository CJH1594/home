import asyncio, telegram as tg
class CallMessages:
    message, session, retired, connected = None, None, False, False
    def __init__(self, chat, bound):
        self.chat, self.bound, self.seen, self.delivery = chat, bound, set(), asyncio.Lock()
    async def publish(self, msg, url):
        sent = await msg.reply_text(url, disable_web_page_preview=True)
        if sent.chat_id == self.chat.owner_id: self.message = sent
        if self.retired: self.retire()
    def retire(self):
        self.timer.cancel()
        self.retired, message, self.message = True, self.message, None
        if message: self.chat.app.create_task(message.delete())
    def join(self):
        self.connected = True
        chat, ws = self.chat, self.chat.voice.active
        if ws and ws.close_code is None and not self.retired and self.bound() and chat.session.current:
            chat.app.create_task(chat.output(chat.session.current, before_call=chat.requests.pending.copy()))
    def event(self, method, params):
        if method == "turn/started" and self.connected: return self.join()
        chat, pending, item = self.chat, self.chat.voice.handoffs, params.get("item", {})
        kind, session, turn = item.get("type"), item.get("realtimeSessionId"), chat.session.current
        handoff = method == "thread/realtime/itemAdded" and kind == "handoff_request" and item.get("handoff_id")
        if handoff:
            if not (self.connected and self.session and session in (None, self.session) and self.bound()): return
            pending.add((self.session, handoff))
        user = kind == "userMessage" and params.get("turnId") == turn and method in ("item/started", "item/completed")
        if pending and turn and (handoff or user):
            chat.checks[turn] = chat.app.create_task(self.lookup(turn, pending.copy(), chat.checks.get(turn)))
        if method != "thread/realtime/item/completed" or not session: return
        if kind == "realtimeSessionStarted" and not self.retired:
            self.session = session if self.session in (None, session) else None
            if self.session: return
        elif session != self.session: return
        elif kind == "transcriptSegment" and self.connected:
            key, role, text = item.get("id"), item.get("role"), item.get("text")
            if not key or key in self.seen or role not in ("user","assistant") or not isinstance(text,str) or not text.strip(): return
            self.seen.add(key)
            return self.chat.app.create_task(self.send(text, role == "user"))
        elif kind != "realtimeSessionClosed": return
        self.session = None
        self.retire()
    async def lookup(self, turn, pending, previous):
        chat, matched = self.chat, previous and await previous
        for session in {key for key, _ in pending & chat.voice.handoffs}:
            cursor = None
            while self.bound():
                try: page = await chat.session.call("thread/realtime/list", sessionId=session, cursor=cursor)
                except (OSError, RuntimeError): break
                for entry in page["data"]:
                    item = entry.get("item") or {}
                    key = item.get("realtimeSessionId"), item.get("handoffId")
                    if (item.get("type") == "turnInputAccepted" and item.get("turnId") == turn
                            and item.get("mode") in ("start", "steer")
                            and key[0] == session and key in pending and self.bound()):
                        chat.voice.handoffs.discard(key)
                        async with chat.lock:
                            if chat.session.current == turn: chat.accept(turn)
                        matched = True
                if not (cursor := page.get("nextCursor")): break
        return matched
    async def send(self, text, quoted):
        async with self.delivery:
            size = tg.constants.MessageLimit.MAX_TEXT_LENGTH
            for offset in range(0, len(text), size):
                if not self.bound(): return
                part = text[offset:offset+size]
                entities = [tg.MessageEntity(tg.MessageEntity.BLOCKQUOTE, 0, len(part.encode("utf-16-le"))//2)] if quoted else None
                await self.chat.app.bot.send_message(self.chat.owner_id, part, entities=entities,
                                                     disable_notification=True, disable_web_page_preview=True)
