"""Database regressions for independent collection registration and receipt review."""
import unittest

from database import Database
from models import init_db


class CollectionReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        # Independent fixed slots: never manipulate legacy Participant records.
        with Database() as db:
            db.configure_collection_slot(1, status="open", chat_id=-100111, topic_id=11)
            db.configure_collection_slot(2, status="open", chat_id=-100222, topic_id=22)
            for slot in (1, 2):
                for user_id in (812345001, 812345002, 812345003):
                    entry = db.get_collection_entry(slot, user_id)
                    if entry is not None:
                        db.db.delete(entry)
            db.db.commit()

    def test_second_collection_receipt_approval_is_one_time(self):
        with Database() as db:
            user = 812345001
            db.upsert_collection_entry(
                2, user, role="donat", tickets=2, total_price=200,
                receipt_status="not_submitted",
            )
            entry = db.submit_collection_receipt(2, user, "telegram_file_id")
            self.assertEqual(entry.receipt_status, "pending")
            with self.assertRaises(ValueError):
                db.submit_collection_receipt(2, user, "replacement_id")
            approved = db.review_collection_receipt(2, user, True)
            self.assertEqual(approved.receipt_status, "approved")
            self.assertIsNotNone(approved.approved_at)
            with self.assertRaises(ValueError):
                db.review_collection_receipt(2, user, True)
            with self.assertRaises(ValueError):
                db.submit_collection_receipt(2, user, "replay_id")
            self.assertIsNone(db.get_collection_entry(1, user))

    def test_rejected_receipt_can_be_replaced_but_not_autoapproved(self):
        with Database() as db:
            user = 812345002
            db.upsert_collection_entry(
                2, user, role="ruby", ruby_amount=3, total_price=150,
                receipt_status="not_submitted",
            )
            with self.assertRaises(ValueError):
                db.review_collection_receipt(2, user, True)
            db.submit_collection_receipt(2, user, "initial")
            rejected = db.review_collection_receipt(2, user, False)
            self.assertEqual(rejected.receipt_status, "rejected")
            self.assertIsNone(rejected.approved_at)
            self.assertEqual(db.submit_collection_receipt(2, user, "retry").receipt_status, "pending")
            self.assertEqual(db.get_collection_entry(2, user).receipt_file_id, "retry")

    def test_same_user_in_different_collections_keeps_separate_roles(self):
        with Database() as db:
            user = 812345003
            db.upsert_collection_entry(1, user, role="guest", is_guest=True, receipt_status="not_required")
            db.upsert_collection_entry(
                2, user, role="donat", tickets=1, total_price=100,
                receipt_status="not_submitted",
            )
            self.assertEqual(db.get_collection_entry(1, user).role, "guest")
            self.assertEqual(db.get_collection_entry(2, user).role, "donat")
            self.assertEqual(db.get_collection_summary(1)["guests"], 1)
            self.assertEqual(db.get_collection_summary(2)["dealers"], 1)
            db.submit_collection_receipt(2, user, "separate")
            self.assertEqual(db.get_collection_entry(1, user).receipt_status, "not_required")
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "pending")


if __name__ == "__main__":
    unittest.main()
