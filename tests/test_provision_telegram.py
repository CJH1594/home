from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from homecore.telegram import provision_telegram as script
from tests import test_home_telegram as fixture


try:
    from telethon import functions as f, types as t
except ImportError:
    f = t = None


class Service:
    def __init__(self):
        self.owner_id = 101
        self.actions = []

    def create_bot(self, plan, reserve):
        reserve()
        self.actions.append(("create", plan["bot"]))
        return 801

    def join(self, plan, bot_id):
        self.actions.append(("group", plan["title"], bot_id))
        return 77


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self.case = fixture.HostTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.room = self.case.group
        self.room["managed"] = dict(username="DemoPMBot", name="Demo PM", after_update_id=50)
        self.case.config["groups"].append(self.room)
        self.case.save()
        self.service = Service()

    def operate(self, *args):
        return script.run(["demo", *args, "--apply"], root=self.case.root,
                          prompt=lambda text: text.splitlines()[-1], manager=self.case.manager,
                          connect=lambda: nullcontext(self.service))

    @unittest.skipUnless(t, "optional Telethon binding")
    def test_username_rejection_leaves_no_uncertain_creation(self):
        provider = BindingTests()
        provider.setUp()
        provider.replies = [provider.resolved(provider.manager), provider.members(900), False]
        self.room["chat"] = -77
        self.case.save()
        self.service = script.TelegramOwner(provider.rpc, provider.get_me())
        with self.assertRaisesRegex(PermissionError, "Username unavailable"):
            self.operate("--api")
        self.assertTrue(self.operate("--create").endswith("/DemoPMBot?name=Demo+PM"))

    def test_owner_api_existing_invite_and_creation_survive_restart_without_repeating(self):
        self.room["chat"] = -77
        self.case.save()
        for _ in range(2):
            self.assertEqual(self.operate("--api"), dict(bot_id=801, chat_id=-77))
        self.assertEqual(self.service.actions, [("create", "DemoPMBot"), ("group", None, 801)])
        with self.assertRaises(PermissionError):
            self.operate("--create")


    def test_new_group_waits_for_enrollment_and_exact_manager_update(self):
        self.room["chat"] = None
        self.case.save()
        self.assertEqual(self.operate("--api", "--title", "Demo"), dict(bot_id=801, chat_id=-77))
        with self.assertRaises(PermissionError):
            self.operate("--api", "--title", "Other")
        self.assertEqual(self.service.actions, [("create", "DemoPMBot"), ("group", "Demo", 801)])
        self.room["chat"] = -77
        self.case.save()
        wire = self.case.wire
        wire.group["id"] = -77
        wire.members.append(801)
        wire.succeed([dict(update_id=51, managed_bot=dict(user=dict(id=101, is_bot=False),
                                                          bot=wire.child))])
        wire.succeed([self.case.group_event("/team", 52)])
        self.case.listen(2)
        self.assertEqual([path for path, _ in wire.sent], ["/bot801:fake-child/sendMessage"])


    def test_matching_event_waits_at_cursor_until_pm_session_returns(self):
        from homecore.telegram.transport import TelegramError
        self.operate("--create")
        self.operate("--attest")
        wire = self.case.wire
        wire.members.append(801)
        event = dict(update_id=51, managed_bot=dict(user=dict(id=101, is_bot=False), bot=wire.child))
        self.case.argv = ["codex", "resume", "unavailable"]
        wire.succeed([event])
        with self.assertRaises(TelegramError):
            self.case.listen()
        self.assertEqual(self.case.cursor.read_text(), "51")
        self.case.argv = ["codex"]
        wire.succeed([event])
        wire.succeed([self.case.group_event("/team", 52)])
        self.case.listen(2)
        self.assertEqual(wire.sent[0][0], "/bot801:fake-child/sendMessage")
        self.assertEqual(self.case.cursor.read_text(), "53")

    def test_pending_and_retired_child_use_shared_pm_only_with_exact_audience(self):
        self.operate("--create")
        wire = self.case.wire
        wire.succeed([self.case.group_event("/team")])
        self.case.listen()
        self.assertEqual(wire.sent[0][0], "/bot900:synthetic-test-only/sendMessage")
        self.operate("--retire")
        wire.succeed([dict(update_id=52, managed_bot=dict(user=dict(id=101, is_bot=False),
                                                          bot=wire.child))])
        wire.succeed([self.case.group_event("/team", 53)])
        self.case.listen(2)
        self.assertEqual(len(wire.sent), 2)
        self.assertFalse(any(p.endswith("getManagedBotToken") for _, _, p, _, _ in wire.requests))
        wire.members.append(801)
        wire.succeed([self.case.group_event("/team", 54)])
        self.case.listen()
        self.assertEqual(len(wire.sent), 2)


    def test_retire_existing_bot_after_archive_requires_no_credential_and_fences_reuse(self):
        self.room["managed"] = dict(id=801, username="DemoPMBot")
        self.case.save()
        self.case.lifecycle("archived")
        script.run(["demo", "--retire", "--apply"], root=self.case.root,
                   prompt=lambda text: text.splitlines()[-1])
        self.case.lifecycle("active")
        self.case.wire.succeed([self.case.group_event("/team")])
        self.case.listen()
        self.assertEqual(self.case.wire.sent[0][0], "/bot900:synthetic-test-only/sendMessage")
        self.assertFalse(any(path.endswith("getManagedBotToken")
                             for _, _, path, _, _ in self.case.wire.requests))


    def test_owner_can_close_unfinished_new_group_after_confirmed_cleanup(self):
        self.room["chat"] = None
        self.case.save()
        def lost(plan, bot_id):
            raise TimeoutError
        self.service.join = lost
        with self.assertRaises(TimeoutError):
            self.operate("--api", "--title", "Demo")
        self.assertEqual(self.operate("--reconcile", "retired"), "retired")
        with self.assertRaises(PermissionError):
            self.operate("--api", "--title", "Demo")
        self.assertEqual(self.service.actions, [("create", "DemoPMBot")])

    def test_owner_reconciles_lost_creation_without_repeating_provider_write(self):
        def lost(plan, reserve):
            reserve()
            self.service.actions.append(("lost", plan["bot"]))
            raise TimeoutError
        self.service.create_bot = lost
        with self.assertRaises(TimeoutError):
            self.operate("--api")
        with self.assertRaises(PermissionError):
            self.operate("--api")
        self.assertEqual(self.operate("--reconcile", "801"), "awaiting-manager")
        wire = self.case.wire
        wire.members.append(801)
        wire.succeed([dict(update_id=51, managed_bot=dict(user=dict(id=101, is_bot=False),
                                                          bot=wire.child))])
        wire.succeed([self.case.group_event("/team", 52)])
        self.case.listen(2)
        self.assertEqual(wire.sent[0][0], "/bot801:fake-child/sendMessage")
        self.assertEqual(self.service.actions, [("lost", "DemoPMBot")])

    def test_lost_invitation_cannot_repeat_creation_or_switch_to_manual(self):
        def lost(plan, bot_id):
            self.service.actions.append(("lost", bot_id))
            raise TimeoutError
        self.service.join = lost
        with self.assertRaises(TimeoutError):
            self.operate("--api")
        for action in ("--api", "--create"):
            with self.assertRaises(PermissionError):
                self.operate(action)
        with self.assertRaises(PermissionError):
            self.operate("--reconcile", "802")
        self.assertEqual(self.operate("--reconcile", "801"), "awaiting-manager")
        self.assertEqual(self.service.actions, [("create", "DemoPMBot"), ("lost", 801)])


@unittest.skipUnless(t, "optional Telethon binding")
class BindingTests(unittest.TestCase):
    def setUp(self):
        self.plan = dict(owner=101, manager_id=900, manager="ManagerBot", bot="AlphaPMBot",
                         name="Alpha PM", title="Alpha", chat=None)
        self.manager = t.User(900, bot=True, username="ManagerBot", bot_can_manage_bots=True,
                              access_hash=91)
        self.child = t.User(801, bot=True, username="AlphaPMBot", first_name="Alpha PM", access_hash=81)
        self.chat = t.Chat(77, "Alpha", t.ChatPhotoEmpty(), 2, None, 1, creator=True)
        self.requests = []
        self.replies = []

    def get_me(self):
        return t.User(101, is_self=True)

    def rpc(self, request):
        self.assertTrue(bytes(request))
        self.requests.append(request)
        return self.replies.pop(0)

    def resolved(self, user):
        return t.contacts.ResolvedPeer(t.PeerUser(user.id), [], [user])

    def members(self, *ids):
        participants = [t.ChatParticipantCreator(101)]
        participants.extend(t.ChatParticipant(i, 101, None) for i in ids)
        full = t.ChatFull(77, "", t.ChatParticipants(77, participants, 1), t.PeerNotifySettings())
        return t.messages.ChatFull(full, [self.chat], [])

    def invited(self, missing=()):
        return t.messages.InvitedUsers(t.Updates([], [], [self.chat], None, 1), list(missing))

    def test_create_request_pins_capable_manager_and_checks_username(self):
        self.replies = [self.resolved(self.manager), True, self.child]
        owner = script.TelegramOwner(self.rpc, self.get_me())
        self.assertEqual(owner.owner_id, 101)
        self.assertEqual(owner.create_bot(self.plan, lambda: None), 801)
        self.assertEqual([type(req) for req in self.requests], [
            f.contacts.ResolveUsernameRequest, f.bots.CheckUsernameRequest, f.bots.CreateBotRequest])
        check, create = self.requests[1:]
        self.assertEqual(check.username, "AlphaPMBot")
        self.assertFalse(create.via_deeplink)
        self.assertEqual(create.manager_id, t.InputUser(900, 91))
        self.assertEqual((create.name, create.username), ("Alpha PM", "AlphaPMBot"))

    def test_group_creation_only_invites_the_verified_bot_and_checks_membership(self):
        self.replies = [self.resolved(self.child), self.invited(), self.members(801)]
        owner = script.TelegramOwner(self.rpc, self.get_me())
        self.assertEqual(owner.join(self.plan, 801), 77)
        self.assertEqual(self.requests[1], f.messages.CreateChatRequest(
            users=[t.InputUser(801, 81)], title="Alpha"))
        self.assertEqual(self.requests[2], f.messages.GetFullChatRequest(77))

    def test_existing_group_must_belong_to_owner_before_creating_a_bot(self):
        other = self.members()
        other.full_chat.participants.participants = [t.ChatParticipantCreator(102)]
        self.replies = [self.resolved(self.manager), other]
        owner = script.TelegramOwner(self.rpc, self.get_me())
        with self.assertRaises(PermissionError):
            owner.create_bot(dict(self.plan, title=None, chat=77), lambda: None)
        self.assertEqual(type(self.requests[-1]), f.messages.GetFullChatRequest)

    def test_existing_group_requires_exact_audience_throughout_provisioning(self):
        plan = dict(self.plan, title=None, chat=77)
        owner = script.TelegramOwner(self.rpc, self.get_me())
        for members in (self.members(), self.members(900, 777)):
            self.replies = [self.resolved(self.manager), members, True, self.child]
            with self.subTest(stage="create"), self.assertRaises(PermissionError):
                owner.create_bot(plan, lambda: None)
            self.replies = [self.resolved(self.child), members, self.invited(), self.members(900, 801)]
            with self.subTest(stage="invite"), self.assertRaises(PermissionError):
                owner.join(plan, 801)
        self.assertFalse(any(isinstance(r, (f.bots.CreateBotRequest, f.messages.AddChatUserRequest))
                             for r in self.requests))
        self.replies = [self.resolved(self.child), self.members(900), self.invited(), self.members(900, 801, 777)]
        with self.assertRaises(PermissionError):
            owner.join(plan, 801)

    def test_existing_group_adds_only_child_with_no_forwarded_messages(self):
        self.replies = [self.resolved(self.child), self.members(900), self.invited(), self.members(900, 801)]
        owner = script.TelegramOwner(self.rpc, self.get_me())
        self.assertEqual(owner.join(dict(self.plan, title=None, chat=77), 801), 77)
        self.assertEqual(self.requests[2], f.messages.AddChatUserRequest(
            chat_id=77, user_id=t.InputUser(801, 81), fwd_limit=0))

    def test_reject_manager_as_child_and_reassigned_or_nonbot_username(self):
        owner = script.TelegramOwner(self.rpc, self.get_me())
        self.replies = [self.resolved(self.manager), True,
                        t.User(900, bot=True, username="AlphaPMBot", access_hash=91)]
        with self.assertRaises(PermissionError):
            owner.create_bot(self.plan, lambda: None)
        for impostor in (t.User(802, bot=True, username="AlphaPMBot", access_hash=82),
                         t.User(801, username="AlphaPMBot", access_hash=81)):
            self.replies = [self.resolved(impostor)]
            with self.assertRaises(PermissionError):
                owner.join(self.plan, 801)
        self.assertFalse(any(isinstance(req, (f.messages.CreateChatRequest,
                                               f.messages.AddChatUserRequest))
                             for req in self.requests))


try:
    import cryptography
except ImportError:
    cryptography = None


@unittest.skipUnless(cryptography, "optional owner vault")
class SetupTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / ".cache"
        cache.mkdir(exist_ok=True)
        root = TemporaryDirectory(dir=cache)
        self.addCleanup(root.cleanup)
        self.checkout = Path(root.name)
        self.directory = self.checkout / "homecore/telegram/.data"
        self.directory.parent.mkdir(parents=True)
        self.directory.parent.chmod(0o755)
        self.directory.parent.parent.chmod(0o755)
        self.passphrase = "synthetic long vault phrase"
        self.api_hash = "0123456789abcdef" * 2

    def setup_session(self):
        answers = iter(["123456", self.api_hash, self.passphrase, self.passphrase])
        script.setup(self.directory, lambda _: next(answers),
                     lambda api, key, ask: (101, "synthetic-private-session"))

    def test_setup_command_uses_private_state_under_normal_source_directories(self):
        from unittest.mock import patch

        answers = iter(["AUTHORIZE", "123456", self.api_hash, self.passphrase, self.passphrase])
        with patch("builtins.print"), patch.object(script, "sys") as terminal, patch.object(
                script, "login", return_value=(101, "synthetic-session")):
            terminal.flags.isolated = 1
            result = script.main(["setup"], home=self.checkout, secret=lambda _: next(answers),
                                 session=lambda api, key: nullcontext(object()))
        self.assertEqual(result, 0)
        self.assertEqual(script.unlock(self.directory, lambda _: self.passphrase)[3],
                         "synthetic-session")
        self.directory.chmod(0o755)
        with self.assertRaises(PermissionError):
            script.unlock(self.directory, self.fail)

    def test_interrupted_first_prompt_leaves_no_final_file_and_setup_can_retry(self):
        import subprocess
        import sys
        child = """import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from homecore.telegram.provision_telegram import setup
setup(Path(sys.argv[1]), lambda _: os._exit(71), None)
"""
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", child, str(self.directory), str(script.ROOT)],
            cwd=self.directory.parent, timeout=10, capture_output=True)
        self.assertEqual(result.returncode, 71)
        self.assertFalse((self.directory / script.VAULT).exists())
        self.setup_session()
        self.assertEqual(script.unlock(self.directory, lambda _: self.passphrase)[2], 101)

    def test_concurrent_install_wins_without_overwrite_or_leftover_stage(self):
        self.setup_session()
        final = self.directory / script.VAULT
        original = final.read_bytes()
        final.unlink()
        answers = iter(["123456", self.api_hash, self.passphrase, self.passphrase])

        def competing_install(*args):
            with final.open("xb") as output:
                final.chmod(0o600)
                output.write(original)
            return 202, "other-synthetic-session"

        with self.assertRaises(FileExistsError):
            script.setup(self.directory, lambda _: next(answers), competing_install)
        self.assertEqual(list(self.directory.iterdir()), [final])
        self.assertEqual(script.unlock(self.directory, lambda _: self.passphrase)[2], 101)

    def test_exactly_one_sealed_owner_session_and_no_plaintext(self):
        self.setup_session()
        path, = self.directory.iterdir()
        self.assertEqual(path.name, "telegram-owner.sealed")
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.directory.parent.stat().st_mode & 0o777, 0o755)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for private in (self.api_hash, self.passphrase, "synthetic-private-session"):
            self.assertNotIn(private.encode(), path.read_bytes())
        self.assertEqual(script.unlock(self.directory, lambda _: self.passphrase),
                         [123456, self.api_hash, 101, "synthetic-private-session"])
        with self.assertRaises(FileExistsError):
            self.setup_session()

    def test_vault_rejects_linked_ancestor_before_creation_or_prompt(self):
        checkout = self.directory.parent
        target = checkout / "target"
        target.mkdir()
        alias = checkout / "alias"
        alias.symlink_to(target)
        linked = alias / self.directory.name
        with self.assertRaises(OSError):
            script.setup(linked, self.fail, self.fail)
        self.assertFalse((target / self.directory.name).exists())
        self.setup_session()
        self.directory.rename(target / self.directory.name)
        with self.assertRaises(OSError):
            script.unlock(linked, self.fail)

    def test_setup_refuses_unconfirmed_passphrase_or_insecure_directory_before_auth(self):
        def forbidden(*args):
            self.fail("started authorization")
        answers = iter(["123456", self.api_hash, self.passphrase, "wrong"])
        with self.assertRaises(ValueError):
            script.setup(self.directory, lambda _: next(answers), forbidden)
        self.assertFalse(list(self.directory.iterdir()))
        self.directory.chmod(0o755)
        with self.assertRaises(PermissionError):
            script.setup(self.directory, forbidden, forbidden)

    def test_modified_vault_does_not_open(self):
        from cryptography.exceptions import InvalidTag
        self.setup_session()
        path, = self.directory.iterdir()
        data = path.read_bytes()
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        with self.assertRaises(InvalidTag):
            script.unlock(self.directory, lambda _: self.passphrase)


@unittest.skipUnless(t, "optional Telethon binding")
class LoginTests(unittest.TestCase):
    def test_synthetic_qr_and_two_step_login_never_print_a_session(self):
        from telethon.errors import SessionPasswordNeededError
        from unittest.mock import Mock
        from io import StringIO
        client = Mock()
        client.qr_login.return_value.url = "tg://login?token=synthetic"
        client.loop.run_until_complete.side_effect = SessionPasswordNeededError(request=None)
        client.get_me.return_value = t.User(101, is_self=True)
        client.session.save.return_value = "synthetic-private-session"
        screen = StringIO()
        result = script.login(client, lambda _: "synthetic-password", screen)
        self.assertEqual(result, (101, "synthetic-private-session"))
        client.sign_in.assert_called_once_with(password="synthetic-password")
        self.assertNotIn("synthetic", screen.getvalue())
        self.assertTrue(screen.getvalue().endswith("\x1b[?1049l"))

    def test_actual_client_constructs_in_memory_without_retries_or_updates_for_apply(self):
        from telethon.sessions import StringSession
        from telethon.sync import TelegramClient
        from unittest.mock import patch
        with patch.object(TelegramClient, "connect", return_value=True), \
                patch.object(TelegramClient, "disconnect") as disconnected:
            with script.client_session(123456, "a"*32, "") as client:
                self.assertIsInstance(client.session, StringSession)
                self.assertFalse(client.is_connected())
                self.assertEqual(client.flood_sleep_threshold, 0)
            disconnected.assert_called_once()


class CommandTests(unittest.TestCase):
    def test_setup_fails_closed_with_redirected_stdio(self):
        import subprocess
        import sys
        result = subprocess.run([sys.executable, "-I", "-B", script.__file__, "setup"],
                                input=b"", capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"private terminal", result.stderr)
        self.assertNotIn(b"Traceback", result.stderr)

    def test_command_failure_prints_no_sensitive_trace_or_arguments(self):
        import subprocess
        import sys
        result = subprocess.run([sys.executable, "-I", "-B", script.__file__, "alpha", "--agent", "pm", "--revision", "synthetic-hidden"], capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(b"synthetic-hidden", result.stderr)
        self.assertNotIn(b"Traceback", result.stderr)
