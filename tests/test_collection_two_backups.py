"""Regressions for slot-2 backup isolation, restoration and full roster delivery."""
import json
import unittest
from database import Database
from models import init_db
from handlers import split_collection_roster


class CollectionTwoBackupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with Database() as db:
            for slot in (1, 2):
                obj = db.configure_collection_slot(
                    slot, status="closed", chat_id=-100555,
                    topic_id=100 + slot,
                    settings_json=json.dumps({"ticket_price": 100, "ruby_price": 50}),
                )
                for row in db.get_collection_entries(slot):
                    db.db.delete(row)
            db.db.commit()

    def test_restores_second_slot_only_and_keeps_receipt(self):
        with Database() as db:
            db.upsert_collection_entry(
                1, 991001, role="donat", tickets=1, total_price=100,
                receipt_status="approved",
            )
            db.upsert_collection_entry(
                2, 991002, role="ruby", ruby_amount=3, total_price=150,
                receipt_file_id="telegram_receipt_id", receipt_status="approved",
            )
            backup = db.create_collection_two_backup("test roundtrip")
            backup_id = backup.id
            db.upsert_collection_entry(
                2, 991002, role="ruby", ruby_amount=1, total_price=50,
                receipt_file_id=None, receipt_status="rejected",
            )
            db.upsert_collection_entry(2, 991003, role="guest", is_guest=True)
            self.assertEqual(db.restore_collection_two_backup(backup_id), 1)
            item = db.get_collection_entry(2, 991002)
            self.assertEqual(item.ruby_amount, 3)
            self.assertEqual(item.receipt_file_id, "telegram_receipt_id")
            self.assertEqual(item.receipt_status, "approved")
            self.assertIsNone(db.get_collection_entry(2, 991003))
            self.assertEqual(db.get_collection_entry(1, 991001).tickets, 1)
            self.assertGreaterEqual(len(db.get_backups(10)), 2)

    def test_open_slot_prevents_restore(self):
        with Database() as db:
            db.upsert_collection_entry(2, 991005, role="guest", is_guest=True)
            backup_id = db.create_collection_two_backup().id
            db.configure_collection_slot(2, status="open")
            with self.assertRaises(ValueError):
                db.restore_collection_two_backup(backup_id)

    def test_legacy_backup_is_rejected(self):
        with Database() as db:
            legacy = db.create_backup("test")
            with self.assertRaises(ValueError):
                db.restore_collection_two_backup(legacy.id)


class RosterPagingTests(unittest.TestCase):
    def test_all_roster_entries_survive_pagination(self):
        roster = "🔵 ФИНАЛЬНЫЙ СПИСОК СБОРА №2\\n\\n" + "".join(
            f"{i}. Участник {i} — подтверждён\\n" for i in range(1, 400)
        )
        pages = split_collection_roster(roster)
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(len(part) <= 4096 for part in pages))
        self.assertIn("1. Участник 1", "".join(pages))
        self.assertIn("399. Участник 399", "".join(pages))
        for i in range(1, 400):
            self.assertEqual("".join(pages).count(f"{i}. Участник {i} —"), 1)


if __name__ == "__main__":
    unittest.main()
