"""Concurrent signup regression tests for SCM collection #2.

Uses an isolated on-disk SQLite database so every worker has its own
connection and the database's actual writer-lock behaviour is exercised.
"""
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, CollectionEntry
from database import Database


class ConcurrentCollectionTwoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="scm-signup-test-")
        self.path = os.path.join(self.temp.name, "test.sqlite3")
        self.engine = create_engine(
            "sqlite:///" + self.path,
            connect_args={"timeout": 30, "check_same_thread": False},
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        with self.db() as db:
            db.configure_collection_slot(
                1, status="open", chat_id=-100111, topic_id=11,
                settings_json="{}",
            )
            db.configure_collection_slot(
                2, status="open", chat_id=-100222, topic_id=22,
                settings_json=json.dumps({
                    "ticket_price": 10, "ruby_price": 20,
                    "max_donat": 2, "max_ruby": 1, "max_guest": 1,
                }),
            )

    def db(self):
        obj = Database.__new__(Database)
        obj.db = self.Session()
        return obj

    def tearDown(self):
        self.engine.dispose()
        self.temp.cleanup()

    def test_same_user_simultaneous_callbacks_create_one_entry(self):
        barrier = threading.Barrier(2)
        def signup(_):
            barrier.wait(timeout=10)
            try:
                with self.db() as db:
                    db.register_collection_two(555001, "donat", 1)
                return "ok"
            except ValueError as exc:
                return str(exc)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(signup, range(2)))
        self.assertEqual(outcomes.count("ok"), 1, outcomes)
        with self.db() as db:
            slot = db.get_collection_slot(2)
            self.assertEqual(db.db.query(CollectionEntry).filter_by(
                collection_id=slot.id, user_id=555001).count(), 1)

    def test_many_users_never_exceed_role_capacity(self):
        workers = 24
        barrier = threading.Barrier(workers)

        def signup(index):
            barrier.wait(timeout=20)
            try:
                with self.db() as db:
                    uid = 600000 + index
                    db.register_collection_two(uid, "donat", 1)
                    db.submit_collection_receipt(2, uid, f"photo-{uid}")
                return True
            except ValueError as exc:
                if "места" not in str(exc).lower():
                    raise
                return False

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(signup, range(workers)))

        self.assertEqual(sum(results), 2)
        with self.db() as db:
            slot = db.get_collection_slot(2)
            self.assertEqual(
                db.db.query(CollectionEntry).filter_by(
                    collection_id=slot.id, role="donat",
                    receipt_status="pending",
                ).count(),
                2,
            )
            self.assertEqual(db.get_collection_two_capacity()["donat"]["occupied"], 2)

    def test_concurrent_sponsors_limit_one(self):
        workers = 12
        barrier = threading.Barrier(workers)

        def signup(index):
            barrier.wait(timeout=20)
            try:
                with self.db() as db:
                    uid = 710000 + index
                    db.register_collection_two(uid, "ruby", 1)
                    db.submit_collection_receipt(2, uid, f"diamonds-{uid}")
                return True
            except ValueError as exc:
                if "места" not in str(exc).lower():
                    raise
                return False

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(signup, range(workers)))
        self.assertEqual(sum(results), 1)
        with self.db() as db:
            slot = db.get_collection_slot(2)
            self.assertEqual(
                db.db.query(CollectionEntry).filter_by(
                    collection_id=slot.id, role="ruby", receipt_status="pending",
                ).count(), 1,
            )

    def test_independent_role_caps(self):
        with self.db() as db:
            db.register_collection_two(700001, "ruby", 1)
            db.submit_collection_receipt(2, 700001, "diamonds-proof")
        with self.db() as db:
            db.register_collection_two(700002, "ruby", 1)
            with self.assertRaisesRegex(ValueError, "места|Места"):
                db.submit_collection_receipt(2, 700002, "too-late-proof")
        with self.db() as db:
            db.register_collection_two(700003, "donat", 1)
        with self.db() as db:
            slot = db.get_collection_slot(2)
            entries = db.db.query(CollectionEntry).filter_by(
                collection_id=slot.id
            ).all()
            self.assertEqual(
                sorted((entry.user_id, entry.role) for entry in entries),
                [(700001, "ruby"), (700003, "donat")],
            )

    def test_two_hundred_diamonds_and_four_hundred_use_same_sponsor_seat(self):
        """A sponsor occupies ONE place regardless of diamond quantity."""
        with self.db() as db:
            before=db.get_collection_two_capacity()
            self.assertEqual(before["ruby"]["free"],1)
            self.assertEqual(before["donat"]["free"],2)
            db.register_collection_two(777001,"ruby",200)
            db.submit_collection_receipt(2,777001,"photo-200")
        with self.db() as db:
            now=db.get_collection_two_capacity()
            self.assertEqual(now["ruby"]["occupied"],1)
            self.assertEqual(now["ruby"]["confirmed"],0)
            self.assertEqual(now["ruby"]["unconfirmed"],1)
            self.assertEqual(now["ruby"]["free"],0)
            self.assertEqual(now["diamonds_registered"],200)
            self.assertEqual(now["donat"]["free"],2)
            db.register_collection_two(777002,"ruby",400)
            with self.assertRaisesRegex(ValueError, r"места|Места"):
                db.submit_collection_receipt(2,777002,"photo-400")
            # No amount-based prioritization and no accidental donation seat loss.
        with self.db() as db:
            db.cancel_collection_two_application(777001, allow_confirmed=True)
        with self.db() as db:
            free=db.get_collection_two_capacity()
            self.assertEqual(free["ruby"]["free"],1)
            db.register_collection_two(777002,"ruby",400)
            db.submit_collection_receipt(2, 777002, "photo-400")
        with self.db() as db:
            after=db.get_collection_two_capacity()
            self.assertEqual(after["ruby"]["occupied"],1)
            self.assertEqual(after["diamonds_registered"],400)
            self.assertEqual(after["donat"]["occupied"],0)

    def test_live_capacity_isolation_and_ticket_pool(self):
        with self.db() as db:
            first=db.get_collection_slot(1)
            db.db.add(CollectionEntry(
                collection_id=first.id,user_id=777009,
                role="ruby",ruby_amount=999,receipt_status="approved"))
            db.db.commit()
            db.register_collection_two(777010,"donat",3)
            db.submit_collection_receipt(2,777010,"ticket-photo")
        with self.db() as db:
            info=db.get_collection_two_capacity()
            self.assertEqual(info["ruby"]["occupied"],0)
            self.assertEqual(info["diamonds_registered"],0)
            self.assertEqual(info["donat"]["occupied"],1)
            self.assertEqual(info["tickets"]["registered"],3)
            self.assertEqual(info["tickets"]["free"],
                             max(0,info["tickets"]["limit"]-3))

    def test_restart_reopens_persisted_collections_without_data_loss(self):
        # A separate engine/session simulates a process restarting while the
        # same database file remains on disk. No Telegram or production DB used.
        with self.db() as db:
            first = db.get_collection_slot(1)
            db.db.add(CollectionEntry(
                collection_id=first.id, user_id=810001,
                display_name="first participant", role="guest",
                is_guest=True, receipt_status="not_required",
            ))
            db.db.commit()
            db.register_collection_two(810002, "donat", 3)
            second = db.get_collection_entry(2, 810002)
            second.receipt_status = "approved"
            db.db.commit()

        restarted_engine = create_engine(
            "sqlite:///" + self.path,
            connect_args={"timeout": 30, "check_same_thread": False},
        )
        restarted_session = sessionmaker(bind=restarted_engine)
        try:
            restarted_db = Database.__new__(Database)
            restarted_db.db = restarted_session()
            with restarted_db as db:
                first = db.get_collection_slot(1)
                second = db.get_collection_slot(2)
                self.assertEqual(first.status, "open")
                self.assertEqual(second.status, "open")
                first_entry = db.db.query(CollectionEntry).filter_by(
                    collection_id=first.id, user_id=810001,
                ).one()
                second_entry = db.get_collection_entry(2, 810002)
                self.assertEqual(first_entry.display_name, "first participant")
                self.assertEqual(second_entry.receipt_status, "approved")
                self.assertEqual(second_entry.tickets, 3)
                with self.assertRaisesRegex(ValueError, "уже зарегистрированы"):
                    db.register_collection_two(810002, "donat", 3)
        finally:
            restarted_engine.dispose()

    def test_independent_first_collection_is_not_modified(self):
        with self.db() as db:
            slot1 = db.get_collection_slot(1)
            db.db.add(CollectionEntry(
                collection_id=slot1.id, user_id=555001,
                display_name="first", role="guest", is_guest=True,
            ))
            db.db.commit()
        with self.db() as db:
            db.register_collection_two(555001, "donat", 1)
        with self.db() as db:
            slot1 = db.get_collection_slot(1)
            slot2 = db.get_collection_slot(2)
            first = db.db.query(CollectionEntry).filter_by(
                collection_id=slot1.id, user_id=555001).one()
            second = db.db.query(CollectionEntry).filter_by(
                collection_id=slot2.id, user_id=555001).one()
            self.assertEqual(first.display_name, "first")
            self.assertEqual(first.role, "guest")
            self.assertEqual(second.role, "donat")
            self.assertNotEqual(first.collection_id, second.collection_id)


if __name__ == "__main__":
    unittest.main()
