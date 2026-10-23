"""Slot-two game invitations: approved recipients, idempotency, topic isolation."""
import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import Base
from database import Database
import handlers


COLLECTOR = {
    "user_id": -987654,
    "name": "Собиратель",
    "nick": "Собиратель",
    "tag": "#123",
    "username": "",
}


class SecondCollectionInvitationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="scm-invites-")
        self.engine = create_engine("sqlite:///" + os.path.join(self.temp.name, "db.sqlite3"))
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine)
        with self.db() as db:
            db.configure_collection_slot(
                1, status="open", mode="auto",
                chat_id=-100111, topic_id=11,
                settings_json=json.dumps({"start_time": "14:00", "seed": "first"}),
            )
            db.configure_collection_slot(
                2, status="open", mode="auto",
                chat_id=-100222, topic_id=22,
                settings_json=json.dumps({"start_time": "21:00", "seed": "second"}),
            )
            db.set_setting("party_time", "14:00")
            # These participants belong exclusively to collection 2.
            db.upsert_collection_entry(
                2, 101, role="donat", receipt_status="approved",
                approved_at=datetime.now(),
            )
            db.upsert_collection_entry(
                2, 102, role="ruby", receipt_status="approved",
                approved_at=datetime.now(),
            )
            db.upsert_collection_entry(
                2, 103, role="guest", is_guest=True,
                receipt_status="not_required", approved_at=None,
            )
            db.upsert_collection_entry(
                2, 104, role="donat", receipt_status="pending",
                approved_at=None,
            )
            # First-collection participant must never receive a slot-2 invite.
            db.upsert_collection_entry(
                1, 999, role="donat", receipt_status="approved",
                approved_at=datetime.now(),
            )

    def db(self):
        db = Database.__new__(Database)
        db.db = self.Session()
        return db

    def tearDown(self):
        self.engine.dispose()
        self.temp.cleanup()

    def test_only_approved_second_collection_recipients(self):
        with self.db() as db:
            ids = [row.user_id for row in db.get_collection_two_invite_recipients()]
            self.assertEqual(ids, [101, 102])
            self.assertEqual([r.user_id for r in db.get_collection_two_invite_recipients(101)], [102])
            slot_one = db.get_collection_slot(1)
            self.assertEqual(json.loads(slot_one.settings_json), {"start_time": "14:00", "seed": "first"})
            self.assertEqual(db.get_setting("party_time"), "14:00")

    def test_outbox_blocks_repeated_send_and_topic_publication(self):
        with self.db() as db:
            batch = db.start_collection_two_game_invites(COLLECTOR)
            self.assertEqual(batch["recipients"], [101, 102])
        with self.db() as db:
            self.assertTrue(db.mark_collection_two_invite_attempt(101))
            self.assertFalse(db.mark_collection_two_invite_attempt(101))
            with self.assertRaisesRegex(ValueError, "Не все приглашения"):
                db.claim_collection_two_game_post()
            db.mark_collection_two_invite_attempt(101, result=True)
            self.assertTrue(db.mark_collection_two_invite_attempt(102))
            db.mark_collection_two_invite_attempt(102, result=False)
            self.assertFalse(db.mark_collection_two_invite_attempt(102))
            self.assertEqual(db.start_collection_two_game_invites(COLLECTOR)["attempted"], [101, 102])
            with self.assertRaisesRegex(ValueError, "другим собирателем"):
                db.start_collection_two_game_invites(dict(COLLECTOR, name="Другой"))
            post = db.claim_collection_two_game_post()
            self.assertEqual(post[:2], (-100222, 22))
            self.assertIsNone(db.claim_collection_two_game_post())
            db.record_collection_two_game_post(555)
            self.assertEqual(
                json.loads(db.get_collection_slot(2).settings_json)["game_invitation"]["group_message_id"], 555
            )
            self.assertEqual(db.get_collection_entry(1, 999).receipt_status, "approved")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(db.get_setting("party_time"), "14:00")

    def test_test_mode_only_includes_approved_test_registrations(self):
        with self.db() as db:
            slot = db.get_collection_slot(2)
            slot.mode = "test"
            db.db.commit()
            db.upsert_collection_entry(
                2, 105, role="donat", receipt_status="not_required",
                approved_at=datetime.now(),
            )
            self.assertEqual(
                [row.user_id for row in db.get_collection_two_invite_recipients()],
                [101, 102, 105],
            )
            slot.mode = "auto"
            db.db.commit()
            self.assertEqual(
                [row.user_id for row in db.get_collection_two_invite_recipients()],
                [101, 102],
            )

    def test_second_dispatch_sends_only_to_slot_two_and_topic_two(self):
        async def run():
            sent = AsyncMock(return_value=SimpleNamespace(message_id=555))
            callback = SimpleNamespace(
                from_user=SimpleNamespace(id=111),
                message=SimpleNamespace(chat=SimpleNamespace(type="private")),
                bot=SimpleNamespace(send_message=sent),
                answer=AsyncMock(),
            )
            state = SimpleNamespace(clear=AsyncMock())
            data = {
                "invite_collection_slot": 2,
                "invite_collector_id": COLLECTOR["user_id"],
                "invite_collector_name": COLLECTOR["name"],
                "invite_collector_username": "",
                "invite_collector_nick": COLLECTOR["nick"],
                "invite_collector_tag": COLLECTOR["tag"],
            }
            with patch.object(handlers, "Database", side_effect=self.db), \
                 patch.object(handlers, "is_super_admin", return_value=True), \
                 patch.object(handlers, "resolve_chat_id", side_effect=lambda uid: uid), \
                 patch.object(handlers, "send_callback_with_background", new_callable=AsyncMock):
                await handlers.send_collection_two_game_invitations(callback, state, data)
                # Repeated invocation after completion must never dispatch twice.
                await handlers.send_collection_two_game_invitations(callback, state, data)
            addresses = [call.args[0] if call.args else call.kwargs.get("chat_id")
                         for call in sent.await_args_list]
            self.assertEqual(addresses.count(101), 1)
            self.assertEqual(addresses.count(102), 1)
            self.assertEqual(addresses.count(-100222), 1)
            self.assertNotIn(999, addresses)
            self.assertNotIn(-100111, addresses)
            published = next(c for c in sent.await_args_list
                             if c.kwargs.get("chat_id") == -100222)
            self.assertEqual(published.kwargs["message_thread_id"], 22)
            self.assertIn("СБОР №2", published.args[0])
            state.clear.assert_awaited()
            with self.db() as db:
                batch = json.loads(db.get_collection_slot(2).settings_json)["game_invitation"]
                self.assertEqual(batch["delivered"], [101, 102])
                self.assertEqual(batch["group_message_id"], 555)
                self.assertEqual(db.get_collection_slot(1).status, "open")

        asyncio.run(run())

    def test_invite_choice_sets_state_and_does_not_start_first_collection(self):
        async def run():
            callback = SimpleNamespace(
                data="collection_slot:invite:2",
                from_user=SimpleNamespace(id=111),
                message=SimpleNamespace(chat=SimpleNamespace(type="private")),
                answer=AsyncMock(),
            )
            state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock())
            with patch.object(handlers, "Database", side_effect=self.db), \
                 patch.object(handlers, "is_admin", return_value=True), \
                 patch.object(handlers, "is_super_admin", return_value=True), \
                 patch.object(handlers, "render_invite_collector_list", new_callable=AsyncMock) as screen:
                await handlers.handle_collection_slot_choice(callback, state)
            state.clear.assert_awaited_once()
            state.update_data.assert_awaited_once_with(invite_collection_slot=2)
            screen.assert_awaited_once_with(callback, 0)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
