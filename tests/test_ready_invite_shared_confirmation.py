"""Persist admin notification IDs; one confirmation per round and one dispatcher."""
import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from models import Base, Settings
from database import Database
import handlers


class SharedConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = create_engine("sqlite:///" + os.path.join(self.tmp.name, "test.db"))
        Base.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        p = patch("database.SessionLocal", sessionmaker(bind=self.engine))
        p.start()
        self.addCleanup(p.stop)
        Database._settings_cache.clear()
        self.addCleanup(Database._settings_cache.clear)

    def test_claim_persists_and_is_independent_for_each_round(self):
        with patch.object(handlers, "ready_invite_snapshot", return_value={"token": "123"}):
            self.assertTrue(handlers._claim_ready_invite(1, "123"))
            self.assertFalse(handlers._claim_ready_invite(1, "123"))
            self.assertTrue(handlers._claim_ready_invite(2, "123"))
        with Database() as db:
            self.assertEqual(db.db.query(Settings).filter_by(
                key="collection_ready_invite_claim_1").one().value, "123")
        with patch.object(handlers, "ready_invite_snapshot", return_value={"token": "124"}):
            self.assertTrue(handlers._claim_ready_invite(1, "124"))

    def test_all_admin_message_ids_survive_restart_and_cleanup_uses_exact_round(self):
        with patch.object(handlers, "ready_invite_snapshot", return_value={"token": "123"}):
            handlers._mark_ready_invite_alert(1, "123", 101, 5001)
            handlers._mark_ready_invite_alert(1, "123", 202, 5002)
            handlers._mark_ready_invite_alert(2, "123", 101, 6001)
        self.assertCountEqual(handlers._ready_invite_message_refs(1, "123"),
                              [(101, 5001), (202, 5002)])
        async def run():
            bot = SimpleNamespace(delete_message=AsyncMock())
            async def read(fn, *args):
                return fn(*args)
            with patch.object(handlers, "_run_bot_db", side_effect=read):
                await handlers.clear_ready_invite_messages(bot, 1, "123")
            self.assertCountEqual([c.args for c in bot.delete_message.await_args_list],
                                  [(101, 5001), (202, 5002)])
        asyncio.run(run())

    def test_two_admins_pressing_same_round_dispatch_only_once(self):
        async def run():
            claimed = False
            snapshot = {"slot": 1, "token": "123"}
            async def read(fn, *args):
                nonlocal claimed
                if fn is handlers._get_ready_invite_snapshot:
                    return None if claimed else snapshot
                if fn is handlers._claim_ready_invite:
                    if claimed:
                        return False
                    claimed = True
                    return True
            callbacks = [
                SimpleNamespace(from_user=SimpleNamespace(id=uid),
                    message=SimpleNamespace(chat=SimpleNamespace(type="private")),
                    bot=SimpleNamespace(), data="ready_invite:1:123", answer=AsyncMock())
                for uid in (101, 202)]
            states = [SimpleNamespace(clear=AsyncMock(),
                      get_data=AsyncMock(return_value={"invite_round_token": "123"}))
                      for _ in callbacks]
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "_run_bot_db", side_effect=read),
                  patch.object(handlers, "prepare_saved_collector", new_callable=AsyncMock, return_value=True),
                  patch.object(handlers, "clear_ready_invite_messages", new_callable=AsyncMock) as clear,
                  patch.object(handlers, "invsel_send", new_callable=AsyncMock) as dispatch):
                await asyncio.gather(*(handlers.ready_invite_one_tap(cb, st)
                                       for cb, st in zip(callbacks, states)))
                dispatch.assert_awaited_once()
                clear.assert_awaited_once()
        asyncio.run(run())

    def test_invitation_contains_selected_round_copyable_tag_and_game_button(self):
        async def run():
            for slot in (1, 2):
                bot = SimpleNamespace(send_message=AsyncMock())
                ok = await handlers.send_collector_invite_to_participant(
                    bot, 1234567, {"nick": "SCM кыса", "tag": "11fzlv", "name": "SCM кыса"},
                    collection_slot=slot)
                self.assertTrue(ok)
                text = bot.send_message.await_args.args[1]
                self.assertIn(f"СБОР №{slot}", text)
                self.assertIn("`11fzlv`", text)
                self.assertIn("Скопируйте тег", text)
                self.assertTrue(bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][0].url)
        asyncio.run(run())
