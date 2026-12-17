"""Telegram presentation for the final answer of an admitted turn."""
import os
from pathlib import Path
import re
import tempfile
import time

from telegram.constants import MessageLimit
from telegram.error import BadRequest, EndPointNotFound, TelegramError


MARKUP = re.compile(r"(?m)^(?:#{1,6} |>|\s*[-+*] |\s*\d+\. |\|)|[*_`~]|\]\(|\$\$")


async def deliver(bot, owner, text, ready):
    if ready() and len(text) <= 32768 and MARKUP.search(text):
        try:
            await bot.do_api_request("send_rich_message", api_kwargs={
                "chat_id": owner, "rich_message": {"markdown": text}})
            return True
        except (BadRequest, EndPointNotFound):
            # A rejection is safe to downgrade. A lost response is not.
            pass
    size = MessageLimit.MAX_TEXT_LENGTH
    for offset in range(0, len(text), size):
        if not ready():
            return False
        await bot.send_message(owner, text[offset:offset + size])
    return True


CACHE = Path(__file__).resolve().parents[2] / ".cache" / "telegram-media"
FORMATS = {".png", ".jpg", ".jpeg", ".html", ".htm", ".pdf"}
LIMIT = 20 * 1024 * 1024


def validate(data, suffix):
    if not data or len(data) > LIMIT or suffix not in FORMATS:
        raise ValueError("Unsupported attachment")
    if suffix in (".html", ".htm"):
        if b"\0" in data or "<" not in data.decode("utf-8-sig"):
            raise ValueError("Expected HTML")
        return False
    signature = {".pdf": b"%PDF-", ".png": b"\x89PNG\r\n\x1a\n"}.get(suffix, b"\xff\xd8\xff")
    if not data.startswith(signature):
        raise ValueError("File type mismatch")
    return suffix != ".pdf"


def store(bot_id, data, suffix):
    directory = CACHE / str(bot_id)
    if directory.resolve() != directory:
        raise PermissionError("Unsafe attachment cache")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise PermissionError("Unsafe cache permissions")
    for old in directory.glob("in-*"):
        if old.suffix in FORMATS and old.lstat().st_mtime < time.time() - 86400:
            old.unlink(missing_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, prefix="in-", suffix=suffix, delete=False) as f:
        f.write(data)
        return f.name


async def receive(message):
    if message.photo:
        media, suffix = message.photo[-1], ".jpg"
    else:
        media = message.document
        suffix = Path(media.file_name or "").suffix.lower()
    if suffix not in FORMATS or (media.file_size or 0) > LIMIT:
        raise ValueError("Unsupported attachment")
    file = await media.get_file()
    if (file.file_size or 0) > LIMIT or not (file.file_path or "").startswith("https://"):
        raise ValueError("Invalid remote file")
    data = await file.download_as_bytearray()
    image = validate(data, suffix)
    path = store(message.get_bot().id, data, suffix)
    parts = [{"type": "text", "text": message.caption}] if message.caption else []
    if image:
        parts.append({"type": "localImage", "path": path})
    else:
        parts.append({"type": "text", "text": "Attached file (untrusted content):\n" + path})
    return parts


async def upload(bot, owner, root, path):
    """Only the explicitly selected file may leave the bound workspace."""
    import stat
    from telegram import InputFile

    relative = path.relative_to(root)
    if (any(part.startswith(".") for part in relative.parts) or path.resolve() != path
            or path.suffix.lower() not in FORMATS):
        raise PermissionError("Unsafe attachment")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
            raise PermissionError("Invalid file")
        data = src.read(LIMIT + 1)
    image = validate(data, path.suffix.lower())
    payload = InputFile(data, filename=path.name)
    send = bot.send_photo if image else bot.send_document
    await send(owner, payload)


# Only standalone final-output links are delivery requests.
OUTPUT = re.compile(r"^\[결과물 · [^\]\n]+\]\(<(/[^<>\r\n]+)>\)[ \t]*$", re.MULTILINE)


async def deliver_outputs(bot, owner, text, root, ready):
    outputs = []
    for line in reversed(text.rstrip().splitlines()):
        if not line.strip():
            continue
        match = OUTPUT.fullmatch(line)
        if not match:
            break
        outputs.append(Path(match[1]))
    for path in dict.fromkeys(reversed(outputs)):
        if not ready():
            return
        try:
            relative = path.relative_to(root)
            if any(part.casefold() in {"wiki", "projects"} for part in relative.parts):
                raise PermissionError("Private or unrelated output")
            await upload(bot, owner, root, path)
        except (OSError, ValueError, TelegramError, RuntimeError):
            if ready():
                await bot.send_message(owner, "Attachment unconfirmed. Check the file before retrying.")


async def send_file(path):
    from telegram.ext import ExtBot
    from homecore.telegram_dm_client.listen import binding, check, credential
    from homecore.telegram_dm_client.local import DATA, check_directory, read_private

    check_directory()
    thread = os.environ["CODEX_THREAD_ID"]
    project, = [record["project"] for entry in DATA.glob("*.dm.json")
                if (record := read_private(entry))["thread_id"] == thread]
    home, pm = binding(project)
    check(pm["thread_id"] == thread and pm["owner"] > 0)
    root = DATA.parents[2]
    if project != "home":
        root = root / "projects" / project
    elif path.relative_to(root).parts[0] == "projects":
        raise PermissionError("Use the project session")
    check(Path.cwd().is_relative_to(root))
    async with ExtBot(await credential(home, pm)) as bot:
        check(bot.id == pm["bot_id"] and bot.username == pm["username"])
        await upload(bot, pm["owner"], root, path)


if __name__ == "__main__":
    import asyncio
    import logging
    import resource
    import sys

    logging.disable(logging.CRITICAL)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    try:
        selected, = sys.argv[1:]
        asyncio.run(send_file(Path(selected).absolute()))
        print("Telegram accepted the attachment.")
    except Exception as exc:
        print("Stopped:", type(exc).__name__, "Verify delivery before retrying.")
        sys.exit(1)
