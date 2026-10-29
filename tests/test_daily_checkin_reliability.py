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
    def setUp(self):
        # This suite tests the explicitly enabled daily check-in. Disabled
        # button behavior has a separate regression test below.
        active = patch.object(handlers, "is_checkin_gate_enabled", return_value=True)
        active.start()
        self.addCleanup(active.stop)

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

    def test_disabled_old_button_never_writes_or_queries(self):
        cb = self._callback("daily_checkin_" + DATE)
        with (
            patch.object(handlers, "is_checkin_gate_enabled", return_value=False),
            patch.object(handlers, "_write_daily_checkin") as write,
            patch.object(handlers, "_finish_daily_checkin") as finish,
            patch.object(handlers, "safe_callback_answer", new_callable=AsyncMock) as ack,
        ):
            self._run(handlers.handle_daily_checkin(cb))
            self.assertIn("отключена", ack.await_args.args[1])
            write.assert_not_called()
            finish.assert_not_called()

    def test_group_keyboard_includes_counter_and_status(self):
        kb = handlers.checkin_keyboard(CHAT, DATE, 9)
        labels = [button.text for row in kb.inline_keyboard for button in row]
        self.assertEqual(labels, ["✅ Я здесь (9)", "🔎 Моя отметка"])

    def test_publish_does_not_store_date_before_telegram_delivery(self):
        import inspect
        source = inspect.getsource(handlers.maybe_post_daily_checkin)
        self.assertLess(source.index("sent = await bot.send_message("),
                        source.index("await _run_bot_db(_persist_daily_checkin_post"))
        self.assertLess(source.index("await _run_bot_db(_persist_daily_checkin_post"),
                        source.index("await bot.delete_message("))
        self.assertIn("db.db.commit()", inspect.getsource(handlers._persist_daily_checkin_post))

    def test_group_counter_has_serialization_lock(self):
        import inspect
        source = inspect.getsource(handlers.handle_daily_checkin)
        self.assertIn("async with board_lock:", source)
        self.assertIn("await safe_callback_answer(", source)
        self.assertLess(source.index("await safe_callback_answer(\n        callback,\n        \"✅ Вы отметились сегодня"),
                        source.index("async with board_lock:"))



class DailyCheckinAdminMenuTests(unittest.TestCase):
    def test_admin_menu_only_has_today_list_gate_and_back(self):
        from keyboards import Keyboards
        for state, expected in (
            (False, "🔒 Включить барьер до отметки"),
            (True, "🔓 Выключить барьер до отметки"),
        ):
            with self.subTest(enabled=state):
                keyboard = Keyboards.admin_activity_reply(True, state)
                self.assertEqual(
                    [button.text for row in keyboard.keyboard for button in row],
                    ["✅ Список отметившихся", expected, "🔙 Назад"],
                )

    def test_today_list_excludes_unchecked_accounts_even_if_tracked(self):
        from unittest.mock import MagicMock
        db = MagicMock()
        db.get_today_checkin_user_ids.return_value = {USER, USER + 2}
        db.get_all_chat_members_activity.return_value = [
            SimpleNamespace(user_id=USER, username="clicked", full_name="Clicked"),
            SimpleNamespace(user_id=USER + 1, username="silent", full_name="Silent"),
            SimpleNamespace(user_id=USER + 2, username=None, full_name="Second"),
        ]
        ctx = MagicMock()
        ctx.__enter__.return_value = db
        with (
            patch.object(handlers, "Database", return_value=ctx),
            patch.object(handlers, "now_local", return_value=datetime(2026, 10, 28, 13)),
            patch.object(handlers, "admin_badge", return_value=""),
        ):
            text, page, total = handlers.build_today_checkin_list_text(CHAT, 0)
        self.assertIn("@clicked", text)
        self.assertIn("Second", text)
        self.assertNotIn("@silent", text)
        self.assertIn("Всего отметившихся: *2*", text)
        self.assertEqual((page, total), (0, 1))

    def test_enabling_barrier_restores_module_and_posts_daily_button(self):
        from unittest.mock import MagicMock
        async def run():
            db = MagicMock()
            ctx = MagicMock()
            ctx.__enter__.return_value = db
            msg = SimpleNamespace(
                from_user=SimpleNamespace(id=USER),
                bot=object(),
                answer=AsyncMock(return_value=SimpleNamespace(message_id=123)),
            )
            with (
                patch.object(handlers, "is_admin", return_value=True),
                patch.object(handlers, "is_checkin_gate_enabled", return_value=False),
                patch.object(handlers, "get_activity_module_enabled", return_value=False),
                patch.object(handlers, "set_activity_module_enabled") as enable,
                patch.object(handlers, "Database", return_value=ctx),
                patch.object(handlers, "maybe_post_daily_checkin", new_callable=AsyncMock) as post,
                patch.object(handlers, "get_welcome_chat_id", return_value=None),
                patch.object(handlers, "clear_previous_tab_after", new_callable=AsyncMock),
            ):
                await handlers.handle_checkin_gate_toggle_btn(msg)
            enable.assert_called_once_with(True)
            db.set_setting.assert_called_once_with("checkin_gate_enabled", "1")
            post.assert_awaited_once()

        asyncio.run(run())

    def test_disabling_barrier_does_not_disable_activity(self):
        from unittest.mock import MagicMock
        async def run():
            db = MagicMock()
            ctx = MagicMock()
            ctx.__enter__.return_value = db
            msg = SimpleNamespace(
                from_user=SimpleNamespace(id=USER),
                bot=object(),
                answer=AsyncMock(return_value=SimpleNamespace(message_id=123)),
            )
            with (
                patch.object(handlers, "is_admin", return_value=True),
                patch.object(handlers, "is_checkin_gate_enabled", return_value=True),
                patch.object(handlers, "get_activity_module_enabled", return_value=True),
                patch.object(handlers, "set_activity_module_enabled") as enable,
                patch.object(handlers, "Database", return_value=ctx),
                patch.object(handlers, "maybe_post_daily_checkin", new_callable=AsyncMock) as post,
                patch.object(handlers, "get_welcome_chat_id", return_value=None),
                patch.object(handlers, "clear_previous_tab_after", new_callable=AsyncMock),
            ):
                await handlers.handle_checkin_gate_toggle_btn(msg)
            enable.assert_not_called()
            db.set_setting.assert_any_call("checkin_gate_enabled", "0")
            db.set_setting.assert_any_call("last_checkin_post_at", "")
            db.set_setting.assert_any_call("last_checkin_message_id", "")
            post.assert_not_awaited()

        asyncio.run(run())

    def test_old_dangerous_activity_controls_no_longer_registered(self):
        forbidden_names = {
            "handle_admin_activity_inactive_list_btn",
            "handle_admin_activity_delmenu_btn",
            "handle_admin_activity_toggle_btn",
            "handle_admin_activity_refresh_btn",
            "handle_activity_reset_btn",
            "activity_reset_confirm",
            "admin_activity_kick",
        }
        self.assertTrue(forbidden_names.isdisjoint(set(vars(handlers))))


if __name__ == "__main__":
    unittest.main()
