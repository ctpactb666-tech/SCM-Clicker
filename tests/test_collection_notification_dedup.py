"""One announcement per real chat when SCM secondary profiles exist."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


class NotificationDedupTests(unittest.TestCase):
    def test_same_chat_has_one_notification(self):
        db = MagicMock()
        db.get_participants_by_role.return_value = [
            SimpleNamespace(user_id=120000000),
            SimpleNamespace(user_id=-120000000),
            SimpleNamespace(user_id=130000000),
        ]
        cm = MagicMock()
        cm.__enter__.return_value = db
        with patch.object(handlers, "Database", return_value=cm):
            with patch.object(handlers, "send_freeform_text_safe",
                              new_callable=AsyncMock, return_value=True) as send:
                sent = asyncio.run(handlers.notify_pending_users_collection_started(
                    SimpleNamespace(), "Сбор открыт", deep_link="yes", collection_slot=2))
        self.assertEqual(sent, 2)
        self.assertEqual([c.args[1] for c in send.await_args_list],
                         [120000000, 130000000])


if __name__ == "__main__":
    unittest.main()
