"""Auto-open admin screen must explain draft requirement and protect existing rounds."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


class CollectionTwoAutoSetupTests(unittest.TestCase):
    def _show(self, status, enabled, start="20:00", tariffs=None):
        if tariffs is None:
            tariffs = {"ticket_price": 100, "ruby_price": 50}
        db = MagicMock()
        db.get_collection_two_auto_open.return_value = enabled
        db.get_collection_two_time.return_value = start
        db.get_collection_two_tariffs.return_value = tariffs
        db.get_collection_slot.return_value = SimpleNamespace(
            status=status, chat_id=-1001111, topic_id=222
        )
        cb = SimpleNamespace(
            from_user=SimpleNamespace(id=123),
            message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                    answer=AsyncMock()),
            answer=AsyncMock(),
        )
        ctx = MagicMock()
        ctx.__enter__.return_value = db
        with patch.object(handlers, "Database", return_value=ctx), \
             patch.object(handlers, "is_admin", return_value=True):
            asyncio.run(handlers.collection_two_auto_open_menu(cb))
        msg_args, msg_kwargs = cb.message.answer.await_args
        buttons = [b.callback_data for row in msg_kwargs["reply_markup"].inline_keyboard
                   for b in row]
        return msg_args[0], buttons

    def test_closed_collection_requires_draft_even_if_toggle_enabled(self):
        text, buttons = self._show("closed", True)
        self.assertIn("«Подготовка»", text)
        self.assertIn("НЕ открывает", text)
        self.assertIn("scm2_status:draft", buttons)
        self.assertNotIn("Готов к открытию", text)

    def test_ready_draft_shows_clear_status(self):
        text, buttons = self._show("draft", True)
        self.assertIn("Готов к открытию", text)
        self.assertNotIn("scm2_status:draft", buttons)
        self.assertIn("collection_two_status_menu", buttons)

    def test_no_time_must_not_be_described_as_ready(self):
        text, _ = self._show("draft", True, start=None)
        self.assertNotIn("Готов к открытию", text)


if __name__ == "__main__":
    unittest.main()
