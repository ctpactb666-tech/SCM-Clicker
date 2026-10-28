"""SCM group daily check-in: first, repeated and historical marks.

Uses a temporary isolated SQLite database; never touches Bothost or users.
"""
import asyncio
import os
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import handlers
from database import Database
from models import Base, ChatActivityDaily


DATE = "2026-10-28"
CHAT = -1003786224111
USER = 123456789


class DailyCheckinDatabaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="scm-checkin-")
        self.addCleanup(temp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(temp.name, "database.sqlite3"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        p = patch("database.SessionLocal", sessionmaker(bind=engine))
        p.start()
        self.addCleanup(p.stop)

    def test_first_mark_repeated_mark_and_status(self):
        with Database() as db:
            self.assertTrue(db.mark_daily_checkin(CHAT, USER, DATE))
            self.assertFalse(db.mark_daily_checkin(CHAT, USER, DATE))
            self.assertTrue(db.has_checked_in_today(CHAT, USER, DATE))
            self.assertEqual(db.get_today_checkin_user_ids(CHAT, DATE), {USER})
            self.assertFalse(db.has_checked_in_today(CHAT, USER + 1, DATE))

    def test_historical_duplicate_false_row_does_not_hide_true_row(self):
        with Database() as db:
            db.db.add(ChatActivityDaily(chat_id=CHAT, user_id=USER,
                                         date=DATE, checked_in=False, message_count=1))
            db.db.add(ChatActivityDaily(chat_id=CHAT, user_id=USER,
                                         date=DATE, checked_in=True, message_count=0))
            db.db.commit()
            self.assertFalse(db.mark_daily_checkin(CHAT, USER, DATE))
            self.assertTrue(db.has_checked_in_today(CHAT, USER, DATE))
            self.assertEqual(db.get_today_checkin_user_ids(CHAT, DATE), {USER})

    def test_historical_duplicate_unchecked_rows_all_marked(self):
        with Database() as db:
            for _ in range(2):
                db.db.add(ChatActivityDaily(chat_id=CHAT, user_id=USER,
                                             date=DATE, checked_in=False))
            db.db.commit()
            self.assertTrue(db.mark_daily_checkin(CHAT, USER, DATE))
            rows = db.db.query(ChatActivityDaily).filter_by(
                chat_id=CHAT, user_id=USER, date=DATE).all()
            self.assertTrue(all(row.checked_in for row in rows))
            self.assertFalse(db.mark_daily_checkin(CHAT, USER, DATE))


class DailyCheckinTelegramTests(unittest.TestCase):
    def _callback(self, payload):
        message = SimpleNamespace(
            chat=SimpleNamespace(id=CHAT, type="supergroup"),
            edit_reply_markup=AsyncMock(),
        )
        bot = SimpleNamespace(send_message=AsyncMock(), delete_message=AsyncMock())
        return SimpleNamespace(
            data=payload, message=message, bot=bot,
            from_user=SimpleNamespace(id=USER, full_name="Player", username="player"),
        )

    def _run(self, coro):
        return asyncio.run(coro)

    def test_first_press_acknowledged_even_if_counter_update_fails(self):
        cb = self._callback("daily_checkin_" + DATE)
        cb.message.edit_reply_markup.side_effect = RuntimeError("Telegram busy")
        with (
            patch.object(handlers, "now_local", return_value=datetime(2026, 10, 28, 13)),
            patch.object(handlers, "_write_daily_checkin", return_value=True),
            patch.object(handlers, "_finish_daily_checkin", return_value=(2, None)),
            patch.object(handlers, "safe_callback_answer", new_callable=AsyncMock) as ack,
        ):
            self._run(handlers.handle_daily_checkin(cb))
            ack.assert_awaited_once()
            self.assertIn("Вы отметились сегодня", ack.await_args.args[1])
            self.assertTrue(ack.await_args.kwargs["show_alert"])
            # Confirmation stays in the GROUP popup; no personal bot message.
            cb.bot.send_message.assert_not_awaited()
            cb.message.edit_reply_markup.assert_awaited_once()

    def test_repeat_press_confirms_without_any_personal_message(self):
        cb = self._callback("daily_checkin_" + DATE)
        with (
            patch.object(handlers, "now_local", return_value=datetime(2026, 10, 28, 13)),
            patch.object(handlers, "_write_daily_checkin", return_value=False),
            patch.object(handlers, "_finish_daily_checkin", return_value=(2, None)),
            patch.object(handlers, "safe_callback_answer", new_callable=AsyncMock) as ack,
        ):
            self._run(handlers.handle_daily_checkin(cb))
            self.assertIn("УЖЕ отметились", ack.await_args.args[1])
            cb.bot.send_message.assert_not_awaited()

    def test_old_button_cannot_mark_current_day(self):
        cb = self._callback("daily_checkin_2026-10-27")
        with (
            patch.object(handlers, "now_local", return_value=datetime(2026, 10, 28, 13)),
            patch.object(handlers, "_write_daily_checkin") as write,
            patch.object(handlers, "safe_callback_answer", new_callable=AsyncMock) as ack,
        ):
            self._run(handlers.handle_daily_checkin(cb))
            self.assertIn("старая кнопка", ack.await_args.args[1])
            write.assert_not_called()

    def test_my_status_checks_only_caller(self):
        cb = self._callback("daily_check_status_" + DATE)
        with (
            patch.object(handlers, "now_local", return_value=datetime(2026, 10, 28, 13)),
            patch.object(handlers, "_read_daily_checkin", return_value=True) as read,
            patch.object(handlers, "safe_callback_answer", new_callable=AsyncMock) as ack,
        ):
            self._run(handlers.handle_daily_checkin_status(cb))
            read.assert_called_once_with(CHAT, USER, DATE)
            self.assertIn("уже отметились", ack.await_args.args[1])
            cb.bot.send_message.assert_not_awaited()

    def test_group_keyboard_includes_counter_and_status(self):
        kb = handlers.checkin_keyboard(CHAT, DATE, 9)
        labels = [button.text for row in kb.inline_keyboard for button in row]
        self.assertEqual(labels, ["✅ Я здесь (9)", "🔎 Моя отметка"])

    def test_publish_does_not_store_date_before_telegram_delivery(self):
        import inspect
        source = inspect.getsource(handlers.maybe_post_daily_checkin)
        self.assertLess(source.index("sent = await bot.send_message("),
                        source.index("settings = {"))
        self.assertLess(source.index("db.db.commit()"),
                        source.index("await bot.delete_message("))

    def test_group_counter_has_serialization_lock(self):
        import inspect
        source = inspect.getsource(handlers.handle_daily_checkin)
        self.assertIn("async with board_lock:", source)
        self.assertIn("await safe_callback_answer(", source)
        self.assertLess(source.index("await safe_callback_answer(\n        callback,\n        \"✅ Вы отметились сегодня"),
                        source.index("async with board_lock:"))


if __name__ == "__main__":
    unittest.main()
