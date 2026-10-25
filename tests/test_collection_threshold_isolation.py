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

    def test_second_limit_cannot_drop_below_existing_reservations(self):
        with Database() as db:
            entry = db.register_collection_two(812300001, "donat", 4)
            self.assertEqual(entry.total_price, 400)
            for key, value in (("max_donat", 0), ("max_tickets", 3)):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    db.update_collection_two_threshold(key, value)
            with self.assertRaises(ValueError):
                db.update_collection_two_threshold("min_tickets", 31)
            self.assertEqual(db.get_collection_two_thresholds()["max_tickets"], 30)
            self.assertEqual(db.get_collection_two_thresholds()["min_tickets"], 2)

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
        self.assertIn("🎫 Мин. билетов (донатеры): *2*", text)
        self.assertIn("💵 Цена билета, ₽ (донатеры): *100*", text)
        self.assertNotIn("💎 Лимит мест: спонсоры: *17*", text)

    def test_non_superadmin_cannot_select_second_collection(self):
        async def check():
            cb = SimpleNamespace(
                data="threshold_slot:2",
                from_user=SimpleNamespace(id=123),
                message=SimpleNamespace(chat=SimpleNamespace(type="private")),
                answer=AsyncMock(),
            )
            state = SimpleNamespace(clear=AsyncMock())
            with patch.object(handlers, "is_admin", return_value=True), \
                 patch.object(handlers, "is_super_admin", return_value=False):
                await handlers.handle_thresholds_slot_choice(cb, state)
            cb.answer.assert_awaited_once()
            self.assertIn("Доступ запрещён", cb.answer.await_args.args[0])
            state.clear.assert_not_awaited()
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
