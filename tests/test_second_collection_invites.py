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
            self.assertFalse(db.mark_collection_two_invite_attempt(101))
            self.assertTrue(db.mark_collection_two_invite_attempt(102))
            self.assertFalse(db.mark_collection_two_invite_attempt(102))
            with self.assertRaisesRegex(ValueError, "Не все приглашения"):
                db.claim_collection_two_game_post()
            self.assertTrue(db.mark_collection_two_invite_attempt(102, result=True))
            self.assertFalse(db.mark_collection_two_invite_attempt(102))
            self.assertEqual(db.start_collection_two_game_invites(COLLECTOR)["failed"], [])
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

    def test_second_profile_invite_resumes_failed_round_and_delivers_to_real_chat(self):
        from models import ParticipantRole
        owner = 5739482271
        with self.db() as db:
            db.add_participant({
                "user_id": owner, "name": "Owner",
                "game_nickname": "ONE", "game_tag": "A1",
                "role": ParticipantRole.PENDING,
            })
            db.create_second_profile(
                owner, name="Secondary", username="owner",
                nickname="SECOND", tag="B2",
            )
            db.upsert_collection_entry(
                2, -owner, role="donat", receipt_status="approved",
                approved_at=datetime.now(),
            )
            batch = db.start_collection_two_game_invites(COLLECTOR)
            self.assertIn(-owner, batch["recipients"])
            # Old bot rejected the negative profile before marking it sent:
            # the persisted snapshot must be resumable after updating.
            self.assertNotIn(-owner, batch["attempted"])
            self.assertTrue(db.mark_collection_two_invite_attempt(-owner))
            self.assertFalse(db.mark_collection_two_invite_attempt(-owner))
            self.assertTrue(db.mark_collection_two_invite_attempt(-owner, result=True))
            self.assertFalse(db.mark_collection_two_invite_attempt(-owner, result=True))
            batch = db.start_collection_two_game_invites(COLLECTOR)
            self.assertEqual(batch["delivered"], [-owner])
            self.assertNotIn(-owner, batch["failed"])
            self.assertEqual(batch["attempted"], [-owner])
            self.assertTrue(db.mark_collection_two_invite_attempt(101))
            db.mark_collection_two_invite_attempt(101, result=True)
            self.assertTrue(db.mark_collection_two_invite_attempt(102))
            db.mark_collection_two_invite_attempt(102, result=True)
            self.assertEqual(db.claim_collection_two_game_post()[:2], (-100222, 22))
            self.assertIsNone(db.claim_collection_two_game_post())

        async def deliver():
            bot = SimpleNamespace(send_message=AsyncMock())
            ok = await handlers.send_collector_invite_to_participant(
                bot, -owner, COLLECTOR, collection_slot=2,
            )
            self.assertTrue(ok)
            bot.send_message.assert_awaited_once()
            self.assertEqual(bot.send_message.await_args.args[0], owner)
            self.assertIn("СБОР №2", bot.send_message.await_args.args[1])

        asyncio.run(deliver())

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
        from models import CollectionEntry
        with self.db() as db:
            slot = db.get_collection_slot(2)
            db.db.add(CollectionEntry(collection_id=slot.id, user_id=-326,
                role="donat", display_name="Manual participant",
                game_nickname="Manual participant", receipt_status="approved",
                approved_at=datetime.now()))
            db.db.commit()
            batch = db.start_collection_two_game_invites(COLLECTOR)
            self.assertIn(-326, batch["recipients"])
            # Simulate the persisted outbox from before the fix.
            batch.pop("skipped")
            slot = db.get_collection_slot(2)
            settings = json.loads(slot.settings_json)
            settings["game_invitation"] = batch
            slot.settings_json = json.dumps(settings)
            db.db.commit()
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
                 patch.object(handlers, "is_admin", return_value=True), \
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
            self.assertNotIn(-326, addresses)
            self.assertNotIn(326, addresses)
            self.assertNotIn(999, addresses)
            self.assertNotIn(-100111, addresses)
            published = next(c for c in sent.await_args_list
                             if c.args and c.args[0] == -100222)
            self.assertEqual(published.kwargs["message_thread_id"], 22)
            self.assertIn("СБОР №2", published.args[1])
            self.assertIn("Manual participant", published.args[1])
            state.clear.assert_awaited()
            with self.db() as db:
                batch = json.loads(db.get_collection_slot(2).settings_json)["game_invitation"]
                self.assertEqual(batch["delivered"], [101, 102])
                self.assertEqual(batch["skipped"], [-326])
                self.assertEqual(batch["group_message_id"], 555)
                self.assertEqual(db.get_collection_slot(1).status, "open")

        asyncio.run(run())

    def test_obsolete_invite_choice_cannot_bypass_ready_notification(self):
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
            state.clear.assert_not_awaited()
            state.update_data.assert_not_awaited()
            screen.assert_not_awaited()
            self.assertIn("уведомления о готовности", callback.answer.await_args.args[0])

        asyncio.run(run())


    def test_five_minute_finish_survives_restart_and_preserves_first_collection(self):
        from datetime import timedelta
        from models import Backup
        with self.db() as db:
            batch = db.start_collection_two_game_invites(COLLECTOR)
            for uid in batch["recipients"]:
                self.assertTrue(db.mark_collection_two_invite_attempt(uid))
                db.mark_collection_two_invite_attempt(uid, result=True)
            self.assertEqual(db.claim_collection_two_game_post()[:2], (-100222, 22))
            db.record_collection_two_game_post(600)
            saved = json.loads(db.get_collection_slot(2).settings_json)
            posted_at = datetime.fromisoformat(saved["game_invitation"]["group_posted_at"])
            self.assertIsNone(db.finish_collection_two_after_invite_if_due(
                now=posted_at + timedelta(seconds=299)
            ))
            self.assertEqual(db.get_collection_slot(2).status, "open")

        # A separate DB connection simulates restarting the bot/worker.
        with self.db() as db:
            finished = db.finish_collection_two_after_invite_if_due(
                now=posted_at + timedelta(seconds=301)
            )
            self.assertEqual(finished["status"], "finished")
            self.assertEqual((finished["chat_id"], finished["topic_id"]), (-100222, 22))
            self.assertEqual(db.get_collection_slot(2).status, "finished")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(db.get_setting("party_time"), "14:00")
            self.assertGreaterEqual(db.db.query(Backup).count(), 1)
            self.assertIsNone(db.finish_collection_two_after_invite_if_due(
                now=posted_at + timedelta(seconds=600)
            ))

    def test_pending_receipt_blocks_automatic_finalization(self):
        from datetime import timedelta
        with self.db() as db:
            batch = db.start_collection_two_game_invites(COLLECTOR)
            for uid in batch["recipients"]:
                db.mark_collection_two_invite_attempt(uid)
                db.mark_collection_two_invite_attempt(uid, result=True)
            db.claim_collection_two_game_post()
            db.record_collection_two_game_post(700)
            posted = datetime.fromisoformat(
                json.loads(db.get_collection_slot(2).settings_json)["game_invitation"]["group_posted_at"]
            )
            db.upsert_collection_entry(
                2, 106, role="donat", receipt_status="pending",
                receipt_file_id="telegram-receipt-106",
            )
            self.assertIsNone(db.finish_collection_two_after_invite_if_due(
                now=posted + timedelta(minutes=6)
            ))
            self.assertEqual(db.get_collection_slot(2).status, "open")
            db.review_collection_receipt(2, 106, True)
        with self.db() as db:
            finished = db.finish_collection_two_after_invite_if_due(
                now=posted + timedelta(minutes=7)
            )
            self.assertEqual(finished["status"], "finished")
            self.assertEqual(db.get_collection_entry(1, 999).receipt_status, "approved")

    def test_pending_topup_receipt_prevents_five_minute_finish(self):
        from datetime import timedelta
        from models import CollectionTopup, Backup
        with self.db() as db:
            batch = db.start_collection_two_game_invites(COLLECTOR)
            for uid in batch["recipients"]:
                db.mark_collection_two_invite_attempt(uid)
                db.mark_collection_two_invite_attempt(uid, result=True)
            db.claim_collection_two_game_post()
            db.record_collection_two_game_post(901)
            slot = db.get_collection_slot(2)
            post_time = datetime.fromisoformat(
                json.loads(slot.settings_json)["game_invitation"]["group_posted_at"]
            )
            receipt = CollectionTopup(
                collection_id=slot.id, user_id=101, request_key="pending-topup-test-01",
                role="donat", quantity=2, unit_price=100, total_price=200,
                status="pending_review", receipt_file_id="pending_topup_check",
            )
            db.db.add(receipt)
            db.db.commit()
            receipt_id = receipt.id
            self.assertIsNone(db.finish_collection_two_after_invite_if_due(
                now=post_time + timedelta(minutes=6)
            ))
            self.assertEqual(db.get_collection_slot(2).status, "open")
            self.assertEqual(db.get_collection_two_topup(receipt_id).status, "pending_review")
            reviewed = db.review_collection_two_topup(
                receipt_id, False, 900,
                db.collection_two_topup_token(db.get_collection_two_topup(receipt_id)),
            )
            self.assertEqual(reviewed.status, "rejected")
        with self.db() as db:
            finished = db.finish_collection_two_after_invite_if_due(
                now=post_time + timedelta(minutes=7)
            )
            self.assertEqual(finished["status"], "finished")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(db.get_collection_entry(1, 999).receipt_status, "approved")
            snapshots = [
                json.loads(b.data_json)
                for b in db.db.query(Backup).all()
                if b.data_json.startswith('{"format": "scm_collection_2_v1"')
            ]
            self.assertTrue(any(
                t["status"] == "rejected"
                for snapshot in snapshots
                for t in snapshot.get("topups", [])
            ))

    def test_auto_finish_expires_unsubmitted_topup_after_snapshot(self):
        from datetime import timedelta
        from models import CollectionTopup
        with self.db() as db:
            batch = db.start_collection_two_game_invites(COLLECTOR)
            for uid in batch["recipients"]:
                db.mark_collection_two_invite_attempt(uid)
                db.mark_collection_two_invite_attempt(uid, result=True)
            db.claim_collection_two_game_post()
            db.record_collection_two_game_post(902)
            slot = db.get_collection_slot(2)
            now = datetime.fromisoformat(
                json.loads(slot.settings_json)["game_invitation"]["group_posted_at"]
            )
            offer = CollectionTopup(
                collection_id=slot.id, user_id=101, request_key="reserved-topup-test-01",
                role="donat", quantity=1, unit_price=100, total_price=100,
                status="awaiting_receipt",
            )
            db.db.add(offer)
            db.db.commit()
            topup_id = offer.id
            finished = db.finish_collection_two_after_invite_if_due(
                now=now + timedelta(minutes=6)
            )
            self.assertEqual(finished["status"], "finished")
            self.assertEqual(db.get_collection_two_topup(topup_id).status, "expired")
            self.assertEqual(db.get_collection_slot(1).status, "open")

    def test_test_collection_invite_auto_closes_without_modifying_real_collection(self):
        from datetime import timedelta
        with self.db() as db:
            slot = db.get_collection_slot(2)
            slot.mode = "test"
            db.db.commit()
            batch = db.start_collection_two_game_invites(COLLECTOR)
            for uid in batch["recipients"]:
                db.mark_collection_two_invite_attempt(uid)
                db.mark_collection_two_invite_attempt(uid, result=True)
            db.claim_collection_two_game_post()
            db.record_collection_two_game_post(800)
            posted = datetime.fromisoformat(
                json.loads(db.get_collection_slot(2).settings_json)["game_invitation"]["group_posted_at"]
            )
        with self.db() as db:
            closed = db.finish_collection_two_after_invite_if_due(
                now=posted + timedelta(minutes=6)
            )
            self.assertEqual(closed["status"], "closed")
            self.assertEqual(db.get_collection_slot(2).status, "closed")
            self.assertEqual(db.get_collection_slot(1).status, "open")
            self.assertEqual(db.get_setting("party_time"), "14:00")

    def test_finalizer_posts_only_to_second_collection_topic(self):
        from collection_scheduler import collection_two_invitation_finish_once

        async def run():
            bot = SimpleNamespace(send_message=AsyncMock())
            from unittest.mock import MagicMock
            db = MagicMock()
            from datetime import datetime, timedelta, timezone
            import json
            db.db.query.return_value.filter_by.return_value.first.return_value = MagicMock(
                status="open", settings_json=json.dumps({"game_invitation": {
                    "group_message_id": 123,
                    "group_posted_at": (datetime.now(timezone.utc)-timedelta(minutes=6)).isoformat(),
                }}))
            db.finish_collection_two_after_invite_if_due.return_value = {
                "status": "finished", "chat_id": -100222, "topic_id": 22
            }
            ctx = MagicMock()
            ctx.__enter__.return_value = db
            with patch("collection_scheduler.Database", return_value=ctx), \
                 patch.object(handlers, "collection_two_roster_text",
                              side_effect=AssertionError("Нельзя выводить пустой финальный список")):
                await collection_two_invitation_finish_once(bot)
            bot.send_message.assert_awaited_once()
            args, kwargs = bot.send_message.await_args
            self.assertEqual(args[0], -100222)
            self.assertEqual(kwargs["message_thread_id"], 22)
            self.assertIn("🏁 Игра окончена!", args[1])
            self.assertIn("Сбор №2 автоматически закрыт.", args[1])
            self.assertNotIn("ФИНАЛЬНЫЙ СПИСОК", args[1])
            self.assertNotIn("Список пуст", args[1])

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
