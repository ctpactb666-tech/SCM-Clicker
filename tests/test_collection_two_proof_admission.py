"""Receipt-backed SCM-2 admission: no image = no place, no tickets.

Use an isolated SQLite database. Production participant/receipt records are
never touched by these tests.
"""
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from database import Database
from models import Base, CollectionEntryArchive


class ProofBackedAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="scm-proof-admission-")
        self.addCleanup(self.tmp.cleanup)
        self.engine = create_engine(
            "sqlite:///" + os.path.join(self.tmp.name, "admission.db"),
            connect_args={"timeout": 30, "check_same_thread": False},
        )
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.session_patch = patch("database.SessionLocal", self.sessions)
        self.session_patch.start()
        self.addCleanup(self.session_patch.stop)
        with Database() as db:
            db.configure_collection_slot(
                1, status="open", chat_id=-100111, topic_id=11,
                settings_json="{}",
            )
            db.configure_collection_slot(
                2, status="open", mode="manual", chat_id=-100222, topic_id=22,
                settings_json=json.dumps({
                    "max_donat": 14, "max_ruby": 6, "max_guest": 0,
                    "max_tickets": 70, "min_tickets": 1, "min_ruby": 1,
                    "ticket_price": 100, "ruby_price": 1,
                }),
            )

    def test_empty_application_neither_takes_sponsor_place_nor_diamonds(self):
        with Database() as db:
            db.register_collection_two(12301, "ruby", 400)
            snap = db.get_collection_two_capacity()
            self.assertEqual(snap["ruby"]["occupied"], 0)
            self.assertEqual(snap["ruby"]["free"], 6)
            self.assertEqual(snap["diamonds_registered"], 0)
            db.submit_collection_receipt(2, 12301, "diamonds-photo")
            snap = db.get_collection_two_capacity()
            self.assertEqual(snap["ruby"]["occupied"], 1)
            self.assertEqual(snap["ruby"]["free"], 5)
            self.assertEqual(snap["diamonds_registered"], 400)

    def test_no_proof_does_not_take_ticket_pool(self):
        with Database() as db:
            db.register_collection_two(12301, "donat", 5)
            self.assertEqual(db.get_collection_two_capacity()["tickets"]["free"], 70)
            db.submit_collection_receipt(2, 12301, "photo-5")
            self.assertEqual(db.get_collection_two_capacity()["tickets"]["free"], 65)
            self.assertEqual(db.get_collection_two_capacity()["tickets"]["registered"], 5)

    def test_seventh_sponsor_photo_is_refused_and_old_application_archived(self):
        with Database() as db:
            for uid in range(12301, 12307):
                db.register_collection_two(uid, "ruby", 400)
                db.submit_collection_receipt(2, uid, "sponsor-" + str(uid))
            db.register_collection_two(12307, "ruby", 400)
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["free"], 0)
            with self.assertRaisesRegex(ValueError, "заняты"):
                db.submit_collection_receipt(2, 12307, "late-photo")
            self.assertIsNone(db.get_collection_entry(2, 12307))
            archive = db.db.query(CollectionEntryArchive).filter_by(user_id=12307).all()
            self.assertTrue(archive)
            self.assertEqual(archive[-1].outcome, "capacity_full")

    def test_sponsor_quit_frees_seat_immediately_for_next_photo(self):
        with Database() as db:
            for uid in range(12301, 12307):
                db.register_collection_two(uid, "ruby", 400)
                db.submit_collection_receipt(2, uid, "sponsor-" + str(uid))
            db.register_collection_two(12307, "ruby", 400)
            db.cancel_collection_two_application(12301, allow_confirmed=True)
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["free"], 1)
            import handlers
            public_board = handlers.format_collection_two_capacity_message(db.get_collection_two_capacity())
            self.assertIn("*Спонсоры:* 5/6 (осталось 1)", public_board)
            db.submit_collection_receipt(2, 12307, "sponsor-seven")
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["occupied"], 6)
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["free"], 0)

    def test_rejected_photo_frees_seat_at_once(self):
        with Database() as db:
            db.register_collection_two(12301, "ruby", 400)
            pending = db.submit_collection_receipt(2, 12301, "bad-photo")
            import hashlib
            token = hashlib.sha256(b"bad-photo").hexdigest()[:16]
            db.review_collection_receipt(2, 12301, False, token)
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["free"], 6)
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["occupied"], 0)

    def test_five_minute_limit_removes_unsubmitted_registration(self):
        with Database() as db:
            db.register_collection_two(12301, "ruby", 400)
            entry = db.get_collection_entry(2, 12301)
            entry.joined_at = datetime.now() - timedelta(minutes=6)
            db.db.commit()
            with self.assertRaisesRegex(ValueError, "5 минут"):
                db.submit_collection_receipt(2, 12301, "too-late")
            self.assertIsNone(db.get_collection_entry(2, 12301))
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["free"], 6)

    def test_background_expiry_removes_only_unsubmitted_rows(self):
        with Database() as db:
            db.register_collection_two(12301, "ruby", 400)
            db.register_collection_two(12302, "ruby", 400)
            db.submit_collection_receipt(2, 12302, "valid-photo")
            db.get_collection_entry(2, 12301).joined_at = datetime.now() - timedelta(minutes=6)
            db.db.commit()
            expired = db.expire_unsubmitted_collection_two()
            self.assertEqual(expired["entries"], 1)
            self.assertEqual(expired["profiles"], [12301])
            self.assertIsNone(db.get_collection_entry(2, 12301))
            self.assertIsNotNone(db.get_collection_entry(2, 12302))
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["occupied"], 1)

    def test_seventy_tickets_cannot_be_oversold_by_late_photo(self):
        with Database() as db:
            db.register_collection_two(12301, "donat", 60)
            db.register_collection_two(12302, "donat", 10)
            db.submit_collection_receipt(2, 12301, "proof-60")
            db.submit_collection_receipt(2, 12302, "proof-10")
            with self.assertRaisesRegex(ValueError, "лимита|билетов"):
                db.register_collection_two(12303, "donat", 5)
            self.assertEqual(db.get_collection_two_capacity()["tickets"]["registered"], 70)


    def test_unsubmitted_ticket_request_does_not_block_later_proof(self):
        with Database() as db:
            db.register_collection_two(12301, "donat", 60)
            db.register_collection_two(12302, "donat", 10)
            db.submit_collection_receipt(2, 12302, "photo-10")
            db.register_collection_two(12303, "donat", 60)
            db.submit_collection_receipt(2, 12303, "photo-60")
            self.assertEqual(db.get_collection_two_capacity()["tickets"]["free"], 0)
            with self.assertRaisesRegex(ValueError, "заняты|закончились"):
                db.submit_collection_receipt(2, 12301, "late-photo-60")
            self.assertIsNone(db.get_collection_entry(2, 12301))
            self.assertEqual(db.get_collection_two_capacity()["tickets"]["registered"], 70)

    def test_simultaneous_sponsor_proofs_do_not_create_seventh(self):
        ids = list(range(12301, 12309))
        with Database() as db:
            for uid in ids:
                db.register_collection_two(uid, "ruby", 400)
        barrier = Barrier(len(ids))

        def send(uid):
            barrier.wait(timeout=15)
            try:
                with Database() as db:
                    db.submit_collection_receipt(2, uid, f"photo-{uid}")
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(max_workers=len(ids)) as pool:
            results = list(pool.map(send, ids))
        self.assertEqual(sum(results), 6)
        with Database() as db:
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["occupied"], 6)


if __name__ == "__main__":
    unittest.main()
