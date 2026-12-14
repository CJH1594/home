import json
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from homecore.telegram.transport import HomeBot, TelegramError, TelegramHTTP


TOKEN = "900:synthetic-test-only"


INDIRECT = tuple({name: True} for name in (
    "sender_chat", "business_connection_id", "forward_origin", "via_bot", "forward_date",
    "edit_date", "forward_from", "forward_from_chat", "forward_sender_name",
    "forward_signature", "forward_from_message_id", "is_automatic_forward", "sender_business_bot"))


def update(number=51, text="What is next?"):
    return {"update_id": number, "message": {
        "message_id": 30, "from": {"id": 101, "is_bot": False},
        "chat": {"type": "private", "id": 101}, "text": text}}


class Wire:
    """Synthetic HTTPS connection factory with scripted Telegram responses."""

    def __init__(self):
        self.requests = []
        self.responses = []

    def __call__(self, host, timeout):
        self.host = host
        return self

    def request(self, method, path, body, headers):
        self.requests.append((self.host, method, path, headers, json.loads(body)))

    def getresponse(self):
        reply = self.responses.pop(0)
        if callable(reply):
            reply = reply()
        if isinstance(reply, Exception):
            raise reply
        self.status, self.result = reply
        return self

    def read(self):
        return json.dumps(self.result).encode()

    def close(self):
        pass

    def succeed(self, result):
        self.responses.append((200, {"ok": True, "result": result}))


class TelegramTests(unittest.TestCase):
    def setUp(self):
        self.wire = Wire()
        self.telegram = TelegramHTTP(TOKEN, transport=self.wire)

    def test_poll_requests_one_message_at_the_supplied_offset(self):
        self.wire.succeed([update()])
        self.assertEqual(self.telegram.poll(offset=51), update())
        self.assertEqual(self.wire.requests, [
            ("api.telegram.org", "POST", "/bot900:synthetic-test-only/getUpdates",
             {"Content-Type": "application/json"},
             {"allowed_updates": ["message"], "limit": 1, "offset": 51, "timeout": 1})
        ])

    def test_poll_rejects_offsets_that_would_discard_pending_updates(self):
        for offset in (-1, True, "51"):
            with self.assertRaises(ValueError):
                self.telegram.poll(offset)
        self.assertEqual(self.wire.requests, [])

    def test_provider_and_connection_errors_do_not_expose_credentials(self):
        for reply in ((401, {"ok": False, "description": TOKEN}),
                      (200, {"ok": False, "description": TOKEN}),
                      (200, {"ok": True, "result": TOKEN}),
                      OSError("https://api.telegram.org/bot" + TOKEN)):
            self.wire.responses.append(reply)
            with self.assertRaises(TelegramError) as error:
                self.telegram.poll()
            self.assertNotIn(TOKEN, repr(error.exception))
            self.assertIsNone(error.exception.__context__)
        self.assertNotIn(TOKEN, repr(self.telegram))

    def test_backoff_yields_to_host_and_resets_after_recovery(self):
        delays = []
        api = TelegramHTTP(TOKEN, transport=self.wire, wait=delays.append)
        self.wire.responses.extend([TimeoutError(TOKEN)] * 3)
        self.wire.succeed([])
        self.wire.responses.append(ConnectionResetError())
        self.wire.succeed([update()])
        self.assertIsNone(api.poll(51))
        self.assertEqual(delays, [0.25, 0.5, 1])
        self.assertIsNone(api.poll(51))
        self.assertEqual(api.poll(51), update())
        self.assertEqual(delays, [0.25, 0.5, 1, 0.25])
        self.assertEqual([r[-1]["offset"] for r in self.wire.requests], [51] * 6)

    def test_stop_during_backoff_returns_before_another_request(self):
        api = TelegramHTTP(TOKEN, transport=self.wire, wait=lambda seconds: True)
        self.wire.responses.append(TimeoutError())
        self.wire.succeed([update()])
        self.assertIsNone(api.poll(51))
        self.assertEqual(len(self.wire.requests), 1)

    def test_temporary_network_and_gateway_failures_resume(self):
        import errno
        from http.client import IncompleteRead
        import socket
        from ssl import SSLEOFError

        for failure in (IncompleteRead(b"partial"), SSLEOFError(TOKEN),
                        socket.gaierror(socket.EAI_AGAIN, TOKEN),
                        OSError(errno.ENETUNREACH, TOKEN), (408, {}), (500, {}),
                        (502, {}), (503, {}), (504, {})):
            with self.subTest(failure=failure):
                wire = Wire()
                api = TelegramHTTP(TOKEN, transport=wire, wait=lambda delay: False)
                wire.responses.append(failure)
                wire.succeed([update()])
                self.assertEqual(api.poll(51), update())
                self.assertEqual(wire.requests[0], wire.requests[1])

    def test_auth_conflicts_and_non_poll_errors_are_fatal_without_wait_or_retry(self):
        from homecore.telegram.transport import ManagedTelegramHTTP
        from ssl import SSLCertVerificationError

        for action, errors in (
                (lambda api: api.poll(), [(401, {}), (403, {}), (409, {}),
                                          SSLCertVerificationError(TOKEN)]),
                (lambda api: api.send(101, "private"), [TimeoutError(TOKEN), (503, {})]),
                (lambda api: api.manager_identity(), [ConnectionResetError(TOKEN)]),
                (lambda api: api.replace_managed_bot_token(user_id=101), [(502, {})])):
            for failure in errors:
                wire = Wire()
                wire.responses.append(failure)
                api = ManagedTelegramHTTP(TOKEN, transport=wire, wait=self.fail)
                with self.assertRaises(TelegramError) as error:
                    action(api)
                self.assertIsNone(error.exception.__context__)
                self.assertNotIn(TOKEN, str(error.exception))
                self.assertEqual(len(wire.requests), 1)

    def test_rate_limit_defers_the_same_poll_in_short_stoppable_intervals(self):
        delays = []
        api = TelegramHTTP(TOKEN, transport=self.wire, wait=delays.append)
        self.wire.responses.append((429, {"ok": False, "parameters": {"retry_after": 5}}))
        self.wire.succeed([update()])
        with patch("homecore.telegram.transport.monotonic", return_value=100) as clock:
            self.assertIsNone(api.poll(51))
            clock.return_value = 103
            self.assertIsNone(api.poll(51))
            self.assertEqual(len(self.wire.requests), 1)
            clock.return_value = 105
            self.assertEqual(api.poll(51), update())
        self.assertEqual(delays, [1, 1])
        self.assertEqual(self.wire.requests[0], self.wire.requests[1])

    def test_send_posts_plain_text_privately_and_returns_message_id(self):
        self.wire.succeed({"message_id": 31, "chat": {"id": 101, "type": "private"}})
        self.assertEqual(self.telegram.send(101, "Home plan ✓"), 31)
        self.assertEqual(self.wire.requests, [
            ("api.telegram.org", "POST", "/bot900:synthetic-test-only/sendMessage",
             {"Content-Type": "application/json"},
             {"chat_id": 101, "text": "Home plan ✓", "protect_content": True,
              "link_preview_options": {"is_disabled": True}})
        ])

    def test_send_requires_a_valid_receipt_for_the_intended_dm(self):
        for result in (None, {}, {"message_id": True, "chat": {"type": "private", "id": 101}},
                       {"message_id": 31, "chat": {"type": "private", "id": 202}},
                       {"message_id": 31, "chat": {"type": "group", "id": 101}}):
            self.wire.succeed(result)
            with self.assertRaises(TelegramError):
                self.telegram.send(101, "private reply")

    def test_rejects_unsafe_bot_credentials_and_non_user_destinations_before_http(self):
        for token in ("", "900:unsafe/path", "900:unsafe?x", "0:secret", None):
            with self.assertRaises(ValueError):
                TelegramHTTP(token, transport=self.wire)
        for destination in ("101", "@channel", -101, True):
            with self.assertRaises(ValueError):
                self.telegram.send(destination, "private reply")
        self.assertEqual(self.wire.requests, [])


class Chat:
    """Synthetic native thread boundary shared by the Telegram integration tests."""

    def __init__(self):
        self.submissions = []
        self.pumps = 0

    def submit(self, chat_id, update_id, text):
        self.submissions.append((chat_id, update_id, text))

    def pump(self):
        self.pumps += 1


class HomeBotTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / ".cache" / "telegram"
        cache.mkdir(parents=True, exist_ok=True)
        directory = TemporaryDirectory(dir=cache)
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.home = root / "home"
        self.private = self.home / "homecore/telegram/.data"
        self.private.mkdir(mode=0o700, parents=True)
        self.offsets = self.private / "offsets"
        self.offsets.mkdir(mode=0o700, parents=True)
        self.cursor = self.offsets / "telegram-900.offset"
        self.wire = Wire()
        self.telegram = TelegramHTTP(TOKEN, transport=self.wire)
        self.cursor.touch(mode=0o600)
        self.cursor.write_text("1")
        self.chat = Chat()

    def bot(self, **options):
        options.setdefault("chat", self.chat)
        return HomeBot(self.telegram, self.home, owner_id=101, **options)

    def test_verified_dm_reaches_native_thread_without_ack_or_local_copy(self):
        question = "Please explain this line.\n/confirm demo 1"
        self.wire.succeed([update(text=question)])
        self.assertEqual(self.bot().poll_once(), "submitted")
        self.assertEqual(self.chat.submissions, [(101, 51, question)])
        self.assertEqual(self.chat.pumps, 1)
        self.assertEqual(len(self.wire.requests), 1)
        self.assertEqual(list(self.offsets.iterdir()), [self.cursor])
        self.assertEqual(self.cursor.read_bytes(), b"52")

    def test_listener_resumes_same_cursor_after_dropped_poll(self):
        self.wire.succeed([update()])
        self.wire.responses.append(ConnectionResetError(TOKEN))
        self.wire.succeed([update(52)])
        with self.bot().listening() as listener:
            self.assertEqual(listener.poll_once(), "submitted")
            self.assertEqual(listener.poll_once(), "submitted")
        self.assertEqual([r[-1]["offset"] for r in self.wire.requests], [1, 52, 52])
        self.assertEqual([item[1] for item in self.chat.submissions], [51, 52])
        self.assertEqual(self.cursor.read_bytes(), b"53")

    def test_listener_excludes_competitors_between_polls_and_releases_on_failure(self):
        self.wire.succeed([update()])
        self.wire.succeed([])
        self.wire.responses.append((401, {"ok": False}))
        self.wire.succeed([])
        with self.assertRaises(TelegramError):
            with self.bot().listening() as listener:
                with self.assertRaises(BlockingIOError):
                    self.bot().poll_once()
                self.assertEqual(listener.poll_once(), "submitted")
                with self.assertRaises(BlockingIOError):
                    self.bot().poll_once()
                self.assertEqual(listener.poll_once(), "idle")
                self.assertEqual(self.chat.pumps, 2)
                listener.poll_once()
        self.assertEqual(self.bot().poll_once(), "idle")
        self.assertEqual([req[-1]["offset"] for req in self.wire.requests], [1, 52, 52, 52])

    def test_failed_native_submission_preserves_offset_for_receipt_reconciliation(self):
        class Offline(Chat):
            def submit(self, chat_id, update_id, text):
                raise RuntimeError("disconnected")

        for event in (update(), update(52), update(52), update(52)):
            self.wire.succeed([event])
        with self.bot().listening() as bot:
            bot.poll_once()
        with self.assertRaises(RuntimeError):
            self.bot(chat=Offline()).poll_once()
        self.assertEqual(self.bot().poll_once(), "submitted")
        self.assertEqual(self.bot().poll_once(), "ignored")
        self.assertEqual([req[-1]["offset"] for req in self.wire.requests], [1, 52, 52, 53])

    def test_native_controls_reach_chat_intact_and_domain_commands_stay_local(self):
        controls = ("/status", "/steer Focus on the draft", "/stop")
        for number, text in enumerate(controls, 51):
            self.wire.succeed([update(number, text)])
            self.assertEqual(self.bot().poll_once(), "submitted")
        for number, text in enumerate(("/decision demo 1", "/confirm", "/project", "/unknown"), 54):
            self.wire.succeed([update(number, text)])
            self.assertEqual(self.bot().poll_once(), "ignored")
        self.assertEqual(self.chat.submissions, [(101, n, t) for n, t in enumerate(controls, 51)])
        self.assertEqual(self.chat.pumps, 7)

    def test_without_chat_there_is_no_private_reply_or_alternate_delivery(self):
        bot = self.bot(chat=None)
        for number, text in enumerate(("A question", "/status", "/home"), 51):
            self.wire.succeed([update(number, text)])
            self.assertEqual(bot.poll_once(), "ignored")
        self.assertEqual(len(self.wire.requests), 3)
        self.assertEqual(list(self.offsets.iterdir()), [self.cursor])

    def test_invalid_or_indirect_updates_never_reach_native_chat(self):
        cases = ({"from": {"id": 202, "is_bot": False}},
                 {"from": {"id": 101.0, "is_bot": False}},
                 {"from": {"id": 101, "is_bot": True}},
                 {"from": {"id": 101}}, {"from": None},
                 {"chat": {"type": "private", "id": 202}},
                 {"chat": {"type": "supergroup", "id": 101}},
                 {"chat": {"type": "group", "id": 101}}, {"chat": None},
                 {"sender_chat": {"id": 101}}, {"business_connection_id": "other"},
                 {"forward_origin": {}}, {"via_bot": {}}, {"text": "/home ../private"},
                 {"text": "   "}, {"text": "x" * 4097}, {"text": None}, *INDIRECT)
        for number, changes in enumerate(cases, start=51):
            with self.subTest(changes=changes):
                event = update(number)
                event["message"].update(changes)
                self.wire.succeed([event])
                self.assertEqual(self.bot().poll_once(), "ignored")
        self.assertEqual(self.chat.submissions, [])
        self.assertTrue(all(item[2].endswith("/getUpdates") for item in self.wire.requests))

    def test_idle_poll_and_unsupported_updates_have_no_reply(self):
        self.wire.succeed([])
        self.assertEqual(self.bot().poll_once(), "idle")
        self.wire.succeed([{"update_id": 51, "edited_message": update()["message"]}])
        self.assertEqual(self.bot().poll_once(), "ignored")
        for event in (None, {}, dict(update(), update_id=True), dict(update(), update_id=-1)):
            self.wire.succeed([event])
            with self.assertRaises(TelegramError):
                self.bot().poll_once()
        self.assertEqual(self.chat.submissions, [])
        self.assertTrue(all(item[2].endswith("/getUpdates") for item in self.wire.requests))

    def test_misconfigured_owner_is_rejected_before_polling(self):
        for value in (None, "101", 101.0, True, -101):
            with self.assertRaises(ValueError):
                HomeBot(TelegramHTTP(TOKEN, transport=self.wire), self.home,
                        owner_id=value, chat=self.chat)

    def test_private_directory_and_offset_are_required_before_poll(self):
        local = self.offsets
        local.chmod(0o755)
        with self.assertRaises(PermissionError):
            self.bot().poll_once()
        local.chmod(0o700)
        offset = local / "telegram-900.offset"
        offset.touch(mode=0o600)
        offset.chmod(0o644)
        with self.assertRaises(PermissionError):
            self.bot().poll_once()
        offset.unlink()
        destination = local.rename(self.home / "redirect")
        local.symlink_to(destination)
        with self.assertRaises(OSError):
            self.bot().poll_once()
        self.assertEqual(self.wire.requests, [])

    def test_missing_cursor_never_bootstraps_from_cache_or_zero(self):
        self.cursor.unlink()
        with self.assertRaises(FileNotFoundError):
            self.bot().poll_once()
        self.assertFalse(self.cursor.exists())
        self.assertEqual(self.wire.requests, [])

    def test_private_root_rechecked_before_each_poll(self):
        with self.bot().listening() as bot:
            self.private.chmod(0o755)
            with self.assertRaises(PermissionError):
                bot.poll_once()
            self.private.chmod(0o700)
            target = self.private.rename(self.home / "redirect")
            self.private.symlink_to(target)
            with self.assertRaises(OSError):
                bot.poll_once()
        self.assertEqual(self.wire.requests, [])

    def test_linked_legacy_cache_blocks_polling(self):
        cache = self.home / "work/ops/.cache"
        cache.parent.mkdir(parents=True)
        cache.symlink_to(self.home / "missing")
        with self.assertRaises(OSError):
            self.bot().poll_once()
        self.assertEqual(self.wire.requests, [])

    def test_legacy_replay_state_requires_reconciliation_before_first_poll(self):
        for cache in ("work/ops/.cache", ".cache"):
            with self.subTest(cache=cache):
                legacy = self.home / cache / "telegram-900.offset"
                legacy.parent.mkdir(parents=True)
                legacy.write_text("52")
                with self.assertRaises(PermissionError):
                    self.bot().poll_once()
                self.assertEqual(self.wire.requests, [])
                self.assertEqual(legacy.read_text(), "52")
                legacy.unlink()

    def test_cache_purge_and_restart_preserve_the_consumed_offset(self):
        cache = self.home / "work/ops/.cache"
        cache.mkdir(parents=True)
        self.wire.succeed([update()])
        self.assertEqual(self.bot().poll_once(), "submitted")
        shutil.rmtree(cache)
        self.wire.succeed([update()])
        self.assertEqual(self.bot().poll_once(), "ignored")
        self.assertEqual(self.wire.requests[-1][-1]["offset"], 52)
        self.assertEqual(len(self.chat.submissions), 1)
        self.assertFalse(cache.exists())

    def test_unsafe_cursor_is_rejected_before_transport(self):
        self.cursor.touch(mode=0o600)
        os.link(self.cursor, self.home / "copy")
        with self.assertRaises(PermissionError):
            self.bot().poll_once()
        self.cursor.unlink()
        self.cursor.symlink_to(self.home / "copy")
        with self.assertRaises(OSError):
            self.bot().poll_once()
        self.assertEqual(self.wire.requests, [])

    def test_denied_native_binding_does_not_block_the_next_update(self):
        class Unbound(Chat):
            def submit(self, chat_id, update_id, text):
                raise PermissionError

        self.wire.succeed([update()])
        self.wire.succeed([update(52)])
        self.assertEqual(self.bot(chat=Unbound()).poll_once(), "denied")
        self.assertEqual(self.bot().poll_once(), "submitted")
        self.assertEqual(self.wire.requests[-1][-1]["offset"], 52)
        self.assertEqual(len(self.chat.submissions), 1)

    def test_listener_refuses_replaced_or_exposed_cursor_before_the_next_poll(self):
        with self.bot().listening() as bot:
            self.cursor.chmod(0o644)
            with self.assertRaises(PermissionError):
                bot.poll_once()
            self.cursor.chmod(0o600)
            self.cursor.rename(self.offsets / "previous")
            self.cursor.touch(mode=0o600)
            with self.assertRaises(PermissionError):
                bot.poll_once()
        self.assertEqual(self.wire.requests, [])

    def test_listener_rejects_reentry_during_native_delivery(self):
        class Delivery(Chat):
            def pump(inner):
                with self.assertRaises(BlockingIOError):
                    bot.poll_once()
                with self.assertRaises(BlockingIOError):
                    self.bot().poll_once()

        self.wire.succeed([])
        with self.bot(chat=Delivery()).listening() as bot:
            self.assertEqual(bot.poll_once(), "idle")
        self.assertEqual(len(self.wire.requests), 1)
