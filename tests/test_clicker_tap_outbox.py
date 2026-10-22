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
from models import ClickerTapCreditReceipt, PlusPoint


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
        ClickerTapCreditReceipt.__table__.create(self.bot_engine)
        PlusPoint.__table__.create(self.bot_engine)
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

    def test_profile_retries_outbox_without_new_click(self):
        self.add_pending()
        req = SimpleNamespace()
        with patch.object(api, "auth", return_value=(777, {"id": 777})):
            with patch.object(api, "SessionLocal", side_effect=self.local_sessions):
                with patch.object(api, "payload", return_value={"ok": True}):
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
                with patch.object(api, "payload", return_value={"ok": True}) as build:
                    def verify_credit_is_visible(_db, _uid, _user):
                        with self.bot_sessions() as bot_db:
                            self.assertEqual(bot_db.query(PlusPoint).count(), 1)
                        return {"ok": True}
                    build.side_effect = verify_credit_is_visible
                    response = asyncio.run(api.me(req))
        self.assertEqual(response.status, 200)
        build.assert_called_once()

    def test_profile_returns_success_if_bot_database_is_offline(self):
        self.add_pending()
        req = SimpleNamespace()
        with patch.object(api, "auth", return_value=(777, {"id": 777})):
            with patch.object(api, "SessionLocal", side_effect=self.local_sessions):
                with patch.object(api, "payload", return_value={"ok": True}):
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
