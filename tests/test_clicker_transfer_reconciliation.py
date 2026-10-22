"""The transfer reconciliation audit must be read-only unless --apply is selected."""
import os
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import reconcile_clicker_transfers as recon
from clicker_api import ClickerTransfer, ClickerTransferAudit
from models import ClickerTransferReceipt


class TransferReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.paths = []
        engines = []
        for label in ("bot", "clicker"):
            fd, path = tempfile.mkstemp(prefix="scm-" + label + "-", suffix=".sqlite3")
            os.close(fd)
            self.paths.append(path)
            engines.append(create_engine("sqlite:///" + path))
        self.bot_engine, self.clicker_engine = engines
        ClickerTransferReceipt.__table__.create(self.bot_engine)
        ClickerTransfer.__table__.create(self.clicker_engine)
        ClickerTransferAudit.__table__.create(self.clicker_engine)
        self.bot_sessions = sessionmaker(bind=self.bot_engine)
        self.clicker_sessions = sessionmaker(bind=self.clicker_engine)
        self.patches = [
            patch.object(recon, "BotSessionLocal", self.bot_sessions),
            patch.object(recon, "SessionLocal", self.clicker_sessions),
        ]
        for item in self.patches:
            item.start()
        with self.bot_sessions() as session:
            for n in range(3):
                session.add(ClickerTransferReceipt(
                    sender_id=100 + n, request_key=f"transfer-key-{n}",
                    receiver_id=200, debit_amount=100,
                    credited_amount=70, commission_amount=30,
                ))
            session.commit()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.bot_engine.dispose()
        self.clicker_engine.dispose()
        for path in self.paths:
            os.unlink(path)

    def test_dry_run_never_writes(self):
        report = recon.reconcile_transfers(batch_size=2)
        self.assertEqual(report, dict(
            scanned=3, missing=3, repaired=0, conflicts=0, errors=0,
        ))
        with self.clicker_sessions() as db:
            self.assertEqual(db.query(ClickerTransfer).count(), 0)
            self.assertEqual(db.query(ClickerTransferAudit).count(), 0)

    def test_repair_is_repeatable_without_duplicates(self):
        first = recon.reconcile_transfers(apply=True, batch_size=2)
        self.assertEqual(first["repaired"], 3)
        second = recon.reconcile_transfers(apply=True, batch_size=2)
        self.assertEqual(second["repaired"], 0)
        self.assertEqual(second["missing"], 0)
        with self.clicker_sessions() as db:
            self.assertEqual(db.query(ClickerTransfer).count(), 3)
            self.assertEqual(db.query(ClickerTransferAudit).count(), 3)

    def test_detects_conflicting_local_receipt_without_overwrite(self):
        with self.clicker_sessions() as db:
            db.add(ClickerTransferAudit(
                sender_id=100, request_key="transfer-key-0",
                receiver_id=999, amount=70, commission=30,
            ))
            db.commit()
        report = recon.reconcile_transfers(apply=True, batch_size=1)
        self.assertEqual(report["conflicts"], 1)
        self.assertEqual(report["repaired"], 2)
        with self.clicker_sessions() as db:
            self.assertEqual(db.query(ClickerTransferAudit).filter_by(
                sender_id=100,
            ).one().receiver_id, 999)

    def test_rejects_invalid_batch_sizes(self):
        for value in (0, 1001, True, -1, "200"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    recon.reconcile_transfers(batch_size=value)


if __name__ == "__main__":
    unittest.main()
