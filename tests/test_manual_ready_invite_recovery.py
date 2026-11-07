"""Recovery of missing 'invite everyone' buttons for manually assembled rounds.

No Telegram network and no production database connections.
"""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers
from collector_ready import ready_invite_snapshot, ready_invite_blockers
from keyboards import Keyboards
from models import ParticipantRole


class ManualRoundDB:
    def __init__(self):
        self.settings = {
            "max_donat": "7", "max_ruby": "14", "max_tickets": "70",
            "max_guest": "0", "guest_admission_mode": "none",
            "collection_test_mode": "0",
            "collection_1_game_invite_published_token": "",
        }
        self.players = [
            SimpleNamespace(
                user_id=i+100, role=ParticipantRole.DONAT, paid=True,
                approved_at=None, receipt_status="approved",
                external_member=True, tickets=10, invite_sent=False,
            )
            for i in range(7)
        ] + [
            SimpleNamespace(
                user_id=i+200, role=ParticipantRole.RUBY, paid=True,
                approved_at=None, receipt_status="approved",
                external_member=True, tickets=0, invite_sent=False,
            )
            for i in range(14)
        ]
        self.pending = []
        self.open = {1: True, 2: False}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def get_setting(self, key, default=""):
        return self.settings.get(key, default)

    def set_setting(self, key, value):
        self.settings[key] = value

    def is_collection_roster_open(self, slot):
        return self.open[slot]

    def get_current_collection_roster(self, slot):
        return self.players if slot == 1 else []

    def get_pending_receipts(self):
        return self.pending


class ManualReadyTests(unittest.TestCase):
    def setUp(self):
        self.db = ManualRoundDB()
        self.collector = {"nick": "Organizer", "tag": "T88"}

    def test_manually_added_and_paid_full_round_is_ready(self):
        with (patch("collector_ready.configured_collector", return_value=self.collector),
              patch("collector_ready.collector_round_token", return_value="12345")):
            ready = ready_invite_snapshot(self.db, 1)
            self.assertIsNotNone(ready)
            self.assertEqual(ready["participants"], 21)
            self.assertEqual(ready["slot"], 1)
            self.assertEqual(ready["token"], "12345")
            self.assertEqual(ready_invite_blockers(self.db, 1), [
                "Повторите проверку готовности: список изменился"
            ])

    def test_sold_out_board_may_include_unconfirmed_receipt(self):
        # A pending receipt still occupies a public seat. It must NOT
        # authorize publishing the full list and sending invites.
        pending = self.db.players[-1]
        pending.role = ParticipantRole.PENDING
        pending.paid = False
        pending.receipt_status = "pending"
        self.db.pending = [pending]
        with (patch("collector_ready.configured_collector", return_value=self.collector),
              patch("collector_ready.collector_round_token", return_value="12345")):
            self.assertIsNone(ready_invite_snapshot(self.db, 1))
            diagnostic = ready_invite_blockers(self.db, 1)
            self.assertIn("Подтверждено спонсоров 13/14", diagnostic)
            self.assertIn("Ожидают проверки чеки: 1", diagnostic)

    def test_missing_saved_collector_is_visible_to_admin(self):
        with (patch("collector_ready.configured_collector", return_value=None),
              patch("collector_ready.collector_round_token", return_value="12345")):
            self.assertIsNone(ready_invite_snapshot(self.db, 1))
            self.assertIn("Не сохранены игровой ник и тег собирателя",
                          ready_invite_blockers(self.db, 1))

    def test_notifications_mark_only_successful_admin_delivery(self):
        ready = {"slot": 1, "token": "12345",
                 "collector_nick": "Organizer", "collector_tag": "T88",
                 "participants": 21}
        with (patch.object(handlers, "Database", return_value=self.db),
              patch.object(handlers, "ready_invite_snapshot", return_value=ready)):
            first = handlers._ready_invite_alert_snapshot(1, [101, 202])
            self.assertEqual(first["pending_admin_ids"], ["101", "202"])
            handlers._mark_ready_invite_alert(1, "12345", 101)
            second = handlers._ready_invite_alert_snapshot(1, [101, 202])
            self.assertEqual(second["pending_admin_ids"], ["202"])
            handlers._mark_ready_invite_alert(1, "12345", 202)
            self.assertIsNone(handlers._ready_invite_alert_snapshot(1, [101, 202]))
            next_round = dict(ready, token="12346")
            with patch.object(handlers, "ready_invite_snapshot", return_value=next_round):
                self.assertEqual(
                    handlers._ready_invite_alert_snapshot(1, [101, 202])["pending_admin_ids"],
                    ["101", "202"]
                )

    def test_manual_invite_shows_button_without_sending(self):
        async def scenario():
            message = SimpleNamespace(
                from_user=SimpleNamespace(id=101),
                chat=SimpleNamespace(type="private"),
                answer=AsyncMock(),
            )
            ready = {"slot": 1, "token": "12345", "participants": 21,
                     "collector_nick":"Organizer", "collector_tag":"T88",
                     "filled":True}
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "_run_bot_db",
                               new_callable=AsyncMock,
                               return_value=([ready], {})),
                  patch.object(handlers, "invsel_send", new_callable=AsyncMock) as published):
                await handlers.cmd_invite_all(message, MagicMock())
                self.assertEqual(message.answer.await_count, 1)
                kwargs = message.answer.await_args.kwargs
                button = kwargs["reply_markup"].inline_keyboard[0][0]
                self.assertEqual(button.callback_data, "manual_invite:1:12345")
                published.assert_not_awaited()
        asyncio.run(scenario())

    def test_manual_invite_reports_why_not_ready(self):
        async def scenario():
            message = SimpleNamespace(
                from_user=SimpleNamespace(id=101),
                chat=SimpleNamespace(type="private"),
                answer=AsyncMock(),
            )
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "_run_bot_db",
                               new_callable=AsyncMock,
                               return_value=([], {1: ["Подтверждено спонсоров 13/14",
                                                     "Ожидают проверки чеки: 1"]}))):
                await handlers.cmd_invite_all(message, MagicMock())
                text = message.answer.await_args.args[0]
                self.assertIn("Сбор №1:", text)
                self.assertIn("Подтверждено спонсоров 13/14", text)
                self.assertIn("Пока некого приглашать", text)
        asyncio.run(scenario())

    def test_admin_keyboard_always_shows_manual_invite_in_any_mode(self):
        for ready in (False, True):
            for show_collection_start in (False, True):
                kb = Keyboards.admin_root_keyboard(
                    show_danger_zone=False, show_ready_invite=ready,
                    show_collection_start=show_collection_start,
                )
                labels = [button.text for row in kb.keyboard for button in row]
                self.assertEqual(labels.count("🎮 Пригласить всех в игру"), 1)
                if show_collection_start:
                    self.assertEqual(labels[3], "🎮 Пригласить всех в игру")


if __name__ == "__main__":
    unittest.main()
