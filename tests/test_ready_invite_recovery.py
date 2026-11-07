"""Ready collection action must reach every admin, with one-time publication.

All operations use fakes; no production Telegram messages or database writes.
"""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import handlers
from collector_ready import invite_readiness_problems, ready_invite_snapshot
from models import ParticipantRole


READY = {"slot": 1, "token": "101", "collector_nick": "Lead",
         "collector_tag": "T-1", "participants": 21}


class FakeDB:
    def __init__(self):
        self.data = {}
        self.paid = [
            SimpleNamespace(role=ParticipantRole.DONAT, paid=True, approved_at=1, tickets=10)
            for _ in range(7)
        ] + [
            SimpleNamespace(role=ParticipantRole.RUBY, paid=True, approved_at=1, tickets=0)
            for _ in range(14)
        ]
        self.pending = []
        self.open = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get_setting(self, name, default=""):
        defaults = {
            "max_donat": "7", "max_ruby": "14", "max_tickets": "70",
            "guest_admission_mode": "none", "max_guest": "0"
        }
        return self.data.get(name, defaults.get(name, default))

    def set_setting(self, name, value):
        self.data[name] = value

    def is_collection_roster_open(self, slot):
        return self.open if slot == 1 else False

    def get_current_collection_roster(self, slot):
        return self.paid if slot == 1 else []

    def get_pending_receipts(self):
        return self.pending


async def direct_db(fn, *args):
    return fn(*args)


class ReadyInviteRecoveryTests(unittest.TestCase):
    def test_occupied_board_does_not_mean_every_receipt_is_approved(self):
        db = FakeDB()
        with patch("collector_ready.configured_collector",
                   return_value={"nick": "Lead", "tag": "T-1"}), \
             patch("collector_ready.collector_round_token", return_value="101"):
            self.assertEqual(ready_invite_snapshot(db, 1)["participants"], 21)
            self.assertEqual(invite_readiness_problems(db, 1), [])
            db.pending = [object()]
            self.assertIsNone(ready_invite_snapshot(db, 1))
            self.assertIn("Есть чеки на проверке: 1.",
                          invite_readiness_problems(db, 1))

    def test_manually_confirmed_full_guest_roster_is_ready_without_lottery_marker(self):
        db = FakeDB()
        db.data.update(max_guest="2", guest_admission_mode="random", randomizer_triggered="0")
        guests = [SimpleNamespace(role=ParticipantRole.GUEST) for _ in range(2)]
        db.paid.extend(guests)
        with patch("collector_ready.configured_collector", return_value={"nick": "Lead", "tag": "T-1"}), \
             patch("collector_ready.collector_round_token", return_value="101"):
            self.assertEqual(ready_invite_snapshot(db, 1)["participants"], 23)
            self.assertEqual(invite_readiness_problems(db, 1), [])
            db.paid.pop()
            self.assertIsNone(ready_invite_snapshot(db, 1))
            self.assertTrue(any("Рандомайзер" in reason for reason in invite_readiness_problems(db, 1)))
            # Explicit completion with fewer candidates is still accepted.
            db.data["randomizer_triggered"] = "1"
            self.assertEqual(ready_invite_snapshot(db, 1)["participants"], 22)

    def test_missing_collector_has_explicit_reason(self):
        db = FakeDB()
        with patch("collector_ready.configured_collector", return_value=None):
            self.assertIn(
                "Не сохранены игровой ник и тег собирателя",
                invite_readiness_problems(db, 1)[0]
            )

    def test_watchdog_retries_only_the_admin_who_did_not_receive_message(self):
        db = FakeDB()
        calls = []

        async def send(uid, *args, **kwargs):
            calls.append(uid)
            if uid == 202:
                raise RuntimeError("User did not start bot")

        async def stop_after_first_cycle(interval):
            raise asyncio.CancelledError()

        def ready(db_arg, slot):
            return READY if slot == 1 else None

        async def run_once():
            with patch.object(handlers, "Database", return_value=db), \
                 patch.object(handlers, "ready_invite_snapshot", side_effect=ready), \
                 patch.object(handlers, "get_all_admin_ids", return_value=["101", "202"]), \
                 patch.object(handlers, "_run_bot_db", side_effect=direct_db), \
                 patch.object(handlers.asyncio, "sleep", side_effect=stop_after_first_cycle), \
                 patch.dict(handlers._ready_invite_failed_dm_at, {}, clear=True):
                bot = SimpleNamespace(send_message=send)
                with self.assertRaises(asyncio.CancelledError):
                    await handlers.collector_ready_invite_watchdog(bot)
                self.assertEqual(calls, [101, 202])
                self.assertEqual(db.get_setting(
                    "collection_ready_invite_alert_1_101"), "101")
                self.assertEqual(db.get_setting(
                    "collection_ready_invite_alert_1_202"), "")
                calls.clear()
                # A failed DM is throttled for 120s, while successful admins are never resent.
                with self.assertRaises(asyncio.CancelledError):
                    await handlers.collector_ready_invite_watchdog(bot)
                self.assertEqual(calls, [])
                handlers._ready_invite_failed_dm_at[(1, "101", "202")] -= 121
                with self.assertRaises(asyncio.CancelledError):
                    await handlers.collector_ready_invite_watchdog(bot)
                self.assertEqual(calls, [202])
        asyncio.run(run_once())

    def test_invite1_resends_only_button_for_ready_slot1(self):
        db = FakeDB()
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=101),
            chat=SimpleNamespace(type="private"),
            text="/invite1",
            answer=AsyncMock(),
        )
        with patch.object(handlers, "Database", return_value=db), \
             patch.object(handlers, "manual_invite_snapshot",
                          side_effect=lambda db,slot: dict(READY,filled=True) if slot == 1 else None), \
             patch.object(handlers, "is_admin", return_value=True), \
             patch.object(handlers, "_run_bot_db", side_effect=direct_db):
            asyncio.run(handlers.cmd_invite_all(message, None))
        message.answer.assert_awaited_once()
        markup = message.answer.await_args.kwargs["reply_markup"]
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertEqual(callbacks, ["manual_invite:1:101"])

    def test_invite1_reports_real_blocker_and_never_sends_invites(self):
        db = FakeDB()
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=101),
            chat=SimpleNamespace(type="private"),
            text="/invite1",
            answer=AsyncMock(),
        )
        with patch.object(handlers, "Database", return_value=db), \
             patch.object(handlers, "manual_invite_snapshot", return_value=None), \
             patch.object(handlers, "ready_invite_blockers",
                          return_value=["Есть чеки на проверке: 1."]), \
             patch.object(handlers, "is_admin", return_value=True), \
             patch.object(handlers, "_run_bot_db", side_effect=direct_db):
            asyncio.run(handlers.cmd_invite_all(message, None))
        self.assertIn("Есть чеки на проверке", message.answer.await_args.args[0])
        self.assertIn("Приглашения пока НЕ отправлялись", message.answer.await_args.args[0])
        self.assertNotIn("reply_markup", message.answer.await_args.kwargs)

    def test_admin_root_reveals_manual_shortcut_before_capacity_is_full(self):
        from keyboards import Keyboards
        with_ready = Keyboards.admin_root_keyboard(False, show_ready_invite=True)
        without = Keyboards.admin_root_keyboard(False, show_ready_invite=False)
        labels = lambda kb: [button.text for row in kb.keyboard for button in row]
        self.assertIn("🎮 Пригласить всех в игру", labels(with_ready))
        self.assertEqual(labels(without).count("🎮 Пригласить всех в игру"), 1)


if __name__ == "__main__":
    unittest.main()
