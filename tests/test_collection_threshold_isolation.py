"""Regression tests for independent threshold management in SCM collections."""
import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Database
from models import Base
import handlers


class CollectionThresholdTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="scm-thresholds-")
        self.addCleanup(temp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(temp.name, "test.sqlite3"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine)
        p = patch("database.SessionLocal", sessions)
        p.start()
        self.addCleanup(p.stop)
        self.first = {"max_donat": "11", "max_ruby": "17",
                      "max_tickets": "44", "price_per_ticket": "150"}
        with Database() as db:
            db.configure_collection_slot(1, status="open", chat_id=-100111, topic_id=11)
            db.configure_collection_slot(2, status="open", chat_id=-100222, topic_id=22,
                settings_json=json.dumps({
                    "max_donat": 5, "max_ruby": 4, "max_guest": 2,
                    "max_tickets": 30, "min_tickets": 2, "min_ruby": 200,
                    "ticket_price": 100, "ruby_price": 1, "allow_donat": True,
                    "allow_ruby": True,
                }))
            for key, value in self.first.items():
                db.set_setting(key, value)

    def test_edit_second_thresholds_does_not_touch_first(self):
        with Database() as db:
            db.update_collection_two_threshold("max_ruby", 22)
            db.update_collection_two_threshold("min_tickets", 4)
            db.update_collection_two_threshold("price_per_ticket", 110)
            second = db.get_collection_two_thresholds()
            self.assertEqual(second["max_ruby"], 22)
            self.assertEqual(second["min_tickets"], 4)
            self.assertEqual(second["price_per_ticket"], 110)
            self.assertEqual(json.loads(db.get_collection_slot(2).settings_json)["ticket_price"], 110)
            for key, value in self.first.items():
                self.assertEqual(db.get_setting(key), value)

    def test_second_limit_cannot_drop_below_existing_receipt_backed_tickets(self):
        with Database() as db:
            entry = db.register_collection_two(812300001, "donat", 4)
            self.assertEqual(entry.total_price, 400)
            db.submit_collection_receipt(2, 812300001, "paid-four")
            for key, value in (("max_donat", 0), ("max_tickets", 3)):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    db.update_collection_two_threshold(key, value)
            with self.assertRaises(ValueError):
                db.update_collection_two_threshold("min_tickets", 31)
            self.assertEqual(db.get_collection_two_thresholds()["max_tickets"], 30)
            self.assertEqual(db.get_collection_two_thresholds()["min_tickets"], 2)

    def test_zero_closes_empty_seats_instead_of_restoring_default(self):
        with Database() as db:
            db.update_collection_two_threshold("max_ruby", 0)
            db.update_collection_two_threshold("max_guest", 0)
            db.update_collection_two_threshold("max_donat", 0)
            db.update_collection_two_threshold("max_tickets", 0)
            values = db.get_collection_two_thresholds()
            for code in ("max_ruby", "max_guest", "max_donat", "max_tickets"):
                self.assertEqual(values[code], 0)
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["limit"], 0)
            self.assertEqual(db.get_collection_two_capacity()["donat"]["limit"], 0)
            self.assertEqual(db.get_collection_two_capacity()["tickets"]["limit"], 0)
            self.assertEqual(db.get_setting("max_donat"), "11")

    def test_second_party_count_isolated_and_does_not_touch_both_collections(self):
        with Database() as db:
            db.set_setting("party_count", "77")
            db.set_collection_two_party_count(18)
            self.assertEqual(db.get_collection_two_capacity()["party_count"], 18)
            self.assertEqual(db.get_setting("party_count"), "77")
            with self.assertRaises(ValueError):
                db.set_collection_two_party_count(-1)
            with self.assertRaises(ValueError):
                db.set_collection_two_party_count(1000001)
            self.assertEqual(db.get_collection_two_capacity()["party_count"], 18)
            self.assertEqual(db.get_setting("party_count"), "77")

    def test_second_zero_numeric_input_is_not_auto(self):
        async def check():
            message = SimpleNamespace(
                text="0", bot=object(), from_user=SimpleNamespace(id=123),
                chat=SimpleNamespace(type="private"), answer=AsyncMock()
            )
            state = SimpleNamespace(
                get_data=AsyncMock(return_value={
                    "edit_numeric_code": "max_guest", "edit_numeric_slot": 2,
                    "edit_delta_direction": None,
                }),
                clear=AsyncMock(),
            )
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "is_super_admin", return_value=True),
                  patch.object(handlers, "render_thresholds_menu_reply",
                               new_callable=AsyncMock) as menu,
                  patch.object(handlers, "_threshold_after_update",
                               new_callable=AsyncMock) as board):
                await handlers.process_numeric_setting(message, state)
                menu.assert_awaited_once()
                board.assert_awaited_once()
                state.clear.assert_awaited_once()
            with Database() as db:
                self.assertEqual(db.get_collection_two_thresholds()["max_guest"], 0)
        asyncio.run(check())

    def test_admin_back_clears_pending_threshold_input(self):
        async def check():
            message = SimpleNamespace(
                text="🔙 Назад", from_user=SimpleNamespace(id=123)
            )
            state = SimpleNamespace(clear=AsyncMock())
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "temp_data", {
                      123: {"admin_back_target": "threshold_picker",
                            "threshold_collection_slot": 2}
                  }),
                  patch.object(handlers, "render_thresholds_slot_picker",
                               new_callable=AsyncMock) as picker):
                await handlers.handle_admin_nested_back_btn(message, state)
                state.clear.assert_awaited_once()
                picker.assert_awaited_once_with(message, 123)
        asyncio.run(check())

    def test_second_party_count_text_input_updates_own_board(self):
        async def check():
            message = SimpleNamespace(
                text="19", bot=object(), from_user=SimpleNamespace(id=123),
                chat=SimpleNamespace(type="private"), answer=AsyncMock()
            )
            state = SimpleNamespace(clear=AsyncMock())
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "render_thresholds_menu_reply",
                               new_callable=AsyncMock) as menu,
                  patch.object(handlers, "update_collection_two_slots_message",
                               new_callable=AsyncMock) as board):
                await handlers.save_collection_two_party_counter(message, state)
                state.clear.assert_awaited_once()
                menu.assert_awaited_once()
                board.assert_awaited_once()
            with Database() as db:
                self.assertEqual(db.get_collection_two_capacity()["party_count"], 19)
        asyncio.run(check())

    def test_price_changes_do_not_reprice_existing_entries(self):
        with Database() as db:
            before = db.register_collection_two(812300001, "donat", 2)
            self.assertEqual(before.total_price, 200)
            db.update_collection_two_threshold("price_per_ticket", 180)
            after = db.register_collection_two(812300002, "donat", 2)
            self.assertEqual(after.total_price, 360)
            self.assertEqual(db.get_collection_entry(2, 812300001).total_price, 200)

    def test_invalid_scope_and_status_fail_closed(self):
        with Database() as db:
            for code, value in (("unexpected", 4), ("max_guest", -1),
                                ("max_donat", True), ("price_per_ticket", 1000001)):
                with self.subTest(code=code, value=value), self.assertRaises(ValueError):
                    db.update_collection_two_threshold(code, value)
            db.configure_collection_slot(2, status="finished")
            with self.assertRaises(ValueError):
                db.update_collection_two_threshold("max_guest", 5)
            self.assertEqual(db.get_collection_two_thresholds()["max_guest"], 2)

    def test_legacy_callback_is_slot_one_and_scoped_callback_is_slot_two(self):
        self.assertEqual(
            handlers._threshold_slot_from_callback("admin_delta_up_max_donat:2",
                                                    "admin_delta_up_"),
            ("max_donat", 2))
        self.assertEqual(
            handlers._threshold_slot_from_callback("admin_delta_up_max_donat",
                                                    "admin_delta_up_"),
            ("max_donat", 1))
        self.assertEqual(
            handlers._threshold_slot_from_callback("admin_delta_up_max_donat:8",
                                                    "admin_delta_up_"),
            ("max_donat", 0))

    def test_second_menu_uses_second_settings_and_no_global_party_counter(self):
        with patch.object(handlers, "is_admin", return_value=True), \
             patch.object(handlers, "is_super_admin", return_value=True):
            text = handlers.build_thresholds_menu_text(2)
        self.assertIn("СБОР №2", text)
        self.assertIn("💎 Лимит мест: спонсоры: *4*", text)
        self.assertIn("🎫 Мин. билетов (дилеры): *2*", text)
        self.assertIn("💵 Цена билета, ₽ (дилеры): *100*", text)
        self.assertNotIn("💎 Лимит мест: спонсоры: *17*", text)
        self.assertIn("🎉 Количество вечеринок №2: *0*", text)
        self.assertIn("алмазов", text)

    def _mock_threshold_callback(self, data, user_id=123):
        sent = SimpleNamespace(message_id=202)
        message = SimpleNamespace(
            chat=SimpleNamespace(type="private"),
            answer=AsyncMock(return_value=sent),
        )
        callback = SimpleNamespace(
            data=data, from_user=SimpleNamespace(id=user_id),
            message=message, answer=AsyncMock(),
        )
        state = SimpleNamespace(clear=AsyncMock())
        return callback, state

    def test_threshold_picker_has_back_button_and_correct_return_target(self):
        callback, state = self._mock_threshold_callback("admin_edit_thresholds")
        with (patch.object(handlers, "is_admin", return_value=True),
              patch.object(handlers, "clear_previous_tab_after",
                           new_callable=AsyncMock),
              patch.object(handlers, "temp_data", {})):
            asyncio.run(handlers.render_thresholds_slot_picker(callback.message, 123))
            text, kwargs = callback.message.answer.await_args.args[0], (
                callback.message.answer.await_args.kwargs)
            self.assertIn("Выберите сбор", text)
            buttons = [button.callback_data
                       for row in kwargs["reply_markup"].inline_keyboard
                       for button in row]
            self.assertEqual(buttons,
                             ["threshold_slot:1", "threshold_slot:2",
                              "threshold_picker_back"])
            self.assertEqual(handlers.temp_data[123]["admin_back_target"],
                             "scm_settings")
            self.assertIsNone(handlers.temp_data[123]["threshold_collection_slot"])

    def test_legacy_threshold_link_opens_picker_instead_of_slot_one(self):
        cb, state = self._mock_threshold_callback("admin_edit_thresholds")
        with (patch.object(handlers, "is_admin", return_value=True),
              patch.object(handlers, "render_thresholds_slot_picker",
                           new_callable=AsyncMock) as picker,
              patch.object(handlers, "render_thresholds_menu_reply",
                           new_callable=AsyncMock) as edit):
            asyncio.run(handlers.admin_edit_thresholds(cb, state))
            picker.assert_awaited_once_with(cb.message, 123)
            edit.assert_not_awaited()
            state.clear.assert_awaited_once()
            cb.answer.assert_awaited_once()

    def test_threshold_back_from_picker_returns_to_scm_settings(self):
        cb, state = self._mock_threshold_callback("threshold_picker_back")
        with (patch.object(handlers, "is_admin", return_value=True),
              patch.object(handlers, "_render_back_scm_settings",
                           new_callable=AsyncMock) as settings,
              patch.object(handlers, "temp_data", {
                  123: {"threshold_collection_slot": 2},
              })):
            asyncio.run(handlers.admin_threshold_picker_back(cb, state))
            state.clear.assert_awaited_once()
            settings.assert_awaited_once_with(cb.message, 123)
            self.assertIsNone(handlers.temp_data[123]["threshold_collection_slot"])
            cb.answer.assert_awaited_once()

    def test_both_threshold_slots_open_with_back_navigation(self):
        with (patch.object(handlers, "is_admin", return_value=True),
              patch.object(handlers, "is_super_admin", return_value=True),
              patch.object(handlers, "clear_previous_tab_after",
                           new_callable=AsyncMock),
              patch.object(handlers, "temp_data", {})):
            for slot in (1, 2):
                cb, state = self._mock_threshold_callback(f"threshold_slot:{slot}")
                asyncio.run(handlers.handle_thresholds_slot_choice(cb, state))
                state.clear.assert_awaited_once()
                cb.answer.assert_awaited_once()
                self.assertIn(f"СБОР №{slot}",
                              cb.message.answer.await_args.args[0])
                keyboard = cb.message.answer.await_args.kwargs["reply_markup"]
                self.assertEqual(keyboard.keyboard[-1][0].text, "🔙 Назад")
                self.assertEqual(
                    handlers.temp_data[123]["admin_back_target"], "threshold_picker")

    def test_corrupt_collection_settings_gives_alert_and_keeps_picker(self):
        with Database() as db:
            slot = db.get_collection_slot(2)
            slot.settings_json = "{broken"
            db.db.commit()
        cb, state = self._mock_threshold_callback("threshold_slot:2")
        with (patch.object(handlers, "is_admin", return_value=True),
              patch.object(handlers, "is_super_admin", return_value=True),
              patch.object(handlers, "temp_data", {
                  123: {"admin_back_target": "scm_settings",
                        "threshold_collection_slot": None},
              })):
            asyncio.run(handlers.handle_thresholds_slot_choice(cb, state))
            cb.answer.assert_awaited_once()
            self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
            self.assertIn("Ошибка загрузки порогов", cb.answer.await_args.args[0])
            state.clear.assert_not_awaited()
            self.assertEqual(handlers.temp_data[123]["admin_back_target"],
                             "scm_settings")

    def test_added_admin_can_select_second_collection_without_superadmin(self):
        async def check():
            cb = SimpleNamespace(
                data="threshold_slot:2",
                from_user=SimpleNamespace(id=123),
                message=SimpleNamespace(chat=SimpleNamespace(type="private")),
                answer=AsyncMock(),
            )
            state = SimpleNamespace(clear=AsyncMock())
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "is_super_admin", return_value=False),
                  patch.object(handlers, "Database") as database,
                  patch.object(handlers, "render_thresholds_menu_reply",
                               new_callable=AsyncMock) as render):
                database.return_value.__enter__.return_value.get_collection_slot.return_value = SimpleNamespace(status="draft")
                await handlers.handle_thresholds_slot_choice(cb, state)
            render.assert_awaited_once_with(cb.message, 123, 2)
            cb.answer.assert_awaited_once()
            state.clear.assert_awaited_once()
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
