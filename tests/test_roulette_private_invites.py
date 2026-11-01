"""One-use links for private SCM Sunday City Mafia group.

Tests use mocked Telegram Bot API and an in-memory SQLite DB; no production
chat is accessed. Run: python -m unittest tests.test_roulette_private_invites -v
"""
import asyncio
import os
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from roulette_features import RoulettePrivateGroupInvite, private_group_invite


class FakeInviteResponse:
    status = 200

    def __init__(self, link):
        self.link = link

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def json(self, **kwargs):
        return {"ok": True, "result": {"invite_link": self.link}}


class FakeInviteSession:
    def __init__(self, records, **kwargs):
        self.records = records

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    def post(self, url, json):
        self.records.append((url, dict(json)))
        return FakeInviteResponse("https://t.me/+ABCdef123_" + str(len(self.records)))


class PrivateGroupInviteTests(unittest.TestCase):
    UID = 923001234

    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        self.addCleanup(self.engine.dispose)
        RoulettePrivateGroupInvite.__table__.create(self.engine)
        self.sessions = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.records = []
        self.contexts = [
            patch("roulette_features.BotSession", self.sessions),
            patch("roulette_features._main_chat_id", return_value=-10012345678),
            patch("roulette_features.aiohttp.ClientSession",
                  side_effect=lambda **kw: FakeInviteSession(self.records, **kw)),
            patch.dict(os.environ, {"BOT_TOKEN": "123456:fake-bot-token"}),
        ]
        for ctx in self.contexts:
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_created_link_is_private_one_use_and_cached_for_same_telegram_user(self):
        first = asyncio.run(private_group_invite(self.UID))
        self.assertTrue(first.startswith("https://t.me/+"))
        self.assertEqual(len(self.records), 1)
        api_url, payload = self.records[0]
        self.assertTrue(api_url.endswith("/createChatInviteLink"))
        self.assertEqual(payload["chat_id"], -10012345678)
        self.assertEqual(payload["member_limit"], 1)
        self.assertGreaterEqual(payload["expire_date"], int(datetime.now(timezone.utc).timestamp()) + 23 * 3600)
        self.assertLess(payload["expire_date"], int(datetime.now(timezone.utc).timestamp()) + 25 * 3600)

        # Repeated clicks reuse a valid invite instead of generating spam.
        second = asyncio.run(private_group_invite(self.UID))
        self.assertEqual(first, second)
        self.assertEqual(len(self.records), 1)

        # Different users are issued different Telegram group links.
        third = asyncio.run(private_group_invite(self.UID + 1))
        self.assertNotEqual(first, third)
        self.assertEqual(len(self.records), 2)

        # An expired invitation can be regenerated for its original user.
        with self.sessions() as db:
            row = db.get(RoulettePrivateGroupInvite, self.UID)
            row.expires_at = datetime.utcnow() - timedelta(minutes=1)
            db.commit()
        renewed = asyncio.run(private_group_invite(self.UID))
        self.assertNotEqual(first, renewed)
        self.assertEqual(len(self.records), 3)

    def test_token_and_group_are_required(self):
        with patch.dict(os.environ, {"BOT_TOKEN": ""}):
            with self.assertRaisesRegex(RuntimeError, "токен"):
                asyncio.run(private_group_invite(self.UID))
        with patch("roulette_features._main_chat_id", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "основной чат"):
                asyncio.run(private_group_invite(self.UID))

    def test_private_group_link_is_independent_of_referral_code(self):
        root = Path(__file__).resolve().parent.parent
        script = (root / "roulette.js").read_text(encoding="utf-8")
        page = (root / "roulette.html").read_text(encoding="utf-8")
        backend = (root / "roulette_features.py").read_text(encoding="utf-8")
        bot = (root / "bot.py").read_text(encoding="utf-8")

        # The bot may issue private group links for users who explicitly
        # request them, but invitation attribution uses a random CODE shown
        # in Tasks and entered after FIRST nickname/tag registration.
        self.assertIn('"/createChatInviteLink"', backend)
        self.assertIn("RoulettePrivateGroupInvite", backend)
        self.assertIn("member_limit", backend)
        self.assertIn("/api/roulette/group-invite", backend)
        self.assertIn("/api/roulette/group-invite", script)
        self.assertIn('id="groupInviteOverlay"', page)
        self.assertIn("groupInviteInput", script)
        self.assertIn("groupCopyBtn", script)
        self.assertIn("referral_code_for_user(uid)", backend)
        self.assertIn("class NicknameReferralCodeMiddleware", bot)
        self.assertIn("start_nickname_referral_prompt", bot)
        self.assertNotIn("RouletteReferralCaptureMiddleware", bot)
        self.assertNotIn("private_group_invite(event.from_user.id)", bot)
        self.assertIn("return result", bot)



if __name__ == "__main__":
    unittest.main()
