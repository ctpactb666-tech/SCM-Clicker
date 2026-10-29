"""Safe self-withdrawal from either SCM round (real SQLite, both profiles)."""
import hashlib
import json
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import handlers
from database import Database
from models import (
    Base, CollectionEntryArchive, CollectionTopup, ParticipantRole,
)

OWNER = 521285508


class SelfWithdrawalRoundTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        sessions_patch = patch('database.SessionLocal', self.Session)
        sessions_patch.start()
        self.addCleanup(sessions_patch.stop)
        Database._settings_cache.clear()
        with self.db() as db:
            db.set_setting("collection_open", "1")
            db.set_setting("max_donat", "14")
            db.set_setting("max_ruby", "12")
            db.set_setting("max_guest", "3")
            db.set_setting("max_tickets", "70")
            db.configure_collection_slot(
                2, status="open", mode="manual",
                chat_id=-1003786224111, topic_id=666814,
                settings_json=json.dumps({
                    "ticket_price": 110, "ruby_price": 1,
                    "max_donat": 14, "max_ruby": 6,
                    "max_guest": 3, "max_tickets": 70,
                    "min_ruby": 200, "min_tickets": 1,
                }),
            )
            db.add_participant({
                "user_id": OWNER, "name": "Main",
                "game_nickname": "FIRST", "game_tag": "first",
                "role": ParticipantRole.PENDING,
            })
            db.create_second_profile(
                OWNER, "Second", "same_owner", "SECOND", "second",
            )

    def tearDown(self):
        Database._settings_cache.clear()
        self.engine.dispose()

    def db(self):
        instance = Database.__new__(Database)
        instance.db = self.Session()
        return instance

    def archive(self, slot):
        with self.db() as db:
            return db.db.query(CollectionEntryArchive).filter_by(
                collection_id=slot, outcome="self_withdrawn",
            ).all()

    def test_approved_second_profile_can_cancel_round_two_and_join_round_one(self):
        with self.db() as db:
            main = db.register_collection_two(OWNER, "ruby", 200)
            extra = db.register_collection_two(-OWNER, "ruby", 400)
            archive_id = extra.collection_id
            db.submit_collection_receipt(2, -OWNER, "paid-second-400")
            db.review_collection_receipt(
                2, -OWNER, True, hashlib.sha256(b"paid-second-400").hexdigest()[:16],
            )
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["occupied"], 1)
            self.assertTrue(db.cancel_collection_two_application(
                -OWNER, allow_confirmed=True,
            ))
            self.assertIsNone(db.get_collection_entry(2, -OWNER))
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["occupied"], 0)
            self.assertEqual(db.get_collection_entry(2, OWNER).id, main.id)
            self.assertEqual(db.get_collection_entry(2, OWNER).receipt_status,
                             "not_submitted")
            other = db.get_participant(-OWNER)
            self.assertEqual(other.role, ParticipantRole.PENDING)
            self.assertFalse(other.paid)
            self.assertEqual(other.game_nickname, "SECOND")
            # A new application is required; the old approved check is NOT reused.
            db.set_pending_payment(
                -OWNER, ParticipantRole.RUBY, 0, 200, 0, "new-first-proof",
            )
            self.assertEqual(db.get_participant(-OWNER).receipt_status, "pending")
            self.assertEqual(db.get_collection_entry(2, OWNER).user_id, OWNER)
        audited = self.archive(archive_id)
        self.assertEqual(len(audited), 1)
        self.assertEqual(audited[0].user_id, -OWNER)
        self.assertEqual(audited[0].receipt_file_id, "paid-second-400")
        self.assertEqual(audited[0].receipt_status, "approved")
        self.assertEqual(audited[0].ruby_amount, 400)

    def test_approved_primary_cancels_and_joins_second_round_with_fresh_receipt(self):
        with self.db() as db:
            person = db.get_participant(-OWNER)
            person.role = ParticipantRole.RUBY
            person.ruby_amount = 200
            person.receipt_status = "approved"
            person.receipt_file_id = "old-first-receipt"
            person.paid = True
            db.db.commit()
            self.assertTrue(db.cancel_primary_unconfirmed_application(-OWNER))
            changed = db.get_participant(-OWNER)
            self.assertEqual(changed.role, ParticipantRole.PENDING)
            self.assertEqual(changed.ruby_amount, 0)
            self.assertIsNone(changed.receipt_file_id)
            self.assertFalse(changed.paid)
            self.assertEqual(changed.game_nickname, "SECOND")
            new = db.register_collection_two(-OWNER, "ruby", 400)
            self.assertEqual(new.receipt_status, "not_submitted")
            self.assertFalse(bool(new.approved_at))
            self.assertEqual(new.game_nickname, "SECOND")
            db.submit_collection_receipt(2, -OWNER, "fresh-second-check")
            self.assertEqual(db.get_collection_entry(2, -OWNER).receipt_status,
                             "pending")
        history = self.archive(0)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].user_id, -OWNER)
        self.assertEqual(history[0].receipt_file_id, "old-first-receipt")
        self.assertEqual(history[0].receipt_status, "approved")
        self.assertEqual(history[0].ruby_amount, 200)

    def test_pending_receipt_removed_and_stale_second_approval_is_impossible(self):
        with self.db() as db:
            db.register_collection_two(-OWNER, "donat", 5)
            db.submit_collection_receipt(2, -OWNER, "old-pending-ticket")
            self.assertTrue(db.cancel_collection_two_application(
                -OWNER, allow_confirmed=True,
            ))
            self.assertEqual(db.get_collection_two_capacity()["donat"]["occupied"], 0)
            with self.assertRaises(ValueError):
                db.review_collection_receipt(
                    2, -OWNER, True,
                    hashlib.sha256(b"old-pending-ticket").hexdigest()[:16],
                )
            replacement = db.register_collection_two(-OWNER, "donat", 3)
            self.assertEqual(replacement.receipt_status, "not_submitted")
            self.assertIsNone(replacement.receipt_file_id)

    def test_cancelled_approved_topup_does_not_leak_into_new_registration(self):
        with self.db() as db:
            db.register_collection_two(-OWNER, "ruby", 400)
            db.submit_collection_receipt(2, -OWNER, "paid400")
            db.review_collection_receipt(
                2, -OWNER, True, hashlib.sha256(b"paid400").hexdigest()[:16],
            )
            topup = db.create_collection_two_topup(
                -OWNER, 100, "extra-100",
            )
            topup_id = topup.id
            self.assertTrue(db.cancel_collection_two_application(
                -OWNER, allow_confirmed=True,
            ))
            self.assertEqual(db.get_collection_two_topup(topup_id).status, "cancelled")
            db.register_collection_two(-OWNER, "ruby", 200)
            self.assertEqual(db.get_collection_entry(2, -OWNER).ruby_amount, 200)

    def test_cancellation_rejected_for_closed_round_and_paid_e_guest(self):
        with self.db() as db:
            db.register_collection_two(-OWNER, "guest", 1)
            guest = db.get_collection_entry(2, -OWNER)
            guest.receipt_status = "redeemed_e"
            db.db.commit()
            with self.assertRaisesRegex(ValueError, "Е-баллы"):
                db.cancel_collection_two_application(
                    -OWNER, allow_confirmed=True,
                )
            self.assertIsNotNone(db.get_collection_entry(2, -OWNER))
            primary = db.get_participant(-OWNER)
            primary.role = ParticipantRole.GUEST
            primary.guest_via_plus = True
            db.db.commit()
            with self.assertRaisesRegex(ValueError, "Е-баллы"):
                db.cancel_primary_unconfirmed_application(-OWNER)
            self.assertEqual(db.get_participant(-OWNER).role, ParticipantRole.GUEST)

    def test_approval_of_cancelled_primary_receipt_is_rejected(self):
        with self.db() as db:
            db.set_pending_payment(
                -OWNER, ParticipantRole.DONAT, 5, 0, 550,
                "cancelled-first-payment",
            )
            self.assertTrue(db.cancel_primary_unconfirmed_application(-OWNER))
            user, reason = db.approve_payment(-OWNER)
            self.assertIsNone(user)
            self.assertNotEqual(reason, "OK")
            self.assertEqual(db.get_participant(-OWNER).pending_role, None)
        archive = self.archive(0)
        self.assertEqual(len(archive), 1)
        self.assertEqual(archive[0].receipt_file_id, "cancelled-first-payment")

    def test_one_use_confirmation_cannot_replay_across_workers(self):
        key = f"scm_cancel_nonce_{OWNER}"
        data = f"nonce0123456789:2:{-OWNER}"
        with self.db() as db:
            db.set_setting(key, data)
            # Populate the local cache to show it is not used for the
            # security check; SQL's WHERE value predicate is authoritative.
            self.assertEqual(db.get_setting(key), data)
        with self.db() as first_worker:
            self.assertTrue(first_worker.consume_once_user_action(key, data))
        with self.db() as another_worker:
            self.assertFalse(another_worker.consume_once_user_action(key, data))
            self.assertEqual(another_worker.get_setting(key, ""), "")
        with self.db() as db:
            db.set_setting(key, "newdifferentnonce:2:-521285508")
            self.assertFalse(db.consume_once_user_action(key, data))
            self.assertEqual(db.get_setting(key), "newdifferentnonce:2:-521285508")

    def test_secondary_only_signup_shows_one_simple_profile_cancel_button(self):
        with self.db() as db:
            db.register_collection_two(-OWNER, "ruby", 400)
            db.set_active_profile_slot(OWNER, "2")
        with (patch.object(handlers, "get_plus_points_chat_id", return_value=None),
              patch.object(handlers, "get_welcome_chat_id", return_value=None)):
            text, keyboard = handlers.build_profile_view(OWNER)
        labels = [button.text for row in keyboard.keyboard for button in row]
        self.assertIn("Второй профиль", text)
        self.assertIn("❌ Отменить участие в сборе", labels)
        self.assertNotIn("🚫 Отозвать заявку №1", labels)
        self.assertNotIn("🚫 Отозвать заявку №2", labels)


    def test_cancel_followup_offers_only_an_open_other_round(self):
        with self.db() as db:
            # Leaving round 2 offers round 1 only while its live flag is open.
            text, keyboard = handlers._scm_cancel_followup(db, 2)
            self.assertIn("записаться в сбор №1", text)
            self.assertEqual(keyboard.inline_keyboard[0][0].callback_data, "scm_choose:1")

            db.set_setting("collection_open", "0")
            text, keyboard = handlers._scm_cancel_followup(db, 2)
            self.assertEqual(text, "✅ Участие в сборе №2 отменено. Место освободилось.")
            self.assertIsNone(keyboard)

            # The same rule applies to offers for round 2.
            text, keyboard = handlers._scm_cancel_followup(db, 1)
            self.assertIn("записаться в сбор №2", text)
            self.assertEqual(keyboard.inline_keyboard[0][0].callback_data, "scm_choose:2")

            db.change_collection_status(2, "closed")
            text, keyboard = handlers._scm_cancel_followup(db, 1)
            self.assertEqual(text, "✅ Участие в сборе №1 отменено. Место освободилось.")
            self.assertIsNone(keyboard)


if __name__ == "__main__":
    unittest.main()
