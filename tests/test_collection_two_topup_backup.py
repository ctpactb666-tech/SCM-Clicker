"""Collection #2 backup also snapshots topups, without mixing first collection."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, Backup
from database import Database


class SecondTopupBackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="scm-topup-backup-")
        self.addCleanup(tmp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(tmp.name, "test.db"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        patcher = patch("database.SessionLocal", sessionmaker(bind=engine))
        patcher.start()
        self.addCleanup(patcher.stop)
        with Database() as db:
            db.configure_collection_slot(1, status="draft", chat_id=-10011, topic_id=11)
            db.configure_collection_slot(2, status="open", mode="manual",
                chat_id=-10022, topic_id=22, settings_json=json.dumps({
                    "ticket_price": 100, "ruby_price": 80,
                    "max_tickets": 40, "max_donat": 10,
                    "max_ruby": 10, "sponsor_payment_required": False
                }))
            db.upsert_collection_entry(1, 123, role="guest", receipt_status="approved")
            db.upsert_collection_entry(2, 456, role="donat", tickets=5,
                                        total_price=500, receipt_status="approved")

    def test_backup_restores_topup_pending_state_and_original_entry(self):
        with Database() as db:
            offer = db.create_collection_two_topup(456, 2, "topup-backup-0001")
            db.submit_collection_two_topup_receipt(offer.id, 456, "proof-file")
            backup = db.create_collection_two_backup("21:00")
            self.assertEqual(len(json.loads(backup.data_json)["topups"]), 1)
            db.review_collection_two_topup(offer.id, True, 20,
                db.collection_two_topup_token(offer))
            self.assertEqual(db.get_collection_entry(2, 456).tickets, 7)
            self.assertEqual(db.restore_collection_two_backup(backup.id), 1)
            self.assertEqual(db.get_collection_entry(2, 456).tickets, 5)
            restored = db.get_collection_two_topups()
            self.assertEqual(len(restored), 1)
            self.assertEqual(restored[0].status, "pending_review")
            self.assertEqual(restored[0].receipt_file_id, "proof-file")
            self.assertEqual(db.get_collection_entry(1, 123).role, "guest")

    def test_old_v1_backup_restores_without_topups_key(self):
        with Database() as db:
            offer = db.create_collection_two_topup(456, 1, "topup-backup-0002")
            backup = db.create_collection_two_backup("old")
            content = json.loads(backup.data_json)
            content.pop("topups")
            backup.data_json = json.dumps(content)
            db.db.commit()
            self.assertEqual(db.restore_collection_two_backup(backup.id), 1)
            self.assertEqual(db.get_collection_two_topups(), [])

    def test_corrupted_topups_cannot_modify_existing_rows(self):
        with Database() as db:
            offer = db.create_collection_two_topup(456, 1, "topup-backup-0003")
            backup = db.create_collection_two_backup("before invalid")
            content = json.loads(backup.data_json)
            content["topups"][0]["quantity"] = -99
            damaged = Backup(label="damaged", data_json=json.dumps(content))
            db.db.add(damaged)
            db.db.commit()
            with self.assertRaises(ValueError):
                db.restore_collection_two_backup(damaged.id)
            self.assertEqual(db.get_collection_two_topup(offer.id).status,
                             "awaiting_receipt")
            self.assertEqual(db.get_collection_entry(2, 456).tickets, 5)


if __name__ == "__main__":
    unittest.main()
