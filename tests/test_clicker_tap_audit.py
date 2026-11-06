"""Read-only SCM Clicker / SCM Bot tap earnings audit regressions."""
import os
import tempfile
import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from clicker_api import ClickerTap
from models import PlusPoint, BankTotals, BankLedger
from audit_clicker_taps import audit_tap_earnings


class TapAuditTests(unittest.TestCase):
    def setUp(self):
        self.paths = []
        engines = []
        for prefix in ("tap-local-", "tap-bot-"):
            fd, path = tempfile.mkstemp(prefix=prefix, suffix=".sqlite3")
            os.close(fd)
            self.paths.append(path)
            engines.append(create_engine("sqlite:///" + path))
        self.local_engine, self.bot_engine = engines
        ClickerTap.__table__.create(self.local_engine)
        BankTotals.create(self.bot_engine)
        BankLedger.create(self.bot_engine)
        PlusPoint.__table__.create(self.bot_engine)
        self.local_sessions = sessionmaker(bind=self.local_engine)
        self.bot_sessions = sessionmaker(bind=self.bot_engine)

    def tearDown(self):
        self.local_engine.dispose()
        self.bot_engine.dispose()
        for path in self.paths:
            os.unlink(path)

    def audit(self, **kwargs):
        return audit_tap_earnings(clicker_session_factory=self.local_sessions,
                                  bot_session_factory=self.bot_sessions, **kwargs)

    def test_matching_credits_and_fractional_carry(self):
        with self.local_sessions() as session:
            session.add_all([
                ClickerTap(user_id=101, gain=0.5, tap_count=1),
                ClickerTap(user_id=101, gain=0.6, tap_count=1),
            ])
            session.commit()
        with self.bot_sessions() as session:
            session.add(PlusPoint(chat_id=1, giver_id=101, receiver_id=101,
                                  amount=1, reason="clicker_tap"))
            session.commit()
        result = self.audit()
        self.assertEqual(result["users_checked"], 1)
        self.assertEqual(result["suspected_mismatches"], 0)
        self.assertEqual(result["total_bot_tap_credits"], 1)
        with self.bot_sessions() as session:
            self.assertEqual(session.query(PlusPoint).count(), 1)

    def test_missing_bot_credits_only_reported_never_added(self):
        with self.local_sessions() as session:
            session.add(ClickerTap(user_id=102, gain=8, tap_count=8))
            session.commit()
        result = self.audit()
        self.assertEqual(result["suspected_mismatches"], 1)
        self.assertEqual(result["examples"][0]["user_id"], 102)
        with self.bot_sessions() as session:
            self.assertEqual(session.query(PlusPoint).count(), 0)

    def test_other_bot_credit_reasons_are_excluded(self):
        with self.local_sessions() as session:
            session.add(ClickerTap(user_id=103, gain=5, tap_count=5))
            session.commit()
        with self.bot_sessions() as session:
            session.add(PlusPoint(chat_id=1, giver_id=1, receiver_id=103,
                                  amount=5, reason="admin_grant"))
            session.commit()
        self.assertEqual(self.audit()["suspected_mismatches"], 1)

    def test_limits_are_validated(self):
        for bad in (0, -1, 10001, True, "100"):
            with self.assertRaises(ValueError):
                self.audit(limit=bad)
        with self.assertRaises(ValueError):
            self.audit(tolerance=-1)


if __name__ == "__main__":
    unittest.main()
