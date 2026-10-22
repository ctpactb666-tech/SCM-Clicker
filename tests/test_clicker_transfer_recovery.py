"""Test recovery when the BOT E ledger committed but local Clicker history did not."""
import os
import tempfile
import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from clicker_api import (
    Base, ClickerTransfer, ClickerTransferAudit, mirror_committed_transfer
)
from models import ClickerTransferReceipt


class ClickerTransferRecoveryTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(prefix="scm-clicker-repair-", suffix=".sqlite3")
        os.close(fd)
        self.engine = create_engine("sqlite:///" + self.path)
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()
        self.receipt = ClickerTransferReceipt(
            sender_id=101, request_key="stable-request-01",
            receiver_id=202, debit_amount=100, credited_amount=70,
            commission_amount=30,
        )

    def tearDown(self):
        self.session.close()
        self.engine.dispose()
        os.remove(self.path)

    def test_recovery_is_safe_after_repeat_and_new_session(self):
        self.assertTrue(mirror_committed_transfer(
            self.session, 101, "stable-request-01", self.receipt
        ))
        self.assertFalse(mirror_committed_transfer(
            self.session, 101, "stable-request-01", self.receipt
        ))
        self.assertEqual(self.session.query(ClickerTransfer).count(), 1)
        self.assertEqual(self.session.query(ClickerTransferAudit).count(), 1)
        self.session.close()
        self.session = sessionmaker(bind=self.engine)()
        self.assertFalse(mirror_committed_transfer(
            self.session, 101, "stable-request-01", self.receipt
        ))
        self.assertEqual(self.session.query(ClickerTransfer).count(), 1)

    def test_reuse_of_same_key_with_different_receipt_is_rejected(self):
        mirror_committed_transfer(self.session, 101, "stable-request-01", self.receipt)
        altered = ClickerTransferReceipt(
            sender_id=101, request_key="stable-request-01",
            receiver_id=303, debit_amount=100, credited_amount=70,
            commission_amount=30,
        )
        with self.assertRaises(ValueError):
            mirror_committed_transfer(self.session, 101, "stable-request-01", altered)
        self.assertEqual(self.session.query(ClickerTransfer).count(), 1)

    def test_invalid_receipt_does_not_create_local_history(self):
        with self.assertRaises(ValueError):
            mirror_committed_transfer(self.session, 999, "stable-request-01", self.receipt)
        self.assertEqual(self.session.query(ClickerTransfer).count(), 0)


if __name__ == "__main__":
    unittest.main()
