"""SCM Bank: ephemeral /ебанк and /ebank commands in Telegram chats.

Only staff can receive a launcher while bank is closed; public launchers
require a fully registered SCM nickname and tag. A group cannot use a
signed WebAppInfo button, so the owner-bound /start bank_<id> deep link
opens a private Mini App button, with access rechecked.
"""
import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch
import roulette_bot as bot


def chat_message(uid=123, group=True, text='/ебанк'):
    api=SimpleNamespace(
        delete_message=AsyncMock(),
        get_me=AsyncMock(return_value=SimpleNamespace(username='SCM_Party_bot')),
    )
    message=SimpleNamespace(
        from_user=SimpleNamespace(id=uid),
        chat=SimpleNamespace(type='supergroup' if group else 'private', id=-100123 if group else uid),
        bot=api, message_id=21, text=text,
        answer=AsyncMock(return_value=SimpleNamespace(message_id=55)),
    )
    return message


class BankChatCommandTests(IsolatedAsyncioTestCase):
    def capture_tasks(self):
        # Scheduling a delayed cleanup should not leave a live task after tests.
        def close_coroutine(coro):
            coro.close()
            return SimpleNamespace()
        return patch.object(bot.asyncio, 'create_task', side_effect=close_coroutine)

    def test_command_aliases_are_registered(self):
        import inspect
        import re
        with open(inspect.getfile(bot), encoding='utf-8') as f:
            code=f.read()
        self.assertIn('Command(commands=["ebank"])',code)
        self.assertIn('F.text.regexp(r"^/ебанк(?:@[A-Za-z0-9_]+)?$")',code)
        self.assertNotIn('Command(commands=["bank", "банк"])',code)
        self.assertNotIn('Command(commands=["bank"])',code)
        self.assertNotIn('Command(commands=["банк"])',code)
        self.assertRegex('/ебанк',r'^/ебанк(?:@[A-Za-z0-9_]+)?
        m=re.search(r'F.text.regexp\(r"(.*?)"\)', code[code.index('async def bank_chat_command'):])
        self.assertIsNotNone(m)
        self.assertRegex('/start bank_123',m.group(1))
        self.assertRegex('/start@SCM_Party_bot bank_123',m.group(1))
        self.assertNotRegex('/start bank_12a',m.group(1))

    def test_permission_matrix(self):
        class Session:
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch.object(bot,'SessionLocal',return_value=Session()),\
             patch('bank.staff_ids',return_value={1,2}),\
             patch('bank.public_enabled',return_value=False) as enabled,\
             patch('bank.registered_client',return_value=False) as registered:
            self.assertTrue(bot._bank_chat_enabled(1))
            self.assertFalse(bot._bank_chat_enabled(123))
            enabled.return_value=True
            self.assertFalse(bot._bank_chat_enabled(123))
            registered.return_value=True
            self.assertTrue(bot._bank_chat_enabled(123))

    async def test_group_launcher_is_owner_bound_and_autodeletes(self):
        msg=chat_message()
        with patch.object(bot,'_bank_chat_enabled',return_value=True),\
             patch.dict('os.environ',{'BOT_USERNAME':'SCM_Party_bot'}),\
             self.capture_tasks() as scheduled:
            await bot.bank_chat_command(msg)
        msg.answer.assert_awaited_once()
        kwargs=msg.answer.await_args.kwargs
        button=kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.url,'https://t.me/SCM_Party_bot?start=bank_123')
        self.assertIsNone(button.web_app)
        self.assertIn('10 секунд',msg.answer.await_args.args[0])
        scheduled.assert_called_once()

    async def test_public_off_no_group_advertisement(self):
        msg=chat_message(uid=123)
        with patch.object(bot,'_bank_chat_enabled',return_value=False),self.capture_tasks():
            await bot.bank_chat_command(msg)
        msg.answer.assert_not_awaited()

    async def test_private_command_is_signed_web_app(self):
        msg=chat_message(group=False,text='/ebank')
        with patch.object(bot,'_bank_chat_enabled',return_value=True),\
             patch.object(bot,'_miniapp_url',return_value='https://scm.example/roulette'),\
             self.capture_tasks():
            await bot.bank_chat_command(msg)
        button=msg.answer.await_args.kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.web_app.url,'https://scm.example/bank?ui='+__import__('bank').BANK_UI_REVISION)

    async def test_private_deep_link_owner_checked_again(self):
        msg=chat_message(uid=333,group=False,text='/start bank_777')
        with patch.object(bot,'_bank_chat_enabled',return_value=True),self.capture_tasks():
            await bot.bank_chat_deep_link(msg)
        self.assertIn('другому игроку',msg.answer.await_args.args[0])
        self.assertIn('/ебанк',msg.answer.await_args.args[0])
        self.assertIn('/ebank',msg.answer.await_args.args[0])
        msg2=chat_message(uid=333,group=False,text='/start bank_333')
        with patch.object(bot,'_bank_chat_enabled',return_value=False),self.capture_tasks():
            await bot.bank_chat_deep_link(msg2)
        self.assertIn('доступен только администраторам',msg2.answer.await_args.args[0])

    async def test_new_e_bank_menu_button_reaches_signed_miniapp(self):
        import inspect
        source=open(inspect.getfile(bot),encoding='utf-8').read()
        self.assertIn('F.text.in_({"🏦 SCM E Банк", "🏦 SCM Банк"})',source)
        self.assertIn('F.text.in_({"🏦 Доступ к SCM E Банку", "🏦 Доступ к SCM Банку"})',source)
        state=SimpleNamespace(clear=AsyncMock())
        for label in ('🏦 SCM E Банк','🏦 SCM Банк'):
            msg=chat_message(uid=1,group=False,text=label)
            with patch.object(bot.asyncio,'to_thread',new_callable=AsyncMock,return_value=True),\
                 patch.object(bot,'_miniapp_url',return_value='https://scm.example/roulette'):
                await bot.bank_open(msg,state)
            state.clear.assert_awaited()
            kwargs=msg.answer.await_args.kwargs
            button=kwargs['reply_markup'].inline_keyboard[0][0]
            self.assertEqual(button.text,'🏦 Открыть SCM E Банк')
            self.assertEqual(button.web_app.url,'https://scm.example/bank?ui='+__import__('bank').BANK_UI_REVISION)
            self.assertIn('SCM E Банк',msg.answer.await_args.args[0])

    def test_scm_bank_button_in_main_menu_not_games(self):
        from keyboards import Keyboards
        visible=Keyboards.main_keyboard(is_admin_user=True,show_join=True,show_bank=True)
        rows=[[b.text for b in row] for row in visible.keyboard]
        self.assertEqual(rows[:2],[['🎟 УЧАСТВОВАТЬ'],['🏦 SCM E Банк']])
        closed=Keyboards.main_keyboard(show_join=True,show_bank=False)
        self.assertNotIn('🏦 SCM E Банк',[b.text for row in closed.keyboard for b in row])
        games=Keyboards.games_keyboard(is_admin_user=True,show_bank=True)
        self.assertNotIn('🏦 SCM E Банк',[b.text for row in games.keyboard for b in row])
        no_party=Keyboards.main_keyboard(show_join=False,show_bank=True)
        self.assertEqual(no_party.keyboard[0][0].text,'🏦 SCM E Банк')

    def test_main_menu_bank_uses_staff_or_public_registered_player(self):
        from handlers import _main_menu_bank_visible
        class Session:
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch('models.SessionLocal',return_value=Session()),\
             patch('bank.staff_ids',return_value={1,2}),\
             patch('bank.public_enabled',return_value=False) as enabled,\
             patch('bank.registered_client',return_value=False) as registered:
            self.assertTrue(_main_menu_bank_visible(1))
            self.assertFalse(_main_menu_bank_visible(123))
            enabled.return_value=True
            self.assertFalse(_main_menu_bank_visible(123))
            registered.return_value=True
            self.assertTrue(_main_menu_bank_visible(123))

    async def test_cleanup_waits_ten_seconds_then_deletes_both_messages(self):
        api=SimpleNamespace(delete_message=AsyncMock())
        with patch.object(bot.asyncio,'sleep',new_callable=AsyncMock) as sleep:
            await bot._bank_chat_cleanup(api,-100123,55,21)
        sleep.assert_awaited_once_with(10)
        self.assertEqual([c.args for c in api.delete_message.await_args_list],
                         [(-100123,55),(-100123,21)])


if __name__ == '__main__':
    import unittest
    unittest.main()
)
        self.assertRegex('/ебанк@SCM_Party_bot',r'^/ебанк(?:@[A-Za-z0-9_]+)?
        m=re.search(r'F.text.regexp\(r"(.*?)"\)', code[code.index('async def bank_chat_command'):])
        self.assertIsNotNone(m)
        self.assertRegex('/start bank_123',m.group(1))
        self.assertRegex('/start@SCM_Party_bot bank_123',m.group(1))
        self.assertNotRegex('/start bank_12a',m.group(1))

    def test_permission_matrix(self):
        class Session:
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch.object(bot,'SessionLocal',return_value=Session()),\
             patch('bank.staff_ids',return_value={1,2}),\
             patch('bank.public_enabled',return_value=False) as enabled,\
             patch('bank.registered_client',return_value=False) as registered:
            self.assertTrue(bot._bank_chat_enabled(1))
            self.assertFalse(bot._bank_chat_enabled(123))
            enabled.return_value=True
            self.assertFalse(bot._bank_chat_enabled(123))
            registered.return_value=True
            self.assertTrue(bot._bank_chat_enabled(123))

    async def test_group_launcher_is_owner_bound_and_autodeletes(self):
        msg=chat_message()
        with patch.object(bot,'_bank_chat_enabled',return_value=True),\
             patch.dict('os.environ',{'BOT_USERNAME':'SCM_Party_bot'}),\
             self.capture_tasks() as scheduled:
            await bot.bank_chat_command(msg)
        msg.answer.assert_awaited_once()
        kwargs=msg.answer.await_args.kwargs
        button=kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.url,'https://t.me/SCM_Party_bot?start=bank_123')
        self.assertIsNone(button.web_app)
        self.assertIn('10 секунд',msg.answer.await_args.args[0])
        scheduled.assert_called_once()

    async def test_public_off_no_group_advertisement(self):
        msg=chat_message(uid=123)
        with patch.object(bot,'_bank_chat_enabled',return_value=False),self.capture_tasks():
            await bot.bank_chat_command(msg)
        msg.answer.assert_not_awaited()

    async def test_private_command_is_signed_web_app(self):
        msg=chat_message(group=False,text='/банк')
        with patch.object(bot,'_bank_chat_enabled',return_value=True),\
             patch.object(bot,'_miniapp_url',return_value='https://scm.example/roulette'),\
             self.capture_tasks():
            await bot.bank_chat_command(msg)
        button=msg.answer.await_args.kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.web_app.url,'https://scm.example/bank?ui='+__import__('bank').BANK_UI_REVISION)

    async def test_private_deep_link_owner_checked_again(self):
        msg=chat_message(uid=333,group=False,text='/start bank_777')
        with patch.object(bot,'_bank_chat_enabled',return_value=True),self.capture_tasks():
            await bot.bank_chat_deep_link(msg)
        self.assertIn('другому игроку',msg.answer.await_args.args[0])
        msg2=chat_message(uid=333,group=False,text='/start bank_333')
        with patch.object(bot,'_bank_chat_enabled',return_value=False),self.capture_tasks():
            await bot.bank_chat_deep_link(msg2)
        self.assertIn('доступен только администраторам',msg2.answer.await_args.args[0])

    async def test_new_e_bank_menu_button_reaches_signed_miniapp(self):
        import inspect
        source=open(inspect.getfile(bot),encoding='utf-8').read()
        self.assertIn('F.text.in_({"🏦 SCM E Банк", "🏦 SCM Банк"})',source)
        self.assertIn('F.text.in_({"🏦 Доступ к SCM E Банку", "🏦 Доступ к SCM Банку"})',source)
        state=SimpleNamespace(clear=AsyncMock())
        for label in ('🏦 SCM E Банк','🏦 SCM Банк'):
            msg=chat_message(uid=1,group=False,text=label)
            with patch.object(bot.asyncio,'to_thread',new_callable=AsyncMock,return_value=True),\
                 patch.object(bot,'_miniapp_url',return_value='https://scm.example/roulette'):
                await bot.bank_open(msg,state)
            state.clear.assert_awaited()
            kwargs=msg.answer.await_args.kwargs
            button=kwargs['reply_markup'].inline_keyboard[0][0]
            self.assertEqual(button.text,'🏦 Открыть SCM E Банк')
            self.assertEqual(button.web_app.url,'https://scm.example/bank?ui='+__import__('bank').BANK_UI_REVISION)
            self.assertIn('SCM E Банк',msg.answer.await_args.args[0])

    def test_scm_bank_button_in_main_menu_not_games(self):
        from keyboards import Keyboards
        visible=Keyboards.main_keyboard(is_admin_user=True,show_join=True,show_bank=True)
        rows=[[b.text for b in row] for row in visible.keyboard]
        self.assertEqual(rows[:2],[['🎟 УЧАСТВОВАТЬ'],['🏦 SCM E Банк']])
        closed=Keyboards.main_keyboard(show_join=True,show_bank=False)
        self.assertNotIn('🏦 SCM E Банк',[b.text for row in closed.keyboard for b in row])
        games=Keyboards.games_keyboard(is_admin_user=True,show_bank=True)
        self.assertNotIn('🏦 SCM E Банк',[b.text for row in games.keyboard for b in row])
        no_party=Keyboards.main_keyboard(show_join=False,show_bank=True)
        self.assertEqual(no_party.keyboard[0][0].text,'🏦 SCM E Банк')

    def test_main_menu_bank_uses_staff_or_public_registered_player(self):
        from handlers import _main_menu_bank_visible
        class Session:
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch('models.SessionLocal',return_value=Session()),\
             patch('bank.staff_ids',return_value={1,2}),\
             patch('bank.public_enabled',return_value=False) as enabled,\
             patch('bank.registered_client',return_value=False) as registered:
            self.assertTrue(_main_menu_bank_visible(1))
            self.assertFalse(_main_menu_bank_visible(123))
            enabled.return_value=True
            self.assertFalse(_main_menu_bank_visible(123))
            registered.return_value=True
            self.assertTrue(_main_menu_bank_visible(123))

    async def test_cleanup_waits_ten_seconds_then_deletes_both_messages(self):
        api=SimpleNamespace(delete_message=AsyncMock())
        with patch.object(bot.asyncio,'sleep',new_callable=AsyncMock) as sleep:
            await bot._bank_chat_cleanup(api,-100123,55,21)
        sleep.assert_awaited_once_with(10)
        self.assertEqual([c.args for c in api.delete_message.await_args_list],
                         [(-100123,55),(-100123,21)])


if __name__ == '__main__':
    import unittest
    unittest.main()
)
        self.assertNotRegex('/банк',r'^/ебанк(?:@[A-Za-z0-9_]+)?
        m=re.search(r'F.text.regexp\(r"(.*?)"\)', code[code.index('async def bank_chat_command'):])
        self.assertIsNotNone(m)
        self.assertRegex('/start bank_123',m.group(1))
        self.assertRegex('/start@SCM_Party_bot bank_123',m.group(1))
        self.assertNotRegex('/start bank_12a',m.group(1))

    def test_permission_matrix(self):
        class Session:
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch.object(bot,'SessionLocal',return_value=Session()),\
             patch('bank.staff_ids',return_value={1,2}),\
             patch('bank.public_enabled',return_value=False) as enabled,\
             patch('bank.registered_client',return_value=False) as registered:
            self.assertTrue(bot._bank_chat_enabled(1))
            self.assertFalse(bot._bank_chat_enabled(123))
            enabled.return_value=True
            self.assertFalse(bot._bank_chat_enabled(123))
            registered.return_value=True
            self.assertTrue(bot._bank_chat_enabled(123))

    async def test_group_launcher_is_owner_bound_and_autodeletes(self):
        msg=chat_message()
        with patch.object(bot,'_bank_chat_enabled',return_value=True),\
             patch.dict('os.environ',{'BOT_USERNAME':'SCM_Party_bot'}),\
             self.capture_tasks() as scheduled:
            await bot.bank_chat_command(msg)
        msg.answer.assert_awaited_once()
        kwargs=msg.answer.await_args.kwargs
        button=kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.url,'https://t.me/SCM_Party_bot?start=bank_123')
        self.assertIsNone(button.web_app)
        self.assertIn('10 секунд',msg.answer.await_args.args[0])
        scheduled.assert_called_once()

    async def test_public_off_no_group_advertisement(self):
        msg=chat_message(uid=123)
        with patch.object(bot,'_bank_chat_enabled',return_value=False),self.capture_tasks():
            await bot.bank_chat_command(msg)
        msg.answer.assert_not_awaited()

    async def test_private_command_is_signed_web_app(self):
        msg=chat_message(group=False,text='/банк')
        with patch.object(bot,'_bank_chat_enabled',return_value=True),\
             patch.object(bot,'_miniapp_url',return_value='https://scm.example/roulette'),\
             self.capture_tasks():
            await bot.bank_chat_command(msg)
        button=msg.answer.await_args.kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.web_app.url,'https://scm.example/bank?ui='+__import__('bank').BANK_UI_REVISION)

    async def test_private_deep_link_owner_checked_again(self):
        msg=chat_message(uid=333,group=False,text='/start bank_777')
        with patch.object(bot,'_bank_chat_enabled',return_value=True),self.capture_tasks():
            await bot.bank_chat_deep_link(msg)
        self.assertIn('другому игроку',msg.answer.await_args.args[0])
        msg2=chat_message(uid=333,group=False,text='/start bank_333')
        with patch.object(bot,'_bank_chat_enabled',return_value=False),self.capture_tasks():
            await bot.bank_chat_deep_link(msg2)
        self.assertIn('доступен только администраторам',msg2.answer.await_args.args[0])

    async def test_new_e_bank_menu_button_reaches_signed_miniapp(self):
        import inspect
        source=open(inspect.getfile(bot),encoding='utf-8').read()
        self.assertIn('F.text.in_({"🏦 SCM E Банк", "🏦 SCM Банк"})',source)
        self.assertIn('F.text.in_({"🏦 Доступ к SCM E Банку", "🏦 Доступ к SCM Банку"})',source)
        state=SimpleNamespace(clear=AsyncMock())
        for label in ('🏦 SCM E Банк','🏦 SCM Банк'):
            msg=chat_message(uid=1,group=False,text=label)
            with patch.object(bot.asyncio,'to_thread',new_callable=AsyncMock,return_value=True),\
                 patch.object(bot,'_miniapp_url',return_value='https://scm.example/roulette'):
                await bot.bank_open(msg,state)
            state.clear.assert_awaited()
            kwargs=msg.answer.await_args.kwargs
            button=kwargs['reply_markup'].inline_keyboard[0][0]
            self.assertEqual(button.text,'🏦 Открыть SCM E Банк')
            self.assertEqual(button.web_app.url,'https://scm.example/bank?ui='+__import__('bank').BANK_UI_REVISION)
            self.assertIn('SCM E Банк',msg.answer.await_args.args[0])

    def test_scm_bank_button_in_main_menu_not_games(self):
        from keyboards import Keyboards
        visible=Keyboards.main_keyboard(is_admin_user=True,show_join=True,show_bank=True)
        rows=[[b.text for b in row] for row in visible.keyboard]
        self.assertEqual(rows[:2],[['🎟 УЧАСТВОВАТЬ'],['🏦 SCM E Банк']])
        closed=Keyboards.main_keyboard(show_join=True,show_bank=False)
        self.assertNotIn('🏦 SCM E Банк',[b.text for row in closed.keyboard for b in row])
        games=Keyboards.games_keyboard(is_admin_user=True,show_bank=True)
        self.assertNotIn('🏦 SCM E Банк',[b.text for row in games.keyboard for b in row])
        no_party=Keyboards.main_keyboard(show_join=False,show_bank=True)
        self.assertEqual(no_party.keyboard[0][0].text,'🏦 SCM E Банк')

    def test_main_menu_bank_uses_staff_or_public_registered_player(self):
        from handlers import _main_menu_bank_visible
        class Session:
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch('models.SessionLocal',return_value=Session()),\
             patch('bank.staff_ids',return_value={1,2}),\
             patch('bank.public_enabled',return_value=False) as enabled,\
             patch('bank.registered_client',return_value=False) as registered:
            self.assertTrue(_main_menu_bank_visible(1))
            self.assertFalse(_main_menu_bank_visible(123))
            enabled.return_value=True
            self.assertFalse(_main_menu_bank_visible(123))
            registered.return_value=True
            self.assertTrue(_main_menu_bank_visible(123))

    async def test_cleanup_waits_ten_seconds_then_deletes_both_messages(self):
        api=SimpleNamespace(delete_message=AsyncMock())
        with patch.object(bot.asyncio,'sleep',new_callable=AsyncMock) as sleep:
            await bot._bank_chat_cleanup(api,-100123,55,21)
        sleep.assert_awaited_once_with(10)
        self.assertEqual([c.args for c in api.delete_message.await_args_list],
                         [(-100123,55),(-100123,21)])


if __name__ == '__main__':
    import unittest
    unittest.main()
)
        m=re.search(r'F.text.regexp\(r"(.*?)"\)', code[code.index('async def bank_chat_command'):])
        self.assertIsNotNone(m)
        self.assertRegex('/start bank_123',m.group(1))
        self.assertRegex('/start@SCM_Party_bot bank_123',m.group(1))
        self.assertNotRegex('/start bank_12a',m.group(1))

    def test_permission_matrix(self):
        class Session:
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch.object(bot,'SessionLocal',return_value=Session()),\
             patch('bank.staff_ids',return_value={1,2}),\
             patch('bank.public_enabled',return_value=False) as enabled,\
             patch('bank.registered_client',return_value=False) as registered:
            self.assertTrue(bot._bank_chat_enabled(1))
            self.assertFalse(bot._bank_chat_enabled(123))
            enabled.return_value=True
            self.assertFalse(bot._bank_chat_enabled(123))
            registered.return_value=True
            self.assertTrue(bot._bank_chat_enabled(123))

    async def test_group_launcher_is_owner_bound_and_autodeletes(self):
        msg=chat_message()
        with patch.object(bot,'_bank_chat_enabled',return_value=True),\
             patch.dict('os.environ',{'BOT_USERNAME':'SCM_Party_bot'}),\
             self.capture_tasks() as scheduled:
            await bot.bank_chat_command(msg)
        msg.answer.assert_awaited_once()
        kwargs=msg.answer.await_args.kwargs
        button=kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.url,'https://t.me/SCM_Party_bot?start=bank_123')
        self.assertIsNone(button.web_app)
        self.assertIn('10 секунд',msg.answer.await_args.args[0])
        scheduled.assert_called_once()

    async def test_public_off_no_group_advertisement(self):
        msg=chat_message(uid=123)
        with patch.object(bot,'_bank_chat_enabled',return_value=False),self.capture_tasks():
            await bot.bank_chat_command(msg)
        msg.answer.assert_not_awaited()

    async def test_private_command_is_signed_web_app(self):
        msg=chat_message(group=False,text='/банк')
        with patch.object(bot,'_bank_chat_enabled',return_value=True),\
             patch.object(bot,'_miniapp_url',return_value='https://scm.example/roulette'),\
             self.capture_tasks():
            await bot.bank_chat_command(msg)
        button=msg.answer.await_args.kwargs['reply_markup'].inline_keyboard[0][0]
        self.assertEqual(button.web_app.url,'https://scm.example/bank?ui='+__import__('bank').BANK_UI_REVISION)

    async def test_private_deep_link_owner_checked_again(self):
        msg=chat_message(uid=333,group=False,text='/start bank_777')
        with patch.object(bot,'_bank_chat_enabled',return_value=True),self.capture_tasks():
            await bot.bank_chat_deep_link(msg)
        self.assertIn('другому игроку',msg.answer.await_args.args[0])
        msg2=chat_message(uid=333,group=False,text='/start bank_333')
        with patch.object(bot,'_bank_chat_enabled',return_value=False),self.capture_tasks():
            await bot.bank_chat_deep_link(msg2)
        self.assertIn('доступен только администраторам',msg2.answer.await_args.args[0])

    async def test_new_e_bank_menu_button_reaches_signed_miniapp(self):
        import inspect
        source=open(inspect.getfile(bot),encoding='utf-8').read()
        self.assertIn('F.text.in_({"🏦 SCM E Банк", "🏦 SCM Банк"})',source)
        self.assertIn('F.text.in_({"🏦 Доступ к SCM E Банку", "🏦 Доступ к SCM Банку"})',source)
        state=SimpleNamespace(clear=AsyncMock())
        for label in ('🏦 SCM E Банк','🏦 SCM Банк'):
            msg=chat_message(uid=1,group=False,text=label)
            with patch.object(bot.asyncio,'to_thread',new_callable=AsyncMock,return_value=True),\
                 patch.object(bot,'_miniapp_url',return_value='https://scm.example/roulette'):
                await bot.bank_open(msg,state)
            state.clear.assert_awaited()
            kwargs=msg.answer.await_args.kwargs
            button=kwargs['reply_markup'].inline_keyboard[0][0]
            self.assertEqual(button.text,'🏦 Открыть SCM E Банк')
            self.assertEqual(button.web_app.url,'https://scm.example/bank?ui='+__import__('bank').BANK_UI_REVISION)
            self.assertIn('SCM E Банк',msg.answer.await_args.args[0])

    def test_scm_bank_button_in_main_menu_not_games(self):
        from keyboards import Keyboards
        visible=Keyboards.main_keyboard(is_admin_user=True,show_join=True,show_bank=True)
        rows=[[b.text for b in row] for row in visible.keyboard]
        self.assertEqual(rows[:2],[['🎟 УЧАСТВОВАТЬ'],['🏦 SCM E Банк']])
        closed=Keyboards.main_keyboard(show_join=True,show_bank=False)
        self.assertNotIn('🏦 SCM E Банк',[b.text for row in closed.keyboard for b in row])
        games=Keyboards.games_keyboard(is_admin_user=True,show_bank=True)
        self.assertNotIn('🏦 SCM E Банк',[b.text for row in games.keyboard for b in row])
        no_party=Keyboards.main_keyboard(show_join=False,show_bank=True)
        self.assertEqual(no_party.keyboard[0][0].text,'🏦 SCM E Банк')

    def test_main_menu_bank_uses_staff_or_public_registered_player(self):
        from handlers import _main_menu_bank_visible
        class Session:
            def __enter__(self):return self
            def __exit__(self,*args):pass
        with patch('models.SessionLocal',return_value=Session()),\
             patch('bank.staff_ids',return_value={1,2}),\
             patch('bank.public_enabled',return_value=False) as enabled,\
             patch('bank.registered_client',return_value=False) as registered:
            self.assertTrue(_main_menu_bank_visible(1))
            self.assertFalse(_main_menu_bank_visible(123))
            enabled.return_value=True
            self.assertFalse(_main_menu_bank_visible(123))
            registered.return_value=True
            self.assertTrue(_main_menu_bank_visible(123))

    async def test_cleanup_waits_ten_seconds_then_deletes_both_messages(self):
        api=SimpleNamespace(delete_message=AsyncMock())
        with patch.object(bot.asyncio,'sleep',new_callable=AsyncMock) as sleep:
            await bot._bank_chat_cleanup(api,-100123,55,21)
        sleep.assert_awaited_once_with(10)
        self.assertEqual([c.args for c in api.delete_message.await_args_list],
                         [(-100123,55),(-100123,21)])


if __name__ == '__main__':
    import unittest
    unittest.main()
