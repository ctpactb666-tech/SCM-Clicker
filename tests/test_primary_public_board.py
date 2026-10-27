"""Regression: publicly occupied places include undecided checks without claiming those were all delivered."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers
from models import ParticipantRole


class PrimaryPublicBoardTests(unittest.TestCase):
    def test_two_unreviewed_sponsors_count_as_occupied_not_two_delivered_checks(self):
        confirmed = [
            SimpleNamespace(role=ParticipantRole.RUBY, pending_role=None,
                            receipt_status="approved", ruby_amount=200)
            for _ in range(12)
        ]
        unreviewed = [
            SimpleNamespace(role=ParticipantRole.PENDING,
                            pending_role=ParticipantRole.RUBY,
                            receipt_status="pending",
                            receipt_file_id=None, pending_tickets=0)
            for _ in range(2)
        ]
        database = MagicMock()
        database.get_setting.side_effect = (
            lambda key, default="": "1" if key == "collection_open" else default
        )
        database.get_all_participants.return_value = confirmed + unreviewed
        cm = MagicMock()
        cm.__enter__.return_value = database
        bot = SimpleNamespace(send_message=AsyncMock(
            return_value=SimpleNamespace(message_id=900)),
            delete_message=AsyncMock())
        with (patch.object(handlers, "Database", return_value=cm),
              patch.object(handlers, "get_welcome_chat_id", return_value=-100123456),
              patch.object(handlers, "get_welcome_topic_id", return_value=100),
              patch.object(handlers, "get_max_donat", return_value=0),
              patch.object(handlers, "get_max_ruby", return_value=22),
              patch.object(handlers, "get_max_tickets", return_value=0),
              patch.object(handlers, "refresh_scm_main_announcement", new_callable=AsyncMock)):
            self.assertTrue(asyncio.run(handlers.update_party_slots_message(bot)))
        body = bot.send_message.await_args.args[1]
        self.assertIn("Спонсоры:* 14/22 (осталось 8)", body)
        self.assertNotIn("на проверке 2", body)

    def test_admin_list_exposes_missing_file_and_owner(self):
        p = SimpleNamespace(
            user_id=-123456789, name="Player", game_nickname="Клубника",
            game_tag="tag42", role=ParticipantRole.PENDING,
            pending_role=ParticipantRole.RUBY, receipt_status="pending",
            pending_ruby_amount=300, receipt_file_id=None)
        body = handlers.format_admin_pending_seat_claims([p], [])
        self.assertIn("Клубника", body)
        self.assertIn("tag42", body)
        self.assertIn("дополнительный", body)
        self.assertIn("Файл чека отсутствует", body)
        self.assertIn("СБОР №1", body)
        self.assertIn("СБОР №2", body)


if __name__ == "__main__":
    unittest.main()
