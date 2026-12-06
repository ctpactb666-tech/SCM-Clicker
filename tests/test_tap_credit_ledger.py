"""Atomic and idempotent tap E posting regressions (SCM Bot DB only)."""
import os
import tempfile
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base, ClickerTapCreditReceipt, PlusPoint, BotUserBlock, Settings
from datetime import datetime, timezone
from tap_credit_ledger import post_tap_credit_once
from party_android_recovery_barrier import freeze_writes, release_writes, WriteBarrierError


class TapCreditLedgerTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(prefix="scm-tap-ledger-", suffix=".db")
        os.close(fd)
        self.engine = create_engine("sqlite:///" + self.path)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)

    def tearDown(self):
        self.engine.dispose()
        os.unlink(self.path)

    def test_frozen_account_defers_credit_without_receipt_or_balance_change(self):
        mid = 'a' * 32
        with self.engine.begin() as conn:
            freeze_writes(conn, mid, 111, 222)
        with self.sessions() as session:
            with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
                post_tap_credit_once(session, user_id=111, event_key='tap-frozen-001', amount=3, chat_id=-100)
            session.rollback()
            self.assertEqual(session.query(PlusPoint).count(), 0)
            self.assertEqual(session.query(ClickerTapCreditReceipt).count(), 0)
        with self.engine.begin() as conn:
            release_writes(conn, mid, 111, 222)
        with self.sessions() as session:
            self.assertTrue(post_tap_credit_once(session, user_id=111, event_key='tap-frozen-001', amount=3, chat_id=-100))
        with self.sessions() as session:
            self.assertFalse(post_tap_credit_once(session, user_id=111, event_key='tap-frozen-001', amount=3, chat_id=-100))
            self.assertEqual(session.query(PlusPoint).one().amount, 3)

    def test_credit_commits_with_receipt_and_retry_is_noop(self):
        with self.sessions() as session:
            self.assertTrue(post_tap_credit_once(
                session, user_id=111, event_key="tap-event-001", amount=3, chat_id=-100
            ))
        with self.sessions() as session:
            self.assertFalse(post_tap_credit_once(
                session, user_id=111, event_key="tap-event-001", amount=3, chat_id=-100
            ))
            self.assertEqual(session.query(ClickerTapCreditReceipt).count(), 1)
            self.assertEqual(session.query(PlusPoint).count(), 1)
            self.assertEqual(session.query(PlusPoint).one().amount, 3)

    def test_key_reuse_for_different_amount_fails_without_extra_credits(self):
        with self.sessions() as session:
            post_tap_credit_once(
                session, user_id=111, event_key="tap-event-002", amount=1, chat_id=-100
            )
        with self.sessions() as session:
            with self.assertRaises(ValueError):
                post_tap_credit_once(
                    session, user_id=111, event_key="tap-event-002", amount=9, chat_id=-100
                )
            self.assertEqual(session.query(PlusPoint).count(), 1)

    def test_different_keys_and_users_are_separate(self):
        with self.sessions() as session:
            for user_id, key in (
                (111, "tap-event-003"), (111, "tap-event-004"),
                (222, "tap-event-003"),
            ):
                self.assertTrue(post_tap_credit_once(
                    session, user_id=user_id, event_key=key, amount=1, chat_id=-100
                ))
            self.assertEqual(session.query(PlusPoint).count(), 3)

    def test_credit_reason_is_recorded_without_changing_idempotency(self):
        with self.sessions() as session:
            self.assertTrue(post_tap_credit_once(
                session,user_id=111,event_key='auto-credit-001',
                amount=4,chat_id=-100,reason='clicker_auto_credit'))
        with self.sessions() as session:
            self.assertFalse(post_tap_credit_once(
                session,user_id=111,event_key='auto-credit-001',
                amount=4,chat_id=-100,reason='clicker_auto_credit'))
            self.assertEqual(session.query(PlusPoint).one().reason,
                             'clicker_auto_credit')
            with self.assertRaises(ValueError):
                post_tap_credit_once(
                    session,user_id=111,event_key='invalid-reason-001',
                    amount=1,chat_id=-100,reason='admin_grant')
            self.assertEqual(session.query(PlusPoint).count(),1)

    def test_pending_sanction_blocks_credit_after_release(self):
        with self.sessions() as session:
            session.add(Settings(key="manual_sanction_pending:111", value="1"))
            session.commit()
            self.assertFalse(post_tap_credit_once(session, user_id=111,
                event_key="pending-credit-001", amount=5, chat_id=-100))
            self.assertEqual(session.query(PlusPoint).count(), 0)
            self.assertEqual(session.query(ClickerTapCreditReceipt).count(), 0)

    def test_stale_outbox_event_cannot_restore_confiscated_balance(self):
        with self.sessions() as session:
            session.add(Settings(key="manual_sanction_at:111", value="1000"))
            session.commit()
            for stamp in (999, 1000):
                self.assertFalse(post_tap_credit_once(session, user_id=111,
                    event_key=f"stale-credit-{stamp}", amount=5, chat_id=-100,
                    created_at=datetime.fromtimestamp(stamp, timezone.utc).replace(tzinfo=None)))
            self.assertTrue(post_tap_credit_once(session, user_id=111,
                event_key="fresh-credit-1001", amount=2, chat_id=-100,
                created_at=datetime.fromtimestamp(1001, timezone.utc)))
            self.assertEqual(session.query(PlusPoint).one().amount, 2)

    def test_automatic_quarantine_preserves_pending_credit(self):
        with self.sessions() as session:
            session.add(BotUserBlock(user_id=111, admin_id=0))
            session.commit()
            with self.assertRaises(PermissionError):
                post_tap_credit_once(session, user_id=111,
                    event_key="quarantine-001", amount=5, chat_id=-100)
            self.assertEqual(session.query(PlusPoint).count(), 0)
            session.query(BotUserBlock).delete()
            session.commit()
            self.assertTrue(post_tap_credit_once(session, user_id=111,
                event_key="quarantine-001", amount=5, chat_id=-100))

    def test_release_pending_keeps_unconfiscated_credit_for_retry(self):
        with self.sessions() as session:
            session.add(Settings(key="manual_sanction_pending:111", value="release:123"))
            session.commit()
            with self.assertRaises(PermissionError):
                post_tap_credit_once(session,user_id=111,event_key="release-credit-001",amount=5,chat_id=-100)
            self.assertEqual(session.query(ClickerTapCreditReceipt).count(),0)
            session.query(Settings).filter_by(key="manual_sanction_pending:111").delete()
            session.commit()
            self.assertTrue(post_tap_credit_once(session,user_id=111,event_key="release-credit-001",amount=5,chat_id=-100))
            self.assertEqual(session.query(PlusPoint).one().amount,5)

    def test_invalid_inputs_do_not_write(self):
        payloads = [
            dict(user_id=True, event_key="tap-event-005", amount=1, chat_id=-100),
            dict(user_id=111, event_key="short", amount=1, chat_id=-100),
            dict(user_id=111, event_key="tap-event-005", amount=0, chat_id=-100),
            dict(user_id=111, event_key="tap-event-005", amount=1.5, chat_id=-100),
        ]
        with self.sessions() as session:
            for payload in payloads:
                with self.subTest(payload=payload):
                    with self.assertRaises(ValueError):
                        post_tap_credit_once(session, **payload)
            self.assertEqual(session.query(PlusPoint).count(), 0)
            self.assertEqual(session.query(ClickerTapCreditReceipt).count(), 0)


if __name__ == "__main__":
    unittest.main()
