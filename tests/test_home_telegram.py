"""Run the real foreground listener on synthetic local and wire observations."""

from collections import deque
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import UUID

from homecore.telegram.home_telegram import run
from homecore.telegram.managed import ManagerHTTP
from tests.test_telegram import TOKEN, Wire, update


class Telegram(Wire):
    def __init__(self):
        super().__init__()
        self.sent = []
        self.lose_rotation = True
        self.members = [101, 900]
        self.child = dict(id=801, username="DemoPMBot", first_name="Demo PM", is_bot=True)
        self.group = dict(id=-10, type="group")

    def getresponse(self):
        _, _, path, _, payload = self.requests[-1]
        method = path.split("/")[-1]
        if method == "replaceManagedBotToken":
            if self.lose_rotation:
                self.responses.append(ConnectionResetError("lost receipt"))
            else:
                self.succeed("801:fake-new")
        elif method == "setMyName":
            self.succeed(True)
        elif method == "getManagedBotToken":
            self.succeed("801:fake-child")
        elif method == "getMe" and "801:" in path:
            self.succeed(self.child)
        elif method == "getChat":
            self.succeed(self.group)
        elif method == "getChatMember":
            user = payload["user_id"]
            self.succeed(dict(user=dict(id=user, is_bot=user != 101),
                              status="member" if user in self.members else "left"))
        elif method == "getChatMemberCount":
            self.succeed(len(self.members))
        elif method == "sendMessage":
            self.sent.append((path, payload))
            chat = self.group if payload["chat_id"] < 0 else dict(id=101, type="private")
            self.succeed(dict(chat=chat, text=payload["text"], message_id=100 + len(self.sent)))
        if method != "getUpdates":
            self.responses.insert(0, self.responses.pop())
        return super().getresponse()


class Codex:
    def __init__(self, pins):
        self.calls = []
        self.on_read = lambda: None
        self.events = deque()
        self.threads = {p["thread_id"]: dict(id=p["thread_id"], cwd=p["cwd"],
                        status=dict(type="idle"), turns=[]) for p in pins}

    def call(self, method, params):
        self.calls.append((method, params))
        thread = self.threads[params["threadId"]]
        if method in ("thread/read", "thread/resume"):
            self.on_read()
            return {"thread": thread}
        if method == "thread/queue/list":
            return {"data": []}
        if method == "turn/start":
            turn = dict(id="turn-" + str(len(self.calls)), status="inProgress",
                        items=[dict(type="userMessage", clientId=params["clientUserMessageId"])])
            thread.update(status=dict(type="active"), turns=[turn])
            return {"turn": turn}
        if method == "thread/queue/add":
            return dict(queuedSubmission=dict(clientUserMessageId=params["clientUserMessageId"]))
        if method == "turn/steer":
            return dict(turnId=thread["turns"][-1]["id"])
        if method == "turn/interrupt":
            return {}
        raise AssertionError(method)

    def close(self):
        pass

    def event(self, timeout):
        return self.events.popleft() if self.events else None


class HostTests(unittest.TestCase):
    def setUp(self):
        cache = Path(__file__).resolve().parents[1] / ".cache"
        cache.mkdir(exist_ok=True)
        tmp = TemporaryDirectory(dir=cache)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.private = self.root / "homecore/telegram/.data"
        self.private.mkdir(mode=0o700, parents=True)
        self.private.parent.chmod(0o755)
        self.private.parent.parent.chmod(0o755)
        (self.private / "receipts").mkdir(mode=0o700)
        self.cursor = self.private / "offsets/telegram-900.offset"
        self.cursor.parent.mkdir(mode=0o700, parents=True)
        self.cursor.touch(mode=0o600)
        self.cursor.write_text("51")
        self.argv = ["codex"]
        self.home = dict(pane="w1:p1", terminal="term1", cwd=str(self.root),
                         pid=71, start="Mon 10:20", executable="/opt/codex",
                         thread_id=str(UUID(int=1)))
        self.config = dict(owner=101, bot="900", username="ManagerBot", listener="w1:p2",
                           home=self.home, groups=[])
        self.wire = Telegram()
        self.project = self.root / "demo"
        self.project.mkdir()
        self.pm = dict(self.home, pane="w2:p1", terminal="term2", cwd=str(self.project),
                       pid=72, thread_id=str(UUID(int=2)))
        self.group = dict(chat=-10, project="demo", pm="lead", revision=1, pin=self.pm, roster={})
        self.registry = self.root / "projects/demo/registry.json"
        self.registry.parent.mkdir(mode=0o700, parents=True)
        self.registry.touch(mode=0o600)
        self.lifecycle("active")
        self.wire.succeed(dict(id=900, username="ManagerBot", is_bot=True, can_manage_bots=True))
        self.manager = ManagerHTTP(TOKEN, bot_id="900", transport=self.wire)
        self.expert = dict(self.pm, pane="w2:p2", terminal="term3", pid=73, thread_id=str(UUID(int=3)))
        self.rpc = Codex([self.home, self.pm])
        self.speaker = Codex([self.expert])

    def lifecycle(self, status):
        self.registry.write_text(json.dumps(dict(project_id="demo", location=str(self.project),
                                                 status=status)))

    def group_event(self, text, number=51):
        event = update(number, text)
        event["message"]["chat"] = dict(self.wire.group)
        return event

    def save(self):
        path = self.private / "bindings.json"
        path.touch(mode=0o600)
        path.write_text(json.dumps(self.config))

    def listen(self, count=1, *, rpc_factory=None):
        ticks = iter([False] * count + [True])
        run(self.manager, root=self.root, rpc=self.rpc, stop=lambda: next(ticks),
            command=self.herdr, rpc_factory=rpc_factory or (lambda: self.speaker),
            process=lambda pid: ("Mon 10:20", "/opt/codex"))

    def herdr(self, *args):
        if args == ("workspace", "get", "w1"):
            return dict(workspace=dict(workspace_id="w1", label="Home"))
        if args == ("pane", "list", "--workspace", "w1"):
            return dict(panes=[dict(workspace_id="w1", pane_id="w1:p1", terminal_id="term1",
                                    label="Home", cwd=str(self.root), agent="codex")])
        if args == ("workspace", "get", "w2"):
            return dict(workspace=dict(workspace_id="w2", label="Home/demo"))
        if args == ("pane", "list", "--workspace", "w2"):
            return dict(panes=[dict(workspace_id="w2", pane_id="w2:p1", terminal_id="term2",
                                    label="PM: lead", cwd=str(self.project), agent="codex", tab_id="w2:t1"),
                               dict(workspace_id="w2", pane_id="w2:p2", terminal_id="term3",
                                    label="Specialist: kai", cwd=str(self.project),
                                    agent="codex", tab_id="w2:t2")])
        if args[:3] == ("pane", "process-info", "--pane"):
            pid = os.getpid() if args[3] == "w1:p2" else {"w1:p1": 71, "w2:p1": 72, "w2:p2": 73}[args[3]]
            return dict(process_info=dict(pane_id=args[3], shell_pid=10,
                        foreground_process_group_id=pid, foreground_processes=[
                            dict(pid=pid, name="codex", cwd=str(self.project if pid in (72, 73) else self.root), argv=self.argv)]))
        raise AssertionError(args)

    def test_linked_source_ancestor_blocks_listener_before_receipt_creation(self):
        self.save()
        source = self.private.parent
        target = source.rename(self.root / "redirect")
        source.symlink_to(target)
        with self.assertRaises(OSError):
            self.listen()
        self.assertFalse(list((target / ".data/receipts").iterdir()))
        self.assertFalse(self.rpc.calls)

    def test_management_refuses_exposed_receipts_parent(self):
        from types import SimpleNamespace
        from homecore.telegram.managed import ManagedBots

        self.private.chmod(0o755)
        with self.assertRaises(PermissionError):
            ManagedBots(self.manager, SimpleNamespace(root=self.root)).close()
        self.assertFalse((self.private / "receipts/managed.sqlite").exists())

    def test_owner_dm_starts_only_on_existing_home_thread_and_advances_original_cursor(self):
        self.save()
        self.wire.succeed([update(text="private question")])
        self.listen()
        self.assertEqual([m for m, _ in self.rpc.calls],
                         ["thread/read", "thread/resume", "thread/queue/list", "turn/start"])
        start = self.rpc.calls[-1][1]
        self.assertEqual(start["threadId"], self.home["thread_id"])
        self.assertEqual(start["input"][0]["text"], "private question")
        self.assertEqual(self.cursor.read_text(), "52")
        for name in ("managed.sqlite", "native-chat.sqlite"):
            path = self.private / "receipts" / name
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_group_pm_final_recovered_only_to_origin_without_private_reply_context(self):
        self.config["groups"].append(self.group)
        self.save()
        self.wire.succeed([self.group_event("/ask@ManagerBot public question")])
        self.listen()
        method, call = self.rpc.calls[-1]
        self.assertEqual((method, call["threadId"]), ("turn/start", self.pm["thread_id"]))
        self.assertIn("public question", call["input"][0]["text"])
        turn = self.rpc.threads[self.pm["thread_id"]]["turns"][0]
        turn.update(status="completed")
        turn["items"].append(dict(type="agentMessage", phase="final_answer", text="public answer"))
        self.wire.succeed([])
        self.listen()
        self.assertEqual([(p["chat_id"], p["text"]) for _, p in self.wire.sent],
                         [(-10, "[PM] public answer")])

    def test_recovered_project_answer_reaches_connected_wiki(self):
        wiki = self.root / "wiki"
        env = dict(PATH=os.environ["PATH"], TMPDIR=str(self.root),
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

        def command(*args, body=""):
            result = subprocess.run(args, input=body, text=True, env=env, capture_output=True,
                                    cwd=Path(__file__).resolve().parents[1], timeout=30)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            return result.stdout.strip()

        def cli(action, *args, body=""):
            return command(sys.executable, "-B", "-m", "homecore.wiki", action, wiki, *args, body=body)

        original = self.root / "original"
        command("git", "init", "-q", "-b", "main", original)
        for decision in ("Owner chose South at r1.", "Owner replaced South with North at r2."):
            (original / "plan.md").write_text(decision + "\n")
            command("git", "-C", original, "add", "plan.md")
            command("git", "-C", original, "-c", "user.name=Demo", "-c", "user.email=pm@example.invalid",
                    "commit", "-qm", "Update route")
        project = Path(json.loads(self.registry.read_text())["location"])
        command("git", "clone", "-q", "--no-local", original, project)
        revision = command("git", "-C", project, "rev-parse", "HEAD")
        self.assertEqual("Owner chose South at r1.", command("git", "-C", project, "show", "HEAD^:plan.md"))
        answer = command("git", "-C", project, "show", revision + ":plan.md")

        self.config["groups"].append(self.group)
        self.save()
        self.wire.succeed([self.group_event("/ask@ManagerBot Which route?")])
        self.listen()
        turn = self.rpc.threads[self.pm["thread_id"]]["turns"][0]
        turn.update(status="completed")
        turn["items"].append(dict(type="agentMessage", phase="final_answer", text=answer))
        self.wire.succeed([])
        self.listen()
        reply = self.wire.sent[-1][1]["text"]
        self.assertEqual("[PM] Owner replaced South with North at r2.", reply)

        cli("init")
        source = "project://demo/plan.md"
        item = cli("submit", "route.md", body=f"{reply}\n{source}@{revision}")
        base = command("git", "-C", wiki, "rev-parse", "HEAD")
        proposal = command("git", "-C", wiki, "show", f"{base}:{item}")
        self.assertIn(f"{source}@{revision}", proposal)
        metadata = f"---\ntype: route\nsources:\n  - resource: {source}\n    x-home-revision: {revision}\n---\n"
        (wiki / "pages/route.md").write_text(metadata + f"# Route\n{proposal.splitlines()[0]} [Change](change.md)\n")
        (wiki / "pages/change.md").write_text(
            metadata + f"# Change\n[Plan]({source}) supersedes South. See [Route](/pages/route.md).\n")
        with (wiki / "index.md").open("a") as index:
            index.write("[Route](pages/route.md) [Change](pages/change.md)\n")
        command("git", "-C", wiki, "add", "pages", "index.md")
        cli("check")
        tree = command("git", "-C", wiki, "write-tree")
        commit = cli("curate", item, "accept", "--base", base, "--tree", tree, "--source", f"{source}@{revision}")
        self.assertIn("North at r2", command("git", "-C", wiki, "show", commit + ":pages/route.md"))
        self.assertIn(f"{source}@{revision}", command("git", "-C", wiki, "show", commit + ":log.md"))
        self.assertEqual("", cli("pending"))
        cli("check")

    def enroll(self):
        self.group["roster"]["design"] = dict(agent_id="kai", description="Design",
                                               assignment="chart-1", pin=self.expert)
        self.config["groups"].append(self.group)
        self.save()

    def assert_unsent_control_expires(self, control, method, turn_key):
        self.enroll()
        for number, text in enumerate(("@design first", "@design next"), 51):
            self.wire.succeed([self.group_event(text, number)])
        self.listen(2)
        thread = self.speaker.threads[self.expert["thread_id"]]
        first, = thread["turns"]
        queued, = [p["clientUserMessageId"] for m, p in self.speaker.calls if m == "thread/queue/add"]

        def unavailable():
            raise RuntimeError("Speaker proxy offline")

        event = self.group_event("@design " + control, 53)
        self.wire.succeed([event])
        with self.assertRaisesRegex(RuntimeError, "proxy offline"):
            self.listen(rpc_factory=unavailable)
        self.assertEqual(self.cursor.read_text(), "53")

        first["status"] = "completed"
        thread["turns"].append(dict(id="second", status="inProgress", items=[
            dict(type="userMessage", clientId=queued)]))
        self.wire.succeed([event])
        self.listen()
        self.assertEqual(self.cursor.read_text(), "54")
        self.assertNotIn(method, [m for m, _ in self.speaker.calls])

        self.wire.succeed([self.group_event("@design " + control, 54)])
        self.listen()
        self.assertEqual([p[turn_key] for m, p in self.speaker.calls if m == method], ["second"])

    def test_unsent_stop_does_not_interrupt_next_turn_on_restart(self):
        self.assert_unsent_control_expires("/stop", "turn/interrupt", "turnId")

    def test_unsent_steer_does_not_redirect_next_turn_on_restart(self):
        self.assert_unsent_control_expires("/steer change", "turn/steer", "expectedTurnId")

    def test_interrupted_group_read_resumes_only_unsent_ordinary_input(self):
        self.enroll()
        def offline():
            raise RuntimeError("offline")
        for number, text in enumerate(("question", "@design chart?", "/stop"), 51):
            event = self.group_event(text, number)
            self.rpc.on_read = self.speaker.on_read = offline
            self.wire.succeed([event])
            with self.assertRaises(RuntimeError):
                self.listen()
            self.assertEqual(self.cursor.read_text(), str(number))
            self.rpc.on_read = self.speaker.on_read = lambda: None
            self.wire.succeed([event])
            self.listen()
        for client in (self.rpc, self.speaker):
            self.assertEqual([m for m, _ in client.calls if m.startswith("turn/")], ["turn/start"])
        self.assertEqual(self.cursor.read_text(), "54")

    def test_reassigned_speaker_cannot_claim_previous_turn_or_final(self):
        self.enroll()
        self.wire.succeed([self.group_event("@design review")])
        self.listen()
        self.group["revision"] += 1
        self.save()
        for number, text in enumerate(("@design /steer summarize", "@design /stop"), 52):
            self.wire.succeed([self.group_event(text, number)])
        self.listen(2)
        turn = self.speaker.threads[self.expert["thread_id"]]["turns"][0]
        turn.update(status="completed")
        turn["items"].append(dict(type="agentMessage", phase="final_answer", text="old"))
        self.wire.succeed([])
        self.listen()
        self.assertEqual([m for m, _ in self.speaker.calls if m.startswith("turn/")], ["turn/start"])
        self.assertFalse(self.wire.sent)

    def test_team_directed_speaker_and_reply_after_restart_use_only_verified_recipient(self):
        self.enroll()
        self.wire.succeed([self.group_event("/team")])
        self.wire.succeed([self.group_event("@design layout?", 52)])
        self.listen(2)
        self.assertIn("@design — Design", self.wire.sent[0][1]["text"])
        method, call = self.speaker.calls[-1]
        self.assertEqual((method, call["threadId"]), ("turn/start", self.expert["thread_id"]))
        self.assertEqual(call["input"][0]["text"], "layout?")
        thread = self.speaker.threads[self.expert["thread_id"]]
        thread["status"] = dict(type="idle")
        turn = thread["turns"][0]
        turn.update(status="completed")
        turn["items"].append(dict(type="agentMessage", phase="final_answer", text="grid"))
        self.wire.succeed([])
        self.listen()
        self.assertEqual(self.wire.sent[-1][1]["text"], "[Design] grid")
        for number, sender, message in [(53, 901, 102), (54, 900, 999), (55, 900, 102)]:
            event = self.group_event("more", number)
            event["message"]["reply_to_message"] = {
                "message_id": message, "from": dict(id=sender, is_bot=True), "text": "private context"}
            self.wire.succeed([event])
        self.listen(3)
        self.assertEqual([p["input"][0]["text"] for m, p in self.speaker.calls if m == "turn/start"],
                         ["layout?", "more"])
        self.assertFalse(self.rpc.calls)

    def test_ambiguous_bindings_are_refused_before_polling_even_for_other_routes(self):
        from copy import deepcopy
        self.enroll()
        original = deepcopy(self.config)
        for field, value in (("thread_id", self.home["thread_id"]), ("terminal", "term2"),
                             ("pid", 72), ("pane", "w2:p1"), ("thread_id", "guess")):
            self.config = deepcopy(original)
            self.config["groups"][0]["roster"]["design"]["pin"][field] = value
            self.save()
            with self.subTest(field=field), self.assertRaises(PermissionError):
                self.listen(0)
        for role, agent in (("pm", "kai"), ("dots", "kai"), ("home", "home"),
                            ("managerbot", "kai"), ("design", "lead"), ("research", "dots")):
            self.config = deepcopy(original)
            roles = self.config["groups"][0]["roster"]
            roles[role] = dict(roles.pop("design"), agent_id=agent)
            self.save()
            with self.subTest(role=role), self.assertRaises(PermissionError):
                self.listen(0)
        for field in ("chat", "project", "pm"):
            self.config = deepcopy(original)
            second = dict(self.group, chat=-20, project="other", pm="other", roster={},
                          pin=dict(self.pm, pid=74, pane="w3:p1", terminal="term4",
                                   cwd=str(self.root / "other"), thread_id=str(UUID(int=4))))
            second[field] = self.group[field]
            self.config["groups"].append(second)
            self.save()
            with self.subTest(field=field), self.assertRaises(PermissionError):
                self.listen(0)
        self.assertEqual(len(self.wire.requests), 1)

    def test_dm_and_group_busy_input_queues_controls_only_on_explicit_updates(self):
        self.config["groups"].append(self.group)
        self.save()
        number = 51
        for event, pin in ((lambda text, n: update(n, text), self.home), (self.group_event, self.pm)):
            for text in ("first", "next", "/steer detail", "/stop", "/confirm demo 1", "/align demo"):
                self.wire.succeed([event(text, number)])
                number += 1
        self.listen(12)
        for pin in (self.home, self.pm):
            effects = [(m, p) for m, p in self.rpc.calls if p["threadId"] == pin["thread_id"]
                       and m not in ("thread/read", "thread/resume", "thread/queue/list")]
            self.assertEqual([m for m, _ in effects],
                             ["turn/start", "thread/queue/add", "turn/steer", "turn/interrupt"])
            self.assertIn("next", effects[1][1]["input"][0]["text"])
            self.assertEqual(effects[2][1]["input"][0]["text"], "detail")
            self.assertEqual(effects[2][1]["expectedTurnId"], effects[3][1]["turnId"])
        self.assertFalse(self.wire.sent)

    def test_changed_audience_after_ingress_prevents_control_before_interrupt(self):
        self.config["groups"].append(self.group)
        self.save()
        thread = self.rpc.threads[self.pm["thread_id"]]
        thread.update(status=dict(type="active"), turns=[dict(id="current", status="inProgress", items=[])])
        self.rpc.on_read = lambda: self.wire.members.append(777)
        self.wire.succeed([self.group_event("/stop")])
        self.listen()
        self.assertNotIn("turn/interrupt", [m for m, _ in self.rpc.calls])

    def test_resumed_wrong_directory_cannot_take_prompt_or_history(self):
        self.save()
        def moved():
            if self.rpc.calls[-1][0] == "thread/resume":
                self.rpc.threads[self.home["thread_id"]]["cwd"] = str(self.project)
        self.rpc.on_read = moved
        self.wire.succeed([update()])
        self.listen()
        self.assertNotIn("turn/start", [m for m, _ in self.rpc.calls])

    def test_bound_child_is_verified_on_group_delivery_and_cannot_fall_back(self):
        self.group["managed"] = dict(id=801, username="DemoPMBot")
        self.config["groups"].append(self.group)
        self.save()
        self.wire.members.append(801)
        self.wire.succeed([self.group_event("/team")])
        self.listen()
        self.assertEqual(self.wire.sent[0][0], "/bot801:fake-child/sendMessage")
        self.wire.child["id"] = 802
        self.wire.succeed([self.group_event("/team", 52)])
        self.listen()
        self.assertEqual(len(self.wire.sent), 1)
        self.assertFalse(self.rpc.calls)

    def test_missing_cursor_blocks_provisioning_before_manager_lookup(self):
        from unittest.mock import patch
        from homecore.telegram.provision_telegram import run as provision

        self.group["managed"] = dict(username="DemoPMBot", name="Demo PM", after_update_id=50)
        self.config["groups"].append(self.group)
        self.save()
        self.cursor.unlink()
        with patch("homecore.telegram.home_telegram.keychain", side_effect=AssertionError):
            with self.assertRaises(FileNotFoundError):
                provision(["demo", "--create", "--apply"], root=self.root,
                          prompt=lambda phrase: phrase.splitlines()[-1])
        self.assertFalse(self.cursor.exists())

    def test_only_matching_fresh_owner_creation_binds_one_child_across_restart(self):
        from homecore.telegram.provision_telegram import run as provision

        self.group["managed"] = dict(username="DemoPMBot", name="Demo PM", after_update_id=50)
        self.config["groups"].append(self.group)
        self.save()
        def issue():
            return provision(["demo", "--create", "--apply"], root=self.root,
                             prompt=lambda phrase: phrase.splitlines()[-1], manager=self.manager)
        self.assertEqual(issue(), "https://t.me/newbot/ManagerBot/DemoPMBot?name=Demo+PM")
        with self.assertRaises(PermissionError):
            issue()
        provision(["demo", "--attest", "--apply"], root=self.root,
                  prompt=lambda phrase: phrase.splitlines()[-1], manager=self.manager)
        self.wire.members.append(801)
        for number, user, username in ((51, 202, "DemoPMBot"), (52, 101, "OtherBot"), (53, 101, "DemoPMBot")):
            event = dict(update_id=number, managed_bot=dict(user=dict(id=user, is_bot=False),
                         bot=dict(self.wire.child, username=username)))
            self.wire.succeed([event])
        self.listen(3)
        self.assertEqual(sum(path.endswith("getManagedBotToken") for _, _, path, _, _ in
                             self.wire.requests), 1)
        self.cursor.write_text("53")
        self.wire.succeed([event])
        self.wire.succeed([self.group_event("/team", 54)])
        self.listen(2)
        self.assertEqual([path for path, _ in self.wire.sent], ["/bot801:fake-child/sendMessage"])
        self.assertEqual(self.cursor.read_text(), "55")

    def test_lost_rotation_blocks_new_operations_until_owner_reconciles_without_retry(self):
        from homecore.telegram.provision_telegram import run as provision
        from homecore.telegram.transport import TelegramError

        self.group["managed"] = dict(id=801, username="DemoPMBot")
        self.config["groups"].append(self.group)
        self.save()
        self.wire.members.append(801)
        def operate(*args):
            return provision(["demo", "--apply", *args], root=self.root,
                             prompt=lambda phrase: phrase.splitlines()[-1], manager=self.manager)

        with self.assertRaises(TelegramError):
            operate("--rotate", "--request", "r1")
        self.wire.lose_rotation = False
        for request in ("r1", "r2"):
            with self.assertRaises(PermissionError):
                operate("--rotate", "--request", request)
        self.wire.succeed([self.group_event("/team")])
        self.listen()
        self.assertFalse(self.wire.sent)
        operate("--settle", "r1")
        with self.assertRaises(PermissionError):
            operate("--rotate", "--request", "r1")
        operate("--name", "Design PM", "--request", "r3")
        with self.assertRaises(PermissionError):
            operate("--name", "Design PM", "--request", "r3")
        calls = [p.split("/")[-1] for _, _, p, _, _ in self.wire.requests]
        self.assertEqual(calls.count("replaceManagedBotToken"), 1)
        self.assertEqual(calls.count("setMyName"), 1)
        for path in self.private.rglob("*.sqlite"):
            self.assertNotIn(b"fake-child", path.read_bytes())

    def test_specialist_child_does_not_take_pm_identity_or_another_speakers_reply(self):
        self.enroll()
        self.group["managed"] = dict(id=801, username="DemoPMBot", agent_id="kai")
        self.save()
        self.wire.members.append(801)
        self.wire.succeed([self.group_event("/team")])
        self.wire.succeed([self.group_event("@design /status", 52)])
        self.listen(2)
        self.assertEqual([path for path, _ in self.wire.sent],
                         ["/bot900:synthetic-test-only/sendMessage", "/bot801:fake-child/sendMessage"])
        for number, sender in [(53, 900), (54, 801)]:
            event = self.group_event("explain", number)
            event["message"]["reply_to_message"] = {
                "message_id": 102, "from": dict(id=sender, is_bot=True)}
            self.wire.succeed([event])
        self.listen(2)
        self.assertEqual([m for m, _ in self.speaker.calls if m.startswith("turn/")], ["turn/start"])
        self.assertFalse(self.rpc.calls)

    def test_paused_project_loses_pending_final_and_controls_while_dm_continues(self):
        self.enroll()
        self.wire.succeed([self.group_event("group-only")])
        self.listen()
        turn = self.rpc.threads[self.pm["thread_id"]]["turns"][0]
        turn.update(status="completed")
        turn["items"].append(dict(type="agentMessage", phase="final_answer", text="withheld"))
        self.lifecycle("paused")
        for event in (self.group_event("/stop", 52), self.group_event("@design /steer go", 53),
                      update(54, "private-only"), update(54, "private-only")):
            self.wire.succeed([event])
        self.listen(4)
        self.assertEqual([p["threadId"] for m, p in self.rpc.calls if m.startswith("turn/")],
                         [self.pm["thread_id"], self.home["thread_id"]])
        self.assertFalse(self.speaker.calls)
        self.assertFalse(self.wire.sent)
        self.assertEqual(self.cursor.read_text(), "55")
        for path in self.private.rglob("*.sqlite"):
            for body in (b"group-only", b"private-only", b"withheld"):
                self.assertNotIn(body, path.read_bytes())

    def test_stale_process_missing_pm_and_forwarded_input_do_not_capture_owner_dm(self):
        self.enroll()
        self.pm["start"] = "old process"
        self.save()
        self.wire.succeed([self.group_event("/team")])
        self.wire.succeed([self.group_event("@design hi", 52)])
        forwarded = update(53, "private")
        forwarded["message"]["forward_origin"] = {}
        self.wire.succeed([forwarded])
        self.wire.succeed([update(54, "ok")])
        self.listen(4)
        self.assertEqual([p["input"][0]["text"] for m, p in self.rpc.calls if m == "turn/start"], ["ok"])
        self.assertFalse(self.speaker.calls)
        self.assertFalse(self.wire.sent)

    def test_project_directory_reply_stays_in_the_group_without_a_turn(self):
        self.enroll()
        self.wire.succeed([self.group_event("/project")])
        self.listen()
        self.assertEqual([p["text"] for _, p in self.wire.sent], ["[PM] demo · lead"])
        self.assertFalse(self.rpc.calls)

    def test_pinned_id_in_resume_prompt_is_not_session_evidence(self):
        self.save()
        self.argv = ["codex", "resume", self.pm["thread_id"], self.home["thread_id"]]
        self.wire.succeed([update()])
        self.listen()
        self.assertFalse(self.rpc.calls)

    def test_explicit_resume_of_a_different_thread_cannot_be_treated_as_the_pinned_session(self):
        self.save()
        self.argv = ["codex", "resume", self.pm["thread_id"]]
        self.wire.succeed([update()])
        self.listen()
        self.assertFalse(self.rpc.calls)
