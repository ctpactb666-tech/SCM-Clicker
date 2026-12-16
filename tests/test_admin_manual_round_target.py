"""Admin adds an already paid player only to the explicitly selected open SCM round.

All tests run in a disposable local SQLite database; production data is untouched.
"""
import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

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
    async def set_state(self, value):
        self.active_state = value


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

    def _existing_no_id(self, uid=-12):
        with Database() as db:
            db.add_participant({
                "user_id": uid, "name": "Без регистрации",
                "game_nickname": "Юльчик gold", "game_tag": "bzgfr",
                "external_member": True, "role": ParticipantRole.PENDING,
            })

    def test_existing_no_id_can_be_added_to_either_round_without_new_identity(self):
        self._existing_no_id()
        with Database() as db:
            db.set_setting("collection_open", "1")
            db.admin_place_participant_in_round(1, -12, ParticipantRole.RUBY, 3,
                                               expected_round_token="DAY-A")
            db.admin_place_participant_in_round(2, -12, ParticipantRole.RUBY, 5,
                                               expected_round_token="NIGHT-B")
            self.assertEqual(db.get_participant(-12).ruby_amount, 3)
            self.assertEqual(db.get_collection_entry(2, -12).ruby_amount, 5)
            with self.assertRaises(ValueError):
                db.admin_place_participant_in_round(2, -12, ParticipantRole.RUBY, 9)
            self.assertEqual(db.get_collection_entry(2, -12).ruby_amount, 5)

    def test_missing_or_nonmanual_negative_identity_is_rejected(self):
        with Database() as db:
            for uid in (-12, -12345678):
                with self.assertRaisesRegex(ValueError, "не найден"):
                    db.admin_place_participant_in_round(2, uid, ParticipantRole.RUBY, 1)
            db.add_participant({**self._create(-12, "Other"), "role": ParticipantRole.PENDING})
            with self.assertRaisesRegex(ValueError, "не найден"):
                db.admin_place_participant_in_round(2, -12, ParticipantRole.RUBY, 1)

    def test_no_id_duplicate_wizard_reuses_identity_without_claiming_telegram(self):
        self._existing_no_id()
        async def scenario():
            state = InMemoryState()
            await state.update_data(ext_mode="collection", ext_slot=2,
                                    ext_round_token="NIGHT-B", ext_user_id=-99,
                                    ext_nickname="Юльчик gold", ext_role="ruby",
                                    ext_role_label="Спонсор", ext_name="Без регистрации")
            msg = SimpleNamespace(text="bzgfr", from_user=SimpleNamespace(id=98765),
                                  answer=AsyncMock())
            cb = SimpleNamespace(from_user=msg.from_user, answer=AsyncMock(),
                                 message=SimpleNamespace(), bot=SimpleNamespace())
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "is_super_admin", return_value=False),
                  patch.object(handlers, "safe_edit_text", new_callable=AsyncMock),
                  patch.object(handlers, "update_collection_two_slots_message", new_callable=AsyncMock),
                  patch.object(handlers, "maybe_trigger_collection_two_randomizer", new_callable=AsyncMock)):
                await handlers.process_external_tag(msg, state)
                self.assertEqual(state.data["ext_user_id"], -12)
                self.assertIsNone(state.data["ext_claim_synthetic_id"])
                msg.text = "7"
                await handlers.process_external_amount(msg, state)
                await handlers.admin_create_user_confirm(cb, state)
            with Database() as db:
                self.assertEqual(db.get_collection_entry(2, -12).ruby_amount, 7)
                self.assertEqual(db.get_participant(-12).role, ParticipantRole.PENDING)
                self.assertIsNone(db.get_participant(-99))
        asyncio.run(scenario())

    def test_no_id_does_not_reuse_a_different_nickname_or_tag(self):
        self._existing_no_id()
        async def scenario():
            for nick, tag in (("Other", "bzgfr"), ("Юльчик gold", "other")):
                state = InMemoryState()
                await state.update_data(ext_mode="collection", ext_slot=2,
                                        ext_user_id=-99, ext_nickname=nick)
                msg = SimpleNamespace(text=tag, from_user=SimpleNamespace(id=98765),
                                      answer=AsyncMock())
                with patch.object(handlers, "is_admin", return_value=True):
                    await handlers.process_external_tag(msg, state)
                self.assertIsNone(state.data.get("ext_reuse_no_id"))
                self.assertEqual(state.data["ext_user_id"], -99)
        asyncio.run(scenario())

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



    def test_dedicated_second_button_pins_second_without_reselecting(self):
        async def scenario():
            cb = SimpleNamespace(
                from_user=SimpleNamespace(id=98765), answer=AsyncMock(),
                data="collection_two_add_participant",
                message=SimpleNamespace(chat=SimpleNamespace(type="private")),
            )
            state = InMemoryState()
            await state.update_data(ext_slot=1, ext_user_id=999)
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "send_callback_with_background", new_callable=AsyncMock)):
                await handlers.collection_two_add_participant_start(cb, state)
            self.assertEqual(state.data["ext_slot"], 2)
            self.assertEqual(state.data["ext_round_token"], "NIGHT-B")
            self.assertNotIn("ext_user_id", state.data)
        asyncio.run(scenario())

    def test_existing_user_ui_inserts_into_second_with_first_open_or_closed(self):
        async def scenario(first_open, uid):
            with Database() as db:
                db.set_setting("collection_open", first_open)
                db.add_participant({**self._create(uid, "Manual"), "role": ParticipantRole.PENDING})
            state = InMemoryState()
            cb = SimpleNamespace(
                from_user=SimpleNamespace(id=98765), answer=AsyncMock(),
                data="collection_two_add_participant",
                message=SimpleNamespace(chat=SimpleNamespace(type="private"), answer=AsyncMock()),
            )
            msg = SimpleNamespace(
                from_user=cb.from_user, text="3", answer=AsyncMock(),
                bot=SimpleNamespace(send_message=AsyncMock()),
            )
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "send_callback_with_background", new_callable=AsyncMock),
                  patch.object(handlers, "safe_edit_text", new_callable=AsyncMock),
                  patch.object(handlers, "update_collection_two_slots_message", new_callable=AsyncMock) as second,
                  patch.object(handlers, "maybe_trigger_collection_two_randomizer", new_callable=AsyncMock) as second_draw,
                  patch.object(handlers, "update_party_slots_message", new_callable=AsyncMock) as first,
                  patch.object(handlers, "show_admin_panel", new_callable=AsyncMock)):
                await handlers.collection_two_add_participant_start(cb, state)
                cb.data = f"premcur_pick_{uid}"
                await handlers.premcur_pick(cb, state)
                cb.data = "premcurrole_donat"
                await handlers.premcur_pick_role(cb, state)
                await handlers.process_addcol_amount(msg, state)
                second.assert_awaited_once()
                second_draw.assert_awaited_once()
                first.assert_not_awaited()
            with Database() as db:
                self.assertEqual(db.get_collection_entry(2, uid).tickets, 3)
                self.assertEqual(db.get_participant(uid).role, ParticipantRole.PENDING)
                self.assertEqual(db.get_participant(uid).tickets, 0)
            self.assertEqual(state.data, {})
        asyncio.run(scenario("0", 812350))
        asyncio.run(scenario("1", 812351))

    def test_empty_round_token_does_not_bypass_round_change(self):
        with Database() as db:
            for slot in (1, 2):
                db.set_setting("collection_open", "1")
                with self.assertRaisesRegex(ValueError, "сменился"):
                    db.admin_place_participant_in_round(
                        slot, 812352, ParticipantRole.DONAT, 1,
                        new_profile=self._create(812352, "Stale"),
                        expected_round_token="")
            self.assertIsNone(db.get_participant(812352))

    def test_direct_retry_preserves_second_slot_and_rechecks_capacity(self):
        with Database() as db:
            db.register_collection_two(812353, "donat", 3)
            db.submit_collection_receipt(2, 812353, "bad-proof")
            db.review_collection_receipt(2, 812353, False)
            with self.assertRaisesRegex(ValueError, "уже отклонён"):
                db.submit_collection_receipt(2, 812353, "bad-proof")
            retry = db.submit_collection_receipt(2, 812353, "new-proof")
            self.assertEqual(retry.receipt_status, "pending")
            self.assertIsNone(retry.approved_at)
            self.assertIsNone(db.get_collection_entry(1, 812353))
            db.review_collection_receipt(2, 812353, False)
            db.register_collection_two(812354, "donat", 10)
            db.submit_collection_receipt(2, 812354, "full-proof")
            with self.assertRaisesRegex(ValueError, "Билеты"):
                db.submit_collection_receipt(2, 812353, "another-proof")
            self.assertEqual(db.get_collection_entry(2, 812353).receipt_file_id, "new-proof")
            self.assertEqual(db.get_collection_entry(2, 812353).receipt_status, "rejected")

    def test_rejected_receipt_keeps_selected_game_profile(self):
        async def scenario():
            uid = 812355
            state = InMemoryState()
            db = MagicMock()
            db.get_effective_user_id.return_value = -uid
            db.get_collection_slot.return_value = SimpleNamespace(
                status="open", mode="manual", settings_json="{}")
            db.get_collection_entry.return_value = SimpleNamespace(
                receipt_status="rejected", role="ruby", ruby_amount=200,
                tickets=0, total_price=0, approved_at=None)
            cm = MagicMock()
            cm.__enter__.return_value = db
            cb = SimpleNamespace(
                data="scm_choose:2", from_user=SimpleNamespace(id=uid),
                answer=AsyncMock(), bot=MagicMock(),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"), answer=AsyncMock()),
            )
            with (patch.object(handlers, "Database", return_value=cm),
                  patch.object(handlers, "check_subscription", new_callable=AsyncMock, return_value=(True, ""))):
                await handlers.collection_participation_choice(cb, state)
                db.get_effective_user_id.return_value = uid
                self.assertEqual(await handlers.collection_two_player_id(state, uid), -uid)
            self.assertEqual(state.data["collection_two_profile_id"], -uid)
        asyncio.run(scenario())

    def test_no_id_full_wizard_uses_chosen_round(self):
        async def scenario(slot, uid):
            with Database() as db:
                db.set_setting("collection_open", "1")
            cb = SimpleNamespace(
                from_user=SimpleNamespace(id=98765), answer=AsyncMock(),
                data=f"admin_addcol_slot_{slot}", bot=SimpleNamespace(),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"), answer=AsyncMock()),
            )
            state = InMemoryState()
            msg = SimpleNamespace(from_user=cb.from_user, answer=AsyncMock(), text=f"ManualNick{slot}")
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "send_callback_with_background", new_callable=AsyncMock),
                  patch.object(handlers, "safe_edit_text", new_callable=AsyncMock),
                  patch.object(handlers, "generate_synthetic_user_id", return_value=uid),
                  patch.object(handlers, "update_party_slots_message", new_callable=AsyncMock) as first,
                  patch.object(handlers, "maybe_trigger_auto_randomizer", new_callable=AsyncMock),
                  patch.object(handlers, "update_collection_two_slots_message", new_callable=AsyncMock) as second,
                  patch.object(handlers, "maybe_trigger_collection_two_randomizer", new_callable=AsyncMock)):
                await handlers.admin_add_collection_pick_slot(cb, state)
                cb.data = "admin_noreg_collection"
                await handlers.handle_noreg_participant(cb, state)
                cb.data = "ext_role_donat"
                await handlers.process_external_role(cb, state)
                await handlers.process_external_nickname(msg, state)
                msg.text = f"TAG{slot}"
                await handlers.process_external_tag(msg, state)
                msg.text = "2"
                await handlers.process_external_amount(msg, state)
                cb.data = "admin_create_user_confirm"
                await handlers.admin_create_user_confirm(cb, state)
                (first if slot == 1 else second).assert_awaited_once()
                (second if slot == 1 else first).assert_not_awaited()
            with Database() as db:
                person = db.get_participant(uid)
                self.assertEqual(person.role, ParticipantRole.DONAT if slot == 1 else ParticipantRole.PENDING)
                if slot == 1:
                    self.assertIsNone(db.get_collection_entry(2, uid))
                else:
                    self.assertEqual(db.get_collection_entry(2, uid).tickets, 2)
                    self.assertEqual(person.tickets, 0)
        asyncio.run(scenario(1, -14))
        asyncio.run(scenario(2, -15))

    def test_closing_second_midway_does_not_send_ui_addition_to_first(self):
        async def scenario():
            uid = 812356
            with Database() as db:
                db.set_setting("collection_open", "1")
                db.add_participant({**self._create(uid, "ClosedMidway"), "role": ParticipantRole.PENDING})
            state = InMemoryState()
            await state.update_data(ext_slot=2, ext_round_token="NIGHT-B", premcur_target_id=uid,
                                    premcur_target_name="ClosedMidway", premcur_role="donat")
            with Database() as db:
                db.configure_collection_slot(2, status="closed")
            msg = SimpleNamespace(from_user=SimpleNamespace(id=98765), text="1", answer=AsyncMock())
            with patch.object(handlers, "is_admin", return_value=True):
                await handlers.process_addcol_amount(msg, state)
            self.assertIn("№2 закрыт", msg.answer.await_args.args[0])
            with Database() as db:
                self.assertIsNone(db.get_collection_entry(2, uid))
                self.assertEqual(db.get_participant(uid).role, ParticipantRole.PENDING)
                self.assertEqual(db.get_participant(uid).tickets, 0)
        asyncio.run(scenario())

    def _guest_candidates(self):
        with Database() as db:
            db.set_setting("collection_open", "1")
            db.set_setting("max_guest", "2")
            db.set_setting("guest_admission_mode", "random")
            slot = db.get_collection_slot(2)
            settings = json.loads(slot.settings_json)
            settings.update(max_guest=2, guest_admission_mode="random")
            db.configure_collection_slot(2, settings_json=json.dumps(settings))
            for uid in (812361, 812362):
                db.add_participant({**self._create(uid, "Candidate"), "role": ParticipantRole.PENDING,
                                    "is_guest": True})
                db.register_collection_two(uid, "guest")

    def test_pasted_guest_tags_are_isolated_for_both_slots(self):
        self._guest_candidates()
        with Database() as db:
            db.admin_confirm_guest_tags(2, ["T-812361"], expected_round_token="NIGHT-B")
            self.assertIsNotNone(db.get_collection_entry(2, 812361).approved_at)
            self.assertEqual(db.get_participant(812361).role, ParticipantRole.PENDING)
            self.assertIsNone(db.get_collection_entry(2, 812362).approved_at)
            db.admin_confirm_guest_tags(1, ["T-812362"], expected_round_token="DAY-A")
            self.assertEqual(db.get_participant(812362).role, ParticipantRole.GUEST)
            self.assertIsNone(db.get_collection_entry(2, 812362).approved_at)

    def test_pasted_guest_tags_reject_closed_stale_and_foreign_candidates_atomically(self):
        self._guest_candidates()
        with Database() as db:
            with self.assertRaisesRegex(ValueError, "сменился"):
                db.admin_confirm_guest_tags(2, ["T-812361"], expected_round_token="OLD")
            with self.assertRaisesRegex(ValueError, "не найден"):
                db.admin_confirm_guest_tags(2, ["T-812361", "MISSING"], expected_round_token="NIGHT-B")
            self.assertIsNone(db.get_collection_entry(2, 812361).approved_at)
            db.configure_collection_slot(2, status="closed")
            with self.assertRaisesRegex(ValueError, "№2 закрыт"):
                db.admin_confirm_guest_tags(2, ["T-812361"], expected_round_token="NIGHT-B")
            self.assertEqual(db.get_participant(812361).role, ParticipantRole.PENDING)

    def test_pasted_guest_tags_respect_modes_capacity_and_duplicate_delivery(self):
        self._guest_candidates()
        with Database() as db:
            slot = db.get_collection_slot(2)
            settings = json.loads(slot.settings_json)
            settings.update(max_guest=1)
            db.configure_collection_slot(2, settings_json=json.dumps(settings))
            with self.assertRaisesRegex(ValueError, "мест"):
                db.admin_confirm_guest_tags(2, ["T-812361", "T-812362"], expected_round_token="NIGHT-B")
            self.assertIsNone(db.get_collection_entry(2, 812361).approved_at)
            self.assertEqual(len(db.admin_confirm_guest_tags(2, ["T-812361", "t-812361"], expected_round_token="NIGHT-B")), 1)
            with self.assertRaisesRegex(ValueError, "не найден"):
                db.admin_confirm_guest_tags(2, ["T-812361"], expected_round_token="NIGHT-B")
            settings.update(guest_admission_mode="e")
            db.configure_collection_slot(2, settings_json=json.dumps(settings))
            with self.assertRaisesRegex(ValueError, "отключены"):
                db.admin_confirm_guest_tags(2, ["T-812362"], expected_round_token="NIGHT-B")

    def test_guest_paste_ui_pins_second_and_never_updates_first(self):
        self._guest_candidates()
        async def scenario():
            state = InMemoryState()
            cb = SimpleNamespace(data="guest_winners_slot:2", from_user=SimpleNamespace(id=98765),
                                 answer=AsyncMock(), message=SimpleNamespace(chat=SimpleNamespace(type="private"), answer=AsyncMock()))
            msg = SimpleNamespace(from_user=cb.from_user, chat=SimpleNamespace(type="private"),
                                  text="T-812361", bot=SimpleNamespace(), answer=AsyncMock())
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "safe_send_message", new_callable=AsyncMock),
                  patch.object(handlers, "update_collection_two_slots_message", new_callable=AsyncMock) as second,
                  patch.object(handlers, "update_party_slots_message", new_callable=AsyncMock) as first):
                await handlers.guest_winners_pick_slot(cb, state)
                self.assertEqual(state.data["guest_paste_slot"], 2)
                await handlers.process_guest_winners_paste(msg, state)
                second.assert_awaited_once()
                first.assert_not_awaited()
            with Database() as db:
                self.assertEqual(db.get_participant(812361).role, ParticipantRole.PENDING)
                self.assertIsNotNone(db.get_collection_entry(2, 812361).approved_at)
        asyncio.run(scenario())

    def test_existing_guest_can_use_the_unified_second_round_admin_wizard(self):
        self._guest_candidates()
        with Database() as db:
            db.cancel_collection_two_application(812361)
        async def scenario():
            state = InMemoryState()
            await state.update_data(ext_slot=2, ext_round_token="NIGHT-B",
                                    premcur_target_id=812361, premcur_target_name="Candidate")
            cb = SimpleNamespace(data="premcurrole_guest", from_user=SimpleNamespace(id=98765),
                                 answer=AsyncMock(), message=SimpleNamespace())
            msg = SimpleNamespace(text="1", from_user=cb.from_user, answer=AsyncMock(),
                                  bot=SimpleNamespace(send_message=AsyncMock()))
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "safe_edit_text", new_callable=AsyncMock),
                  patch.object(handlers, "update_collection_two_slots_message", new_callable=AsyncMock),
                  patch.object(handlers, "maybe_trigger_collection_two_randomizer", new_callable=AsyncMock),
                  patch.object(handlers, "show_admin_panel", new_callable=AsyncMock)):
                await handlers.premcur_pick_role(cb, state)
                await handlers.process_addcol_amount(msg, state)
            with Database() as db:
                self.assertEqual(db.get_collection_entry(2, 812361).role, "guest")
                self.assertIsNotNone(db.get_collection_entry(2, 812361).approved_at)
                self.assertEqual(db.get_participant(812361).role, ParticipantRole.PENDING)
        asyncio.run(scenario())

    def test_concurrent_guest_lists_cannot_overbook_second_round(self):
        from concurrent.futures import ThreadPoolExecutor
        self._guest_candidates()
        with Database() as db:
            slot = db.get_collection_slot(2)
            settings = json.loads(slot.settings_json)
            settings["max_guest"] = 1
            db.configure_collection_slot(2, settings_json=json.dumps(settings))
        def attempt(tag):
            with Database() as db:
                try:
                    db.admin_confirm_guest_tags(2, [tag], expected_round_token="NIGHT-B")
                    return "confirmed"
                except ValueError:
                    return "full"
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(attempt, ["T-812361", "T-812362"]))
        self.assertEqual(result.count("confirmed"), 1)
        self.assertEqual(result.count("full"), 1)
        with Database() as db:
            self.assertEqual(db.get_collection_two_capacity()["guest"]["confirmed"], 1)
            self.assertEqual(len(db.get_participants_by_role(ParticipantRole.GUEST)), 0)


if __name__ == "__main__":
    unittest.main()

