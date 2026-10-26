"""Telegram topup interface never touches legacy participant payment handlers."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import handlers


class SecondTopupUiTests(unittest.TestCase):
    def test_offer_start_requires_superadmin(self):
        async def run():
            cb = SimpleNamespace(
                data="topup_two_offer:456",
                from_user=SimpleNamespace(id=5),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                        answer=AsyncMock()),
                answer=AsyncMock(),
            )
            state = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock(), update_data=AsyncMock())
            with patch.object(handlers, "_threshold_slot_allowed", return_value=False):
                await handlers.collection_two_topup_offer(cb, state)
            state.set_state.assert_not_awaited()
            self.assertIn("Доступ", cb.answer.await_args.args[0])
        asyncio.run(run())

    def test_topup_user_cannot_upload_for_another_user(self):
        async def run():
            cb = SimpleNamespace(
                data="scm2_topup_receipt:12",
                from_user=SimpleNamespace(id=4),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                        answer=AsyncMock()),
                answer=AsyncMock(),
            )
            state = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock(), update_data=AsyncMock())
            db = MagicMock()
            db.get_collection_slot.return_value = SimpleNamespace(status="open")
            db.get_collection_two_topup.return_value = SimpleNamespace(
                user_id=77, status="awaiting_receipt")
            cm = MagicMock()
            cm.__enter__.return_value = db
            with patch.object(handlers, "Database", return_value=cm):
                await handlers.collection_two_topup_receipt_start(cb, state)
            state.set_state.assert_not_awaited()
            self.assertIn("недоступна", cb.answer.await_args.args[0])
        asyncio.run(run())

    def test_admin_receipt_token_remains_bound_to_topup(self):
        from types import SimpleNamespace
        a = SimpleNamespace(id=10, request_key="abc", receipt_file_id="file1")
        b = SimpleNamespace(id=10, request_key="abc", receipt_file_id="file2")
        from database import Database
        self.assertNotEqual(Database.collection_two_topup_token(a),
                            Database.collection_two_topup_token(b))

    def test_incoming_receipt_is_not_automatically_approved(self):
        async def run():
            cb = SimpleNamespace(
                data="scm2_topup_review:yes:12:0011223344556677",
                from_user=SimpleNamespace(id=5),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"), answer=AsyncMock()),
                answer=AsyncMock(), bot=SimpleNamespace(send_message=AsyncMock()),
            )
            with patch.object(handlers, "is_admin", return_value=False):
                await handlers.collection_two_topup_review(cb)
            self.assertIn("Доступ", cb.answer.await_args.args[0])
            cb.bot.send_message.assert_not_awaited()
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
