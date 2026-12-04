"""Regression tests for the dynamic 30-minute shared SCM Party announcements."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import collection_announcements as ad
from models import ParticipantRole


def round_state(*, open=True, dealers=2, sponsors=3, guests=0, tickets=15,
                dealer_limit=5, sponsor_limit=5, guest_limit=0,
                ticket_limit=20, time=None):
    return {
        "open": open, "dealer_limit": dealer_limit,
        "sponsor_limit": sponsor_limit, "guest_limit": guest_limit,
        "ticket_limit": ticket_limit,
        "dealer_free": dealers, "sponsor_free": sponsors,
        "guest_free": guests, "ticket_free": tickets, "time": time,
    }


class AnnouncementFormattingTests(unittest.TestCase):
    def test_chat_commands_appear_below_both_rounds_in_every_board(self):
        text, _ = ad.format_recruitment_announcement(
            round_state(time="14:00"), round_state(time="16:00"),
            bot_username="SCMPartyBot",
        )
        for command in ("<code>/party</code>", "<code>/пати</code>"):
            self.assertIn(command, text)
        self.assertNotIn("можно также party или пати", text)
        self.assertIn("через 5 секунд", text)
        self.assertLess(text.index("ВЕЧЕРНИЙ СБОР №2"), text.index("ПРОВЕРЬТЕ СВОЮ ЗАПИСЬ"))
        self.assertIn("в этом чате", text)
        self.assertIn("статус подтверждения", text)

    def test_diamond_only_day_and_ticket_only_evening_get_correct_buttons(self):
        day = round_state(dealers=0, dealer_limit=0, sponsors=4,
                          sponsor_limit=6, tickets=0, ticket_limit=0)
        evening = round_state(dealers=7, dealer_limit=14, sponsors=0,
                              sponsor_limit=0, tickets=70, ticket_limit=70,
                              time="21:00")
        text, active = ad.format_recruitment_announcement(day, evening, bot_username="SCMPartyBot")
        keyboard = ad.recruitment_inline_keyboard(day, evening, bot_username="SCMPartyBot")
        self.assertTrue(active)
        self.assertIn("☀️ <b>ДНЕВНОЙ СБОР №1</b>", text)
        self.assertIn("21:00", text)
        self.assertNotIn("Гости", text)
        self.assertIn("Спонсоры: свободно 4", text)
        self.assertNotIn("<a href=", text)
        self.assertEqual(len(keyboard.inline_keyboard), 2)
        self.assertEqual(keyboard.inline_keyboard[0][0].url, ad.collection_bot_deep_link("SCMPartyBot", 1))
        self.assertEqual(keyboard.inline_keyboard[1][0].url, ad.collection_bot_deep_link("SCMPartyBot", 2))

    def test_links_go_to_exact_bot_roles_not_group_topics(self):
        first = ad.collection_bot_deep_link("@SCMPartyBot", 1)
        second = ad.collection_bot_deep_link("SCMPartyBot", 2)
        self.assertEqual(first, "https://t.me/SCMPartyBot?start=scmjoin1")
        self.assertEqual(second, "https://t.me/SCMPartyBot?start=scmjoin2")
        for link in (first, second):
            self.assertNotIn("t.me/c/", link)
        for bad_username in ("", "https://t.me/fake", "bad name"):
            with self.assertRaises(ValueError):
                ad.collection_bot_deep_link(bad_username, 1)
        with self.assertRaises(ValueError):
            ad.collection_bot_deep_link("SCMPartyBot", 3)

    def test_correct_russian_place_wording(self):
        for quantity, word in ((1, "место"), (2, "места"), (4, "места"),
                               (5, "мест"), (11, "мест"), (21, "место")):
            self.assertEqual(ad._place_word(quantity), word)

    def test_buttons_use_full_width_separate_rows(self):
        day = round_state()
        evening = round_state()
        text, _ = ad.format_recruitment_announcement(day, evening, bot_username="SCMPartyBot")
        keyboard = ad.recruitment_inline_keyboard(day, evening, bot_username="SCMPartyBot")
        self.assertNotIn("Перейти к дневному сбору", text)
        self.assertNotIn("<a href=", text)
        self.assertEqual([len(row) for row in keyboard.inline_keyboard], [1, 1])
        self.assertEqual(keyboard.inline_keyboard[0][0].text, "☀️ Перейти к сбору №1")
        self.assertEqual(keyboard.inline_keyboard[1][0].text, "🌙 Перейти к сбору №2")

    def test_sponsors_remain_joinable_after_dealer_tickets_sell_out(self):
        day = round_state(dealers=4, sponsors=2, tickets=0)
        evening = round_state(open=False)
        text, _ = ad.format_recruitment_announcement(day, evening, bot_username="SCMPartyBot")
        keyboard = ad.recruitment_inline_keyboard(day, evening, bot_username="SCMPartyBot")
        self.assertIn("🎫 Билеты закончились", text)
        self.assertIn("🎟 Дилеры: мест нет", text)
        self.assertIn("ДНЕВНОЙ СБОР №1", text)
        self.assertNotIn("ВЕЧЕРНИЙ СБОР №2", text)
        self.assertEqual(len(keyboard.inline_keyboard), 1)
        self.assertEqual(keyboard.inline_keyboard[0][0].url,
                         ad.collection_bot_deep_link("SCMPartyBot", 1))

    def test_closed_day_open_evening_has_only_evening_button(self):
        day = round_state(open=False)
        evening = round_state(guests=2, guest_limit=2, dealers=0,
                              sponsors=0, dealer_limit=0, sponsor_limit=0)
        text, active = ad.format_recruitment_announcement(day, evening, bot_username="SCMPartyBot")
        keyboard = ad.recruitment_inline_keyboard(day, evening, bot_username="SCMPartyBot")
        self.assertTrue(active)
        self.assertNotIn("🔒 Набор закрыт.", text)
        self.assertNotIn("ДНЕВНОЙ СБОР №1", text)
        self.assertIn("ВЕЧЕРНИЙ СБОР №2", text)
        self.assertNotIn("<a href=", text)
        self.assertEqual(len(keyboard.inline_keyboard), 1)
        self.assertEqual(keyboard.inline_keyboard[0][0].url, ad.collection_bot_deep_link("SCMPartyBot", 2))

    def test_full_and_closed_have_no_join_button(self):
        day = round_state(dealers=0, sponsors=0, tickets=0)
        evening = round_state(open=False)
        text, active = ad.format_recruitment_announcement(day, evening, bot_username="SCMPartyBot")
        keyboard = ad.recruitment_inline_keyboard(day, evening, bot_username="SCMPartyBot")
        self.assertFalse(active)
        self.assertIn("НАБОР УЧАСТНИКОВ ЗАВЕРШЁН", text)
        self.assertIn("Набор завершён — свободных мест нет", text)
        self.assertNotIn("<a href=", text)
        self.assertIsNone(keyboard)

    def test_primary_pending_receipts_reserve_places_and_tickets(self):
        dealer = SimpleNamespace(
            role=ParticipantRole.DONAT, tickets=3, pending_tickets=0)
        pending_dealer = SimpleNamespace(
            role=ParticipantRole.PENDING, pending_role=ParticipantRole.DONAT,
            receipt_status="pending", receipt_file_id="proof", tickets=0, pending_tickets=5)
        sponsor = SimpleNamespace(role=ParticipantRole.RUBY)
        guest = SimpleNamespace(role=ParticipantRole.GUEST)
        db = MagicMock()
        db._primary_capacity_limits.return_value = {
            "donat": 3, "ruby": 2, "guest": 2, "tickets": 10,
        }
        db._primary_live_setting.return_value = "1"
        db._primary_capacity_rows.return_value = [dealer, pending_dealer, sponsor, guest]
        capacity = ad._day_capacity(db)
        self.assertEqual(capacity["dealer_free"], 1)
        self.assertEqual(capacity["ticket_free"], 2)
        self.assertEqual(capacity["sponsor_free"], 1)
        self.assertEqual(capacity["guest_free"], 1)


class AnnouncementPublishingTests(unittest.TestCase):
    def setUp(self):
        self.day = round_state(dealers=2, sponsors=1, tickets=10)
        self.evening = round_state(open=False)
        self.store = {}
        self.db = MagicMock()
        self.db.get_setting.side_effect = (
            lambda key, default="": self.store.get(key, default))
        self.db.set_setting.side_effect = (
            lambda key, value: self.store.__setitem__(key, value))
        self.cm = MagicMock()
        self.cm.__enter__.return_value = self.db
        self.bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=[
                SimpleNamespace(message_id=101),
                SimpleNamespace(message_id=102),
                SimpleNamespace(message_id=103),
                SimpleNamespace(message_id=104),
            ]),
            delete_message=AsyncMock(),
        )
        self.patchers = [
            patch.object(ad, "Database", return_value=self.cm),
            patch.object(ad, "_day_capacity", side_effect=lambda db: self.day),
            patch.object(ad, "_evening_capacity", side_effect=lambda db: self.evening),
            patch.object(ad, "_resolve_bot_username", new_callable=AsyncMock, return_value="SCMPartyBot"),
        ]
        for p in self.patchers:
            p.start()
            self.addCleanup(p.stop)

    def run_async(self, *, now):
        return asyncio.run(ad.publish_recruitment_announcement(self.bot, now=now))

    def stored(self):
        return json.loads(self.store[ad.STATE_SETTING])

    def test_posts_at_start_then_every_30_minutes_and_deletes_previous(self):
        self.assertTrue(self.run_async(now=1000))
        self.assertFalse(self.run_async(now=2000))
        self.bot.send_message.assert_awaited_once()
        self.assertTrue(self.run_async(now=2800))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.bot.delete_message.assert_awaited_once_with(
            ad.ANNOUNCEMENT_CHAT_ID, 101)
        self.assertEqual(self.stored()["message_id"], 102)
        self.assertEqual(self.stored()["to_delete"], [])
        args = self.bot.send_message.await_args
        self.assertEqual(args.args[0], -1003786224111)
        self.assertEqual(args.kwargs["message_thread_id"], 327246)
        self.assertNotIn("<a href=", args.args[1])
        keyboard = args.kwargs["reply_markup"]
        self.assertEqual(len(keyboard.inline_keyboard), 1)
        self.assertEqual(keyboard.inline_keyboard[0][0].url,
                         "https://t.me/SCMPartyBot?start=scmjoin1")

    def test_capacity_change_reposts_before_timeout(self):
        self.run_async(now=1000)
        self.day["sponsor_free"] = 0
        self.assertTrue(self.run_async(now=1030))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.bot.delete_message.assert_awaited_once()

    def test_both_closed_delete_existing_notice_without_final_message(self):
        self.day["open"] = False
        self.assertFalse(self.run_async(now=1000))
        self.bot.send_message.assert_not_awaited()
        self.day["open"] = True
        self.assertTrue(self.run_async(now=1030))
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.day["open"] = False
        self.assertTrue(self.run_async(now=1060))
        self.bot.delete_message.assert_awaited_once_with(ad.ANNOUNCEMENT_CHAT_ID, 101)
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.assertIsNone(self.stored()["message_id"])
        self.assertEqual(self.stored()["to_delete"], [])
        self.assertFalse(self.stored()["active"])
        self.assertFalse(self.run_async(now=5000))
        self.assertEqual(self.bot.send_message.await_count, 1)

    def test_evening_only_still_publishes_and_stops_when_closed(self):
        self.day["open"] = False
        self.evening = round_state(time="21:00")
        self.assertTrue(self.run_async(now=1000))
        text = self.bot.send_message.await_args.args[1]
        self.assertIn("СБОР №2", text)
        self.assertNotIn("scmjoin1", text)
        keyboard = self.bot.send_message.await_args.kwargs["reply_markup"]
        self.assertEqual(len(keyboard.inline_keyboard), 1)
        self.assertIn("scmjoin2", keyboard.inline_keyboard[0][0].url)
        self.assertTrue(self.run_async(now=2800))
        self.evening["open"] = False
        self.assertTrue(self.run_async(now=2850))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(self.bot.delete_message.await_count, 2)
        self.assertIsNone(self.stored()["message_id"])

    def test_closing_second_keeps_daytime_board_until_day_closes(self):
        self.evening = round_state(time="21:00")
        self.assertTrue(self.run_async(now=1000))
        self.evening["open"] = False
        self.assertTrue(self.run_async(now=1030))
        text = self.bot.send_message.await_args.args[1]
        self.assertNotIn("<a href=", text)
        keyboard = self.bot.send_message.await_args.kwargs["reply_markup"]
        self.assertEqual(len(keyboard.inline_keyboard), 1)
        self.assertIn("scmjoin1", keyboard.inline_keyboard[0][0].url)
        self.assertNotIn("scmjoin2", keyboard.inline_keyboard[0][0].url)
        self.assertEqual(self.stored()["message_id"], 102)
        self.day["open"] = False
        self.assertTrue(self.run_async(now=1060))
        self.assertIsNone(self.stored()["message_id"])
        self.assertEqual(self.bot.send_message.await_count, 2)

    def test_reopening_after_both_closed_publishes_immediately(self):
        self.assertTrue(self.run_async(now=1000))
        self.day["open"] = False
        self.assertTrue(self.run_async(now=1030))
        self.assertFalse(self.run_async(now=1040))
        self.day["open"] = True
        self.assertTrue(self.run_async(now=1050))
        self.assertEqual(self.stored()["message_id"], 102)
        self.assertEqual(self.bot.send_message.await_count, 2)

    def test_full_but_still_open_collection_stays_on_30_minute_schedule(self):
        self.day["dealer_free"] = 0
        self.day["sponsor_free"] = 0
        self.day["ticket_free"] = 0
        self.assertTrue(self.run_async(now=1000))
        self.assertFalse(self.stored()["active"])
        self.assertFalse(self.run_async(now=1200))
        self.assertTrue(self.run_async(now=2800))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertEqual(self.bot.delete_message.await_count, 1)

    def test_bot_username_change_reposts_keyboard_even_if_text_unchanged(self):
        self.assertTrue(self.run_async(now=1000))
        ad._resolve_bot_username.return_value = "NewSCMPartyBot"
        self.assertTrue(self.run_async(now=1030))
        self.assertEqual(self.bot.send_message.await_count, 2)
        keyboard = self.bot.send_message.await_args.kwargs["reply_markup"]
        self.assertIn("NewSCMPartyBot", keyboard.inline_keyboard[0][0].url)

    def test_failed_deletion_when_closed_retries_without_new_post(self):
        self.assertTrue(self.run_async(now=1000))
        self.day["open"] = False
        self.bot.delete_message.side_effect = [RuntimeError("temporary"), None]
        self.assertTrue(self.run_async(now=1030))
        self.assertEqual(self.stored()["to_delete"], [101])
        self.assertIsNone(self.stored()["message_id"])
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.assertFalse(self.run_async(now=1060))
        self.assertEqual(self.stored()["to_delete"], [])
        self.assertEqual(self.bot.send_message.await_count, 1)

    def test_failed_send_never_deletes_previous_or_overwrites_state(self):
        self.run_async(now=1000)
        previous = self.stored()
        self.bot.send_message.side_effect = RuntimeError("Telegram unavailable")
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            self.run_async(now=3000)
        self.assertEqual(self.stored(), previous)
        self.bot.delete_message.assert_not_awaited()

    def test_deletion_failure_retries_without_duplicate_post(self):
        self.run_async(now=1000)
        self.bot.delete_message.side_effect = [RuntimeError("temporary"), None]
        self.run_async(now=2800)
        self.assertEqual(self.stored()["to_delete"], [101])
        self.assertFalse(self.run_async(now=2810))
        self.assertEqual(self.stored()["to_delete"], [])
        self.assertEqual(self.bot.send_message.await_count, 2)


if __name__ == "__main__":
    unittest.main()
