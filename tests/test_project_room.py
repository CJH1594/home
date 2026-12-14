"""Offline project-room exchanges with synthetic roster, RPC and Telegram boundaries."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from homecore.telegram import codex_chat
from homecore.telegram.project_room import ProjectRoom
from tests.test_codex_chat import Server


class RoomTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / ".cache"
        cache.mkdir(exist_ok=True)
        folder = TemporaryDirectory(dir=cache)
        self.addCleanup(folder.cleanup)
        state = Path(folder.name) / "homecore/telegram/.data"
        state.mkdir(mode=0o700, parents=True)
        self.root = state / "receipts"
        self.root.mkdir(mode=0o700)
        self.pins = {"pm": "lead", "design": "studio", "home": "room-home"}
        self.roles = {"pm": "Project manager", "design": "Designer", "home": "Home"}
        self.audience = True
        self.sent = []
        self.pm = Mock()
        self.clients = []
        self.revision = 1
        self.staff = {}
        self.before_send = Mock()
        roster = SimpleNamespace(available=lambda: dict(self.roles), pin=self.pin, scope=self.scope)
        self.roster = roster
        self.room = self.connect()

    def pin(self, role):
        if role not in self.pins or role not in self.roles:
            raise PermissionError
        return self.pins[role]

    def scope(self, role):
        data = (role, self.pin(role), self.revision, self.staff.get(role))
        return sha256(repr(data).encode()).hexdigest()

    def verify(self, chat):
        if not self.audience or chat != -10:
            raise PermissionError
        return self.pin("pm")

    def send(self, chat, text, *, guard, role):
        self.before_send()
        guard()
        self.assertIn(role, self.roles)
        self.sent.append((chat, text))
        return 100 + len(self.sent), 900

    def native(self, rpc, *, receipts, verify, send, deliver):
        client = SimpleNamespace(rpc=rpc, receipts=receipts, verify=verify, send=send,
                                 deliver=deliver, submit=Mock(), pump=Mock())
        self.clients.append(client)
        return client

    def connect(self):
        room = ProjectRoom(chat_id=-10, project="demo", pm_id="lead",
                           roster=self.roster, verify=self.verify, send=self.send,
                           receipts=self.root, rpc_factory=Mock, native=self.native, submit=self.pm)
        self.addCleanup(room.close)
        return room

    def test_plain_question_uses_main_pm_session_and_labels_the_answer_once(self):
        self.room.submit(51, "Private design question", None)
        chat, number, prompt = self.pm.call_args.args
        self.assertEqual((chat, number), (-10, 51))
        for fragment in ("Private design question", "design", "Designer", '"to"', '"task"'):
            self.assertIn(fragment, prompt)
        self.assertEqual(self.clients, [])
        self.assertEqual(self.room.finish(-10, 51, "PM answer"), 101)
        self.assertEqual(self.sent, [(-10, "[PM] PM answer")])
        self.room.finish(-10, 51, "Repeated answer")
        self.assertEqual(len(self.sent), 1)
        for file in self.root.rglob("*"):
            if file.is_file():
                self.assertNotIn(b"Private design question", file.read_bytes())
                self.assertNotIn(b"PM answer", file.read_bytes())
                self.assertFalse(file.stat().st_mode & 0o077)

    def test_direct_and_reply_routes_survive_restart_and_reverse_completion(self):
        self.room.submit(1, "@design First", None)
        self.room.submit(2, "@home Second", None)
        first, second = self.clients
        self.assertIsNot(first.rpc, second.rpc)
        self.assertNotEqual(first.receipts, second.receipts)
        self.assertEqual(first.verify(-10), "studio")
        self.assertEqual(second.verify(-10), "room-home")
        first.submit.assert_called_once_with(-10, 1, "First")
        second.submit.assert_called_once_with(-10, 2, "Second")
        self.room.close()
        for client in (first, second):
            client.rpc.close.assert_called_once_with()
        self.clients.clear()
        room = self.connect()
        room.pump()
        self.assertEqual(len(self.clients), 2)
        by_pin = {c.verify(-10): c for c in self.clients}
        for client in self.clients:
            client.pump.assert_called_once_with()
            client.submit.assert_not_called()
        by_pin["room-home"].deliver(-10, 2, "Second reply")
        by_pin["studio"].deliver(-10, 1, "First reply")
        self.assertEqual(self.sent, [(-10, "[Home] Second reply"), (-10, "[Design] First reply")])
        room.submit(3, "Tell me more", 102, reply_sender_id=900)
        by_pin["studio"].submit.assert_called_once_with(-10, 3, "Tell me more")
        room.submit(4, "/stop", 101, reply_sender_id=900)
        by_pin["room-home"].submit.assert_called_once_with(-10, 4, "/stop")
        self.pm.assert_not_called()

    def test_unknown_conflicting_or_stale_replies_do_not_fall_back(self):
        self.room.submit(1, "@design First", None)
        client = self.clients[0]
        client.deliver(-10, 1, "Reply")
        for text, reply in (("@other hi", None), ("@home hi", 101), ("hi", 888),
                            ("@design @home hi", None), ("/confirm demo 1", None)):
            with self.assertRaises(PermissionError):
                self.room.submit(2, text, reply, reply_sender_id=900 if reply else None)
        self.pins["design"] = "different"
        with self.assertRaises(PermissionError):
            self.room.submit(2, "More", 101, reply_sender_id=900)
        with self.assertRaises(PermissionError):
            client.verify(-10)
        self.pm.assert_not_called()
        self.assertEqual(len(self.clients), 1)

    def test_team_and_controls_are_local_or_reach_only_the_intended_thread(self):
        self.room.submit(1, "/team", None)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("@design", self.sent[0][1])
        self.assertNotIn("studio", self.sent[0][1])
        self.pm.assert_not_called()
        self.room.submit(2, "/status", None)
        self.pm.assert_called_once_with(-10, 2, "/status")
        self.room.submit(3, "@design /steer Focus", None)
        self.clients[0].submit.assert_called_once_with(-10, 3, "/steer Focus")
        self.assertEqual(self.clients[0].send(-10, "Status"), 102)
        self.room.submit(4, "More", 102, reply_sender_id=900)
        self.clients[0].submit.assert_called_with(-10, 4, "More")

    def test_silent_handoff_and_replayed_update_reach_only_the_chosen_speaker_once(self):
        self.room.submit(7, "Choose an expert", None)
        handoff = '{"to":["design"],"task":"Review the colors"}'
        self.assertIsNone(self.room.finish(-10, 7, handoff))
        self.room.finish(-10, 7, handoff)
        self.room.submit(7, "Choose an expert", None)
        self.pm.assert_called_once()
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.clients), 1)
        expert = self.clients[0]
        self.assertEqual(expert.verify(-10), "studio")
        expert.submit.assert_called_once()
        self.assertIn("Review the colors", expert.submit.call_args.args[2])
        expert.deliver(-10, 7, "Green.")
        expert.deliver(-10, 7, "Twice")
        self.assertEqual(self.sent, [(-10, "[Design] Green.")])
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"Review the colors", path.read_bytes())

    def test_two_distinct_speakers_can_answer_once_each_without_another_handoff(self):
        self.room.submit(8, "Please compare both opinions", None)
        self.room.finish(-10, 8, '{"to":["design","home"],"task":"Compare colors"}')
        first, second = self.clients
        self.assertEqual(self.sent, [])
        second.deliver(-10, 8, "Dark blue.")
        first.deliver(-10, 8, "Light blue.")
        self.assertEqual(self.sent, [(-10, "[Home] Dark blue."), (-10, "[Design] Light blue.")])
        self.room.submit(9, "@design opinion", None)
        first.deliver(-10, 9, '{"to":["home"],"task":"loop"}')
        self.assertEqual(len(self.sent), 2)
        second.submit.assert_called_once()

    def test_malformed_or_unauthorized_routing_never_sends_internal_tasks(self):
        invalid = ('{"to":["pm"],"task":"loop"}', '{"to":["missing"],"task":"task"}',
                   '{"to":["design","design"],"task":"task"}', '{"to":[],"task":"task"}',
                   '{"to":["design","home","qa"],"task":"task"}',
                   '{"to":"design","task":"task"}', '{"to":["home"],"task":"  "}',
                   '{"to":["design"],"task":"a","task":"b"}',
                   '{"to":["home"],"task":"task","extra":1}', '{"to":["home"],"task":1}',
                   '{"to":["design"],"task":"/confirm demo 1"}',
                   '{"to":["design"],"task":"cut off', 'Here: {"to":["home"],"task":"task"}',
                   '```json\n{"to":["home"],"task":"task"}\n```')
        self.roles["qa"] = "Tester"
        self.pins["qa"] = "tests"
        for number, value in enumerate(invalid, 21):
            with self.subTest(value=value):
                self.room.submit(number, "Question", None)
                self.assertIsNone(self.room.finish(-10, number, value))
                self.assertEqual(self.sent, [])
                self.assertEqual(self.clients, [])

    def test_handoff_requires_original_and_current_pin_and_explicit_pm_never_redirects(self):
        self.room.submit(1, "Question", None)
        self.pins["home"] = "changed"
        handoff = '{"to":["design","home"],"task":"Compare"}'
        self.assertIsNone(self.room.finish(-10, 1, handoff))
        self.room.submit(2, "@pm Question", None)
        self.assertIsNone(self.room.finish(-10, 2, handoff))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.clients, [])

    def test_expert_examples_are_visible_but_a_control_envelope_cannot_route(self):
        self.room.submit(1, "@design Example", None)
        expert = self.clients[0]
        example = 'Example — {"task":"Review"}'
        expert.deliver(-10, 1, example)
        self.room.submit(2, "@design Next", None)
        expert.deliver(-10, 2, '{"to":["home"],"task":"internal"}')
        self.assertEqual(self.sent, [(-10, "[Design] " + example)])
        self.assertEqual(len(self.clients), 1)
        self.pm.assert_not_called()

    def test_replacement_with_same_thread_cannot_receive_old_replies_or_controls(self):
        self.room.submit(11, "@design Color?", None)
        self.clients[0].deliver(-10, 11, "Blue")
        self.room.close()
        self.staff["design"] = "new hire"
        room = self.connect()
        for text in ("More", "/stop", "/steer Details"):
            with self.assertRaises(PermissionError):
                room.submit(12, text, 101, reply_sender_id=900)
        with self.assertRaises(PermissionError):
            room.submit(11, "@design Color?", None)
        self.assertEqual(len(self.clients), 1)
        self.pm.assert_not_called()

    def test_new_assignment_cannot_revive_an_old_final_even_after_restart(self):
        self.room.submit(31, "@design Question", None)
        first = self.clients[0]
        self.staff["design"] = "unrelated job"
        with self.assertRaises(PermissionError):
            first.deliver(-10, 31, "Late answer")
        self.room.close()
        room = self.connect()
        room.pump()
        self.assertEqual(len(self.clients), 1)
        room.submit(32, "@design Next", None)
        current = self.clients[-1]
        with self.assertRaises(PermissionError):
            current.deliver(-10, 31, "Old answer")
        current.deliver(-10, 32, "New answer")
        self.assertEqual(self.sent, [(-10, "[Design] New answer")])

    def test_reapproval_invalidates_original_pm_final_and_its_candidates(self):
        self.room.submit(51, "Question", None)
        self.room.submit(52, "Another", None)
        self.room.close()
        self.revision += 1
        room = self.connect()
        for number, text in ((51, '{"to":["design"],"task":"past"}'), (52, "old")):
            with self.assertRaises(PermissionError):
                room.finish(-10, number, text)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.clients, [])
        self.assertEqual(self.pm.call_count, 2)

    def test_retirement_during_audience_check_blocks_the_send(self):
        self.room.submit(41, "@design Question", None)
        self.before_send.side_effect = lambda: self.roles.pop("design")
        with self.assertRaises(PermissionError):
            self.clients[0].deliver(-10, 41, "Too late")
        self.assertEqual(self.sent, [])

    def test_verified_pm_service_receipt_requires_its_actual_sender(self):
        self.room.submit(12, "/status", None)
        self.assertEqual(self.room.service(-10, "Codex is idle."), 101)
        for sender in (None, 901, 900.0, True):
            with self.assertRaises(PermissionError):
                self.room.submit(13, "Follow up", 101, reply_sender_id=sender)
        self.room.submit(13, "Follow up", 101, reply_sender_id=900)
        self.pm.assert_called_with(-10, 13, "Follow up")

    def test_every_part_is_labelled_and_repliable_after_restart(self):
        self.room.submit(21, "@home First", None)
        self.room.submit(22, "@design Second", None)
        self.room.close()
        room = self.connect()
        room.pump()
        clients = {c.verify(-10): c for c in self.clients[-2:]}
        body = "A" * 4086 + "😀" * 5
        for pin, role, number in (("studio", "Design", 22), ("room-home", "Home", 21)):
            last = clients[pin].deliver(-10, number, body)
            self.assertEqual(last, 100 + len(self.sent))
            texts = [part for chat, part in self.sent[-2:]]
            label = f"[{role}] "
            self.assertTrue(all(t.startswith(label) for t in texts))
            self.assertTrue(all(len(t.encode("utf-16-le")) <= 8192 for t in texts))
            self.assertEqual("".join(t[len(label):] for t in texts), body)
            room.submit(number + 10, "More", last, reply_sender_id=900)
            clients[pin].submit.assert_called_once_with(-10, number + 10, "More")

    def test_stale_choice_allows_one_direct_pm_answer_only_for_an_ordinary_question(self):
        self.room.submit(4, "Which color?", None)
        self.roles.pop("design")
        handoff = '{"to":["design"],"task":"Which color?"}'
        self.assertIsNone(self.room.finish(-10, 4, handoff))
        self.assertEqual(self.pm.call_count, 2)
        chat, retry, instruction = self.pm.call_args.args
        self.assertNotEqual(retry, 4)
        self.assertIn("directly", instruction)
        self.assertEqual(self.clients, [])
        self.assertEqual(self.sent, [])
        self.room.close()
        room = self.connect()
        room.finish(-10, 4, handoff)
        room.finish(-10, retry, "Blue")
        self.assertEqual(self.sent, [(-10, "[PM] Blue")])
        room.submit(5, "@pm Another question", None)
        room.finish(-10, 5, handoff)
        self.assertEqual(self.pm.call_count, 3)
        self.assertEqual(len(self.sent), 1)
        with self.assertRaises(PermissionError):
            room.submit(6, "@design Direct question", None)
        self.assertEqual(self.pm.call_count, 3)

    def test_pm_followup_cannot_delegate_again_or_cross_an_approval_change(self):
        self.room.submit(7, "Compare", None)
        self.staff["design"] = "new assignments"
        choice = '{"to":["design"],"task":"Compare colors"}'
        self.room.finish(-10, 7, choice)
        self.assertEqual(self.pm.call_count, 2)
        retry = self.pm.call_args.args[1]
        self.room.finish(-10, retry, choice)
        self.assertEqual(self.pm.call_count, 2)
        self.assertEqual(self.clients, [])
        self.assertEqual(self.sent, [])

    def test_replayed_pm_history_finishes_only_unsent_recipient_after_rpc_creation_failure(self):
        self.room.submit(70, "Compare", None)
        decision = '{"to":["design","home"],"task":"Private comparison"}'
        self.room.rpc_factory = Mock(side_effect=[Mock(), RuntimeError("offline")])
        with self.assertRaises(codex_chat.DeliveryDeferred):
            self.room.finish(-10, 70, decision)
        design = self.clients[0]
        self.assertEqual(design.submit.call_count, 1)
        self.room.close()
        room = self.connect()
        room.pump()
        # Only NativeChat may supply the recovered final for this original PM update.
        room.finish(-10, 70, decision)
        room.finish(-10, 70, decision)
        calls = [(c.verify(-10), c.submit.call_args.args[1]) for c in self.clients if c.submit.called]
        self.assertEqual(calls, [("studio", 70), ("room-home", 70)])
        self.assertEqual(self.sent, [])
        self.pm.assert_called_once()
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"Private comparison", path.read_bytes())

    def test_uncertain_submission_is_never_substituted_or_repeated(self):
        self.room.submit(23, "Compare", None)
        decision = '{"to":["design"],"task":"Pick"}'
        original = self.native

        def disconnect(*args, **kwargs):
            client = original(*args, **kwargs)
            client.submit.side_effect = RuntimeError("unknown")
            return client

        self.room.native = disconnect
        with self.assertRaises(RuntimeError):
            self.room.finish(-10, 23, decision)
        self.room.close()
        room = self.connect()
        room.finish(-10, 23, decision)
        room.pump()
        self.assertEqual(sum(c.submit.call_count for c in self.clients), 1)
        self.clients[-1].deliver(-10, 23, "Recovered answer")
        self.assertEqual(self.sent, [(-10, "[Design] Recovered answer")])
        self.pm.assert_called_once()

    def test_partial_handoff_never_gives_a_replacement_the_remaining_task(self):
        self.room.submit(25, "Compare", None)
        decision = '{"to":["design","home"],"task":"Pick"}'
        self.room.rpc_factory = Mock(side_effect=[Mock(), RuntimeError("offline")])
        with self.assertRaises(RuntimeError):
            self.room.finish(-10, 25, decision)
        self.room.close()
        self.staff["home"] = "successor"
        room = self.connect()
        room.finish(-10, 25, decision)
        self.assertEqual(sum(c.submit.call_count for c in self.clients), 1)
        self.pm.assert_called_once()

    def test_a_new_term_during_membership_check_cancels_delegation(self):
        self.room.submit(55, "Choose", None)
        def realign(chat):
            self.revision += 1
            return "lead"

        self.room.verify = realign
        with self.assertRaises(PermissionError):
            self.room.finish(-10, 55, '{"to":["design"],"task":"stale"}')
        self.assertFalse(any(c.submit.called for c in self.clients))
        self.pm.assert_called_once()

    def test_role_cannot_change_between_reply_lookup_and_dispatch(self):
        self.room.submit(1, "@design Question", None)
        self.clients[0].deliver(-10, 1, "Answer")
        def reassign():
            self.staff["design"] = "replacement"
            return dict(self.roles)

        self.roster.available = reassign
        with self.assertRaises(PermissionError):
            self.room.submit(2, "/stop", 101, reply_sender_id=900)
        self.assertEqual(len(self.clients), 1)
        self.clients[0].submit.assert_called_once()

    def test_control_envelopes_are_never_published_from_a_pm_only_room(self):
        self.roles = {"pm": "Project manager"}
        for number, value in enumerate(('{"to":["home"],"task":', 'Here: {"to":["home"],"task":"x"}',
                                        '```json\n{"to":["design"],"task":"x"}\n```'), 1):
            self.room.submit(number, "Question", None)
            self.room.finish(-10, number, value)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.pm.call_count, 3)
        self.assertEqual(self.clients, [])

    def test_retirement_between_parts_cancels_remaining_delivery_permanently(self):
        self.room.submit(1, "@design Question", None)
        client = self.clients[0]
        def after_first():
            if self.sent:
                self.staff["design"] = "different"

        self.before_send.side_effect = after_first
        with self.assertRaises(PermissionError):
            client.deliver(-10, 1, "x" * 5000)
        self.staff.clear()
        client.deliver(-10, 1, "x" * 5000)
        self.assertEqual(len(self.sent), 1)

    def test_native_restart_recovers_the_second_route_from_verified_pm_history(self):
        server = Server()
        server.thread["id"] = "lead"
        server.responses["turn/start"] = lambda params: {
            "turn": dict(id="t1", status="inProgress", items=[])}

        def connect():
            room = self.connect()
            main = codex_chat.NativeChat(server, receipts=self.root, verify=self.verify,
                                         send=self.fail, deliver=room.finish)
            room.pm = main.submit
            return room, main

        room, main = connect()
        room.rpc_factory = Mock(side_effect=[Mock(), RuntimeError("offline")])
        room.submit(17, "Compare", None)
        item = dict(type="agentMessage", phase="final_answer",
                    text='{"to":["design","home"],"task":"Secret comparison"}')
        turn = dict(id="t1", status="completed", items=[item])
        server.events.append(dict(method="turn/completed", params=dict(threadId="lead", turn=turn)))
        with self.assertRaises(codex_chat.DeliveryDeferred):
            main.pump()
        room.close()
        server.thread["turns"] = [turn]
        room, main = connect()
        main.pump()
        room.pump()
        main.pump()
        submitted = [(c.verify(-10), c.submit.call_args.args[1]) for c in self.clients
                     if c.submit.called]
        self.assertEqual(submitted, [("studio", 17), ("room-home", 17)])
        self.assertEqual(self.sent, [])
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"Secret comparison", path.read_bytes())

    def test_unsent_recipient_cannot_publish_a_final(self):
        self.room.submit(85, "Which?", None)
        choice = '{"to":["design"],"task":"Pick"}'
        self.room.rpc_factory = Mock(side_effect=RuntimeError("offline"))
        with self.assertRaises(codex_chat.DeliveryDeferred):
            self.room.finish(-10, 85, choice)
        room = self.connect()
        room.submit(86, "@design New question", None)
        with self.assertRaises(PermissionError):
            self.clients[0].deliver(-10, 85, "Never submitted")
        self.assertEqual(self.sent, [])

    def test_stale_recipient_during_enrollment_does_not_block_ordinary_pm_question(self):
        def snapshot():
            roles = dict(self.roles)
            self.roles.pop("design")
            return roles

        self.roster.available = snapshot
        self.room.submit(1, "What changed?", None)
        self.assertNotIn("Designer", self.pm.call_args.args[2])
        self.room.finish(-10, 1, "Answer")
        self.assertEqual(self.sent, [(-10, "[PM] Answer")])

    def test_uncertain_first_target_leaves_only_second_eligible_for_history_replay(self):
        self.room.submit(73, "Compare", None)
        decision = '{"to":["design","home"],"task":"Compare"}'
        original = self.native

        def disconnect(*args, **kwargs):
            client = original(*args, **kwargs)
            client.submit.side_effect = RuntimeError("unknown")
            return client

        self.room.native = disconnect
        with self.assertRaises(codex_chat.DeliveryDeferred):
            self.room.finish(-10, 73, decision)
        self.room.close()
        room = self.connect()
        room.finish(-10, 73, decision)
        self.assertEqual([c.verify(-10) for c in self.clients if c.submit.called],
                         ["studio", "room-home"])
        self.pm.assert_called_once()
        self.assertEqual(self.sent, [])

    def test_recipient_lost_during_audience_check_can_return_to_original_pm(self):
        self.room.submit(33, "Compare", None)

        def retire(chat):
            self.roles.pop("design", None)
            return self.pin("pm")

        self.room.verify = retire
        self.room.finish(-10, 33, '{"to":["design"],"task":"Original question"}')
        self.assertEqual(self.pm.call_count, 2)
        self.assertEqual(self.clients, [])
        self.assertEqual(self.sent, [])
        self.revision += 1
        with self.assertRaises(PermissionError):
            self.room.finish(-10, self.pm.call_args.args[1], "Stale fallback")
        self.assertEqual(self.sent, [])
