"""Announcement replacement must keep one current topic post per SCM slot."""
import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base
import handlers


class AnnouncementReplacementTests(unittest.TestCase):
    def make_bot(self, *, send_error=None, delete_error=None):
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="scm_test")),
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=88)),
            delete_message=AsyncMock(),
        )
        if send_error:
            bot.send_message.side_effect = send_error
        if delete_error:
            bot.delete_message.side_effect = delete_error
        return bot

    def test_time_replaces_old_time_in_body_without_touching_other_numbers(self):
        before = "Сегодня в 20:30, от 5 билетов и 400 алмазов. Код 120:30."
        actual = handlers.replace_scm_announcement_wall_time(before, "20:30", "21:15")
        self.assertEqual(actual, "Сегодня в 21:15, от 5 билетов и 400 алмазов. Код 120:30.")
        self.assertEqual(handlers.replace_scm_announcement_wall_time(actual, "21:15", "21:15"), actual)

    def test_second_slot_new_post_is_tracked_and_old_deleted(self):
        slot = SimpleNamespace(slot_number=2, chat_id=-100222, topic_id=22,
                               status="open", announcement_message_id=77)
        db = MagicMock()
        db.get_collection_slot.return_value = slot
        db.get_collection_two_announcement.return_value = "Сегодня в 21:15"
        db.get_collection_two_time.return_value = "21:15"
        db.get_collection_two_thresholds.return_value = {
            "max_donat": 14, "min_tickets": 5, "max_ruby": 6, "min_ruby": 400
        }
        cm = MagicMock()
        cm.__enter__.return_value = db
        bot = self.make_bot()
        with patch.object(handlers, "Database", return_value=cm):
            result = asyncio.run(handlers.publish_current_scm_announcement(bot, 2))
        self.assertEqual(result, "replaced")
        self.assertEqual(slot.announcement_message_id, 88)
        db.db.commit.assert_called_once()
        bot.delete_message.assert_awaited_once_with(-100222, 77)
        self.assertEqual(bot.send_message.await_args.args[0], -100222)
        self.assertEqual(bot.send_message.await_args.kwargs["message_thread_id"], 22)
        self.assertIn("21:15", bot.send_message.await_args.args[1])
        self.assertIn("400", bot.send_message.await_args.args[1])
        self.assertIn("🔔 Уважаемые участники!", bot.send_message.await_args.args[1])
        buttons = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertIn("scmjoin2", buttons[0][0].url)
        self.assertEqual(buttons[1][0].callback_data, "scm_notification_help")

    def test_failure_to_send_does_not_delete_old_announcement(self):
        slot = SimpleNamespace(chat_id=-100222, topic_id=22,
                               status="open", announcement_message_id=77)
        db = MagicMock()
        db.get_collection_slot.return_value = slot
        db.get_collection_two_announcement.return_value = "Сегодня в 21:15"
        db.get_collection_two_time.return_value = "21:15"
        db.get_collection_two_thresholds.return_value = {
            "max_donat": 0, "max_ruby": 0
        }
        cm = MagicMock()
        cm.__enter__.return_value = db
        bot = self.make_bot(send_error=RuntimeError("Telegram unavailable"))
        with patch.object(handlers, "Database", return_value=cm):
            with self.assertRaises(ValueError):
                asyncio.run(handlers.publish_current_scm_announcement(bot, 2))
        self.assertEqual(slot.announcement_message_id, 77)
        bot.delete_message.assert_not_awaited()
        db.db.commit.assert_not_called()

    def test_no_auto_post_in_unpublished_draft_but_manual_send_works(self):
        slot = SimpleNamespace(chat_id=-100222, topic_id=22,
                               status="draft", announcement_message_id=None)
        db = MagicMock()
        db.get_collection_slot.return_value = slot
        db.get_collection_two_announcement.return_value = "Тестовый анонс"
        db.get_collection_two_time.return_value = "21:00"
        db.get_collection_two_thresholds.return_value = {
            "max_donat": 0, "max_ruby": 0
        }
        cm = MagicMock()
        cm.__enter__.return_value = db
        bot = self.make_bot()
        with patch.object(handlers, "Database", return_value=cm):
            self.assertEqual(asyncio.run(
                handlers.publish_current_scm_announcement(bot, 2)), "not_active")
            bot.send_message.assert_not_awaited()
            self.assertEqual(asyncio.run(
                handlers.publish_current_scm_announcement(bot, 2, force=True)), "published")
        self.assertEqual(slot.announcement_message_id, 88)

    def test_old_delete_permission_failure_is_reported_without_rollback(self):
        slot = SimpleNamespace(chat_id=-100222, topic_id=22,
                               status="open", announcement_message_id=77)
        db = MagicMock()
        db.get_collection_slot.return_value = slot
        db.get_collection_two_announcement.return_value = "Сбор вечером"
        db.get_collection_two_time.return_value = "21:00"
        db.get_collection_two_thresholds.return_value = {
            "max_donat": 0, "max_ruby": 0
        }
        cm = MagicMock()
        cm.__enter__.return_value = db
        bot = self.make_bot(delete_error=PermissionError("No delete right"))
        with patch.object(handlers, "Database", return_value=cm):
            result = asyncio.run(handlers.publish_current_scm_announcement(bot, 2))
        self.assertEqual(result, "delete_failed")
        self.assertEqual(slot.announcement_message_id, 88)
        db.db.commit.assert_called_once()

    def test_first_slot_never_changes_second_slot_tracking(self):
        db = MagicMock()
        db.get_setting.side_effect = lambda key, default="": {
            "party_announce_text": "Вечеринка сегодня в 21:00",
            "party_time": "21:00",
            "announcement_message_id": "50",
            "announcement_chat_id": "-100111",
            "collection_open": "1",
        }.get(key, default)
        cm = MagicMock()
        cm.__enter__.return_value = db
        bot = self.make_bot()
        with (patch.object(handlers, "Database", return_value=cm),
              patch.object(handlers, "get_welcome_chat_id", return_value=-100111),
              patch.object(handlers, "get_welcome_topic_id", return_value=11),
              patch.object(handlers, "get_max_donat", return_value=0),
              patch.object(handlers, "get_max_ruby", return_value=0)):
            result = asyncio.run(handlers.publish_current_scm_announcement(bot, 1))
        self.assertEqual(result, "replaced")
        bot.delete_message.assert_awaited_once_with(-100111, 50)
        db.set_setting.assert_any_call("announcement_message_id", "88")
        db.get_collection_slot.assert_not_called()


class AnnouncementTimeStorageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(tmp.name, "scm.sqlite3"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        p = patch("database.SessionLocal", sessions)
        p.start()
        self.addCleanup(p.stop)

    def test_direct_second_time_change_updates_text_and_wizard_override(self):
        with Database() as db:
            db.configure_collection_slot(
                2, status="draft", chat_id=-100222, topic_id=22,
                settings_json=json.dumps({
                    "start_time": "20:30",
                    "announcement_text": "Сегодня в 20:30, от 5 билетов",
                    "ticket_price": 100, "ruby_price": 1,
                }),
            )
            db.set_collection_two_time("21:00")
            settings = json.loads(db.get_collection_slot(2).settings_json)
            self.assertEqual(settings["start_time"], "21:00")
            self.assertEqual(settings["announcement_text"], "Сегодня в 21:00, от 5 билетов")
            self.assertTrue(settings["announce_override_enabled"])


    def test_separate_announcement_edit_updates_time_after_wizard(self):
        with Database() as db:
            db.configure_collection_slot(
                2, status="open", chat_id=-100222, topic_id=22,
                settings_json=json.dumps({
                    "start_time": "21:00",
                    "announcement_text": "Создан сбор на 21:00",
                    "ticket_price": 100, "ruby_price": 1,
                    "announce_override_enabled": False,
                }),
            )
            db.set_collection_two_announcement("Новое время: 22:15", "22:15")
            self.assertEqual(db.get_collection_two_time(), "22:15")
            self.assertEqual(db.get_collection_two_announcement(), "Новое время: 22:15")
            self.assertTrue(json.loads(db.get_collection_slot(2).settings_json)[
                "announce_override_enabled"])


if __name__ == "__main__":
    unittest.main()
