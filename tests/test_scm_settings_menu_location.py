"""No duplicate 'Manage SCM #2' button: all settings use existing slot pickers."""
import inspect
import unittest

from keyboards import Keyboards
import handlers


def labels(markup):
    return [button.text for row in markup.keyboard for button in row]


class UnifiedSCMSettingsMenuTests(unittest.TestCase):
    def test_no_duplicate_second_round_button_anywhere(self):
        for keyboard in (Keyboards.admin_manage_scm_reply(),
                         Keyboards.admin_scm_settings_reply()):
            self.assertNotIn("🔵 Управление сбором №2", labels(keyboard))
        self.assertIn("💰 Настройка оплаты/доп. пакетов",
                      labels(Keyboards.admin_manage_scm_reply()))

    def test_existing_role_settings_remain_unified(self):
        submenu = labels(Keyboards.admin_scm_settings_reply())
        self.assertIn("📊 Настроить пороги", submenu)
        self.assertIn("💰 Настройка оплаты", submenu)
        self.assertIn("📦 Докупить пакеты", submenu)
        self.assertIn("🔙 Назад", submenu)

    def test_admin_handlers_open_existing_selection_pickers(self):
        self.assertIn("render_thresholds_slot_picker",
                      inspect.getsource(handlers.handle_admin_edit_thresholds_btn))
        self.assertIn("render_payment_slot_picker",
                      inspect.getsource(handlers.handle_admin_edit_payment_btn))
        self.assertIn("render_topup_slot_picker",
                      inspect.getsource(handlers.handle_admin_topup_start_btn))
        self.assertIn("scm_announce_picker_keyboard",
                      inspect.getsource(handlers.scm_announce_picker_keyboard))

    def test_return_to_same_combined_settings(self):
        for f in (handlers.handle_admin_settings_full_btn,
                  handlers._render_back_scm_settings):
            self.assertIn("admin_scm_settings_reply()",
                          inspect.getsource(f))


if __name__ == "__main__":
    unittest.main()
