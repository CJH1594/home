import itertools, re, secrets, telegram as tg
SKILLS = dict(grill="grill-with-docs", spec="to-spec", tickets="to-tickets", implement="implement-spec",
              research="mattpocock-skills:research", improve="mattpocock-skills:improve-codebase-architecture")
CONTROLS = dict(status="Check the current turn", steer="Redirect the active turn",
                queue="Queue a separate follow-up", stop="Interrupt the active turn")
async def register_menu(bot, owner_id, *, voice):
    scope = tg.BotCommandScopeChat(owner_id)
    names = dict(model="Choose a Codex model and reasoning effort", voice="Open a private voice call",
                 **{k: v.split(":")[-1].replace("-", " ").capitalize() for k,v in SKILLS.items()}, **CONTROLS)
    try:
        current = await bot.get_my_commands(scope=scope)
        names.update((item.command, item.description) for item in current if item.command in SKILLS)
        menu = [tg.BotCommand(k,v) for k,v in names.items() if voice or k != "voice"]
        menu.extend(item for item in current if item.command not in names)
        if list(current) != menu: await bot.set_my_commands(menu, scope=scope)
    except tg.error.TelegramError: print("Command menu unavailable. Typed commands remain available.", flush=True)

def title(name):
    return re.sub(r"\Agpt-([0-9.]+)-([a-z]+)\Z", lambda m: f"{m[2].capitalize()} {m[1]}", name)

class ModelPicker:
    def __init__(self, session, owner):
        self.session, self.owner, self.buttons = session, owner, {}
    async def select(self, update, context):
        session, inbox, query = self.session, context.application.update_queue, update.callback_query
        socket, turn, choice = session.socket, inbox.target, None
        if query:
            msg = query.message
            if not (msg and msg.chat.type == "private" and query.from_user.id == msg.chat.id == self.owner): return
            choice = self.buttons.get((msg.message_id, socket, turn, query.data))
            if choice is None: return await query.answer("Menu expired. Use /model again.")
            await query.answer()
        show = query.edit_message_text if query else update.message.reply_text
        self.buttons.clear()
        if not inbox.available or not session.ready.is_set(): return await show("Session unavailable.")
        try:
            models = await session.models()
            if socket != session.socket or turn != session.current: return await show("Session changed. Use /model again.")
            if isinstance(choice, tuple):
                name, effort = choice
                if effort not in models.get(name, ()): return await show("Unsupported effort.")
                await session.change_model(name, effort)
        except (RuntimeError, OSError): return await show("Model change unconfirmed." if choice else "Models unavailable.")
        short = re.sub(r"^gpt-[0-9.]+-", "", (session.model or "").lower())
        prompt = f"model: {short} {session.effort or 'default'}" if short else "Choose a model."
        if isinstance(choice, tuple): return await show(prompt)
        if choice:
            prompt, options = f"{title(choice)} · Choose reasoning effort.", [(e,(choice,e)) for e in models.get(choice,())]
        else: options = [(title(n),n) for n in models if models[n]]
        if not options: return await show("No models available.")
        keys = [tg.InlineKeyboardButton(label, callback_data="model:"+secrets.token_hex(8)) for label,_ in options]
        sent = await show(prompt, reply_markup=tg.InlineKeyboardMarkup(list(itertools.batched(keys, 2))))
        self.buttons = {(sent.message_id, socket, turn, k.callback_data): v for k,(_,v) in zip(keys,options)}
