"""Operational recovery audit for pending Clicker tap awards."""
import os
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import clicker_api as api
import reconcile_tap_outbox as recon
from models import ClickerTapCreditReceipt, PlusPoint, BankTotals, BankLedger, Settings, BotUserBlock
from party_android_recovery_barrier import BARRIERS


class TapReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.paths = []
        engines = []
        for prefix in ("tap-local-", "tap-bot-"):
            fd, path = tempfile.mkstemp(prefix=prefix, suffix=".sqlite3")
            os.close(fd)
            self.paths.append(path)
            engines.append(create_engine("sqlite:///" + path))
        self.local_engine, self.bot_engine = engines
        api.ClickerTapOutbox.__table__.create(self.local_engine)
        ClickerTapCreditReceipt.__table__.create(self.bot_engine)
        BankTotals.create(self.bot_engine)
        BankLedger.create(self.bot_engine)
        PlusPoint.__table__.create(self.bot_engine)
        Settings.__table__.create(self.bot_engine)
        BotUserBlock.__table__.create(self.bot_engine)
        BARRIERS.create(self.bot_engine)
        BARRIERS.create(self.local_engine)
        self.local_sessions = sessionmaker(bind=self.local_engine)
        self.bot_sessions = sessionmaker(bind=self.bot_engine)
        self.patches = [
            patch.object(recon, "SessionLocal", self.local_sessions),
            patch.object(api, "_bot_db", side_effect=self.bot_sessions),
            patch.object(api, "core_chat_id", return_value=-100),
        ]
        for item in self.patches:
            item.start()
        with self.local_sessions() as db:
            db.add_all([
                api.ClickerTapOutbox(user_id=111, event_key="tap-event-001", amount=2),
                api.ClickerTapOutbox(user_id=111, event_key="tap-event-002", amount=3),
                api.ClickerTapOutbox(user_id=222, event_key="tap-event-003", amount=4),
            ])
            db.commit()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.local_engine.dispose()
        self.bot_engine.dispose()
        for path in self.paths:
            os.remove(path)

    def test_dry_run_is_read_only(self):
        self.assertEqual(recon.reconcile_tap_outbox(), {
            "pending": 3, "users": 2, "delivered": 0, "errors": 0
        })
        with self.bot_sessions() as db:
            self.assertEqual(db.query(PlusPoint).count(), 0)

    def test_repair_in_small_batches_and_retry_is_idempotent(self):
        report = recon.reconcile_tap_outbox(apply=True, batch_size=1)
        self.assertEqual(report["delivered"], 3)
        self.assertEqual(report["errors"], 0)
        self.assertEqual(recon.reconcile_tap_outbox(apply=True)["delivered"], 0)
        with self.bot_sessions() as db:
            self.assertEqual(db.query(PlusPoint).count(), 3)
            self.assertEqual(sum(row.amount for row in db.query(PlusPoint)), 9)

    def test_bot_outage_keeps_all_awards_pending(self):
        with patch.object(api, "_bot_db", side_effect=ConnectionError("unavailable")):
            report = recon.reconcile_tap_outbox(apply=True)
        self.assertEqual(report["errors"], 2)
        self.assertEqual(recon.reconcile_tap_outbox()["pending"], 3)

    def test_bad_batch_sizes_fail_before_modification(self):
        for size in (0, 1001, -1, True, "10"):
            with self.subTest(size=size):
                with self.assertRaises(ValueError):
                    recon.reconcile_tap_outbox(apply=True, batch_size=size)


if __name__ == "__main__":
    unittest.main()
