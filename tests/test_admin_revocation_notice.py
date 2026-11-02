"""Announce a successful SCM Bot admin revocation once, after commit."""
import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from database import Database
from models import Base, Participant, SalariedAdmin
import handlers

USER = 777000111
CHAT = -100123456


class RevocationNoticeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(self.tmp.name, "test.db"))
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        p = patch("database.SessionLocal", sessionmaker(bind=engine))
        p.start()
        self.addCleanup(p.stop)
        for name, result in (("get_welcome_chat_id", CHAT), ("get_welcome_topic_id", 42)):
            p = patch.object(handlers, name, return_value=result)
            p.start()
            self.addCleanup(p.stop)
        Database._settings_cache.clear()
        self.addCleanup(Database._settings_cache.clear)
        with Database() as db:
            db.set_setting("dynamic_admin_ids", f"{USER},777000222")
            db.db.add(Participant(user_id=USER, name="Мария <SCM>", username="maria"))
            db.db.add(SalariedAdmin(chat_id=CHAT, user_id=USER, monthly_salary=500))
            db.db.commit()

    def test_removal_commits_once_and_keeps_user_registration(self):
        result = handlers._remove_dynamic_admin_record(USER)
        self.assertTrue(result["removed"])
        self.assertEqual(result["name"], "Мария <SCM>")
        self.assertFalse(handlers._remove_dynamic_admin_record(USER)["removed"])
        with Database() as db:
            self.assertEqual(db.get_setting("dynamic_admin_ids"), "777000222")
            self.assertIsNone(db.get_salaried_admin(CHAT, USER))
            self.assertIsNotNone(db.get_participant(USER))

    def test_static_admin_cannot_be_announced_as_revoked(self):
        with patch.object(handlers.config, "ADMIN_IDS", [USER]):
            self.assertTrue(handlers._remove_dynamic_admin_record(USER)["protected"])
        with Database() as db:
            self.assertIn(str(USER), db.get_setting("dynamic_admin_ids"))

    def callback(self):
        return SimpleNamespace(
            data=f"admin_remove_dynamic_{USER}", from_user=SimpleNamespace(id=123),
            bot=SimpleNamespace(send_message=AsyncMock()), answer=AsyncMock(),
            message=SimpleNamespace(answer=AsyncMock()))

    def test_group_notice_has_name_and_safe_html_only_after_success(self):
        async def run():
            cb = self.callback()
            async def db_run(fn, *args):
                return fn(*args)
            with (patch.object(handlers, "is_super_admin", return_value=True),
                  patch.object(handlers, "_run_bot_db", side_effect=db_run),
                  patch.object(handlers, "build_remove_admin_screen", return_value=("screen", None)),
                  patch.object(handlers, "send_callback_with_background", new_callable=AsyncMock)):
                await handlers.handle_remove_dynamic_admin_cb(cb)
                await handlers.handle_remove_dynamic_admin_cb(cb)
            cb.bot.send_message.assert_awaited_once()
            sent = cb.bot.send_message.await_args
            self.assertEqual(sent.args[0], CHAT)
            self.assertIn("Мария &lt;SCM&gt;", sent.args[1])
            self.assertIn(str(USER), sent.args[1])
            self.assertIn("несоблюдением правил", sent.args[1])
            self.assertEqual(sent.kwargs["message_thread_id"], 42)
        asyncio.run(run())

    def test_notice_failure_does_not_restore_admin_rights(self):
        async def run():
            cb = self.callback()
            cb.bot.send_message.side_effect = RuntimeError("no rights")
            async def db_run(fn, *args):
                return fn(*args)
            with (patch.object(handlers, "is_super_admin", return_value=True),
                  patch.object(handlers, "_run_bot_db", side_effect=db_run),
                  patch.object(handlers, "build_remove_admin_screen", return_value=("screen", None)),
                  patch.object(handlers, "send_callback_with_background", new_callable=AsyncMock)):
                await handlers.handle_remove_dynamic_admin_cb(cb)
            cb.message.answer.assert_awaited_once()
            with Database() as db:
                self.assertNotIn(str(USER), db.get_setting("dynamic_admin_ids"))
        asyncio.run(run())

    def test_non_superadmin_cannot_revoke_or_publish_notice(self):
        async def run():
            cb = self.callback()
            with patch.object(handlers, "is_super_admin", return_value=False):
                await handlers.handle_remove_dynamic_admin_cb(cb)
            cb.bot.send_message.assert_not_awaited()
            with Database() as db:
                self.assertIn(str(USER), db.get_setting("dynamic_admin_ids"))
        asyncio.run(run())
