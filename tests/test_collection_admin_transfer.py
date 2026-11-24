"""Two independent SCM collection rosters and atomic cross-round transfers."""
import inspect
import asyncio
from types import SimpleNamespace
import json
import os
import tempfile
import unittest
from unittest.mock import patch, AsyncMock, MagicMock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base, ParticipantRole, CollectionEntryArchive
from keyboards import Keyboards
import handlers


class AdminCollectionTransferTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="scm-cross-round-")
        self.addCleanup(directory.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(directory.name, "db.sqlite3"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        p = patch("database.SessionLocal", sessions)
        p.start()
        self.addCleanup(p.stop)
        Database._settings_cache.clear()
        with Database() as db:
            for key, value in {
                "collection_open": "1", "collection_test_mode": "0",
                "max_donat": "4", "max_ruby": "4",
                "max_guest": "2", "max_tickets": "20",
                "min_tickets_override": "1", "min_ruby_override": "1",
                "price_per_ticket": "110",
            }.items():
                db.set_setting(key, value)
            db.configure_collection_slot(
                2, status="open", mode="auto", chat_id=-100222, topic_id=22,
                settings_json=json.dumps({
                    "max_donat": 4, "max_ruby": 4, "max_guest": 2,
                    "max_tickets": 20, "min_tickets": 1, "min_ruby": 200,
                    "ticket_price": 110, "ruby_price": 1, "party_count": 80,
                    "sponsor_payment_required": False,
                }),
            )

    def test_sponsor_move_first_to_second_requires_fresh_proof(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111001, "name": "First sponsor",
                "game_nickname": "S", "game_tag": "TAG",
                "role": ParticipantRole.RUBY, "ruby_amount": 200,
                "paid": True, "receipt_status": "approved",
                "receipt_file_id": "old-receipt",
            })
            moved = db.move_participant_between_collections(1, 111001)
            self.assertEqual((moved["from"], moved["to"], moved["amount"]), (1, 2, 200))
            first = db.get_participant(111001)
            second = db.get_collection_entry(2, 111001)
            self.assertEqual(first.role, ParticipantRole.PENDING)
            self.assertEqual(second.ruby_amount, 200)
            self.assertEqual(second.receipt_status, "not_submitted")
            self.assertIsNone(second.receipt_file_id)
            self.assertEqual(db.recent_transfer_origin(2, 111001), 1)
            archive = db.db.query(CollectionEntryArchive).filter_by(
                user_id=111001, outcome="transfer_1_to_2").one()
            self.assertEqual(archive.receipt_file_id, "old-receipt")
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["occupied"], 0)
            db.submit_collection_receipt(2, 111001, "new-receipt")
            db.review_collection_receipt(2, 111001, approve=True)
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["confirmed"], 1)
            self.assertIsNone(db.recent_transfer_origin(2, 111001))

    def test_dealer_move_second_to_first_claims_only_one_slot(self):
        with Database() as db:
            db.register_collection_two(111002, "donat", 3, display_name="Dealer")
            db.submit_collection_receipt(2, 111002, "second-proof")
            db.review_collection_receipt(2, 111002, approve=True)
            db.move_participant_between_collections(2, 111002)
            self.assertIsNone(db.get_collection_entry(2, 111002))
            pending = db.get_participant(111002)
            self.assertEqual(pending.pending_role, ParticipantRole.DONAT)
            self.assertEqual(pending.pending_tickets, 3)
            self.assertIsNone(pending.receipt_file_id)
            self.assertEqual(db.recent_transfer_origin(1, 111002), 2)
            failed, _ = db.approve_payment(111002)
            self.assertIsNone(failed, "Never approve a transfer without its NEW receipt")
            db.set_pending_payment(111002, ParticipantRole.DONAT, 3, 0, 330, "fresh-proof")
            approved, _ = db.approve_payment(111002)
            self.assertEqual(approved.tickets, 3)
            self.assertEqual(approved.role, ParticipantRole.DONAT)
            self.assertIsNone(db.recent_transfer_origin(1, 111002))

    def test_capacity_denial_keeps_source_and_payment(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111003, "name": "Original sponsor",
                "role": ParticipantRole.RUBY, "ruby_amount": 200,
                "receipt_status": "approved", "receipt_file_id": "paid",
            })
            db.update_collection_two_threshold("max_ruby", 0)
            with self.assertRaisesRegex(ValueError, "свободных мест"):
                db.move_participant_between_collections(1, 111003)
            self.assertEqual(db.get_participant(111003).role, ParticipantRole.RUBY)
            self.assertIsNone(db.get_collection_entry(2, 111003))
            self.assertFalse(db.db.query(CollectionEntryArchive)
                             .filter_by(user_id=111003).count())

    def test_confirmed_guest_moves_without_spending_ebals(self):
        with Database() as db:
            db.register_collection_two(111004, "guest", display_name="Guest")
            db.review_collection_guest(111004, True)
            result = db.move_participant_between_collections(2, 111004)
            self.assertEqual(result["role"], "guest")
            self.assertTrue(result["guest_approved"])
            self.assertEqual(db.get_participant(111004).role, ParticipantRole.GUEST)
            self.assertIsNone(db.get_collection_entry(2, 111004))

    def test_disabled_sponsor_role_cannot_be_bypassed_by_admin_move(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111005, "name": "Sponsor",
                "role": ParticipantRole.RUBY, "ruby_amount": 200,
                "receipt_status": "approved", "receipt_file_id": "old",
            })
            slot = db.get_collection_slot(2)
            settings = json.loads(slot.settings_json)
            settings["allow_ruby"] = False
            slot.settings_json = json.dumps(settings)
            db.db.commit()
            with self.assertRaisesRegex(ValueError, "Спонсоры отключены"):
                db.move_participant_between_collections(1, 111005)
            self.assertEqual(db.get_participant(111005).role, ParticipantRole.RUBY)
            self.assertIsNone(db.get_collection_entry(2, 111005))

    def test_disabled_guest_role_cannot_receive_moved_guest(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111006, "name": "Guest",
                "role": ParticipantRole.GUEST, "is_guest": True,
            })
            slot = db.get_collection_slot(2)
            settings = json.loads(slot.settings_json)
            settings["max_guest"] = 0
            slot.settings_json = json.dumps(settings)
            db.db.commit()
            with self.assertRaisesRegex(ValueError, "Гости отключены"):
                db.move_participant_between_collections(1, 111006)
            self.assertEqual(db.get_participant(111006).role, ParticipantRole.GUEST)
            self.assertIsNone(db.get_collection_entry(2, 111006))

    def test_announcements_open_explicit_collection_not_wrong_wizard(self):
        cmd = inspect.getsource(handlers.cmd_start)
        announce = inspect.getsource(handlers.publish_collection_two_from_wizard)
        self.assertIn('("scmjoin1", "scmjoin2")', cmd)
        self.assertIn('deep_link_arg == "join"', cmd)
        self.assertIn('await handle_join_button(message, state)', cmd)
        self.assertIn("start=scmjoin2", announce)
        self.assertNotIn("start=join", announce)
        first = inspect.getsource(handlers.admin_auto_mode_confirm)
        self.assertIn("start=scmjoin1", first)

    def test_primary_receipt_accepts_photo_and_document(self):
        source = inspect.getsource(handlers.process_receipt)
        self.assertIn("F.photo | F.document", source)
        self.assertIn("message.bot.send_document", source)
        self.assertIn("application/pdf", source)
        self.assertIn("message.document.file_size", source)

    def test_stale_roster_confirmation_is_rejected_and_consumed_once(self):
        selection = {111001, 111002}
        state = {
            "scm_transfer_selected": set(selection),
            "scm_transfer_preview": {
                "token": "1234567890abcdef", "slot": 1,
                "members": {111001: ("ruby", 200), 111002: ("donat", 3)},
            },
        }
        with self.assertRaisesRegex(ValueError, "устарело"):
            handlers.consume_collection_transfer_preview(state, 1, "1111111111111111")
        # Wrong token may not invalidate a legitimate confirmation.
        self.assertIn("scm_transfer_preview", state)
        state["scm_transfer_selected"] = {111001}
        with self.assertRaisesRegex(ValueError, "изменился"):
            handlers.consume_collection_transfer_preview(state, 1, "1234567890abcdef")
        self.assertIn("scm_transfer_preview", state)
        state["scm_transfer_selected"] = set(selection)
        members = handlers.consume_collection_transfer_preview(
            state, 1, "1234567890abcdef")
        self.assertEqual(members[111001], ("ruby", 200))
        self.assertNotIn("scm_transfer_preview", state)
        self.assertEqual(state["scm_transfer_selected"], set())
        with self.assertRaisesRegex(ValueError, "устарело"):
            handlers.consume_collection_transfer_preview(state, 1, "1234567890abcdef")

    def test_roster_change_cannot_transfer_wrong_role_or_quantity(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111101, "name": "Sponsor",
                "role": ParticipantRole.RUBY, "ruby_amount": 200,
                "receipt_status": "approved", "receipt_file_id": "old-proof",
            })
            with self.assertRaisesRegex(ValueError, "изменилось"):
                db.move_participant_between_collections(
                    1, 111101, expected_role="ruby", expected_amount=250)
            self.assertEqual(db.get_participant(111101).role, ParticipantRole.RUBY)
            self.assertIsNone(db.get_collection_entry(2, 111101))
            with self.assertRaisesRegex(ValueError, "изменилось"):
                db.move_participant_between_collections(
                    1, 111101, expected_role="donat", expected_amount=200)
            self.assertEqual(db.db.query(CollectionEntryArchive).filter_by(
                user_id=111101).count(), 0)

    def test_updated_transfer_confirm_callback_includes_one_time_token(self):
        cb = inspect.getsource(handlers.admin_collection_transfer_callback)
        self.assertIn("consume_collection_transfer_preview", cb)
        self.assertIn("expected_role=approved_members[user_id][0]", cb)
        screen = inspect.getsource(handlers.render_admin_collection_participants)
        self.assertIn("scm_transfer:preview:", screen)
        self.assertIn("def consume_collection_transfer_preview", inspect.getsource(
            handlers.consume_collection_transfer_preview))
        self.assertNotIn("scm_transfer:confirm:{slot}:{page}\")", cb)

    def test_transfer_out_clears_first_round_attendance_and_invite_flags(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111201, "name": "Paid sponsor",
                "role": ParticipantRole.RUBY, "ruby_amount": 200,
                "receipt_status": "approved", "receipt_file_id": "paid-proof",
            })
            participant = db.get_participant(111201)
            participant.invite_sent = True
            participant.meeting_confirmed = True
            db.db.commit()
            db.move_participant_between_collections(1, 111201)
            previous = db.get_participant(111201)
            self.assertFalse(previous.invite_sent)
            self.assertFalse(previous.meeting_confirmed)
            self.assertEqual(previous.role, ParticipantRole.PENDING)
            self.assertEqual(db.get_collection_entry(2, 111201).ruby_amount, 200)

    def test_transfer_into_first_round_does_not_inherit_old_attendance(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111202, "name": "Returning dealer",
                "role": ParticipantRole.PENDING,
            })
            old = db.get_participant(111202)
            old.invite_sent = True
            old.meeting_confirmed = True
            db.db.commit()
            db.register_collection_two(111202, "donat", 3, display_name="Returning dealer")
            db.submit_collection_receipt(2, 111202, "second-proof")
            db.review_collection_receipt(2, 111202, approve=True)
            db.move_participant_between_collections(2, 111202)
            current = db.get_participant(111202)
            self.assertFalse(current.invite_sent)
            self.assertFalse(current.meeting_confirmed)
            self.assertEqual(current.pending_role, ParticipantRole.DONAT)

    def test_primary_self_withdrawal_clears_old_attendance_flags(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111203, "name": "Cancelling sponsor",
                "role": ParticipantRole.RUBY, "ruby_amount": 200,
                "receipt_status": "approved", "receipt_file_id": "old-proof",
            })
            old = db.get_participant(111203)
            old.invite_sent = True
            old.meeting_confirmed = True
            db.db.commit()
            self.assertTrue(db.cancel_primary_unconfirmed_application(111203))
            current = db.get_participant(111203)
            self.assertEqual(current.role, ParticipantRole.PENDING)
            self.assertFalse(current.invite_sent)
            self.assertFalse(current.meeting_confirmed)
            self.assertEqual(db.db.query(CollectionEntryArchive).filter_by(
                user_id=111203, outcome="self_withdrawn").count(), 1)

    def test_primary_receipt_queue_requires_actual_uploaded_file(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111204, "name": "Seat reserved only",
                "role": ParticipantRole.PENDING,
                "pending_role": ParticipantRole.DONAT,
                "pending_tickets": 3, "receipt_status": "pending",
                "receipt_file_id": None,
            })
            db.add_participant({
                "user_id": 111205, "name": "Real submitted document",
                "role": ParticipantRole.PENDING,
                "pending_role": ParticipantRole.RUBY,
                "pending_ruby_amount": 200, "receipt_status": "pending",
                "receipt_file_id": "telegram-document-file-id",
            })
            ids = {p.user_id for p in db.get_pending_receipts()}
            self.assertNotIn(111204, ids)
            self.assertIn(111205, ids)
            # Hiding a nonexistent document must not free the held seat.
            reserved = db.get_participant(111204)
            self.assertEqual(reserved.pending_tickets, 3)
            self.assertEqual(reserved.receipt_status, "pending")

    def test_resend_primary_receipt_photo_uses_photo_method(self):
        bot = MagicMock()
        bot.send_photo = AsyncMock(return_value=SimpleNamespace(message_id=55))
        bot.send_document = AsyncMock()
        sent = asyncio.run(handlers.resend_primary_receipt_media(
            bot, 987654, "photo-file-id", "Receipt", 111205))
        self.assertEqual(sent.message_id, 55)
        bot.send_photo.assert_awaited_once()
        bot.send_document.assert_not_awaited()

    def test_resend_primary_receipt_pdf_falls_back_to_document(self):
        bot = MagicMock()
        bot.send_photo = AsyncMock(side_effect=RuntimeError("wrong file type"))
        bot.send_document = AsyncMock(return_value=SimpleNamespace(message_id=56))
        with patch.object(handlers, "TelegramBadRequest", RuntimeError):
            sent = asyncio.run(handlers.resend_primary_receipt_media(
                bot, 987654, "pdf-document-file-id", "Receipt", 111205))
        self.assertEqual(sent.message_id, 56)
        bot.send_photo.assert_awaited_once()
        bot.send_document.assert_awaited_once()
        self.assertEqual(bot.send_document.await_args.args[:2],
                         (987654, "pdf-document-file-id"))

    def test_primary_submitted_receipt_cannot_be_orphaned_by_move(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111206, "name": "Pending first-round sponsor",
                "role": ParticipantRole.PENDING,
                "pending_role": ParticipantRole.RUBY,
                "pending_ruby_amount": 200,
                "receipt_status": "pending",
                "receipt_file_id": "submitted-first-proof",
            })
            with self.assertRaisesRegex(ValueError, "чек сбора №1"):
                db.move_participant_between_collections(1, 111206)
            original = db.get_participant(111206)
            self.assertEqual(original.receipt_file_id, "submitted-first-proof")
            self.assertEqual(original.receipt_status, "pending")
            self.assertIsNone(db.get_collection_entry(2, 111206))
            self.assertEqual(db.db.query(CollectionEntryArchive).filter_by(
                user_id=111206).count(), 0)

    def test_second_submitted_receipt_cannot_be_orphaned_by_move(self):
        with Database() as db:
            db.register_collection_two(111207, "ruby", 200,
                                       display_name="Pending second-round sponsor")
            db.submit_collection_receipt(2, 111207, "submitted-second-proof")
            with self.assertRaisesRegex(ValueError, "чек сбора №2"):
                db.move_participant_between_collections(2, 111207)
            original = db.get_collection_entry(2, 111207)
            self.assertEqual(original.receipt_file_id, "submitted-second-proof")
            self.assertEqual(original.receipt_status, "pending")
            self.assertEqual(db.db.query(CollectionEntryArchive).filter_by(
                user_id=111207).count(), 0)
            self.assertIsNone(db.get_participant(111207))

    def test_receipt_free_primary_transfer_remains_allowed(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111208, "name": "Reserved without proof",
                "role": ParticipantRole.PENDING,
                "pending_role": ParticipantRole.RUBY,
                "pending_ruby_amount": 200,
                "receipt_status": "pending",
                "receipt_file_id": None,
            })
            result = db.move_participant_between_collections(1, 111208)
            self.assertEqual((result["from"], result["to"]), (1, 2))
            second = db.get_collection_entry(2, 111208)
            self.assertIsNotNone(second)
            self.assertEqual(second.receipt_status, "not_submitted")

    def test_repeated_moves_clear_old_transfer_origin(self):
        with Database() as db:
            db.register_collection_two(111209, "donat", 3,
                                       display_name="Player moving twice")
            db.move_participant_between_collections(2, 111209)
            self.assertEqual(db.recent_transfer_origin(1, 111209), 2)

            # Moving back before uploading a check must not leave the old
            # first-round transfer marker available for another signup.
            db.move_participant_between_collections(1, 111209)
            self.assertIsNone(db.recent_transfer_origin(1, 111209))
            self.assertEqual(db.recent_transfer_origin(2, 111209), 1)
            db.cancel_collection_two_application(111209, allow_confirmed=True)

            db.set_pending_payment(111209, ParticipantRole.DONAT,
                                   3, 0, 330, "unrelated-new-proof")
            self.assertIsNone(db.recent_transfer_origin(1, 111209))

    def test_remove_by_tag_search_is_exact_and_scoped_to_live_rosters(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111390, "name": "Guest",
                "game_nickname": "Guest", "game_tag": "AbC123",
                "role": ParticipantRole.GUEST, "is_guest": True,
            })
            db.add_participant({
                "user_id": 111391, "name": "Pending",
                "game_nickname": "Pending", "game_tag": "AbC124",
                "role": ParticipantRole.PENDING,
            })
            rows = handlers.find_collection_removal_tag(db, "#abc123")
            self.assertEqual([(slot, row["user_id"]) for slot, row in rows],
                             [(1, 111390)])
            self.assertEqual(handlers.find_collection_removal_tag(db, "abc"), [])
            self.assertEqual(handlers.find_collection_removal_tag(db, "abc124"), [])
        buttons = [b.text for row in Keyboards.admin_create_add_users_reply().keyboard for b in row]
        self.assertIn("🔎 Удалить по тегу", buttons)

    def test_admin_removes_unpaid_first_round_seat_with_archive(self):
        with Database() as db:
            db.add_participant({
                "user_id": 111310, "name": "Reserved dealer",
                "role": ParticipantRole.PENDING,
                "pending_role": ParticipantRole.DONAT,
                "pending_tickets": 5, "receipt_status": "pending",
                "receipt_file_id": None,
            })
            self.assertTrue(db.admin_remove_collection_participant(
                1, 111310, admin_id=999,
                expected_role="donat", expected_amount=5,
                expected_status="pending"))
            row = db.get_participant(111310)
            self.assertEqual(row.role, ParticipantRole.PENDING)
            self.assertIsNone(row.pending_role)
            self.assertEqual(row.pending_tickets, 0)
            archive = db.db.query(CollectionEntryArchive).filter_by(
                user_id=111310, outcome="admin_removed").one()
            self.assertEqual(archive.tickets, 5)
            self.assertFalse(db.is_user_blocked(111310))

    def test_admin_removes_unpaid_second_round_seat_with_archive(self):
        with Database() as db:
            db.register_collection_two(111311, "donat", 3,
                                       display_name="Pending dealer")
            self.assertEqual(db.get_collection_two_capacity()["donat"]["occupied"], 0)
            db.admin_remove_collection_participant(
                2, 111311, admin_id=999,
                expected_role="donat", expected_amount=3,
                expected_status="not_submitted")
            self.assertIsNone(db.get_collection_entry(2, 111311))
            self.assertEqual(db.get_collection_two_capacity()["donat"]["occupied"], 0)
            self.assertEqual(db.db.query(CollectionEntryArchive).filter_by(
                user_id=111311, outcome="admin_removed").count(), 1)

    def test_admin_block_second_round_blocks_real_telegram_account(self):
        with Database() as db:
            db.register_collection_two(111312, "ruby", 200,
                                       display_name="Repeated nonpayer")
            db.admin_remove_collection_participant(
                2, 111312, admin_id=999, block_user=True,
                expected_role="ruby", expected_amount=200,
                expected_status="not_submitted")
            self.assertIsNone(db.get_collection_entry(2, 111312))
            self.assertTrue(db.is_user_blocked(111312))
            self.assertTrue(db.is_user_blocked(-111312))
            self.assertEqual(db.db.query(CollectionEntryArchive).filter_by(
                user_id=111312, outcome="admin_blocked").count(), 1)

    def test_admin_action_rejects_stale_quantity_without_freeing_seat(self):
        with Database() as db:
            db.register_collection_two(111313, "donat", 4,
                                       display_name="Changed quantity")
            with self.assertRaisesRegex(ValueError, "изменилась"):
                db.admin_remove_collection_participant(
                    2, 111313, admin_id=999,
                    expected_role="donat", expected_amount=3,
                    expected_status="not_submitted")
            self.assertIsNotNone(db.get_collection_entry(2, 111313))
            self.assertEqual(db.db.query(CollectionEntryArchive).filter_by(
                user_id=111313).count(), 0)

    def test_separate_second_round_announcement_and_time(self):
        with Database() as db:
            db.set_setting("party_announce_text", "Day announcement")
            db.set_setting("party_time", "15:00")
            db.set_collection_two_announcement("Evening announcement", "21:00")
            self.assertEqual(db.get_collection_two_time(), "21:00")
            self.assertEqual(db.get_collection_two_announcement(), "Evening announcement")
            self.assertEqual(db.get_setting("party_announce_text"), "Day announcement")
            self.assertEqual(db.get_setting("party_time"), "15:00")
            with self.assertRaisesRegex(ValueError, "ЧЧ:ММ"):
                db.set_collection_two_announcement("Bad time", "29:00")
            self.assertEqual(db.get_collection_two_time(), "21:00")

    def test_double_confirm_of_admin_seat_release_is_rejected(self):
        data = {
            "scm_transfer_selected": {111311},
            "scm_manage_preview": {
                "token": "1234567890abcdef", "slot": 2, "action": "remove",
                "members": {111311: ("donat", 3, "not_submitted")},
            },
        }
        self.assertEqual(
            handlers.consume_collection_manage_preview(
                data, 2, "remove", "1234567890abcdef"),
            {111311: ("donat", 3, "not_submitted")})
        with self.assertRaisesRegex(ValueError, "устарело"):
            handlers.consume_collection_manage_preview(
                data, 2, "remove", "1234567890abcdef")

    def test_second_round_admin_keyboard_and_announcement_picker(self):
        manage = [b.text for row in Keyboards.admin_manage_scm_reply().keyboard
                  for b in row]
        self.assertIn("✏️ Изменить собирателя", manage)
        self.assertNotIn("🔵 Управление сбором №2", manage)
        picker = [b.text for row in handlers.scm_announce_picker_keyboard().keyboard
                  for b in row]
        self.assertEqual(picker, [*handlers.ADMIN_SLOT_LABELS["announce"], "🔙 Назад"])

    def test_menu_has_one_roster_and_no_duplicate_receipts(self):
        texts = [button.text for row in Keyboards.admin_manage_users_reply().keyboard
                 for button in row]
        self.assertNotIn("👥 Участники сборов №1/№2", texts)
        self.assertNotIn("admin_collection_participants_entry", vars(handlers))
        scm_buttons = [button.text for row in Keyboards.admin_manage_scm_reply().keyboard
                       for button in row]
        self.assertIn("🔎 Занятые места и чеки", scm_buttons)
        self.assertIn("👥 УПРАВЛЕНИЕ УЧАСТНИКАМИ И ГОСТЯМИ",
                      handlers.build_manage_users_menu_text().replace("*", ""))
        self.assertNotIn("👥 Участники сборов №1/№2 —",
                         handlers.build_manage_users_menu_text().replace("*", ""))
        self.assertNotIn("🔎 Заявки, занимающие места", texts)
        self.assertNotIn("🧾 Неподтверждённые чеки", texts)
        profile_source = inspect.getsource(handlers.build_profile_view)
        self.assertLess(profile_source.index('text += f"🪙 *Ебалы:*'),
                        profile_source.index('"☀️ *СБОР №1*'))
        self.assertIn('🟢 Открыт · не участвует', profile_source)
        self.assertIn('second_status = "🧾 Чек на проверке"', profile_source)


if __name__ == "__main__":
    unittest.main()
