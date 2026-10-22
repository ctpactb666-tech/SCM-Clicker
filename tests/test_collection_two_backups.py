"""Regression tests for collection 2 backup isolation and malformed snapshots."""
import json
import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base, Backup, CollectionEntry, CollectionSlot, Participant


class CollectionTwoBackupTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()
        self.db = Database.__new__(Database)
        self.db.db = self.session
        self.slot1 = CollectionSlot(slot_number=1, status="draft", settings_json="{}")
        self.slot2 = CollectionSlot(slot_number=2, status="open", chat_id=-100222222, topic_id=22, settings_json='{"ticket_price":120,"ruby_price":50}')
        self.session.add_all([self.slot1, self.slot2])
        self.session.commit()
        self.session.add(CollectionEntry(collection_id=self.slot1.id, user_id=1001, role="donat"))
        self.session.add(CollectionEntry(collection_id=self.slot2.id, user_id=2001, role="ruby", tickets=3))
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_roundtrip_only_slot_two(self):
        backup = self.db.create_collection_two_backup("test")
        self.assertIn("Сбор №2", backup.label)
        self.db.upsert_collection_entry(2, 2001, tickets=6)
        self.db.upsert_collection_entry(2, 2002, role="guest")
        self.db.configure_collection_slot(2, status="closed")
        self.assertEqual(self.db.restore_collection_two_backup(backup.id), 1)
        self.assertEqual(self.db.get_collection_entry(2, 2001).tickets, 3)
        self.assertIsNone(self.db.get_collection_entry(2, 2002))
        self.assertEqual(self.db.get_collection_slot(2).status, "open")
        self.assertEqual(self.db.get_collection_entry(1, 1001).role, "donat")
        self.assertEqual(self.db.get_collection_slot(1).status, "draft")

    def test_new_round_creates_backup_before_clearing(self):
        self.db.configure_collection_slot(2, status="finished")
        before = self.session.query(Backup).count()
        self.db.change_collection_status(2, "draft")
        self.assertEqual(self.session.query(Backup).count(), before + 1)
        self.assertIsNone(self.db.get_collection_entry(2, 2001))
        latest = self.session.query(Backup).order_by(Backup.id.desc()).first()
        self.assertEqual(json.loads(latest.data_json)["entries"][0]["user_id"], 2001)
        self.assertEqual(self.db.get_collection_entry(1, 1001).role, "donat")

    def test_legacy_backup_rejects_slot_two_format(self):
        backup = self.db.create_collection_two_backup("test")
        with self.assertRaises(ValueError):
            self.db.restore_backup(backup.id)
        self.assertEqual(self.db.get_collection_entry(2, 2001).tickets, 3)

    def test_invalid_snapshot_does_not_delete_entries(self):
        backup = self.db.create_collection_two_backup("test")
        document = json.loads(backup.data_json)
        document["entries"].append(dict(document["entries"][0]))
        backup.data_json = json.dumps(document)
        self.session.commit()
        with self.assertRaises(ValueError):
            self.db.restore_collection_two_backup(backup.id)
        self.assertEqual(self.db.get_collection_entry(2, 2001).tickets, 3)


if __name__ == "__main__":
    unittest.main()
