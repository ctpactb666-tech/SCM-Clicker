"""Static security regressions for the two-collection Telegram admin UI.

Inspect the parsed handler source without importing aiogram or starting a bot.
These are guardrail tests; full interaction tests are still required.
"""
import ast
from pathlib import Path
import unittest


class TelegramCollectionUiGuardsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = ast.parse(
            (Path(__file__).resolve().parents[1] / "handlers.py").read_text(encoding="utf-8")
        )

    def function(self, name):
        return next(
            item for item in self.module.body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == name
        )

    def test_slot_choice_requires_admin_before_dispatch(self):
        func = self.function("handle_collection_slot_choice")
        self.assertTrue(isinstance(func.body[0], ast.If))
        self.assertIn("not is_admin(callback.from_user.id)", ast.unparse(func.body[0].test))
        code = ast.unparse(func)
        self.assertIn('slot not in (1, 2)', code)
        self.assertIn('collection_two_roster_text', code)
        self.assertIn('split_roster_message(roster)', code)

    def test_complete_and_close_slot_two_require_admin(self):
        code = ast.unparse(self.function("handle_collection_slot_choice"))
        self.assertIn('not is_admin(callback.from_user.id)', code)
        self.assertIn('scm2_confirm:', code)

    def test_admin_slot_callback_rejects_unauthorized_before_db_access(self):
        func = self.function("handle_collection_slot_choice")
        guard = func.body[0]
        self.assertIsInstance(guard, ast.If)
        self.assertIn("not is_admin(callback.from_user.id)", ast.unparse(guard.test))
        self.assertTrue(any(
            isinstance(node, (ast.Return, ast.Raise))
            for statement in guard.body for node in ast.walk(statement)
        ), "Unauthorized callback must stop before dispatch")
        first_db_use = next(
            (i for i, statement in enumerate(func.body)
             if "Database(" in ast.unparse(statement)), None
        )
        if first_db_use is not None:
            self.assertGreater(first_db_use, 0)

    def test_notifications_recheck_all_current_admin_roles(self):
        code = ast.unparse(self.function("notify_collection_two_superadmins"))
        self.assertIn('get_all_admin_ids()', code)
        self.assertIn('is_admin(admin_id)', code)
        self.assertIn('safe_send_message', code)

    def test_only_current_admins_receive_round_two_notices(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        import handlers
        async def scenario():
            with (patch.object(handlers, "get_all_admin_ids", return_value=["111", "222", "333"]),
                  patch.object(handlers, "is_admin", side_effect=lambda uid: uid in (111, 222)),
                  patch.object(handlers, "safe_send_message", new_callable=AsyncMock) as send):
                await handlers.notify_collection_two_superadmins(object(), "Ready", "collection_two_guest_candidates")
            self.assertEqual([call.args[1] for call in send.await_args_list], [111, 222])
        asyncio.run(scenario())

    def test_non_admin_cannot_close_or_finish_either_round(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        import handlers
        async def scenario():
            for slot in (1, 2):
                for action in ("close", "complete"):
                    cb = SimpleNamespace(data=f"collection_slot:{action}:{slot}",
                                         from_user=SimpleNamespace(id=333), answer=AsyncMock())
                    with (patch.object(handlers, "is_admin", return_value=False),
                          patch.object(handlers, "Database") as database):
                        await handlers.handle_collection_slot_choice(cb, SimpleNamespace())
                    database.assert_not_called()
                    self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
