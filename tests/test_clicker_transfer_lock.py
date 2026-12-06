"""Regression tests for per-sender serialization of SCM Clicker E transfers."""
import os
import tempfile
import threading
import time
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import PlusPoint, BankTotals, BankLedger
from party_android_recovery_barrier import BARRIERS
from clicker_api import locked_transfer_balance
from unittest.mock import patch
import clicker_api as api


class ClickerTransferLockTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(prefix="scm-transfer-", suffix=".sqlite3")
        os.close(fd)
        self.engine = create_engine(
            "sqlite:///" + self.path,
            connect_args={"timeout": 10},
        )
        BankTotals.create(self.engine)
        BankLedger.create(self.engine)
        PlusPoint.__table__.create(self.engine)
        BARRIERS.create(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        with self.sessions() as db:
            db.add(PlusPoint(chat_id=100, giver_id=777, receiver_id=777,
                             amount=10, reason="test_initial_balance"))
            db.commit()
        self.chat_patch = patch.object(api, "core_chat_id", return_value=100)
        self.chat_patch.start()

    def tearDown(self):
        self.chat_patch.stop()
        self.engine.dispose()
        os.unlink(self.path)

    def test_second_sender_transaction_sees_first_transfer(self):
        first_locked = threading.Event()
        outcomes = []
        errors = []

        def first_transfer():
            try:
                with self.sessions() as db:
                    balance = locked_transfer_balance(db, 777)
                    outcomes.append(("first", balance))
                    first_locked.set()
                    time.sleep(0.2)
                    db.add(PlusPoint(chat_id=100, giver_id=777, receiver_id=777,
                                     amount=-8, reason="clicker_transfer"))
                    db.commit()
            except Exception as exc:
                errors.append(exc)
                first_locked.set()

        def second_transfer():
            first_locked.wait(timeout=5)
            try:
                with self.sessions() as db:
                    balance = locked_transfer_balance(db, 777)
                    outcomes.append(("second", balance))
                    db.rollback()
            except Exception as exc:
                errors.append(exc)

        one = threading.Thread(target=first_transfer)
        two = threading.Thread(target=second_transfer)
        one.start()
        two.start()
        one.join(timeout=10)
        two.join(timeout=10)
        self.assertFalse(one.is_alive())
        self.assertFalse(two.is_alive())
        self.assertFalse(errors, errors)
        self.assertEqual(outcomes, [("first", 10), ("second", 2)])

    def test_invalid_sender_id_is_rejected(self):
        with self.sessions() as db:
            for user_id in (0, -1, True, "777", 1 << 63):
                with self.subTest(user_id=user_id):
                    with self.assertRaises(ValueError):
                        locked_transfer_balance(db, user_id)


if __name__ == "__main__":
    unittest.main()
