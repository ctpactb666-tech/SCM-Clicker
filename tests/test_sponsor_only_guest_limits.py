"""Prevent stale guest limits from leaking into sponsor-only SCM collections."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from database import Database
import handlers
from collection_announcements import _day_capacity, available_roles
from models import ParticipantRole


class PrimaryGuestLimitsTests(unittest.TestCase):
    def _limits(self, *, donors, guest_cap, guest_mode):
        db = MagicMock()
        settings = {
            "max_donat": str(donors), "max_ruby": "8",
            "max_guest": str(guest_cap), "max_tickets": "70",
            "guest_admission_mode": guest_mode,
        }
        db._primary_live_setting.side_effect = (
            lambda key, default="": settings.get(key, default)
        )
        return Database._primary_capacity_limits(db)

    def test_old_ten_guests_not_available_in_sponsor_only(self):
        limits = self._limits(donors=0, guest_cap=10, guest_mode="legacy")
        self.assertEqual(limits["guest"], 0)
        self.assertEqual(limits["ruby"], 8)

    def test_none_mode_never_offers_stale_guest_capacity(self):
        limits = self._limits(donors=14, guest_cap=10, guest_mode="none")
        self.assertEqual(limits["guest"], 0)

    def test_explicit_random_mode_with_dealers_preserves_guests(self):
        limits = self._limits(donors=14, guest_cap=4, guest_mode="random")
        self.assertEqual(limits["guest"], 4)

    def test_public_board_does_not_advertise_ineligible_guests(self):
        db = MagicMock()
        db._primary_live_setting.side_effect = lambda key, default="": (
            "1" if key == "collection_open" else
            "14:00" if key == "party_time" else default
        )
        db._primary_capacity_limits.return_value = {
            "donat": 0, "ruby": 8, "guest": 0, "tickets": 0,
        }
        db.get_all_participants.return_value = []
        board = _day_capacity(db)
        self.assertEqual(board["guest_limit"], 0)
        self.assertEqual(available_roles(board), ["sponsor"])


class SecondCollectionGuestLimitsTests(unittest.TestCase):
    def _db(self, settings):
        db = MagicMock()
        db.get_collection_slot.return_value = SimpleNamespace(
            settings_json=json.dumps(settings), status="open"
        )
        return db

    def test_old_guest_cap_not_available_for_sponsor_only(self):
        db = self._db({"max_donat": 0, "max_ruby": 8,
                       "max_guest": 10, "guest_admission_mode": "legacy"})
        self.assertEqual(Database.get_collection_two_limits(db)["guest"], 0)
        self.assertEqual(Database.get_collection_two_thresholds(db)["max_guest"], 0)

    def test_disabled_guest_mode_overrides_old_cap(self):
        db = self._db({"max_donat": 14, "max_guest": 10,
                       "guest_admission_mode": "none"})
        self.assertEqual(Database.get_collection_two_limits(db)["guest"], 0)

    def test_new_sponsor_only_manual_wizard_forces_zero(self):
        options = {
            "manual_include_donat": False,
            "manual_include_ruby": True,
            "manual_time": "16:00", "manual_announce": "Алмазы",
            "manual_max_ruby": 8, "manual_min_ruby": 200,
            "manual_max_guest": 10, "manual_guest_mode": "e",
            "manual_guest_e_cost": 8000,
        }
        result = handlers.build_collection_two_wizard_settings(
            options, "manual", {"ticket_price": 100}
        )
        self.assertEqual(result["max_guest"], 0)
        self.assertEqual(result["guest_admission_mode"], "none")
        self.assertEqual(result["guest_e_cost"], 0)


class SponsorOnlyWizardTests(unittest.IsolatedAsyncioTestCase):
    async def test_manual_sponsor_only_skips_guest_prompt(self):
        message = MagicMock()
        message.answer = AsyncMock()
        state = MagicMock()
        state.get_data = AsyncMock(return_value={
            "manual_include_ruby": True, "manual_include_donat": False,
        })
        state.update_data = AsyncMock()
        state.set_state = AsyncMock()
        with patch.object(handlers, "show_manual_collection_confirm",
                          new_callable=AsyncMock) as confirm:
            await handlers.ask_manual_guests_step(message, state)
            message.answer.assert_not_awaited()
            confirm.assert_awaited_once()
        kwargs = state.update_data.await_args.kwargs
        self.assertEqual(kwargs["manual_max_guest"], 0)
        self.assertEqual(kwargs["manual_guest_mode"], "none")


if __name__ == "__main__":
    unittest.main()
