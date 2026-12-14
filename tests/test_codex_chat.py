"""Synthetic Codex 0.177.4 wire cases from app-server generate-ts --experimental.

See v2 ThreadReadParams, TurnStartParams, ThreadQueueAddResponse, ThreadItem,
ItemCompletedNotification and TurnCompletedNotification. Only relevant fields
are included. No daemon, Telegram, home directory or credentials are used.
"""

from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from homecore.telegram.codex_chat import DeliveryDeferred, NativeChat, parts


class Server:
    def __init__(self):
        self.calls = []
        self.events = deque()
        self.thread = dict(id="pinned", status={"type": "idle"}, turns=[])
        self.responses = {"thread/queue/list": lambda p: {"data": [], "nextCursor": None}}

    def call(self, method, params, timeout=15):
        self.calls.append((method, params))
        if method in ("thread/read", "thread/resume"):
            return {"thread": self.thread}
        return self.responses[method](params)

    def event(self, timeout=0):
        assert timeout == 0
        return self.events.popleft() if self.events else None


class NativeChatTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / ".cache"
        cache.mkdir(exist_ok=True)
        folder = TemporaryDirectory(dir=cache)
        self.addCleanup(folder.cleanup)
        state = Path(folder.name) / "homecore/telegram/.data"
        state.mkdir(mode=0o700, parents=True)
        self.directory = state / "receipts"
        self.directory.mkdir(mode=0o700)
        self.rpc = Server()
        self.bindings = {101: "pinned"}
        self.sent = []
        self.rpc.responses["turn/start"] = lambda p: {
            "turn": dict(id="t1", status="inProgress", items=[])}
        self.chat = self.connect()

    def verify(self, chat):
        if chat not in self.bindings:
            raise PermissionError
        return self.bindings[chat]

    def deliver(self, chat, text):
        self.sent.append((chat, text))
        return len(self.sent)

    def connect(self, *, send=None, verify=None, **options):
        return NativeChat(self.rpc, receipts=self.directory, verify=verify or self.verify,
                          send=send or self.deliver, **options)

    def test_idle_text_only_starts_the_verified_thread_without_permission_changes(self):
        self.chat.submit(101, 51, "private prompt")
        read, start = self.rpc.calls[0], self.rpc.calls[-1]
        self.assertEqual(read, ("thread/resume", {"threadId": "pinned"}))
        method, params = start
        self.assertEqual(method, "turn/start")
        self.assertTrue(params.pop("clientUserMessageId"))
        self.assertEqual(params, {"threadId": "pinned", "input": [
            {"type": "text", "text": "private prompt", "text_elements": []}]})
        self.assertEqual(self.sent, [])

    def test_restart_does_not_repeat_an_accepted_or_uncertain_submission(self):
        self.chat.submit(101, 51, "first private prompt")

        def disconnect(params):
            raise RuntimeError("uncertain")

        self.rpc.responses["thread/queue/add"] = disconnect
        with self.assertRaises(RuntimeError):
            self.chat.submit(101, 52, "second private prompt")
        fresh = self.connect()
        fresh.submit(101, 51, "first private prompt")
        with self.assertRaisesRegex(RuntimeError, "uncertain"):
            fresh.submit(101, 52, "second private prompt")
        self.assertEqual(sum(method in ("turn/start", "thread/queue/add") for method, _ in self.rpc.calls), 2)
        for path in self.directory.iterdir():
            self.assertNotIn(b"private prompt", path.read_bytes())
            self.assertEqual(path.stat().st_mode & 0o077, 0)

    def item(self, turn="t1", thread="pinned", **fields):
        item = dict(type="agentMessage", phase="final_answer", id="i1", text="private final")
        item.update(fields)
        self.rpc.events.append(dict(method="item/completed", params=dict(
            threadId=thread, turnId=turn, item=item, completedAtMs=1024)))

    def test_only_the_correlated_final_answer_is_delivered_once_across_restarts(self):
        self.chat.submit(101, 1, "question")
        self.item("local")
        self.item(thread="other")
        self.item(type="commandExecution")
        self.item(type="reasoning")
        self.item(phase="commentary")
        self.item(phase="partial_answer")
        self.item(phase=None)
        self.item(moderation={"moderated": True})
        self.item(moderation={"moderated": False, "display": {"mode": "hide"}})
        self.rpc.events.append({"method": "item/commandExecution/requestApproval", "id": 1,
                                "params": {"threadId": "pinned", "turnId": "t1"}})
        self.chat.pump()
        self.assertEqual(self.sent, [])
        self.complete()
        self.connect().pump()
        self.complete()
        self.connect().pump()
        self.assertEqual(self.sent, [(101, "private final")])
        for path in self.directory.iterdir():
            self.assertNotIn(b"private final", path.read_bytes())

    def busy(self):
        active = dict(id="local", status="inProgress", items=[])
        self.rpc.thread.update(status={"type": "active", "activeFlags": []}, turns=[active])
        self.rpc.responses["thread/queue/add"] = lambda p: {"queuedSubmission": {
            "id": "q1", "input": p["input"], "clientUserMessageId": p["clientUserMessageId"]}}

    def test_native_queue_correlates_only_its_client_id_even_after_reconnect(self):
        self.busy()
        self.chat.submit(101, 80, "first")
        self.chat.submit(101, 81, "second")
        queued = [p for m, p in self.rpc.calls if m == "thread/queue/add"]
        self.assertEqual([p["input"][0]["text"] for p in queued], ["first", "second"])
        first, second = [p["clientUserMessageId"] for p in queued]
        self.assertNotEqual(first, second)
        self.item("local")
        self.item("unrelated", type="userMessage", clientId="foreign")
        self.item("unrelated")
        self.item("new", type="userMessage", clientId=second)
        self.complete("new", text="second answer")
        self.connect().pump()
        self.assertEqual(self.sent, [(101, "second answer")])

    def test_idle_transition_does_not_overtake_an_existing_native_queue(self):
        self.busy()
        self.rpc.thread.update(status={"type": "idle"}, turns=[])
        self.rpc.responses["thread/queue/list"] = lambda p: {"data": [{"id": "pending"}]}
        self.chat.submit(101, 25, "next")
        self.assertEqual(self.rpc.calls[-1][0], "thread/queue/add")
        self.assertNotIn("turn/start", [m for m, p in self.rpc.calls])

    def test_explicit_controls_pin_the_current_turn_and_never_start_a_new_one(self):
        self.busy()
        self.rpc.responses["turn/steer"] = lambda p: {"turnId": "local"}
        self.rpc.responses["turn/interrupt"] = lambda p: {}
        self.chat.submit(101, 11, "/steer change direction")
        method, params = self.rpc.calls[-1]
        self.assertEqual(method, "turn/steer")
        self.assertTrue(params.pop("clientUserMessageId"))
        self.assertEqual(params, {"threadId": "pinned", "expectedTurnId": "local",
                                  "input": [{"type": "text", "text": "change direction",
                                             "text_elements": []}]})
        self.chat.submit(101, 12, "/stop")
        self.assertEqual(self.rpc.calls[-1], ("turn/interrupt",
                                              {"threadId": "pinned", "turnId": "local"}))
        self.rpc.thread["turns"][0]["id"] = "new"
        self.connect().submit(101, 12, "/stop")
        self.assertEqual(sum(m == "turn/interrupt" for m, _ in self.rpc.calls), 1)
        self.rpc.thread["status"] = {"type": "idle"}
        for number, command in enumerate(("/steer x", "/stop", "/stop other", "/steer"), 20):
            with self.assertRaises(PermissionError):
                self.chat.submit(101, number, command)
        self.assertFalse(any(m in ("turn/start", "thread/queue/add") for m, _ in self.rpc.calls))

    def test_rejoin_pinned_thread_and_recover_missed_queue_completion_by_client_id(self):
        self.busy()
        self.chat.submit(101, 80, "memo")
        client = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.rpc.thread.update(status={"type": "idle"}, turns=[
            dict(id="other", status="completed", items=[
                dict(type="agentMessage", phase="final_answer", text="unrelated")]),
            dict(id="next", status="completed", clientTurnId=None, items=[
                dict(type="userMessage", clientId=client),
                dict(type="agentMessage", id="a1", phase="final_answer", text="restored")])])
        self.rpc.calls.clear()
        fresh = self.connect()
        fresh.pump()
        fresh.pump()
        self.connect().pump()
        self.assertEqual(self.rpc.calls, [("thread/resume", {"threadId": "pinned"})])
        self.assertEqual(self.sent, [(101, "restored")])

    def test_queue_started_user_item_and_phase_less_terminal_after_turn_completion(self):
        self.busy()
        self.chat.submit(101, 1, "queued")
        client = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.rpc.events.append(dict(method="item/started", params=dict(
            threadId="pinned", turnId="queued-turn", item=dict(type="userMessage", clientId=client))))
        self.item("queued-turn", phase=None, text="early")
        self.item("queued-turn", phase="commentary", text="still working")
        self.rpc.events.append(dict(method="thread/status/changed", params={
            "threadId": "pinned", "status": {"type": "idle"}}))
        self.chat.pump()
        self.assertEqual(self.sent, [])
        self.item("queued-turn", phase=None, id="last", text="answer")
        self.rpc.events.append(dict(method="turn/completed", params=dict(
            threadId="pinned", turn=dict(id="queued-turn", status="completed", items=[]))))
        self.rpc.responses["thread/turns/list"] = lambda p: {"data": [
            dict(id="queued-turn", status="completed", items=[
                dict(type="agentMessage", phase=None, text="early"),
                dict(type="agentMessage", phase="commentary", text="still working"),
                dict(type="agentMessage", phase=None, id="last", text="answer")])], "nextCursor": None}
        self.chat.pump()
        self.assertEqual(self.sent, [(101, "answer")])

    def test_status_is_private_and_reports_native_work_without_transcript(self):
        self.busy()
        self.chat.submit(101, 5, "/status")
        self.connect().submit(101, 5, "/status")
        self.assertEqual(self.sent, [(101, "Codex is busy.")])
        self.assertEqual([m for m, _ in self.rpc.calls], ["thread/resume"])

    def test_long_final_rechecks_each_part_and_never_retries_a_lost_receipt(self):
        self.chat.submit(101, 15, "answer")
        answer = "🙂" * 3000 + "b" * 5000
        attempts = []

        def uncertain(chat, text):
            attempts.append(text)
            if len(attempts) == 2:
                raise TimeoutError("private transport detail")
            return 17

        self.complete(text=answer)
        with self.assertRaisesRegex(RuntimeError, "uncertain"):
            self.connect(send=uncertain).pump()
        self.complete(text=answer)
        self.connect().pump()
        self.assertEqual(self.sent, [])
        self.assertEqual(len(attempts), 2)
        self.assertTrue(answer.startswith("".join(attempts)))
        self.assertTrue(all(len(t.encode("utf-16-le")) <= 8192 for t in attempts))

    def test_non_retrying_login_failure_sends_only_safe_guidance_for_our_turn(self):
        self.chat.submit(101, 1, "hello")
        error = dict(codexErrorInfo="unauthorized", message="private provider detail")
        for turn, retry in (("other", False), ("t1", True)):
            self.rpc.events.append(dict(method="error", params=dict(
                threadId="pinned", turnId=turn, error=error, willRetry=retry)))
        self.chat.pump()
        self.assertEqual(self.sent, [])
        self.rpc.events.append(dict(method="turn/completed", params=dict(
            threadId="pinned", turn=dict(id="t1", status="failed", items=[], error=error))))
        self.chat.pump()
        self.assertEqual(self.sent, [(101, "Sign in to Codex locally, then try again.")])
        self.assertFalse(any("login" in name for name, _ in self.rpc.calls))

    def test_private_receipt_directory_and_files_reject_unsafe_access_before_rpc(self):
        self.directory.parent.chmod(0o755)
        with self.assertRaises(PermissionError):
            self.connect().submit(101, 5, "question")
        self.directory.parent.chmod(0o700)
        self.directory.chmod(0o755)
        with self.assertRaises(PermissionError):
            self.connect().submit(101, 6, "question")
        self.directory.chmod(0o700)
        private = self.directory / "private"
        private.mkdir(mode=0o700)
        alias = self.directory / "linked"
        alias.symlink_to(private)
        with self.assertRaises(PermissionError):
            NativeChat(self.rpc, receipts=alias, verify=self.verify,
                       send=self.deliver).submit(101, 7, "question")
        (self.directory / "native-chat.sqlite").symlink_to(self.directory / "outside")
        with self.assertRaises(PermissionError):
            self.connect().submit(101, 8, "question")
        self.assertFalse(self.rpc.calls)
        self.assertFalse((self.directory / "outside").exists())

    def test_rejected_inputs_and_protocol_requests_do_not_authorize_work(self):
        for number, text in ((True, "hi"), (0, "hi"), (1, " "), (2, "/confirm demo 1")):
            with self.assertRaises((ValueError, PermissionError)):
                self.chat.submit(101, number, text)
        self.bindings[101] = ""
        with self.assertRaises(PermissionError):
            self.chat.submit(101, 4, "hi")
        self.assertFalse(self.rpc.calls)

    def test_active_turn_from_a_different_chat_is_never_stopped_or_steered(self):
        self.chat.submit(101, 1, "private request")
        self.busy()
        self.rpc.thread["turns"][0]["id"] = "t1"
        self.bindings[-22] = "pinned"
        for number, text in enumerate(("/stop", "/steer leak"), 2):
            with self.assertRaises(PermissionError):
                self.chat.submit(-22, number, text)
        self.complete()
        self.chat.pump()
        self.assertEqual(self.sent, [(101, "private final")])

    def test_idle_before_completion_queues_until_matching_completion_then_starts(self):
        self.busy()
        self.rpc.thread.update(status={"type": "idle"}, turns=[])
        self.chat.submit(101, 1, "first")
        self.rpc.events.append(dict(method="thread/status/changed", params={
            "threadId": "pinned", "status": {"type": "idle"}}))
        self.chat.pump()
        self.chat.submit(101, 2, "second")
        self.assertEqual(self.rpc.calls[-1][0], "thread/queue/add")
        self.rpc.events.append(dict(method="turn/completed", params=dict(
            threadId="pinned", turn=dict(id="t1", status="interrupted", items=[]))))
        self.chat.pump()
        self.chat.submit(101, 3, "third")
        self.assertEqual(self.rpc.calls[-1][0], "turn/start")

    def test_revoked_chat_on_restart_does_not_block_other_bound_chats(self):
        self.chat.submit(101, 1, "private")
        self.rpc.thread["id"] = "second"
        self.bindings[-22] = "second"
        self.chat.submit(-22, 2, "group")
        del self.bindings[101]
        self.complete()
        self.complete(thread="second", text="group answer")
        self.connect().pump()
        self.assertEqual(self.sent, [(-22, "group answer")])

    def test_sign_in_required_during_rpc_does_not_leak_provider_details_or_retry(self):
        def unauthorized(params):
            raise RuntimeError("401 unauthorized: sensitive provider data")

        self.rpc.responses["turn/start"] = unauthorized
        with self.assertRaisesRegex(RuntimeError, "Sign in to Codex locally") as error:
            self.chat.submit(101, 51, "prompt")
        self.assertNotIn("sensitive", str(error.exception))
        with self.assertRaisesRegex(RuntimeError, "uncertain"):
            self.connect().submit(101, 51, "prompt")
        self.assertEqual(sum(m == "turn/start" for m, _ in self.rpc.calls), 1)
        self.assertEqual(self.sent, [])

    def test_steer_cannot_attach_a_second_delivery_to_an_already_answered_turn(self):
        self.chat.submit(101, 50, "one")
        self.complete()
        self.chat.pump()
        self.busy()
        self.rpc.thread["turns"][0]["id"] = "t1"
        self.rpc.responses["turn/steer"] = lambda p: {"turnId": "t1"}
        self.chat.submit(101, 51, "/steer clarification")
        self.complete()
        self.chat.pump()
        self.assertEqual(self.sent, [(101, "private final")])

    def test_uncertain_start_after_restart_uses_paged_history_and_never_resubmits(self):
        def lost(params):
            raise RuntimeError("lost reply")

        self.rpc.responses["turn/start"] = lost
        with self.assertRaises(RuntimeError):
            self.chat.submit(101, 8, "delivered")
        client = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.rpc.thread["historyMode"] = "paginated"

        def history(params):
            self.assertEqual(params["itemsView"], "full")
            if not params.get("cursor"):
                return {"data": [dict(id="local", status="completed", items=[])],
                        "nextCursor": "earlier"}
            return {"data": [dict(id="missed", status="completed", items=[
                dict(type="userMessage", clientId=client),
                dict(type="agentMessage", phase="final_answer", text="safe")])],
                "nextCursor": None}

        self.rpc.responses["thread/turns/list"] = history
        app = self.connect()
        app.submit(101, 8, "delivered")
        app.pump()
        app.pump()
        self.assertEqual(self.sent, [(101, "safe")])
        self.assertEqual(sum(m == "turn/start" for m, _ in self.rpc.calls), 1)

    def test_changed_binding_stops_multipart_delivery_and_never_retargets_a_reply(self):
        def move(chat, text):
            self.bindings[chat] = "replacement"
            return self.deliver(chat, text)

        app = self.connect(send=move)
        app.submit(101, 12, "message")
        self.complete(text="x" * 4100)
        app.pump()
        with self.assertRaises(PermissionError):
            self.connect().submit(101, 12, "message")
        self.assertEqual(self.sent, [(101, "x" * 4096)])

    def test_control_uses_current_paginated_turn_and_denies_an_unconfirmed_switch(self):
        self.busy()
        self.rpc.thread.update(historyMode="paginated", turns=[])
        current = dict(id="p1", status="inProgress", items=[])
        self.rpc.responses["thread/turns/list"] = lambda p: {"data": [current]}
        self.rpc.responses["turn/interrupt"] = lambda p: {}
        self.chat.submit(101, 30, "/stop")
        self.assertEqual(self.rpc.calls[-1], ("turn/interrupt",
                                              {"threadId": "pinned", "turnId": "p1"}))
        self.rpc.responses["thread/turns/list"] = lambda p: {"data": []}
        with self.assertRaises(PermissionError):
            self.chat.submit(101, 31, "/stop")

    def complete(self, turn="t1", thread="pinned", text="private final", status="completed"):
        items = [] if text is None else [dict(type="agentMessage", phase="final_answer", text=text)]
        self.rpc.events.append(dict(method="turn/completed", params=dict(
            threadId=thread, turn=dict(id=turn, status=status, items=items))))

    def test_revoked_joined_group_cannot_stop_a_private_completion(self):
        self.rpc.thread["id"] = "group"
        self.bindings[-22] = "group"
        self.chat.submit(-22, 1, "group")
        self.rpc.thread["id"] = "pinned"
        self.chat.submit(101, 2, "private")
        del self.bindings[-22]
        self.complete(thread="group", text="withheld")
        self.complete()
        self.chat.pump()
        self.assertEqual(self.sent, [(101, "private final")])

    def test_denial_during_history_page_does_not_starve_live_dm(self):
        self.rpc.thread.update(id="group", historyMode="paginated")
        self.bindings[-22] = "group"
        self.chat.submit(-22, 1, "group")
        self.rpc.thread.update(id="pinned", historyMode="legacy")
        self.chat.submit(101, 2, "private")
        del self.bindings[-22]
        self.complete()
        self.chat.pump()
        self.assertEqual(self.sent, [(101, "private final")])

    def test_a_final_item_cannot_win_before_success_or_survive_interruption(self):
        self.chat.submit(101, 1, "first")
        self.item(text="early")
        self.chat.pump()
        self.assertEqual(self.sent, [])
        self.complete(text="actual")
        self.chat.pump()
        self.rpc.responses["turn/start"] = lambda p: {
            "turn": dict(id="t2", status="inProgress", items=[])}
        self.chat.submit(101, 2, "next")
        self.item("t2", text="never delivered")
        self.complete("t2", status="interrupted")
        self.chat.pump()
        self.assertEqual(self.sent, [(101, "actual")])

    def test_resume_selects_the_last_explicit_final_even_when_a_tool_follows(self):
        self.chat.submit(101, 1, "hello")
        self.rpc.thread["turns"] = [dict(id="t1", status="completed", items=[
            dict(type="agentMessage", phase="final_answer", text="superseded"),
            dict(type="agentMessage", phase="final_answer", text="authoritative"),
            dict(type="commandExecution", text="tool")])]
        self.connect().pump()
        self.connect().pump()
        self.assertEqual(self.sent, [(101, "authoritative")])

    def test_empty_completion_recovers_queued_and_bound_turns_beyond_first_page(self):
        self.chat.submit(101, 1, "direct")
        self.busy()
        self.chat.submit(101, 2, "queue")
        client = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.complete("t1", text=None)
        self.complete("later", text=None)
        pages = []

        def page(params):
            pages.append(params.get("cursor"))
            if not params.get("cursor"):
                return dict(data=[dict(id="local", status="completed", items=[
                    dict(type="agentMessage", phase="final_answer", text="unrelated")])],
                            nextCursor="older")
            return dict(data=[
                dict(id="t1", status="completed", items=[
                    dict(type="agentMessage", phase="final_answer", text="direct answer")]),
                dict(id="later", status="completed", items=[
                    dict(type="userMessage", clientId=client),
                    dict(type="agentMessage", phase="final_answer", text="queued answer")])],
                nextCursor=None)

        self.rpc.responses["thread/turns/list"] = page
        self.chat.pump()
        self.assertEqual(pages, [None])
        self.chat.pump()
        self.chat.pump()
        self.assertEqual(pages, [None, "older"])
        self.assertEqual(self.sent, [(101, "direct answer"), (101, "queued answer")])

    def test_queued_completion_restarts_history_scan_after_reconnect_scan_ended(self):
        self.busy()
        self.rpc.thread["historyMode"] = "paginated"
        self.chat.submit(101, 5, "queued")
        client = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.rpc.responses["thread/turns/list"] = lambda p: dict(data=[], nextCursor=None)
        fresh = self.connect()
        fresh.pump()
        self.complete("q", text=None)
        self.rpc.responses["thread/turns/list"] = lambda p: dict(data=[
            dict(id="q", status="completed", items=[
                dict(type="userMessage", clientId=client),
                dict(type="agentMessage", phase="final_answer", text="ok")])], nextCursor=None)
        fresh.pump()
        self.assertEqual(self.sent, [(101, "ok")])

    def test_interrupted_control_selection_requires_fresh_command_for_later_turn(self):
        self.busy()
        self.rpc.responses["turn/interrupt"] = lambda p: {}
        self.rpc.responses["turn/steer"] = lambda p: {"turnId": p["expectedTurnId"]}
        for number, command in enumerate(("/stop", "/steer redirect"), 10):
            def lost(*args, **kwargs):
                raise RuntimeError("lost selection")

            server = self.rpc
            class Interrupted(Server):
                def call(self, method, params, timeout=15):
                    result = server.call(method, params)
                    if method == "thread/resume":
                        lost()
                    return result

            app = NativeChat(Interrupted(), receipts=self.directory, verify=self.verify,
                             send=self.deliver)
            with self.assertRaises(RuntimeError):
                app.submit(101, number, command)
            self.rpc.thread["turns"][0]["id"] = f"later-{number}"
            with self.assertRaises(PermissionError):
                self.connect().submit(101, number, command)
        self.assertFalse(any(name.startswith("turn/") for name, _ in self.rpc.calls))

    def test_unconfirmed_mutation_is_surfaced_until_a_matching_receipt_exists(self):
        self.busy()

        def lost(params):
            raise RuntimeError("reply lost")

        self.rpc.responses["thread/queue/add"] = lost
        with self.assertRaises(RuntimeError):
            self.chat.submit(101, 9, "queued")
        client = self.rpc.calls[-1][1]["clientUserMessageId"]
        fresh = self.connect()
        with self.assertRaisesRegex(RuntimeError, "uncertain"):
            fresh.submit(101, 9, "queued")
        self.rpc.responses["thread/queue/list"] = lambda p: dict(
            data=[{"id": "accepted", "clientUserMessageId": client}], nextCursor=None)
        fresh.submit(101, 9, "queued")
        self.assertEqual(sum(m == "thread/queue/add" for m, _ in self.rpc.calls), 1)

    def test_interruption_before_dispatch_leaves_prepared_text_safe_to_replay_once(self):
        def interrupted(chat):
            if self.rpc.calls and self.rpc.calls[-1][0] == "thread/queue/list":
                raise RuntimeError("authority unavailable before RPC")
            return self.verify(chat)

        with self.assertRaises(RuntimeError):
            self.connect(verify=interrupted).submit(101, 30, "synthetic question")
        fresh = self.connect()
        fresh.submit(101, 30, "synthetic question")
        fresh.submit(101, 30, "synthetic question")
        self.assertEqual(sum(m == "turn/start" for m, _ in self.rpc.calls), 1)

    def test_completion_with_only_answer_still_needs_the_queued_client_in_history(self):
        self.busy()
        self.chat.submit(101, 5, "queued")
        client = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.complete("q", text="unattributed")
        self.rpc.responses["thread/turns/list"] = lambda p: dict(data=[
            dict(id="q", status="completed", items=[
                dict(type="userMessage", clientId=client),
                dict(type="agentMessage", phase="final_answer", text="confirmed")])],
                nextCursor=None)
        self.chat.pump()
        self.assertEqual(self.sent, [(101, "confirmed")])

    def test_public_parts_preserve_text_at_utf16_boundary(self):
        first = "a" * 4095
        self.assertEqual(list(parts(first + "🙂end")), [first, "🙂end"])
        self.assertEqual(list(parts("🙂" * 2048)), ["🙂" * 2048])

    def test_room_gets_one_unsplit_steered_final_for_the_original_update(self):
        deliveries = []

        def route(chat, update, answer):
            deliveries.append((chat, update, answer))
            return 701

        self.bindings[-22] = "pinned"
        room = self.connect(deliver=route)
        room.submit(-22, 80, "private synthetic question")
        self.busy()
        self.rpc.thread["turns"][0]["id"] = "t1"
        self.rpc.responses["turn/steer"] = lambda p: {"turnId": "t1"}
        room.submit(-22, 81, "/steer clarify")
        answer = "synthetic answer " + "🙂" * 5000
        self.complete(text=answer)
        room.pump()
        self.complete(text=answer)
        self.connect(deliver=route).pump()
        self.assertEqual(deliveries, [(-22, 80, answer)])
        self.assertEqual(self.sent, [])
        for path in self.directory.iterdir():
            self.assertNotIn(b"synthetic answer", path.read_bytes())
            self.assertNotIn(b"synthetic question", path.read_bytes())

    def test_invalid_room_receipt_is_uncertain_and_never_falls_back_to_send(self):
        attempts = []

        def route(chat, update, text):
            attempts.append(update)
            return True

        room = self.connect(deliver=route)
        room.submit(101, 72, "question")
        self.complete()
        with self.assertRaisesRegex(RuntimeError, "uncertain"):
            room.pump()
        self.complete()
        self.connect(deliver=route).pump()
        self.assertEqual(attempts, [72])
        self.assertEqual(self.sent, [])

    def test_queued_silent_handoff_recovered_once_without_a_fallback_message(self):
        self.busy()
        handoffs = []

        def route(chat, update, text):
            handoffs.append((chat, update, text))

        room = self.connect(deliver=route)
        room.submit(101, 45, "queue this")
        client = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.rpc.thread.update(status={"type": "idle"}, turns=[
            dict(id="later", status="completed", items=[
                dict(type="userMessage", clientId=client),
                dict(type="agentMessage", phase="final_answer", text="handoff")])])
        self.connect(deliver=route).pump()
        self.complete("later", text="handoff")
        self.connect(deliver=route).pump()
        self.connect().submit(101, 45, "queue this")
        self.assertEqual(handoffs, [(101, 45, "handoff")])
        self.assertEqual(self.sent, [])

    def test_service_status_and_login_guidance_stay_on_ordinary_send(self):
        routed = []
        room = self.connect(deliver=lambda *args: routed.append(args))
        room.submit(101, 31, "/status")
        room.submit(101, 32, "question")
        self.rpc.events.append(dict(method="turn/completed", params=dict(
            threadId="pinned", turn=dict(id="t1", status="failed", items=[],
                                         error=dict(codexErrorInfo="unauthorized")))))
        room.pump()
        self.assertEqual(routed, [])
        self.assertEqual(self.sent, [(101, "Codex is idle."),
                                     (101, "Sign in to Codex locally, then try again.")])

    def test_lost_room_delivery_never_retries_or_falls_back_after_restart(self):
        attempts = []

        def lost(chat, update, answer):
            attempts.append(update)
            raise TimeoutError("sensitive transport detail")

        room = self.connect(deliver=lost)
        room.submit(101, 1, "question")
        self.complete()
        with self.assertRaisesRegex(RuntimeError, "uncertain") as error:
            room.pump()
        self.assertNotIn("sensitive", str(error.exception))
        self.rpc.thread["turns"] = [dict(id="t1", status="completed", items=[
            dict(type="agentMessage", phase="final_answer", text="answer")])]
        self.connect(deliver=lost).submit(101, 2, "/status")
        self.assertEqual(attempts, [1])
        self.assertEqual(self.sent, [(101, "Codex is idle.")])

    def test_rebound_room_cannot_receive_an_answer_for_the_old_thread(self):
        routed = []
        room = self.connect(deliver=lambda *args: routed.append(args))
        room.submit(101, 42, "question")
        self.bindings[101] = "replacement"
        self.complete()
        room.pump()
        self.assertEqual((routed, self.sent), ([], []))

    def test_room_handoff_cannot_be_published_on_restart_without_delivery_callback(self):
        self.bindings[-22] = "pinned"
        self.connect(deliver=lambda *args: None).submit(-22, 51, "select a speaker")
        self.rpc.thread["turns"] = [dict(id="t1", status="completed", items=[
            dict(type="agentMessage", phase="final_answer", text="internal only")])]
        self.connect().pump()
        self.assertEqual(self.sent, [])

    def test_only_matching_room_can_resume_a_pending_handoff(self):
        self.bindings[-22] = "pinned"
        routed = []
        def room(digest):
            return self.connect(deliver=lambda *args: routed.append(args),
                                room_binding=lambda chat: digest)

        room("room-A").submit(-22, 80, "question")
        self.rpc.thread["turns"] = [dict(id="t1", status="completed", items=[
            dict(type="agentMessage", phase="final_answer", text="handoff")])]
        room(None).pump()
        room("room-B").pump()
        self.connect(room_binding=lambda chat: "room-A").pump()
        self.assertEqual((self.sent, routed), ([], []))
        room("room-A").pump()
        room("room-A").pump()
        self.assertEqual(routed, [(-22, 80, "handoff")])

    def test_legacy_group_steer_alone_cannot_claim_delivery_after_restart(self):
        import sqlite3
        from contextlib import closing

        self.bindings[-22] = "pinned"
        path = self.directory / "native-chat.sqlite"
        path.touch(mode=0o600)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE receipt(
                update_id INTEGER PRIMARY KEY, chat INTEGER, thread TEXT, client TEXT UNIQUE,
                turn TEXT, state TEXT, parts INTEGER, last_delivery INTEGER, mode TEXT)""")
            db.execute("INSERT INTO receipt VALUES (1,-22,'pinned','u','old','steered',0,NULL,'routed')")
        self.rpc.thread["turns"] = [dict(id="old", status="completed", items=[
            dict(type="agentMessage", phase="final_answer", text="withhold")])]
        routed = []
        self.connect(deliver=lambda *args: routed.append(args)).pump()
        self.assertEqual(routed, [])

    def test_legacy_dm_recovers_but_unknown_group_mode_and_lost_send_stay_withheld(self):
        import sqlite3
        from contextlib import closing

        self.bindings[-22] = "pinned"
        with closing(sqlite3.connect(self.directory / "native-chat.sqlite")) as db:
            (self.directory / "native-chat.sqlite").chmod(0o600)
            db.execute("""CREATE TABLE receipt(
                update_id INTEGER PRIMARY KEY, chat INTEGER, thread TEXT,
                client TEXT UNIQUE, turn TEXT, state TEXT DEFAULT 'waiting',
                parts INTEGER DEFAULT 0, last_delivery INTEGER)""")
            db.executemany("INSERT INTO receipt VALUES (?,?, 'pinned',?,?,?,0,NULL)", [
                (1, 101, "u1", "dm", "waiting"), (2, -22, "u2", "group", "waiting"),
                (3, 101, "u3", "lost", "sending"), (4, 101, "u4", "done", "sent")])
            db.commit()
        self.rpc.thread["turns"] = [dict(id=turn, status="completed", items=[
            dict(type="agentMessage", phase="final_answer", text=turn)])
            for turn in ("dm", "group", "lost", "done")]
        self.connect().pump()
        self.connect().pump()
        self.assertEqual(self.sent, [(101, "dm")])

    def test_room_steer_waits_for_queued_origin_and_restart_preserves_delivery(self):
        self.busy()
        self.bindings[-22] = "pinned"
        deliveries = []
        route = lambda *args: deliveries.append(args)
        app = self.connect(deliver=route)
        app.submit(-22, 80, "delegate this")
        queued = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.rpc.thread["turns"] = [dict(id="q", status="inProgress", items=[])]
        self.rpc.responses["turn/steer"] = lambda p: {"turnId": "q"}
        with self.assertRaises(PermissionError):
            app.submit(-22, 81, "/steer keep it short")
        self.rpc.thread["turns"][0]["items"].append(dict(type="userMessage", clientId=queued))
        app.submit(-22, 82, "/steer keep it short")
        steer = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.rpc.thread.update(status={"type": "idle"}, turns=[dict(
            id="q", status="completed", items=[
                dict(type="userMessage", clientId=queued),
                dict(type="userMessage", clientId=steer),
                dict(type="agentMessage", phase="final_answer", text="handoff")])])
        self.connect(deliver=route).pump()
        self.connect(deliver=route).pump()
        self.assertEqual(deliveries, [(-22, 80, "handoff")])

    def test_room_controls_reconcile_active_client_before_dispatch(self):
        self.busy()
        self.bindings[-22] = "pinned"
        binding = ["room-A"]
        app = self.connect(deliver=lambda *args: None, room_binding=lambda chat: binding[0])
        app.submit(-22, 80, "queued")
        queued = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.rpc.thread["turns"] = [dict(id="q", status="inProgress", items=[
            dict(type="userMessage", clientId=queued)])]
        binding[0] = "room-B"
        self.rpc.responses["turn/interrupt"] = lambda p: {}
        with self.assertRaises(PermissionError):
            app.submit(-22, 81, "/stop")
        with self.assertRaises(PermissionError):
            app.submit(-22, 80, "queued")
        self.assertNotIn("turn/interrupt", [method for method, _ in self.rpc.calls])

    def test_parts_can_reserve_utf16_units_for_each_speaker_label(self):
        self.assertEqual(list(parts("abc🙂cd", limit=4)), ["abc", "🙂cd"])
        self.assertEqual(list(parts("ab", 1)), ["a", "b"])
        for limit in (True, 0, -1, 4097, 1):
            with self.assertRaises(ValueError):
                list(parts("🙂", limit))

    def test_proven_pre_dispatch_deferral_recovers_exact_pm_final_and_id_once(self):
        self.bindings[-22] = "pinned"
        calls = []
        def route(chat, update, text):
            calls.append((chat, update, text))
            if len(calls) == 1:
                raise DeliveryDeferred()

        app = self.connect(deliver=route)
        app.submit(-22, 7, "plan")
        self.complete(text="verified handoff")
        with self.assertRaises(DeliveryDeferred):
            app.pump()
        self.rpc.thread["turns"] = [
            dict(id="unrelated", status="completed", items=[
                dict(type="agentMessage", phase="final_answer", text="other")]),
            dict(id="t1", status="completed", items=[
                dict(type="agentMessage", phase="final_answer", text="verified handoff")])]
        self.connect().pump()
        self.connect(deliver=route).pump()
        self.connect(deliver=route).pump()
        self.assertEqual(calls, [(-22, 7, "verified handoff")] * 2)
        self.assertEqual(self.sent, [])

    def test_live_steer_waits_for_original_client_in_paged_history(self):
        self.busy()
        deliveries = []
        app = self.connect(deliver=lambda *args: deliveries.append(args))
        app.submit(101, 80, "team question")
        original = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.rpc.thread["turns"] = [dict(id="q", status="inProgress", items=[])]
        self.rpc.responses["turn/steer"] = lambda p: {"turnId": "q"}
        app.submit(101, 81, "/steer clarify")
        steer = self.rpc.calls[-1][1]["clientUserMessageId"]
        self.complete("q", text="candidate")
        self.rpc.responses["thread/turns/list"] = lambda p: {"data": [
            dict(id="q", status="completed", items=[
                dict(type="userMessage", clientId=original),
                dict(type="userMessage", clientId=steer),
                dict(type="agentMessage", phase="final_answer", text="handoff")])]}
        app.pump()
        self.assertEqual(deliveries, [(101, 80, "handoff")])

    def test_mode_is_rechecked_after_last_thread_verification(self):
        self.bindings[-22] = "pinned"
        mode = ["enabled"]
        deliveries = []
        checking = []

        def verify(chat):
            if checking:
                mode[0] = None
            return self.verify(chat)

        app = self.connect(deliver=lambda *args: deliveries.append(args), verify=verify,
                           room_binding=lambda chat: mode[0])
        app.submit(-22, 9, "incoming")
        checking.append(True)
        self.complete(text="internal")
        app.pump()
        self.assertEqual(deliveries, [])
