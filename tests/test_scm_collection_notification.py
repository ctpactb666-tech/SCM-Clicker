"""The notification sound guide is a nonintrusive popup in both collection topics."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


class SCMCollectionNotificationTests(unittest.TestCase):
    def test_notice_is_added_only_once_and_has_no_advertising(self):
        for slot in (1, 2):
            with self.subTest(slot=slot):
                text = handlers.with_scm_notification_footer(f"Сбор №{slot}: начало в 21:00")
                self.assertIn("🔔 Уважаемые участники!", text)
                self.assertIn("Рекламных рассылок нет", text)
                self.assertEqual(handlers.with_scm_notification_footer(text), text)
                self.assertEqual(text.count("🔔 Уважаемые участники!"), 1)

    def test_join_and_guide_buttons_exist_for_both_topics(self):
        for slot in (1, 2):
            with self.subTest(slot=slot):
                keyboard = handlers.scm_collection_announcement_keyboard(slot, "SCMPartyBot")
                self.assertEqual(len(keyboard.inline_keyboard), 2)
                self.assertIn(f"scmjoin{slot}", keyboard.inline_keyboard[0][0].url)
                self.assertEqual(
                    keyboard.inline_keyboard[1][0].callback_data, "scm_notification_help"
                )

    def test_guide_opens_private_popup_without_posting_messages(self):
        async def run():
            callback = SimpleNamespace(
                answer=AsyncMock(),
                message=SimpleNamespace(answer=AsyncMock()),
            )
            await handlers.scm_notification_help(callback)
            callback.answer.assert_awaited_once_with(
                handlers.SCM_NOTIFICATION_HELP_TEXT, show_alert=True
            )
            callback.message.answer.assert_not_awaited()

        self.assertLessEqual(len(handlers.SCM_NOTIFICATION_HELP_TEXT), 200)
        asyncio.run(run())

    def test_instruction_button_is_registered_in_private_and_group_routers(self):
        for target in (handlers.router, handlers.group_router):
            matches = [
                item for item in target.callback_query.handlers
                if item.callback is handlers.scm_notification_help
            ]
            self.assertEqual(len(matches), 1)

    def test_editor_publication_footer_applies_to_both_slots(self):
        for slot in (1, 2):
            with self.subTest(slot=slot):
                db = MagicMock()
                db.get_collection_two_thresholds.return_value = {
                    "max_donat": 0, "max_ruby": 0,
                }
                with (
                    patch.object(handlers, "get_max_donat", return_value=0),
                    patch.object(handlers, "get_max_ruby", return_value=0),
                ):
                    message = handlers.build_scm_announcement_public_text(
                        db, slot, "Встречаемся сегодня!", "21:00",
                    )
                self.assertIn(f"СБОР №{slot}", message)
                self.assertIn("🔔 Уважаемые участники!", message)


if __name__ == "__main__":
    unittest.main()
