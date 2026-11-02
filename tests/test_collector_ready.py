"""Readiness and notification regression tests; no actual Telegram network calls."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from collector_ready import ready_invite_snapshot
from models import ParticipantRole
import handlers


class Db:
    def __init__(self):
        self.open = {1: True, 2: True}
        self.settings = {
            "max_donat": "2", "max_ruby": "1", "max_tickets": "10",
            "max_guest": "0", "guest_admission_mode": "none",
            "collection_test_mode": "0",
            "collection_1_game_invite_published_token": "",
        }
        self.players = [
            SimpleNamespace(role=ParticipantRole.DONAT, paid=True, approved_at=1, tickets=2),
            SimpleNamespace(role=ParticipantRole.DONAT, paid=True, approved_at=1, tickets=2),
            SimpleNamespace(role=ParticipantRole.RUBY, paid=True, approved_at=1, tickets=0),
        ]
        self.pending = []
        self.capacity = {
            "donat": {"limit": 2, "confirmed": 2, "unconfirmed": 0},
            "ruby": {"limit": 1, "confirmed": 1, "unconfirmed": 0},
            "tickets": {"limit": 10, "confirmed": 4,
                        "pending_registrations": 0, "pending_topups": 0},
            "guest": {"limit": 0, "confirmed": 0},
        }
        self.record = SimpleNamespace(
            status="open", settings_json='{"guest_admission_mode":"none"}')

    def is_collection_roster_open(self, slot):
        return self.open[slot]

    def get_setting(self, name, default=""):
        return self.settings.get(name, default)

    def get_current_collection_roster(self, slot):
        return self.players if slot == 1 else []

    def get_pending_receipts(self):
        return self.pending

    def get_collection_slot(self, slot):
        return self.record

    def get_collection_two_capacity(self):
        return self.capacity

    def get_collection_two_invite_recipients(self, exclude=None):
        return [1, 2, 3]


class ReadyTest(unittest.TestCase):
    def test_primary_only_after_confirmed_places_and_receipts(self):
        db = Db()
        with (patch("collector_ready.configured_collector",
                    return_value={"nick": "Day", "tag": "TAG1"}),
              patch("collector_ready.collector_round_token", return_value="101")):
            self.assertEqual(ready_invite_snapshot(db, 1)["participants"], 3)
            db.players.pop()
            self.assertIsNone(ready_invite_snapshot(db, 1))
            db.players.append(SimpleNamespace(role=ParticipantRole.RUBY,
                                              paid=True, approved_at=1, tickets=0))
            db.pending = [object()]
            self.assertIsNone(ready_invite_snapshot(db, 1))
            db.pending = []
            db.settings["collection_1_game_invite_published_token"] = "101"
            self.assertIsNone(ready_invite_snapshot(db, 1))

    def test_second_requires_all_approved_not_pending_claims(self):
        db = Db()
        with (patch("collector_ready.configured_collector",
                    return_value={"nick": "Night", "tag": "TAG2"}),
              patch("collector_ready.collector_round_token", return_value="202")):
            self.assertEqual(ready_invite_snapshot(db, 2)["token"], "202")
            db.capacity["ruby"]["unconfirmed"] = 1
            self.assertIsNone(ready_invite_snapshot(db, 2))
            db.capacity["ruby"]["unconfirmed"] = 0
            db.capacity["tickets"]["pending_topups"] = 1
            self.assertIsNone(ready_invite_snapshot(db, 2))
            db.capacity["tickets"]["pending_topups"] = 0
            db.record.settings_json = '{"game_invitation":{"attempted":[]}}'
            self.assertIsNone(ready_invite_snapshot(db, 2))

    def test_manual_full_guest_rosters_have_identical_readiness_in_both_rounds(self):
        db = Db()
        db.settings.update(max_guest="2", guest_admission_mode="random", randomizer_triggered="0")
        db.players.extend([SimpleNamespace(role=ParticipantRole.GUEST) for _ in range(2)])
        db.record.settings_json = '{"guest_admission_mode":"random","randomizer_triggered":false}'
        db.capacity["guest"] = {"limit": 2, "confirmed": 2}
        with (patch("collector_ready.configured_collector", return_value={"nick": "Lead", "tag": "TAG"}),
              patch("collector_ready.collector_round_token", return_value="same-round")):
            for slot in (1, 2):
                self.assertIsNotNone(ready_invite_snapshot(db, slot))
            db.players.pop()
            db.capacity["guest"]["confirmed"] = 1
            for slot in (1, 2):
                self.assertIsNone(ready_invite_snapshot(db, slot))

    def test_watchdog_notification_includes_root_administrators(self):
        from unittest.mock import patch
        with (patch.object(handlers.config, "ADMIN_IDS", [101]),
              patch("config.SCM_ROOT_ADMINS", [201]),
              patch.object(handlers, "_get_dynamic_admin_ids", return_value=["301"])):
            self.assertEqual(handlers.get_all_admin_ids(), ["101", "201", "301"])

    def test_single_tap_ready_callback_dispatches_without_confirmation(self):
        async def run():
            cb = SimpleNamespace(
                from_user=SimpleNamespace(id=101),
                message=SimpleNamespace(chat=SimpleNamespace(type="private")),
                data="ready_invite:2:202",
                bot=SimpleNamespace(),
                answer=AsyncMock(),
            )
            state = MagicMock()
            state.clear = AsyncMock()
            state.get_data = AsyncMock(return_value={"invite_round_token": "202"})
            snapshot = {"slot": 2, "token": "202",
                        "collector_nick": "Night Lead", "collector_tag": "TAG"}
            async def db_read(fn, slot, *args):
                if fn is handlers._claim_ready_invite:
                    return True
                if fn is handlers._ready_invite_message_refs:
                    return []
                return snapshot
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "_run_bot_db", side_effect=db_read),
                  patch.object(handlers, "prepare_saved_collector",
                               new_callable=AsyncMock, return_value=True) as collector,
                  patch.object(handlers, "invsel_send",
                               new_callable=AsyncMock) as publisher):
                await handlers.ready_invite_one_tap(cb, state)
                collector.assert_awaited_once_with(state, 2)
                publisher.assert_awaited_once_with(cb, state, from_ready=True)
        asyncio.run(run())

    def test_stale_round_does_not_publish(self):
        async def run():
            cb = SimpleNamespace(
                from_user=SimpleNamespace(id=101),
                message=SimpleNamespace(chat=SimpleNamespace(type="private")),
                data="ready_invite:2:202",
                answer=AsyncMock(),
            )
            state = MagicMock()
            async def db_read(fn, slot):
                return {"slot": 2, "token": "203"}
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "_run_bot_db", side_effect=db_read),
                  patch.object(handlers, "invsel_send",
                               new_callable=AsyncMock) as publisher):
                await handlers.ready_invite_one_tap(cb, state)
                publisher.assert_not_awaited()
                self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
        asyncio.run(run())

    def test_closed_round_is_not_ready(self):
        db = Db()
        db.open[1] = False
        with patch("collector_ready.configured_collector") as collector:
            self.assertIsNone(ready_invite_snapshot(db, 1))
            collector.assert_not_called()


if __name__ == "__main__":
    unittest.main()

