"""Atomic two-slot wizard publication database regression tests."""
import json
import os
import tempfile
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base


SETTINGS = {
    "start_time": "21:00",
    "announcement_text": "Second collection",
    "ticket_price": 50,
    "ruby_price": 10,
    "max_donat": 5,
    "max_ruby": 3,
    "max_guest": 2,
    "auto_open_enabled": False,
}


class WizardLaunchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="scm-wizard-")
        self.engine = create_engine("sqlite:///" + os.path.join(self.temp.name, "db.sqlite3"))
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        with self.db() as db:
            db.configure_collection_slot(1, status="open", chat_id=-100111, topic_id=11,
                                         settings_json=json.dumps({"seed": "first"}))
            db.configure_collection_slot(2, status="draft", chat_id=-100222, topic_id=22,
                                         settings_json=json.dumps({"seed": "second"}))
            db.set_setting("party_time", "14:00")
            db.set_setting("collection_open", "1")
            db.set_setting("price_per_ticket", "999")

    def db(self):
        d = Database.__new__(Database)
        d.db = self.Session()
        return d

    def tearDown(self):
        self.engine.dispose()
        self.temp.cleanup()

    def test_slot_two_launch_preserves_first_slot_and_global_settings(self):
        with self.db() as db:
            result = db.launch_collection_two_from_wizard(
                mode="manual", settings=dict(SETTINGS), announcement_message_id=321
            )
            self.assertEqual(result.status, "open")
            self.assertEqual(result.mode, "manual")
            self.assertEqual(result.announcement_message_id, 321)
            self.assertEqual(json.loads(result.settings_json)["start_time"], "21:00")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(json.loads(db.get_collection_slot(1).settings_json), {"seed": "first"})
            self.assertEqual(db.get_setting("party_time"), "14:00")
            self.assertEqual(db.get_setting("collection_open"), "1")
            self.assertEqual(db.get_setting("price_per_ticket"), "999")

    def test_double_publish_rejected_and_original_announcement_preserved(self):
        with self.db() as db:
            db.launch_collection_two_from_wizard(
                mode="auto", settings=dict(SETTINGS), announcement_message_id=301
            )
        with self.db() as db:
            with self.assertRaisesRegex(ValueError, "подготовке"):
                db.launch_collection_two_from_wizard(
                    mode="auto", settings=dict(SETTINGS), announcement_message_id=302
                )
        with self.db() as db:
            self.assertEqual(db.get_collection_slot(2).announcement_message_id, 301)
            self.assertEqual(db.get_collection_slot(1).status, "open")

    def test_invalid_settings_do_not_mutate_any_collection(self):
        invalid = [
            dict(SETTINGS, ruby_price=0),
            dict(SETTINGS, max_guest=1001),
            dict(SETTINGS, start_time="28:00"),
            dict(SETTINGS, announcement_text=""),
        ]
        for values in invalid:
            with self.subTest(values=values), self.db() as db:
                with self.assertRaises(ValueError):
                    db.launch_collection_two_from_wizard(
                        mode="test", settings=values, announcement_message_id=22
                    )
                self.assertEqual(db.get_collection_slot(2).status, "draft")
                self.assertEqual(db.get_collection_slot(1).status, "open")

    def test_missing_topic_blocks_launch(self):
        with self.db() as db:
            slot = db.get_collection_slot(2)
            slot.topic_id = None
            db.db.commit()
            with self.assertRaisesRegex(ValueError, "привяжите топик"):
                db.launch_collection_two_from_wizard(
                    mode="test", settings=dict(SETTINGS), announcement_message_id=22
                )
            self.assertEqual(db.get_collection_slot(1).status, "open")


if __name__ == "__main__":
    unittest.main()
