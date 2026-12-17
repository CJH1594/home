import json
import tempfile
import unittest
from pathlib import Path

try:
    from telethon import functions as f, types as t
except ImportError:
    raise unittest.SkipTest("requires the owner CLI environment")

from homecore.telegram_dm_client.botmanage import enroll


class Enrollment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.plan = dict(project="demo", username="DemoJuneBot", name="June",
                         thread_id="11111111-1111-4111-8111-111111111111")
        self.manager = t.User(12, bot=True, access_hash=21, username="DemoManagerBot",
                              bot_can_manage_bots=True)
        self.child = t.User(13, bot=True, access_hash=31, username="DemoJuneBot", first_name="June")
        self.me = t.User(11, is_self=True)
        self.config = dict(owner=11, bot="12", username="DemoManagerBot")
        self.calls = []

    def rpc(self, request):
        self.calls.append(type(request))
        if isinstance(request, f.bots.GetAdminedBotsRequest):
            return getattr(self, "owned", [])
        if isinstance(request, f.contacts.ResolveUsernameRequest):
            return t.contacts.ResolvedPeer(t.PeerUser(12), [], [self.manager])
        if isinstance(request, f.bots.CheckUsernameRequest):
            return request.username == self.child.username
        if isinstance(request, f.bots.CreateBotRequest):
            self.assertEqual(request.manager_id, t.InputUser(12, 21))
            self.assertEqual((request.name, request.username), ("June", "DemoJuneBot"))
            return self.child
        self.fail("Unexpected Telegram method")

    def register(self):
        return enroll(self.folder, self.config, self.plan, self.me, self.rpc)

    def test_create_only(self):
        self.assertEqual(self.register(), 13)
        self.assertEqual(self.calls, [f.bots.GetAdminedBotsRequest,
                                      f.contacts.ResolveUsernameRequest,
                                      f.bots.CheckUsernameRequest, f.bots.CreateBotRequest])
        path = self.folder / "demo.dm.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text())["thread_id"], self.plan["thread_id"])

    def test_repeat_reuses_binding_and_conflicts_stop_before_rpc(self):
        self.register()
        self.calls.clear()
        self.assertEqual(self.register(), 13)
        initial = self.plan.copy()
        for change in (dict(thread_id="22222222-1111-4111-8111-111111111111"),
                       dict(project="other", username="AnotherDemoBot"),
                       dict(project="../elsewhere")):
            self.plan = dict(initial, **change)
            with self.assertRaises(PermissionError):
                self.register()
        self.assertEqual(self.calls, [])

    def test_unknown_outcome_never_recreates(self):
        def lost(request):
            result = self.rpc(request)
            if isinstance(request, f.bots.CreateBotRequest):
                raise TimeoutError()
            return result

        with self.assertRaises(TimeoutError):
            enroll(self.folder, self.config, self.plan, self.me, lost)
        with self.assertRaises(PermissionError):
            self.register()
        self.assertEqual(self.calls.count(f.bots.CreateBotRequest), 1)

    def test_another_owner_or_existing_bot_cannot_create(self):
        self.me.id = 99
        with self.assertRaises(PermissionError):
            self.register()
        self.assertFalse(self.calls)
        self.me.id = 11
        self.owned = [self.child]
        with self.assertRaises(PermissionError):
            self.register()
        self.assertNotIn(f.bots.CreateBotRequest, self.calls)
