"""Second collection wizard publication: isolated topic, safety rollback and modes."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


AUTO = {
    "collection_slot": 2, "auto_announce": "New announcement",
    "auto_time": "9:05", "auto_payment_method": "sbp",
    "auto_payment_phone": "70000000000", "auto_payment_bank": "Bank",
    "auto_payment_comment": "-", "auto_party_count": 1,
    "auto_max_donat": 3, "auto_max_tickets": 30,
    "auto_min_tickets": 1, "auto_price_per_ticket": 100,
    "auto_max_ruby": 2, "auto_min_ruby": 1, "auto_max_guest": 1,
    "auto_randomizer_enabled": True,
}


class MiniState:
    def __init__(self):
        self.cleared = False

    async def clear(self):
        self.cleared = True


def callback():
    bot = SimpleNamespace(
        get_me=AsyncMock(return_value=SimpleNamespace(username="scm_test")),
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=1212)),
        delete_message=AsyncMock(),
    )
    return SimpleNamespace(
        from_user=SimpleNamespace(id=101),
        message=SimpleNamespace(chat=SimpleNamespace(type="private"), answer=AsyncMock()),
        bot=bot,
        answer=AsyncMock(),
    )


class SlotTwoPublishingTests(unittest.TestCase):
    def test_same_master_fields_converted_without_global_settings(self):
        out = handlers.build_collection_two_wizard_settings(
            AUTO, "auto", {"ticket_price": 10, "ruby_price": 20},
        )
        self.assertEqual(out["start_time"], "09:05")
        self.assertEqual(out["ticket_price"], 100)
        self.assertEqual(out["ruby_price"], 20)
        self.assertEqual(out["announcement_text"], "New announcement")
        self.assertEqual(out["max_donat"], 3)
        self.assertEqual(out["max_ruby"], 2)
        self.assertFalse(out["test_mode"])
        test = handlers.build_collection_two_wizard_settings(
            AUTO, "test", {"ruby_price": 20},
        )
        self.assertTrue(test["test_mode"])

    def test_new_wizard_overrides_old_separate_announcement_in_all_modes(self):
        previous = {
            "start_time": "19:30",
            "announcement_text": "Старый анонс в 19:30",
            "announce_override_enabled": True,
            "ruby_price": 1,
        }
        manual = {
            "manual_announce": "Новый вечерний сбор",
            "manual_time": "21:00",
            "manual_include_donat": False, "manual_include_ruby": True,
            "manual_min_ruby": 2, "manual_max_ruby": 3,
            "manual_max_guest": 0, "manual_randomizer_enabled": False,
        }
        for mode, payload, time_hhmm, text in (
            ("auto", AUTO, "09:05", "New announcement"),
            ("manual", manual, "21:00", "Новый вечерний сбор"),
            ("test", AUTO, "09:05", "New announcement"),
        ):
            with self.subTest(mode=mode):
                settings = handlers.build_collection_two_wizard_settings(
                    payload, mode, previous,
                )
                self.assertEqual(settings["start_time"], time_hhmm)
                self.assertEqual(settings["announcement_text"], text)
                self.assertFalse(settings["announce_override_enabled"])

    def test_manual_sponsors_only_does_not_require_payment_fields(self):
        manual = {
            "manual_announce": "Sponsor-only round", "manual_time": "21:00",
            "manual_include_donat": False, "manual_include_ruby": True,
            "manual_min_ruby": 2, "manual_max_ruby": 3,
            "manual_max_guest": 0, "manual_randomizer_enabled": False,
        }
        out = handlers.build_collection_two_wizard_settings(manual, "manual", {})
        self.assertEqual(out["max_donat"], 0)
        self.assertEqual(out["max_ruby"], 3)
        self.assertEqual(out["payment_details"], "")
        self.assertFalse(out["allow_donat"])
        self.assertTrue(out["allow_ruby"])

    def test_publishes_only_into_second_topic_then_commits_second_slot(self):
        async def run():
            cb = callback()
            state = MiniState()
            db = MagicMock()
            db.get_collection_slot.return_value = SimpleNamespace(
                chat_id=-100222, topic_id=22, status="draft",
                settings_json=json.dumps({
                    "ruby_price": 30, "start_time": "19:30",
                    "announcement_text": "Старый анонс в 19:30",
                    "announce_override_enabled": True,
                }),
            )
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (
                patch.object(handlers, "is_super_admin", return_value=True),
                patch.object(handlers, "Database", return_value=cm),
                patch.object(handlers, "get_welcome_chat_id", return_value=-100111),
                patch.object(handlers, "get_welcome_topic_id", return_value=11),
                patch.object(handlers, "safe_edit_text", new_callable=AsyncMock),
            ):
                await handlers.publish_collection_two_from_wizard(
                    cb, state, AUTO, mode="auto"
                )
            self.assertTrue(state.cleared)
            self.assertEqual(cb.bot.send_message.await_args.args[0], -100222)
            self.assertEqual(cb.bot.send_message.await_args.kwargs["message_thread_id"], 22)
            self.assertEqual(cb.bot.send_message.await_args.kwargs["parse_mode"], None)
            self.assertEqual(
                db.launch_collection_two_from_wizard.call_args.kwargs["mode"], "auto"
            )
            saved = db.launch_collection_two_from_wizard.call_args.kwargs["settings"]
            self.assertEqual(saved["start_time"], "09:05")
            self.assertEqual(saved["announcement_text"], "New announcement")
            post = cb.bot.send_message.await_args.args[1]
            self.assertIn("🕒 Время: 09:05", post)
            self.assertIn("New announcement", post)
            self.assertIn("🔔 Уважаемые участники!", post)
            buttons = cb.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard
            self.assertIn("scmjoin2", buttons[0][0].url)
            self.assertEqual(buttons[1][0].callback_data, "scm_notification_help")
            self.assertNotIn("Старый анонс", post)
            cb.bot.delete_message.assert_not_awaited()
        asyncio.run(run())

    def test_db_error_removes_published_announcement(self):
        async def run():
            cb = callback()
            db = MagicMock()
            db.get_collection_slot.return_value = SimpleNamespace(
                chat_id=-100222, topic_id=22, status="draft", settings_json="{}",
            )
            db.launch_collection_two_from_wizard.side_effect = ValueError("Already open")
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (
                patch.object(handlers, "is_super_admin", return_value=True),
                patch.object(handlers, "Database", return_value=cm),
                patch.object(handlers, "get_welcome_chat_id", return_value=-100111),
                patch.object(handlers, "get_welcome_topic_id", return_value=11),
                patch.object(handlers, "safe_edit_text", new_callable=AsyncMock),
            ):
                await handlers.publish_collection_two_from_wizard(
                    cb, MiniState(), AUTO, mode="test"
                )
            cb.bot.delete_message.assert_awaited_once_with(-100222, 1212)
            cb.message.answer.assert_awaited()
        asyncio.run(run())


    def test_rejects_same_topic_as_collection_one_before_publishing(self):
        async def run():
            cb = callback()
            state = MiniState()
            db = MagicMock()
            db.get_collection_slot.return_value = SimpleNamespace(
                chat_id=-100111, topic_id=11, status="draft", settings_json="{}",
            )
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (
                patch.object(handlers, "is_super_admin", return_value=True),
                patch.object(handlers, "Database", return_value=cm),
                patch.object(handlers, "get_welcome_chat_id", return_value=-100111),
                patch.object(handlers, "get_welcome_topic_id", return_value=11),
            ):
                await handlers.publish_collection_two_from_wizard(
                    cb, state, AUTO, mode="test"
                )
            cb.bot.send_message.assert_not_awaited()
            db.launch_collection_two_from_wizard.assert_not_called()
            self.assertFalse(state.cleared)
            self.assertIn("отдельный топик", cb.answer.await_args.args[0])
        asyncio.run(run())

    def test_manual_and_test_modes_publish_to_second_topic_only(self):
        manual = {
            "manual_announce": "Manual second collection",
            "manual_time": "18:45",
            "manual_include_donat": False,
            "manual_include_ruby": True,
            "manual_min_ruby": 1,
            "manual_max_ruby": 2,
            "manual_max_guest": 0,
            "manual_randomizer_enabled": False,
        }

        async def run(mode, payload):
            cb = callback()
            state = MiniState()
            db = MagicMock()
            db.get_collection_slot.return_value = SimpleNamespace(
                chat_id=-100222, topic_id=22, status="draft",
                settings_json=json.dumps({
                    "ruby_price": 1, "start_time": "19:30",
                    "announcement_text": "Старый анонс",
                    "announce_override_enabled": True,
                }),
            )
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (
                patch.object(handlers, "is_super_admin", return_value=True),
                patch.object(handlers, "Database", return_value=cm),
                patch.object(handlers, "get_welcome_chat_id", return_value=-100111),
                patch.object(handlers, "get_welcome_topic_id", return_value=11),
                patch.object(handlers, "safe_edit_text", new_callable=AsyncMock),
            ):
                await handlers.publish_collection_two_from_wizard(
                    cb, state, payload, mode=mode
                )
            self.assertTrue(state.cleared)
            cb.bot.send_message.assert_awaited_once()
            self.assertEqual(cb.bot.send_message.await_args.args[0], -100222)
            self.assertEqual(cb.bot.send_message.await_args.kwargs["message_thread_id"], 22)
            options = db.launch_collection_two_from_wizard.call_args.kwargs
            self.assertEqual(options["mode"], mode)
            self.assertEqual(options["settings"]["test_mode"], mode == "test")
            expected_time = "18:45" if mode == "manual" else "09:05"
            self.assertEqual(options["settings"]["start_time"], expected_time)
            text = cb.bot.send_message.await_args.args[1]
            self.assertIn(f"🕒 Время: {expected_time}", text)
            self.assertNotIn("Старый анонс", text)

        asyncio.run(run("manual", manual))
        asyncio.run(run("test", AUTO))

    def test_all_modes_fail_closed_when_second_topic_matches_first(self):
        manual = {
            "manual_announce": "Manual", "manual_time": "18:45",
            "manual_include_donat": False, "manual_include_ruby": True,
            "manual_min_ruby": 1, "manual_max_ruby": 2,
            "manual_max_guest": 0, "manual_randomizer_enabled": False,
        }

        async def run(mode, payload):
            cb = callback()
            db = MagicMock()
            db.get_collection_slot.return_value = SimpleNamespace(
                chat_id=-100111, topic_id=11, status="draft",
                settings_json="{}",
            )
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (
                patch.object(handlers, "is_super_admin", return_value=True),
                patch.object(handlers, "Database", return_value=cm),
                patch.object(handlers, "get_welcome_chat_id", return_value=-100111),
                patch.object(handlers, "get_welcome_topic_id", return_value=11),
            ):
                await handlers.publish_collection_two_from_wizard(
                    cb, MiniState(), payload, mode=mode
                )
            cb.bot.send_message.assert_not_awaited()
            db.launch_collection_two_from_wizard.assert_not_called()

        for mode, payload in (
            ("auto", AUTO), ("manual", manual), ("test", AUTO)
        ):
            with self.subTest(mode=mode):
                asyncio.run(run(mode, payload))


if __name__ == "__main__":
    unittest.main()
