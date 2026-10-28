"""Database regressions for independent collection registration and receipt review."""
import unittest
import hashlib
import json
import os
import tempfile
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base


class CollectionReceiptTests(unittest.TestCase):
    def setUp(self):
        # NEVER run tests against config.DATABASE_URL (which can be production).
        # Every test owns its own temporary SQLite database and SQLAlchemy engine.
        temp = tempfile.TemporaryDirectory(prefix="scm-receipts-")
        self.addCleanup(temp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(temp.name, "test.sqlite3"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        local_sessions = patch("database.SessionLocal", sessions)
        local_sessions.start()
        self.addCleanup(local_sessions.stop)
        with Database() as db:
            db.configure_collection_slot(1, status="open", chat_id=-100111, topic_id=11)
            db.configure_collection_slot(2, status="open", chat_id=-100222, topic_id=22,
                                         settings_json=json.dumps({"ticket_price": 100, "ruby_price": 50,
                                                                   "max_donat": 15, "max_ruby": 4, "max_guest": 3}))
            for slot in (1, 2):
                for user_id in (812345001, 812345002, 812345003, 812345004, 812345005, 812345006, 812345007, 812345008):
                    entry = db.get_collection_entry(slot, user_id)
                    if entry is not None:
                        db.db.delete(entry)
            db.db.commit()

    def test_second_collection_pending_receipt_cannot_be_approved_in_test_mode(self):
        with Database() as db:
            user = 812345001
            db.upsert_collection_entry(
                2, user, role="donat", tickets=2, total_price=200,
                receipt_status="not_submitted",
            )
            proof = db.submit_collection_receipt(2, user, "real-payment-proof")
            token = hashlib.sha256(proof.receipt_file_id.encode("utf-8")).hexdigest()[:16]
            db.configure_collection_slot(2, mode="test")
            with self.assertRaisesRegex(ValueError, "реальном сборе"):
                db.review_collection_receipt(2, user, True, expected_receipt_token=token)
            still_pending = db.get_collection_entry(2, user)
            self.assertEqual(still_pending.receipt_status, "pending")
            self.assertIsNone(still_pending.approved_at)
            self.assertIsNone(db.get_collection_entry(1, user))

    def test_second_collection_legacy_whitespace_receipt_cannot_be_approved(self):
        with Database() as db:
            user = 812345007
            db.upsert_collection_entry(
                2, user, role="ruby", ruby_amount=2,
                receipt_status="pending", receipt_file_id="   ",
            )
            with self.assertRaisesRegex(ValueError, "Нет чека"):
                db.review_collection_receipt(2, user, True)
            self.assertEqual(
                db.get_collection_entry(2, user).receipt_status, "pending"
            )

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
            db.cancel_collection_two_application(user)
            db.register_collection_two(user, "ruby", 3)
            self.assertEqual(db.submit_collection_receipt(2, user, "retry").receipt_status, "pending")
            self.assertEqual(db.get_collection_entry(2, user).receipt_file_id, "retry")

    def test_both_slots_receipt_lifecycle_interleaved_and_rejected_retry(self):
        """Two live collections must never share payment state or decisions."""
        user = 812345008
        with Database() as db:
            db.upsert_collection_entry(
                1, user, role="donat", tickets=3, total_price=300,
                receipt_status="not_submitted",
            )
            db.register_collection_two(user, "donat", 2)
            db.submit_collection_receipt(1, user, "first-slot-proof")
            db.submit_collection_receipt(2, user, "second-slot-proof")
            self.assertEqual(db.get_collection_entry(1, user).receipt_status, "pending")
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "pending")
            db.review_collection_receipt(2, user, False)
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "rejected")
            self.assertEqual(db.get_collection_entry(1, user).receipt_status, "pending")
            old = db.get_collection_entry(2, user)
            role, amount = old.role, old.tickets if old.role == "donat" else old.ruby_amount
            db.cancel_collection_two_application(user)
            db.register_collection_two(user, role, amount)
            db.submit_collection_receipt(2, user, "second-slot-retry")
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "pending")
            self.assertEqual(db.get_collection_entry(1, user).receipt_file_id, "first-slot-proof")
            db.review_collection_receipt(1, user, True)
            db.review_collection_receipt(2, user, True)
            self.assertEqual(db.get_collection_entry(1, user).receipt_status, "approved")
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "approved")
            self.assertEqual(db.get_collection_entry(2, user).receipt_file_id, "second-slot-retry")
            with self.assertRaises(ValueError):
                db.review_collection_receipt(2, user, False)
            with self.assertRaises(ValueError):
                db.submit_collection_receipt(1, user, "duplicate")
            self.assertEqual(db.get_collection_summary(1)["final_dealers"], 1)
            self.assertEqual(db.get_collection_summary(2)["final_dealers"], 1)

    def test_rejected_same_file_cannot_be_resubmitted(self):
        user = 812345003
        with Database() as db:
            db.upsert_collection_entry(
                2, user, role="ruby", ruby_amount=3,
                receipt_status="not_submitted",
            )
            db.submit_collection_receipt(2, user, "identical-file")
            token = hashlib.sha256(b"identical-file").hexdigest()[:16]
            db.review_collection_receipt(2, user, False, expected_receipt_token=token)
            with self.assertRaisesRegex(ValueError, "уже отклонён"):
                db.submit_collection_receipt(2, user, "identical-file")
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "rejected")
            old = db.get_collection_entry(2, user)
            role, amount = old.role, old.tickets if old.role == "donat" else old.ruby_amount
            db.cancel_collection_two_application(user)
            db.register_collection_two(user, role, amount)
            db.submit_collection_receipt(2, user, "different-file")
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "pending")

    def test_old_receipt_button_cannot_approve_replacement(self):
        user = 812345002
        with Database() as db:
            db.upsert_collection_entry(
                2, user, role="ruby", ruby_amount=3, total_price=150,
                receipt_status="not_submitted",
            )
            db.submit_collection_receipt(2, user, "old-proof")
            old_token = hashlib.sha256(b"old-proof").hexdigest()[:16]
            db.review_collection_receipt(2, user, False, expected_receipt_token=old_token)
            old = db.get_collection_entry(2, user)
            role, amount = old.role, old.tickets if old.role == "donat" else old.ruby_amount
            db.cancel_collection_two_application(user)
            db.register_collection_two(user, role, amount)
            db.submit_collection_receipt(2, user, "new-proof")
            with self.assertRaisesRegex(ValueError, "устарел"):
                db.review_collection_receipt(2, user, True, expected_receipt_token=old_token)
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "pending")
            new_token = hashlib.sha256(b"new-proof").hexdigest()[:16]
            db.review_collection_receipt(2, user, True, expected_receipt_token=new_token)
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "approved")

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
            self.assertEqual(db.get_collection_summary(2)["dealers"], 0)
            db.submit_collection_receipt(2, user, "separate")
            self.assertEqual(db.get_collection_entry(1, user).receipt_status, "not_required")
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "pending")


    def test_guest_candidates_require_admin_approval(self):
        with Database() as db:
            entry = db.register_collection_two(812345004, "guest")
            self.assertEqual(entry.role, "guest")
            self.assertIsNone(entry.approved_at)
            self.assertEqual(db.get_collection_summary(2)["guest_candidates"], 1)
            self.assertEqual(db.get_collection_summary(2)["guests"], 0)
            approved = db.review_collection_guest(812345004, True)
            self.assertIsNotNone(approved.approved_at)
            self.assertEqual(db.get_collection_summary(2)["guest_candidates"], 0)
            self.assertEqual(db.get_collection_summary(2)["guests"], 1)
            with self.assertRaises(ValueError):
                db.review_collection_guest(812345004, True)

    def test_reopen_archives_previous_round_and_never_reuses_approved_receipts(self):
        with Database() as db:
            db.register_collection_two(812345005, "donat", 3)
            db.upsert_collection_entry(1, 812345005, role="guest", is_guest=True,
                                       receipt_status="not_required")
            db.submit_collection_receipt(2, 812345005, "first_round_receipt")
            db.review_collection_receipt(2, 812345005, True)
            db.change_collection_status(2, "finished")
            db.change_collection_status(2, "draft")
            self.assertIsNone(db.get_collection_entry(2, 812345005))
            self.assertIsNotNone(db.get_collection_entry(1, 812345005))
            archived = db.get_collection_two_archive()
            self.assertTrue(any(x.user_id == 812345005 and
                                x.receipt_status == "approved" and
                                x.outcome == "finished" for x in archived))
            db.change_collection_status(2, "open")
            self.assertEqual(db.register_collection_two(812345005, "donat", 1).receipt_status, "not_submitted")
            with self.assertRaises(ValueError):
                db.review_collection_receipt(2, 812345005, True)

    def test_duplicate_callback_cannot_change_paid_registration(self):
        with Database() as db:
            first = db.register_collection_two(812345004, "ruby", 3)
            self.assertEqual(first.ruby_amount, 3)
            with self.assertRaises(ValueError):
                db.register_collection_two(812345004, "ruby", 10)
            self.assertEqual(db.get_collection_entry(2, 812345004).ruby_amount, 3)
            self.assertIsNone(db.get_collection_entry(1, 812345004))


    def test_cannot_finish_with_unreviewed_checks_or_empty_final_list(self):
        with Database() as db:
            db.register_collection_two(812345006, "donat", 1)
            db.submit_collection_receipt(2, 812345006, "awaiting_admin")
            with self.assertRaisesRegex(ValueError, "Проверьте все ожидающие чеки"):
                db.change_collection_status(2, "finished")
            self.assertEqual(db.get_collection_slot(2).status, "open")
            db.review_collection_receipt(2, 812345006, False)
            with self.assertRaisesRegex(ValueError, "без подтверждённых участников"):
                db.change_collection_status(2, "finished")
            self.assertEqual(db.get_collection_slot(2).status, "open")


    def test_second_collection_role_caps_and_applicant_withdrawal(self):
        with Database() as db:
            db.configure_collection_slot(2, status="draft")
            db.set_collection_two_limits(0, 1, 1)
            db.configure_collection_slot(2, status="open")
            with self.assertRaisesRegex(ValueError, "Места"):
                db.register_collection_two(812345007, "donat", 1)
            db.register_collection_two(812345007, "ruby", 1)
            db.submit_collection_receipt(2, 812345007, "first-proof")
            with self.assertRaisesRegex(ValueError, "Места"):
                db.register_collection_two(812345008, "ruby", 1)
            db.cancel_collection_two_application(812345007, allow_confirmed=True)
            self.assertIsNone(db.get_collection_entry(2, 812345007))
            self.assertTrue(any(e.user_id == 812345007 and e.outcome == "self_withdrawn"
                                for e in db.get_collection_two_archive()))
            db.register_collection_two(812345008, "ruby", 1)
            db.submit_collection_receipt(2, 812345008, "pending")
            with self.assertRaises(ValueError):
                db.cancel_collection_two_application(812345008)
            db.review_collection_receipt(2, 812345008, True)
            with self.assertRaises(ValueError):
                db.cancel_collection_two_application(812345008)

    def test_second_collection_guest_approval_respects_separate_limit(self):
        with Database() as db:
            db.configure_collection_slot(2, status="draft")
            db.set_collection_two_limits(15, 4, 1)
            db.configure_collection_slot(2, status="open")
            db.register_collection_two(812345007, "guest")
            db.register_collection_two(812345008, "guest")
            db.review_collection_guest(812345007, True)
            with self.assertRaisesRegex(ValueError, "Лимит гостей"):
                db.review_collection_guest(812345008, True)
            self.assertEqual(db.get_collection_summary(2)["guests"], 1)


    def test_capacity_limits_and_withdrawal(self):
        with Database() as db:
            db.set_collection_two_limits(1, 1, 1) if db.get_collection_slot(2).status != "open" else None
            limits = db.get_collection_two_limits()
            self.assertGreaterEqual(limits["donat"], 1)
            first = db.register_collection_two(812345007, "donat", 1)
            self.assertEqual(first.receipt_status, "not_submitted")
            self.assertTrue(db.cancel_collection_two_application(812345007))
            self.assertIsNone(db.get_collection_entry(2, 812345007))
            self.assertTrue(any(x.user_id == 812345007 and x.outcome == "withdrawn"
                                for x in db.get_collection_two_archive(200)))
            db.register_collection_two(812345007, "donat", 3)
            db.submit_collection_receipt(2, 812345007, "awaiting_check")
            with self.assertRaises(ValueError):
                db.cancel_collection_two_application(812345007)


    def test_second_collection_approval_does_not_overbook_role(self):
        with Database() as db:
            db.configure_collection_slot(2, settings_json=json.dumps({
                "max_donat": 1, "max_ruby": 2, "max_guest": 0,
                "max_tickets": 10, "ticket_price": 100, "ruby_price": 50,
            }))
            for uid in (988001, 988002):
                db.upsert_collection_entry(2, uid, role="donat", tickets=2,
                                           total_price=200, receipt_status="pending", receipt_file_id=f"file-{uid}")
            db.review_collection_receipt(2, 988001, True)
            with self.assertRaisesRegex(ValueError, "Места"):
                db.review_collection_receipt(2, 988002, True)
            self.assertEqual(db.get_collection_entry(2, 988002).receipt_status, "pending")
            self.assertEqual(db.get_collection_summary(2)["final_dealers"], 1)

    def test_second_collection_approval_does_not_exceed_ticket_pool(self):
        with Database() as db:
            db.configure_collection_slot(2, settings_json=json.dumps({
                "max_donat": 3, "max_ruby": 2, "max_guest": 0,
                "max_tickets": 3, "ticket_price": 100, "ruby_price": 50,
            }))
            for uid in (988011, 988012):
                db.upsert_collection_entry(2, uid, role="donat", tickets=2,
                                           total_price=200, receipt_status="pending", receipt_file_id=f"file-{uid}")
            db.review_collection_receipt(2, 988011, True)
            with self.assertRaisesRegex(ValueError, "Лимит билетов"):
                db.review_collection_receipt(2, 988012, True)
            self.assertEqual(db.get_collection_entry(2, 988012).receipt_status, "pending")



if __name__ == "__main__":
    unittest.main()
