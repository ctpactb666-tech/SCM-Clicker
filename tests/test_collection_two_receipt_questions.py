"""Collection #2 primary and topup receipt question/answer parity and access safety."""
import asyncio
import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers
from database import Database


def fake_db(db):
    manager = MagicMock()
    manager.__enter__.return_value = db
    return manager


class CollectionTwoReceiptQuestions(unittest.TestCase):
    def test_main_receipts_offer_question_beside_review_actions(self):
        kb = handlers.collection_two_receipt_review_keyboard(1234, "new_photo")
        buttons = [row[0] for row in kb.inline_keyboard]
        self.assertEqual(
            [b.text for b in buttons],
            ["✅ Подтвердить", "❌ Отклонить", "❓ Вопрос"],
        )
        token = hashlib.sha256(b"new_photo").hexdigest()[:16]
        self.assertEqual(buttons[2].callback_data, f"scm2_q:r:1234:{token}")
        self.assertTrue(all(len(b.callback_data.encode()) <= 64 for b in buttons))

    def test_topup_receipts_offer_same_three_actions(self):
        item = SimpleNamespace(id=18, user_id=1234,
                               request_key="secure-key-0001", receipt_file_id="photo")
        kb = handlers.collection_two_topup_review_keyboard(item)
        self.assertEqual([row[0].text for row in kb.inline_keyboard],
                         ["✅ Подтвердить", "❌ Отклонить", "❓ Вопрос"])
        token = Database.collection_two_topup_token(item)
        self.assertEqual(kb.inline_keyboard[-1][0].callback_data,
                         f"scm2_q:t:18:{token}")
        self.assertTrue(all(len(row[0].callback_data.encode()) <= 64
                            for row in kb.inline_keyboard))

    def test_caption_explains_telegram_name_game_name_and_tag_not_second_account(self):
        text = handlers.format_collection_two_receipt_caption(
            user_id=1234, display_name="Диана", game_nickname="Диана",
            game_tag="163812_дубль", role="ruby",
            tickets=0, ruby_amount=200, total_price=0)
        self.assertIn("👤 Telegram: Диана", text)
        self.assertIn("🎮 Игровой ник: Диана", text)
        self.assertIn("🏷 Игровой тег: 163812_дубль", text)
        self.assertIn("Спонсор", text)
        self.assertIn("Алмазы: 200", text)
        self.assertNotIn("рубинов", text.lower())

    def test_stale_or_processed_primary_receipt_question_is_rejected(self):
        file_id = "current-proof"
        token = hashlib.sha256(b"previous-proof").hexdigest()[:16]
        db = MagicMock()
        db.get_collection_entry.return_value = SimpleNamespace(
            user_id=1234, receipt_status="pending", receipt_file_id=file_id)
        with self.assertRaisesRegex(ValueError, "устарела"):
            handlers.get_collection_two_question_recipient(
                db, kind="r", record_id=1234, token=token)
        db.get_collection_entry.return_value.receipt_status = "approved"
        with self.assertRaisesRegex(ValueError, "обработан"):
            handlers.get_collection_two_question_recipient(
                db, kind="r", record_id=1234,
                token=hashlib.sha256(file_id.encode()).hexdigest()[:16])

    def test_stale_topup_and_cross_collection_are_rejected(self):
        item = SimpleNamespace(id=18, user_id=1234,
                               request_key="secure-key-0001",
                               receipt_file_id="proof",
                               status="pending_review")
        db = MagicMock()
        db.get_collection_two_topup.return_value = item
        token = Database.collection_two_topup_token(item)
        self.assertEqual(
            handlers.get_collection_two_question_recipient(
                db, kind="t", record_id=18, token=token),
            1234,
        )
        db.get_collection_two_topup.return_value = None
        with self.assertRaisesRegex(ValueError, "обработан"):
            handlers.get_collection_two_question_recipient(
                db, kind="t", record_id=18, token=token)

    def test_unprivileged_user_cannot_start_question(self):
        async def run():
            state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock(),
                                    set_state=AsyncMock())
            cb = SimpleNamespace(
                data="scm2_q:r:1234:0123456789abcdef",
                from_user=SimpleNamespace(id=9876),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                        answer=AsyncMock()),
                answer=AsyncMock())
            with patch.object(handlers, "is_admin", return_value=False):
                await handlers.collection_two_question_start(cb, state)
            state.set_state.assert_not_awaited()
            cb.message.answer.assert_not_awaited()
            self.assertIn("Доступ", cb.answer.await_args.args[0])
        asyncio.run(run())

    def test_authorized_admin_starts_question_for_correct_receipt(self):
        async def run():
            token = hashlib.sha256(b"pending-photo").hexdigest()[:16]
            state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock(),
                                    set_state=AsyncMock())
            cb = SimpleNamespace(
                data=f"scm2_q:r:1234:{token}",
                from_user=SimpleNamespace(id=42),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                        answer=AsyncMock()),
                answer=AsyncMock())
            db = MagicMock()
            db.get_collection_entry.return_value = SimpleNamespace(
                user_id=1234, receipt_status="pending",
                receipt_file_id="pending-photo")
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "Database", return_value=fake_db(db))):
                await handlers.collection_two_question_start(cb, state)
            self.assertEqual(
                state.update_data.await_args.kwargs["collection_two_question_recipient"],
                1234)
            self.assertIn("Сбор №2", cb.message.answer.await_args.args[0])
            self.assertIn("1234", cb.message.answer.await_args.args[0])
        asyncio.run(run())

    def test_administrator_question_is_sent_as_plain_text_with_reply_button(self):
        async def run():
            state = SimpleNamespace(
                get_data=AsyncMock(return_value={
                    "collection_two_question_kind": "r",
                    "collection_two_question_record": 1234,
                    "collection_two_question_recipient": 1234,
                    "collection_two_question_token": hashlib.sha256(
                        b"pending-photo").hexdigest()[:16],
                }),
                clear=AsyncMock())
            bot = SimpleNamespace(send_message=AsyncMock())
            msg = SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                from_user=SimpleNamespace(id=42),
                text="Чек с _подчёркиванием_? Что куплено?",
                bot=bot, answer=AsyncMock())
            db = MagicMock()
            db.get_collection_entry.return_value = SimpleNamespace(
                user_id=1234, receipt_status="pending",
                receipt_file_id="pending-photo")
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "resolve_chat_id", side_effect=lambda v:v),
                  patch.object(handlers, "Database", return_value=fake_db(db))):
                await handlers.collection_two_question_send(msg, state)
            args, kwargs = bot.send_message.await_args
            self.assertEqual(args[0], 1234)
            self.assertIn("Вопрос администратора", args[1])
            self.assertIn("_подчёркиванием_", args[1])
            self.assertIsNone(kwargs["parse_mode"])
            self.assertEqual(
                kwargs["reply_markup"].inline_keyboard[0][0].callback_data,
                f"scm2_qa:r:42:1234:{hashlib.sha256(b'pending-photo').hexdigest()[:16]}")
            state.clear.assert_awaited()
        asyncio.run(run())

    def test_answer_button_cannot_target_another_users_receipt(self):
        async def run():
            state = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock(),
                                    update_data=AsyncMock())
            cb = SimpleNamespace(
                data=f"scm2_qa:r:42:1234:{hashlib.sha256(b'photo').hexdigest()[:16]}",
                from_user=SimpleNamespace(id=9999),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                        answer=AsyncMock()),
                answer=AsyncMock())
            db = MagicMock()
            db.get_collection_entry.return_value = SimpleNamespace(
                user_id=1234, receipt_status="pending", receipt_file_id="photo")
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "Database", return_value=fake_db(db))):
                await handlers.collection_two_question_answer_start(cb, state)
            state.set_state.assert_not_awaited()
            self.assertIn("другому пользователю", cb.answer.await_args.args[0])
        asyncio.run(run())

    def test_valid_answer_is_sent_to_original_admin_without_approving_receipt(self):
        async def run():
            state = SimpleNamespace(
                get_data=AsyncMock(return_value={
                    "collection_two_reply_kind": "t",
                    "collection_two_reply_record": 18,
                    "collection_two_reply_admin": 42,
                    "collection_two_reply_token": Database.collection_two_topup_token(
                        SimpleNamespace(id=18, request_key="secure-key-0001",
                                        receipt_file_id="check")),
                }), clear=AsyncMock())
            bot = SimpleNamespace(send_message=AsyncMock())
            msg = SimpleNamespace(
                text="Я отправил скрин с алмазами.",
                chat=SimpleNamespace(type="private"),
                from_user=SimpleNamespace(id=1234, full_name="Диана"),
                bot=bot, answer=AsyncMock())
            db = MagicMock()
            db.get_collection_two_topup.return_value = SimpleNamespace(
                id=18, user_id=1234, status="pending_review",
                request_key="secure-key-0001", receipt_file_id="check")
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "resolve_chat_id", side_effect=lambda v:v),
                  patch.object(handlers, "Database", return_value=fake_db(db)) as db_cls):
                db_cls.collection_two_topup_token.side_effect = Database.collection_two_topup_token
                await handlers.collection_two_question_answer_send(msg, state)
            args, kwargs = bot.send_message.await_args
            self.assertEqual(args[0], 42)
            self.assertIn("сбора №2", args[1])
            self.assertIn("Я отправил скрин", args[1])
            self.assertIsNone(kwargs["parse_mode"])
            db.review_collection_two_topup.assert_not_called()
            state.clear.assert_awaited()
        asyncio.run(run())


    def test_old_answer_button_is_rejected_after_primary_receipt_is_replaced(self):
        async def run():
            old_token = hashlib.sha256(b"old-photo").hexdigest()[:16]
            state = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock(),
                                    update_data=AsyncMock())
            cb = SimpleNamespace(
                data=f"scm2_qa:r:42:1234:{old_token}",
                from_user=SimpleNamespace(id=1234),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                        answer=AsyncMock()),
                answer=AsyncMock())
            db = MagicMock()
            db.get_collection_entry.return_value = SimpleNamespace(
                user_id=1234, receipt_status="pending", receipt_file_id="new-photo")
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "Database", return_value=fake_db(db))):
                await handlers.collection_two_question_answer_start(cb, state)
            state.set_state.assert_not_awaited()
            self.assertIn("устарела", cb.answer.await_args.args[0])
        asyncio.run(run())

    def test_reply_in_progress_is_rejected_if_topup_receipt_changed(self):
        async def run():
            old = SimpleNamespace(id=18, user_id=1234,
                                  status="pending_review", request_key="secure-key-0001",
                                  receipt_file_id="old-proof")
            state = SimpleNamespace(get_data=AsyncMock(return_value={
                "collection_two_reply_kind": "t",
                "collection_two_reply_record": 18,
                "collection_two_reply_admin": 42,
                "collection_two_reply_token": Database.collection_two_topup_token(old),
            }), clear=AsyncMock())
            bot = SimpleNamespace(send_message=AsyncMock())
            msg = SimpleNamespace(text="Ответ по старому чеку",
                                  chat=SimpleNamespace(type="private"),
                                  from_user=SimpleNamespace(id=1234),
                                  bot=bot, answer=AsyncMock())
            db = MagicMock()
            db.get_collection_two_topup.return_value = SimpleNamespace(
                id=18, user_id=1234, status="pending_review",
                request_key="secure-key-0001", receipt_file_id="new-proof")
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "Database", return_value=fake_db(db)) as db_cls):
                db_cls.collection_two_topup_token.side_effect = Database.collection_two_topup_token
                await handlers.collection_two_question_answer_send(msg, state)
            bot.send_message.assert_not_awaited()
            state.clear.assert_awaited()
            self.assertIn("устарела", msg.answer.await_args.args[0])
        asyncio.run(run())

    def test_current_answer_button_keeps_receipt_token_in_fsm(self):
        async def run():
            token = hashlib.sha256(b"current-photo").hexdigest()[:16]
            state = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock(),
                                    update_data=AsyncMock())
            cb = SimpleNamespace(
                data=f"scm2_qa:r:42:1234:{token}",
                from_user=SimpleNamespace(id=1234),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                        answer=AsyncMock()),
                answer=AsyncMock())
            db = MagicMock()
            db.get_collection_entry.return_value = SimpleNamespace(
                user_id=1234, receipt_status="pending", receipt_file_id="current-photo")
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "Database", return_value=fake_db(db))):
                await handlers.collection_two_question_answer_start(cb, state)
            self.assertEqual(state.update_data.await_args.kwargs["collection_two_reply_token"],
                             token)
            state.set_state.assert_awaited()
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
