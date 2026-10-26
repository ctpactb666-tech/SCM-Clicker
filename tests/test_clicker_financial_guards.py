"""Isolated SCM Clicker financial authorization and concurrent BOT E spend tests.

Tests use a temporary SQLite database, never production connections.
"""
import asyncio
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker

import clicker_api as api
from models import PlusPoint


class ClickerFinancialGuardsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="scm-clicker-finance-")
        self.addCleanup(self.temp.cleanup)
        self.engine = create_engine(
            "sqlite:///" + os.path.join(self.temp.name, "ledger.sqlite3"),
            connect_args={"timeout": 20, "check_same_thread": False},
        )
        self.addCleanup(self.engine.dispose)
        PlusPoint.__table__.create(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        with self.sessions() as session:
            session.add(PlusPoint(chat_id=100, giver_id=444, receiver_id=444,
                                  amount=10, reason="opening_test_balance"))
            session.commit()

    def test_saved_role_cannot_reenable_a_revoked_administrator(self):
        with (patch.object(api, "ROOT_ADMINS", set()),
              patch.object(api, "_bot_admin_ids", return_value={222}),
              patch.object(api, "_admin_roles", return_value={
                  "111": {"role": "admin"},
                  "222": {"role": "moderator", "perms": ["users"]},
              })):
            self.assertEqual(api.get_role_info(None, 111), (None, set()))
            self.assertFalse(api.has_perm(None, 111, "users"))
            self.assertEqual(api.get_role_info(None, 222),
                             ("moderator", {"users"}))
            self.assertFalse(api.has_perm(None, 222, "payments"))

    def test_user_moderator_cannot_adjust_anyones_e_balance(self):
        request = SimpleNamespace(json=AsyncMock(return_value={
            "field": "e_balance", "user_id": 444, "value": 5000,
        }))
        fake_session = MagicMock()
        with (patch.object(api, "admin_guard", return_value=(222, {})),
              patch.object(api, "has_perm",
                           side_effect=lambda db, uid, perm: perm == "users"),
              patch.object(api, "SessionLocal", return_value=fake_session),
              patch.object(api, "set_core_balance_atomic") as adjust):
            result = asyncio.run(api.admin_user_adjust(request))
            self.assertEqual(result.status, 403)
            adjust.assert_not_called()

    def test_two_parallel_spends_cannot_overdraft_or_double_debit(self):
        barrier = threading.Barrier(2)
        with (patch.object(api, "_bot_db", side_effect=self.sessions),
              patch.object(api, "core_chat_id", return_value=100)):
            def spend(_):
                barrier.wait(timeout=10)
                return api.debit_core_balance_atomic(444, 8, "gift_purchase")
            with ThreadPoolExecutor(max_workers=2) as pool:
                result = list(pool.map(spend, range(2)))
        self.assertEqual(result.count(True), 1)
        self.assertEqual(result.count(False), 1)
        with self.sessions() as session:
            total = session.query(func.sum(PlusPoint.amount)).filter_by(
                receiver_id=444, chat_id=100).scalar()
            self.assertEqual(total, 2)
            self.assertEqual(session.query(PlusPoint).filter_by(
                reason="gift_purchase").count(), 1)

    def test_admin_set_is_serialized_with_other_e_spends(self):
        with (patch.object(api, "_bot_db", side_effect=self.sessions),
              patch.object(api, "core_chat_id", return_value=100)):
            self.assertTrue(api.debit_core_balance_atomic(444, 6, "clicker_upgrade"))
            self.assertEqual(api.set_core_balance_atomic(444, 12, 777), 8)
            self.assertFalse(api.debit_core_balance_atomic(444, 13, "tour_join"))
        with self.sessions() as session:
            self.assertEqual(session.query(func.sum(PlusPoint.amount)).filter_by(
                receiver_id=444, chat_id=100).scalar(), 12)

    def test_invalid_prices_do_not_open_or_mutate_balance_ledger(self):
        with patch.object(api, "_bot_db") as get_db:
            for price in (0, -1, True, 1.5, (1 << 31)):
                with self.subTest(price=price), self.assertRaises(ValueError):
                    api.debit_core_balance_atomic(444, price, "gift_purchase")
            get_db.assert_not_called()

    def test_invalid_manual_adjustment_rejected_before_db(self):
        with patch.object(api, "_bot_db") as get_db:
            for amount in (True, -1, (1 << 31), "100"):
                with self.subTest(amount=amount), self.assertRaises(ValueError):
                    api.set_core_balance_atomic(444, amount, 777)
            get_db.assert_not_called()


if __name__ == "__main__":
    unittest.main()
