"""Two game profiles on one Telegram account can register in both SCM rounds.

Exercises real SQLite constraints/receipts, rather than trusting public UI labels.
"""
import asyncio
import hashlib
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
from models import Base, CollectionEntry, ParticipantRole, PlusPoint


class TwoGameProfilesInTwoRoundsTests(unittest.TestCase):
    UID = 521285508
    CHAT = -1003786224111

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="scm-dual-profiles-")
        self.addCleanup(self.tmp.cleanup)
        self.engine = create_engine(
            "sqlite:///" + os.path.join(self.tmp.name, "party.db"),
            connect_args={"timeout": 20, "check_same_thread": False},
        )
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.session_patch = patch("database.SessionLocal", self.sessions)
        self.session_patch.start()
        self.addCleanup(self.session_patch.stop)
        Database._settings_cache.clear()
        with Database() as db:
            db.set_setting("collection_open", "1")
            db.set_setting("max_donat", "5")
            db.set_setting("max_ruby", "5")
            db.set_setting("max_guest", "3")
            db.set_setting("max_tickets", "40")
            db.set_setting("plus_points_chat_id", str(self.CHAT))
            db.set_setting("plus_redeem_cost", "8000")
            db.set_setting("plus_guest_ratio_percent", "100")
            db.configure_collection_slot(
                2, status="open", chat_id=self.CHAT, topic_id=666814,
                settings_json=json.dumps({
                    "ticket_price": 110, "ruby_price": 1,
                    "max_donat": 5, "max_ruby": 5,
                    "max_guest": 3, "max_tickets": 40,
                    "min_ruby": 200, "min_tickets": 1,
                }),
            )
            db.add_participant({
                "user_id": self.UID, "name": "Основной",
                "game_nickname": "FIRST_NICK", "game_tag": "F123",
                "role": ParticipantRole.PENDING,
            })
            db.create_second_profile(
                self.UID, name="Второй", username="same_owner",
                nickname="SECOND_NICK", tag="S456",
            )

    def test_one_account_has_two_independent_entries_in_each_collection(self):
        with Database() as db:
            self.assertEqual(db.get_effective_user_id(self.UID), self.UID)
            db.set_pending_payment(
                -self.UID, ParticipantRole.RUBY, 0, 200, 0, "first-round-proof",
            )
            primary = db.register_collection_two(self.UID, "donat", 5)
            secondary = db.register_collection_two(-self.UID, "ruby", 400)
            self.assertEqual(primary.user_id, self.UID)
            self.assertEqual(secondary.user_id, -self.UID)
            self.assertEqual(primary.game_nickname, "FIRST_NICK")
            self.assertEqual(secondary.game_nickname, "SECOND_NICK")
            self.assertEqual(secondary.game_tag, "S456")
            self.assertEqual(db.get_collection_two_capacity()["donat"]["occupied"], 0)
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["occupied"], 0)
            self.assertEqual(db.get_participant(-self.UID).pending_ruby_amount, 200)
            self.assertEqual(db.get_participant(self.UID).role, ParticipantRole.PENDING)
            # Review the second profile's slot-two check only.
            db.submit_collection_receipt(2, -self.UID, "slot-two-second-proof")
            reviewed = db.review_collection_receipt(
                2, -self.UID, True,
                hashlib.sha256(b"slot-two-second-proof").hexdigest()[:16],
            )
            self.assertEqual(reviewed.receipt_status, "approved")
            self.assertEqual(db.get_collection_entry(2, self.UID).receipt_status,
                             "not_submitted")
            self.assertEqual(db.get_participant(-self.UID).receipt_status, "pending")

    def test_switching_active_profile_changes_only_second_round_view(self):
        with Database() as db:
            db.register_collection_two(self.UID, "ruby", 400)
            db.submit_collection_receipt(2, self.UID, "proof")
            db.review_collection_receipt(
                2, self.UID, True, hashlib.sha256(b"proof").hexdigest()[:16],
            )
            db.set_active_profile_slot(self.UID, "2")
            self.assertEqual(db.get_effective_user_id(self.UID), -self.UID)
        with (patch.object(handlers, "get_plus_points_chat_id", return_value=None),
              patch.object(handlers, "get_welcome_chat_id", return_value=None)):
            secondary_text, _ = handlers.build_profile_view(self.UID)
        self.assertIn("Второй профиль", secondary_text)
        self.assertIn(r"SECOND\_NICK", secondary_text)
        self.assertIn("СБОР №2", secondary_text)
        self.assertIn("не участвует", secondary_text)
        self.assertNotIn("400 алмазов", secondary_text)
        with Database() as db:
            db.set_active_profile_slot(self.UID, "1")
        with (patch.object(handlers, "get_plus_points_chat_id", return_value=None),
              patch.object(handlers, "get_welcome_chat_id", return_value=None)):
            primary_text, _ = handlers.build_profile_view(self.UID)
        self.assertIn("Основной профиль", primary_text)
        self.assertIn(r"FIRST\_NICK", primary_text)
        self.assertIn("Подтверждено: 400 алмазов", primary_text)

    def test_guest_from_second_profile_spends_shared_real_telegram_wallet(self):
        with Database() as db:
            db.db.add(PlusPoint(
                chat_id=self.CHAT, giver_id=777, receiver_id=self.UID,
                amount=12000, reason="admin_grant",
            ))
            db.db.commit()
            paid = db.redeem_collection_two_e_guest(-self.UID, 8000)
            self.assertEqual(paid, {"charged": 8000, "balance": 4000})
            entry = db.get_collection_entry(2, -self.UID)
            self.assertEqual(entry.role, "guest")
            self.assertEqual(entry.receipt_status, "redeemed_e")
            self.assertEqual(db.get_user_plus_total(self.CHAT, self.UID), 4000)
            self.assertEqual(db.get_user_plus_total(self.CHAT, -self.UID), 0)
            points = db.db.query(PlusPoint).filter_by(
                chat_id=self.CHAT, reason="redeem_guest2",
            ).all()
            self.assertEqual([(row.receiver_id, row.amount) for row in points],
                             [(self.UID, -8000)])

    def test_no_fake_negative_id_and_no_second_profile_deletion_after_entry(self):
        with Database() as db:
            with self.assertRaisesRegex(ValueError, "профиль"):
                db.register_collection_two(-1234567890, "ruby", 200)
            db.register_collection_two(-self.UID, "ruby", 200)
            with self.assertRaisesRegex(ValueError, "участвует"):
                db.delete_second_profile(self.UID)
            self.assertIsNotNone(db.get_second_profile(self.UID))
            self.assertIsNotNone(db.get_collection_entry(2, -self.UID))

    def test_superadmin_reassign_preserves_approved_400_diamonds_and_topups(self):
        """Repair a legacy incorrect main-profile signup without new purchase."""
        with Database() as db:
            main = db.register_collection_two(self.UID, "ruby", 400)
            db.submit_collection_receipt(2, self.UID, "original-400-proof")
            token = hashlib.sha256(b"original-400-proof").hexdigest()[:16]
            db.review_collection_receipt(2, self.UID, True, token)
            topup = db.create_collection_two_topup(
                self.UID, 100, "misattributed-second-profile-topup",
            )
            # Unsubmitted offers must be expired before correcting ownership.
            topup.status = "expired"
            db.db.commit()
            main_id, topup_id = main.id, topup.id
            approved_at = db.get_collection_entry(2, self.UID).approved_at

            moved = db.transfer_approved_collection_two_to_second_profile(
                self.UID, main_id,
            )
            self.assertEqual(moved["entry_id"], main_id)
            self.assertEqual(moved["diamonds"], 400)
            self.assertEqual(moved["moved_topups"], 1)
            self.assertIsNone(db.get_collection_entry(2, self.UID))
            repaired = db.get_collection_entry(2, -self.UID)
            self.assertEqual(repaired.id, main_id)
            self.assertEqual(repaired.receipt_status, "approved")
            self.assertEqual(repaired.approved_at, approved_at)
            self.assertEqual(repaired.receipt_file_id, "original-400-proof")
            self.assertEqual(repaired.game_nickname, "SECOND_NICK")
            self.assertEqual(repaired.game_tag, "S456")
            self.assertEqual(repaired.ruby_amount, 400)
            self.assertEqual(repaired.total_price, 0)
            self.assertEqual(db.get_collection_two_capacity()["ruby"]["occupied"], 1)
            self.assertEqual(
                [offer.id for offer in db.get_collection_two_topups(user_id=-self.UID)],
                [topup_id],
            )
            self.assertEqual(db.get_collection_two_topups(user_id=self.UID), [])
            archived = [
                item for item in db.get_collection_two_archive()
                if item.outcome == "corrected_to_second_profile"
            ]
            self.assertEqual(len(archived), 1)
            self.assertEqual(archived[0].user_id, self.UID)
            self.assertEqual(archived[0].ruby_amount, 400)
            with self.assertRaisesRegex(ValueError, "изменена"):
                db.transfer_approved_collection_two_to_second_profile(self.UID, main_id)
            self.assertEqual(db.get_collection_entry(2, -self.UID).ruby_amount, 400)

    def test_reassign_blocks_unapproved_and_existing_second_profile_request(self):
        with Database() as db:
            main = db.register_collection_two(self.UID, "ruby", 400)
            with self.assertRaisesRegex(ValueError, "подтверждённой"):
                db.transfer_approved_collection_two_to_second_profile(
                    self.UID, main.id,
                )
            db.submit_collection_receipt(2, self.UID, "not-yet-approved")
            with self.assertRaisesRegex(ValueError, "подтверждённой"):
                db.transfer_approved_collection_two_to_second_profile(
                    self.UID, main.id,
                )
            db.review_collection_receipt(
                2, self.UID, True,
                hashlib.sha256(b"not-yet-approved").hexdigest()[:16],
            )
            db.register_collection_two(-self.UID, "ruby", 200)
            with self.assertRaisesRegex(ValueError, "уже есть заявка"):
                db.transfer_approved_collection_two_to_second_profile(
                    self.UID, main.id,
                )
            self.assertEqual(db.get_collection_entry(2, self.UID).ruby_amount, 400)
            self.assertEqual(db.get_collection_entry(2, -self.UID).ruby_amount, 200)
            self.assertFalse(any(
                item.outcome == "corrected_to_second_profile"
                for item in db.get_collection_two_archive()
            ))

    def test_receipt_caption_shows_real_chat_and_selected_game_profile(self):
        caption = handlers.format_collection_two_receipt_caption(
            user_id=-self.UID, role="ruby", tickets=0, ruby_amount=400,
            total_price=0, game_nickname="SECOND_NICK", game_tag="S456",
        )
        self.assertIn("Telegram ID: 521285508", caption)
        self.assertIn("Игровой профиль: второй", caption)
        self.assertIn("SECOND_NICK", caption)
        self.assertNotIn("Telegram ID: -", caption)

    def test_secondary_role_quantity_and_receipt_never_touch_main_profile(self):
        class FakeState:
            def __init__(self):
                self.data = {"collection_two_profile_id": -self_uid}
                self.current = None

            async def get_data(self):
                return dict(self.data)

            async def update_data(self, **kwargs):
                self.data.update(kwargs)

            async def clear(self):
                self.data.clear()

            async def set_state(self, value):
                self.current = value

        self_uid = self.UID

        async def run():
            with Database() as db:
                db.set_active_profile_slot(self.UID, "2")
            state = FakeState()
            user = SimpleNamespace(
                id=self.UID, full_name="Telegram owner", username="owner",
            )
            bot = SimpleNamespace()
            message = SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                from_user=user, bot=bot, answer=AsyncMock(),
                text="400", photo=None, document=None,
            )
            callback = SimpleNamespace(
                data="scm2_role:ruby", from_user=user, message=message,
                bot=bot, answer=AsyncMock(),
            )
            with (patch.object(handlers, "check_subscription",
                               new_callable=AsyncMock, return_value=(True, "")),
                  patch.object(handlers, "update_collection_two_slots_message",
                               new_callable=AsyncMock, return_value=True),
                  patch.object(handlers, "deliver_collection_two_receipt_to_admins",
                               new_callable=AsyncMock, return_value=1) as deliver,
                  patch.object(handlers, "main_keyboard_for",
                               new_callable=AsyncMock, return_value=None)):
                await handlers.collection_two_select_role(callback, state)
                self.assertEqual(state.data["collection_two_profile_id"], -self.UID)
                self.assertEqual(state.data["collection_two_role"], "ruby")
                await handlers.collection_two_quantity_message(message, state)
                with Database() as db:
                    secondary = db.get_collection_entry(2, -self.UID)
                    self.assertIsNotNone(secondary)
                    self.assertEqual(secondary.game_nickname, "SECOND_NICK")
                    self.assertIsNone(db.get_collection_entry(2, self.UID))
                self.assertEqual(state.data["collection_two_profile_id"], -self.UID)
                message.photo = [SimpleNamespace(file_id="secondary-proof")]
                await handlers.collection_two_receipt_save(message, state)
                self.assertEqual(deliver.await_args.kwargs["user_id"], -self.UID)
            with Database() as db:
                self.assertEqual(
                    db.get_collection_entry(2, -self.UID).receipt_status, "pending",
                )
                self.assertIsNone(db.get_collection_entry(2, self.UID))
                self.assertEqual(db.get_participant(self.UID).role,
                                 ParticipantRole.PENDING)

        asyncio.run(run())

    def test_fsm_identity_pin_cannot_switch_or_impersonate_other_owner(self):
        async def check():
            saved = {"collection_two_profile_id": -self.UID}
            state = SimpleNamespace(get_data=AsyncMock(return_value=saved))
            with Database() as db:
                db.set_active_profile_slot(self.UID, "1")
            result = await handlers.collection_two_player_id(state, self.UID)
            self.assertEqual(result, -self.UID)
            state.get_data.return_value = {"collection_two_profile_id": -99999999}
            with self.assertRaisesRegex(ValueError, "устарел"):
                await handlers.collection_two_player_id(state, self.UID)
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
