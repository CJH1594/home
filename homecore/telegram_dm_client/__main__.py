"""Run only after verifying the dedicated bot, Owner and local session binding."""
import argparse
import asyncio
import getpass
import logging
import warnings
from uuid import UUID

from telegram.ext import ExtBot
from websockets.asyncio.client import connect

from .runtime import run
from .session import Session


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bot-id", type=int, required=True)
    parser.add_argument("--owner-id", type=int, required=True)
    parser.add_argument("--thread-id", type=UUID, required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    if not (1 <= args.port <= 65535 and args.owner_id > 0 and args.bot_id > 0):
        parser.error("Supply positive IDs and a valid loopback port")
    url = f"ws://127.0.0.1:{args.port}"
    session = Session(str(args.thread_id), lambda: connect(url, proxy=None))

    # Library diagnostics can contain token-bearing URLs or conversation text.
    logging.disable(logging.CRITICAL)
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        bot = ExtBot(getpass.getpass("Dedicated bot token: "))
        asyncio.run(run(bot, args.bot_id, args.owner_id, session))
    except KeyboardInterrupt:
        pass
    except Exception as error:
        raise SystemExit(f"Personal chat stopped ({type(error).__name__}).") from None


if __name__ == "__main__":
    main()
