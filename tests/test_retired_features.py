"""Removal regression: no live moderation, old restrictions retired safely."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock
from sqlalchemy import create_engine, text, inspect
from sqlalchemy.orm import sessionmaker
from aiogram.exceptions import TelegramBadRequest
import models
import retired_features as retired


class RetiredFeatureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.engine=create_engine('sqlite:///'+str(Path(self.temp.name)/'data.db'))
        models.Base.metadata.create_all(self.engine)
        self.session=sessionmaker(bind=self.engine)
        self.patch=patch.object(retired,'SessionLocal',self.session);self.patch.start()
        self.until=int(time.time())+1800
        self.member={'status':'restricted','can_send_messages':False,'until_date':self.until}
        self.defaults={key:True for key in retired.PERMISSIONS[:11]}
        self.defaults['can_invite_users']=True
        async def call(method):
            if isinstance(method,retired.ReadMember):return dict(self.member)
            if isinstance(method,retired.ReadChat):return {'permissions':dict(self.defaults)}
            if isinstance(method,retired.RestorePermissions):
                self.member={'status':'member'};return True
            raise AssertionError(type(method))
        self.bot=AsyncMock(side_effect=call)
        with self.session() as db:
            db.execute(text('CREATE TABLE scm_moderation_recent (id INTEGER PRIMARY KEY)'))
            db.add(models.Settings(key='clown_mute:-100:3',value=str(self.until)))
            db.add(models.Settings(key='clown_target:-100:20',value='1'))
            db.add(models.Settings(key='scm_group_automoderation',value='{"enabled":true}'))
            db.add(models.Settings(key='unrelated_setting',value='preserve'))
            db.commit()

    async def asyncTearDown(self):
        self.patch.stop();self.engine.dispose();self.temp.cleanup()

    def settings(self):
        with self.session() as db:return dict(db.query(models.Settings.key,models.Settings.value).all())

    async def test_cleanup_restores_defaults_removes_old_data_and_runs_once(self):
        await retired.cleanup_retired_chat_penalties(self.bot)
        calls=[c.args[0] for c in self.bot.await_args_list]
        restore=next(c for c in calls if isinstance(c,retired.RestorePermissions))
        self.assertIs(restore.permissions['can_send_messages'],True)
        self.assertIs(restore.permissions['can_react_to_messages'],True)
        self.assertIs(restore.permissions['can_manage_topics'],False)
        self.assertEqual(restore.until_date,0)
        self.assertEqual(self.settings(),{'unrelated_setting':'preserve',retired.DONE:'done'})
        self.assertNotIn('scm_moderation_recent',inspect(self.engine).get_table_names())
        self.bot.reset_mock();await retired.cleanup_retired_chat_penalties(self.bot)
        self.bot.assert_not_awaited()

    async def test_expired_timers_need_no_telegram_requests(self):
        with self.session() as db:
            db.query(models.Settings).filter_by(key='clown_mute:-100:3').one().value='1000'
            db.commit()
        await retired.cleanup_retired_chat_penalties(self.bot)
        self.bot.assert_not_awaited()
        self.assertNotIn('clown_mute:-100:3',self.settings())

    async def test_application_only_mute_clears_without_permissions_write(self):
        self.member={'status':'member'}
        await retired.cleanup_retired_chat_penalties(self.bot)
        self.assertEqual(self.bot.await_count,1)
        self.assertNotIn('clown_mute:-100:3',self.settings())

    async def test_new_manual_restriction_is_preserved(self):
        self.member['until_date']=self.until+600
        await retired.cleanup_retired_chat_penalties(self.bot)
        self.assertEqual(self.bot.await_count,1)
        self.assertEqual(self.member['until_date'],self.until+600)

    async def test_telegram_failure_preserves_timer_for_next_startup_retry(self):
        original=self.bot.side_effect
        async def fail(method):
            if isinstance(method,retired.RestorePermissions):
                raise TelegramBadRequest(method=method,message='not enough rights')
            return await original(method)
        self.bot.side_effect=fail
        await retired.cleanup_retired_chat_penalties(self.bot)
        self.assertIn('clown_mute:-100:3',self.settings())
        self.assertNotIn(retired.DONE,self.settings())
        self.bot.side_effect=original
        await retired.cleanup_retired_chat_penalties(self.bot)
        self.assertEqual(self.settings()[retired.DONE],'done')

    async def test_server_not_restoring_permissions_is_not_marked_complete(self):
        original=self.bot.side_effect
        async def ignore(method):
            if isinstance(method,retired.RestorePermissions):return True
            return await original(method)
        self.bot.side_effect=ignore
        await retired.cleanup_retired_chat_penalties(self.bot)
        self.assertIn('clown_mute:-100:3',self.settings())
        self.assertNotIn(retired.DONE,self.settings())

    def test_removed_buttons_modules_and_reaction_subscription_are_absent(self):
        from keyboards import Keyboards
        labels=[b.text for row in Keyboards.admin_danger_zone_reply(True).keyboard for b in row]
        self.assertNotIn('🛡 Автомодерация',labels)
        self.assertNotIn('🔊 Размьютить участника',labels)
        root=Path(__file__).resolve().parents[1]
        self.assertFalse((root/'clown_moderation.py').exists())
        self.assertFalse((root/'moderation_rules.py').exists())
        source=(root/'bot.py').read_text()
        self.assertNotIn('ClownModerationMiddleware',source)
        self.assertNotIn('moderation.scan',source)
        self.assertNotIn('"message_reaction"',source)
