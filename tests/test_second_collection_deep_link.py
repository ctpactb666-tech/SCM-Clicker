"""Regression for the second collection deep-link and old generic links."""
import asyncio
import inspect
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import handlers


class SecondCollectionDeepLinkTests(unittest.TestCase):
    def test_second_link_opens_only_second_collection_callback(self):
        msg = SimpleNamespace(answer=AsyncMock())
        asyncio.run(handlers.show_start_join_options(msg, None, "join2"))
        msg.answer.assert_awaited_once()
        markup = msg.answer.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, "scm_choose:2")

    def test_old_generic_link_shows_both_collections(self):
        msg = SimpleNamespace(answer=AsyncMock())
        with patch.object(handlers, "handle_join_button", new_callable=AsyncMock) as selector:
            asyncio.run(handlers.show_start_join_options(msg, None, "join"))
        selector.assert_awaited_once_with(msg, None)

    def test_second_wizard_announcements_link_to_second_collection(self):
        publish = inspect.getsource(handlers.publish_collection_two_from_wizard)
        self.assertIn("start=join2", publish)
        self.assertNotIn("start=join\"", publish)
        start = inspect.getsource(handlers.cmd_start)
        self.assertIn('("join", "join2")', start)
        self.assertNotIn("await process_join(message, state)", start)


if __name__ == "__main__":
    unittest.main()
