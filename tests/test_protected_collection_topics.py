"""Protected forum topic permissions: users, channels and anonymous admins."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.enums import ChatMemberStatus
import handlers


class ProtectedTopicTests(unittest.TestCase):
    def setUp(self):
        self.bot = SimpleNamespace(get_chat_member=AsyncMock(return_value=SimpleNamespace(status=ChatMemberStatus.MEMBER)))
        self.handler = AsyncMock(return_value="handled")
        self.message = SimpleNamespace(
            chat=SimpleNamespace(type="supergroup", id=-100222222),
            message_thread_id=22,
            sender_chat=None,
            from_user=SimpleNamespace(id=12345, is_bot=False),
            bot=self.bot,
            message_id=101,
            delete=AsyncMock(),
        )

    async def handle(self):
        return await handlers.PartyTopicCleanMiddleware()(self.handler, self.message, {})

    def test_member_message_deleted_but_admin_allowed(self):
        with (patch.object(handlers, "get_welcome_chat_id", return_value=-100111111),
              patch.object(handlers, "get_welcome_topic_id", return_value=11),
              patch.object(handlers, "get_collection_two_topic", return_value=(-100222222, 22)),
              patch.object(handlers, "is_admin", return_value=False)):
            self.assertIsNone(asyncio.run(self.handle()))
            self.message.delete.assert_awaited_once()
            self.handler.assert_not_awaited()
            self.message.delete.reset_mock()
            self.bot.get_chat_member.return_value = SimpleNamespace(status=ChatMemberStatus.ADMINISTRATOR)
            self.assertEqual(asyncio.run(self.handle()), "handled")
            self.message.delete.assert_not_awaited()

    def test_channel_sender_cannot_bypass_protection(self):
        with (patch.object(handlers, "get_welcome_chat_id", return_value=-100111111),
              patch.object(handlers, "get_welcome_topic_id", return_value=11),
              patch.object(handlers, "get_collection_two_topic", return_value=(-100222222, 22))):
            self.message.sender_chat = SimpleNamespace(id=-100999999)
            self.assertIsNone(asyncio.run(self.handle()))
            self.message.delete.assert_awaited_once()
            self.handler.assert_not_awaited()
            self.message.delete.reset_mock()
            self.message.sender_chat = SimpleNamespace(id=-100222222)
            self.assertEqual(asyncio.run(self.handle()), "handled")
            self.message.delete.assert_not_awaited()

    def test_missing_topic_does_not_block_whole_group(self):
        with (patch.object(handlers, "get_welcome_chat_id", return_value=-100222222),
              patch.object(handlers, "get_welcome_topic_id", return_value=None),
              patch.object(handlers, "get_collection_two_topic", return_value=(None, None))):
            self.message.message_thread_id = None
            self.assertEqual(asyncio.run(self.handle()), "handled")
            self.message.delete.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
