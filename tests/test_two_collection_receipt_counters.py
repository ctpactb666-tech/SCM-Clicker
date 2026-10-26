"""Dealer/sponsor receipts and guest approvals stay in their own SCM collection."""
import json
import os
import tempfile
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from database import Database
from models import Base, ParticipantRole


class TwoCollectionReceiptCountersTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="scm-dual-count-")
        self.addCleanup(self.temp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(self.temp.name, "test.sqlite3"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        Database._settings_cache.clear()
        with self.db() as db:
            db.set_settings_atomic({
                "collection_open": "1", "max_donat": "2",
                "max_ruby": "2", "max_guest": "1", "max_tickets": "10",
            })
            db.configure_collection_slot(
                2, status="open", mode="auto",
                chat_id=-100222, topic_id=22,
                settings_json=json.dumps({
                    "ticket_price": 110, "ruby_price": 1,
                    "max_donat": 2, "max_ruby": 2, "max_guest": 1,
                    "max_tickets": 10, "min_tickets": 1, "min_ruby": 200,
                    "sponsor_payment_required": False, "party_count": 80,
                }),
            )
            db.add_participant({
                "user_id": 10001, "name": "Same user first",
                "role": ParticipantRole.PENDING,
            })

    def db(self):
        obj = Database.__new__(Database)
        obj.db = self.sessions()
        return obj

    def test_receipt_approval_updates_own_role_without_cross_slot_leak(self):
        # The same Telegram user may buy dealer tickets in #1 and submit
        # a screenshot for sponsor diamonds in #2 simultaneously.
        with self.db() as db:
            db.set_pending_payment(
                10001, ParticipantRole.DONAT, 2, 0, 220, "first-photo",
            )
            db.register_collection_two(10001, "ruby", 400, display_name="Sponsor")
            db.submit_collection_receipt(2, 10001, "second-photo")
            first = db.get_participant(10001)
            second = db.get_collection_two_capacity()
            self.assertEqual(first.receipt_status, "pending")
            self.assertEqual(second["donat"]["occupied"], 0)
            self.assertEqual(second["ruby"]["occupied"], 1)
            self.assertEqual(second["ruby"]["confirmed"], 0)
            self.assertEqual(second["diamonds_registered"], 400)
            self.assertEqual(second["party_count"], 80)
            approved, reason = db.approve_payment(10001)
            self.assertEqual(reason, "OK")
            self.assertEqual(approved.role, ParticipantRole.DONAT)
            self.assertEqual(approved.tickets, 2)
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["confirmed"], 0)
            db.review_collection_receipt(2, 10001, True)
            after = db.get_collection_two_capacity()
            self.assertEqual(after["ruby"]["occupied"], 1)
            self.assertEqual(after["ruby"]["confirmed"], 1)
            self.assertEqual(after["donat"]["occupied"], 0)
            self.assertEqual(after["tickets"]["registered"], 0)
            self.assertEqual(db.get_participant(10001).tickets, 2)

    def test_second_dealer_and_guest_counters_and_idempotent_receipts(self):
        with self.db() as db:
            db.register_collection_two(20001, "donat", 3)
            db.submit_collection_receipt(2, 20001, "dealer-check")
            snap = db.get_collection_two_capacity()
            self.assertEqual(snap["donat"]["occupied"], 1)
            self.assertEqual(snap["donat"]["confirmed"], 0)
            self.assertEqual(snap["tickets"]["registered"], 3)
            db.review_collection_receipt(2, 20001, True)
            self.assertEqual(db.get_collection_two_capacity()["donat"]["confirmed"], 1)
            with self.assertRaisesRegex(ValueError, "ожидающего проверки"):
                db.review_collection_receipt(2, 20001, True)
        with self.db() as db:
            db.register_collection_two(20002, "guest")
            self.assertEqual(db.get_collection_two_capacity()["guest"]["candidates"], 1)
            db.review_collection_guest(20002, True)
            snap = db.get_collection_two_capacity()
            self.assertEqual(snap["guest"]["confirmed"], 1)
            self.assertEqual(snap["guest"]["free"], 0)
            self.assertEqual(snap["donat"]["confirmed"], 1)
            self.assertIsNone(db.get_participant(20001))
            self.assertEqual(db.get_setting("max_guest"), "1")


if __name__ == "__main__":
    unittest.main()
