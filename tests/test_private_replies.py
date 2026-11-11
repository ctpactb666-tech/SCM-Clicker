import asyncio
import json
from aiogram import Bot
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import SendMessage
from aiogram.types import Message
from private_replies import private_reply, cleanup_reply, DeleteEphemeralMessage


def message(uid=20,topic=7):
    bot=AsyncMock()
    return SimpleNamespace(chat=SimpleNamespace(id=-100,type='supergroup'),
        from_user=SimpleNamespace(id=uid,is_bot=False),message_id=50,message_thread_id=topic,
        sender_chat=None,bot=bot,reply=AsyncMock())


def ephemeral(uid=20):
    return Message.model_validate({'message_id':0,'date':1700000000,
        'chat':{'id':-100,'type':'supergroup'},'text':'Личный ответ',
        'ephemeral_message_id':1234,'receiver_user':{'id':uid,'is_bot':False,'first_name':'User'}})


class PrivateReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_requested_recipient_and_aiogram_extra_field_survives(self):
        msg=message();msg.bot.return_value=ephemeral()
        with patch('private_replies.nickname_topic',AsyncMock(return_value=False)):
            result=await private_reply(msg,'Личный баланс: 500 Е')
        method=msg.bot.call_args.args[0]
        self.assertIsInstance(method,SendMessage)
        self.assertEqual(method.chat_id,-100)
        self.assertEqual(method.text,'Личный баланс: 500 Е')
        msg.bot.send_message.assert_not_awaited()
        self.assertEqual(method.model_dump()['ephemeral_message_parameters']['receiver_user_id'],20)
        self.assertEqual(result.ephemeral_message_id,1234)
        msg.reply.assert_not_awaited()

    async def test_real_aiogram_32_dispatch_and_wire_serialization(self):
        # A generic send_message mock accepts keywords the real Bot rejects.
        # Exercise the installed Bot and its actual HTTP form builder.
        api = Bot('123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA')
        msg = message();msg.bot = api
        forms = []
        async def capture(bot, method, timeout=None):
            form = bot.session.build_form_data(bot, method)
            forms.append({field[0]['name']: field[2] for field in form._fields})
            return ephemeral()
        try:
            with patch.object(api.session, 'make_request', side_effect=capture), \
                 patch('private_replies.nickname_topic', AsyncMock(return_value=False)):
                result = await private_reply(msg, 'Личная запись', parse_mode='HTML')
            self.assertEqual(result.ephemeral_message_id, 1234)
            self.assertEqual(forms[0]['chat_id'], '-100')
            self.assertEqual(forms[0]['text'], 'Личная запись')
            self.assertEqual(forms[0]['parse_mode'], 'HTML')
            self.assertEqual(json.loads(forms[0]['ephemeral_message_parameters']), {'receiver_user_id': 20})
        finally:
            await api.session.close()

    async def test_nickname_topic_untouched(self):
        msg=message(topic=5)
        with patch('private_replies.nickname_topic',AsyncMock(return_value=True)):
            await private_reply(msg,'Ник изменён')
        msg.reply.assert_awaited_once_with('Ник изменён');msg.bot.send_message.assert_not_awaited()

    async def test_rejected_ephemeral_uses_dm_and_never_public_reply(self):
        msg=message();msg.bot.side_effect=TelegramBadRequest(method=SendMessage(chat_id=-100,text='x'),message='not enough rights');msg.bot.send_message.return_value=SimpleNamespace(chat=SimpleNamespace(type='private'))
        with patch('private_replies.nickname_topic',AsyncMock(return_value=False)):
            result=await private_reply(msg,'Секретный баланс')
        self.assertEqual(msg.bot.send_message.call_args_list[0].args,(20,'Секретный баланс'))
        self.assertNotIn('ephemeral_message_parameters',msg.bot.send_message.call_args_list[0].kwargs)
        self.assertEqual(result.chat.type,'private');msg.reply.assert_not_awaited()

    async def test_dm_blocked_never_leaks_data(self):
        msg=message();msg.bot.side_effect=msg.bot.send_message.side_effect=TelegramForbiddenError(method=SendMessage(chat_id=-100,text='x'),message='forbidden')
        with patch('private_replies.nickname_topic',AsyncMock(return_value=False)):
            self.assertIsNone(await private_reply(msg,'Секрет'))
        self.assertEqual(msg.bot.await_count,1);self.assertEqual(msg.bot.send_message.await_count,1);msg.reply.assert_not_awaited()

    async def test_unknown_topic_configuration_keeps_payload_private(self):
        msg=message()
        with patch('private_replies.nickname_topic',AsyncMock(return_value=None)):
            await private_reply(msg,'Секрет')
        self.assertEqual(msg.bot.send_message.call_args.args,(20,'Секрет'));msg.reply.assert_not_awaited()

    async def test_parallel_users_not_mixed(self):
        a,b=message(20),message(30)
        a.bot.return_value=ephemeral(20);b.bot.return_value=ephemeral(30)
        with patch('private_replies.nickname_topic',AsyncMock(return_value=False)):
            await asyncio.gather(private_reply(a,'A'),private_reply(b,'B'))
        self.assertEqual(a.bot.call_args.args[0].model_dump()['ephemeral_message_parameters']['receiver_user_id'],20)
        self.assertEqual(b.bot.call_args.args[0].model_dump()['ephemeral_message_parameters']['receiver_user_id'],30)

    async def test_ephemeral_cleanup_uses_correct_api_not_delete_message(self):
        bot=AsyncMock();await cleanup_reply(bot,ephemeral(),0)
        method=bot.call_args.args[0]
        self.assertIsInstance(method,DeleteEphemeralMessage);self.assertEqual(method.ephemeral_message_id,1234);self.assertEqual(method.receiver_user_id,20)
        bot.delete_message.assert_not_awaited()

    async def test_dm_fallback_not_auto_deleted(self):
        bot=AsyncMock();await cleanup_reply(bot,SimpleNamespace(chat=SimpleNamespace(type='private')),0)
        bot.assert_not_awaited();bot.delete_message.assert_not_awaited()


if __name__=='__main__':unittest.main()
