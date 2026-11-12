"""Exercise raw reaction updates on the deployed aiogram 3.2 and durable timers."""
import asyncio
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import DeleteMessage, SendMessage
from aiogram.types import Update, Message
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import models
import clown_moderation as cm
import moderation_rules as rules


class ClownModerationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_engine('sqlite:///'+str(Path(self.temp.name)/'moderation.db'))
        models.Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)
        with self.session() as db:
            db.add(models.Settings(key='welcome_chat_id', value='-100')); db.commit()
        self.now = 1000
        self.bot_admins={1}
        self.group_admins={}
        rules._cache=None
        self.patches = [patch.object(cm,'MUTE_VIDEO_PATH',Path(self.temp.name)/'Muth.mp4'), patch.object(cm,'SessionLocal',self.session), patch.object(rules.models,'SessionLocal',self.session), patch.object(cm,'is_admin',lambda uid:uid in self.bot_admins), patch.object(cm,'is_super_admin',lambda uid:uid==1), patch.object(cm.time,'time',lambda:self.now)]
        for p in self.patches:p.start()
        self.bot = Bot('123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA')
        self.telegram_members = {}
        async def request(bot, method, **kwargs):
            key = (getattr(method,'chat_id',None),getattr(method,'user_id',None))
            if isinstance(method,cm.GetGroupAdministrators):
                return [{'status':'administrator','user':{'id':uid,'first_name':'Admin'}}
                    for uid in self.group_admins.get(method.chat_id,set())]
            if isinstance(method,cm.RestrictReactions):
                self.telegram_members[key] = {'status':'restricted',**method.permissions,'until_date':method.until_date}
            if isinstance(method,cm.GetMemberPermissions):
                return self.telegram_members.get(key,{'status':'member'})
            if isinstance(method,cm.GetChatPermissions):
                return {'permissions':{'can_send_messages':True,'can_send_audios':True,
                    'can_send_documents':True,'can_send_photos':True,'can_send_videos':True,
                    'can_send_video_notes':True,'can_send_voice_notes':True,'can_send_polls':True,
                    'can_send_other_messages':True,'can_add_web_page_previews':True,
                    'can_react_to_messages':True,'can_invite_users':True}}
            if isinstance(method,SendMessage):
                return Message.model_validate({
                    **self.message(0,uid=123456789,chat=method.chat_id),
                    'ephemeral_message_id':90,'text':method.text})
            return True
        self.bot.session.make_request = AsyncMock(side_effect=request)
        self.delete = AsyncMock(return_value=True)
        self.bot.delete_message = self.delete
        self.bot.send_message = AsyncMock(return_value=True)
        self.reached = []
        self.seq = 0
        self.restart()

    def restart(self):
        self.middleware = cm.ClownModerationMiddleware()
        self.dp = Dispatcher()
        self.dp.update.outer_middleware(self.middleware)
        async def handler(message):self.reached.append(message.message_id)
        self.dp.message.register(handler)
        self.dp.edited_message.register(handler)

    async def asyncTearDown(self):
        await self.bot.session.close()
        for p in reversed(self.patches):p.stop()
        self.engine.dispose(); self.temp.cleanup()

    def message(self, mid, uid=3, text='hello', reply=None, chat=-100, **extra):
        value={'message_id':mid,'date':int(self.now),'chat':{'id':chat,'type':'private' if chat>0 else 'supergroup'},'from':{'id':uid,'is_bot':False,'first_name':'User'},**extra}
        if text is not None:value['text']=text
        if reply:value['reply_to_message']=self.message(reply,uid=1,chat=chat)
        return value

    async def emit(self, **payload):
        self.seq+=1
        return await self.dp.feed_update(self.bot,Update.model_validate({'update_id':self.seq,**payload}))

    async def react(self, mid=10, uid=3, emoji='🤡', old=None, chat=-100, date=None):
        await self.emit(message_reaction={'chat':{'id':chat,'type':'supergroup'},'message_id':mid,'user':{'id':uid,'is_bot':False,'first_name':'User'},'date':int(self.now if date is None else date),'old_reaction':old or [],'new_reaction':[{'type':'emoji','emoji':emoji}]})

    async def test_reply_deletes_trigger_and_all_future_messages_for_exactly_thirty_minutes(self):
        await self.emit(message=self.message(11,text='🤡',reply=10))
        self.delete.assert_awaited_once_with(chat_id=-100,message_id=11)
        self.assertNotIn(11,self.reached)
        self.now=2799
        await self.emit(message=self.message(12,text='/party'))
        self.assertNotIn(12,self.reached)
        self.assertEqual(await asyncio.to_thread(cm.read_value,cm.mute_key(-100,3)),'2800.0')
        self.now=2800
        await self.emit(message=self.message(13))
        self.assertIn(13,self.reached)
        self.assertEqual(self.delete.await_count,2)

    async def test_reaction_supported_by_old_sdk_and_survives_process_restart(self):
        await self.emit(message=self.message(10,uid=1))
        self.restart()  # author lookup must survive losing every in-memory cache
        await self.react()
        self.restart()  # penalty also survives Bothost restart
        self.now=1100
        await self.emit(message=self.message(15))
        self.assertNotIn(15,self.reached)
        self.delete.assert_awaited_once_with(chat_id=-100,message_id=15)

    async def test_unrelated_emoji_removal_private_other_group_and_unknown_author_do_not_penalize(self):
        await self.emit(message=self.message(10,uid=1))
        await self.react(emoji='👍')
        await self.react(old=[{'type':'emoji','emoji':'🤡'}])
        await self.react(mid=999)
        await self.react(chat=-200)
        await self.emit(message=self.message(16,text='🤡',reply=10,chat=5))
        await self.emit(message=self.message(17,text='🤡',reply=10,chat=-200))
        await self.emit(message=self.message(18,text='🤡'))
        await self.emit(message=self.message(19))
        self.delete.assert_not_awaited()
        self.assertIn(19,self.reached)

    async def test_media_caption_and_edited_reply_trigger_and_edited_messages_are_removed(self):
        await self.emit(edited_message=self.message(20,text=None,caption='🤡',reply=10,edit_date=int(self.now)))
        await self.emit(message=self.message(21,text=None,sticker={'file_id':'f','file_unique_id':'u','type':'regular','width':1,'height':1,'is_animated':False,'is_video':False}))
        await self.emit(edited_message=self.message(22,text='edited'))
        self.assertEqual(self.delete.await_count,3)
        self.assertEqual(self.reached,[])

    async def test_replayed_reaction_and_normal_messages_do_not_extend_timer(self):
        await self.emit(message=self.message(10,uid=1))
        await self.react(date=1000)
        self.now=1500
        await self.react(date=1000)
        await self.emit(message=self.message(25))
        self.assertEqual(await asyncio.to_thread(cm.read_value,cm.mute_key(-100,3)),'2800.0')
        self.now=2801
        await self.react(date=1000)
        await self.emit(message=self.message(26))
        self.assertIn(26,self.reached)

    async def test_permission_failure_does_not_run_commands_or_crash_other_users(self):
        self.delete.side_effect=TelegramForbiddenError(method=DeleteMessage(chat_id=-100,message_id=30),message='no rights')
        await self.emit(message=self.message(30,text='🤡',reply=10))
        await self.emit(message=self.message(31))
        await self.emit(message=self.message(32,uid=4))
        self.assertNotIn(31,self.reached)
        self.assertIn(32,self.reached)

    async def test_violation_clears_own_fifteen_minute_history_but_not_other_people(self):
        self.now=90;await self.emit(message=self.message(40))
        self.now=900;await self.emit(message=self.message(41))
        await self.emit(message=self.message(42,uid=4))
        self.now=1000;await self.emit(message=self.message(43,text='🤡',reply=10))
        removed={v.kwargs['message_id'] for v in self.delete.await_args_list}
        self.assertEqual(removed,{41,43})
        self.bot.send_message.assert_awaited_once()
        self.assertIn('30 минут',self.bot.send_message.await_args.kwargs['text'])
        self.assertIn('неуважение к администрации',self.bot.send_message.await_args.kwargs['text'])
        await self.emit(message=self.message(44))
        self.assertEqual(self.bot.send_message.await_count,1)

    async def test_new_emoji_word_config_and_switch_persist_and_apply_to_reactions(self):
        await asyncio.to_thread(rules.save_config,'add_emoji','🤣')
        await asyncio.to_thread(rules.save_config,'add_word','неуч')
        await self.emit(message=self.message(10,uid=1))
        await self.react(emoji='🤣')
        await self.emit(message=self.message(50))
        self.assertNotIn(50,self.reached)
        await asyncio.to_thread(rules.save_config,'toggle')
        await self.emit(message=self.message(51))
        self.assertIn(51,self.reached,'disabled feature must stop deleting even during a previous penalty')
        rules._cache=None;self.restart()
        cfg=await asyncio.to_thread(rules.config)
        self.assertFalse(cfg['enabled']);self.assertIn('🤣',cfg['emojis']);self.assertIn('неуч',cfg['words'])
        await asyncio.to_thread(rules.save_config,'toggle')
        await self.emit(message=self.message(52,text='Ты НЕУЧ!',reply=10,uid=4))
        self.assertNotIn(52,self.reached)
        await self.emit(message=self.message(53,text='неучтивый',reply=10,uid=5))
        self.assertIn(53,self.reached,'whole words must not match a piece of a different word')
        await self.emit(message=self.message(54,text='неуч',uid=6))
        self.assertIn(54,self.reached,'unaddressed words are outside the requested rule')
        await asyncio.to_thread(rules.save_config,'del_emoji',rules.item_token('🤣'))
        await asyncio.to_thread(rules.save_config,'del_word',rules.item_token('неуч'))
        self.assertNotIn('🤣',rules.config()['emojis']);self.assertEqual(rules.config()['words'],[])

    async def test_manual_startup_scan_detects_new_word_in_available_history_once(self):
        self.now=900
        await self.emit(message=self.message(60,text='Невежда',reply=10))
        self.now=1000
        await self.emit(message=self.message(61,text='ordinary'))
        await asyncio.to_thread(rules.save_config,'add_word','невежда')
        self.restart()
        users,deleted=await self.middleware.scan(self.bot)
        self.assertEqual(users,1);self.assertEqual(deleted,2)
        self.assertEqual(self.bot.send_message.await_count,1)
        self.restart()
        self.assertEqual(await self.middleware.scan(self.bot),(0,0))
        self.assertEqual(self.bot.send_message.await_count,1)

    async def test_explicit_mentions_use_telegram_utf16_offsets(self):
        await self.emit(message=self.message(10,uid=1,**{'from':{'id':1,'first_name':'Root','is_bot':False,'username':'rootadmin'}}))
        await asyncio.to_thread(rules.save_config,'add_word','неуч')
        await self.emit(message=self.message(70,text='🤔 @rootadmin неуч',entities=[{'type':'mention','offset':3,'length':10}]))
        self.assertNotIn(70,self.reached)
        await self.emit(message=self.message(71,uid=4,text='Root неуч',entities=[{'type':'text_mention','offset':0,'length':4,'user':{'id':1,'first_name':'Root','is_bot':False}}]))
        self.assertNotIn(71,self.reached)

    async def test_superadmin_menu_and_input_enforce_authority(self):
        from types import SimpleNamespace
        from aiogram.fsm.context import FSMContext
        from aiogram.fsm.storage.memory import MemoryStorage
        from aiogram.fsm.storage.base import StorageKey
        from keyboards import Keyboards
        normal=Keyboards.admin_danger_zone_reply(False)
        root=Keyboards.admin_danger_zone_reply(True)
        self.assertNotIn('🛡 Автомодерация',[b.text for row in normal.keyboard for b in row])
        self.assertIn('🛡 Автомодерация',[b.text for row in root.keyboard for b in row])
        state=FSMContext(storage=MemoryStorage(),key=StorageKey(bot_id=self.bot.id,chat_id=1,user_id=1))
        msg=SimpleNamespace(chat=SimpleNamespace(type='private'),answer=AsyncMock(),edit_text=AsyncMock(),bot=self.bot)
        callback=SimpleNamespace(from_user=SimpleNamespace(id=3),message=msg,data='amod:toggle',answer=AsyncMock(),bot=self.bot)
        with patch.object(rules,'is_super_admin',lambda uid:uid==1):
            await rules.click(callback,state)
            self.assertTrue(rules.config()['enabled']);callback.answer.assert_awaited_once_with('Только для суперадминистратора',show_alert=True)
            callback.from_user.id=1;callback.data='amod:add_word'
            await rules.click(callback,state)
            msg.from_user=SimpleNamespace(id=1);msg.text='Провокатор'
            await rules.input_rule(msg,state)
            self.assertIn('Провокатор',rules.config()['words'])
            self.assertIsNone(await state.get_state())
            callback.data='amod:toggle';await rules.click(callback,state)
            self.assertFalse(rules.config()['enabled'])

    async def test_mute_video_is_single_message_with_caption_and_reuses_file_id(self):
        from types import SimpleNamespace
        from aiogram.types import FSInputFile
        filename=Path(self.temp.name)/'Muth.mp4';filename.write_bytes(b'video transport fixture')
        self.bot.send_video=AsyncMock(return_value=SimpleNamespace(video=SimpleNamespace(file_id='telegram-video-reference')))
        cm._video_ids.clear()
        with patch.object(cm,'MUTE_VIDEO_PATH',filename):
            await self.middleware.announce(self.bot,-100,3,'User <name>',30,thread_id=77)
            sent=self.bot.send_video.await_args.kwargs
            self.assertIsInstance(sent['video'],FSInputFile)
            self.assertEqual(sent['video'].filename,'Muth.mp4')
            self.assertIn('User &lt;name&gt;',sent['caption'])
            self.assertIn('30 минут за неуважение к администрации',sent['caption'])
            self.assertEqual(sent['message_thread_id'],77)
            self.bot.send_message.assert_not_awaited()
            await self.middleware.announce(self.bot,-100,4,'Other',30)
            self.assertEqual(self.bot.send_video.await_args.kwargs['video'],'telegram-video-reference')
            filename.write_bytes(b'new replacement asset')
            await self.middleware.announce(self.bot,-100,5,'Other',30)
            self.assertIsInstance(self.bot.send_video.await_args.kwargs['video'],FSInputFile)

    async def test_missing_or_rejected_video_retains_text_notice(self):
        from aiogram.exceptions import TelegramBadRequest
        from aiogram.methods import SendVideo
        filename=Path(self.temp.name)/'Muth.mp4'
        self.bot.send_video=AsyncMock()
        with patch.object(cm,'MUTE_VIDEO_PATH',filename):
            await self.middleware.announce(self.bot,-100,3,'User',30)
            self.bot.send_video.assert_not_awaited();self.bot.send_message.assert_awaited_once()
            filename.write_bytes(b'fixture')
            self.bot.send_video.side_effect=TelegramBadRequest(method=SendVideo(chat_id=-100,video='v'),message='invalid video')
            await self.middleware.announce(self.bot,-100,3,'User',30)
            self.assertEqual(self.bot.send_message.await_count,2)

    async def test_uncertain_video_delivery_does_not_duplicate_notice(self):
        from aiogram.exceptions import TelegramNetworkError
        from aiogram.methods import SendVideo
        filename=Path(self.temp.name)/'Muth.mp4';filename.write_bytes(b'fixture')
        self.bot.send_video=AsyncMock(side_effect=TelegramNetworkError(method=SendVideo(chat_id=-100,video='v'),message='timeout'))
        with patch.object(cm,'MUTE_VIDEO_PATH',filename):await self.middleware.announce(self.bot,-100,3,'User',30)
        self.bot.send_message.assert_not_awaited()

    async def test_reaction_removed_and_telegram_reactions_disabled_until_deadline(self):
        await self.emit(message=self.message(10,uid=1,message_thread_id=77))
        await self.react()
        calls=[call.args[1] for call in self.bot.session.make_request.await_args_list]
        restriction=next(call for call in calls if isinstance(call,cm.RestrictReactions))
        self.assertEqual(restriction.until_date,2800)
        self.assertIs(restriction.permissions['can_react_to_messages'],False)
        self.assertIs(restriction.model_dump()['permissions']['can_send_messages'],False)
        removal=next(call for call in calls if isinstance(call,cm.DeleteUserReaction))
        self.assertEqual((removal.chat_id,removal.message_id,removal.user_id),(-100,10,3))
        self.assertEqual(self.bot.send_message.await_args.kwargs['message_thread_id'],77)
        self.bot.session.make_request.reset_mock()
        self.now=1100
        await self.react(mid=99,emoji='👍')
        calls=[call.args[1] for call in self.bot.session.make_request.await_args_list]
        self.assertEqual(next(call for call in calls if isinstance(call,cm.DeleteUserReaction)).message_id,99)
        self.assertEqual(next(call for call in calls if isinstance(call,cm.RestrictReactions)).until_date,2800)
        self.bot.send_message.assert_awaited_once()

    async def test_stale_video_id_reuploads_and_invalid_topic_retries(self):
        from types import SimpleNamespace
        from aiogram.exceptions import TelegramBadRequest
        from aiogram.methods import SendVideo
        filename=Path(self.temp.name)/'Muth.mp4';filename.write_bytes(b'fixture')
        cm._video_ids.clear()
        self.bot.send_video=AsyncMock(return_value=SimpleNamespace(video=SimpleNamespace(file_id='cached')))
        await self.middleware.announce(self.bot,-100,3,'User',30)
        self.bot.send_video.side_effect=[
            TelegramBadRequest(method=SendVideo(chat_id=-100,video='cached'),message='wrong file identifier'),
            SimpleNamespace(video=SimpleNamespace(file_id='fresh'))]
        await self.middleware.announce(self.bot,-100,4,'User',30)
        self.assertIsInstance(self.bot.send_video.await_args.kwargs['video'],cm.FSInputFile)
        self.bot.send_video.side_effect=[
            TelegramBadRequest(method=SendVideo(chat_id=-100,video='fresh'),message='message thread not found'),
            SimpleNamespace(video=SimpleNamespace(file_id='fresh'))]
        await self.middleware.announce(self.bot,-100,5,'User',30,77)
        self.assertNotIn('message_thread_id',self.bot.send_video.await_args.kwargs)
        self.bot.send_message.assert_not_awaited()

    async def test_reaction_near_expiry_does_not_create_permanent_restriction(self):
        await asyncio.to_thread(cm.write_value,cm.mute_key(-100,3),self.now+20)
        await self.middleware.enforce(self.bot,-100,3,self.now+20,[10])
        calls=[call.args[1] for call in self.bot.session.make_request.await_args_list]
        actions=[call for call in calls if not isinstance(call,cm.GetGroupAdministrators)]
        self.assertEqual(len(actions),1)
        self.assertIsInstance(actions[0],cm.DeleteUserReaction)

    async def test_startup_restores_old_handled_mute_without_extending_or_announcing(self):
        await self.emit(message=self.message(10,uid=1))
        await self.react()
        self.telegram_members.clear()  # simulate a timer from the old version
        self.bot.session.make_request.reset_mock()
        self.now=2000  # original violation is now outside the history window
        self.restart()
        self.assertEqual(await self.middleware.scan(self.bot),(0,0))
        self.assertIs(self.telegram_members[(-100,3)]['can_react_to_messages'],False)
        self.assertEqual(self.telegram_members[(-100,3)]['until_date'],2800)
        self.bot.send_message.assert_awaited_once()
        self.now=2800
        self.bot.session.make_request.reset_mock()
        await self.middleware.scan(self.bot)
        self.bot.session.make_request.assert_not_awaited()

    async def test_restore_skips_disabled_feature_other_groups_and_near_expiry(self):
        for chat,uid,until in [(-100,3,2800),(-200,4,2800),(-100,5,1020)]:
            await asyncio.to_thread(cm.write_value,cm.mute_key(chat,uid),until)
        await asyncio.to_thread(rules.save_config,'toggle')
        await self.middleware.scan(self.bot)
        self.bot.session.make_request.assert_not_awaited()
        await asyncio.to_thread(rules.save_config,'toggle')
        await self.middleware.scan(self.bot)
        self.assertEqual(set(self.telegram_members),{(-100,3)})

    async def test_server_ignoring_reaction_permission_is_reported(self):
        self.bot.session.make_request.side_effect=None
        self.bot.session.make_request.return_value={
            'status':'restricted','can_send_messages':False,
            'can_react_to_messages':True,'until_date':2800}
        with self.assertLogs(cm.log,level='ERROR') as logs:
            self.assertFalse(await self.middleware.verify_restriction(self.bot,-100,3,2800))
        self.assertIn('SCM_MODERATION_RESTRICTION_NOT_APPLIED',logs.output[0])

    async def test_reaction_permission_reaches_http_form_on_old_sdk(self):
        import json
        method=cm.RestrictReactions(chat_id=-100,user_id=3,
            permissions={'can_send_messages':False,'can_react_to_messages':False},until_date=2800)
        form=self.bot.session.build_form_data(self.bot,method)
        fields={header['name']:value for header,_,value in form._fields}
        self.assertIs(json.loads(fields['permissions'])['can_react_to_messages'],False)
        self.assertEqual(fields['use_independent_chat_permissions'],'true')

    async def mute_click(self,data,uid=1,chat=-100):
        await self.emit(callback_query={'id':'click','from':{'id':uid,'is_bot':False,'first_name':'Root'},
            'chat_instance':'instance','data':data,'message':self.message(0,uid=123456789,chat=chat,
                ephemeral_message_id=90)})

    async def test_mute_command_private_menu_and_unmute_survive_restart_and_replay(self):
        await self.emit(message=self.message(10,uid=1))
        await self.react()
        self.now=1100
        self.bot.session.make_request.reset_mock()
        await self.emit(message=self.message(80,uid=1,text='/мут',message_thread_id=77))
        self.delete.assert_awaited_with(chat_id=-100,message_id=80)
        calls=[c.args[1] for c in self.bot.session.make_request.await_args_list]
        menu=next(c for c in calls if isinstance(c,SendMessage))
        self.assertEqual(menu.model_extra['ephemeral_message_parameters'],{'receiver_user_id':1})
        self.assertEqual(menu.message_thread_id,77)
        payload=menu.reply_markup.inline_keyboard[0][0].callback_data
        self.assertLessEqual(len(payload.encode()),64)
        await self.mute_click(payload)
        self.assertIs(self.telegram_members[(-100,3)]['can_react_to_messages'],True)
        self.assertEqual(self.telegram_members[(-100,3)]['until_date'],0)
        self.assertEqual(await asyncio.to_thread(cm.read_value,cm.mute_key(-100,3)),'0')
        self.restart()
        await self.emit(message=self.message(81))
        self.assertIn(81,self.reached)
        await self.react(date=1000)
        await self.middleware.scan(self.bot)
        self.assertEqual(await self.middleware.deadline(-100,3,self.now),0)
        self.now=1102
        await self.react(date=1102)
        self.assertGreater(await self.middleware.deadline(-100,3,self.now),self.now)

    async def test_mute_menu_rejects_ordinary_user_and_another_admin_click(self):
        await self.emit(message=self.message(80,text='/мут'))
        self.assertTrue(all(isinstance(c.args[1],cm.GetGroupAdministrators)
            for c in self.bot.session.make_request.await_args_list))
        await asyncio.to_thread(cm.write_value,cm.mute_key(-100,3),2800)
        await self.mute_click('aum:1:-100:u:3:2800',uid=4)
        self.assertEqual(await self.middleware.deadline(-100,3,self.now),2800)
        self.assertFalse(self.telegram_members)
        with patch.object(cm,'is_super_admin',lambda uid:uid in (1,2)):
            await self.mute_click('aum:1:-100:u:3:2800',uid=2)
        self.assertFalse(self.telegram_members)

    async def test_stale_button_cannot_lift_a_new_mute_and_other_chat_is_rejected(self):
        await asyncio.to_thread(cm.write_value,cm.mute_key(-100,3),2900)
        await self.mute_click('aum:1:-100:u:3:2800')
        await self.mute_click('aum:1:-200:u:3:2900')
        self.assertFalse(self.telegram_members)
        self.assertEqual(await self.middleware.deadline(-100,3,self.now),2900)

    async def test_unmute_failure_keeps_timer_and_queued_enforcement_cannot_remute(self):
        from aiogram.exceptions import TelegramBadRequest
        await asyncio.to_thread(cm.write_value,cm.mute_key(-100,3),2800)
        self.telegram_members[(-100,3)]={'status':'restricted','can_send_messages':False}
        original=self.bot.session.make_request.side_effect
        async def fail(bot,method,**kwargs):
            if isinstance(method,cm.RestrictReactions):
                raise TelegramBadRequest(method=method,message='not enough rights')
            return await original(bot,method,**kwargs)
        self.bot.session.make_request.side_effect=fail
        result=await self.middleware.unmute(self.bot,-100,3,2800,1)
        self.assertIn('Не удалось',result)
        self.assertEqual(await self.middleware.deadline(-100,3,self.now),2800)
        self.bot.session.make_request.side_effect=original
        await self.middleware.unmute(self.bot,-100,3,2800,1)
        self.bot.session.make_request.reset_mock()
        await self.middleware.enforce(self.bot,-100,3,2800,[10])
        self.bot.session.make_request.assert_not_awaited()

    async def test_menu_pagination_and_failed_private_delivery_never_publish_fallback(self):
        from aiogram.exceptions import TelegramBadRequest
        for uid in range(3,13):
            await asyncio.to_thread(cm.write_value,cm.mute_key(-100,uid),2800)
        await self.middleware.mute_menu(self.bot,-100,1)
        calls=[c.args[1] for c in self.bot.session.make_request.await_args_list]
        menu=next(c for c in calls if isinstance(c,SendMessage))
        self.assertEqual(len(menu.reply_markup.inline_keyboard),9)
        await self.mute_click(menu.reply_markup.inline_keyboard[-1][0].callback_data)
        calls=[c.args[1] for c in self.bot.session.make_request.await_args_list]
        self.assertEqual(len([c for c in calls if isinstance(c,SendMessage)][-1].reply_markup.inline_keyboard),3)
        self.bot.session.make_request.side_effect=TelegramBadRequest(
            method=menu,message='ephemeral not supported')
        await self.middleware.private_mute_reply(self.bot,-100,1,'private list')
        self.bot.send_message.assert_awaited_once_with(chat_id=1,text='private list',reply_markup=None,parse_mode=None)

    async def test_unmute_application_only_timer_needs_no_telegram_restriction_write(self):
        await asyncio.to_thread(cm.write_value,cm.mute_key(-100,3),2800)
        result=await self.middleware.unmute(self.bot,-100,3,2800,1)
        self.assertIn('✅',result)
        self.assertFalse(any(isinstance(c.args[1],cm.RestrictReactions)
            for c in self.bot.session.make_request.await_args_list))
        self.assertEqual(await self.middleware.deadline(-100,3,self.now),0)

    async def test_unmute_restores_group_defaults_without_granting_extra_powers(self):
        await asyncio.to_thread(cm.write_value,cm.mute_key(-100,3),2800)
        self.telegram_members[(-100,3)]={'status':'restricted','can_send_messages':False}
        original=self.bot.session.make_request.side_effect
        async def no_extra(bot,method,**kwargs):
            if isinstance(method,cm.RestrictReactions):
                for key in ('can_pin_messages','can_change_info','can_manage_topics','can_edit_tag'):
                    self.assertIs(method.permissions[key],False)
            return await original(bot,method,**kwargs)
        self.bot.session.make_request.side_effect=no_extra
        self.assertIn('✅',await self.middleware.unmute(self.bot,-100,3,2800,1))

    async def test_unmute_ignored_by_server_keeps_timer_and_shows_actual_error(self):
        from aiogram.exceptions import TelegramBadRequest
        await asyncio.to_thread(cm.write_value,cm.mute_key(-100,3),2800)
        self.telegram_members[(-100,3)]={'status':'restricted','can_send_messages':False}
        original=self.bot.session.make_request.side_effect
        async def ignore(bot,method,**kwargs):
            if isinstance(method,cm.RestrictReactions):return True
            return await original(bot,method,**kwargs)
        self.bot.session.make_request.side_effect=ignore
        self.assertNotIn('✅',await self.middleware.unmute(self.bot,-100,3,2800,1))
        self.assertEqual(await self.middleware.deadline(-100,3,self.now),2800)
        async def fail(bot,method,**kwargs):
            if isinstance(method,cm.RestrictReactions):
                raise TelegramBadRequest(method=method,message='CHAT_ADMIN_REQUIRED')
            return await original(bot,method,**kwargs)
        self.bot.session.make_request.side_effect=fail
        self.assertIn('CHAT_ADMIN_REQUIRED',await self.middleware.unmute(self.bot,-100,3,2800,1))

    async def test_all_admin_roles_can_exchange_configured_replies_and_reactions(self):
        self.bot_admins.add(2)
        self.group_admins[-100]={4,5}
        await asyncio.to_thread(rules.save_config,'add_word','неуч')
        for uid in (1,2,4,5):
            await self.emit(message=self.message(100+uid,uid=uid))
        for uid in (1,2,4,5):
            for target in (1,2,4,5):
                if target==uid:continue
                await self.react(mid=100+target,uid=uid)
                await self.emit(message=self.message(200+uid*10+target,uid=uid,text='неуч',
                    reply_to_message=self.message(100+target,uid=target)))
            self.assertEqual(await self.middleware.deadline(-100,uid,self.now),0)
        self.delete.assert_not_awaited()
        self.bot.send_message.assert_not_awaited()

    async def test_ordinary_users_are_muted_for_targeting_bot_and_group_admins(self):
        self.bot_admins.add(2)
        self.group_admins[-100]={4}
        await asyncio.to_thread(rules.save_config,'add_word','неуч')
        for target,uid in ((2,6),(4,7)):
            await self.emit(message=self.message(100+target,uid=target))
            await self.react(mid=100+target,uid=uid)
            self.assertGreater(await self.middleware.deadline(-100,uid,self.now),self.now)
            await self.emit(message=self.message(200+target,uid=uid+10,text='неуч',
                reply_to_message=self.message(100+target,uid=target)))
            self.assertGreater(await self.middleware.deadline(-100,uid+10,self.now),self.now)

    async def test_bot_and_group_admins_can_open_private_menu_and_unmute(self):
        self.bot_admins.add(2)
        self.group_admins[-100]={4}
        for admin,uid in ((2,6),(4,7)):
            await asyncio.to_thread(cm.write_value,cm.mute_key(-100,uid),2800)
            self.bot.session.make_request.reset_mock()
            await self.emit(message=self.message(100+admin,uid=admin,text='/мут'))
            menus=[c.args[1] for c in self.bot.session.make_request.await_args_list
                if isinstance(c.args[1],SendMessage)]
            self.assertEqual(len(menus),1)
            self.assertEqual(menus[0].model_extra['ephemeral_message_parameters']['receiver_user_id'],admin)
            payload=next(row[0].callback_data for row in menus[0].reply_markup.inline_keyboard
                if f':u:{uid}:' in row[0].callback_data)
            await self.mute_click(payload,uid=admin)
            self.assertEqual(await self.middleware.deadline(-100,uid,self.now),0)

    async def test_revoked_or_other_group_admin_cannot_unmute(self):
        self.group_admins[-100]={4}
        self.group_admins[-200]={5}
        await asyncio.to_thread(cm.write_value,cm.mute_key(-100,3),2800)
        await self.emit(message=self.message(100,uid=4,text='/мут'))
        self.group_admins[-100]=set()
        await self.mute_click('aum:4:-100:u:3:2800',uid=4)
        await self.mute_click('aum:5:-100:u:3:2800',uid=5)
        result=await self.middleware.unmute(self.bot,-100,3,2800,4)
        self.assertNotIn('✅',result)
        self.assertEqual(await self.middleware.deadline(-100,3,self.now),2800)

    async def test_old_admin_mute_is_cleared_and_never_reapplied_by_scan(self):
        self.bot_admins.add(2)
        self.group_admins[-100]={4}
        for uid in (1,2,4):
            await asyncio.to_thread(cm.write_value,cm.mute_key(-100,uid),2800)
            await asyncio.to_thread(rules.record,-100,uid,100+uid,'message',1000,'🤡',1,'Admin')
        self.restart()
        await self.middleware.scan(self.bot)
        for uid in (1,2,4):
            self.assertEqual(await self.middleware.deadline(-100,uid,self.now),0)
            await self.emit(message=self.message(200+uid,uid=uid,text='🤡',reply=10))
            self.assertIn(200+uid,self.reached)
        self.delete.assert_not_awaited()
        calls=[c.args[1] for c in self.bot.session.make_request.await_args_list]
        self.assertFalse(any(isinstance(c,cm.RestrictReactions) and c.until_date for c in calls))

    async def test_unknown_group_roles_allow_neither_automatic_punishment_nor_unmute(self):
        from aiogram.exceptions import TelegramNetworkError
        original=self.bot.session.make_request.side_effect
        async def unavailable(bot,method,**kwargs):
            if isinstance(method,cm.GetGroupAdministrators):
                raise TelegramNetworkError(method=method,message='timeout')
            return await original(bot,method,**kwargs)
        self.bot.session.make_request.side_effect=unavailable
        await self.emit(message=self.message(10,uid=1))
        await self.emit(message=self.message(11,text='🤡',reply=10))
        await self.react()
        await self.emit(message=self.message(12,text='/мут'))
        self.assertEqual(await self.middleware.deadline(-100,3,self.now),0)
        self.delete.assert_not_awaited()
        self.assertFalse(any(isinstance(c.args[1],(cm.RestrictReactions,SendMessage))
            for c in self.bot.session.make_request.await_args_list))

    async def test_standalone_emoji_in_main_chat_or_topic_never_creates_a_penalty(self):
        self.bot_admins.add(2)
        self.group_admins[-100]={4}
        for uid in (1,2,3,4):
            await self.emit(message=self.message(100+uid,uid=uid,text='🤡'))
            await self.emit(message=self.message(200+uid,uid=uid,text='🤡',
                message_thread_id=10,is_topic_message=True,reply=10))
            self.assertIn(100+uid,self.reached)
            self.assertIn(200+uid,self.reached)
            self.assertEqual(await self.middleware.deadline(-100,uid,self.now),0)
        await self.middleware.scan(self.bot)
        self.delete.assert_not_awaited()
        self.bot.send_message.assert_not_awaited()

    async def test_real_addressed_reply_in_topic_still_mutes_ordinary_user(self):
        await self.emit(message=self.message(100,text='🤡',reply=11,
            message_thread_id=10,is_topic_message=True))
        self.assertGreater(await self.middleware.deadline(-100,3,self.now),self.now)

    async def test_penalty_creation_itself_rejects_every_admin_role(self):
        self.bot_admins.add(2)
        self.group_admins[-100]={4}
        for uid in (1,2,4):
            active,new,until=await self.middleware.penalize(-100,uid,self.now,rules.config(),self.bot)
            self.assertFalse(active)
            self.assertFalse(new)
            self.assertEqual(await self.middleware.deadline(-100,uid,self.now),0)

    async def test_superadmin_panel_button_unmutes_in_dm_without_group_messages(self):
        from keyboards import Keyboards
        text='🔊 Размьютить участника'
        self.assertIn(text,[b.text for row in Keyboards.admin_danger_zone_reply(True).keyboard for b in row])
        self.assertNotIn(text,[b.text for row in Keyboards.admin_danger_zone_reply(False).keyboard for b in row])
        self.assertIn('amod:unmute',[b.callback_data for row in rules.keyboard(rules.config()).inline_keyboard for b in row])
        await asyncio.to_thread(cm.write_value,cm.mute_key(-100,3),2800)
        await self.emit(message=self.message(100,uid=1,text=text,chat=1))
        menu=self.bot.send_message.await_args.kwargs
        self.assertEqual(menu['chat_id'],1)
        payload=menu['reply_markup'].inline_keyboard[0][0].callback_data
        await self.mute_click(payload,uid=1,chat=1)
        self.assertEqual(await self.middleware.deadline(-100,3,self.now),0)
        self.assertEqual(self.bot.send_message.await_args.kwargs['chat_id'],1)
        self.assertIn('✅',self.bot.send_message.await_args.kwargs['text'])
        self.assertFalse(any(isinstance(c.args[1],SendMessage)
            for c in self.bot.session.make_request.await_args_list))

    async def test_private_panel_selector_scopes_groups_and_rejects_ordinary_user(self):
        await asyncio.to_thread(cm.write_value,'required_chat_id',-200)
        for chat in (-100,-200):
            await asyncio.to_thread(cm.write_value,cm.mute_key(chat,3),2800)
        await self.emit(message=self.message(100,uid=3,text='🔊 Размьютить участника',chat=3))
        self.bot.send_message.assert_not_awaited()
        await self.emit(message=self.message(101,uid=1,text='🔊 Размьютить участника',chat=1))
        menu=self.bot.send_message.await_args.kwargs
        self.assertEqual(len(menu['reply_markup'].inline_keyboard),2)
        await self.mute_click('aum:1:-100:p:0',uid=1,chat=1)
        menu=self.bot.send_message.await_args.kwargs
        payload=menu['reply_markup'].inline_keyboard[0][0].callback_data
        await self.mute_click(payload,uid=1,chat=1)
        self.assertEqual(await self.middleware.deadline(-100,3,self.now),0)
        self.assertEqual(await self.middleware.deadline(-200,3,self.now),2800)

    async def test_automoderation_panel_unmute_button_uses_private_menu(self):
        from types import SimpleNamespace
        await asyncio.to_thread(cm.write_value,cm.mute_key(-100,3),2800)
        state=SimpleNamespace(clear=AsyncMock())
        callback=SimpleNamespace(from_user=SimpleNamespace(id=1),data='amod:unmute',
            message=SimpleNamespace(chat=SimpleNamespace(type='private')),answer=AsyncMock(),bot=self.bot)
        with patch.object(rules,'is_super_admin',lambda uid:uid==1):
            await rules.click(callback,state)
        state.clear.assert_awaited_once()
        self.assertEqual(self.bot.send_message.await_args.kwargs['chat_id'],1)
        self.assertIn('Кого размьютить',self.bot.send_message.await_args.kwargs['text'])
