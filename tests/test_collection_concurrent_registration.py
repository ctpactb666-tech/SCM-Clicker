"""Concurrent slot-2 admission test against a real file-backed SQLite database."""
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base, CollectionEntry, CollectionSlot


class ConcurrentRegistrationTests(unittest.TestCase):
    def test_ten_callbacks_competing_for_one_donat_place(self):
        fd, path = tempfile.mkstemp(prefix="scm-reg-", suffix=".sqlite3")
        os.close(fd)
        engine = create_engine("sqlite:///" + path, connect_args={"timeout": 20})
        try:
            Base.metadata.create_all(engine)
            sessions = sessionmaker(bind=engine)
            with sessions() as session:
                session.add(CollectionSlot(
                    slot_number=2, status="open",
                    settings_json=json.dumps({
                        "ticket_price": 100, "ruby_price": 50, "max_donat": 1,
                    }),
                ))
                session.commit()

            def attempt(user_id):
                with sessions() as session:
                    db = Database.__new__(Database)
                    db.db = session
                    try:
                        db.register_collection_two(user_id, "donat", 1)
                        db.submit_collection_receipt(2, user_id, f"proof-{user_id}")
                        return "accepted"
                    except ValueError:
                        return "full"

            with ThreadPoolExecutor(max_workers=10) as pool:
                outcomes = list(pool.map(attempt, range(8500000, 8500010)))
            self.assertEqual(outcomes.count("accepted"), 1)
            self.assertEqual(outcomes.count("full"), 9)
            with sessions() as session:
                self.assertEqual(session.query(CollectionEntry).filter_by(receipt_status="pending").count(), 1)
        finally:
            engine.dispose()
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
