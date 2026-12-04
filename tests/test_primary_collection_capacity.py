"""Atomic capacity and closing regressions for legacy SCM Party collection #1."""
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base, Participant, ParticipantRole


class PrimaryCollectionCapacityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="scm-primary-cap-")
        self.addCleanup(self.temp.cleanup)
        self.path = os.path.join(self.temp.name, "party.sqlite3")
        self.engine = create_engine(
            "sqlite:///" + self.path,
            connect_args={"timeout": 30, "check_same_thread": False},
        )
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.patch = patch("database.SessionLocal", self.sessions)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        Database._settings_cache.clear()
        with Database() as db:
            db.set_setting("collection_open", "1")
            db.set_setting("max_donat", "3")
            db.set_setting("max_ruby", "2")
            db.set_setting("max_guest", "1")
            db.set_setting("max_tickets", "3")
            db.set_setting("plus_points_chat_id", "-10088")

    @staticmethod
    def new_participant(db, user_id, **kw):
        return db.add_participant({
            "user_id": user_id, "name": "Test user",
            "game_nickname": str(user_id), "game_tag": str(user_id),
            "role": kw.pop("role", ParticipantRole.PENDING),
            **kw,
        })

    def test_live_capacity_settings_use_one_query_and_ignore_stale_objects(self):
        from sqlalchemy import event
        from models import Settings
        with Database() as db:
            cached = db.db.query(Settings).filter_by(key="max_donat").one()
            self.assertEqual(cached.value, "3")
            db.db.commit()
            with Database() as writer:
                writer.db.query(Settings).filter_by(key="max_donat").update({"value": "5"})
                writer.db.query(Settings).filter_by(key="max_tickets").update({"value": ""})
                writer.db.commit()
            reads=[]
            def count(conn,cursor,statement,parameters,context,executemany):
                if statement.lstrip().upper().startswith("SELECT"):
                    reads.append(statement)
            event.listen(self.engine,"before_cursor_execute",count)
            try:
                limits=db._primary_capacity_limits()
            finally:
                event.remove(self.engine,"before_cursor_execute",count)
            self.assertEqual(len(reads),1)
            self.assertEqual(limits["donat"],5)
            self.assertEqual(limits["tickets"],5)
            self.assertEqual(limits["ruby"],2)

    def test_capacity_projection_excludes_unsubmitted_profiles_and_retains_topups(self):
        from collection_announcements import _day_capacity
        with Database() as db:
            self.new_participant(db, 10101)
            self.new_participant(db, 10102, pending_role=ParticipantRole.DONAT,
                                 pending_tickets=3, receipt_status="pending", receipt_file_id=None)
            self.new_participant(db, 10103, pending_role=ParticipantRole.RUBY,
                                 pending_ruby_amount=200, receipt_status="pending", receipt_file_id=" \t ")
            self.new_participant(db, 10104, role=ParticipantRole.DONAT, tickets=1,
                                 pending_role=ParticipantRole.DONAT, pending_tickets=1,
                                 receipt_status="pending", receipt_file_id="topup-proof")
            self.new_participant(db, 10105, pending_role=ParticipantRole.DONAT,
                                 pending_tickets=1, receipt_status="pending", receipt_file_id="new-proof")
            rows=db._primary_capacity_rows()
            self.assertEqual({row.user_id for row in rows}, {10103, 10104, 10105})
            capacity=_day_capacity(db)
            self.assertEqual(capacity["dealer_confirmed"], 1)
            self.assertEqual(capacity["dealer_pending"], 1)
            self.assertEqual(capacity["sponsor_pending"], 0)
            self.assertEqual(capacity["ticket_free"], 1)
            with self.assertRaises(ValueError):
                db._check_primary_role_capacity(db.get_participant(10101), ParticipantRole.DONAT, 1)

    def test_no_receipt_never_reserves_first_collection_seat(self):
        with Database() as db:
            self.new_participant(db, 10001)
            self.new_participant(db, 10002)
            for file_id in ("", "   ", None):
                with self.subTest(file_id=file_id):
                    with self.assertRaises(ValueError):
                        db.set_pending_payment(10001, ParticipantRole.RUBY,
                                               0, 3, 0, file_id)
            applicant = db.get_participant(10001)
            self.assertNotEqual(applicant.receipt_status, "pending")
            self.assertIsNone(applicant.receipt_file_id)
            db.set_setting("max_ruby", "1")
            db.set_pending_payment(10002, ParticipantRole.RUBY, 0, 2, 0,
                                   "actual-proof")
            self.assertEqual(db.get_participant(10002).receipt_status, "pending")

    def test_legacy_pending_without_photo_does_not_block_real_dealer(self):
        from collection_announcements import _day_capacity
        with Database() as db:
            db.set_setting("max_donat", "1")
            db.set_setting("max_tickets", "3")
            self.new_participant(
                db, 10011, pending_role=ParticipantRole.DONAT,
                pending_tickets=3, receipt_status="pending",
                receipt_file_id=None,
            )
            self.new_participant(db, 10012)
            before = _day_capacity(db)
            self.assertEqual(before["dealer_free"], 1)
            self.assertEqual(before["ticket_free"], 3)
            db.set_pending_payment(10012, ParticipantRole.DONAT, 3, 0, 30,
                                   "uploaded-ticket-proof")
            after = _day_capacity(db)
            self.assertEqual(after["dealer_free"], 0)
            self.assertEqual(after["ticket_free"], 0)

    def test_uploaded_receipt_cannot_be_replaced_using_stale_buttons(self):
        with Database() as db:
            self.new_participant(db, 10021)
            db.set_pending_payment(10021, ParticipantRole.RUBY, 0, 10, 0,
                                   "first-proof")
            with self.assertRaisesRegex(ValueError, "уже отправлен"):
                db.set_pending_payment(10021, ParticipantRole.DONAT, 1, 0, 10,
                                       "replacement-proof")
            participant = db.get_participant(10021)
            self.assertEqual(participant.pending_role, ParticipantRole.RUBY)
            self.assertEqual(participant.receipt_file_id, "first-proof")
            db.reject_payment(10021)
            db.set_pending_payment(10021, ParticipantRole.DONAT, 1, 0, 10,
                                   "new-proof-after-rejection")
            self.assertEqual(db.get_participant(10021).pending_role,
                             ParticipantRole.DONAT)

    def test_old_whitespace_proof_cannot_be_approved_or_reserve_seat(self):
        from collection_announcements import _day_capacity
        with Database() as db:
            self.new_participant(
                db, 10031, pending_role=ParticipantRole.RUBY,
                pending_ruby_amount=10, receipt_status="pending",
                receipt_file_id="   ",
            )
            self.assertNotIn(10031, [p.user_id for p in db.get_pending_receipts()])
            self.assertEqual(_day_capacity(db)["sponsor_free"], 2)
            approved, explanation = db.approve_payment(10031)
            self.assertIsNone(approved)
            self.assertIn("Чек не загружен", explanation)
            self.assertIsNone(db.reject_payment(10031))
            self.assertEqual(db.get_participant(10031).role, ParticipantRole.PENDING)

    def test_reservations_exhaust_ticket_pool_and_rejected_checks_free_it(self):
        with Database() as db:
            self.new_participant(db, 1001)
            self.new_participant(db, 1002)
            self.new_participant(db, 1003)
            db.set_pending_payment(1001, ParticipantRole.DONAT, 2, 0, 20, "one")
            with self.assertRaisesRegex(ValueError, "билеты|Билеты"):
                db.set_pending_payment(1002, ParticipantRole.DONAT, 2, 0, 20, "two")
            db.set_pending_payment(1003, ParticipantRole.DONAT, 1, 0, 10, "three")
            rejected = db.reject_payment(1001)
            self.assertEqual(rejected.receipt_status, "rejected")
            db.set_pending_payment(1002, ParticipantRole.DONAT, 2, 0, 20, "different")
            self.assertEqual(db.get_participant(1002).receipt_status, "pending")

    def test_sponsor_limit_counts_pending_checks_not_only_approved(self):
        with Database() as db:
            for user_id in (1101, 1102, 1103):
                self.new_participant(db, user_id)
            for user_id in (1101, 1102):
                db.set_pending_payment(user_id, ParticipantRole.RUBY, 0, 10, 0, str(user_id))
            with self.assertRaisesRegex(ValueError, "Места"):
                db.set_pending_payment(1103, ParticipantRole.RUBY, 0, 10, 0, "late")

    def test_concurrent_claims_do_not_exceed_available_tickets(self):
        users = list(range(1201, 1221))
        with Database() as db:
            for user_id in users:
                self.new_participant(db, user_id)
        barrier = threading.Barrier(len(users))
        def signup(uid):
            barrier.wait(timeout=20)
            with Database() as db:
                try:
                    db.set_pending_payment(uid, ParticipantRole.DONAT, 1, 0, 10, f"proof-{uid}")
                    return True
                except ValueError:
                    return False
        with ThreadPoolExecutor(max_workers=len(users)) as pool:
            result = list(pool.map(signup, users))
        self.assertEqual(sum(result), 3)
        with Database() as db:
            self.assertEqual(db.db.query(Participant).filter_by(
                receipt_status="pending", pending_role=ParticipantRole.DONAT).count(), 3)

    def test_concurrent_admin_approvals_refuse_overbooking_old_receipts(self):
        # Simulates already-existing pending receipts from an older deployment.
        with Database() as db:
            db.set_setting("max_donat", "1")
            db.set_setting("max_tickets", "1")
            for uid in (1301, 1302):
                self.new_participant(
                    db, uid, pending_role=ParticipantRole.DONAT,
                    pending_tickets=1, pending_total_price=10,
                    receipt_status="pending", receipt_file_id=f"file-{uid}")
        barrier = threading.Barrier(2)
        def approve(uid):
            barrier.wait(timeout=10)
            with Database() as db:
                person, why = db.approve_payment(uid)
                return bool(person), why
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(approve, (1301, 1302)))
        self.assertEqual(sum(success for success, _ in results), 1, results)
        with Database() as db:
            dealers = db.get_participants_by_role(ParticipantRole.DONAT)
            self.assertEqual(len(dealers), 1)
            self.assertEqual(sum(p.tickets for p in dealers), 1)

    def test_close_denies_stale_cached_open_and_approval(self):
        with Database() as db:
            self.new_participant(db, 1401)
            db.set_pending_payment(1401, ParticipantRole.DONAT, 1, 0, 10, "pending")
            db.set_setting("collection_open", "0")
            # Simulate a different worker retaining the old value for 30 seconds.
            Database._settings_cache["collection_open"] = ("1", __import__("time").monotonic())
            with self.assertRaisesRegex(ValueError, "закрыт"):
                db.set_pending_payment(1401, ParticipantRole.DONAT, 1, 0, 10, "late")
            person, why = db.approve_payment(1401)
            self.assertIsNone(person)
            self.assertIn("закрыт", why)

    def test_manual_addition_cannot_override_full_slots_or_closed_collection(self):
        with Database() as db:
            db.set_setting("max_donat", "1")
            db.set_setting("max_tickets", "2")
            db.register_primary_manual_participant(
                {"user_id": 1501, "name": "Admin dealer", "role": ParticipantRole.DONAT,
                 "tickets": 2, "total_price": 20})
            with self.assertRaisesRegex(ValueError, "Места|билеты"):
                db.register_primary_manual_participant(
                    {"user_id": 1502, "name": "Extra", "role": ParticipantRole.DONAT,
                     "tickets": 1, "total_price": 10})
            db.set_setting("collection_open", "0")
            with self.assertRaisesRegex(ValueError, "закрыт"):
                db.register_primary_manual_participant(
                    {"user_id": 1503, "name": "Extra guest", "role": ParticipantRole.GUEST})
            self.assertIsNone(db.get_participant(1502))
            self.assertIsNone(db.get_participant(1503))

    def test_pending_profiles_not_counted_as_final_attendees(self):
        import handlers
        with Database() as db:
            self.new_participant(db, 1601)
            self.new_participant(db, 1602, role=ParticipantRole.DONAT,
                                 tickets=1, receipt_status="approved")
        with patch.object(handlers, "get_party_date", return_value="26.10.2026"):
            summary = handlers.generate_final_participants_list()
        self.assertIn("Всего участников: 1", summary)
        self.assertNotIn("1601", summary)
        self.assertIn("1602", summary)


    def test_test_mode_assignment_is_atomic_and_respects_ticket_cap(self):
        with Database() as db:
            db.set_setting("collection_test_mode", "1")
            db.set_setting("max_tickets", "2")
            for uid in (1701, 1702, 1703):
                self.new_participant(db, uid)
        barrier = threading.Barrier(3)
        def assign(uid):
            barrier.wait(timeout=10)
            with Database() as db:
                try:
                    db.confirm_primary_test_role(uid, ParticipantRole.DONAT, 1, 10)
                    return True
                except ValueError:
                    return False
        with ThreadPoolExecutor(max_workers=3) as pool:
            values = list(pool.map(assign, (1701, 1702, 1703)))
        self.assertEqual(sum(values), 2)
        with Database() as db:
            self.assertEqual(len(db.get_participants_by_role(ParticipantRole.DONAT)), 2)
            self.assertEqual(sum(p.tickets for p in db.get_participants_by_role(ParticipantRole.DONAT)), 2)

    def test_guest_points_and_last_seat_are_claimed_once(self):
        from models import PlusPoint
        with Database() as db:
            for uid in (1801, 1802):
                self.new_participant(db, uid)
                db.db.add(PlusPoint(chat_id=-10088, giver_id=uid, receiver_id=uid,
                                    amount=200, reason="test_reputation"))
            db.db.commit()
        barrier = threading.Barrier(2)
        def redeem(uid):
            barrier.wait(timeout=10)
            with Database() as db:
                try:
                    return (uid, db.redeem_primary_guest_slot(uid, uid, -10088, 100, 1))
                except ValueError:
                    return (uid, None)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(redeem, (1801, 1802)))
        winners = [uid for uid, remaining in results if remaining is not None]
        self.assertEqual(len(winners), 1, results)
        with Database() as db:
            guests = db.get_participants_by_role(ParticipantRole.GUEST)
            self.assertEqual([p.user_id for p in guests], winners)
            for uid in (1801, 1802):
                balance = db.get_user_plus_total(-10088, uid)
                self.assertEqual(balance, 100 if uid in winners else 200)

    def test_competing_guest_randomizers_cannot_exceed_one_seat(self):
        with Database() as db:
            for uid in (1901, 1902, 1903, 1904):
                self.new_participant(db, uid)
        barrier = threading.Barrier(4)
        def allocate(uid):
            barrier.wait(timeout=10)
            with Database() as db:
                try:
                    db.assign_primary_guest(uid)
                    return True
                except ValueError:
                    return False
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcome = list(pool.map(allocate, (1901, 1902, 1903, 1904)))
        self.assertEqual(sum(outcome), 1, outcome)
        with Database() as db:
            self.assertEqual(len(db.get_participants_by_role(ParticipantRole.GUEST)), 1)

    def test_guest_assignment_checks_capacity_after_a_previous_read(self):
        with Database() as db:
            self.new_participant(db, 1951)
            self.assertIsNotNone(db.get_participant(1951))
            self.assertEqual(db.get_participants_by_role(ParticipantRole.GUEST), [])
            guest = db.assign_primary_guest(1951)
            self.assertEqual(guest.role, ParticipantRole.GUEST)
            with self.assertRaises(ValueError):
                db.assign_primary_guest(1951)

    def test_no_id_topup_respects_available_ticket_pool(self):
        with Database() as db:
            self.new_participant(db, 1991, role=ParticipantRole.DONAT, tickets=2)
            self.new_participant(db, 1992, role=ParticipantRole.PENDING)
            with self.assertRaisesRegex(ValueError, "Лимит билетов"):
                db.add_primary_no_id_quantity(1991, 2)
            updated = db.add_primary_no_id_quantity(1991, 1)
            self.assertEqual(updated.tickets, 3)
            self.assertEqual(len(db.get_participants_by_role(ParticipantRole.DONAT)), 1)
            db.set_setting("collection_open", "0")
            with self.assertRaisesRegex(ValueError, "закрыт"):
                db.add_primary_no_id_quantity(1991, 1)


if __name__ == "__main__":
    unittest.main()
