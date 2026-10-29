"""Regression tests for SCM participation-history UI and Telegram-safe paging."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import handlers
from database import Database
from models import Base, ParticipantRole


USER = 521285508


class HistoryScreenTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        self.db_patch = patch("database.SessionLocal", self.Session)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        Database._settings_cache.clear()
        self.addCleanup(Database._settings_cache.clear)
        self.addCleanup(self.engine.dispose)

    def test_empty_history_loads_without_error(self):
        text, keyboard = asyncio.run(handlers.render_participation_history(USER, 0))
        self.assertIn("Пока нет записей", text)
        self.assertIsNone(keyboard)

    def test_populated_history_uses_safe_html_and_multiple_pages(self):
        with Database() as db:
            for number in range(12):
                db.add_participation_history({
                    "user_id": USER,
                    "event_name": f"SCM <вечер> & test_{number}",
                    "event_date": "29.10.2026",
                    "role": ParticipantRole.RUBY,
                    "tickets": 0,
                    "ruby_amount": 200,
                })
        text, keyboard = asyncio.run(handlers.render_participation_history(USER, 0))
        self.assertIn("Всего участий: <b>12</b>", text)
        self.assertIn("алмазов всего: 2400", text)
        self.assertIn("SCM &lt;вечер&gt; &amp; test_", text)
        self.assertNotIn("<вечер>", text)
        self.assertEqual(keyboard.inline_keyboard[0][-1].callback_data, "history_page_1")
        self.assertEqual(len([line for line in text.splitlines()
                              if line.startswith(tuple(f"{i}. " for i in range(1, 11)))]), 10)

        second, keyboard_two = asyncio.run(handlers.render_participation_history(USER, 1))
        self.assertIn("11. SCM", second)
        self.assertIn("12. SCM", second)
        self.assertEqual(keyboard_two.inline_keyboard[0][0].callback_data, "history_page_0")

    def test_history_reply_uses_html_not_markdown_for_user_generated_names(self):
        with Database() as db:
            db.add_participation_history({
                "user_id": USER, "event_name": "Name_[]<>&",
                "event_date": "29.10.2026", "role": ParticipantRole.DONAT,
                "tickets": 2, "ruby_amount": 0,
            })
        msg = SimpleNamespace(from_user=SimpleNamespace(id=USER), answer=AsyncMock())
        asyncio.run(handlers.handle_profile_history_btn(msg))
        self.assertEqual(msg.answer.await_args.kwargs["parse_mode"], "HTML")
        self.assertIn("Name_[]&lt;&gt;&amp;", msg.answer.await_args.args[0])
        self.assertIn("Дилер", msg.answer.await_args.args[0])

    def test_navigation_rejects_invalid_page(self):
        callback = SimpleNamespace(
            data="history_page_bad", from_user=SimpleNamespace(id=USER),
            answer=AsyncMock(),
        )
        asyncio.run(handlers.handle_history_page_nav(callback))
        callback.answer.assert_awaited_once()
        self.assertTrue(callback.answer.await_args.kwargs["show_alert"])


if __name__ == "__main__":
    unittest.main()
