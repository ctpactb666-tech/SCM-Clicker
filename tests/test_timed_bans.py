"""Regression checks for SCM timed warning /delete command."""
import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import timed_bans
from database import Database
from models import Base, TimedBotUserBan


class TimedBanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="scm-timed-ban-")
        self.addCleanup(directory.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(directory.name, "test.sqlite"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        database_patch = patch("database.SessionLocal", sessions)
        database_patch.start()
        self.addCleanup(database_patch.stop)
        admin_patch = patch.object(timed_bans, "is_admin", side_effect=lambda uid: uid == 999)
        admin_patch.start()
        self.addCleanup(admin_patch.stop)
        Database._settings_cache.clear()
        self.start = datetime(2026, 10, 27, 16, 0, 0)

    def schedule(self, user_id=1658607103, minutes=10):
        return timed_bans.start_timed_ban(
            user_id=user_id, admin_id=999, chat_id=-10033001, thread_id=45,
            warning="через 10 минут будешь заблокирован, если не выполнишь условия",
            minutes=minutes, now=self.start,
        )

    def test_parse_message_with_trailing_delete_and_time(self):
        self.assertEqual(
            timed_bans.parse_timed_ban(
                "id1658607103 через 10 минут будешь заблокирован, если не выполнишь условия. /delete"),
            (1658607103, 10,
             "через 10 минут будешь заблокирован, если не выполнишь условия."),
        )
        self.assertIsNone(timed_bans.parse_timed_ban(
            "текст id1658607103 через 10 минут /delete"))
        self.assertIsNone(timed_bans.parse_timed_ban(
            "id1658607103 через 10 минут /delete что-то еще"))
        with self.assertRaises(ValueError):
            timed_bans.parse_timed_ban("id1658607103 через 0 минут /delete")
        with self.assertRaises(ValueError):
            timed_bans.parse_timed_ban("id1658607103 через 2000 минут /delete")

    def test_restart_safe_exact_minute_steps_and_final_database_block(self):
        self.schedule()
        info = timed_bans.claim_timed_ban_step(1658607103, self.start)
        self.assertEqual(info["minutes"], 10)
        self.assertIsNone(timed_bans.claim_timed_ban_step(
            1658607103, self.start + timedelta(seconds=5)))
        self.assertEqual(timed_bans.claim_timed_ban_step(
            1658607103, self.start + timedelta(minutes=1))["minutes"], 9)
        # All state comes from DB, not asyncio.sleep or process-local dictionaries.
        with Database() as db:
            stored = db.db.query(TimedBotUserBan).filter_by(user_id=1658607103).one()
            self.assertEqual(stored.state, "active")
            self.assertEqual(stored.last_remaining, 9)
            self.assertFalse(db.is_user_blocked(1658607103))
        finished = timed_bans.claim_timed_ban_step(
            1658607103, self.start + timedelta(minutes=10))
        self.assertEqual(finished["minutes"], 0)
        self.assertIsNone(timed_bans.claim_timed_ban_step(
            1658607103, self.start + timedelta(minutes=11)))
        with Database() as db:
            self.assertTrue(db.is_user_blocked(1658607103))
            self.assertEqual(db.db.query(TimedBotUserBan)
                             .filter_by(user_id=1658607103).one().state, "done")

    def test_cancellation_and_duplicate_do_not_block(self):
        self.schedule()
        with self.assertRaisesRegex(ValueError, "уже идёт отсчёт"):
            self.schedule()
        timed_bans.cancel_timed_ban(user_id=1658607103, admin_id=999)
        self.assertIsNone(timed_bans.claim_timed_ban_step(
            1658607103, self.start + timedelta(minutes=10)))
        with Database() as db:
            self.assertFalse(db.is_user_blocked(1658607103))

    def test_non_admin_cannot_start_or_cancel_and_admins_cannot_be_targets(self):
        with self.assertRaisesRegex(ValueError, "Только администратор"):
            timed_bans.start_timed_ban(
                user_id=1658607103, admin_id=1, chat_id=-10033001,
                thread_id=None, warning="через 2 минуты", minutes=2,
                now=self.start)
        with self.assertRaisesRegex(ValueError, "администратору"):
            timed_bans.start_timed_ban(
                user_id=999, admin_id=999, chat_id=-10033001,
                thread_id=None, warning="через 2 минуты", minutes=2,
                now=self.start)
        self.schedule()
        with self.assertRaisesRegex(ValueError, "Доступ запрещён"):
            timed_bans.cancel_timed_ban(user_id=1658607103, admin_id=1)

    def test_watchdog_keeps_single_countdown_message_in_chat(self):
        self.schedule()
        bot = MagicMock()
        bot.send_message = AsyncMock(side_effect=[
            SimpleNamespace(message_id=10), SimpleNamespace(message_id=11),
        ])
        bot.delete_message = AsyncMock()
        asyncio.run(timed_bans.run_timed_ban_tick(bot, now=self.start))
        asyncio.run(timed_bans.run_timed_ban_tick(
            bot, now=self.start + timedelta(seconds=5)))
        self.assertEqual(bot.send_message.await_count, 1)
        asyncio.run(timed_bans.run_timed_ban_tick(
            bot, now=self.start + timedelta(minutes=1)))
        self.assertEqual(bot.send_message.await_count, 2)
        bot.delete_message.assert_awaited_once_with(-10033001, 10)
        with Database() as db:
            self.assertEqual(db.db.query(TimedBotUserBan).filter_by(
                user_id=1658607103).one().message_id, 11)


    def test_final_block_survives_failed_video_message_and_retries(self):
        self.schedule()
        bot = MagicMock()
        bot.send_message = AsyncMock(side_effect=[
            RuntimeError("Telegram temporarily unavailable"),
            SimpleNamespace(message_id=100),
        ])
        bot.delete_message = AsyncMock()
        with patch.dict(os.environ, {
                "SCM_BAN_MEDIA": "missing-test-ban-video.mp4",
                "SCM_BAN_MEDIA_FILE_ID": ""}):
            asyncio.run(timed_bans.run_timed_ban_tick(
                bot, now=self.start + timedelta(minutes=10)))
            with Database() as db:
                self.assertTrue(db.is_user_blocked(1658607103))
                self.assertEqual(db.db.query(TimedBotUserBan)
                                 .filter_by(user_id=1658607103).one().state, "announcing")
            asyncio.run(timed_bans.run_timed_ban_tick(
                bot, now=self.start + timedelta(minutes=10, seconds=5)))
            self.assertEqual(bot.send_message.await_count, 1)
            asyncio.run(timed_bans.run_timed_ban_tick(
                bot, now=self.start + timedelta(minutes=10, seconds=25)))
        self.assertEqual(bot.send_message.await_count, 2)
        with Database() as db:
            self.assertEqual(db.db.query(TimedBotUserBan)
                             .filter_by(user_id=1658607103).one().state, "done")

    def test_promoted_dynamic_admin_is_not_blocked_at_deadline(self):
        self.schedule()
        with Database() as db:
            db.set_setting("dynamic_admin_ids", "1658607103")
        result = timed_bans.claim_timed_ban_step(
            1658607103, self.start + timedelta(minutes=10))
        self.assertTrue(result["cancelled_admin"])
        with Database() as db:
            self.assertFalse(db.is_user_blocked(1658607103))
            self.assertEqual(db.db.query(TimedBotUserBan)
                             .filter_by(user_id=1658607103).one().state, "cancelled")

    def test_uploaded_video_is_saved_for_final_announcements(self):
        video_message = MagicMock()
        video_message.from_user.id = 999
        video_message.chat.type = "private"
        video_message.video.file_id = "telegram-mp4-file-id"
        video_message.animation = None
        video_message.answer = AsyncMock()
        with patch.object(timed_bans, "is_super_admin", return_value=True):
            asyncio.run(timed_bans.save_timed_ban_media(video_message))
        with Database() as db:
            self.assertEqual(db.get_setting("scm_ban_media_file_id"),
                             "telegram-mp4-file-id")
            self.assertEqual(db.get_setting("scm_ban_media_type"), "video")


if __name__ == "__main__":
    unittest.main()
