"""Regression tests: Telegram callback user identity in admin-warning acceptance."""
import ast
import asyncio
import copy
import unittest
from pathlib import Path
from types import SimpleNamespace


SOURCE_FILE = Path(__file__).resolve().parents[1] / "handlers.py"


def _load_ack_handler(globals_dict):
    tree = ast.parse(SOURCE_FILE.read_text(encoding="utf-8"))
    node = copy.deepcopy(next(
        item for item in tree.body
        if isinstance(item, ast.AsyncFunctionDef) and item.name == "admin_warning_ack"
    ))
    node.decorator_list = []
    body = ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[]))
    namespace = {"CallbackQuery": object, **globals_dict}
    exec(compile(body, str(SOURCE_FILE), "exec"), namespace)
    return namespace["admin_warning_ack"]


class FakeBotMessage:
    def __init__(self):
        self.from_user = SimpleNamespace(id=8894256987, is_bot=True)
        self.deleted = False

    async def delete(self):
        self.deleted = True

    def model_copy(self, *, update):
        clone = FakeBotMessage()
        clone.from_user = update["from_user"]
        return clone


class FakeCallback:
    def __init__(self, user_id):
        self.from_user = SimpleNamespace(id=user_id, is_bot=False)
        self.message = FakeBotMessage()
        self.answers = []

    async def answer(self, text=None, *, show_alert=False):
        self.answers.append((text, show_alert))


class TestAdminWarningIdentity(unittest.TestCase):
    def test_admin_identity_comes_from_callback_not_bot_message(self):
        marked = []
        panel_users = []

        async def show_panel(message):
            panel_users.append(message.from_user.id)

        handler = _load_ack_handler({
            "is_admin": lambda user_id: user_id == 12345,
            "_mark_admin_warning_seen": marked.append,
            "show_admin_panel": show_panel,
        })
        cb = FakeCallback(12345)
        asyncio.run(handler(cb))

        self.assertEqual(marked, [12345])
        self.assertEqual(panel_users, [12345])
        self.assertTrue(cb.message.deleted)
        self.assertEqual(cb.answers, [(None, False)])

    def test_ordinary_user_cannot_acknowledge_admin_warning(self):
        marked = []
        panel_users = []

        async def show_panel(message):
            panel_users.append(message.from_user.id)

        handler = _load_ack_handler({
            "is_admin": lambda user_id: False,
            "_mark_admin_warning_seen": marked.append,
            "show_admin_panel": show_panel,
        })
        cb = FakeCallback(98765)
        asyncio.run(handler(cb))

        self.assertEqual(marked, [])
        self.assertEqual(panel_users, [])
        self.assertEqual(cb.answers, [("⛔ Доступ запрещен", True)])


if __name__ == "__main__":
    unittest.main()
