import unittest
from unittest.mock import AsyncMock,patch
from types import SimpleNamespace
from aiogram.exceptions import TelegramForbiddenError,TelegramBadRequest,TelegramRetryAfter
from aiogram.methods import SendMessage
import bulk_delivery
import handlers

class BulkDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        bulk_delivery._unavailable.clear()
        self.method=SendMessage(chat_id=123,text='test')

    async def test_permanent_failure_is_cached_reported_and_retry_resumes_after_contact(self):
        bot=SimpleNamespace(send_message=AsyncMock(side_effect=TelegramForbiddenError(self.method,'bot was blocked by the user')))
        failures={}
        self.assertFalse(await handlers.safe_send_message(bot,123,'test',delivery_failures=failures))
        self.assertFalse(await handlers.safe_send_message(bot,123,'again',delivery_failures=failures))
        self.assertEqual(bot.send_message.await_count,1);self.assertEqual(failures,{123:'blocked'})
        bulk_delivery.clear_failure(123);bot.send_message.side_effect=None
        self.assertTrue(await handlers.safe_send_message(bot,123,'after start'))
        self.assertEqual(bot.send_message.await_count,2)

    async def test_unknown_chat_expiry_and_group_chats_never_cached(self):
        error=TelegramBadRequest(self.method,'chat not found')
        with patch('bulk_delivery.time.monotonic',return_value=1):bulk_delivery.remember_failure(123,error)
        with patch('bulk_delivery.time.monotonic',return_value=22000):self.assertIsNone(bulk_delivery.known_failure(123))
        self.assertIsNone(bulk_delivery.remember_failure(-100,error))
        self.assertIsNone(bulk_delivery.remember_failure(123,TimeoutError('network')))
        self.assertIsNone(bulk_delivery.remember_failure(123,TelegramBadRequest(self.method,"can't parse entities")))

    async def test_flood_wait_still_retries_and_is_not_blacklisted(self):
        bot=SimpleNamespace(send_message=AsyncMock(side_effect=[TelegramRetryAfter(self.method,'Flood',retry_after=1),None]))
        with patch('handlers.asyncio.sleep',new=AsyncMock()):
            self.assertTrue(await handlers.safe_send_message(bot,123,'test'))
        self.assertEqual(bot.send_message.await_count,2);self.assertIsNone(bulk_delivery.known_failure(123))
