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
                    db.register_collection_two(600000 + index, "donat", 1)
                return True
            except ValueError as exc:
                if "Места" not in str(exc):
                    raise
                return False

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(signup, range(workers)))

        self.assertEqual(sum(results), 2)
        with self.db() as db:
            slot = db.get_collection_slot(2)
            self.assertEqual(
                db.db.query(CollectionEntry).filter_by(
                    collection_id=slot.id, role="donat"
                ).count(),
                2,
            )

    def test_independent_role_caps(self):
        with self.db() as db:
            db.register_collection_two(700001, "ruby", 1)
        with self.db() as db:
            with self.assertRaisesRegex(ValueError, "Места"):
                db.register_collection_two(700002, "ruby", 1)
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
