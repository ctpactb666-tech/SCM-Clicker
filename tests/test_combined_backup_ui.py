"""Authorization and Telegram-routing checks for combined ZIP exports."""
import asyncio
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, patch

import handlers


def fake_message(chat_type="private"):
    return SimpleNamespace(
        chat=SimpleNamespace(type=chat_type),
        from_user=SimpleNamespace(id=123456),
        answer=AsyncMock(),
        answer_document=AsyncMock(),
    )


class CombinedExportUIStatus(TestCase):
    def test_non_admin_never_sees_or_generates_sensitive_archive(self):
        message = fake_message()
        with patch.object(handlers, "is_super_admin", return_value=False):
            asyncio.run(handlers.handle_admin_combined_backup_export(message))
        message.answer.assert_not_awaited()
        message.answer_document.assert_not_awaited()

    def test_superadmin_cannot_send_archive_in_group(self):
        message = fake_message(chat_type="supergroup")
        with patch.object(handlers, "is_super_admin", return_value=True):
            asyncio.run(handlers.handle_admin_combined_backup_export(message))
        message.answer.assert_awaited_once()
        message.answer_document.assert_not_awaited()
        self.assertIn("личном", message.answer.await_args.args[0])

    def test_private_superadmin_gets_document(self):
        message = fake_message()
        with (patch.object(handlers, "is_super_admin", return_value=True),
              patch.object(handlers.asyncio, "to_thread",
                           new_callable=AsyncMock,
                           return_value={"bot": {"tables": [{"name": "settings"}]}})):
            asyncio.run(handlers.handle_admin_combined_backup_export(message))
        message.answer_document.assert_awaited_once()
        self.assertIn("НЕ атомарный", message.answer_document.await_args.kwargs["caption"])
        self.assertEqual("None" if False else None,
                         message.answer_document.await_args.kwargs["parse_mode"])

    def test_export_failure_does_not_deliver_partial_archive(self):
        message = fake_message()
        with (patch.object(handlers, "is_super_admin", return_value=True),
              patch.object(handlers.asyncio, "to_thread",
                           new_callable=AsyncMock, side_effect=FileNotFoundError("missing"))):
            asyncio.run(handlers.handle_admin_combined_backup_export(message))
        message.answer_document.assert_not_awaited()
        self.assertIn("не удалось", message.answer.await_args.args[0])


if __name__ == "__main__":
    import unittest
    unittest.main()
