"""Database regressions for independent collection registration and receipt review."""
import unittest
import json

from database import Database
from models import init_db


class CollectionReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        # Independent fixed slots: never manipulate legacy Participant records.
        with Database() as db:
            db.configure_collection_slot(1, status="open", chat_id=-100111, topic_id=11)
            db.configure_collection_slot(2, status="open", chat_id=-100222, topic_id=22,
                                         settings_json=json.dumps({"ticket_price": 100, "ruby_price": 50,
                                                                   "max_donat": 15, "max_ruby": 4, "max_guest": 3, "start_time": "21:00"}))
            for slot in (1, 2):
                for user_id in (812345001, 812345002, 812345003, 812345004, 812345005, 812345006, 812345007, 812345008, 812345099):
                    entry = db.get_collection_entry(slot, user_id)
                    if entry is not None:
                        db.db.delete(entry)
            db.db.commit()

    def test_receipt_api_rejects_boolean_identifiers_and_nonboolean_decisions(self):
        with Database() as db:
            db.upsert_collection_entry(2, 812345007, role="donat", tickets=1,
                                       total_price=100, receipt_status="not_submitted")
            for invalid_slot, invalid_user in ((True, 812345007), (2, True), (False, 812345007)):
                with self.subTest(slot=invalid_slot, user=invalid_user):
                    with self.assertRaises(ValueError):
                        db.submit_collection_receipt(invalid_slot, invalid_user, "receipt")
                    with self.assertRaises(ValueError):
                        db.review_collection_receipt(invalid_slot, invalid_user, True)
            db.submit_collection_receipt(2, 812345007, "valid_receipt")
            for decision in (1, 0, "true", None):
                with self.subTest(decision=decision):
                    with self.assertRaises(ValueError):
                        db.review_collection_receipt(2, 812345007, decision)
            self.assertEqual(db.get_collection_entry(2, 812345007).receipt_status, "pending")

    def test_second_collection_receipt_approval_is_one_time(self):
        with Database() as db:
            user = 812345001
            db.upsert_collection_entry(
                2, user, role="donat", tickets=2, total_price=200,
                receipt_status="not_submitted",
            )
            entry = db.submit_collection_receipt(2, user, "telegram_file_id")
            self.assertEqual(entry.receipt_status, "pending")
            with self.assertRaises(ValueError):
                db.submit_collection_receipt(2, user, "replacement_id")
            approved = db.review_collection_receipt(2, user, True)
            self.assertEqual(approved.receipt_status, "approved")
            self.assertIsNotNone(approved.approved_at)
            with self.assertRaises(ValueError):
                db.review_collection_receipt(2, user, True)
            with self.assertRaises(ValueError):
                db.submit_collection_receipt(2, user, "replay_id")
            self.assertIsNone(db.get_collection_entry(1, user))

    def test_rejected_receipt_can_be_replaced_but_not_autoapproved(self):
        with Database() as db:
            user = 812345002
            db.upsert_collection_entry(
                2, user, role="ruby", ruby_amount=3, total_price=150,
                receipt_status="not_submitted",
            )
            with self.assertRaises(ValueError):
                db.review_collection_receipt(2, user, True)
            db.submit_collection_receipt(2, user, "initial")
            rejected = db.review_collection_receipt(2, user, False)
            self.assertEqual(rejected.receipt_status, "rejected")
            self.assertIsNone(rejected.approved_at)
            self.assertEqual(db.submit_collection_receipt(2, user, "retry").receipt_status, "pending")
            self.assertEqual(db.get_collection_entry(2, user).receipt_file_id, "retry")

    def test_same_user_in_different_collections_keeps_separate_roles(self):
        with Database() as db:
            user = 812345003
            db.upsert_collection_entry(1, user, role="guest", is_guest=True, receipt_status="not_required")
            db.upsert_collection_entry(
                2, user, role="donat", tickets=1, total_price=100,
                receipt_status="not_submitted",
            )
            self.assertEqual(db.get_collection_entry(1, user).role, "guest")
            self.assertEqual(db.get_collection_entry(2, user).role, "donat")
            self.assertEqual(db.get_collection_summary(1)["guests"], 1)
            self.assertEqual(db.get_collection_summary(2)["dealers"], 1)
            db.submit_collection_receipt(2, user, "separate")
            self.assertEqual(db.get_collection_entry(1, user).receipt_status, "not_required")
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "pending")


    def test_guest_registration_rejects_extra_places_and_boolean_amounts(self):
        with Database() as db:
            for amount in (0, 2, -1, True, False, 1000000):
                with self.subTest(amount=amount):
                    with self.assertRaisesRegex(ValueError, "Недопустимое количество"):
                        db.register_collection_two(812345007, "guest", amount)
            self.assertIsNone(db.get_collection_entry(2, 812345007))

    def test_guest_candidates_require_admin_approval(self):
        with Database() as db:
            entry = db.register_collection_two(812345004, "guest")
            self.assertEqual(entry.role, "guest")
            self.assertIsNone(entry.approved_at)
            self.assertEqual(db.get_collection_summary(2)["guest_candidates"], 1)
            self.assertEqual(db.get_collection_summary(2)["guests"], 0)
            approved = db.review_collection_guest(812345004, True)
            self.assertIsNotNone(approved.approved_at)
            self.assertEqual(db.get_collection_summary(2)["guest_candidates"], 0)
            self.assertEqual(db.get_collection_summary(2)["guests"], 1)
            with self.assertRaises(ValueError):
                db.review_collection_guest(812345004, True)

    def test_reopen_archives_previous_round_and_never_reuses_approved_receipts(self):
        with Database() as db:
            db.register_collection_two(812345005, "donat", 3)
            db.upsert_collection_entry(1, 812345005, role="guest", is_guest=True,
                                       receipt_status="not_required")
            db.submit_collection_receipt(2, 812345005, "first_round_receipt")
            db.review_collection_receipt(2, 812345005, True)
            db.change_collection_status(2, "finished")
            db.change_collection_status(2, "draft")
            self.assertIsNone(db.get_collection_entry(2, 812345005))
            self.assertIsNotNone(db.get_collection_entry(1, 812345005))
            archived = db.get_collection_two_archive()
            self.assertTrue(any(x.user_id == 812345005 and
                                x.receipt_status == "approved" and
                                x.outcome == "finished" for x in archived))
            db.change_collection_status(2, "open")
            self.assertEqual(db.register_collection_two(812345005, "donat", 1).receipt_status, "not_submitted")
            with self.assertRaises(ValueError):
                db.review_collection_receipt(2, 812345005, True)

    def test_same_user_receipts_are_reviewed_in_selected_collection_only(self):
        with Database() as db:
            user = 812345008
            db.upsert_collection_entry(1, user, role="donat", tickets=1,
                                       total_price=100, receipt_status="not_submitted")
            db.upsert_collection_entry(2, user, role="ruby", ruby_amount=3,
                                       total_price=150, receipt_status="not_submitted")
            db.submit_collection_receipt(1, user, "receipt_for_slot_one")
            db.submit_collection_receipt(2, user, "receipt_for_slot_two")
            db.review_collection_receipt(2, user, True)
            first = db.get_collection_entry(1, user)
            second = db.get_collection_entry(2, user)
            self.assertEqual(first.receipt_status, "pending")
            self.assertEqual(first.receipt_file_id, "receipt_for_slot_one")
            self.assertIsNone(first.approved_at)
            self.assertEqual(second.receipt_status, "approved")
            self.assertEqual(second.receipt_file_id, "receipt_for_slot_two")
            self.assertIsNotNone(second.approved_at)
            db.review_collection_receipt(1, user, False)
            self.assertEqual(db.get_collection_entry(1, user).receipt_status, "rejected")
            self.assertEqual(db.get_collection_entry(2, user).receipt_status, "approved")

    def test_pending_receipt_cannot_be_approved_after_collection_closes(self):
        with Database() as db:
            db.register_collection_two(812345099, "donat", 1)
            db.submit_collection_receipt(2, 812345099, "receipt_for_closed_round")
            db.change_collection_status(2, "closed")
            with self.assertRaisesRegex(ValueError, "только пока сбор открыт"):
                db.review_collection_receipt(2, 812345099, True)
            entry = db.get_collection_entry(2, 812345099)
            self.assertEqual(entry.receipt_status, "pending")
            self.assertIsNone(entry.approved_at)

    def test_guest_registration_rejects_extra_amount_without_creating_entry(self):
        with Database() as db:
            user = 812345099
            for amount in (0, 2, 3, 10, -1):
                with self.subTest(amount=amount):
                    with self.assertRaisesRegex(ValueError, "количество"):
                        db.register_collection_two(user, "guest", amount)
                    self.assertIsNone(db.get_collection_entry(2, user))
            guest = db.register_collection_two(user, "guest", 1)
            self.assertEqual(guest.total_price, 0)
            self.assertEqual(guest.receipt_status, "not_required")

    def test_closed_collection_rejects_new_applications_without_touching_first(self):
        with Database() as db:
            user = 812345099
            db.upsert_collection_entry(1, user, role="donat", tickets=1,
                                       total_price=100, receipt_status="not_submitted")
            db.change_collection_status(2, "closed")
            with self.assertRaisesRegex(ValueError, "закрыт"):
                db.register_collection_two(user, "donat", 1)
            self.assertIsNone(db.get_collection_entry(2, user))
            self.assertEqual(db.get_collection_entry(1, user).total_price, 100)

    def test_duplicate_callback_cannot_change_paid_registration(self):
        with Database() as db:
            first = db.register_collection_two(812345004, "ruby", 3)
            self.assertEqual(first.ruby_amount, 3)
            with self.assertRaises(ValueError):
                db.register_collection_two(812345004, "ruby", 10)
            self.assertEqual(db.get_collection_entry(2, 812345004).ruby_amount, 3)
            self.assertIsNone(db.get_collection_entry(1, 812345004))


    def test_cannot_finish_with_unreviewed_checks_or_empty_final_list(self):
        with Database() as db:
            db.register_collection_two(812345006, "donat", 1)
            db.submit_collection_receipt(2, 812345006, "awaiting_admin")
            with self.assertRaisesRegex(ValueError, "Проверьте все ожидающие чеки"):
                db.change_collection_status(2, "finished")
            self.assertEqual(db.get_collection_slot(2).status, "open")
            db.review_collection_receipt(2, 812345006, False)
            with self.assertRaisesRegex(ValueError, "без подтверждённых участников"):
                db.change_collection_status(2, "finished")
            self.assertEqual(db.get_collection_slot(2).status, "open")


    def test_second_collection_role_caps_and_applicant_withdrawal(self):
        with Database() as db:
            db.configure_collection_slot(2, status="draft")
            db.set_collection_two_limits(0, 1, 1)
            db.configure_collection_slot(2, status="open")
            with self.assertRaisesRegex(ValueError, "Места"):
                db.register_collection_two(812345007, "donat", 1)
            db.register_collection_two(812345007, "ruby", 1)
            with self.assertRaisesRegex(ValueError, "Места"):
                db.register_collection_two(812345008, "ruby", 1)
            db.cancel_collection_two_application(812345007)
            self.assertIsNone(db.get_collection_entry(2, 812345007))
            self.assertTrue(any(e.user_id == 812345007 and e.outcome == "withdrawn"
                                for e in db.get_collection_two_archive()))
            db.register_collection_two(812345008, "ruby", 1)
            db.submit_collection_receipt(2, 812345008, "pending")
            with self.assertRaises(ValueError):
                db.cancel_collection_two_application(812345008)
            db.review_collection_receipt(2, 812345008, True)
            with self.assertRaises(ValueError):
                db.cancel_collection_two_application(812345008)

    def test_withdrawal_of_second_collection_preserves_first_collection(self):
        with Database() as db:
            user = 812345007
            db.upsert_collection_entry(1, user, role="donat", tickets=1,
                                       total_price=100, receipt_status="not_submitted")
            db.submit_collection_receipt(1, user, "slot_one_payment")
            db.register_collection_two(user, "ruby", 3)
            self.assertTrue(db.cancel_collection_two_application(user))
            self.assertIsNone(db.get_collection_entry(2, user))
            first = db.get_collection_entry(1, user)
            self.assertIsNotNone(first)
            self.assertEqual(first.receipt_status, "pending")
            self.assertEqual(first.receipt_file_id, "slot_one_payment")
            self.assertTrue(any(
                x.user_id == user and x.role == "ruby" and x.outcome == "withdrawn"
                for x in db.get_collection_two_archive(200)
            ))

    def test_withdrawal_is_blocked_after_second_collection_closes(self):
        with Database() as db:
            user = 812345008
            db.register_collection_two(user, "donat", 1)
            db.change_collection_status(2, "closed")
            with self.assertRaisesRegex(ValueError, "закрыт"):
                db.cancel_collection_two_application(user)
            self.assertIsNotNone(db.get_collection_entry(2, user))

    def test_second_collection_guest_approval_respects_separate_limit(self):
        with Database() as db:
            db.configure_collection_slot(2, status="draft")
            db.set_collection_two_limits(15, 4, 1)
            db.configure_collection_slot(2, status="open")
            db.register_collection_two(812345007, "guest")
            db.register_collection_two(812345008, "guest")
            db.review_collection_guest(812345007, True)
            with self.assertRaisesRegex(ValueError, "Лимит гостей"):
                db.review_collection_guest(812345008, True)
            self.assertEqual(db.get_collection_summary(2)["guests"], 1)


    def test_capacity_limits_and_withdrawal(self):
        with Database() as db:
            db.set_collection_two_limits(1, 1, 1) if db.get_collection_slot(2).status != "open" else None
            limits = db.get_collection_two_limits()
            self.assertGreaterEqual(limits["donat"], 1)
            first = db.register_collection_two(812345007, "donat", 1)
            self.assertEqual(first.receipt_status, "not_submitted")
            self.assertTrue(db.cancel_collection_two_application(812345007))
            self.assertIsNone(db.get_collection_entry(2, 812345007))
            self.assertTrue(any(x.user_id == 812345007 and x.outcome == "withdrawn"
                                for x in db.get_collection_two_archive(200)))
            db.register_collection_two(812345007, "donat", 3)
            db.submit_collection_receipt(2, 812345007, "awaiting_check")
            with self.assertRaises(ValueError):
                db.cancel_collection_two_application(812345007)


if __name__ == "__main__":
    unittest.main()
