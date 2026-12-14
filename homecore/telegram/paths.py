"""Private Telegram paths relative to the trusted Home checkout."""

from pathlib import Path
import re


STATE = Path("homecore/telegram/.data")
BINDINGS = STATE / "bindings.json"
VAULT = "telegram-owner.sealed"
RECEIPTS = STATE / "receipts"
OFFSETS = STATE / "offsets"
LEGACY_CACHES = (Path("work/ops/.cache"), Path(".cache"))


def offset_name(bot_id):
    if not re.fullmatch("[1-9][0-9]*", str(bot_id)):
        raise ValueError("Invalid Telegram bot ID")
    return f"telegram-{bot_id}.offset"
