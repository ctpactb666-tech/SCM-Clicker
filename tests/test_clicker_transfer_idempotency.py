"""Idempotent E-transfer ledger is committed in the same BOT DB transaction."""
import unittest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base, ClickerTransferReceipt, PlusPoint
from clicker_api import find_transfer_receipt, locked_transfer_balance, parse_transfer_request_key
from unittest.mock import patch
import clicker_api as api


class TransferReceiptTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()
        self.patch_chat = patch.object(api, "core_chat_id", return_value=123)
        self.patch_chat.start()

    def tearDown(self):
        self.patch_chat.stop()
        self.session.close()
        self.engine.dispose()

    def test_request_id_validation(self):
        self.assertIsNone(parse_transfer_request_key({}))
        self.assertEqual(parse_transfer_request_key({"request_id": "ABCD_1234"}), "ABCD_1234")
        for key in ("", "123", "bad key 9", True, None, []):
            if key is None:
                self.assertIsNone(parse_transfer_request_key({"request_id": key}))
                continue
            with self.subTest(key=repr(key)):
                with self.assertRaises(ValueError):
                    parse_transfer_request_key({"request_id": key})

    def test_replay_uses_receipt_without_new_posts(self):
        self.session.add(PlusPoint(chat_id=123, giver_id=1, receiver_id=701,
                                   amount=100, reason="admin_grant"))
        self.session.commit()
        initial = locked_transfer_balance(self.session, 701)
        self.assertEqual(initial, 100)
        self.assertIsNone(find_transfer_receipt(self.session, 701, "transfer-1", 702, 40))
        self.session.add_all([
            PlusPoint(chat_id=123, giver_id=701, receiver_id=701,
                      amount=-40, reason="clicker_transfer"),
            PlusPoint(chat_id=123, giver_id=701, receiver_id=702,
                      amount=28, reason="clicker_transfer"),
            ClickerTransferReceipt(sender_id=701, request_key="transfer-1",
                                   receiver_id=702, debit_amount=40,
                                   credited_amount=28, commission_amount=12),
        ])
        self.session.commit()

        available = locked_transfer_balance(self.session, 701)
        self.assertEqual(available, 60)
        prior = find_transfer_receipt(self.session, 701, "transfer-1", 702, 40)
        self.assertEqual(prior.credited_amount, 28)
        self.assertEqual(self.session.query(PlusPoint).count(), 3)
        self.session.rollback()

    def test_same_key_with_new_amount_is_rejected(self):
        self.session.add(ClickerTransferReceipt(sender_id=701, request_key="transfer-2",
                          receiver_id=702, debit_amount=40, credited_amount=28,
                          commission_amount=12))
        self.session.commit()
        with self.assertRaises(ValueError):
            find_transfer_receipt(self.session, 701, "transfer-2", 702, 50)
        with self.assertRaises(ValueError):
            find_transfer_receipt(self.session, 701, "transfer-2", 703, 40)


if __name__ == "__main__":
    unittest.main()
