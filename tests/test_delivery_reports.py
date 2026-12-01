"""Actionable private failure reports, media/text capture and access control."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import SendMessage
import handlers
import delivery_reports as reports


def blocked():
    return TelegramForbiddenError(method=SendMessage(chat_id=1234567, text="x"),
                                  message="Forbidden: bot was blocked by the user")


def missing():
    return TelegramBadRequest(method=SendMessage(chat_id=1234567, text="x"),
                              message="Bad Request: chat not found")


class DeliveryReportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from collections import OrderedDict
        # Independent test recipient history; never reset the production cache.
        isolated = patch('bulk_delivery._unavailable', OrderedDict())
        isolated.start()
        self.addCleanup(isolated.stop)

    async def test_text_failure_is_captured_without_extra_telegram_kwargs(self):
        failures = {}
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=blocked()))
        self.assertFalse(await handlers.send_broadcast_message(
            bot, 1234567, "text", delivery_failures=failures))
        self.assertEqual(failures, {1234567: "blocked"})
        self.assertNotIn("delivery_failures", bot.send_message.await_args.kwargs)
        bot.send_message.assert_awaited_once()

    async def test_media_and_followup_failure_are_not_reported_as_delivered(self):
        for photo in ("photo", None):
            failures = {}
            bot = SimpleNamespace(send_message=AsyncMock(side_effect=missing()),
                                  send_photo=AsyncMock(side_effect=missing() if photo else None))
            self.assertFalse(await handlers.send_broadcast_message(
                bot, 1234567, "text", photo=photo, delivery_failures=failures))
            self.assertEqual(failures, {1234567: "missing"})
        failures = {}
        bot = SimpleNamespace(send_photo=AsyncMock(), send_message=AsyncMock(side_effect=missing()))
        self.assertFalse(await handlers.send_broadcast_message(
            bot, 1234567, "x" * 1025, photo="photo", delivery_failures=failures))
        self.assertEqual(failures, {1234567: "missing"})

    async def test_group_network_and_markup_errors_do_not_claim_user_blocked(self):
        failures = {}
        reports.record_delivery_failure(failures, -100123, blocked())
        reports.record_delivery_failure(failures, 1234567, RuntimeError("timeout"))
        reports.record_delivery_failure(failures, 1234567, RuntimeError("can't parse entities"))
        self.assertEqual(failures, {})

    def report(self):
        return {"token": "abcdef012345", "items": [
            {"user_id": 1234500 + n, "name": "<Мария>", "username": "maria_user" if n == 0 else None,
             "reason": "blocked" if n % 2 == 0 else "missing"} for n in range(7)]}

    def test_pages_have_safe_name_id_profile_links_and_instructions(self):
        text, keys = reports.render_report(9876543, self.report())
        self.assertIn("&lt;Мария&gt;", text)
        self.assertIn("1234500", text)
        self.assertIn("разблокировать SCM Bot", text)
        self.assertIn("Личный чат недоступен", text)
        self.assertNotIn("не зарегистрирован", text)
        self.assertLess(len(text), 4096)
        self.assertEqual(keys.inline_keyboard[0][0].url, "https://t.me/maria_user")
        self.assertEqual(keys.inline_keyboard[1][0].url, "tg://user?id=1234501")
        self.assertEqual(keys.inline_keyboard[-1][0].callback_data,
                         "delivery_report:9876543:abcdef012345:1")
        text, keys = reports.render_report(9876543, self.report(), 1)
        self.assertIn("1234506", text)
        self.assertNotIn("1234500", text)

    async def test_report_sent_privately_only_to_initiating_admin(self):
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(reports, "run_background_db", new_callable=AsyncMock,
                          return_value=self.report()):
            await reports.send_delivery_failure_report(bot, 9876543, {1234500: "blocked"})
        self.assertEqual(bot.send_message.await_args.args[0], 9876543)
        self.assertEqual(bot.send_message.await_args.kwargs["parse_mode"], "HTML")

    async def test_no_report_when_everyone_received_message(self):
        bot = SimpleNamespace(send_message=AsyncMock())
        await reports.send_delivery_failure_report(bot, 9876543, {})
        bot.send_message.assert_not_awaited()

    async def test_telegram_profile_privacy_does_not_hide_report(self):
        error = TelegramBadRequest(method=SendMessage(chat_id=9876543, text="x"),
                                   message="BUTTON_USER_PRIVACY_RESTRICTED")
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=[error, None]))
        with patch.object(reports, "run_background_db", new_callable=AsyncMock,
                          return_value=self.report()):
            await reports.send_delivery_failure_report(bot, 9876543, {1234500: "blocked"})
        self.assertEqual(bot.send_message.await_count, 2)
        self.assertIn("1234501", bot.send_message.await_args.args[1])

    async def test_report_page_requires_owner_and_private_chat(self):
        for actor, chat, is_admin in ((111, 111, True), (9876543, -100123, True),
                                      (9876543, 9876543, False)):
            callback = SimpleNamespace(data="delivery_report:9876543:abcdef012345:1",
                from_user=SimpleNamespace(id=actor), message=SimpleNamespace(chat=SimpleNamespace(id=chat)),
                answer=AsyncMock())
            with (patch.object(handlers, "is_admin", return_value=is_admin),
                  patch.object(handlers, "_run_bot_db", new_callable=AsyncMock) as db):
                await handlers.delivery_report_page(callback)
                db.assert_not_awaited()
                self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
