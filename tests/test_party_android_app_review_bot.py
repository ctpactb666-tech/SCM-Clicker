import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from keyboards import Keyboards
from party_android_app_review import AppReviewError
from security_cases import app_review_panel


class AppReviewBotTests(unittest.TestCase):
    def test_button_is_superadmin_only(self):
        def labels(root):
            keyboard = Keyboards.admin_danger_zone_reply(show_admin_management=root)
            return [button.text for row in keyboard.keyboard for button in row]
        self.assertIn('🛡 Проверка приложений', labels(True))
        self.assertNotIn('🛡 Проверка приложений', labels(False))

    def test_private_live_owner_only_and_incomplete_warning(self):
        async def run():
            message = SimpleNamespace(from_user=SimpleNamespace(id=99),
                                      chat=SimpleNamespace(type='private'), answer=AsyncMock())
            state = SimpleNamespace(clear=AsyncMock())
            rows = [{'user_id': 42, 'device_label': 'Phone <test>',
                     'key_fingerprint': 'ab' * 32, 'request_id': 'a' * 32}]
            with patch('security_cases.is_super_admin', side_effect=lambda uid: uid == 99), \
                    patch('security_cases.run_background_db', AsyncMock(return_value=rows)) as db:
                message.chat.type = 'group'
                await app_review_panel(message, state)
                message.chat.type = 'private'
                message.from_user.id = 42
                await app_review_panel(message, state)
                db.assert_not_awaited()
                message.from_user.id = 99
                await app_review_panel(message, state)
                text = message.answer.await_args.args[0]
                self.assertIn('ещё не подключена', text)
                self.assertIn('Phone <test>', text)
                self.assertIsNone(message.answer.await_args.kwargs['parse_mode'])
                self.assertEqual(db.await_args.args[1], 99)
                db.side_effect = AppReviewError('forbidden')
                await app_review_panel(message, state)
                self.assertIn('недоступен', message.answer.await_args.args[0])
        asyncio.run(run())
