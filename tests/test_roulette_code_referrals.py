"""One-time 90-second referral CODE entry in SCM 'Ники и теги' topic.

In-memory SQLite and mocked Telegram membership: never touches production.
Run: python -m unittest tests.test_roulette_code_referrals -v
"""
import re
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from models import NicknameRegistry, Participant, ParticipantRole
from roulette_features import (
    RouletteReferral, RouletteReferralCode, RoulettePendingReferralCode,
    referral_code_for_user, nickname_is_registered,
    start_nickname_referral_prompt, get_pending_referral_prompt,
    finish_referral_prompt, pop_expired_referral_prompts,
    _referral_candidates, _progress, REFERRAL_CODE_PATTERN,
)


class ReferralCodeTests(unittest.TestCase):
    REFERRER = 915000001
    CHAT = -1007771234567
    TOPIC = 5

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        self.addCleanup(self.engine.dispose)
        for model in (
            NicknameRegistry, Participant, RouletteReferral,
            RouletteReferralCode, RoulettePendingReferralCode
        ):
            model.__table__.create(self.engine, checkfirst=True)
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.ctx = patch("roulette_features.BotSession", self.sessions)
        self.ctx.start()
        self.addCleanup(self.ctx.stop)

    def register_nickname(self, uid, *, tag="A123", consent=True):
        with self.sessions() as db:
            db.add(NicknameRegistry(
                user_id=uid, name="Test", game_nickname="Wolf",
                game_tag=tag
            ))
            db.add(Participant(
                user_id=uid, name="Test",
                role=ParticipantRole.PENDING,
                consent_given=consent, external_member=False
            ))
            db.commit()

    def prompt(self, uid, prompt=77, registration=52):
        return start_nickname_referral_prompt(
            uid, self.CHAT, self.TOPIC, prompt, registration
        )

    def test_code_is_permanent_unique_and_does_not_reveal_telegram_id(self):
        one = referral_code_for_user(self.REFERRER)
        two = referral_code_for_user(self.REFERRER + 1)
        self.assertEqual(one, referral_code_for_user(self.REFERRER))
        self.assertNotEqual(one, two)
        self.assertIsNotNone(REFERRAL_CODE_PATTERN.fullmatch(one))
        self.assertIsNotNone(re.fullmatch(r"SCM-[A-Z2-9]{10}", one))
        self.assertNotIn(str(self.REFERRER), one)

    def test_not_registered_cannot_open_prompt(self):
        user = 916000001
        self.assertFalse(self.prompt(user))
        self.assertIsNone(get_pending_referral_prompt(user, self.CHAT))
        self.register_nickname(user, tag="")
        self.assertFalse(self.prompt(user))

    def test_correct_code_is_attributed_once_and_erases_prompt(self):
        code = referral_code_for_user(self.REFERRER)
        invitee = 916000002
        self.register_nickname(invitee)
        self.assertTrue(self.prompt(invitee))
        details = get_pending_referral_prompt(invitee, self.CHAT, self.TOPIC)
        self.assertEqual(details["prompt_message_id"], 77)
        self.assertEqual(details["registration_message_id"], 52)
        self.assertFalse(details["expired"])
        self.assertIsNone(get_pending_referral_prompt(invitee, self.CHAT + 1))
        self.assertIsNone(get_pending_referral_prompt(invitee, self.CHAT, 999))

        status, info = finish_referral_prompt(invitee, self.CHAT, code)
        self.assertEqual(status, "accepted")
        self.assertEqual(info["prompt_message_id"], 77)
        self.assertIsNone(get_pending_referral_prompt(invitee, self.CHAT))
        with self.sessions() as db:
            self.assertEqual(db.get(RouletteReferral, invitee).inviter_id, self.REFERRER)
            self.assertEqual(_referral_candidates(db, self.REFERRER), [invitee])
            self.assertEqual(_progress(
                db, self.REFERRER, {"kind":"referrals","target":5},
                referral_verified=[invitee]), 1)
        again, _ = finish_referral_prompt(invitee, self.CHAT, code)
        self.assertEqual(again, "absent")
        self.assertFalse(self.prompt(invitee))

    def test_wrong_code_and_self_code_do_not_consume_prompt(self):
        invitee = 916000003
        self.register_nickname(invitee)
        self.assertTrue(self.prompt(invitee))
        self_code = referral_code_for_user(invitee)
        self.assertEqual(finish_referral_prompt(invitee, self.CHAT, self_code)[0], "self")
        self.assertEqual(finish_referral_prompt(invitee, self.CHAT, "SCM-AAAAAAAAAA")[0], "invalid")
        self.assertEqual(finish_referral_prompt(invitee, self.CHAT, "not a code")[0], "invalid")
        self.assertIsNotNone(get_pending_referral_prompt(invitee, self.CHAT))
        code = referral_code_for_user(self.REFERRER)
        self.assertEqual(finish_referral_prompt(invitee, self.CHAT, code)[0], "accepted")

    def test_cancel_keeps_nick_and_tag_and_does_not_credit_friend(self):
        uid = 916000004
        self.register_nickname(uid)
        self.prompt(uid)
        status, info = finish_referral_prompt(uid, self.CHAT, cancel=True)
        self.assertEqual(status, "cancelled")
        self.assertEqual(info["prompt_message_id"], 77)
        self.assertTrue(nickname_is_registered(uid))
        self.assertIsNone(get_pending_referral_prompt(uid, self.CHAT))
        with self.sessions() as db:
            self.assertIsNone(db.get(RouletteReferral, uid))

    def test_exact_90_seconds_expires_prompt_without_credit(self):
        uid = 916000005
        self.register_nickname(uid)
        self.prompt(uid, prompt=99, registration=51)
        with self.sessions() as db:
            row = db.get(RoulettePendingReferralCode, uid)
            row.expires_at = datetime.utcnow() - timedelta(milliseconds=1)
            db.commit()
        status, info = finish_referral_prompt(uid, self.CHAT, referral_code_for_user(self.REFERRER))
        self.assertEqual(status, "expired")
        self.assertEqual(info["prompt_message_id"], 99)
        self.assertIsNone(get_pending_referral_prompt(uid, self.CHAT))
        with self.sessions() as db:
            self.assertIsNone(db.get(RouletteReferral, uid))

    def test_restart_watchdog_clears_expired_prompts(self):
        uid = 916000006
        self.register_nickname(uid)
        self.prompt(uid, prompt=101, registration=102)
        with self.sessions() as db:
            db.get(RoulettePendingReferralCode, uid).expires_at = (
                datetime.utcnow() - timedelta(seconds=1)
            )
            db.commit()
        self.assertEqual(pop_expired_referral_prompts(), [(self.CHAT, 101, 102)])
        self.assertIsNone(get_pending_referral_prompt(uid, self.CHAT))
        self.assertEqual(pop_expired_referral_prompts(), [])

    def test_five_confirmed_unique_invitees_finish_task(self):
        code = referral_code_for_user(self.REFERRER)
        ids = [917000001 + i for i in range(5)]
        for uid in ids:
            self.register_nickname(uid)
            self.assertTrue(self.prompt(uid))
            self.assertEqual(finish_referral_prompt(uid, self.CHAT, code)[0], "accepted")
        with self.sessions() as db:
            eligible = _referral_candidates(db, self.REFERRER)
            self.assertEqual(eligible, ids)
            task = {"kind": "referrals", "target": 5}
            self.assertEqual(_progress(db, self.REFERRER, task, referral_verified=ids[:4]), 4)
            self.assertEqual(_progress(db, self.REFERRER, task, referral_verified=ids), 5)

    def test_telegram_topic_prompt_requires_code_or_cancel_and_deletes_messages(self):
        root = Path(__file__).resolve().parent.parent
        bot = (root / "bot.py").read_text(encoding="utf-8")
        miniapp = (root / "roulette.js").read_text(encoding="utf-8")
        html = (root / "roulette.html").read_text(encoding="utf-8")
        backend = (root / "roulette_features.py").read_text(encoding="utf-8")
        self.assertIn("class NicknameReferralCodeMiddleware", bot)
        self.assertIn("event.message_thread_id != config.NICKNAME_TOPIC_ID", bot)
        self.assertIn("was_registered", bot)
        self.assertIn("start_nickname_referral_prompt", bot)
        self.assertIn("1 минута 30 секунд", bot)
        self.assertIn('callback_data="referralcode:cancel:"', bot)
        self.assertIn("referral_code_prompt_watchdog", bot)
        self.assertIn("bot.delete_message(chat_id, message_id)", bot)
        self.assertIn("finish_referral_prompt", bot)
        self.assertIn("referral_code", miniapp)
        self.assertNotIn("taskData.referral_link", miniapp)
        self.assertIn('id="referralOverlay"', html)
        self.assertIn('"referral_code": code', backend)
        self.assertIn("timedelta(seconds=90)", backend)


if __name__ == "__main__":
    unittest.main()
