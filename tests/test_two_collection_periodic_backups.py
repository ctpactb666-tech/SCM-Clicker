"""Database-isolated checks for independent periodic SCM snapshots."""
import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from collection_scheduler import collection_backup_watchdog
from database import Database
from models import Backup, Base


class PeriodicCollectionBackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="scm-periodic-backup-")
        self.addCleanup(self.temp.cleanup)
        self.engine = create_engine(
            "sqlite:///" + os.path.join(self.temp.name, "state.db"),
        )
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.local_sessions = patch("database.SessionLocal", self.sessions)
        self.local_sessions.start()
        self.addCleanup(self.local_sessions.stop)
        Database._settings_cache.clear()
        with Database() as db:
            db.configure_collection_slot(
                1, status="open", chat_id=-100111, topic_id=11,
            )
            db.configure_collection_slot(
                2, status="open", chat_id=-100222, topic_id=22,
                settings_json=json.dumps({"start_time": "21:00"}),
            )
            db.set_setting("collection_open", "1")

    @staticmethod
    def tick():
        async def interrupt(_):
            raise asyncio.CancelledError()
        with patch("collection_scheduler.asyncio.sleep", side_effect=interrupt):
            with unittest.TestCase().assertRaises(asyncio.CancelledError):
                asyncio.run(collection_backup_watchdog(interval_seconds=900))

    def test_both_open_rounds_get_separate_snapshots(self):
        self.tick()
        with Database() as db:
            backups = db.db.query(Backup).all()
            self.assertEqual(len(backups), 2)
            first = next(b for b in backups if b.label.startswith("Сбор №1"))
            second = next(b for b in backups if b.label.startswith("Сбор №2"))
            self.assertIsInstance(json.loads(first.data_json), list)
            self.assertEqual(json.loads(second.data_json)["slot_number"], 2)
        self.tick()
        with Database() as db:
            self.assertEqual(db.db.query(Backup).count(), 2)

    def test_closed_slots_do_not_create_snapshots(self):
        with Database() as db:
            db.set_setting("collection_open", "0")
            db.configure_collection_slot(2, status="closed")
        self.tick()
        with Database() as db:
            self.assertEqual(db.db.query(Backup).count(), 0)

    def test_identical_snapshots_are_deduplicated_after_next_interval(self):
        self.tick()
        with Database() as db:
            for b in db.db.query(Backup).all():
                b.created_at = datetime.now() - timedelta(minutes=20)
            db.db.commit()
        self.tick()
        with Database() as db:
            self.assertEqual(db.db.query(Backup).count(), 2)


if __name__ == "__main__":
    unittest.main()
