"""Ensure scheduled slot-2 announcement uses literal text and correct topic."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import collection_scheduler


class ScheduledAnnouncementTests(unittest.TestCase):
    def test_announcement_is_plain_text_in_second_topic(self):
        db = MagicMock()
        db.auto_open_collection_two_if_due.return_value = (-100555000, 222)
        db.get_collection_two_announcement.return_value = "Оплата: 100_руб [проверка] *важно*"
        db.get_collection_two_time.return_value = "21:00"
        ctx = MagicMock()
        ctx.__enter__.return_value = db
        bot = SimpleNamespace(send_message=AsyncMock())

        async def stop_after_one(_):
            raise asyncio.CancelledError()

        async def run():
            with patch.object(collection_scheduler, "Database", return_value=ctx), \
                 patch.object(collection_scheduler.asyncio, "sleep", side_effect=stop_after_one):
                await collection_scheduler.collection_two_auto_open_watchdog(bot, 1)

        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(run())
        bot.send_message.assert_awaited_once()
        kwargs = bot.send_message.await_args.kwargs
        self.assertEqual(kwargs["chat_id"], -100555000)
        self.assertEqual(kwargs["message_thread_id"], 222)
        self.assertIsNone(kwargs["parse_mode"])
        self.assertIn("100_руб [проверка] *важно*", kwargs["text"])
        self.assertIn("21:00", kwargs["text"])

    def test_no_announcement_when_not_due(self):
        db = MagicMock()
        db.auto_open_collection_two_if_due.return_value = None
        ctx = MagicMock()
        ctx.__enter__.return_value = db
        bot = SimpleNamespace(send_message=AsyncMock())

        async def stop_after_one(_):
            raise asyncio.CancelledError()

        async def run():
            with patch.object(collection_scheduler, "Database", return_value=ctx), \
                 patch.object(collection_scheduler.asyncio, "sleep", side_effect=stop_after_one):
                await collection_scheduler.collection_two_auto_open_watchdog(bot, 1)

        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(run())
        bot.send_message.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
