"""Regression: unpaid SCM #1 role selections do not become participants."""
import time
import unittest
from datetime import datetime, timedelta

from database import Database
from models import Participant, ParticipantRole
from test_primary_collection_capacity import PrimaryCollectionCapacityTests


class PrimaryUnpaidRosterCleanupTests(unittest.TestCase):
    setUp = PrimaryCollectionCapacityTests.setUp
    new_participant = staticmethod(PrimaryCollectionCapacityTests.new_participant)

    def test_six_paid_sponsors_survive_six_orphan_drafts(self):
        from handlers import get_admin_collection_participants, format_admin_reserved_seats
        from collection_announcements import _day_capacity
        with Database() as db:
            db.set_setting("max_ruby", "20")
            for n in range(6):
                self.new_participant(
                    db, 510000 + n, role=ParticipantRole.RUBY,
                    ruby_amount=200, paid=True, receipt_status="approved",
                    receipt_file_id=f"proof-{n}")
            for n in range(6):
                self.new_participant(
                    db, 520000 + n, pending_role=ParticipantRole.RUBY,
                    pending_ruby_amount=200,
                    receipt_status="pending" if n % 2 else "none",
                    receipt_file_id=None)
            old = datetime.now() - timedelta(minutes=12)
            db.db.query(Participant).filter(
                Participant.user_id >= 520000, Participant.user_id < 520006
            ).update({Participant.updated_at: old}, synchronize_session=False)
            db.db.commit()

            visible = get_admin_collection_participants(db, 1)
            self.assertEqual(len(visible), 6)
            self.assertEqual({x["user_id"] for x in visible}, set(range(510000, 510006)))
            self.assertTrue(all(x["confirmed"] for x in visible))
            self.assertEqual(_day_capacity(db)["sponsor_free"], 14)
            diagnostic, _, _ = format_admin_reserved_seats(db, 1)
            self.assertIn("Спонсоры без подтверждения: 0", diagnostic)

            self.assertEqual(set(db.expire_primary_payment_drafts()), set(range(520000, 520006)))
            self.assertEqual(db.expire_primary_payment_drafts(), [])
            for uid in range(520000, 520006):
                p = db.get_participant(uid)
                self.assertEqual(p.role, ParticipantRole.PENDING)
                self.assertIsNone(p.pending_role)
                self.assertEqual(p.pending_ruby_amount, 0)
                self.assertIsNone(p.receipt_file_id)
            for uid in range(510000, 510006):
                p = db.get_participant(uid)
                self.assertEqual((p.role, p.ruby_amount, p.paid, p.receipt_status),
                                 (ParticipantRole.RUBY, 200, True, "approved"))
                self.assertEqual(p.receipt_file_id, f"proof-{uid-510000}")

            # Two additional paid sponsors joined today's collection.
            # The watchdog must preserve all eight, not restore the earlier six.
            for n in range(2):
                self.new_participant(
                    db, 530000 + n, role=ParticipantRole.RUBY,
                    ruby_amount=200, paid=True, receipt_status="approved",
                    receipt_file_id=f"new-proof-{n}")
            self.assertEqual(db.expire_primary_payment_drafts(), [])
            current = get_admin_collection_participants(db, 1)
            self.assertEqual(len(current), 8)
            self.assertEqual(sum(row["amount"] for row in current), 1600)
            self.assertTrue(all(row["confirmed"] and row["has_receipt"] for row in current))
            self.assertEqual(_day_capacity(db)["sponsor_free"], 12)

    def test_recent_orphan_draft_gets_full_five_minutes(self):
        with Database() as db:
            self.new_participant(db, 520101, pending_role=ParticipantRole.RUBY,
                                 pending_ruby_amount=200, receipt_status="none")
            self.assertEqual(db.expire_primary_payment_drafts(), [])
            self.assertEqual(db.get_participant(520101).pending_ruby_amount, 200)
            self.assertEqual(db.expire_primary_payment_drafts(now=time.time() + 301), [520101])
            self.assertIsNone(db.get_participant(520101).pending_role)

    def test_real_proof_survives_old_missing_timer(self):
        with Database() as db:
            self.new_participant(db, 520201, pending_role=ParticipantRole.RUBY,
                                 pending_ruby_amount=200, receipt_status="pending",
                                 receipt_file_id="telegram-photo-file")
            db.get_participant(520201).updated_at = datetime.now() - timedelta(hours=5)
            db.db.commit()
            self.assertEqual(db.expire_primary_payment_drafts(), [])
            self.assertEqual(db.get_participant(520201).pending_ruby_amount, 200)
            self.assertEqual(db.get_participant(520201).receipt_file_id, "telegram-photo-file")

    def test_expired_topup_draft_preserves_already_paid_sponsor(self):
        with Database() as db:
            self.new_participant(db, 520301, role=ParticipantRole.RUBY,
                                 ruby_amount=200, paid=True, receipt_status="approved",
                                 receipt_file_id="already-approved")
            db.update_participant(520301, dict(pending_role=ParticipantRole.RUBY,
                                               pending_ruby_amount=500))
            started = float(db._primary_live_setting("primary_payment_started:520301"))
            self.assertEqual(db.expire_primary_payment_drafts(now=started + 299), [])
            self.assertEqual(db.expire_primary_payment_drafts(now=started + 300), [520301])
            p = db.get_participant(520301)
            self.assertIsNone(p.pending_role)
            self.assertEqual((p.role, p.ruby_amount, p.paid, p.receipt_status),
                             (ParticipantRole.RUBY, 200, True, "approved"))
            self.assertEqual(p.receipt_file_id, "already-approved")


if __name__ == "__main__":
    unittest.main()
