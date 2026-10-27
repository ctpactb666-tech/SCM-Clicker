"""Four-hour nickname topic help, clean deletion prompts and command cleanup."""
import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import F
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from database import Database
from models import Base, ParticipantRole
from handlers import (
    _nickname_delete_group_payload, group_nickname_delete_confirmation,
    group_nickname_delete_request, publish_nickname_commands_if_due,
    cmd_delete_me, cancel_self_delete, confirm_self_delete,
)

USER = 912455771
OTHER = 912455772
CHAT = -1008765432221
TOPIC = 51


class NicknameTopicDeletionTests(unittest.TestCase):
    def setUp(self):
        # Deletion commands and scheduled-help tests must NEVER operate on
        # the configured production participant/registry database.
        temp = tempfile.TemporaryDirectory(prefix="scm-nickname-")
        self.addCleanup(temp.cleanup)
        engine = create_engine("sqlite:///" + os.path.join(temp.name, "test.sqlite3"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        sessions = patch("database.SessionLocal", sessionmaker(bind=engine))
        sessions.start()
        self.addCleanup(sessions.stop)
        with Database() as db:
            db.delete_user_registration(USER)
            db.clear_nickname_delete_prompt(USER)
            db.set_setting("nickname_commands_help_publication", "")
            db.add_participant({
                "user_id": USER, "name": "Test User", "username": "test_user",
                "game_nickname": "Kriss", "game_tag": "Game888",
                "role": ParticipantRole.PENDING,
            })
            db.save_nickname_tag(USER, "Test User", "Kriss", "Game888", message_id=9191)
            db.remember_nickname_topic_message(USER, CHAT, 9191)
            db.remember_nickname_topic_message(USER, CHAT, 9192)

    def tearDown(self):
        with Database() as db:
            db.delete_user_registration(USER)
            db.clear_nickname_delete_prompt(USER)
            db.set_setting("nickname_commands_help_publication", "")

    def _callback(self, action, user_id=USER, message_id=2002):
        bot = SimpleNamespace(delete_message=AsyncMock())
        msg = SimpleNamespace(chat=SimpleNamespace(id=CHAT), message_id=message_id)
        cb = SimpleNamespace(
            data=f"nickname_delete_{action}_{USER}",
            from_user=SimpleNamespace(id=user_id),
            message=msg, answer=AsyncMock(), bot=bot,
        )
        return cb

    def _record_prompt(self, message_id=2002):
        with Database() as db:
            db.save_nickname_delete_prompt(USER, CHAT, TOPIC, 2001, message_id)

    def test_user_only_can_confirm(self):
        self._record_prompt()
        callback = self._callback("yes", user_id=OTHER)
        asyncio.run(group_nickname_delete_confirmation(callback))
        with Database() as db:
            self.assertIsNotNone(db.get_participant(USER))
            self.assertIsNotNone(db.get_nickname_delete_prompt(USER))
        callback.bot.delete_message.assert_not_awaited()

    def test_cancel_cleans_dialog_but_keeps_nickname_and_other_commands(self):
        self._record_prompt()
        callback = self._callback("no")
        asyncio.run(group_nickname_delete_confirmation(callback))
        removed = [call.args for call in callback.bot.delete_message.await_args_list]
        self.assertCountEqual(removed, [(CHAT, 2001), (CHAT, 2002)])
        with Database() as db:
            self.assertIsNotNone(db.get_nickname_tag(USER))
            self.assertIsNotNone(db.get_participant(USER))
            self.assertIsNone(db.get_nickname_delete_prompt(USER))

    def test_confirm_removes_registration_and_all_known_commands(self):
        self._record_prompt()
        callback = self._callback("yes")
        with patch("handlers.update_party_slots_message", new_callable=AsyncMock):
            asyncio.run(group_nickname_delete_confirmation(callback))
        removed = [call.args for call in callback.bot.delete_message.await_args_list]
        self.assertCountEqual(removed, [
            (CHAT, 9191), (CHAT, 9192), (CHAT, 2001), (CHAT, 2002)
        ])
        with Database() as db:
            self.assertIsNone(db.get_participant(USER))
            self.assertIsNone(db.get_nickname_tag(USER))
            self.assertIsNone(db.get_nickname_delete_prompt(USER))
            self.assertEqual(db.get_nickname_topic_messages(USER, CHAT), [])

    def test_expired_or_stale_confirmation_cannot_delete_account(self):
        self._record_prompt(message_id=3000)
        callback = self._callback("yes", message_id=2002)
        asyncio.run(group_nickname_delete_confirmation(callback))
        with Database() as db:
            self.assertIsNotNone(db.get_nickname_tag(USER))
        callback.bot.delete_message.assert_not_awaited()

    def test_delete_command_regex_and_owner_payload(self):
        self.assertEqual(_nickname_delete_group_payload(f"nickname_delete_yes_{USER}"), ("yes", USER))
        self.assertEqual(_nickname_delete_group_payload(f"nickname_delete_no_{USER}"), ("no", USER))
        self.assertIsNone(_nickname_delete_group_payload(f"nickname_delete_yes_bad{USER}"))
        pattern = F.text.regexp(r"(?i)^\s*-\s*ник\s*$")
        self.assertTrue(pattern.resolve(SimpleNamespace(text="-ник")))
        self.assertTrue(pattern.resolve(SimpleNamespace(text="- ник")))
        self.assertFalse(pattern.resolve(SimpleNamespace(text="Обсуждаем -ник сегодня")))

    def test_group_request_uses_same_confirmation_and_persists_ids(self):
        bot = SimpleNamespace(delete_message=AsyncMock())
        reply = SimpleNamespace(message_id=2002)
        message = SimpleNamespace(
            bot=bot, chat=SimpleNamespace(id=CHAT, type="supergroup"),
            message_thread_id=TOPIC, message_id=2001,
            from_user=SimpleNamespace(id=USER),
            text="/delete_me", reply=AsyncMock(return_value=reply),
        )
        with patch("handlers.get_nickname_chat_id", return_value=CHAT), \
             patch("handlers.get_nickname_topic_id", return_value=TOPIC), \
             patch("handlers.check_rate_limit", return_value=True):
            asyncio.run(group_nickname_delete_request(message))
        self.assertEqual(message.reply.await_count, 1)
        markup = message.reply.await_args.kwargs["reply_markup"]
        self.assertEqual(
            {button.callback_data for row in markup.inline_keyboard for button in row},
            {f"nickname_delete_yes_{USER}", f"nickname_delete_no_{USER}"}
        )
        with Database() as db:
            prompt = db.get_nickname_delete_prompt(USER)
            self.assertEqual(prompt.command_message_id, 2001)
            self.assertEqual(prompt.prompt_message_id, 2002)

    def test_public_help_shows_only_nickname_topic_commands(self):
        from handlers import NICKNAME_COMMANDS_HELP
        for required in ("+ник", "*ник", "-ник", "/delete_me", "Укажите реальные"):
            self.assertIn(required, NICKNAME_COMMANDS_HELP)
        for forbidden in (
            "/start", "/profile", "/nickname", "/tag", "/list", "/stats",
            "/info", "/payment", "/guests", "/help", "/support",
            "/admin", "/scm2", "В личном чате с ботом",
            "Только для администраторов",
            "Для команд в теме бот должен иметь права удаления сообщений",
            "права удаления сообщений",
        ):
            self.assertNotIn(forbidden, NICKNAME_COMMANDS_HELP)
        self.assertTrue(
            NICKNAME_COMMANDS_HELP.strip().endswith(
                "ℹ️ Укажите реальные игровой ник и тег."
            )
        )

    def test_old_help_is_replaced_immediately_without_waiting_four_hours(self):
        import json
        from handlers import NICKNAME_COMMANDS_HELP, NICKNAME_COMMANDS_HELP_VERSION
        bot = SimpleNamespace(
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=2020)),
            delete_message=AsyncMock(),
        )
        now = datetime(2026, 10, 26, 7, 14, tzinfo=timezone.utc)
        with Database() as db:
            db.set_setting("nickname_commands_help_publication", json.dumps({
                "chat_id": CHAT, "topic_id": TOPIC, "message_id": 1010,
                "timestamp": (now - timedelta(minutes=1)).isoformat(),
            }))
        with patch("handlers.get_nickname_chat_id", return_value=CHAT), \
             patch("handlers.get_nickname_topic_id", return_value=TOPIC):
            self.assertTrue(asyncio.run(publish_nickname_commands_if_due(bot, now)))
            self.assertFalse(asyncio.run(
                publish_nickname_commands_if_due(bot, now + timedelta(minutes=1))
            ))
        self.assertEqual(bot.send_message.await_count, 1)
        self.assertEqual(bot.send_message.await_args.kwargs["text"], NICKNAME_COMMANDS_HELP)
        bot.delete_message.assert_awaited_once_with(CHAT, 1010)
        with Database() as db:
            stored = json.loads(db.get_setting("nickname_commands_help_publication"))
            self.assertEqual(stored["help_version"], NICKNAME_COMMANDS_HELP_VERSION)
            self.assertEqual(stored["message_id"], 2020)

    def test_help_every_four_hours_replaces_only_previous_help(self):
        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=[
                SimpleNamespace(message_id=1001),
                SimpleNamespace(message_id=1002),
            ]),
            delete_message=AsyncMock(),
        )
        now = datetime(2026, 10, 21, 10, 0, tzinfo=timezone.utc)
        with patch("handlers.get_nickname_chat_id", return_value=CHAT), \
             patch("handlers.get_nickname_topic_id", return_value=TOPIC):
            self.assertTrue(asyncio.run(publish_nickname_commands_if_due(bot, now)))
            self.assertFalse(asyncio.run(publish_nickname_commands_if_due(
                bot, now + timedelta(hours=3, minutes=59)
            )))
            self.assertTrue(asyncio.run(publish_nickname_commands_if_due(
                bot, now + timedelta(hours=4)
            )))
        self.assertEqual(bot.send_message.await_count, 2)
        self.assertEqual(bot.send_message.await_args.kwargs["message_thread_id"], TOPIC)
        self.assertEqual(bot.send_message.await_args.kwargs["parse_mode"], "HTML")
        bot.delete_message.assert_awaited_once_with(CHAT, 1001)
        with Database() as db:
            self.assertIsNotNone(db.get_nickname_tag(USER))

    def _private_callback(self, message_id=4101):
        bot = SimpleNamespace(delete_message=AsyncMock())
        msg = SimpleNamespace(
            chat=SimpleNamespace(id=USER, type="private"), message_id=message_id,
            edit_text=AsyncMock(),
        )
        return SimpleNamespace(
            from_user=SimpleNamespace(id=USER),
            message=msg, answer=AsyncMock(), bot=bot,
        )

    def test_private_self_delete_buttons_require_newest_prompt(self):
        # Two deletion requests: the first buttons must never remove the
        # registration once a newer confirmation message replaces them.
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=USER),
            chat=SimpleNamespace(id=USER, type="private"),
            answer=AsyncMock(side_effect=[
                SimpleNamespace(message_id=4101),
                SimpleNamespace(message_id=4102),
            ]),
        )
        asyncio.run(cmd_delete_me(message))
        asyncio.run(cmd_delete_me(message))
        with Database() as db:
            self.assertFalse(db.is_private_delete_prompt_valid(USER, USER, 4101))
            self.assertTrue(db.is_private_delete_prompt_valid(USER, USER, 4102))
        old = self._private_callback(message_id=4101)
        asyncio.run(confirm_self_delete(old, SimpleNamespace(clear=AsyncMock())))
        old.answer.assert_awaited()
        self.assertIn("устарело", old.answer.await_args.args[0])
        with Database() as db:
            self.assertIsNotNone(db.get_participant(USER))
            self.assertTrue(db.is_private_delete_prompt_valid(USER, USER, 4102))

    def test_private_cancel_preserves_profile_and_invalidates_confirmation(self):
        with Database() as db:
            db.save_private_delete_prompt(USER, USER, 4102)
        callback = self._private_callback(message_id=4102)
        asyncio.run(cancel_self_delete(callback))
        callback.message.edit_text.assert_awaited_once()
        with Database() as db:
            self.assertIsNotNone(db.get_nickname_tag(USER))
            self.assertFalse(db.is_private_delete_prompt_valid(USER, USER, 4102))
        replay = self._private_callback(message_id=4102)
        asyncio.run(confirm_self_delete(replay, SimpleNamespace(clear=AsyncMock())))
        with Database() as db:
            self.assertIsNotNone(db.get_participant(USER))
        replay.bot.delete_message.assert_not_awaited()

    def test_private_confirm_removes_registration_and_cannot_be_replayed(self):
        with Database() as db:
            db.save_private_delete_prompt(USER, USER, 4103)
        callback = self._private_callback(message_id=4103)
        with patch("handlers.update_party_slots_message", new_callable=AsyncMock):
            asyncio.run(confirm_self_delete(
                callback, SimpleNamespace(clear=AsyncMock())
            ))
        with Database() as db:
            self.assertIsNone(db.get_participant(USER))
            self.assertFalse(db.is_private_delete_prompt_valid(USER, USER, 4103))
        self.assertEqual(callback.bot.delete_message.await_count, 2)
        # Re-registering must not make the old confirmation button dangerous.
        with Database() as db:
            db.add_participant({
                "user_id": USER, "name": "New User",
                "game_nickname": "NewNickname", "game_tag": "NewTag",
                "role": ParticipantRole.PENDING,
            })
        replay = self._private_callback(message_id=4103)
        asyncio.run(confirm_self_delete(
            replay, SimpleNamespace(clear=AsyncMock())
        ))
        with Database() as db:
            self.assertIsNotNone(db.get_participant(USER))

    def test_private_prompt_expires_after_fifteen_minutes(self):
        from models import PrivateDeletePrompt
        with Database() as db:
            db.save_private_delete_prompt(USER, USER, 4104)
            row = db.db.query(PrivateDeletePrompt).filter_by(user_id=USER).one()
            row.created_at = datetime.now() - timedelta(minutes=16)
            db.db.commit()
            self.assertFalse(db.is_private_delete_prompt_valid(USER, USER, 4104))
            self.assertEqual(db.expire_private_delete_prompts(minutes=15), 1)
        cb = self._private_callback(message_id=4104)
        asyncio.run(confirm_self_delete(cb, SimpleNamespace(clear=AsyncMock())))
        with Database() as db:
            self.assertIsNotNone(db.get_participant(USER))


if __name__ == "__main__":
    unittest.main()
