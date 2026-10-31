"""Roulette mission verification against actual group, nickname registry and receipts.

No Telegram API or production databases are contacted during these tests.
Run: python -m unittest tests.test_roulette_task_verification -v
"""
import asyncio
import unittest
from datetime import datetime
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import (
    Participant, ParticipantRole, NicknameRegistry, Settings, CollectionSlot,
    CollectionEntry,
)
from roulette_features import (
    RouletteReferral, capture_referral, _referral_candidates,
    _verified_referral_ids, _collection_progress, _progress,
)


class RouletteTaskVerificationTests(unittest.TestCase):
    INVITER = 928000001

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        self.addCleanup(self.engine.dispose)
        for model in (
            Participant, NicknameRegistry, Settings, CollectionSlot, CollectionEntry,
            RouletteReferral,
        ):
            model.__table__.create(self.engine, checkfirst=True)
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.patch = patch("roulette_features.BotSession", self.sessions)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def add_player(self, db, uid, *, consent=True, external=False, nickname=None, tag=None):
        db.add(Participant(
            user_id=uid, name="Player " + str(uid),
            role=ParticipantRole.PENDING,
            consent_given=consent,
            external_member=external,
            paid=False,
            receipt_status="none",
        ))
        if nickname is not None:
            db.add(NicknameRegistry(
                user_id=uid, game_nickname=nickname, game_tag=tag or "",
            ))

    def test_clicker_link_preserves_telegram_auth_without_closing_roulette(self):
        from pathlib import Path
        script = (Path(__file__).resolve().parent.parent / "roulette.js").read_text(encoding="utf-8")
        clicker = script.split("function openScmClicker(){", 1)[1].split("function openMainGroup(){", 1)[0]
        self.assertIn("new URL('/index.html',window.location.origin)", clicker)
        self.assertIn("window.location.assign(target.toString())", clicker)
        self.assertIn("fragment.set('tgWebAppData',tg.initData)", clicker)
        self.assertIn("target.search=window.location.search", clicker)
        self.assertNotIn("tg.close()", clicker)
        self.assertIn('data-go-clicker="1"', script)
        self.assertIn('data-go-group="1"', script)
        self.assertIn("/api/roulette/group-invite", script)
        self.assertIn("('refreshTasks')", script)
        from roulette_features import DEFAULT_TASKS
        self.assertEqual(next(t for t in DEFAULT_TASKS if t["kind"] == "referrals")["target"], 5)

    def test_new_friends_require_bot_start_and_registered_nick_and_tag(self):
        with self.sessions() as db:
            # All four were attributed via first /start (existing rows disallowed).
            for uid in (111111111, 111111112, 111111113, 111111114):
                db.add(RouletteReferral(invitee_id=uid, inviter_id=self.INVITER))
            self.add_player(db, 111111111, nickname="Wolf", tag="A123")
            self.add_player(db, 111111112, nickname="Wolf2", tag="")  # no tag
            self.add_player(db, 111111113, consent=False, nickname="W3", tag="B123")
            self.add_player(db, 111111114, nickname=None)  # no topic command
            db.commit()
            self.assertEqual(_referral_candidates(db, self.INVITER), [111111111])
            task = {"kind": "referrals", "target": 5}
            self.assertEqual(_progress(db, self.INVITER, task, referral_verified=[]), 0)
            self.assertEqual(_progress(db, self.INVITER, task, referral_verified=[111111111]), 1)
            # Remove the validated nickname: previous membership cannot count.
            db.query(NicknameRegistry).filter_by(user_id=111111111).delete()
            db.commit()
            self.assertEqual(_progress(db, self.INVITER, task, referral_verified=[111111111]), 0)

    def test_group_membership_must_be_live_to_credit_friends(self):
        async def fake_membership(uid, *, chat_id, session):
            return uid in {10, 12, 14, 16, 18}
        async def check():
            with patch("roulette_features._membership", new=fake_membership):
                return await _verified_referral_ids([10, 11, 12, 13, 14, 15, 16, 17, 18], 5, -100123)
        self.assertEqual(asyncio.run(check()), [10, 12, 14, 16, 18])
        self.assertEqual(asyncio.run(_verified_referral_ids([10], 5, None)), [])

    def test_existing_nickname_registry_user_cannot_be_referred_as_new(self):
        uid = 111111115
        with self.sessions() as db:
            db.add(NicknameRegistry(
                user_id=uid, game_nickname="Known", game_tag="KNOWN"
            ))
            db.commit()
        self.assertFalse(capture_referral(uid, self.INVITER))
        with self.sessions() as db:
            self.assertIsNone(db.get(RouletteReferral, uid))

    def test_paid_dealer_and_sponsor_only_when_current_receipt_is_approved(self):
        uid = 112000001
        with self.sessions() as db:
            db.add(Settings(key="collection_open", value="1"))
            participant = Participant(
                user_id=uid, name="Main", role=ParticipantRole.DONAT,
                paid=True, receipt_status="approved", is_guest=False,
            )
            db.add(participant)
            db.commit()
            self.assertEqual(_collection_progress(db, uid), 1)
            participant.is_guest = True
            db.flush()
            self.assertEqual(_collection_progress(db, uid), 0)
            participant.is_guest = False
            participant.receipt_status = "pending"
            db.flush()
            self.assertEqual(_collection_progress(db, uid), 0)
            participant.receipt_status = "approved"
            participant.paid = False
            db.flush()
            self.assertEqual(_collection_progress(db, uid), 0)
            participant.paid = True
            db.query(Settings).filter_by(key="collection_open").one().value = "0"
            db.flush()
            self.assertEqual(_collection_progress(db, uid), 0)

    def test_second_game_profile_approved_role_is_counted_but_guests_are_not(self):
        uid = 112000002
        with self.sessions() as db:
            db.add(Settings(key="collection_open", value="0"))
            self.add_player(db, -uid, nickname="Second", tag="X2")
            slot = CollectionSlot(slot_number=2, status="open")
            db.add(slot)
            db.flush()
            entry = CollectionEntry(
                collection_id=slot.id, user_id=-uid, role="ruby",
                display_name="Second", receipt_status="approved",
                approved_at=datetime.utcnow(), is_guest=False,
            )
            db.add(entry)
            db.commit()
            self.assertEqual(_collection_progress(db, uid), 1)
            entry.role = "guest"
            entry.is_guest = True
            db.flush()
            self.assertEqual(_collection_progress(db, uid), 0)
            entry.role = "ruby"
            entry.is_guest = False
            entry.receipt_status = "pending"
            db.flush()
            self.assertEqual(_collection_progress(db, uid), 0)
            entry.receipt_status = "approved"
            slot.status = "closed"
            db.flush()
            self.assertEqual(_collection_progress(db, uid), 0)


if __name__ == "__main__":
    unittest.main()
