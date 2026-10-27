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
    def test_diamond_only_day_and_ticket_only_evening_get_correct_icons(self):
        day = round_state(dealers=0, dealer_limit=0, sponsors=4,
                          sponsor_limit=6, tickets=0, ticket_limit=0)
        evening = round_state(dealers=7, dealer_limit=14, sponsors=0,
                              sponsor_limit=0, tickets=70, ticket_limit=70,
                              time="21:00")
        text, active = ad.format_recruitment_announcement(day, evening, bot_username="SCMPartyBot")
        self.assertTrue(active)
        self.assertIn("☀️ <b>ДНЕВНОЙ СБОР №1</b>", text)
        self.assertIn('💎 <a href="' + ad.collection_bot_deep_link("SCMPartyBot", 1), text)
        self.assertIn('🎟 <a href="' + ad.collection_bot_deep_link("SCMPartyBot", 2), text)
        self.assertIn("21:00", text)
        self.assertNotIn("Гости", text)
        self.assertIn("Спонсоры: свободно 4", text)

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

    def test_uses_both_icons_when_both_roles_available(self):
        day = round_state()
        evening = round_state()
        text, _ = ad.format_recruitment_announcement(day, evening, bot_username="SCMPartyBot")
        self.assertEqual(text.count("🎟💎 <a href="), 2)

    def test_no_dealer_invitation_after_tickets_sell_out(self):
        day = round_state(dealers=4, sponsors=2, tickets=0)
        evening = round_state(open=False)
        text, _ = ad.format_recruitment_announcement(day, evening, bot_username="SCMPartyBot")
        self.assertIn("🎫 Билеты закончились", text)
        self.assertIn("🎟 Дилеры: мест нет", text)
        self.assertIn('💎 <a href="' + ad.collection_bot_deep_link("SCMPartyBot", 1), text)
        self.assertNotIn('🎟 <a href="' + ad.collection_bot_deep_link("SCMPartyBot", 1), text)

    def test_closed_day_open_evening_has_only_evening_link(self):
        day = round_state(open=False)
        evening = round_state(guests=2, guest_limit=2, dealers=0,
                              sponsors=0, dealer_limit=0, sponsor_limit=0)
        text, active = ad.format_recruitment_announcement(day, evening, bot_username="SCMPartyBot")
        self.assertTrue(active)
        self.assertIn("🔒 Набор закрыт.", text)
        self.assertNotIn(ad.collection_bot_deep_link("SCMPartyBot", 1), text)
        self.assertIn('🎲 <a href="' + ad.collection_bot_deep_link("SCMPartyBot", 2), text)

    def test_full_and_closed_have_no_join_link(self):
        day = round_state(dealers=0, sponsors=0, tickets=0)
        evening = round_state(open=False)
        text, active = ad.format_recruitment_announcement(day, evening, bot_username="SCMPartyBot")
        self.assertFalse(active)
        self.assertIn("НАБОР УЧАСТНИКОВ ЗАВЕРШЁН", text)
        self.assertIn("Набор завершён — свободных мест нет", text)
        self.assertNotIn("<a href=", text)

    def test_primary_pending_receipts_reserve_places_and_tickets(self):
        dealer = SimpleNamespace(
            role=ParticipantRole.DONAT, tickets=3, pending_tickets=0)
        pending_dealer = SimpleNamespace(
            role=ParticipantRole.PENDING, pending_role=ParticipantRole.DONAT,
            receipt_status="pending", tickets=0, pending_tickets=5)
        sponsor = SimpleNamespace(role=ParticipantRole.RUBY)
        guest = SimpleNamespace(role=ParticipantRole.GUEST)
        db = MagicMock()
        db._primary_capacity_limits.return_value = {
            "donat": 3, "ruby": 2, "guest": 2, "tickets": 10,
        }
        db._primary_live_setting.return_value = "1"
        db.get_all_participants.return_value = [dealer, pending_dealer, sponsor, guest]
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
        self.assertIn("https://t.me/SCMPartyBot?start=scmjoin1", args.args[1])
        self.assertNotIn("https://t.me/c/", args.args[1])

    def test_capacity_change_reposts_before_timeout(self):
        self.run_async(now=1000)
        self.day["sponsor_free"] = 0
        self.assertTrue(self.run_async(now=1030))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.bot.delete_message.assert_awaited_once()

    def test_no_closed_spam_then_one_final_notice(self):
        self.day["open"] = False
        self.assertFalse(self.run_async(now=1000))
        self.bot.send_message.assert_not_awaited()
        self.day["open"] = True
        self.assertTrue(self.run_async(now=1030))
        self.day["open"] = False
        self.assertTrue(self.run_async(now=1060))
        self.assertFalse(self.run_async(now=5000))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertFalse(self.stored()["active"])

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
