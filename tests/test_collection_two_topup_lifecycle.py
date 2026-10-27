"""Isolated safe second collection topup DB lifecycle."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base
from database import Database


class TopupTwoDatabaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="scm-topup-2-")
        self.addCleanup(tmp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(tmp.name, "test.db"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        patcher = patch("database.SessionLocal", sessionmaker(bind=engine))
        patcher.start()
        self.addCleanup(patcher.stop)
        with Database() as db:
            db.configure_collection_slot(1, status="open", chat_id=-10011, topic_id=11)
            db.configure_collection_slot(2, status="open", mode="manual",
                chat_id=-10022, topic_id=22, settings_json=json.dumps({
                    "ticket_price": 100, "ruby_price": 80,
                    "max_tickets": 40, "max_donat": 10, "max_ruby": 10,
                    "sponsor_payment_required": False
                }))
            db.upsert_collection_entry(2, 2001, role="donat", tickets=5,
                total_price=500, receipt_status="approved")
            db.upsert_collection_entry(2, 2002, role="ruby", ruby_amount=3,
                total_price=0, receipt_status="approved")

    def test_dealer_topup_requires_current_receipt_and_applies_once(self):
        with Database() as db:
            offer = db.create_collection_two_topup(2001, 3, "request-key-0001")
            self.assertEqual(offer.total_price, 300)
            old = db.get_collection_entry(2, 2001)
            self.assertEqual(old.tickets, 5)
            receipt = db.submit_collection_two_topup_receipt(offer.id, 2001, "check1")
            token = db.collection_two_topup_token(receipt)
            with self.assertRaises(ValueError):
                db.review_collection_two_topup(offer.id, True, 42, "wrong-token-1234")
            outcome = db.review_collection_two_topup(offer.id, True, 42, token)
            self.assertEqual(outcome.status, "approved")
            self.assertEqual(db.get_collection_entry(2, 2001).tickets, 8)
            with self.assertRaises(ValueError):
                db.review_collection_two_topup(offer.id, True, 42, token)
            self.assertEqual(db.get_collection_entry(2, 2001).tickets, 8)
            self.assertEqual(db.get_collection_entry(2, 2001).total_price, 800)

    def test_four_plus_four_is_eight_only_after_review(self):
        with Database() as db:
            db.upsert_collection_entry(
                2, 2001, role="donat", tickets=4,
                total_price=400, receipt_status="approved",
            )
            offer = db.create_collection_two_topup(2001, 4, "request-4-plus-4")
            self.assertEqual(offer.quantity, 4)
            self.assertEqual(offer.total_price, 400)
            self.assertEqual(db.get_collection_entry(2, 2001).tickets, 4)
            saved = db.submit_collection_two_topup_receipt(
                offer.id, 2001, "paid-four-more"
            )
            self.assertEqual(saved.status, "pending_review")
            # A Telegram receipt is a request for review, not payment approval.
            self.assertEqual(db.get_collection_entry(2, 2001).tickets, 4)
            receipt_token = db.collection_two_topup_token(saved)
            db.review_collection_two_topup(
                offer.id, True, admin_id=42,
                expected_receipt_token=receipt_token,
            )
            self.assertEqual(db.get_collection_entry(2, 2001).tickets, 8)
            self.assertEqual(db.get_collection_entry(2, 2001).total_price, 800)
            with self.assertRaises(ValueError):
                db.review_collection_two_topup(
                    offer.id, True, admin_id=42,
                    expected_receipt_token=receipt_token,
                )
            self.assertEqual(db.get_collection_entry(2, 2001).tickets, 8)

    def test_sponsor_always_pays_zero_rubles_and_gets_diamonds(self):
        with Database() as db:
            offer = db.create_collection_two_topup(2002, 2, "request-key-0002")
            self.assertEqual(offer.total_price, 0)
            receipt = db.submit_collection_two_topup_receipt(offer.id, 2002, "diamonds")
            db.review_collection_two_topup(offer.id, True, 42, db.collection_two_topup_token(receipt))
            entry = db.get_collection_entry(2, 2002)
            self.assertEqual(entry.ruby_amount, 5)
            self.assertEqual(entry.total_price, 0)

    def test_rejected_receipt_requires_new_file_and_stale_button_rejected(self):
        with Database() as db:
            offer = db.create_collection_two_topup(2001, 1, "request-key-0003")
            first = db.submit_collection_two_topup_receipt(offer.id, 2001, "old_file")
            stale = db.collection_two_topup_token(first)
            db.review_collection_two_topup(offer.id, False, 42, stale)
            with self.assertRaises(ValueError):
                db.submit_collection_two_topup_receipt(offer.id, 2001, "old_file")
            second = db.submit_collection_two_topup_receipt(offer.id, 2001, "new_file")
            with self.assertRaises(ValueError):
                db.review_collection_two_topup(offer.id, True, 42, stale)
            db.review_collection_two_topup(offer.id, True, 42,
                db.collection_two_topup_token(second))
            self.assertEqual(db.get_collection_entry(2, 2001).tickets, 6)

    def test_reset_expires_unpaid_old_round_offers(self):
        with Database() as db:
            offer = db.create_collection_two_topup(2001, 1, "request-key-0004")
            db.change_collection_status(2, "closed")
            self.assertEqual(db.get_collection_two_topup(offer.id).status, "expired")
            db.change_collection_status(2, "draft")
            with self.assertRaises(ValueError):
                db.submit_collection_two_topup_receipt(offer.id, 2001, "late_receipt")


    def test_rejected_topup_cannot_rebook_tickets_taken_by_another_dealer(self):
        """Rejected offers free reservations; a new proof must reserve again."""
        with Database() as db:
            db.update_collection_two_threshold("max_tickets", 8)
            offer = db.create_collection_two_topup(2001, 3, "request-rebook-001")
            first = db.submit_collection_two_topup_receipt(
                offer.id, 2001, "old-proof"
            )
            db.review_collection_two_topup(
                offer.id, False, 42, db.collection_two_topup_token(first)
            )
            # The rejected three tickets become available to the next player.
            newcomer = db.register_collection_two(2003, "donat", 3)
            self.assertEqual(newcomer.tickets, 3)
            db.submit_collection_receipt(2, 2003, "newcomer-proof")
            with self.assertRaisesRegex(ValueError, "Билеты уже закончились"):
                db.submit_collection_two_topup_receipt(
                    offer.id, 2001, "new-proof"
                )
            self.assertEqual(db.get_collection_two_topup(offer.id).status, "rejected")
            self.assertEqual(db.get_collection_entry(2, 2001).tickets, 5)
            self.assertEqual(db.get_collection_entry(2, 2003).tickets, 3)
            self.assertEqual(db.get_collection_two_capacity()["tickets"]["free"], 0)

    def test_approval_blocks_legacy_overbook_without_consuming_receipt(self):
        """Old/imported reservations must not grant tickets above capacity."""
        with Database() as db:
            db.update_collection_two_threshold("max_tickets", 8)
            offer = db.create_collection_two_topup(2001, 3, "request-old-overbook")
            submitted = db.submit_collection_two_topup_receipt(
                offer.id, 2001, "pending-proof"
            )
            token = db.collection_two_topup_token(submitted)
            # Simulate an old imported or manually corrected row, bypassing
            # the normal atomic registration limit.
            db.upsert_collection_entry(
                2, 2003, role="donat", tickets=3,
                total_price=300, receipt_status="approved"
            )
            with self.assertRaisesRegex(ValueError, "Лимит билетов"):
                db.review_collection_two_topup(offer.id, True, 42, token)
            self.assertEqual(db.get_collection_two_topup(offer.id).status, "pending_review")
            self.assertEqual(db.get_collection_entry(2, 2001).tickets, 5)
            self.assertEqual(db.get_collection_entry(2, 2003).tickets, 3)
            self.assertEqual(db.get_collection_entry(2, 2001).total_price, 500)



    def test_topup_receipt_requires_real_file_id_and_normalizes_whitespace(self):
        with Database() as db:
            offer = db.create_collection_two_topup(2001, 1, "request-file-validation")
            for invalid in ("", " ", "\t  \n", "x" * 513):
                with self.subTest(invalid=repr(invalid)):
                    with self.assertRaisesRegex(ValueError, "Некорректный чек"):
                        db.submit_collection_two_topup_receipt(offer.id, 2001, invalid)
            proof = db.submit_collection_two_topup_receipt(
                offer.id, 2001, "  valid-proof  "
            )
            self.assertEqual(proof.receipt_file_id, "valid-proof")
            token = db.collection_two_topup_token(proof)
            db.review_collection_two_topup(offer.id, False, 42, token)
            with self.assertRaisesRegex(ValueError, "отклонён"):
                db.submit_collection_two_topup_receipt(offer.id, 2001, " valid-proof ")

    def test_switch_to_test_mode_blocks_pending_topup_review(self):
        with Database() as db:
            offer = db.create_collection_two_topup(2001, 2, "request-test-safety")
            proof = db.submit_collection_two_topup_receipt(
                offer.id, 2001, "valid-proof"
            )
            token = db.collection_two_topup_token(proof)
            db.configure_collection_slot(2, mode="test")
            with self.assertRaisesRegex(ValueError, "тестовом режиме"):
                db.review_collection_two_topup(offer.id, True, 42, token)
            self.assertEqual(db.get_collection_two_topup(offer.id).status, "pending_review")
            self.assertEqual(db.get_collection_entry(2, 2001).tickets, 5)
            with self.assertRaisesRegex(ValueError, "недоступна"):
                db.submit_collection_two_topup_receipt(offer.id, 2001, "another-proof")

    def test_switch_to_test_mode_blocks_new_topup_receipt(self):
        with Database() as db:
            offer = db.create_collection_two_topup(2001, 2, "request-test-upload")
            db.configure_collection_slot(2, mode="test")
            with self.assertRaisesRegex(ValueError, "недоступна"):
                db.submit_collection_two_topup_receipt(offer.id, 2001, "valid-proof")
            self.assertEqual(db.get_collection_two_topup(offer.id).status, "awaiting_receipt")


if __name__ == "__main__":
    unittest.main()
