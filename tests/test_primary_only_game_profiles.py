"""Primary game profile is mandatory for SCM Clicker and Roulette.

Tests do not touch production DB, user balances, or Telegram API.
"""
import asyncio
from datetime import datetime
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiogram.types import Chat, Message, User
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import game_profile_access as access
import clicker_api
import roulette
import bot
from models import Base, Settings, Participant


UID = 848484848
ERROR_FLAG = "secondary_profile_forbidden"


class PrimaryOnlyGameTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="scm-primary-games-")
        self.addCleanup(tmp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(tmp.name, "access.sqlite3"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session_factory = sessionmaker(bind=engine)
        with self.session_factory() as db:
            db.add(Participant(user_id=UID, name="Registered",game_nickname="Player",game_tag="TAG"))
            db.commit()
        patcher = patch.object(access, "BotSessionLocal", self.session_factory)
        patcher.start()
        self.addCleanup(patcher.stop)

    def select(self, profile):
        with self.session_factory() as db:
            row = db.query(Settings).filter_by(key=f"active_profile_{UID}").first()
            if row:
                row.value = profile
            else:
                db.add(Settings(key=f"active_profile_{UID}", value=profile))
            db.commit()

    def req(self, path):
        return SimpleNamespace(path=path, headers={"X-Telegram-Init-Data": "signed-data"},
                               method="POST" if "spin" in path or "click" in path else "GET")

    def assert_forbidden(self, callback):
        with self.assertRaises(web.HTTPForbidden) as caught:
            callback()
        self.assertEqual(caught.exception.status, 403)
        self.assertIn(ERROR_FLAG, caught.exception.text)
        self.assertIn("основного", caught.exception.text.lower())

    def test_primary_and_unset_profile_allowed_and_secondary_denied(self):
        self.assertFalse(access.secondary_game_profile_selected(UID))
        access.require_primary_game_profile(UID)
        self.select("1")
        access.require_primary_game_profile(UID)
        self.select("2")
        self.assertTrue(access.secondary_game_profile_selected(UID))
        self.assert_forbidden(lambda: access.require_primary_game_profile(UID))
        self.select("1")
        access.require_primary_game_profile(UID)

    def test_clicker_entry_and_authenticated_calls_are_denied_live(self):
        for endpoint in ("/api/me", "/api/click", "/api/upgrade",
                         "/api/upgrades", "/api/daily-bonus", "/api/tasks/claim"):
            with self.subTest(endpoint=endpoint):
                self.select("2")
                with patch.object(clicker_api, "valid_init", return_value={"id": UID}):
                    self.assert_forbidden(lambda: clicker_api.auth(self.req(endpoint)))
                self.select("1")
                with patch.object(clicker_api, "valid_init", return_value={"id": UID}):
                    self.assertEqual(clicker_api.auth(self.req(endpoint))[0], UID)

    def test_clicker_admin_controls_are_not_accidentally_disabled(self):
        self.select("2")
        with patch.object(clicker_api, "valid_init", return_value={"id": UID}):
            # This test validates only profile gating, not admin privileges.
            self.assertEqual(
                clicker_api.auth(self.req("/api/admin/dashboard"))[0], UID)

    def test_cookie_cannot_bypass_secondary_profile(self):
        self.select("2")
        with (patch.object(clicker_api, "valid_init", return_value=None),
              patch.object(clicker_api, "_session_user", return_value=UID)):
            self.assert_forbidden(lambda: clicker_api.auth(self.req("/api/click")))
            async def execute():
                await clicker_api.auth_session(self.req("/api/auth/session"))
            with self.assertRaises(web.HTTPForbidden):
                asyncio.run(execute())

    def test_roulette_requires_primary_for_all_signed_api_calls(self):
        self.select("2")
        with patch.object(clicker_api, "valid_init", return_value={"id": UID}):
            for endpoint in ("/api/roulette/state", "/api/roulette/spin",
                             "/api/roulette/tasks/claim", "/api/roulette/prizes/use"):
                with self.subTest(endpoint=endpoint):
                    self.assert_forbidden(lambda: roulette._principal(self.req(endpoint)))
        self.select("1")
        with patch.object(clicker_api, "valid_init", return_value={"id": UID}):
            self.assertEqual(roulette._principal(self.req("/api/roulette/spin")), UID)

    def test_telegram_launcher_blocks_both_games_without_affecting_other_text(self):
        self.select("2")
        async def check():
            m = bot.PrimaryGameProfileMiddleware()
            handler = AsyncMock()
            for label in ("🎮 SCM Clicker", "🎰 Рулетка"):
                message = Message(
                    message_id=11, date=datetime.now(),
                    chat=Chat(id=UID, type="private"),
                    from_user=User(id=UID, is_bot=False, first_name="Player"),
                    text=label,
                )
                with patch.object(Message, "answer", new_callable=AsyncMock) as reply:
                    await m(handler, message, {})
                    reply.assert_awaited_once()
                    self.assertIn("основного", reply.await_args.args[0].lower())
                handler.assert_not_awaited()
            self.select("1")
            message = Message(
                message_id=12, date=datetime.now(),
                chat=Chat(id=UID, type="private"),
                from_user=User(id=UID, is_bot=False, first_name="Player"),
                text="🎰 Рулетка",
            )
            await m(handler, message, {})
            handler.assert_awaited_once()
        asyncio.run(check())

    def test_both_miniapp_frontends_show_reason_and_help_is_updated(self):
        from pathlib import Path
        from help_guides import HELP_CHAPTERS
        clicker = Path("index.html").read_text(encoding="utf-8")
        wheel = Path("roulette.js").read_text(encoding="utf-8")
        self.assertIn(ERROR_FLAG, clicker)
        self.assertIn(ERROR_FLAG, wheel)
        for name in ("📖 Профиль и второй профиль", "📖 Наши игры и доступ",
                     "📖 Кликер и поддержка"):
            self.assertIn("основн", HELP_CHAPTERS[name].lower())


if __name__ == "__main__":
    unittest.main()
