"""Guest scores grow once per finished round, across modes, slots and restarts."""
import asyncio
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import handlers
import collection_scheduler
from database import Database
from models import Base, ParticipantRole, PlusPoint, UserRatingStats


class GuestRatingCompletionTests(unittest.TestCase):
    UID = 8100001
    MANUAL = 8100002
    CHAT = -100111

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="scm-guest-rating-")
        self.addCleanup(tmp.cleanup)
        self.engine = create_engine("sqlite:///" + os.path.join(tmp.name, "rating.db"),
                                    connect_args={"timeout": 20, "check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        p = patch("database.SessionLocal", self.sessions)
        p.start()
        self.addCleanup(p.stop)
        Database._settings_cache.clear()
        self.addCleanup(Database._settings_cache.clear)
        with Database() as db:
            for uid in (self.UID, self.MANUAL):
                db.add_participant(dict(user_id=uid, name=f"Guest {uid}", game_tag=f"TAG{uid}",
                                        game_nickname=f"N{uid}", role=ParticipantRole.PENDING))
            for key, val in (("max_donat", "2"), ("max_guest", "3"), ("guest_admission_mode", "random"),
                             ("plus_points_chat_id", str(self.CHAT)), ("plus_redeem_cost", "10"),
                             ("guest_e_cost", "10"), ("plus_guest_ratio_percent", "100")):
                db.set_setting(key, val)
            db.db.add(PlusPoint(chat_id=self.CHAT, giver_id=999, receiver_id=self.UID,
                               amount=1000, reason="test-credit"))
            db.db.commit()

    def primary(self, token="101", *, guest=True):
        with Database() as db:
            db.set_setting("collection_1_collector_round_token", token)
            handlers.mark_collection_opened(db)
            if guest:
                db.admin_place_participant_in_round(1, self.UID, ParticipantRole.GUEST,
                                                   expected_round_token=token)

    def post(self, token="101"):
        with Database() as db:
            return db.record_primary_game_invitation(token, chat_id=self.CHAT, topic_id=11)

    def due(self, batch):
        return datetime.fromisoformat(batch["posted_at"]) + timedelta(minutes=6)

    def score(self, uid=None):
        with Database() as db:
            row = db.get_user_badge_stats(uid or self.UID)
            return row.times_guest if row else 0

    def second(self, token, *, mode="manual", paid_e=False):
        with Database() as db:
            settings = {"max_donat": 2, "max_ruby": 2, "max_guest": 3,
                        "ticket_price": 100, "ruby_price": 1, "collector_round_token": token,
                        "guest_admission_mode": "e" if paid_e else "random", "guest_e_cost": 10}
            db.configure_collection_slot(2, status="open", mode=mode, chat_id=-100222, topic_id=22,
                                         settings_json=json.dumps(settings))
            if paid_e:
                db.redeem_collection_two_e_guest(self.UID, 10)
            else:
                db.register_collection_two(self.UID, "guest")
                db.review_collection_guest(self.UID, True)

    def test_three_primary_rounds_accumulate_manually_added_guests(self):
        for n in range(1, 4):
            self.primary(str(100+n))
            with Database() as db:
                self.assertEqual(db.credit_completed_primary_round(), 1)
                self.assertEqual(db.credit_completed_primary_round(), 0)
                db.close_primary_round()
            self.assertEqual(self.score(), n)

    def test_primary_e_guest_and_manual_guest_both_count(self):
        self.primary(guest=False)
        with Database() as db:
            db.admin_place_participant_in_round(1, self.MANUAL, ParticipantRole.GUEST,
                                               expected_round_token="101")
            db.set_setting("guest_admission_mode", "e")
            self.assertEqual(db.redeem_primary_guest_slot(self.UID, self.UID, self.CHAT, 10, 3), 990)
            self.assertEqual(db.credit_completed_primary_round(), 2)
        self.assertEqual(self.score(), 1)
        self.assertEqual(self.score(self.MANUAL), 1)

    def test_three_second_rounds_accumulate_random_manual_and_e_guests(self):
        for n in range(1, 4):
            self.second(str(200+n), paid_e=n == 3)
            with Database() as db:
                if n == 2:
                    db.cancel_collection_two_application(self.UID, allow_confirmed=True)
                    db.admin_place_participant_in_round(2, self.UID, ParticipantRole.GUEST,
                                                       expected_round_token=str(200+n))
                db.change_collection_status(2, "finished")
            self.assertEqual(self.score(), n)

    def test_same_guest_in_both_slots_receives_one_credit_for_each(self):
        self.primary()
        self.second("201")
        with Database() as db:
            db.credit_completed_primary_round()
            db.change_collection_status(2, "finished")
        self.assertEqual(self.score(), 2)

    def test_primary_auto_finish_survives_session_restart_and_is_exactly_once(self):
        self.primary()
        batch = self.post()
        with Database() as db:
            self.assertIsNone(db.finish_primary_after_invite_if_due(now=datetime.fromisoformat(batch["posted_at"])))
        # A different Database instance models a restarted process; no in-memory timer.
        with Database() as db:
            event = db.finish_primary_after_invite_if_due(now=self.due(batch))
            self.assertEqual(event["ratings_credited"], 1)
            self.assertFalse(db.is_collection_roster_open(1))
        with Database() as db:
            self.assertIsNone(db.finish_primary_after_invite_if_due(now=self.due(batch)))
        self.assertEqual(self.score(), 1)

    def test_repeated_post_does_not_extend_finish_deadline(self):
        self.primary()
        first = self.post()
        self.assertEqual(self.post()["posted_at"], first["posted_at"])

    def test_old_primary_schedule_cannot_finish_a_new_or_second_round(self):
        self.primary()
        old = self.post()
        self.second("201")
        with Database() as db:
            db.close_primary_round()
        self.primary("102")
        with Database() as db:
            # Even a stale stored batch must fail the current token check.
            db.set_setting("collection_1_game_invitation", json.dumps(old))
            self.assertIsNone(db.finish_primary_after_invite_if_due(now=self.due(old)))
            self.assertTrue(db.is_collection_roster_open(1))
            self.assertEqual(db.get_collection_slot(2).status, "open")
        self.assertEqual(self.score(), 0)

    def test_cancelled_and_test_rounds_never_credit_guests(self):
        self.primary()
        with Database() as db:
            db.close_primary_round()
        self.assertEqual(self.score(), 0)
        self.primary("102")
        with Database() as db:
            db.set_setting("collection_test_mode", "1")
        batch = self.post("102")
        with Database() as db:
            self.assertEqual(db.finish_primary_after_invite_if_due(now=self.due(batch))["status"], "closed")
        self.second("201", mode="test")
        with Database() as db:
            db.change_collection_status(2, "finished")
        self.assertEqual(self.score(), 0)

    def test_real_open_after_test_resets_test_flag_but_backup_resume_does_not(self):
        with Database() as db:
            db.set_setting("collection_test_mode", "1")
            handlers.mark_collection_opened(db, new_round=False)
            self.assertEqual(db.get_setting("collection_test_mode"), "1")
        self.primary()
        with Database() as db:
            self.assertEqual(db.get_setting("collection_test_mode"), "0")
            self.assertEqual(db.credit_completed_primary_round(), 1)
        self.assertEqual(self.score(), 1)

    def test_backup_failure_rolls_back_rating_and_round_closure(self):
        self.primary()
        batch = self.post()
        with Database() as db:
            with patch.object(db, "create_backup", side_effect=RuntimeError("disk full")):
                with self.assertRaises(RuntimeError):
                    db.finish_primary_after_invite_if_due(now=self.due(batch))
        self.assertEqual(self.score(), 0)
        with Database() as db:
            self.assertTrue(db.is_collection_roster_open(1))
            self.assertEqual(db.finish_primary_after_invite_if_due(now=self.due(batch))["ratings_credited"], 1)
        self.assertEqual(self.score(), 1)

    def test_pending_receipt_delays_auto_finish_without_losing_guest_credit(self):
        self.primary()
        batch = self.post()
        with Database() as db:
            db.update_participant(self.MANUAL, {"pending_role": ParticipantRole.DONAT,
                                              "receipt_status": "pending", "receipt_file_id": "proof"})
            self.assertIsNone(db.finish_primary_after_invite_if_due(now=self.due(batch)))
        self.assertEqual(self.score(), 0)
        with Database() as db:
            db.update_participant(self.MANUAL, {"receipt_status": "rejected"})
            self.assertEqual(db.finish_primary_after_invite_if_due(now=self.due(batch))["ratings_credited"], 1)
        self.assertEqual(self.score(), 1)

    def test_concurrent_finalizers_cannot_increment_guest_twice(self):
        self.primary()
        batch = self.post()
        def finish(_):
            with Database() as db:
                return db.finish_primary_after_invite_if_due(now=self.due(batch))
        with ThreadPoolExecutor(max_workers=2) as pool:
            events = list(pool.map(finish, range(2)))
        self.assertEqual(sum(event is not None for event in events), 1)
        self.assertEqual(self.score(), 1)

    def test_background_finish_commits_score_even_if_telegram_is_unavailable(self):
        self.primary()
        batch = self.post()
        with Database() as db:
            batch["posted_at"] = (datetime.now(timezone.utc)-timedelta(minutes=6)).isoformat()
            db.set_setting("collection_1_game_invitation", json.dumps(batch))
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError("Telegram offline")))
        with patch.object(handlers, "update_party_slots_message", new_callable=AsyncMock):
            with self.assertRaises(RuntimeError):
                asyncio.run(collection_scheduler.primary_invitation_finish_once(bot))
        self.assertEqual(self.score(), 1)
        with Database() as db:
            self.assertFalse(db.is_collection_roster_open(1))

    def test_second_auto_finish_also_counts_guests_once_after_restart(self):
        self.second("201", paid_e=True)
        with Database() as db:
            slot = db.get_collection_slot(2)
            settings = json.loads(slot.settings_json)
            settings["game_invitation"] = {"group_message_id": 55,
                "group_posted_at": (datetime.now(timezone.utc)-timedelta(minutes=6)).isoformat()}
            db.configure_collection_slot(2, settings_json=json.dumps(settings))
        with Database() as db:
            self.assertEqual(db.finish_collection_two_after_invite_if_due()["status"], "finished")
        with Database() as db:
            self.assertIsNone(db.finish_collection_two_after_invite_if_due())
        self.assertEqual(self.score(), 1)

    def test_secondary_game_profile_guest_is_counted_under_its_own_profile(self):
        with Database() as db:
            db.create_second_profile(self.UID, "Second guest", None, "SECOND", "SECOND-TAG")
        self.primary(guest=False)
        with Database() as db:
            db.admin_place_participant_in_round(1, -self.UID, ParticipantRole.GUEST,
                                               expected_round_token="101")
            db.credit_completed_primary_round()
        with Database() as db:
            self.assertEqual(db.get_user_badge_stats(-self.UID).times_guest, 1)
            self.assertIsNone(db.get_user_badge_stats(self.UID))

    def test_atomic_credit_refreshes_loaded_stats_and_rolls_back(self):
        with Database() as db:
            db._stage_completed_rating_credit(self.UID, "Guest", None, ParticipantRole.GUEST)
            db.db.commit()
            loaded = db.get_user_badge_stats(self.UID)
            self.assertEqual(loaded.times_guest, 1)
            db._stage_completed_rating_credit(self.UID, "Guest", None, ParticipantRole.GUEST)
            self.assertEqual(loaded.times_guest, 2)
            db.db.rollback()
            self.assertEqual(loaded.times_guest, 1)

    def test_guest_leaderboard_shows_cumulative_count(self):
        for n in range(3):
            self.primary(str(100+n))
            with Database() as db:
                db.credit_completed_primary_round()
                db.close_primary_round()
        with Database() as db:
            self.assertEqual(db.get_badge_leaderboard_by_role("guest")[0].times_guest, 3)
        with (patch.object(handlers, "admin_badge", return_value=""),
              patch.object(handlers, "build_rating_period_note", return_value="")):
            self.assertIn("🎮 3", handlers.build_rating_text_role(self.UID, "guest"))


if __name__ == "__main__":
    unittest.main()
