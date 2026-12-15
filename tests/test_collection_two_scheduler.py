"""Regression tests for independent collection 2 scheduling and transitions."""
import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base
import collection_scheduler
import handlers


class CollectionTwoScheduleTests(unittest.TestCase):
    def setUp(self):
        # Never reset scheduled collections in the configured bot database.
        temp = tempfile.TemporaryDirectory(prefix="scm-scheduler-")
        self.addCleanup(temp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(temp.name, "test.sqlite3"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        isolated = patch("database.SessionLocal", sessions)
        isolated.start()
        self.addCleanup(isolated.stop)
        self.tz = ZoneInfo("Europe/Moscow")
        self.settings = {
            "auto_open": True,
            "start_time": "21:00",
            "ticket_price": 100,
            "ruby_price": 50,
        }
        with Database() as db:
            db.configure_collection_slot(
                1, status="draft", chat_id=-100111111, topic_id=11,
            )
            db.configure_collection_slot(
                2, status="draft", chat_id=-100222222, topic_id=22,
                settings_json=json.dumps(self.settings),
            )

    def instant(self, day=19, hour=21, minute=0):
        return datetime(2026, 10, day, hour, minute, tzinfo=self.tz)

    def test_opens_only_during_configured_minute(self):
        with Database() as db:
            self.assertIsNone(db.auto_open_collection_two_if_due(self.instant(hour=20, minute=59)))
            self.assertEqual(db.auto_open_collection_two_if_due(self.instant()), (-100222222, 22))
            self.assertEqual(db.get_collection_slot(2).status, "open")
            self.assertEqual(db.get_collection_slot(1).status, "draft")
            self.assertIsNone(db.auto_open_collection_two_if_due(self.instant()))

    def test_does_not_reopen_after_manual_reset_same_day(self):
        with Database() as db:
            self.assertIsNotNone(db.auto_open_collection_two_if_due(self.instant()))
            db.configure_collection_slot(2, status="draft")
            self.assertIsNone(db.auto_open_collection_two_if_due(self.instant()))
            self.assertIsNone(db.auto_open_collection_two_if_due(self.instant(day=20, hour=20)))
            self.assertIsNotNone(db.auto_open_collection_two_if_due(self.instant(day=20)))

    def test_requires_draft_opt_in_topic_and_valid_prices(self):
        with Database() as db:
            for bad in (
                {"auto_open": False},
                {"ticket_price": 0},
                {"ruby_price": -1},
                {"start_time": "99:99"},
            ):
                db.configure_collection_slot(
                    2, status="draft",
                    settings_json=json.dumps({**self.settings, **bad}),
                )
                self.assertIsNone(db.auto_open_collection_two_if_due(self.instant()))
            db.configure_collection_slot(
                2, status="draft", topic_id=None,
                settings_json=json.dumps(self.settings),
            )
            self.assertIsNone(db.auto_open_collection_two_if_due(self.instant()))
            db.configure_collection_slot(2, status="closed", topic_id=22)
            self.assertIsNone(db.auto_open_collection_two_if_due(self.instant()))

    def test_autofinish_immediately_refreshes_main_chat_notice(self):
        db = MagicMock()
        db.db.query.return_value.filter_by.return_value.first.return_value = MagicMock(
            status="open", settings_json=json.dumps({"game_invitation": {
                "group_message_id": 123,
                "group_posted_at": (datetime.now(timezone.utc)-timedelta(minutes=6)).isoformat(),
            }}))
        db.finish_collection_two_after_invite_if_due.return_value = {
            "status": "closed", "chat_id": None, "topic_id": None
        }
        cm = MagicMock()
        cm.__enter__.return_value = db
        bot = MagicMock()
        with (patch.object(collection_scheduler, "Database", return_value=cm),
              patch.object(handlers, "update_collection_two_slots_message",
                           new_callable=AsyncMock) as board,
              patch.object(handlers, "refresh_scm_main_announcement",
                           new_callable=AsyncMock) as main_notice):
            asyncio.run(collection_scheduler.collection_two_invitation_finish_once(bot))
            board.assert_awaited_once_with(bot)
            main_notice.assert_awaited_once_with(bot)

    def test_idle_finalizers_do_not_acquire_write_locks(self):
        with patch.object(Database, "finish_primary_after_invite_if_due") as primary, \
             patch.object(Database, "finish_collection_two_after_invite_if_due") as second:
            self.assertIsNone(collection_scheduler._finish_primary_after_invite())
            self.assertIsNone(collection_scheduler._finish_second_after_invite())
            primary.assert_not_called()
            second.assert_not_called()

    def test_auto_finish_board_failure_does_not_suppress_other_notifications(self):
        bot = MagicMock()
        bot.send_message = AsyncMock()
        event = {"status":"finished","chat_id":-100222222,"topic_id":22}
        with (patch.object(collection_scheduler,"run_background_db",new=AsyncMock(return_value=event)),
              patch.object(handlers,"update_collection_two_slots_message",new=AsyncMock(side_effect=RuntimeError("board failed"))),
              patch.object(handlers,"refresh_scm_main_announcement",new=AsyncMock()) as refresh):
            asyncio.run(collection_scheduler.collection_two_invitation_finish_once(bot))
            refresh.assert_awaited_once_with(bot)
            bot.send_message.assert_awaited_once()

    def test_rejects_naive_utc_clock(self):
        with Database() as db:
            with self.assertRaises(ValueError):
                db.auto_open_collection_two_if_due(datetime(2026, 10, 19, 21, 0))


if __name__ == "__main__":
    unittest.main()
