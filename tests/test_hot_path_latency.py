"""Low-risk regression coverage for hot-path database round-trip reductions.

All database sessions are mocked; nothing touches the live SCM database.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import collection_announcements as announcements
import handlers
import clicker_api
from models import ParticipantRole


class AnnouncementShortCircuitTests(unittest.TestCase):
    def test_closed_day_does_not_scan_participants_or_capacity(self):
        db = MagicMock()
        db._primary_live_setting.side_effect = (
            lambda key, default="": {"party_time": "14:00", "collection_open": "0"}.get(key, default)
        )
        result = announcements._day_capacity(db)
        self.assertFalse(result["open"])
        self.assertEqual(result["time"], "14:00")
        db._primary_capacity_limits.assert_not_called()
        db.get_all_participants.assert_not_called()

    def test_closed_evening_does_not_scan_proofs_or_topups(self):
        db = MagicMock()
        db.get_collection_slot.return_value = SimpleNamespace(
            status="closed", settings_json='{"start_time":"21:00"}'
        )
        result = announcements._evening_capacity(db)
        self.assertFalse(result["open"])
        self.assertEqual(result["time"], "21:00")
        db.get_collection_two_capacity.assert_not_called()
        db.get_collection_two_time.assert_not_called()

    def test_open_evening_uses_live_capacity(self):
        db = MagicMock()
        db.get_collection_slot.return_value = SimpleNamespace(
            status="open", settings_json='{"start_time":"21:00"}'
        )
        role = {"limit": 4, "free": 2, "confirmed": 1, "unconfirmed": 1}
        db.get_collection_two_capacity.return_value = {
            "status": "open", "donat": role, "ruby": role,
            "guest": role, "tickets": {"limit": 70, "free": 12},
        }
        db.get_collection_two_time.return_value = "21:00"
        result = announcements._evening_capacity(db)
        self.assertTrue(result["open"])
        self.assertEqual(result["ticket_free"], 12)
        db.get_collection_two_capacity.assert_called_once()


class PrimarySummaryTests(unittest.TestCase):
    def test_get_party_info_uses_one_session_and_one_roster_query(self):
        db = MagicMock()
        values = {
            "party_count": "50",
            "min_tickets_override": "3",
            "min_ruby_override": "200",
        }
        db.get_setting.side_effect = lambda key, default="": values.get(key, default)
        db.get_all_participants.return_value = [
            SimpleNamespace(role=ParticipantRole.DONAT),
            SimpleNamespace(role=ParticipantRole.RUBY),
            SimpleNamespace(role=ParticipantRole.GUEST),
            SimpleNamespace(role=ParticipantRole.PENDING),
        ]
        db._primary_capacity_limits.return_value = {
            "donat": 14, "ruby": 6, "guest": 4, "tickets": 70,
        }
        with patch.object(handlers, "Database") as factory:
            factory.return_value.__enter__.return_value = db
            info = handlers.get_party_info()
            factory.assert_called_once_with()
        self.assertEqual(info["total_participants"], 2)
        self.assertEqual(info["total_guest"], 1)
        self.assertEqual(info["max_donat"], 14)
        db.get_all_participants.assert_called_once()


class WalletLookupTests(unittest.TestCase):
    def test_wallet_setting_priority_is_preserved_in_one_query(self):
        session = MagicMock()
        session.query.return_value.filter.return_value.all.return_value = [
            SimpleNamespace(key="welcome_chat_id", value="-1002"),
            SimpleNamespace(key="plus_points_chat_id", value="-1001"),
        ]
        result = clicker_api.core_chat_id(session)
        self.assertEqual(result, -1001)
        session.query.return_value.filter.return_value.all.assert_called_once()


if __name__ == "__main__":
    unittest.main()
