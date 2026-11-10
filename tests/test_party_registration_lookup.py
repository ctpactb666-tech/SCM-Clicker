"""Public /party and /пати: one sender, two live collections, both game profiles."""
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
from models import Base, ParticipantRole


class PartyRegistrationCommandTests(unittest.TestCase):
    UID = 521285508
    CHAT = -1003786224111

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="scm-party-status-")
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
            db.configure_collection_slot(
                2, status="open", chat_id=self.CHAT, topic_id=666814,
                settings_json=json.dumps({
                    "ticket_price": 100, "ruby_price": 1,
                    "max_donat": 5, "max_ruby": 5, "max_guest": 3,
                    "min_ruby": 200, "min_tickets": 1,
                    "max_tickets": 50,
                }),
            )
            db.add_participant({
                "user_id": self.UID, "name": "Основной",
                "game_nickname": "FIRST", "game_tag": "F123",
                "role": ParticipantRole.PENDING,
            })
            db.create_second_profile(
                self.UID, name="Второй", username="same_person",
                nickname="SECOND", tag="S456",
            )

    def test_all_four_spellings_are_supported_without_false_positives(self):
        for command in ("/party", "/пати", "/PARTY", "/ПАТИ"):
            with self.subTest(command=command):
                self.assertTrue(handlers.is_party_status_command_text(command))
        for other in ("party", "пати", "Пати", "PARTY", "/parties", "party123", "пати сегодня", "/party 123456", "/party@OtherBot"):
            with self.subTest(command=other):
                self.assertFalse(handlers.is_party_status_command_text(other))

    def test_independent_rounds_and_secondary_profile_visible(self):
        with Database() as db:
            db.set_pending_payment(
                self.UID, ParticipantRole.DONAT, 3, 0, 300, "round-one-proof",
            )
            db.register_collection_two(self.UID, "guest")
            db.register_collection_two(-self.UID, "ruby", 400)
        text = handlers.build_party_registration_status(self.UID)
        self.assertIn("СБОР №1", text)
        self.assertIn("СБОР №2", text)
        self.assertIn("Дилер", text)
        self.assertIn("Заявлено билетов: 3", text)
        self.assertIn("Чек на проверке", text)
        self.assertIn("Кандидат в гости", text)
        self.assertIn("Второй профиль", text)
        self.assertIn("Спонсор", text)
        self.assertIn("Алмазов: 400", text)
        self.assertIn("место не закреплено", text)
        with Database() as db:
            db.review_collection_guest(self.UID, True)
        updated = handlers.build_party_registration_status(self.UID)
        self.assertIn("Участие подтверждено", updated)
        self.assertIn("СБОР №1", updated)

    def test_stale_entries_cannot_appear_after_rounds_close(self):
        with Database() as db:
            db.register_collection_two(self.UID, "guest")
            db.review_collection_guest(self.UID, True)
            db.set_setting("collection_open", "0")
            slot = db.get_collection_slot(2)
            slot.status = "closed"
            db.db.commit()
        status = handlers.build_party_registration_status(self.UID)
        self.assertEqual(status.count("действующей записи нет"), 2)
        self.assertNotIn("Кандидат в гости", status)
        self.assertNotIn("Участие подтверждено", status)
        self.assertIn("не записаны ни в один открытый сбор", status)

    def test_response_is_only_for_telegram_sender_and_autodeletes_in_group(self):
        # The command never accepts a user ID argument or reads someone else's
        # registration from a reply; the originating Telegram sender is trusted.
        sent = SimpleNamespace(chat=SimpleNamespace(id=self.CHAT), message_id=999)
        msg = SimpleNamespace(
            chat=SimpleNamespace(id=self.CHAT, type="supergroup"),
            from_user=SimpleNamespace(id=self.UID, is_bot=False),
            sender_chat=None, message_id=123,
            bot=SimpleNamespace(),
            reply=AsyncMock(return_value=sent),
            answer=AsyncMock(),
        )
        with (patch.object(handlers, "check_rate_limit", return_value=True),
              patch.object(handlers, "get_required_chat_id", return_value=self.CHAT),
              patch.object(handlers, "get_welcome_chat_id", return_value=self.CHAT),
              patch.object(handlers, "private_reply", new_callable=AsyncMock, return_value=sent) as reply,
              patch.object(handlers, "cleanup_reply", new_callable=AsyncMock) as deletion):
            asyncio.run(handlers.check_my_party_registration(msg))
        self.assertEqual(deletion.call_count, 2)
        self.assertEqual([call.args[-1] for call in deletion.call_args_list], [30, 5])
        self.assertIs(deletion.call_args_list[0].args[1], sent)
        self.assertIs(deletion.call_args_list[1].args[1], msg)
        reply.assert_awaited_once()
        self.assertIs(reply.await_args.args[0], msg)
        self.assertIn("СБОР №1", reply.await_args.args[1])
        self.assertEqual(reply.await_args.kwargs["parse_mode"], "HTML")
        msg.reply.assert_not_awaited()
        msg.answer.assert_not_awaited()

    def test_unknown_user_cannot_learn_other_users_role(self):
        with Database() as db:
            db.register_collection_two(self.UID, "guest")
            db.review_collection_guest(self.UID, True)
        other = handlers.build_party_registration_status(self.UID + 1)
        self.assertIn("Не участвуете", other)
        self.assertNotIn("Участие подтверждено", other)
        self.assertIn("не записаны ни в один открытый сбор", other)


if __name__ == "__main__":
    unittest.main()

