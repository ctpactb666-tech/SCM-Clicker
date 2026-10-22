"""Boundary and losslessness checks for Telegram final roster pages."""
import asyncio
import unittest
from roster_pagination import split_roster_message, send_roster_pages


class RosterPaginationTests(unittest.TestCase):
    def test_long_roster_is_complete_and_within_limit(self):
        original = "🔵 ФИНАЛЬНЫЙ СПИСОК СБОРА №2\n\n" + "".join(
            f"{n}. Участник {n} — 🎟 Дилер · 3 бил.\n" for n in range(1, 1501)
        )
        pages = split_roster_message(original)
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(0 < len(page) <= 3900 for page in pages))
        self.assertEqual("".join(pages), original)
        self.assertIn("1500. Участник 1500", pages[-1])

    def test_no_linebreak_very_long_label(self):
        text = "А" * 9123
        pages = split_roster_message(text)
        self.assertEqual([len(x) for x in pages], [3900, 3900, 1323])
        self.assertEqual("".join(pages), text)

    def test_at_limit_and_empty(self):
        text = "А" * 3900
        self.assertEqual(split_roster_message(text), [text])
        self.assertEqual(split_roster_message(""), ["Список пока пуст."])
        with self.assertRaises(ValueError):
            split_roster_message(text, max_length=4097)

    def test_sender_receives_every_page_in_order(self):
        sent = []
        async def send(text, **kwargs):
            sent.append((text, kwargs))
        original = "строка\n" * 2000
        count = asyncio.run(send_roster_pages(send, original, parse_mode=None))
        self.assertEqual(count, len(sent))
        self.assertEqual("".join(row[0] for row in sent), original)
        self.assertTrue(all(row[1]["parse_mode"] is None for row in sent))


if __name__ == "__main__":
    unittest.main()
