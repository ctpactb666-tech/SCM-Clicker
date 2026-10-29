"""Salary roster follows active SCM bot roles rather than manual payroll membership."""
import unittest
from unittest.mock import MagicMock, patch

from config import config
from database import Database
from keyboards import Keyboards
from models import SalariedAdmin


def labels(markup):
    return [button.text for row in markup.keyboard for button in row]


class SalaryAutoRolesTests(unittest.TestCase):
    def make_db(self):
        db = object.__new__(Database)
        db.db = MagicMock()
        db.get_setting = MagicMock(return_value="202, 303")
        return db

    def test_salary_menus_have_no_manual_add_remove_or_reset_inbox(self):
        control = labels(Keyboards.admin_plus_control_reply())
        payroll = labels(Keyboards.admin_salary_menu_reply())
        self.assertNotIn("📩 Заявки на обнуление", control)
        self.assertIn("💼 Зарплата админов группы", control)
        self.assertNotIn("➕ Добавить админа группы", payroll)
        self.assertNotIn("➖ Удалить админа группы", payroll)
        self.assertIn("📋 Список админов", payroll)
        self.assertIn("💰 Настроить зарплату", payroll)

    def test_all_active_roles_display_even_without_configured_salary(self):
        db = self.make_db()
        saved = SalariedAdmin(chat_id=-10, user_id=202, monthly_salary=800)
        db.db.query.return_value.filter.return_value.all.return_value = [saved]
        with patch.object(config, "ADMIN_IDS", [101]):
            roster = db.get_all_salaried_admins(-10)
        self.assertEqual([s.user_id for s in roster], [101, 202, 303])
        self.assertEqual([s.monthly_salary for s in roster], [0, 800, 0])
        self.assertEqual(db.db.query.call_count, 1)

    def test_former_admin_is_not_eligible_for_salary(self):
        db = self.make_db()
        db.get_salaried_admin = MagicMock(return_value=None)
        with patch.object(config, "ADMIN_IDS", [101]):
            self.assertFalse(db.set_salaried_admin_salary(-10, 404, 300))
            self.assertTrue(db.set_salaried_admin_salary(-10, 202, 300))
        db.db.add.assert_called_once()
        entry = db.db.add.call_args.args[0]
        self.assertEqual((entry.user_id, entry.monthly_salary), (202, 300))
        db.db.commit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
