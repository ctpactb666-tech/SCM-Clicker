"""Payment isolation and safe topup routing for both SCM collection slots."""
import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base
from database import Database
import handlers


class CollectionPaymentIsolationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="scm-payment-slots-")
        self.addCleanup(tmp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(tmp.name, "test.db"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sess = sessionmaker(bind=engine)
        patcher = patch("database.SessionLocal", sess)
        patcher.start()
        self.addCleanup(patcher.stop)
        with Database() as db:
            db.configure_collection_slot(1, status="open", chat_id=-100111, topic_id=11)
            db.configure_collection_slot(2, status="draft", chat_id=-100222, topic_id=22,
                settings_json=json.dumps({
                    "max_donat": 10, "ticket_price": 100,
                    "payment_method": "sbp",
                    "payment_details": "Старые реквизиты №2"
                }, ensure_ascii=False))
            db.set_setting("payment_method", "sbp")
            db.set_setting("payment_details_sbp", "Реквизиты №1")

    def test_payment_second_slot_does_not_touch_first_or_prices(self):
        with Database() as db:
            current = db.get_collection_two_payment()
            self.assertEqual(current["method"], "sbp")
            saved = db.update_collection_two_payment(
                "ip", "📱 +7 900 000-00-00\n🏦 Банк сбора №2")
            self.assertEqual(saved["method"], "ip")
            self.assertIn("Банк сбора №2", saved["details"])
            self.assertEqual(db.get_setting("payment_method"), "sbp")
            self.assertEqual(db.get_setting("payment_details_sbp"), "Реквизиты №1")
            self.assertEqual(json.loads(db.get_collection_slot(2).settings_json)["ticket_price"], 100)
            self.assertEqual(handlers.build_payment_edit_text(2).count("Реквизиты №1"), 0)

    def test_reject_invalid_method_and_wrong_round_status(self):
        with Database() as db:
            with self.assertRaises(ValueError):
                db.update_collection_two_payment("unknown", "12345")
            with self.assertRaises(ValueError):
                db.update_collection_two_payment("sbp", "")
            db.configure_collection_slot(2, status="finished")
            with self.assertRaises(ValueError):
                db.update_collection_two_payment("sbp", "Новые реквизиты")
            self.assertEqual(db.get_collection_two_payment()["method"], "sbp")

    def _callback(self, data="payment_slot:2"):
        return SimpleNamespace(
            data=data, from_user=SimpleNamespace(id=91234),
            message=SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                answer=AsyncMock(),
            ),
            answer=AsyncMock(),
        )

    def test_ordinary_admin_cannot_enter_payment_two(self):
        cb = self._callback()
        state = SimpleNamespace(clear=AsyncMock())
        with patch.object(handlers, "is_admin", return_value=True), \
             patch.object(handlers, "is_super_admin", return_value=False):
            asyncio.run(handlers.handle_payment_slot_choice(cb, state))
        cb.answer.assert_awaited_once()
        self.assertIn("Доступ запрещён", cb.answer.await_args.args[0])
        state.clear.assert_not_awaited()
        cb.message.answer.assert_not_awaited()

    def test_payment_two_selection_is_local_and_stored_in_admin_context(self):
        cb = self._callback()
        state = SimpleNamespace(clear=AsyncMock())
        with patch.object(handlers, "is_admin", return_value=True), \
             patch.object(handlers, "is_super_admin", return_value=True), \
             patch.object(handlers, "clear_previous_tab_after", new_callable=AsyncMock):
            cb.message.answer.return_value = SimpleNamespace(message_id=765)
            asyncio.run(handlers.handle_payment_slot_choice(cb, state))
        state.clear.assert_awaited_once()
        self.assertEqual(handlers.temp_data[91234]["payment_collection_slot"], 2)
        args, kwargs = cb.message.answer.await_args
        self.assertIn("СБОР №2", args[0])
        self.assertIsNone(kwargs["parse_mode"])

    def test_topup_two_never_routes_into_legacy_participant(self):
        cb = self._callback("topup_slot:2")
        state = SimpleNamespace(clear=AsyncMock())
        with patch.object(handlers, "is_admin", return_value=True), \
             patch.object(handlers, "is_super_admin", return_value=True):
            asyncio.run(handlers.handle_topup_slot_choice(cb, state))
        self.assertIn("ДОКУПКА — СБОР №2", cb.message.answer.await_args.args[0])
        self.assertEqual(handlers.temp_data[91234]["topup_collection_slot"], 2)
        state.clear.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
