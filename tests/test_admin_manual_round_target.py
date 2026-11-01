"""Admin adds an already paid player only to the explicitly selected open SCM round.

All tests run in a disposable local SQLite database; production data is untouched.
"""
import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import handlers
from database import Database
from models import Base, ParticipantRole


class InMemoryState:
    def __init__(self):
        self.data = {}
    async def clear(self):
        self.data = {}
    async def update_data(self, **values):
        self.data.update(values)
    async def get_data(self):
        return self.data.copy()


class AdminRoundTargetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="scm-admin-target-")
        self.addCleanup(self.tmp.cleanup)
        engine = create_engine(
            "sqlite:///" + os.path.join(self.tmp.name, "test.sqlite"),
            connect_args={"timeout": 15, "check_same_thread": False},
        )
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        p = patch("database.SessionLocal", self.sessions)
        p.start()
        self.addCleanup(p.stop)
        Database._settings_cache.clear()
        self.addCleanup(Database._settings_cache.clear)
        with Database() as db:
            db.set_setting("collection_open", "0")
            db.set_setting("collection_1_collector_round_token", "DAY-A")
            db.set_setting("max_donat", "2")
            db.set_setting("max_ruby", "2")
            db.set_setting("max_tickets", "12")
            db.set_setting("price_per_ticket", "70")
            db.configure_collection_slot(
                2, status="open", mode="manual",
                settings_json=json.dumps({
                    "collector_round_token": "NIGHT-B",
                    "collector_nick": "Host", "collector_tag": "HostTag",
                    "max_donat": 2, "max_ruby": 2, "max_tickets": 10,
                    "min_tickets": 1, "min_ruby": 1,
                    "max_guest": 0, "guest_admission_mode": "none",
                    "ticket_price": 100, "ruby_price": 20,
                }),
            )

    def _create(self, uid, nickname):
        return {
            "user_id": uid, "name": nickname,
            "game_nickname": nickname, "game_tag": f"T-{uid}",
            "external_member": True,
        }

    def test_no_id_manually_paid_player_uses_second_only(self):
        synthetic = -12
        with Database() as db:
            row = db.admin_place_participant_in_round(
                2, synthetic, ParticipantRole.DONAT, 2,
                new_profile={
                    "user_id": synthetic, "name": "Без регистрации",
                    "game_nickname": "Player12", "game_tag": "TAG12",
                    "external_member": True,
                },
                expected_round_token="NIGHT-B",
            )
            self.assertEqual(row.user_id, synthetic)
            self.assertEqual(row.tickets, 2)
            self.assertEqual(db.get_participant(synthetic).role, ParticipantRole.PENDING)
            self.assertEqual(db.get_collection_two_capacity()["tickets"]["confirmed"], 2)
            self.assertEqual(db.get_current_collection_roster(1), [])

    def test_create_dealer_while_first_closed_goes_only_to_second(self):
        uid = 812341
        with Database() as db:
            entry = db.admin_place_participant_in_round(
                2, uid, ParticipantRole.DONAT, 4,
                new_profile=self._create(uid, "Dealer"),
                expected_round_token="NIGHT-B",
            )
            self.assertEqual(entry.collection_id, db.get_collection_slot(2).id)
            self.assertEqual(entry.receipt_status, "approved")
            self.assertEqual(entry.tickets, 4)
            self.assertEqual(entry.total_price, 400)
            self.assertIsNotNone(entry.approved_at)
            person = db.get_participant(uid)
            self.assertEqual(person.role, ParticipantRole.PENDING)
            self.assertEqual(int(person.tickets or 0), 0)
            self.assertEqual(db.get_collection_two_capacity()["tickets"]["registered"], 4)
            self.assertEqual(db.get_collection_two_capacity()["donat"]["confirmed"], 1)
            self.assertEqual(db.get_current_collection_roster(1), [])
        with Database() as db:
            self.assertEqual(db.get_collection_entry(2, uid).game_tag, f"T-{uid}")
            self.assertEqual(db.get_participant(uid).role, ParticipantRole.PENDING)

    def test_promote_existing_pending_to_open_second_without_overwriting_primary(self):
        uid = 812342
        with Database() as db:
            db.add_participant({
                **self._create(uid, "Saved"), "role": ParticipantRole.PENDING,
            })
            entry = db.admin_place_participant_in_round(
                2, uid, ParticipantRole.RUBY, 200, expected_round_token="NIGHT-B")
            self.assertEqual(entry.receipt_status, "approved")
            self.assertEqual(entry.ruby_amount, 200)
            self.assertEqual(db.get_participant(uid).role, ParticipantRole.PENDING)
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["occupied"], 1)

    def test_cannot_add_into_closed_collection_or_stale_round(self):
        uid = 812343
        with Database() as db:
            with self.assertRaisesRegex(ValueError, "закрыт"):
                db.admin_place_participant_in_round(
                    1, uid, ParticipantRole.DONAT, 1,
                    new_profile=self._create(uid, "Closed"),
                    expected_round_token="DAY-A")
            with self.assertRaisesRegex(ValueError, "сменился"):
                db.admin_place_participant_in_round(
                    2, uid, ParticipantRole.DONAT, 1,
                    new_profile=self._create(uid, "Old"),
                    expected_round_token="OLD-NIGHT")
            self.assertIsNone(db.get_participant(uid))
            self.assertIsNone(db.get_collection_entry(2, uid))

    def test_second_closed_does_not_fall_back_to_first(self):
        with Database() as db:
            db.set_setting("collection_open", "1")
            db.configure_collection_slot(2, status="closed")
            with self.assertRaisesRegex(ValueError, "№2 закрыт"):
                db.admin_place_participant_in_round(
                    2, 812345, ParticipantRole.DONAT, 1,
                    new_profile=self._create(812345, "Wrong"),
                    expected_round_token="NIGHT-B")
            self.assertIsNone(db.get_participant(812345))

    def test_selected_first_stays_first_when_both_open(self):
        with Database() as db:
            db.set_setting("collection_open", "1")
            p = db.admin_place_participant_in_round(
                1, 812346, ParticipantRole.DONAT, 3,
                new_profile=self._create(812346, "First"),
                expected_round_token="DAY-A")
            self.assertEqual(p.role, ParticipantRole.DONAT)
            self.assertEqual(p.tickets, 3)
            self.assertIsNone(db.get_collection_entry(2, 812346))

    def test_capacity_and_duplicate_guards_leave_no_partial_profile(self):
        with Database() as db:
            db.admin_place_participant_in_round(
                2, 812347, ParticipantRole.DONAT, 10,
                new_profile=self._create(812347, "Full"),
                expected_round_token="NIGHT-B")
            with self.assertRaisesRegex(ValueError, "Билетов"):
                db.admin_place_participant_in_round(
                    2, 812348, ParticipantRole.DONAT, 1,
                    new_profile=self._create(812348, "Over"),
                    expected_round_token="NIGHT-B")
            self.assertIsNone(db.get_participant(812348))
            self.assertIsNone(db.get_collection_entry(2, 812348))
            with self.assertRaisesRegex(ValueError, "уже записан"):
                db.admin_place_participant_in_round(
                    2, 812347, ParticipantRole.RUBY, 1,
                    expected_round_token="NIGHT-B")
            self.assertEqual(db.get_collection_entry(2, 812347).tickets, 10)

    def test_primary_existing_pending_uses_capacity_protection(self):
        with Database() as db:
            db.set_setting("collection_open", "1")
            uid = 812349
            db.add_participant({
                **self._create(uid, "Registered"), "role": ParticipantRole.PENDING,
            })
            person = db.admin_place_participant_in_round(
                1, uid, ParticipantRole.DONAT, 2,
                expected_round_token="DAY-A")
            self.assertEqual(person.role, ParticipantRole.DONAT)
            self.assertEqual(person.receipt_status, "approved")
            with self.assertRaisesRegex(ValueError, "уже есть роль"):
                db.admin_place_participant_in_round(
                    1, uid, ParticipantRole.DONAT, 2, expected_round_token="DAY-A")

    def test_ui_requires_explicit_open_round_selection(self):
        async def scenario():
            callback = SimpleNamespace(
                from_user=SimpleNamespace(id=98765),
                answer=AsyncMock(),
                data="admin_add_collection_user_start",
                message=SimpleNamespace(),
            )
            state = InMemoryState()
            with (
                patch.object(handlers, "is_admin", return_value=True),
                patch.object(handlers, "send_callback_with_background",
                             new_callable=AsyncMock) as screen,
            ):
                await handlers.admin_add_collection_user_start(callback, state)
                keyboard = screen.await_args.kwargs["reply_markup"]
                labels = [btn.text for row in keyboard.inline_keyboard for btn in row]
                self.assertIn("🌙 Сбор №2 — открыт", labels)
                self.assertFalse(any("Сбор №1" in label for label in labels))
                self.assertEqual(state.data, {})
                callback.data = "admin_addcol_slot_2"
                await handlers.admin_add_collection_pick_slot(callback, state)
                self.assertEqual(state.data["ext_slot"], 2)
                self.assertEqual(state.data["ext_round_token"], "NIGHT-B")
                callback.data = "admin_addcol_slot_1"
                await handlers.admin_add_collection_pick_slot(callback, state)
                self.assertEqual(state.data["ext_slot"], 2)  # closed slot rejected
        asyncio.run(scenario())


    def test_new_user_confirm_callback_commits_only_to_selected_second_round(self):
        async def run():
            callback = SimpleNamespace(
                from_user=SimpleNamespace(id=98765),
                answer=AsyncMock(), message=SimpleNamespace(), bot=SimpleNamespace(),
            )
            state = InMemoryState()
            await state.update_data(
                ext_mode="collection", ext_slot=2, ext_round_token="NIGHT-B",
                ext_user_id=812350, ext_name="Manually paid", ext_username=None,
                ext_nickname="Manually paid", ext_tag="TAG-812350",
                ext_role="donat", ext_role_label="💰 Донатер", ext_amount=3,
                ext_claim_synthetic_id=None,
            )
            with (
                patch.object(handlers, "is_admin", return_value=True),
                patch.object(handlers, "safe_edit_text", new_callable=AsyncMock) as edit,
                patch.object(handlers, "update_collection_two_slots_message",
                             new_callable=AsyncMock) as second_board,
                patch.object(handlers, "update_party_slots_message",
                             new_callable=AsyncMock) as first_board,
                patch.object(handlers, "maybe_trigger_auto_randomizer",
                             new_callable=AsyncMock),
            ):
                await handlers.admin_create_user_confirm(callback, state)
                second_board.assert_awaited_once()
                first_board.assert_not_awaited()
                self.assertIn("сбор №2", edit.await_args.args[1].lower())
                self.assertEqual(state.data, {})
        asyncio.run(run())
        with Database() as db:
            row = db.get_collection_entry(2, 812350)
            self.assertIsNotNone(row)
            self.assertEqual(row.tickets, 3)
            self.assertEqual(row.total_price, 300)
            self.assertEqual(db.get_participant(812350).role, ParticipantRole.PENDING)

    def test_existing_pending_admin_amount_handler_never_changes_closed_primary(self):
        with Database() as db:
            db.add_participant({
                **self._create(812351, "Existing"), "role": ParticipantRole.PENDING,
            })
        async def run():
            state = InMemoryState()
            await state.update_data(
                ext_mode="collection", ext_slot=2, ext_round_token="NIGHT-B",
                premcur_target_id=812351, premcur_target_name="Existing",
                premcur_role="donat",
            )
            bot = SimpleNamespace(send_message=AsyncMock())
            msg = SimpleNamespace(
                from_user=SimpleNamespace(id=98765),
                text="2", answer=AsyncMock(), bot=bot,
            )
            with (
                patch.object(handlers, "is_admin", return_value=True),
                patch.object(handlers, "update_collection_two_slots_message",
                             new_callable=AsyncMock) as second_board,
                patch.object(handlers, "update_party_slots_message",
                             new_callable=AsyncMock) as first_board,
                patch.object(handlers, "show_admin_panel", new_callable=AsyncMock),
            ):
                await handlers.process_addcol_amount(msg, state)
                first_board.assert_not_awaited()
                second_board.assert_awaited_once()
                self.assertIn("сбор №2", msg.answer.await_args.args[0].lower())
                self.assertEqual(state.data, {})
        asyncio.run(run())
        with Database() as db:
            self.assertEqual(db.get_participant(812351).role, ParticipantRole.PENDING)
            self.assertEqual(db.get_collection_entry(2, 812351).tickets, 2)
            self.assertEqual(db.get_collection_entry(2, 812351).receipt_status, "approved")


if __name__ == "__main__":
    unittest.main()
