import unittest

from tests.test_telegram import TOKEN, Wire


class NativeGroupTests(unittest.TestCase):
    def test_privacy_mode_commands_only_target_our_bot(self):
        from homecore.telegram.groups import group_text
        for text, expected in (("/ask@Home_Bot hello", "hello"),
                               ("/project@HOME_BOT", "/project"),
                               ("/steer@Home_Bot clarify", "/steer clarify"),
                               ("/stop@Home_Bot", "/stop"),
                               ("@Home_Bot question", "question"),
                               ("ordinary message", "ordinary message"),
                               ("/ask@OtherBot secret", None),
                               ("@OtherBot secret", None),
                               ("/confirm demo 1", None),
                               ("/ask@Home_Bot /confirm demo 1", None),
                               ("/decision demo 1", None),
                               ("/project@Home_Bot extra", None)):
            with self.subTest(text=text):
                self.assertEqual(group_text(dict(text=text), "Home_Bot", 900), expected)

    def test_private_group_rechecks_members_before_sending_and_validates_receipt(self):
        from homecore.telegram.groups import PrivateGroup
        from homecore.telegram.managed import ManagerHTTP
        from homecore.telegram.transport import TelegramError
        wire = Wire()
        wire.succeed(dict(id=900, is_bot=True, username="Home_Bot"))
        group = PrivateGroup(ManagerHTTP(TOKEN, bot_id="900", transport=wire),
                             owner_id=101, chat_id=-10)
        chat = dict(id=-10, type="group")
        def audience(count):
            wire.succeed(chat)
            for user in (101, 900):
                wire.succeed(dict(user=dict(id=user, is_bot=user == 900), status="member"))
            wire.succeed(count)

        audience(2)
        group.verify()
        audience(3)
        with self.assertRaises(PermissionError):
            group.send("private")
        wire.succeed(dict(chat, username="public"))
        with self.assertRaises(PermissionError):
            group.verify()
        self.assertFalse(any(r[2].endswith("/sendMessage") for r in wire.requests))
        audience(2)
        wire.succeed(dict(message_id=7, chat=chat, text="answer"))
        self.assertEqual(group.send("answer"), 7)
        self.assertEqual(wire.requests[-1][-1], dict(chat_id=-10, text="answer",
                         protect_content=True, link_preview_options={"is_disabled": True}))
        audience(2)
        wire.succeed(dict(message_id=8, chat=dict(chat, id=-20), text="answer"))
        with self.assertRaises(TelegramError):
            group.send("answer")
        audience(2)
        wire.succeed({"message_id": 9, "chat": chat, "text": "answer",
                      "from": {"id": 999, "is_bot": True}})
        with self.assertRaises(TelegramError):
            group.send("answer")

    def test_replies_and_privacy_commands_never_forward_another_bots_context(self):
        from homecore.telegram.groups import group_text
        for text, target in [("plain text", "plain text"), ("/steer detail", "/steer detail"),
                             ("/stop", "/stop"), ("/status@Home_Bot", "/status"),
                             ("/chat@Home_Bot how?", "how?"), ("/steer@OtherBot x", None)]:
            message = dict(text=text, reply_to_message={"from": {"id": 900, "is_bot": True},
                                                        "text": "private context"})
            self.assertEqual(group_text(message, "Home_Bot", 900), target)
            message["reply_to_message"]["from"]["id"] = 901
            self.assertIsNone(group_text(message, "Home_Bot", 900))

    def test_child_sender_requires_both_pinned_bots_even_with_correct_count(self):
        from types import SimpleNamespace
        from homecore.telegram.groups import PrivateGroup

        for members in ((101, 900, 802), (101, 802, 801), (102, 900, 801)):
            calls = []
            rows = iter(members)

            def post(method, payload):
                calls.append(method)
                if method == "getChat":
                    return dict(id=-10, type="group")
                if method == "getChatMember":
                    user = next(rows)
                    return dict(user=dict(id=user, is_bot=user != 101), status="member")
                if method == "getChatMemberCount":
                    return 3
                self.fail("Unexpected delivery")

            sender = SimpleNamespace(bot_id="801", _api=SimpleNamespace(_post=post))
            group = PrivateGroup(SimpleNamespace(bot_id="900"), owner_id=101,
                                 chat_id=-10, sender=sender)
            with self.assertRaises(PermissionError):
                group.send("answer")
            self.assertNotIn("sendMessage", calls)

    def test_room_preserves_role_addresses_without_unwrapping_approval_commands(self):
        from homecore.telegram.groups import group_text
        for text, expected in (
                ("@Reviewer inspect", "@Reviewer inspect"),
                ("/ask@Home_Bot @Reviewer inspect", "@Reviewer inspect"),
                ("/team", "/team"), ("/team@home_bot", "/team"),
                ("/team@OtherBot", None), ("/ask@OtherBot @Reviewer inspect", None),
                ("/ask@Home_Bot /confirm demo 1", None),
                ("/confirm@Home_Bot demo 1", None),
                ("/steer@Home_Bot continue", "/steer continue")):
            with self.subTest(text=text):
                self.assertEqual(group_text(dict(text=text), "Home_Bot", 900, room=True), expected)
        for text in ("@Reviewer inspect", "/ask@Home_Bot @Reviewer inspect", "/team@Home_Bot"):
            self.assertIsNone(group_text(dict(text=text), "Home_Bot", 900))
