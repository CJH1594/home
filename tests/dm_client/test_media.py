import asyncio
import unittest

try:
    from tests.dm_client.chat import chat
except ImportError:
    raise unittest.SkipTest("requires the DM runtime")


async def answer(phone, peer, body):
    phone.send("status please")
    request = await peer.receive()
    await peer.reply(request, turn={"id": "a"})
    await peer.complete("a", body)


class Rendering(unittest.IsolatedAsyncioTestCase):
    async def test_one_rich_reply(self):
        async with chat() as (phone, peer):
            body = "# 결과\n\n**완료**\n\n|A|B|\n|---|---|\n|1|2|"
            await answer(phone, peer, body)
            self.assertEqual(await asyncio.wait_for(phone.answers.get(), 2), (7, body))
            self.assertEqual(phone.rich, [{"chat_id": 7, "rich_message": {"markdown": body}}])
            self.assertTrue(phone.attempts.empty())

    async def test_only_definitive_rejection_falls_back(self):
        for error in ("rejected", "timeout"):
            async with chat() as (phone, peer):
                phone.rich_error = error
                await answer(phone, peer, "**result**")
                if error == "rejected":
                    self.assertEqual(await asyncio.wait_for(phone.answers.get(), 2), (7, "**result**"))
                else:
                    await asyncio.wait_for(phone.rich_attempt.wait(), 1)
                self.assertEqual(len(phone.rich), 1)
                self.assertEqual(phone.attempts.empty(), error == "timeout")


class Attachments(unittest.IsolatedAsyncioTestCase):
    async def test_captioned_photo_and_document_share_existing_turn_rules(self):
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as root, patch(
                "homecore.telegram_dm_client.media.CACHE", Path(root)):
            async with chat() as (phone, peer):
                photo = dict(file_id="one", file_unique_id="one", width=40, height=40)
                phone.files["one"] = b"\xff\xd8\xffphoto"
                phone.send(None, photo=[photo], caption="봐줘")
                start = await peer.receive()
                self.assertEqual(start["method"], "turn/start")
                prompt, image = start["params"]["input"]
                self.assertEqual(prompt["text"], "봐줘")
                self.assertEqual(image["type"], "localImage")
                self.assertEqual(Path(image["path"]).read_bytes(), phone.files["one"])
                await peer.started("a")
                await peer.reply(start, turn={"id": "a"})
                for ext, data in (("pdf", b"%PDF-1.7"), ("html", b"<h1>Test</h1>")):
                    phone.files[ext] = data
                    phone.send(None, document=dict(file_id=ext, file_unique_id=ext,
                                                   file_name="../../secret." + ext))
                    steer = await peer.receive()
                    self.assertEqual(steer["method"], "turn/steer")
                    self.assertEqual(steer["params"]["expectedTurnId"], "a")
                    path = Path(steer["params"]["input"][0]["text"].splitlines()[-1])
                    self.assertTrue(path.is_relative_to(root))
                    self.assertEqual(path.read_bytes(), data)
                    await peer.reply(steer, turnId="a")

    async def test_wrong_sender_and_unsupported_format_never_reach_session(self):
        async with chat() as (phone, peer):
            phone.send(None, sender=8, photo=[dict(file_id="x", file_unique_id="x", width=1, height=1)])
            phone.send(None, document=dict(file_id="a", file_unique_id="a", file_name="foo.md"))
            phone.send("next")
            self.assertEqual((await peer.receive())["params"]["input"][0]["text"], "next")

    async def test_send_only_explicit_files_in_the_bound_project(self):
        from pathlib import Path
        import tempfile
        from tests.dm_client.phone import Phone
        from homecore.telegram_dm_client.media import upload

        phone = Phone()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            async with phone.bot:
                for name, body, method in [("시안.png", b"\x89PNG\r\n\x1a\nbody", "sendPhoto"),
                                           ("test.html", b"<html>ok", "sendDocument"),
                                           ("test.pdf", b"%PDF-1.6", "sendDocument")]:
                    file = root / name
                    file.write_bytes(body)
                    await upload(phone.bot, 7, root, file)
                    api, owner, parts = await asyncio.wait_for(phone.uploads.get(), 1)
                    self.assertEqual((api, owner), (method, 7))
                    self.assertEqual(next(iter(parts.values()))[:2], (name, body))
                (root / "linked.pdf").symlink_to(file)
                (root / "data.md").write_text("# no")
                for path in [root / "linked.pdf", root / "data.md", root.parent / "other.pdf"]:
                    with self.assertRaises((ValueError, PermissionError)):
                        await upload(phone.bot, 7, root, path)
                self.assertTrue(phone.uploads.empty())


class FinalOutputs(unittest.IsolatedAsyncioTestCase):
    async def test_only_final_outputs_once_after_start_or_steer(self):
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            pdf = root / "결과 (1).pdf"
            pdf.write_bytes(b"%PDF-1.7")
            html = root / "report.html"
            html.write_text("<html>ok</html>")
            photo = root / "photo.jpg"
            photo.write_bytes(b"\xff\xd8\xffphoto")
            source = root / "source.pdf"
            source.write_bytes(b"%PDF-reference")
            body = f"Done\n[참고](<{source}>)\n" + "\n".join(
                f"[결과물 · {p.name}](<{p}>)" for p in [pdf, html, photo, pdf])
            draft = root / "draft.html"
            draft.write_text("<html>draft</html>")
            for active in (None, "a"):
                async with chat(active=active, output_root=root) as (phone, peer):
                    phone.send("finish this")
                    request = await peer.receive()
                    if active:
                        await peer.reply(request, turnId="a")
                    else:
                        await peer.started("a")
                        await peer.reply(request, turn=dict(id="a"))
                    await peer.event("item/completed", turnId="a", item=dict(
                        type="agentMessage", id="early", phase="commentary",
                        text=f"[결과물 · draft.html](<{draft}>)"))
                    await peer.event("item/started", turnId="a", item=dict(
                        type="userMessage", id="terminal-steer", content=[dict(type="text", text="correction")]))
                    await peer.complete("a", body)
                    await peer.complete("a", body)
                    await asyncio.wait_for(phone.answers.get(), 2)
                    uploads = [await asyncio.wait_for(phone.uploads.get(), 2) for _ in range(3)]
                    self.assertEqual([next(iter(parts.values()))[0] for _, _, parts in uploads],
                                     [pdf.name, html.name, photo.name])
                # The chat context drains pending sends on exit.
                self.assertTrue(phone.uploads.empty())
                self.assertTrue(phone.answers.empty())

    async def test_terminal_only_and_unmarked_links_do_not_send_files(self):
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            pdf = root / "test.pdf"
            pdf.write_bytes(b"%PDF-1.7")
            async with chat(active="private", output_root=root) as (phone, peer):
                await peer.complete("private", f"[결과물 · test.pdf](<{pdf}>)")
                await (await peer.socket.ping())
                await answer(phone, peer, f"[reference](<{pdf}>)\n```\n[결과물 · test.pdf](<{pdf}>)\n```")
                await asyncio.wait_for(phone.answers.get(), 2)
                self.assertTrue(phone.uploads.empty())

    async def test_blocked_file_does_not_stop_remaining_outputs(self):
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            good = root / "ok.pdf"
            good.write_bytes(b"%PDF-ok")
            blocked = root / "wiki" / "private.pdf"
            blocked.parent.mkdir()
            blocked.write_bytes(b"%PDF-private")
            async with chat(output_root=root) as (phone, peer):
                await answer(phone, peer, f"[결과물 · private.pdf](<{blocked}>)\n[결과물 · ok.pdf](<{good}>)")
                await asyncio.wait_for(phone.answers.get(), 2)
                self.assertIn("unconfirmed", (await asyncio.wait_for(phone.answers.get(), 2))[1])
                _, _, parts = await asyncio.wait_for(phone.uploads.get(), 2)
                self.assertEqual(next(iter(parts.values()))[0], "ok.pdf")
                self.assertTrue(phone.uploads.empty())
