"""Regression tests for independent collection 2 scheduling and transitions."""
import json
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from database import Database
from models import init_db


class CollectionTwoScheduleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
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

    def test_second_announcement_persists_and_never_changes_first_slot(self):
        with Database() as db:
            original_first = db.get_collection_slot(1).settings_json
            db.set_collection_two_announcement("Сбор №2 в 20:00, регистрация открыта!")
            self.assertEqual(
                db.get_collection_two_announcement(),
                "Сбор №2 в 20:00, регистрация открыта!",
            )
            self.assertEqual(db.get_collection_slot(1).settings_json, original_first)
            for bad in ("", " " * 5, "x" * 3001):
                with self.assertRaises(ValueError):
                    db.set_collection_two_announcement(bad)
            self.assertEqual(
                db.get_collection_two_announcement(),
                "Сбор №2 в 20:00, регистрация открыта!",
            )

    def test_rejects_naive_utc_clock(self):
        with Database() as db:
            with self.assertRaises(ValueError):
                db.auto_open_collection_two_if_due(datetime(2026, 10, 19, 21, 0))


if __name__ == "__main__":
    unittest.main()
