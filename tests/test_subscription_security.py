"""Legacy subscription entrypoints must use registration and show support only."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import utils
from account_access import REGISTRATION_REQUIRED, SCM_ADMIN_URL


class SubscriptionGateTests(unittest.TestCase):
    def test_registered_player_does_not_call_telegram(self):
        bot=SimpleNamespace(get_chat_member=AsyncMock(side_effect=TimeoutError()))
        with patch('account_access.bot_access_reason',return_value=''):
            self.assertEqual(asyncio.run(utils.check_subscription(bot,777,chat_id=-100123)),(True,''))
        bot.get_chat_member.assert_not_awaited()

    def test_no_group_or_recheck_links_when_registration_is_missing(self):
        message=SimpleNamespace(from_user=SimpleNamespace(id=777),bot=None,answer=AsyncMock())
        protected=AsyncMock()
        with patch('account_access.bot_access_reason',return_value=REGISTRATION_REQUIRED):
            asyncio.run(utils.require_subscription(protected)(message))
        protected.assert_not_awaited()
        markup=message.answer.await_args.kwargs['reply_markup']
        self.assertEqual(markup.inline_keyboard[0][0].url,SCM_ADMIN_URL)
        self.assertNotIn('check_subscription',markup.model_dump_json())

    def test_saved_registration_is_required_even_if_old_switch_is_off(self):
        from config import config
        with patch.object(config,'CHECK_SUBSCRIPTION',False),patch('account_access.bot_access_reason',return_value=REGISTRATION_REQUIRED):
            self.assertEqual(asyncio.run(utils.check_subscription(None,777)),(False,REGISTRATION_REQUIRED))
