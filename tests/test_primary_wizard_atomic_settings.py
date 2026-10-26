"""Regression: first-party wizard settings are one transaction and never touch slot 2."""
import os
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base


class PrimaryWizardAtomicSettingsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="scm-atomic-settings-")
        self.addCleanup(tmp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(tmp.name, "test.db"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        p = patch("database.SessionLocal", sessions)
        p.start()
        self.addCleanup(p.stop)
        Database._settings_cache.clear()

    def test_single_commit_for_all_first_collection_settings(self):
        with Database() as db:
            with patch.object(db.db, "commit", wraps=db.db.commit) as commit:
                db.set_settings_atomic({
                    "party_time": "21:00", "max_donat": "10",
                    "max_ruby": "5", "max_tickets": "70",
                    "price_per_ticket": "110",
                }, require_primary_closed=True)
                self.assertEqual(commit.call_count, 1)
        with Database() as db:
            self.assertEqual(db.get_setting("party_time"), "21:00")
            self.assertEqual(db.get_setting("max_tickets"), "70")

    def test_open_first_collection_rejects_reconfiguration(self):
        with Database() as db:
            db.set_setting("collection_open", "1")
            with self.assertRaisesRegex(ValueError, "ещё открыт"):
                db.set_settings_atomic({"max_donat": "500"}, require_primary_closed=True)
            self.assertEqual(db.get_setting("max_donat", "unchanged"), "unchanged")

    def test_database_failure_rolls_back_every_key(self):
        with Database() as db:
            with patch.object(db.db, "commit", side_effect=RuntimeError("commit failed")):
                with self.assertRaisesRegex(RuntimeError, "commit failed"):
                    db.set_settings_atomic({"party_time": "23:00", "max_ruby": "99"})
            self.assertNotIn("party_time", Database._settings_cache)
        with Database() as db:
            self.assertEqual(db.get_setting("party_time", "missing"), "missing")
            self.assertEqual(db.get_setting("max_ruby", "missing"), "missing")

    def test_second_collection_settings_are_never_modified(self):
        with Database() as db:
            slot = db.configure_collection_slot(
                2, status="draft", settings_json='{"max_donat":3,"party_count":42}',
                chat_id=-100222, topic_id=22,
            )
            original = slot.settings_json
            db.set_settings_atomic({"max_donat": "10", "party_count": "80"},
                                   require_primary_closed=True)
            self.assertEqual(db.get_collection_slot(2).settings_json, original)
            self.assertEqual(db.get_setting("party_count"), "80")


if __name__ == "__main__":
    unittest.main()
