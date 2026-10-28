"""Regression tests for slot-2 registration integrity and slot isolation."""
import json
import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from database import Database
from models import Base, CollectionEntry, CollectionSlot


class CollectionRegistrationIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()
        self.db = Database.__new__(Database)
        self.db.db = self.session
        self.session.add_all([
            CollectionSlot(slot_number=1, status="open", settings_json="{}"),
            CollectionSlot(slot_number=2, status="open", settings_json=json.dumps({
                "ticket_price": 100, "ruby_price": 50,
                "max_donat": 2, "max_ruby": 2, "max_guest": 2,
            })),
        ])
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_duplicate_registration_keeps_original_payment(self):
        first = self.db.register_collection_two(910001, "donat", 3)
        self.assertEqual(first.tickets, 3)
        self.assertEqual(first.total_price, 300)
        with self.assertRaisesRegex(ValueError, "зарегистрированы"):
            self.db.register_collection_two(910001, "donat", 10)
        rows = self.session.query(CollectionEntry).filter_by(
            collection_id=self.db.get_collection_slot(2).id, user_id=910001
        ).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].tickets, 3)
        self.assertEqual(rows[0].total_price, 300)

    def test_slot_one_entry_is_never_modified(self):
        one = self.db.get_collection_slot(1)
        two = self.db.get_collection_slot(2)
        self.session.add(CollectionEntry(collection_id=one.id, user_id=910002, role="ruby", ruby_amount=5))
        self.session.commit()
        self.db.register_collection_two(910002, "guest")
        self.assertEqual(self.session.query(CollectionEntry).filter_by(collection_id=one.id).count(), 1)
        self.assertEqual(self.session.query(CollectionEntry).filter_by(collection_id=two.id).count(), 1)
        self.assertEqual(self.db.get_collection_entry(1, 910002).ruby_amount, 5)

    def test_limits_and_invalid_guest_quantity(self):
        self.db.register_collection_two(910003, "donat", 1)
        self.db.register_collection_two(910004, "donat", 3)
        self.db.submit_collection_receipt(2, 910003, "first")
        self.db.submit_collection_receipt(2, 910004, "second")
        with self.assertRaisesRegex(ValueError, "закончились"):
            self.db.register_collection_two(910005, "donat", 1)
        with self.assertRaises(ValueError):
            self.db.register_collection_two(910006, "guest", 10)
        self.assertIsNone(self.db.get_collection_entry(2, 910006))

    def test_guest_candidates_are_unlimited_but_approvals_are_capped(self):
        self.db.register_collection_two(910010, "guest")
        self.db.register_collection_two(910011, "guest")
        self.db.register_collection_two(910012, "guest")
        self.db.review_collection_guest(910010, True)
        self.db.review_collection_guest(910011, True)
        with self.assertRaisesRegex(ValueError, "Лимит гостей"):
            self.db.review_collection_guest(910012, True)
        self.assertIsNone(self.db.get_collection_entry(2, 910012).approved_at)
        self.assertEqual(self.db.get_collection_summary(2)["guests"], 2)
        self.assertEqual(self.db.get_collection_summary(2)["guest_candidates"], 1)

    def test_closed_collection_does_not_accept_applications(self):
        self.db.configure_collection_slot(2, status="closed")
        with self.assertRaisesRegex(ValueError, "закрыт"):
            self.db.register_collection_two(910007, "ruby", 1)
        self.assertIsNone(self.db.get_collection_entry(2, 910007))


if __name__ == "__main__":
    unittest.main()
