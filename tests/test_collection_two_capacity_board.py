"""Slot-two public seat board: one place per dealer/sponsor, not per diamond."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


def snapshot(status="open"):
    return {
        "slot": 2, "status": status,
        "chat_id": -100222, "topic_id": 22,
        "donat": {"limit": 1, "occupied": 1, "confirmed": 0, "unconfirmed": 1, "free": 0},
        "ruby": {"limit": 2, "occupied": 1, "confirmed": 0, "unconfirmed": 1, "free": 1},
        "tickets": {"limit": 7, "registered": 7, "confirmed": 0, "pending_registrations": 7, "pending_topups": 0, "free": 0},
        "guest": {"limit": 1, "confirmed": 0, "candidates": 0, "free": 1},
        "diamonds_registered": 400,
    }


class CollectionTwoCapacityBoardTests(unittest.TestCase):
    def test_board_shows_distinct_roles_and_occupied_pending_places(self):
        result = handlers.format_collection_two_capacity_message(snapshot())
        self.assertIn("СБОР №2", result)
        self.assertIn("*Дилеры:* 1/1 (мест нет)", result)
        self.assertIn("*Билетов по чекам:* 7/7 (билетов нет)", result)
        self.assertIn("*Спонсоры:* 1/2 (осталось 1)", result)
        self.assertIn("*Гости:* 0/1 (осталось 1)", result)
        self.assertIn("*На проверке:* 7", result)
        self.assertNotIn("Заявлено алмазов", result)
        self.assertNotIn("резервируется", result)
        with self.assertRaisesRegex(ValueError, "Недопустимый сбор"):
            handlers.format_collection_two_capacity_message(dict(snapshot(), slot=1))

    def test_second_board_displays_own_party_count_without_primary_settings(self):
        board = snapshot()
        board["party_count"] = 80
        text = handlers.format_collection_two_capacity_message(board)
        self.assertIn("*Вечеринок:* 80", text)
        board["party_count"] = 0
        self.assertNotIn("Вечеринок", handlers.format_collection_two_capacity_message(board))

    def test_no_guest_quota_hides_guest_row(self):
        board = snapshot()
        board["guest"] = {"limit": 0, "confirmed": 0, "candidates": 0, "free": 0}
        board["donat"] = {
            "limit": 14, "occupied": 0, "confirmed": 0, "unconfirmed": 0, "free": 14,
        }
        board["ruby"] = {
            "limit": 6, "occupied": 0, "confirmed": 0, "unconfirmed": 0, "free": 6,
        }
        board["tickets"] = {
            "limit": 70, "registered": 0, "pending_topups": 0, "free": 70,
        }
        result = handlers.format_collection_two_capacity_message(board)
        self.assertIn("*Дилеры:* 0/14 (осталось 14)", result)
        self.assertIn("*Билетов по чекам:* 0/70 (осталось 70)", result)
        self.assertIn("*Спонсоры:* 0/6 (осталось 6)", result)
        self.assertNotIn("Гости", result)

    def test_live_one_sponsor_no_guests_matches_primary_short_style(self):
        board = snapshot()
        board["donat"] = {
            "limit": 14, "occupied": 0, "confirmed": 0, "unconfirmed": 0, "free": 14,
        }
        board["tickets"] = {
            "limit": 70, "registered": 0, "pending_topups": 0, "free": 70,
        }
        board["ruby"] = {
            "limit": 6, "occupied": 1, "confirmed": 1, "unconfirmed": 0, "free": 5,
        }
        board["guest"] = {"limit": 0, "confirmed": 0, "candidates": 0, "free": 0}
        board["diamonds_registered"] = 400
        self.assertEqual(
            handlers.format_collection_two_capacity_message(board),
            "\n".join((
                "📊 *СВОБОДНЫЕ МЕСТА SCM PARTY — СБОР №2* 📊",
                "━━━━━━━━━━━━━━━━━━━━━━",
                "",
                "💰 *Дилеры:* 0/14 (осталось 14)",
                "🎫 *Билетов по чекам:* 0/70 (осталось 70)",
                "✅ *Билетов подтверждено:* 0",
                "💎 *Спонсоры:* 1/6 (осталось 5)",
            )),
        )

    def test_submitted_topup_receipts_are_counted_without_unsubmitted_requests(self):
        board = snapshot()
        board["tickets"] = {
            "limit": 7, "registered": 6, "confirmed": 4,
            "pending_registrations": 0, "pending_topups": 2, "free": 1,
        }
        result = handlers.format_collection_two_capacity_message(board)
        self.assertIn("*Билетов по чекам:* 6/7 (осталось 1)", result)
        self.assertIn("*На проверке:* 2", result)
        self.assertIn("докупки: 2", result)
        self.assertIn("*Билетов подтверждено:* 4", result)

    def test_zero_capacity_role_is_hidden_like_first_collection(self):
        board = snapshot()
        board["donat"] = {
            "limit": 0, "occupied": 0, "confirmed": 0, "unconfirmed": 0, "free": 0,
        }
        board["ruby"] = {
            "limit": 0, "occupied": 0, "confirmed": 0, "unconfirmed": 0, "free": 0,
        }
        result = handlers.format_collection_two_capacity_message(board)
        self.assertNotIn("Дилеры", result)
        self.assertNotIn("Билетов", result)
        self.assertNotIn("Спонсоры", result)
        self.assertIn("*Гости:*", result)

    def test_publishes_to_second_topic_only_and_removes_previous_board(self):
        bot = SimpleNamespace(
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=88)),
            delete_message=AsyncMock(),
        )
        db = MagicMock()
        db.get_collection_two_capacity.return_value = snapshot()
        db.get_collection_slot.return_value = SimpleNamespace(
            status="open", chat_id=-100222, topic_id=22,
        )
        db.get_setting.return_value = json.dumps({
            "chat_id": -100222, "topic_id": 22, "message_id": 70,
        })
        cm = MagicMock()
        cm.__enter__.return_value = db
        with (patch.object(handlers, "Database", return_value=cm),
              patch.object(handlers, "refresh_scm_main_announcement",
                           new_callable=AsyncMock) as refresh):
            result = asyncio.run(handlers.update_collection_two_slots_message(bot))
        refresh.assert_awaited_once_with(bot)
        self.assertTrue(result)
        bot.send_message.assert_awaited_once()
        self.assertEqual(bot.send_message.await_args.args[0], -100222)
        self.assertEqual(bot.send_message.await_args.kwargs["message_thread_id"], 22)
        self.assertEqual(bot.send_message.await_args.kwargs["parse_mode"], "Markdown")
        bot.delete_message.assert_awaited_once_with(-100222, 70)
        args = db.set_setting.call_args.args
        self.assertEqual(args[0], "collection_two_slots_message")
        self.assertEqual(json.loads(args[1])["message_id"], 88)

    def test_existing_public_board_is_edited_after_sponsor_leaves(self):
        before = snapshot()
        before["ruby"] = {
            "limit": 6, "occupied": 5, "confirmed": 5,
            "unconfirmed": 0, "free": 1,
        }
        bot = SimpleNamespace(
            edit_message_text=AsyncMock(),
            send_message=AsyncMock(),
            delete_message=AsyncMock(),
        )
        db = MagicMock()
        db.get_collection_two_capacity.return_value = before
        db.get_setting.return_value = json.dumps({
            "chat_id": -100222, "topic_id": 22, "message_id": 80,
        })
        cm = MagicMock()
        cm.__enter__.return_value = db
        with (patch.object(handlers, "Database", return_value=cm),
              patch.object(handlers, "refresh_scm_main_announcement",
                           new_callable=AsyncMock) as refresh):
            ok = asyncio.run(handlers.update_collection_two_slots_message(bot))
        self.assertTrue(ok)
        edit = bot.edit_message_text.await_args.kwargs
        self.assertEqual(edit["chat_id"], -100222)
        self.assertEqual(edit["message_id"], 80)
        self.assertIn("*Спонсоры:* 5/6 (осталось 1)", edit["text"])
        bot.send_message.assert_not_awaited()
        bot.delete_message.assert_not_awaited()
        db.set_setting.assert_not_called()
        refresh.assert_awaited_once_with(bot)

    def test_closing_second_round_removes_only_its_board(self):
        bot = SimpleNamespace(send_message=AsyncMock(),delete_message=AsyncMock())
        db = MagicMock()
        db.get_collection_two_capacity.return_value = snapshot(status="finished")
        old = json.dumps({"chat_id":-100222,"topic_id":22,"message_id":88})
        db.get_setting.return_value = old
        db.get_collection_slot.return_value = SimpleNamespace(status="finished")
        cm = MagicMock()
        cm.__enter__.return_value = db
        with (patch.object(handlers, "Database", return_value=cm),
              patch.object(handlers, "refresh_scm_main_announcement",
                           new_callable=AsyncMock) as refresh):
            ok = asyncio.run(handlers.update_collection_two_slots_message(bot))
        refresh.assert_awaited_once_with(bot)
        self.assertTrue(ok)
        bot.delete_message.assert_awaited_once_with(-100222,88)
        bot.send_message.assert_not_awaited()
        db.set_setting.assert_called_once_with("collection_two_slots_message","")

    def test_failed_telegram_post_never_changes_persisted_board(self):
        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=RuntimeError("Telegram unavailable")),
            delete_message=AsyncMock(),
        )
        db = MagicMock()
        db.get_collection_two_capacity.return_value = snapshot()
        db.get_setting.return_value = ""
        cm = MagicMock()
        cm.__enter__.return_value = db
        with patch.object(handlers, "Database", return_value=cm):
            ok = asyncio.run(handlers.update_collection_two_slots_message(bot))
        self.assertFalse(ok)
        db.set_setting.assert_not_called()
        bot.delete_message.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
