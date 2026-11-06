"""Regression checks for the local Clicker / SCM Bot E sync watermark."""
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import clicker_api as api
from models import PlusPoint, BankTotals, BankLedger


class ExternalBalanceWatermarkTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        BankTotals.create(self.engine)
        BankLedger.create(self.engine)
        PlusPoint.__table__.create(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.fixed = datetime(2026, 10, 22, 12, 0, 0)
        self.real_datetime = datetime

        fixed = self.fixed
        class FrozenDatetime(datetime):
            @classmethod
            def utcnow(cls):
                return fixed
        self.clock = patch.object(api, "datetime", FrozenDatetime)
        self.bot_db = patch.object(api, "_bot_db", side_effect=lambda: self.sessions())
        self.chat_id = patch.object(api, "core_chat_id", return_value=123)
        self.clock.start()
        self.bot_db.start()
        self.chat_id.start()

    def tearDown(self):
        self.clock.stop()
        self.bot_db.stop()
        self.chat_id.stop()
        self.engine.dispose()

    def add_point(self, when, amount, reason="admin_grant"):
        with self.sessions() as db:
            db.add(PlusPoint(chat_id=123, giver_id=1, receiver_id=777,
                             amount=amount, reason=reason, created_at=when))
            db.commit()

    def test_uses_bounded_time_window_and_keeps_next_transfer(self):
        account = SimpleNamespace(user_id=777, e_balance=2,
                                  last_synced_at=self.fixed - timedelta(hours=1))
        self.add_point(self.fixed - timedelta(minutes=5), 3)
        self.add_point(self.fixed + timedelta(microseconds=1), 4)
        self.add_point(self.fixed - timedelta(minutes=1), 9, "clicker_tap")
        api.refresh_external_balance(None, account)
        self.assertEqual(account.e_balance, 5)
        self.assertEqual(account.last_synced_at, self.fixed)

        # Next sync sees the external grant that arrived after the first watermark.
        next_time = self.fixed + timedelta(minutes=1)
        class NextDatetime(datetime):
            @classmethod
            def utcnow(cls):
                return next_time
        with patch.object(api, "datetime", NextDatetime):
            api.refresh_external_balance(None, account)
        self.assertEqual(account.e_balance, 9)
        self.assertEqual(account.last_synced_at, next_time)

    def test_guest_redemption_debit_reaches_clicker_without_double_counting_taps(self):
        """An 8000 E guest purchase in SCM Bot reduces the Clicker view too."""
        account = SimpleNamespace(
            user_id=777, e_balance=10000,
            last_synced_at=self.fixed - timedelta(hours=1),
        )
        self.add_point(self.fixed - timedelta(minutes=5), -8000, "redeem_guest2")
        # Already credited locally; must never count this Clicker tap a second time.
        self.add_point(self.fixed - timedelta(minutes=2), 1, "clicker_tap")
        api.refresh_external_balance(None, account)
        self.assertEqual(account.e_balance, 2000)
        self.assertEqual(account.last_synced_at, self.fixed)
        api.refresh_external_balance(None, account)
        self.assertEqual(account.e_balance, 2000)

    def test_first_sync_uses_prequery_watermark(self):
        account = SimpleNamespace(user_id=777, e_balance=0, last_synced_at=None)
        with patch.object(api, "core_balance", return_value=11):
            api.refresh_external_balance(None, account)
        self.assertEqual(account.e_balance, 11)
        self.assertEqual(account.last_synced_at, self.fixed)


if __name__ == "__main__":
    unittest.main()
