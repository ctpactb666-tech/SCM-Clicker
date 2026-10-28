"""Public SCM Party errors must never be sent to the full Telegram group.

Static/AST regression tests: no Telegram token or live chat is needed.
"""
import ast
import unittest
from pathlib import Path


HANDLERS = (Path(__file__).resolve().parents[1] / "handlers.py").read_text(
    encoding="utf-8"
)


def function_source(name):
    tree = ast.parse(HANDLERS)
    fn = next(
        n for n in tree.body
        if isinstance(n, ast.AsyncFunctionDef) and n.name == name
    )
    return ast.get_source_segment(HANDLERS, fn)


class TestNoPublicGroupErrorMessages(unittest.TestCase):
    def test_global_handler_only_sends_text_message_in_private(self):
        src = function_source("error_handler")
        self.assertIn('chat_type == "private"', src)
        self.assertIn("if callback is not None:", src)
        self.assertIn("await safe_callback_answer(", src)
        self.assertIn("if expired_callback:", src)
        self.assertIn("SCM_UNHANDLED_UPDATE", src)
        self.assertIn("SCM_EXPIRED_CALLBACK", src)
        # No group reply: group messages must never get an error bubble.
        self.assertNotIn('message.chat.type in ("group", "supergroup")', src)
        self.assertEqual(src.count("await message.answer("), 1)

    def test_full_sponsors_only_has_correct_announcement(self):
        src = function_source("maybe_trigger_auto_randomizer")
        self.assertIn("max_d <= 0 and max_r <= 0", src)
        self.assertIn("active_roles =", src)
        self.assertIn("group_roles =", src)
        self.assertIn('"СПОНСОРОВ"', src)
        self.assertIn("Все места {group_roles} заполнены", src)

    def test_successful_board_publication_handles_db_pointer_errors(self):
        src = function_source("update_party_slots_message")
        self.assertIn("SCM_BOARD_POINTER_SAVE_FAILED", src)
        self.assertIn("return False", src)

    def test_daily_checkin_uses_safe_callback(self):
        src = function_source("handle_daily_checkin")
        self.assertNotIn("await callback.answer(", src)
        self.assertIn("await safe_callback_answer(callback,", src)


if __name__ == "__main__":
    unittest.main()
