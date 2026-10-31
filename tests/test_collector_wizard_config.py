"""Collector nick/tag belongs to the collection *creation*, not game publication.

Tests use fakes and contain no live Telegram or Bothost calls.
Run: python -m unittest tests.test_collector_wizard_config -v
"""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers
from collector_config import (
    parse_collector_step, validate_collector, configured_collector,
    wizard_collector, collector_plain_lines, collector_round_token,
)


class MemoryState:
    def __init__(self, **values):
        self.data = dict(values)
        self.active_state = None

    async def get_data(self):
        return dict(self.data)

    async def update_data(self, **values):
        self.data.update(values)

    async def clear(self):
        self.data.clear()
        self.active_state = None

    async def set_state(self, state):
        self.active_state = state


class FakeRounds:
    def __init__(self, first=("Day Lead", "DAY-123"),
                 second=("Night Lead", "NIGHT-456"), second_status="open"):
        self.first = first
        self.second = second
        self.second_status = second_status

    def get_setting(self, key, default=""):
        return {
            "collection_1_collector_nick": self.first[0],
            "collection_1_collector_tag": self.first[1],
            "announcement_message_id": "101",
            "collection_1_collector_round_token": "101",
        }.get(key, default)

    def get_collection_slot(self, number):
        if number != 2:
            return None
        return SimpleNamespace(
            status=self.second_status,
            announcement_message_id=202,
            settings_json=json.dumps({
                "collector_nick": self.second[0],
                "collector_tag": self.second[1],
                "collector_round_token": "202",
            }, ensure_ascii=False),
        )

    def is_collection_roster_open(self, number):
        return number in (1, 2)


def context(db):
    cm = MagicMock()
    cm.__enter__.return_value = db
    return cm


class CollectorWizardTests(unittest.TestCase):
    def test_one_step_accepts_pipe_or_two_lines(self):
        self.assertEqual(parse_collector_step(" Ivan Amen | bxnxx "), ("Ivan Amen", "bxnxx"))
        self.assertEqual(parse_collector_step("Collector🎮\n#TAG13"), ("Collector🎮", "#TAG13"))
        self.assertEqual(wizard_collector({
            "collector_nick": " Player ", "collector_tag": "#tag"
        }), ("Player", "#tag"))
        for value in ("just nick", "A | Tag", "Nick |", "Nick | Tag | third", "", "Nick\n\nTag\nThird"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_collector_step(value)
        with self.assertRaises(ValueError):
            validate_collector("Some\nName", "tag")

    def test_primary_and_second_round_collector_never_cross(self):
        db = FakeRounds()
        first = configured_collector(db, 1)
        second = configured_collector(db, 2)
        self.assertEqual((first["nick"], first["tag"]), ("Day Lead", "DAY-123"))
        self.assertEqual((second["nick"], second["tag"]), ("Night Lead", "NIGHT-456"))
        self.assertEqual(collector_round_token(db, 1), "101")
        self.assertEqual(collector_round_token(db, 2), "202")
        self.assertNotEqual(first["user_id"], second["user_id"])
        self.assertLess(first["user_id"], -(1 << 61))
        self.assertEqual(collector_plain_lines(second)[1], "🏷 Игровой тег: NIGHT-456")
        db.second_status = "finished"
        self.assertIsNone(configured_collector(db, 2))
        self.assertEqual(configured_collector(db, 1)["tag"], "DAY-123")
        # Replacing the announcement message does not invalidate a live round.
        old_get = db.get_setting
        def changed_announcement(key, default=""):
            return "999" if key == "announcement_message_id" else old_get(key, default)
        db.get_setting = changed_announcement
        self.assertEqual(collector_round_token(db, 1), "101")

    def test_slot_two_wizard_settings_persist_in_all_modes(self):
        auto = {
            "auto_announce": "Party", "auto_time": "14:00",
            "auto_max_donat": 2, "auto_max_tickets": 20,
            "auto_min_tickets": 1, "auto_price_per_ticket": 100,
            "auto_max_ruby": 2, "auto_min_ruby": 1,
            "auto_max_guest": 0, "auto_guest_mode": "none",
            "auto_payment_method": "sbp", "auto_payment_phone": "777",
            "auto_payment_bank": "Bank", "auto_party_count": 1,
            "collector_nick": "Evening Lead", "collector_tag": "#XYZ",
        }
        manual = {
            "manual_announce": "Manual", "manual_time": "16:00",
            "manual_include_donat": False, "manual_include_ruby": True,
            "manual_max_ruby": 2, "manual_min_ruby": 1,
            "manual_max_guest": 0, "manual_guest_mode": "none",
            "collector_nick": "Manual Lead", "collector_tag": "#MAN",
        }
        for mode, data in (("auto", auto), ("test", auto), ("manual", manual)):
            with self.subTest(mode=mode):
                result = handlers.build_collection_two_wizard_settings(
                    data, mode, {"ruby_price": 10}
                )
                self.assertEqual(result["collector_nick"], data["collector_nick"])
                self.assertEqual(result["collector_tag"], data["collector_tag"])
                self.assertEqual(result["test_mode"], mode == "test")

    def test_both_masters_request_collector_before_confirmation(self):
        async def run():
            msg = SimpleNamespace(answer=AsyncMock())
            for name, fn, expected in (
                ("auto", handlers.show_auto_collection_confirm, "auto"),
                ("manual", handlers.show_manual_collection_confirm, "manual"),
            ):
                with self.subTest(mode=name):
                    state = MemoryState(collection_slot=2)
                    with patch.object(handlers, "prompt_wizard_collector",
                                      new_callable=AsyncMock) as ask:
                        await fn(None, state, text_message=msg)
                        ask.assert_awaited_once()
                        self.assertEqual(ask.await_args.args[2], expected)
        asyncio.run(run())

    def test_collector_step_updates_both_fields_once_and_returns_to_preview(self):
        async def run():
            msg = SimpleNamespace(
                from_user=SimpleNamespace(id=45),
                chat=SimpleNamespace(type="private"),
                text="New Lead | TAG-12", answer=AsyncMock(),
            )
            for mode in ("manual", "auto"):
                with self.subTest(mode=mode):
                    state = MemoryState(collection_slot=2, collector_wizard_mode=mode)
                    with (
                        patch.object(handlers, "is_admin", return_value=True),
                        patch.object(handlers, "show_auto_collection_confirm",
                                     new_callable=AsyncMock) as auto_preview,
                        patch.object(handlers, "show_manual_collection_confirm",
                                     new_callable=AsyncMock) as manual_preview,
                    ):
                        await handlers.process_collection_collector_step(msg, state)
                        self.assertEqual(state.data["collector_nick"], "New Lead")
                        self.assertEqual(state.data["collector_tag"], "TAG-12")
                        self.assertIsNone(state.active_state)
                        (manual_preview if mode == "manual" else auto_preview).assert_awaited_once()
        asyncio.run(run())

    def test_saved_collector_skips_repeated_picker_in_reply_admin_menu(self):
        async def run():
            db = FakeRounds()
            msg = SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                from_user=SimpleNamespace(id=55),
                text="🎮 Выбрать собирателя №2",
                answer=AsyncMock(),
            )
            state = MemoryState()
            with (
                patch.object(handlers, "is_admin", return_value=True),
                patch.object(handlers, "Database", return_value=context(db)),
                patch.object(handlers, "send_message_with_background",
                             new_callable=AsyncMock,
                             return_value=SimpleNamespace(message_id=80)),
                patch.object(handlers, "render_invite_send_confirm",
                             new_callable=AsyncMock) as confirmation,
                patch.object(handlers, "send_invite_collector_list_new",
                             new_callable=AsyncMock) as picker,
            ):
                msg.bot = SimpleNamespace()
                await handlers.handle_admin_invite_btn(msg, state)
                self.assertEqual(state.data["invite_collector_nick"], "Night Lead")
                self.assertEqual(state.data["invite_collector_tag"], "NIGHT-456")
                self.assertTrue(state.data["invite_collector_from_setup"])
                self.assertEqual(state.data["invite_round_token"], "202")
                picker.assert_not_awaited()
                confirmation.assert_awaited_once()
        asyncio.run(run())

    def test_stale_buttons_cannot_publish_previous_collector(self):
        async def run():
            db = FakeRounds()
            cb = SimpleNamespace(
                from_user=SimpleNamespace(id=55),
                data="invsel_send:1",
                answer=AsyncMock(),
            )
            state = MemoryState(
                invite_collection_slot=1,
                invite_collector_id=-(1 << 62)-1,
                invite_collector_from_setup=True,
                invite_collector_nick="Old Name",
                invite_collector_tag="OLD",
                invite_round_token="99",
            )
            with (
                patch.object(handlers, "is_admin", return_value=True),
                patch.object(handlers, "Database", return_value=context(db)),
                patch.object(handlers, "send_collection_two_game_invitations",
                             new_callable=AsyncMock) as send,
            ):
                await handlers.invsel_send(cb, state)
                self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
                send.assert_not_awaited()
        asyncio.run(run())

    def test_second_round_final_roster_includes_saved_identity(self):
        db = FakeRounds()
        db.get_current_collection_roster = lambda slot: []
        db.get_collection_entries = lambda slot: []
        db.get_participant = lambda uid: None
        output = handlers.collection_two_roster_text(db)
        self.assertIn("Night Lead", output)
        self.assertIn("NIGHT-456", output)
        self.assertNotIn("Day Lead", output)
        self.assertNotIn("DAY-123", output)


if __name__ == "__main__":
    unittest.main()
