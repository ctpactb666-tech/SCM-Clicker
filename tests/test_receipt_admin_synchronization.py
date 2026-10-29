"""SCM receipt review cards must synchronize among administrators.

All Telegram and DB operations are mocked. No production balance or
participant state is modified by this test module.
"""
import asyncio
import hashlib
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import handlers


class ReceiptAdminSynchronizationTests(unittest.TestCase):
    def test_primary_edit_failure_still_removes_all_admin_keyboards(self):
        bot = SimpleNamespace(
            edit_message_caption=AsyncMock(side_effect=RuntimeError("caption parse failed")),
            edit_message_reply_markup=AsyncMock(),
        )
        asyncio.run(handlers.update_all_admin_receipt_copies(
            bot,
            json.dumps({"101": [10, 11], "102": 12}),
            "Ник_с_подчёркиванием",
            "\n\n✅ *ПОДТВЕРЖДЕНО*",
            clicked=(103, 13),
        ))
        self.assertEqual(bot.edit_message_caption.await_count, 4)
        self.assertEqual(bot.edit_message_reply_markup.await_count, 4)
        edits = bot.edit_message_caption.await_args_list
        self.assertTrue(all(c.kwargs["parse_mode"] is None for c in edits))
        self.assertTrue(all(c.kwargs["reply_markup"] is None for c in edits))
        self.assertEqual(
            {(c.kwargs["chat_id"], c.kwargs["message_id"])
             for c in bot.edit_message_reply_markup.await_args_list},
            {(101, 10), (101, 11), (102, 12), (103, 13)},
        )

    def test_second_collection_topup_copies_persist_across_resends(self):
        topup = SimpleNamespace(
            id=17, request_key="request-17", receipt_file_id="proof-photo",
            status="pending_review",
        )
        token = hashlib.sha256(b"17:request-17:proof-photo").hexdigest()[:16]
        storage = {}

        class FakeDatabase:
            @staticmethod
            def collection_two_topup_token(row):
                return hashlib.sha256(
                    f"{row.id}:{row.request_key}:{row.receipt_file_id or ''}".encode()
                ).hexdigest()[:16]

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get_setting(self, key, default=""):
                return storage.get(key, default)

            def set_setting(self, key, value):
                storage[key] = value

            def get_collection_two_topup(self, topup_id):
                return topup if topup_id == topup.id else None

        with patch.object(handlers, "Database", FakeDatabase):
            first = handlers.remember_collection_two_topup_copies(
                topup.id, token, [(101, 1), (102, 2)])
            second = handlers.remember_collection_two_topup_copies(
                topup.id, token, [(101, 1), (102, 3)])
            self.assertEqual((first, second), ("pending_review", "pending_review"))
            key = handlers.collection_two_topup_copies_key(topup.id, token)
            self.assertEqual(json.loads(storage[key]),
                             [[101, 1], [102, 2], [102, 3]])
            topup.status = "approved"
            self.assertEqual(
                handlers.remember_collection_two_topup_copies(
                    topup.id, token, [(103, 4)]),
                "approved",
            )
            bot = SimpleNamespace(
                edit_message_caption=AsyncMock(),
                edit_message_reply_markup=AsyncMock(),
            )
            asyncio.run(handlers.finish_collection_two_topup_copies(
                bot, topup_id=17, token=token,
                caption="Чек докупки", verdict="approved", actor="Мария",
            ))
        self.assertEqual(bot.edit_message_caption.await_count, 4)
        self.assertTrue(all(
            "ПОДТВЕРЖДЕНО" in c.kwargs["caption"]
            and "Мария" in c.kwargs["caption"]
            and c.kwargs["reply_markup"] is None
            for c in bot.edit_message_caption.await_args_list
        ))

    def test_topup_broadcast_tracks_both_admin_message_ids(self):
        topup = SimpleNamespace(
            id=18, request_key="request-18", receipt_file_id="proof",
            role="ruby", user_id=444, quantity=50, total_price=0,
        )
        entry = SimpleNamespace(
            game_nickname="Игрок", display_name="Игрок", game_tag="tag",
            tickets=0, ruby_amount=200,
        )
        bot = SimpleNamespace(
            send_photo=AsyncMock(side_effect=[
                SimpleNamespace(message_id=100),
                SimpleNamespace(message_id=200),
            ]),
            send_document=AsyncMock(),
        )
        with (
            patch.object(handlers, "get_all_admin_ids", return_value=[111, 222]),
            patch.object(handlers, "is_admin", return_value=True),
            patch.object(handlers, "remember_collection_two_topup_copies",
                         return_value="pending_review") as remember,
        ):
            count = asyncio.run(handlers.deliver_collection_two_topup_receipt(
                bot, topup, entry))
        self.assertEqual(count, 2)
        self.assertEqual(sorted(remember.call_args.args[2]),
                         [(111, 100), (222, 200)])

    def test_second_topup_caption_failure_falls_back_to_removing_buttons(self):
        token = "a" * 16
        bot = SimpleNamespace(
            edit_message_caption=AsyncMock(side_effect=RuntimeError("caption rejected")),
            edit_message_reply_markup=AsyncMock(),
        )
        db = SimpleNamespace(get_setting=lambda key, default: "[[101,1],[102,2]]")
        class FakeDb:
            def __enter__(self):
                return db

            def __exit__(self, *args):
                return False

        with patch.object(handlers, "Database", return_value=FakeDb()):
            asyncio.run(handlers.finish_collection_two_topup_copies(
                bot, topup_id=18, token=token,
                caption="Старый чек", verdict="rejected",
            ))
        self.assertEqual(bot.edit_message_caption.await_count, 2)
        self.assertEqual(bot.edit_message_reply_markup.await_count, 2)


if __name__ == "__main__":
    unittest.main()
