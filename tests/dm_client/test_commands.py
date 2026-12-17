import asyncio
import unittest

try:
    from tests.dm_client.chat import chat
    from tests.dm_client.test_controls import command, reply
    from tests.dm_client.test_requests import ask, reply as linked_reply, status_prompt
except ImportError:
    raise unittest.SkipTest("requires python-telegram-bot and websockets 15")


class Shortcuts(unittest.IsolatedAsyncioTestCase):
    async def test_skills_start_or_steer_with_the_original_arguments(self):
        for alias, skill in [('grill', 'grill-with-docs'), ('spec', 'to-spec'),
                             ('tickets', 'to-tickets'), ('implement', 'implement-spec'),
                             ('research', 'mattpocock-skills:research'), ('improve', 'mattpocock-skills:improve-codebase-architecture')]:
            active = None if alias == 'spec' else 'current'
            async with chat(active=active) as (phone, peer):
                command(phone, '/' + alias, sender=9)
                command(phone, '/' + alias, chat=dict(id=-1, type='group', title='group'))
                args = ' 1번부터 5번까지\n두  줄' if active else ''
                command(phone, '/' + alias + '@bot42' + args)
                request = await peer.receive()
                self.assertEqual(request['method'], 'turn/steer' if active else 'turn/start')
                self.assertEqual(request['params'].get('expectedTurnId'), active)
                self.assertEqual(request['params']['input'], [
                    dict(type='text', text='$' + skill + args)])
                if active:
                    await peer.reply(request, turnId=active)
                else:
                    await peer.started('current')
                    await peer.reply(request, turn=dict(id='current'))
                await peer.complete('current', 'finished')
                self.assertEqual(await reply(phone), 'finished')

    async def test_delayed_shortcut_targets_the_turn_at_dispatch(self):
        async with chat(active="first") as (phone, peer):
            phone.send("still working")
            pending = await peer.receive()
            phone.polling.clear()
            command(phone, "/implement 2")
            await asyncio.wait_for(phone.polling.wait(), 1)
            await peer.complete("first", "original")
            await peer.started("second")
            await peer.reply(pending, turnId="first")
            request = await peer.receive()
            self.assertEqual(request["method"], "turn/steer")
            self.assertEqual(request["params"]["expectedTurnId"], "second")
            self.assertEqual(request["params"]["input"], [dict(type="text", text="$implement-spec 2")])
            await peer.reply(request, turnId="second")
            await peer.complete("second", "replacement")
            self.assertEqual([await reply(phone), await reply(phone)], ["original", "replacement"])

    async def test_linked_answer_cannot_launch_implementation(self):
        async with chat(active="a") as (phone, peer):
            await ask(peer, "tool/requestUserInput", questions=[
                dict(id="choice", header="Input", question="Command approval example?", isOther=True)])
            await (await peer.socket.ping())
            number, _ = await status_prompt(phone)
            linked_reply(phone, "/implement", number, entities=[dict(type="bot_command", offset=0, length=10)])
            self.assertEqual(await peer.receive(), dict(id=0, result=dict(answers={
                "choice": dict(answers=["/implement"])})))

    async def test_private_command_menu_includes_controls_and_shortcuts(self):
        async with chat() as (phone, peer):
            self.assertEqual(phone.menu['scope'], dict(type='chat', chat_id=7))
            names = [c['command'] for c in phone.menu['commands']]
            self.assertCountEqual(names, ['model', 'grill', 'spec', 'tickets', 'implement',
                                          'research', 'improve', 'status', 'queue', 'stop', 'steer'])
            self.assertIn('callback_query', phone.allowed)


def model(name="gpt-6.3-astra", efforts=("medium", "high"), **extra):
    return dict(model=name, supportedReasoningEfforts=[dict(reasoningEffort=e) for e in efforts], **extra)


async def catalog(peer, *models):
    request = await peer.receive()
    assert request['method'] == 'model/list' and 'threadId' not in request['params']
    await peer.reply(request, data=list(models), nextCursor=None)


class Models(unittest.IsolatedAsyncioTestCase):
    async def test_menu_and_buttons_use_the_same_session_and_recheck_choices(self):
        async with chat() as (phone, peer):
            command(phone, '/model')
            await catalog(peer, model(), model('hidden', hidden=True))
            self.assertIn('model', await reply(phone))
            self.assertEqual(list(phone.buttons), ['Astra 6.3'])
            phone.click('Astra 6.3')
            await catalog(peer, model(), model('other', efforts=('low',)))
            await asyncio.wait_for(phone.edits.get(), 2)
            self.assertEqual(list(phone.buttons), ['medium', 'high'])
            phone.click('high')
            await catalog(peer, model())
            change = await peer.receive()
            self.assertEqual(change['method'], 'thread/settings/update')
            self.assertEqual(change['params'], dict(threadId='fixed', model='gpt-6.3-astra', effort='high'))
            await peer.reply(change)
            await asyncio.sleep(.03)
            self.assertTrue(phone.edits.empty())
            await peer.event('thread/settings/updated', threadSettings=dict(model='gpt-6.3-astra', effort='high'))
            self.assertEqual('model: astra high', (await asyncio.wait_for(phone.edits.get(), 2))[1])
            phone.click('high')
            command(phone, '/status')
            self.assertEqual(await reply(phone), 'Idle.')
            self.assertIn('expired', phone.popups[-1].lower())

    async def test_unauthorized_or_stale_buttons_cannot_change_another_turn(self):
        async with chat(active="first") as (phone, peer):
            await self.open_menu(phone, peer)
            phone.click('medium', sender=8)
            phone.click('medium', chat=dict(id=-1, type='group', title='group'))
            phone.click('medium', message_id=300)
            command(phone, '/status')
            self.assertEqual(await reply(phone), 'Active.')
            await peer.complete('first', 'unrelated')
            await peer.started('second')
            await (await peer.socket.ping())
            phone.click('high')
            command(phone, '/status')
            self.assertEqual(await reply(phone), 'Active.')
            self.assertEqual(len(phone.popups), 2)
            self.assertTrue(all('expired' in p for p in phone.popups))

    async def test_invalid_or_no_longer_supported_effort_never_reaches_settings(self):
        async with chat() as (phone, peer):
            await self.open_menu(phone, peer)
            phone.click('high')
            await catalog(peer, model(efforts=('medium',)))
            self.assertIn('Unsupported', (await asyncio.wait_for(phone.edits.get(), 2))[1])

    async def open_menu(self, phone, peer):
        command(phone, '/model')
        await catalog(peer, model())
        await reply(phone)
        phone.click('Astra 6.3')
        await catalog(peer, model())
        await asyncio.wait_for(phone.edits.get(), 2)
        phone.popups.clear()

    async def test_arguments_never_apply_a_model(self):
        async with chat() as (phone, peer):
            command(phone, '/model gpt-6.3-astra high')
            await catalog(peer, model())
            self.assertIn('model', await reply(phone))
            self.assertEqual(list(phone.buttons), ['Astra 6.3'])

    async def test_lost_answer_does_not_confirm_change(self):
        async with chat(active='a') as (phone, peer):
            await self.open_menu(phone, peer)
            phone.click('high')
            await catalog(peer, model())
            self.assertEqual((await peer.receive())['method'], 'thread/settings/update')
            await peer.socket.close()
            self.assertIn('unconfirmed', (await asyncio.wait_for(phone.edits.get(), 2))[1])

    async def test_all_models_share_one_keyboard_before_effort(self):
        async with chat() as (phone, peer):
            choices = [model(f'gpt-6.{i}-astra') for i in range(13)]
            command(phone, '/model')
            await catalog(peer, *choices)
            await reply(phone)
            self.assertEqual(list(phone.buttons), [f'Astra 6.{i}' for i in range(13)])
            phone.click('Astra 6.12')
            await catalog(peer, *choices)
            await asyncio.wait_for(phone.edits.get(), 2)
            self.assertIn('high', phone.buttons)
