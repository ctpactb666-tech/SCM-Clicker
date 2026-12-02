"""The giveaway user button follows published active giveaway state."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers
from keyboards import Keyboards


def keyboard_labels(kb):
    return [button.text for row in kb.keyboard for button in row]


class GiveawayMenuVisibilityTests(unittest.TestCase):
    def test_giveaway_hidden_by_default(self):
        labels = keyboard_labels(Keyboards.main_keyboard())
        self.assertNotIn("🎁 Розыгрыши", labels)
        self.assertIn("🎟 УЧАСТВОВАТЬ", labels)
        self.assertIn("🎮 Наши игры", labels)

    def test_active_giveaway_adds_button_in_expected_position(self):
        kb = Keyboards.main_keyboard(show_giveaway=True)
        labels = keyboard_labels(kb)
        self.assertEqual(labels[:3],
                         ["🎟 УЧАСТВОВАТЬ", "🎁 Розыгрыши", "🎮 Наши игры"])
        self.assertEqual(labels.count("🎁 Розыгрыши"), 1)

    def test_admin_creation_menu_remains_independent(self):
        kb = Keyboards.main_keyboard(is_admin_user=True, show_giveaway=False)
        labels = keyboard_labels(kb)
        self.assertIn("⚙️ Панель администратора", labels)
        self.assertNotIn("🎁 Розыгрыши", labels)
        self.assertIn("🎁 Розыгрыш",
                      keyboard_labels(Keyboards.admin_root_keyboard()))

    def test_live_giveaway_controls_user_menu(self):
        async def build(active):
            with patch.object(handlers, "active_giveaway_button",
                              new_callable=AsyncMock, return_value=active) as available:
                result = await handlers.main_keyboard_for(42, is_admin_user=False)
                available.assert_awaited_once_with(42)
                return result

        self.assertNotIn("🎁 Розыгрыши",
                         keyboard_labels(asyncio.run(build(False))))
        self.assertIn("🎁 Розыгрыши",
                      keyboard_labels(asyncio.run(build(True))))

        mega = keyboard_labels(asyncio.run(build("🎉 Мегапати")))
        self.assertIn("🎉 Мегапати", mega)
        self.assertNotIn("🎁 Розыгрыши", mega)
        self.assertIn("🎉 Розыгрыш", keyboard_labels(asyncio.run(build("🎉 Розыгрыш"))))

    def test_menu_fails_closed_on_database_outage(self):
        with patch.object(handlers, "active_giveaway_button",
                          new_callable=AsyncMock,
                          side_effect=RuntimeError("DB unavailable")):
            kb = asyncio.run(handlers.main_keyboard_for(42, is_admin_user=True))
        self.assertNotIn("🎁 Розыгрыши", keyboard_labels(kb))
        self.assertIn("⚙️ Панель администратора", keyboard_labels(kb))

    def test_giveaway_availability_queries_live_database(self):
        db = MagicMock()
        db.get_active_giveaway.return_value = SimpleNamespace(is_active=True)
        cm = MagicMock()
        cm.__enter__.return_value = db
        with patch.object(handlers, "Database", return_value=cm):
            self.assertTrue(handlers._has_published_active_giveaway())
        db.get_active_giveaway.assert_called_once_with()

    def test_old_button_clears_itself_when_no_giveaway(self):
        msg = SimpleNamespace(
            from_user=SimpleNamespace(id=42),
            answer=AsyncMock(),
        )
        state = SimpleNamespace()
        replacement = Keyboards.main_keyboard(show_giveaway=False)
        with patch.object(handlers, "can_use_giveaway",
                          new_callable=AsyncMock, return_value=False), \
             patch.object(handlers, "main_keyboard_for",
                          new_callable=AsyncMock, return_value=replacement):
            asyncio.run(handlers.handle_giveaway_buy_start(msg, state))
        self.assertIs(msg.answer.await_args.kwargs["reply_markup"], replacement)
        self.assertNotIn("🎁 Розыгрыши", keyboard_labels(replacement))


if __name__ == "__main__":
    unittest.main()
