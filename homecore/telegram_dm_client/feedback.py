"""Transient progress for admitted turns."""
import asyncio
from contextlib import suppress

from telegram.error import TelegramError


class Progress:
    """One silent message per admitted turn, independent of request prompts."""

    def __init__(self, app, owner, *, header=True):
        self.app = app
        self.owner = owner
        self.prefix = "🔵 작업 중\n" if header else ""
        self.message = None
        self.attempted = False
        self.latest = ""
        self.closed = False
        self.lock = asyncio.Lock()

    def update(self, text=""):
        if self.closed or (not text and self.latest):
            return
        body = (self.prefix + text.strip()).rstrip()[:4096]
        if not body or self.latest == body:
            return
        self.latest = body
        self.app.create_task(self.publish(body))

    async def publish(self, body):
        async with self.lock:
            if self.closed or body != self.latest:
                return
            with suppress(TelegramError):
                if self.message is not None:
                    await self.app.bot.edit_message_text(
                        body, self.owner, self.message, disable_web_page_preview=True)
                elif not self.attempted:
                    # An uncertain post must never create a second status message.
                    self.attempted = True
                    posted = await self.app.bot.send_message(
                        self.owner, body, disable_notification=True, disable_web_page_preview=True)
                    self.message = posted.message_id

    async def close(self):
        self.closed = True
        async with self.lock:
            if self.message is not None:
                key, self.message = self.message, None
                with suppress(TelegramError):
                    await self.app.bot.delete_message(self.owner, key)
