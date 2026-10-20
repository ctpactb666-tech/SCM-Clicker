"""The subscription gate must not grant access when Telegram membership lookup fails."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import utils


class SubscriptionGateTests(unittest.TestCase):
    def setUp(self):
        utils._subscription_cache.clear()

    def test_telegram_failure_is_not_treated_as_subscribed(self):
        fake_db = MagicMock()
        fake_db.__enter__.return_value.get_participant.return_value = None
        bot = SimpleNamespace(get_chat_member=AsyncMock(side_effect=TimeoutError("network unavailable")))
        with (patch.object(utils, "is_admin", return_value=False),
              patch("database.Database", return_value=fake_db),
              patch.object(utils, "config", create=True)):
            # Explicit chat id bypasses no authentication check: the membership
            # request still must succeed.
            from config import config
            with patch.object(config, "CHECK_SUBSCRIPTION", True):
                subscribed, reason = asyncio.run(utils.check_subscription(bot, 777, chat_id=-100123456789))
        self.assertFalse(subscribed)
        self.assertIn("не удалось проверить", reason)
        bot.get_chat_member.assert_awaited_once()

    def test_missing_invite_link_does_not_create_invalid_telegram_button(self):
        fake_db = MagicMock()
        fake_db.__enter__.return_value.get_setting.return_value = ""
        answer = AsyncMock()
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=87654321),
            bot=SimpleNamespace(),
            answer=answer,
        )
        called = []
        @utils.require_subscription
        async def protected(msg):
            called.append(True)
        with (patch("database.Database", return_value=fake_db),
              patch.object(utils, "check_subscription",
                           new=AsyncMock(return_value=(False, "Проверка недоступна")))):
            from config import config
            with (patch.object(config, "CHECK_SUBSCRIPTION", True),
                  patch.object(config, "REQUIRED_CHAT_ID", "-100123456789")):
                asyncio.run(protected(message))
        self.assertEqual(called, [])
        answer.assert_awaited_once()
        markup = answer.await_args.kwargs["reply_markup"]
        self.assertEqual(len(markup.inline_keyboard), 1)
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, "check_subscription")

    def test_verified_member_is_allowed(self):
        fake_db = MagicMock()
        fake_db.__enter__.return_value.get_participant.return_value = None
        bot = SimpleNamespace(get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")))
        with (patch.object(utils, "is_admin", return_value=False),
              patch("database.Database", return_value=fake_db)):
            from config import config
            with patch.object(config, "CHECK_SUBSCRIPTION", True):
                subscribed, reason = asyncio.run(utils.check_subscription(bot, 888, chat_id=-100123456789))
        self.assertTrue(subscribed)
        self.assertEqual(reason, "")


if __name__ == "__main__":
    unittest.main()
