"""Server-side deadlines and stale Telegram cards, using isolated databases."""
import time
import unittest
from unittest.mock import patch
import test_primary_collection_capacity as primary_tests
from database import Database
from models import ParticipantRole, Settings


class PrimaryPaymentDeadlineTests(unittest.TestCase):
    setUp = primary_tests.PrimaryCollectionCapacityTests.setUp
    new_participant = staticmethod(primary_tests.PrimaryCollectionCapacityTests.new_participant)

    def begin(self, uid=7001, role=ParticipantRole.DONAT):
        with Database() as db:
            self.new_participant(db, uid)
            db.update_participant(uid, dict(pending_role=role, pending_tickets=1,
                                           pending_ruby_amount=0, pending_total_price=10))
            return float(db._primary_live_setting(f"primary_payment_started:{uid}"))

    def publish_expired_round(self, db):
        import json
        from datetime import datetime, timedelta, timezone
        posted = (datetime.now(timezone.utc)-timedelta(minutes=7)).isoformat()
        db.set_setting('collection_1_collector_round_token', 'cutoff-round')
        db.set_setting('collection_1_game_invite_published_token', 'cutoff-round')
        db.set_setting('collection_1_game_invitation', json.dumps({'token':'cutoff-round', 'posted_at':posted}))

    def test_round_cutoff_blocks_ruby_proof_while_open_flag_remains_true(self):
        with Database() as db:
            self.new_participant(db, 7001)
            db.update_participant(7001, dict(pending_role=ParticipantRole.RUBY,
                                           pending_ruby_amount=1, pending_tickets=0, pending_total_price=0))
            self.publish_expired_round(db)
            with self.assertRaisesRegex(ValueError, 'завершён'):
                db.set_pending_payment(7001, ParticipantRole.RUBY, 0, 1, 0, 'late-ruby')
            self.assertNotEqual(db.get_participant(7001).receipt_status, 'pending')
            self.assertEqual(db._primary_live_setting('collection_open'), '1')

    def test_timely_proof_can_be_approved_after_round_cutoff(self):
        self.begin()
        with Database() as db:
            db.set_pending_payment(7001, ParticipantRole.DONAT, 1, 0, 10, 'timely-round-proof')
            self.publish_expired_round(db)
            participant, reason = db.approve_payment(7001)
            self.assertEqual(reason, 'OK')
            self.assertTrue(participant.paid)

    def test_deadline_survives_session_restart_and_rejects_at_boundary(self):
        started = self.begin()
        with patch('database.time.time', return_value=started+300), Database() as db:
            with self.assertRaisesRegex(ValueError, '5 минут'):
                db.set_pending_payment(7001, ParticipantRole.DONAT, 1, 0, 10,
                                       'late', require_deadline=True)
            self.assertNotEqual(db.get_participant(7001).receipt_status, 'pending')

    def test_timely_receipt_survives_expiration_and_can_be_reviewed_later(self):
        started = self.begin()
        with patch('database.time.time', return_value=started+299), Database() as db:
            db.set_pending_payment(7001, ParticipantRole.DONAT, 1, 0, 10,
                                   'timely', require_deadline=True)
        with Database() as db:
            self.assertEqual(db.expire_primary_payment_drafts(now=started+1000), [])
            p, reason = db.approve_payment(7001)
            self.assertEqual(reason, 'OK')
            self.assertEqual(p.tickets, 1)

    def test_missing_deadline_is_not_a_backdoor(self):
        with Database() as db:
            self.new_participant(db, 7001)
            with self.assertRaisesRegex(ValueError, '5 минут'):
                db.set_pending_payment(7001, ParticipantRole.DONAT, 1, 0, 10,
                                       'legacy', require_deadline=True)

    def test_expiration_clears_draft_but_preserves_approved_topup_balance(self):
        self.begin()
        with Database() as db:
            db.set_pending_payment(7001, ParticipantRole.DONAT, 1, 0, 10, 'first')
            db.approve_payment(7001)
            db.update_participant(7001, dict(pending_role=ParticipantRole.DONAT,
                                            pending_tickets=2, pending_total_price=20))
            started = float(db._primary_live_setting('primary_payment_started:7001'))
            self.assertEqual(db.expire_primary_payment_drafts(now=started+300), [7001])
            p = db.get_participant(7001)
            self.assertEqual((p.role, p.tickets, p.paid), (ParticipantRole.DONAT, 1, True))
            self.assertIsNone(p.pending_role)

    def test_stale_card_cannot_approve_or_reject_same_file_resubmission(self):
        self.begin()
        with Database() as db:
            db.set_pending_payment(7001, ParticipantRole.DONAT, 1, 0, 10, 'same-file')
            old = db.primary_receipt_token(7001)
            db.reject_payment(7001, expected_token=old)
            db.set_pending_payment(7001, ParticipantRole.DONAT, 1, 0, 10, 'same-file')
            fresh = db.primary_receipt_token(7001)
            self.assertNotEqual(old, fresh)
            self.assertIsNone(db.approve_payment(7001, expected_token=old)[0])
            self.assertIsNone(db.reject_payment(7001, expected_token=old))
            self.assertEqual(db.approve_payment(7001, expected_token=fresh)[1], 'OK')
            self.assertIsNone(db.approve_payment(7001, expected_token=fresh)[0])
            self.assertEqual(db.get_participant(7001).tickets, 1)

    def test_pending_proof_amount_cannot_be_changed_by_stale_form(self):
        self.begin()
        with Database() as db:
            db.set_pending_payment(7001, ParticipantRole.DONAT, 1, 0, 10, 'proof')
            with self.assertRaisesRegex(ValueError, 'уже на проверке'):
                db.update_participant(7001, dict(pending_role=ParticipantRole.RUBY,
                                                pending_ruby_amount=200))
            p = db.get_participant(7001)
            self.assertEqual(p.pending_role, ParticipantRole.DONAT)
            self.assertEqual(p.receipt_file_id, 'proof')

    def test_legacy_pending_proof_gets_stable_nonce_on_reopen(self):
        with Database() as db:
            self.new_participant(db, 7001, receipt_status='pending', receipt_file_id='legacy')
            first = db.ensure_primary_receipt_token(7001)
            self.assertTrue(first)
            self.assertEqual(first, db.ensure_primary_receipt_token(7001))

    def test_new_form_does_not_reserve_place(self):
        self.begin()
        from collection_announcements import _day_capacity
        with Database() as db:
            self.assertEqual(_day_capacity(db)['ticket_free'], 3)

    def test_topup_statistics_count_only_new_payment(self):
        from models import Statistic
        self.begin()
        with Database() as db:
            db.set_pending_payment(7001, ParticipantRole.DONAT, 1, 0, 10, 'first')
            db.approve_payment(7001)
            db.set_pending_payment(7001, ParticipantRole.DONAT, 1, 0, 10, 'topup')
            db.approve_payment(7001)
            self.assertEqual(db.db.query(Statistic).filter_by(key='total_revenue').one().value, 20)
            self.assertEqual(db.db.query(Statistic).filter_by(key='total_registrations').one().value, 1)

    def test_test_mode_preserves_requested_ticket_count(self):
        import asyncio
        import handlers
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        with Database() as db:
            self.new_participant(db, 7001)
            db.set_setting('max_tickets', '10')
            db.set_setting('collection_test_mode', '1')
        message = SimpleNamespace(text='4', from_user=SimpleNamespace(id=7001),
                                  bot=object(), answer=AsyncMock())
        state = SimpleNamespace(clear=AsyncMock())
        with (patch.object(handlers, 'is_collection_test_mode', return_value=True),
              patch.object(handlers, 'get_party_info', return_value={'min_tickets': 1}),
              patch.object(handlers, 'get_price_per_ticket', return_value=10),
              patch.object(handlers, 'get_max_donat', return_value=3),
              patch.object(handlers, 'main_keyboard_for', new_callable=AsyncMock),
              patch.object(handlers, 'update_party_slots_message', new_callable=AsyncMock)):
            asyncio.run(handlers.process_ticket_count(message, state))
        with Database() as db:
            self.assertEqual(db.get_participant(7001).tickets, 4)
            self.assertEqual(db.get_participant(7001).total_price, 40)

    def test_cancelled_draft_cannot_be_revived_by_old_photo_state(self):
        self.begin()
        with Database() as db:
            db.cancel_primary_unconfirmed_application(7001)
            with self.assertRaises(ValueError):
                db.set_pending_payment(7001, ParticipantRole.DONAT, 1, 0, 10,
                                       'late-old-state', require_deadline=True)
            self.assertIsNone(db.get_participant(7001).pending_role)


if __name__ == '__main__':
    unittest.main()

