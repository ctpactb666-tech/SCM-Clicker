"""Outbox recovery tests for tap credits across Clicker and SCM Bot DBs."""
import os
import tempfile
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import clicker_api as api
from models import ClickerTapCreditReceipt, PlusPoint, BankTotals, BankLedger, BotUserBlock, Settings
from party_android_recovery_barrier import BARRIERS, freeze_writes, release_writes, WriteBarrierError


class TapOutboxTests(unittest.TestCase):
    def setUp(self):
        self.paths = []
        engines = []
        for prefix in ("scm-tap-local-", "scm-tap-bot-"):
            fd, path = tempfile.mkstemp(prefix=prefix, suffix=".sqlite3")
            os.close(fd)
            self.paths.append(path)
            engines.append(create_engine("sqlite:///" + path))
        self.local_engine, self.bot_engine = engines
        api.ClickerTapOutbox.__table__.create(self.local_engine)
        api.ClickerPurchaseReceipt.__table__.create(self.local_engine)
        ClickerTapCreditReceipt.__table__.create(self.bot_engine)
        BankTotals.create(self.bot_engine)
        BankLedger.create(self.bot_engine)
        PlusPoint.__table__.create(self.bot_engine)
        BotUserBlock.__table__.create(self.bot_engine)
        Settings.__table__.create(self.bot_engine)
        BARRIERS.create(self.bot_engine)
        BARRIERS.create(self.local_engine)
        self.local_sessions = sessionmaker(bind=self.local_engine)
        self.bot_sessions = sessionmaker(bind=self.bot_engine)
        self.bot_patch = patch.object(api, "_bot_db", side_effect=self.bot_sessions)
        self.chat_patch = patch.object(api, "core_chat_id", return_value=-100)
        self.bot_patch.start()
        self.chat_patch.start()

    def tearDown(self):
        self.chat_patch.stop()
        self.bot_patch.stop()
        self.local_engine.dispose()
        self.bot_engine.dispose()
        for path in self.paths:
            os.unlink(path)

    def add_pending(self, amount=3):
        with self.local_sessions() as db:
            db.add(api.ClickerTapOutbox(
                user_id=777, event_key="earned-tap-001", amount=amount
            ))
            db.commit()

    def test_dispatch_and_repeat_are_idempotent(self):
        self.add_pending()
        with self.local_sessions() as db:
            result = api.dispatch_pending_tap_credits(db, 777)
            self.assertEqual(result, {"delivered": 1, "remaining": 0})
        with self.local_sessions() as db:
            self.assertEqual(api.dispatch_pending_tap_credits(db, 777)["delivered"], 0)
        with self.bot_sessions() as db:
            self.assertEqual(db.query(PlusPoint).count(), 1)
            self.assertEqual(db.query(PlusPoint).one().amount, 3)

    def test_frozen_recipient_keeps_outbox_pending_and_retry_credits_once(self):
        self.add_pending()
        with self.bot_engine.begin() as conn:
            freeze_writes(conn, 'a' * 32, 777, 888)
        with self.local_sessions() as db:
            with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
                api.dispatch_pending_tap_credits(db, 777)
            db.rollback()
            self.assertIsNone(db.query(api.ClickerTapOutbox).one().delivered_at)
        with self.bot_sessions() as db:
            self.assertEqual(db.query(PlusPoint).count(), 0)
        with self.bot_engine.begin() as conn:
            release_writes(conn, 'a' * 32, 777, 888)
        with self.local_sessions() as db:
            self.assertEqual(api.dispatch_pending_tap_credits(db, 777)['delivered'], 1)
            self.assertEqual(api.dispatch_pending_tap_credits(db, 777)['delivered'], 0)
        with self.bot_sessions() as db:
            self.assertEqual(db.query(PlusPoint).one().amount, 3)

    def test_local_freeze_keeps_credit_pending(self):
        self.add_pending()
        with self.local_engine.begin() as conn:
            freeze_writes(conn, 'a'*32, 777, 888)
        with self.local_sessions() as db:
            with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
                api.dispatch_pending_tap_credits(db, 777)
            db.rollback()
            self.assertIsNone(db.query(api.ClickerTapOutbox).one().delivered_at)
        with self.bot_sessions() as db:
            self.assertEqual(db.query(PlusPoint).count(), 0)
        with self.local_engine.begin() as conn:
            release_writes(conn, 'a'*32, 777, 888)
        with self.local_sessions() as db:
            self.assertEqual(api.dispatch_pending_tap_credits(db, 777)['delivered'], 1)

    def test_retry_after_bot_commit_and_missing_local_ack(self):
        self.add_pending()
        from tap_credit_ledger import post_tap_credit_once
        with self.bot_sessions() as db:
            self.assertTrue(post_tap_credit_once(
                db, user_id=777, event_key="earned-tap-001",
                amount=3, chat_id=-100,
            ))
        with self.local_sessions() as db:
            self.assertEqual(api.dispatch_pending_tap_credits(db, 777)["delivered"], 1)
        with self.bot_sessions() as db:
            self.assertEqual(db.query(PlusPoint).count(), 1)

    def test_all_clicker_earning_sources_post_once_to_bot(self):
        awards = [
            ('auto-credit-event-001', 7, 'clicker_auto_credit'),
            ('bonus-credit-event-001', 2, 'clicker_bonus_credit'),
            ('task-credit-event-001', 8, 'clicker_task_credit'),
        ]
        with self.local_sessions() as db:
            for key,amount,reason in awards:
                db.add(api.ClickerTapOutbox(
                    user_id=777,event_key=key,amount=amount,reason=reason))
            db.commit()
        with self.local_sessions() as db:
            self.assertEqual(api.dispatch_pending_tap_credits(db,777),
                             {'delivered':3,'remaining':0})
            self.assertEqual(api.dispatch_pending_tap_credits(db,777),
                             {'delivered':0,'remaining':0})
        with self.bot_sessions() as bot:
            points=bot.query(PlusPoint).order_by(PlusPoint.id).all()
            self.assertEqual([(p.amount,p.reason) for p in points],
                             [(amount,reason) for _,amount,reason in awards])
            self.assertEqual(bot.query(ClickerTapCreditReceipt).count(),3)

    def test_new_earning_reason_replay_survives_lost_clicker_ack(self):
        from tap_credit_ledger import post_tap_credit_once
        reason='clicker_bonus_credit'
        with self.local_sessions() as db:
            db.add(api.ClickerTapOutbox(
                user_id=777,event_key='lost-bonus-ack-001',
                amount=5,reason=reason))
            db.commit()
        # SCM Bot committed the E award and receipt, then local ack failed.
        with self.bot_sessions() as bot:
            self.assertTrue(post_tap_credit_once(
                bot,user_id=777,event_key='lost-bonus-ack-001',
                amount=5,chat_id=-100,reason=reason))
        with self.local_sessions() as db:
            self.assertEqual(api.dispatch_pending_tap_credits(db,777)['delivered'],1)
        with self.bot_sessions() as bot:
            self.assertEqual(bot.query(PlusPoint).count(),1)
            self.assertEqual(bot.query(PlusPoint).one().amount,5)

    def test_old_outbox_schema_gets_default_tap_reason(self):
        from sqlalchemy import text, inspect
        with self.local_engine.begin() as conn:
            # Simulate an existing pre-update Clicker database by rebuilding
            # just the test outbox with its previous column layout.
            conn.execute(text('DROP TABLE clicker_tap_outbox'))
            conn.execute(text("""
                CREATE TABLE clicker_tap_outbox (
                    id INTEGER PRIMARY KEY, user_id BIGINT NOT NULL,
                    event_key VARCHAR(80) NOT NULL UNIQUE,
                    amount INTEGER NOT NULL,
                    delivered_at DATETIME, created_at DATETIME NOT NULL
                )
            """))
            conn.execute(text("""
                INSERT INTO clicker_tap_outbox
                (user_id,event_key,amount,created_at)
                VALUES (777,'legacy-tap-credit-001',3,CURRENT_TIMESTAMP)
            """))
        with patch.object(api,'engine',self.local_engine):
            api.ensure_columns()
        self.assertIn('reason',{
            c['name'] for c in inspect(self.local_engine)
                .get_columns('clicker_tap_outbox')})
        with self.local_sessions() as db:
            row=db.query(api.ClickerTapOutbox).first()
            self.assertEqual(row.reason,'clicker_tap')
            self.assertEqual(api.dispatch_pending_tap_credits(db,777)['delivered'],1)
        with self.bot_sessions() as bot:
            self.assertEqual(bot.query(PlusPoint).one().reason,'clicker_tap')

    def test_profile_retries_outbox_without_new_click(self):
        self.add_pending()
        req = SimpleNamespace()
        with patch.object(api, "auth", return_value=(777, {"id": 777})):
            with patch.object(api, "SessionLocal", side_effect=self.local_sessions):
                with patch.object(api, "payload", return_value={"ok": True, "user_id": 777, "e": 3, "energy": 100, "max_energy": 100}):
                    response = asyncio.run(api.me(req))
        import json
        self.assertFalse(json.loads(response.body)["sync_pending"])
        with self.bot_sessions() as db:
            self.assertEqual(db.query(PlusPoint).count(), 1)
            self.assertEqual(db.query(PlusPoint).one().amount, 3)

    def test_profile_is_built_after_pending_credits_are_delivered(self):
        self.add_pending()
        req = SimpleNamespace()
        with patch.object(api, "auth", return_value=(777, {"id": 777})):
            with patch.object(api, "SessionLocal", side_effect=self.local_sessions):
                with patch.object(api, "payload", return_value={"ok": True, "user_id": 777, "e": 3, "energy": 100, "max_energy": 100}) as build:
                    def verify_credit_is_visible(_db, _uid, _user):
                        with self.bot_sessions() as bot_db:
                            self.assertEqual(bot_db.query(PlusPoint).count(), 1)
                        return {"ok": True, "user_id": 777, "e": 3, "energy": 100, "max_energy": 100}
                    build.side_effect = verify_credit_is_visible
                    response = asyncio.run(api.me(req))
        self.assertEqual(response.status, 200)
        build.assert_called_once()

    def test_profile_returns_success_if_bot_database_is_offline(self):
        self.add_pending()
        req = SimpleNamespace()
        with patch.object(api, "auth", return_value=(777, {"id": 777})):
            with patch.object(api, "SessionLocal", side_effect=self.local_sessions):
                with patch.object(api, "payload", return_value={"ok": True, "user_id": 777, "e": 3, "energy": 100, "max_energy": 100}):
                    with patch.object(api, "_bot_db", side_effect=ConnectionError("offline")):
                        response = asyncio.run(api.me(req))
        import json
        result = json.loads(response.body)
        self.assertEqual(response.status, 200)
        self.assertTrue(result["sync_pending"])
        with self.local_sessions() as db:
            self.assertEqual(db.query(api.ClickerTapOutbox).filter_by(
                delivered_at=None).count(), 1)
        with self.bot_sessions() as db:
            self.assertEqual(db.query(PlusPoint).count(), 0)

    def test_bot_failure_preserves_pending_event(self):
        self.add_pending()
        with patch.object(api, "_bot_db", side_effect=ConnectionError("bot offline")):
            with self.local_sessions() as db:
                with self.assertRaises(ConnectionError):
                    api.dispatch_pending_tap_credits(db, 777)
                db.rollback()
        with self.local_sessions() as db:
            self.assertEqual(db.query(api.ClickerTapOutbox).filter_by(delivered_at=None).count(), 1)
        with self.bot_sessions() as db:
            self.assertEqual(db.query(PlusPoint).count(), 0)


if __name__ == "__main__":
    unittest.main()
