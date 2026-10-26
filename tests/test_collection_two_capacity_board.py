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
        "party_count": 80,
        "chat_id": -100222, "topic_id": 22,
        "donat": {"limit": 1, "occupied": 1, "confirmed": 0, "unconfirmed": 1, "free": 0},
        "ruby": {"limit": 2, "occupied": 1, "confirmed": 0, "unconfirmed": 1, "free": 1},
        "tickets": {"limit": 7, "registered": 7, "pending_topups": 0, "free": 0},
        "guest": {"limit": 1, "confirmed": 0, "candidates": 0, "free": 1},
        "diamonds_registered": 400,
    }


class CollectionTwoCapacityBoardTests(unittest.TestCase):
    def test_board_shows_distinct_roles_and_occupied_pending_places(self):
        result = handlers.format_collection_two_capacity_message(snapshot())
        self.assertIn("СБОР №2", result)
        self.assertIn("Вечеринок: 80", result)
        self.assertIn("Гости: подтверждено 0/1", result)
        self.assertIn("Дилеры: занято 1/1", result)
        self.assertIn("Спонсоры: занято 1/2", result)
        self.assertIn("свободно 1", result)
        self.assertIn("Заявлено алмазов: 400", result)
        self.assertIn("до отправки и подтверждения чека", result)
        with self.assertRaisesRegex(ValueError, "Недопустимый сбор"):
            handlers.format_collection_two_capacity_message(dict(snapshot(), slot=1))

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
        with patch.object(handlers, "Database", return_value=cm):
            result = asyncio.run(handlers.update_collection_two_slots_message(bot))
        self.assertTrue(result)
        bot.send_message.assert_awaited_once()
        self.assertEqual(bot.send_message.await_args.args[0], -100222)
        self.assertEqual(bot.send_message.await_args.kwargs["message_thread_id"], 22)
        bot.delete_message.assert_awaited_once_with(-100222, 70)
        args = db.set_setting.call_args.args
        self.assertEqual(args[0], "collection_two_slots_message")
        self.assertEqual(json.loads(args[1])["message_id"], 88)

    def test_closing_second_round_removes_only_its_board(self):
        bot = SimpleNamespace(send_message=AsyncMock(),delete_message=AsyncMock())
        db = MagicMock()
        db.get_collection_two_capacity.return_value = snapshot(status="finished")
        old = json.dumps({"chat_id":-100222,"topic_id":22,"message_id":88})
        db.get_setting.return_value = old
        db.get_collection_slot.return_value = SimpleNamespace(status="finished")
        cm = MagicMock()
        cm.__enter__.return_value = db
        with patch.object(handlers,"Database",return_value=cm):
            ok = asyncio.run(handlers.update_collection_two_slots_message(bot))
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
