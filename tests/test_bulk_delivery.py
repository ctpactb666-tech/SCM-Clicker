import unittest
import tempfile
from pathlib import Path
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
        self.assertEqual(bot.send_message.await_count,1);self.assertEqual(failures,{123:'cached_blocked'})
        bulk_delivery.clear_failure(123);bot.send_message.side_effect=None
        self.assertTrue(await handlers.safe_send_message(bot,123,'after start'))
        self.assertEqual(bot.send_message.await_count,2)

    async def test_unknown_chat_retained_until_contact_and_group_chats_never_cached(self):
        error=TelegramBadRequest(self.method,'chat not found')
        bulk_delivery.remember_failure(123,error)
        self.assertEqual(bulk_delivery.known_failure(123),'missing')
        bulk_delivery.clear_failure(123)
        self.assertIsNone(bulk_delivery.known_failure(123))
        self.assertIsNone(bulk_delivery.remember_failure(-100,error))
        self.assertIsNone(bulk_delivery.remember_failure(123,TimeoutError('network')))
        self.assertIsNone(bulk_delivery.remember_failure(123,TelegramBadRequest(self.method,"can't parse entities")))

    async def test_unblock_update_clears_cache_without_start(self):
        bulk_delivery.remember_failure(123, TelegramForbiddenError(self.method,'bot was blocked by the user'))
        event=SimpleNamespace(chat=SimpleNamespace(id=123,type='private'),new_chat_member=SimpleNamespace(status='member'))
        await handlers.private_bot_membership_changed(event)
        self.assertIsNone(bulk_delivery.known_failure(123))

    def test_broadcast_counts_unique_telegram_accounts(self):
        rows=[SimpleNamespace(user_id=uid) for uid in (1234567,-1234567,-3,1234567,7654321)]
        self.assertEqual(handlers.broadcast_recipient_ids(rows),[1234567,7654321])

    async def test_deactivated_account_has_separate_reason(self):
        bot=SimpleNamespace(send_message=AsyncMock(side_effect=TelegramForbiddenError(self.method,'user is deactivated')))
        failures={}
        self.assertFalse(await handlers.send_broadcast_message(bot,123,'test',delivery_failures=failures))
        self.assertEqual(failures,{123:'deactivated'})
        self.assertFalse(await handlers.send_broadcast_message(bot,123,'again',delivery_failures=failures))
        self.assertEqual(failures,{123:'cached_deactivated'})
        bot.send_message.assert_awaited_once()

    async def test_flood_wait_still_retries_and_is_not_blacklisted(self):
        bot=SimpleNamespace(send_message=AsyncMock(side_effect=[TelegramRetryAfter(self.method,'Flood',retry_after=1),None]))
        with patch('handlers.asyncio.sleep',new=AsyncMock()):
            self.assertTrue(await handlers.safe_send_message(bot,123,'test'))
        self.assertEqual(bot.send_message.await_count,2);self.assertIsNone(bulk_delivery.known_failure(123))

    def test_cache_survives_restart_and_contact_clears_persisted_status(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'cache.json'
            try:
                bulk_delivery.load_cache(path)
                bulk_delivery.remember_failure(123, TelegramForbiddenError(self.method,'bot was blocked by the user'))
                bulk_delivery.flush_cache()
                bulk_delivery._unavailable.clear()
                bulk_delivery.load_cache(path)
                self.assertEqual(bulk_delivery.known_failure(123),'blocked')
                bulk_delivery.clear_failure(123)
                bulk_delivery.flush_cache()
                bulk_delivery.load_cache(path)
                self.assertIsNone(bulk_delivery.known_failure(123))
            finally:
                bulk_delivery._store = None
                bulk_delivery._dirty = False

    def test_large_recipient_list_retains_suppression_across_restart(self):
        error = TelegramForbiddenError(self.method, 'bot was blocked by the user')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'cache.json'
            try:
                bulk_delivery.load_cache(path)
                for uid in range(100000, 105000):
                    bulk_delivery.remember_failure(uid, error)
                bulk_delivery.flush_cache()
                bulk_delivery._unavailable.clear()
                bulk_delivery.load_cache(path)
                self.assertEqual(len(bulk_delivery._unavailable), 5000)
                self.assertTrue(all(bulk_delivery.skipped_delivery(None, uid) for uid in range(100000, 105000)))
                bulk_delivery.clear_failure(100000)
                self.assertFalse(bulk_delivery.skipped_delivery(None, 100000))
                self.assertTrue(bulk_delivery.skipped_delivery(None, 100001))
            finally:
                bulk_delivery._unavailable.clear()
                bulk_delivery._store = None
                bulk_delivery._dirty = False
