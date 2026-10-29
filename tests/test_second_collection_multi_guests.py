"""Regression: second-collection guest approvals are multi-seat and independent."""
import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import handlers
from database import Database
from models import Base


class GuestTwoMultiSeatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="scm-guest-two-")
        self.addCleanup(self.tmp.cleanup)
        self.engine = create_engine(
            "sqlite:///" + os.path.join(self.tmp.name, "party.sqlite"),
            connect_args={"timeout": 30, "check_same_thread": False},
        )
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.session_patch = patch("database.SessionLocal", self.sessions)
        self.session_patch.start()
        self.addCleanup(self.session_patch.stop)
        Database._settings_cache.clear()
        with Database() as db:
            db.configure_collection_slot(
                2, status="open",
                settings_json=json.dumps({
                    "max_guest": 3, "max_donat": 2, "max_ruby": 2,
                    "ticket_price": 100, "ruby_price": 100,
                }),
            )
            for uid in (711001, 711002, 711003, 711004):
                db.register_collection_two(uid, "guest", display_name=f"Игрок {uid}")

    @staticmethod
    def callback(data):
        message = SimpleNamespace(
            chat=SimpleNamespace(type="private"),
            answer=AsyncMock(),
            edit_reply_markup=AsyncMock(),
        )
        return SimpleNamespace(
            data=data, message=message, from_user=SimpleNamespace(id=99),
            answer=AsyncMock(), bot=object(),
        )

    def test_multiple_manual_approvals_and_configured_cap(self):
        with Database() as db:
            for uid in (711001, 711002, 711003):
                entry = db.review_collection_guest(uid, True)
                self.assertIsNotNone(entry.approved_at)
            cap = db.get_collection_two_capacity()["guest"]
            self.assertEqual((cap["confirmed"], cap["limit"], cap["free"]), (3, 3, 0))
            with self.assertRaisesRegex(ValueError, "Лимит гостей"):
                db.review_collection_guest(711004, True)
            self.assertIsNone(db.get_collection_entry(2, 711004).approved_at)
            self.assertEqual(db.get_collection_summary(1)["guests"], 0)

    def test_increasing_only_second_limit_allows_more_guests(self):
        with Database() as db:
            for uid in (711001, 711002, 711003):
                db.review_collection_guest(uid, True)
            db.update_collection_two_threshold("max_guest", 4)
            db.review_collection_guest(711004, True)
            self.assertEqual(db.get_collection_two_capacity()["guest"]["confirmed"], 4)
            self.assertEqual(db.get_collection_two_limits()["guest"], 4)
            self.assertEqual(db._primary_capacity_limits()["guest"], 3)

    def test_admin_can_preview_and_confirm_three_in_one_action(self):
        menu = self.callback("collection_two_guest_candidates")
        pick = self.callback("scm2_guest_pick:3")
        state_data = {}

        class FakeState:
            async def update_data(self, **kwargs):
                state_data.update(kwargs)

            async def get_data(self):
                return dict(state_data)

        state = FakeState()
        with (patch("handlers.is_admin", return_value=True),
              patch("handlers.is_super_admin", return_value=False),
              patch("handlers.update_collection_two_slots_message", new_callable=AsyncMock),
              patch("handlers.safe_send_message", new_callable=AsyncMock)):
            asyncio.run(handlers.collection_two_guest_candidates(menu))
            markup = menu.message.answer.await_args_list[0].kwargs["reply_markup"]
            callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
            self.assertIn("scm2_guest_pick:3", callbacks)
            asyncio.run(handlers.collection_two_guest_pick(pick, state))
            self.assertEqual(len(state_data["scm2_guest_draw_ids"]), 3)
            self.assertEqual(
                pick.message.answer.await_args_list[0].args[0].startswith("🎲 ПРЕВЬЮ ГОСТЕЙ"),
                True,
            )
            commit = self.callback(
                "scm2_guest_draw_confirm:" + state_data["scm2_guest_draw_nonce"]
            )
            asyncio.run(handlers.collection_two_guest_draw_confirm(commit, state))
            self.assertEqual(state_data["scm2_guest_draw_ids"], [])
            with Database() as db:
                cap = db.get_collection_two_capacity()["guest"]
                self.assertEqual((cap["confirmed"], cap["free"]), (3, 0))
                self.assertEqual(db.get_collection_summary(1)["guests"], 0)
            # Replaying an old confirmation cannot count a guest twice.
            asyncio.run(handlers.collection_two_guest_draw_confirm(commit, state))
            with Database() as db:
                self.assertEqual(db.get_collection_two_capacity()["guest"]["confirmed"], 3)


if __name__ == "__main__":
    unittest.main()
