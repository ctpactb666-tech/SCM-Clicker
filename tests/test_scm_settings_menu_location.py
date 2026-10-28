"""SCM #2 management belongs under payment / extra package settings."""
import asyncio
import inspect
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import handlers
from keyboards import Keyboards


def labels(reply_markup):
    return [btn.text for row in reply_markup.keyboard for btn in row]


class SCMSettingsMenuLocationTests(unittest.TestCase):
    def test_second_collection_is_not_root_menu_button(self):
        top = labels(Keyboards.admin_manage_scm_reply())
        self.assertIn("💰 Настройка оплаты/доп. пакетов", top)
        self.assertNotIn("🔵 Управление сбором №2", top)
        self.assertNotIn("🔵 Управление сбором №2",
                         handlers.build_manage_scm_menu_text().splitlines())

    def test_super_admin_can_open_second_collection_inside_payment_settings(self):
        submenu = labels(Keyboards.admin_scm_settings_reply(is_super_admin_user=True))
        self.assertIn("🔵 Управление сбором №2", submenu)
        self.assertIn("📊 Настроить пороги", submenu)
        self.assertIn("💰 Настройка оплаты", submenu)
        self.assertIn("📦 Докупить пакеты", submenu)
        self.assertIn("🔙 Назад", submenu)

    def test_normal_admin_does_not_see_super_admin_section(self):
        submenu = labels(Keyboards.admin_scm_settings_reply())
        self.assertNotIn("🔵 Управление сбором №2", submenu)
        self.assertIn("📦 Докупить пакеты", submenu)

    def test_payment_settings_handler_passes_super_admin_rights(self):
        source = inspect.getsource(handlers.handle_admin_settings_full_btn)
        back_source = inspect.getsource(handlers._render_back_scm_settings)
        for code in (source, back_source):
            self.assertIn("admin_scm_settings_reply(is_super_admin(real_user_id))", code)

    def test_back_from_second_collection_returns_to_payment_settings(self):
        callback = SimpleNamespace(
            data="scm2_manage:back", from_user=SimpleNamespace(id=123),
            message=SimpleNamespace(chat=SimpleNamespace(type="private")),
            answer=AsyncMock()
        )
        state = SimpleNamespace(clear=AsyncMock())
        with (patch.object(handlers, "is_super_admin", return_value=True),
              patch.object(handlers, "_render_back_scm_settings",
                           new_callable=AsyncMock) as render):
            asyncio.run(handlers.scm_two_settings_callback(callback, state))
        state.clear.assert_awaited_once()
        render.assert_awaited_once_with(callback.message, 123)
        callback.answer.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
