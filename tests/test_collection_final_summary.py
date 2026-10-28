"""Final roster totals must count approved members only and never mix slots."""
import unittest
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base, CollectionEntry, CollectionSlot


class FinalRosterSummaryTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()
        self.db = Database.__new__(Database)
        self.db.db = self.session
        self.slot1 = CollectionSlot(slot_number=1, status="open", settings_json="{}")
        self.slot2 = CollectionSlot(slot_number=2, status="open", settings_json="{}")
        self.session.add_all([self.slot1, self.slot2])
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_final_excludes_unpaid_and_unapproved(self):
        self.session.add_all([
            CollectionEntry(collection_id=self.slot2.id, user_id=22001,
                            role="donat", receipt_status="approved"),
            CollectionEntry(collection_id=self.slot2.id, user_id=22002,
                            role="donat", receipt_status="pending"),
            CollectionEntry(collection_id=self.slot2.id, user_id=22003,
                            role="ruby", receipt_status="approved"),
            CollectionEntry(collection_id=self.slot2.id, user_id=22004,
                            role="guest", is_guest=True, receipt_status="not_required",
                            approved_at=datetime(2026, 10, 22)),
            CollectionEntry(collection_id=self.slot2.id, user_id=22005,
                            role="guest", is_guest=True, receipt_status="not_required"),
            CollectionEntry(collection_id=self.slot1.id, user_id=11001,
                            role="donat", receipt_status="approved"),
        ])
        self.session.commit()
        second = self.db.get_collection_summary(2)
        first = self.db.get_collection_summary(1)
        self.assertEqual(second["total"], 3)
        self.assertEqual(second["final_total"], 3)
        self.assertEqual(second["final_dealers"], 1)
        self.assertEqual(second["final_sponsors"], 1)
        self.assertEqual(second["final_guests"], 1)
        self.assertEqual(first["total"], 1)
        self.assertEqual(first["final_total"], 1)
        self.assertEqual(first["final_dealers"], 1)

    def test_rejected_receipts_and_guest_candidates_not_in_final_totals(self):
        self.session.add_all([
            CollectionEntry(collection_id=self.slot2.id, user_id=32001,
                            role="donat", receipt_status="rejected"),
            CollectionEntry(collection_id=self.slot2.id, user_id=32002,
                            role="ruby", receipt_status="pending",
                            receipt_file_id="unreviewed"),
            CollectionEntry(collection_id=self.slot2.id, user_id=32003,
                            role="guest", is_guest=True,
                            receipt_status="not_required"),
            CollectionEntry(collection_id=self.slot2.id, user_id=32004,
                            role="guest", is_guest=True,
                            receipt_status="not_required",
                            approved_at=datetime(2026, 10, 22)),
            CollectionEntry(collection_id=self.slot1.id, user_id=12001,
                            role="ruby", receipt_status="approved"),
        ])
        self.session.commit()
        second = self.db.get_collection_summary(2)
        self.assertEqual(second["total"], 2)
        self.assertEqual(second["final_total"], 1)
        self.assertEqual(second["final_dealers"], 0)
        self.assertEqual(second["final_sponsors"], 0)
        self.assertEqual(second["final_guests"], 1)
        self.assertEqual(second["guest_candidates"], 1)
        first = self.db.get_collection_summary(1)
        self.assertEqual(first["final_total"], 1)
        self.assertEqual(first["final_sponsors"], 1)

    def test_same_user_approved_in_first_pending_in_second_counts_only_first(self):
        self.session.add_all([
            CollectionEntry(collection_id=self.slot1.id, user_id=45001,
                            role="donat", receipt_status="approved"),
            CollectionEntry(collection_id=self.slot2.id, user_id=45001,
                            role="donat", receipt_status="pending",
                            receipt_file_id="second-unreviewed"),
        ])
        self.session.commit()
        self.assertEqual(self.db.get_collection_summary(1)["final_total"], 1)
        self.assertEqual(self.db.get_collection_summary(2)["final_total"], 0)
        second = self.session.query(CollectionEntry).filter_by(
            collection_id=self.slot2.id, user_id=45001).one()
        second.receipt_status = "approved"
        self.session.commit()
        self.assertEqual(self.db.get_collection_summary(1)["final_total"], 1)
        self.assertEqual(self.db.get_collection_summary(2)["final_total"], 1)

    def test_not_configured_summary_has_zero_final_counters(self):
        self.session.query(CollectionSlot).filter_by(slot_number=2).delete()
        self.session.commit()
        summary = self.db.get_collection_summary(2)
        for key in ("final_total", "final_dealers", "final_sponsors", "final_guests"):
            self.assertEqual(summary[key], 0)


if __name__ == "__main__":
    unittest.main()
