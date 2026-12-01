"""Validate identical user journey wording for receipts in slot one and slot two."""
import asyncio
import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


class CollectionTwoReceiptMessageParity(unittest.TestCase):
    def test_after_approval_dealer_message_matches_first_collection_structure(self):
        text = handlers.format_collection_two_receipt_user_result(
            approved=True, role="donat", tickets=5, ruby_amount=9,
            total_price=750, start_time="21:00",
        )
        for required in (
            "🎉 Ваш чек подтверждён администратором!",
            "Сбор №2", "Роль:", "Дилер", "5 билетов",
            "750 ₽", "21:00", "Ждём вас на SCM Party",
            "УЧАСТВОВАТЬ",
        ):
            self.assertIn(required, text)
        self.assertNotIn("алмазов", text)
        self.assertNotIn("/profile", text)

    def test_approved_sponsor_never_receives_ruble_price_or_tickets(self):
        text = handlers.format_collection_two_receipt_user_result(
            approved=True, role="ruby", ruby_amount=350,
            tickets=12, total_price=900, start_time="14:00",
        )
        self.assertIn("Спонсор", text)
        self.assertIn("350 алмазов", text)
        self.assertIn("14:00", text)
        self.assertNotIn("900", text)
        self.assertNotIn("билетов", text)
        self.assertNotIn("рубинов", text)
        self.assertNotIn("₽", text)

    def test_rejected_receipt_uses_same_retry_path_and_correct_reason(self):
        dealer = handlers.format_collection_two_receipt_user_result(
            approved=False, role="donat", tickets=3, total_price=300,
        )
        sponsor = handlers.format_collection_two_receipt_user_result(
            approved=False, role="ruby", ruby_amount=7,
        )
        for text in (dealer, sponsor):
            self.assertIn("❌ Ваш чек отклонён администратором", text)
            self.assertIn("УЧАСТВОВАТЬ", text)
            self.assertIn("Сбор №2", text)
            self.assertIn("отправьте новый чек", text)
        self.assertIn("сумма оплаты", dealer)
        self.assertIn("количество алмазов", sponsor)
        self.assertNotIn("сумма оплаты", sponsor)

    def test_actual_review_handler_messages_are_based_on_slot_two(self):
        async def run(approve):
            callback = SimpleNamespace(
                data=f"scm2_receipt:{'yes' if approve else 'no'}:123:"
                     + hashlib.sha256(b"proof").hexdigest()[:16],
                from_user=SimpleNamespace(id=999),
                message=SimpleNamespace(
                    chat=SimpleNamespace(type="private"),
                    edit_reply_markup=AsyncMock(), answer=AsyncMock(),
                ),
                bot=SimpleNamespace(send_message=AsyncMock()),
                answer=AsyncMock(),
            )
            entry = SimpleNamespace(
                role="ruby", tickets=0, ruby_amount=350, total_price=0,
            )
            db = MagicMock()
            db.review_collection_receipt.return_value = entry
            db.get_collection_two_time.return_value = "21:00"
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (
                patch.object(handlers, "is_admin", return_value=True),
                patch.object(handlers, "Database", return_value=cm),
                patch.object(handlers, "maybe_trigger_collection_two_randomizer",
                             new_callable=AsyncMock),
            ):
                await handlers.collection_two_review_receipt(callback)
            text = callback.bot.send_message.await_args.args[1]
            self.assertIn("Сбор №2", text)
            self.assertIn("350 алмазов", text)
            self.assertNotIn("билетов", text)
            self.assertIsNone(callback.bot.send_message.await_args.kwargs["parse_mode"])
            if approve:
                self.assertIn("подтверждён", text)
            else:
                self.assertIn("отклонён", text)
                markup = callback.bot.send_message.await_args.kwargs["reply_markup"]
                self.assertEqual(
                    markup.inline_keyboard[0][0].callback_data, "scm2_send_receipt"
                )
        asyncio.run(run(True))
        asyncio.run(run(False))


class CollectionTwoReceiptStaleButtonTests(unittest.TestCase):
    def test_duplicate_approval_cleans_all_admin_copies_without_second_notice(self):
        async def run(role, review):
            token = hashlib.sha256(b"proof").hexdigest()[:16]
            callback = SimpleNamespace(
                data=f"scm2_receipt:yes:123:{token}",
                from_user=SimpleNamespace(id=9),
                message=SimpleNamespace(
                    chat=SimpleNamespace(type="private", id=9), caption="Receipt",
                    edit_caption=AsyncMock(), edit_reply_markup=AsyncMock(),
                    answer=AsyncMock(),
                ),
                bot=SimpleNamespace(
                    edit_message_caption=AsyncMock(),
                    edit_message_reply_markup=AsyncMock(),
                    send_message=AsyncMock(),
                ),
                answer=AsyncMock(),
            )
            db = MagicMock()
            db.review_collection_receipt.side_effect = ValueError(
                "Нет чека, ожидающего проверки")
            db.get_collection_entry.return_value = SimpleNamespace(
                role=role, user_id=123, tickets=0,
                ruby_amount=400, total_price=0,
                receipt_file_id="proof", receipt_status="approved",
                game_nickname="Nick", game_tag="Tag", display_name="Name",
            )
            db.get_setting.return_value = "[[9,100],[10,200]]"
            db.get_collection_two_receipt_review.return_value = review
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (patch.object(handlers, "Database", return_value=cm),
                  patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "is_super_admin", side_effect=lambda uid: uid == 9),
                  patch.object(handlers, "maybe_trigger_collection_two_randomizer",
                               new_callable=AsyncMock) as randomizer,
                  patch.object(handlers, "update_collection_two_slots_message",
                               new_callable=AsyncMock) as board):
                await handlers.collection_two_review_receipt(callback)
            self.assertIn("уже подтверждён", callback.answer.await_args.args[0])
            self.assertEqual(callback.bot.edit_message_caption.await_count, 2)
            for call in callback.bot.edit_message_caption.await_args_list:
                markup = call.kwargs["reply_markup"]
                if review and call.kwargs["chat_id"] == 9:
                    self.assertEqual(markup.inline_keyboard[0][0].callback_data, "receipt_warning:71")
                    self.assertIn("42", call.kwargs["caption"])
                else:
                    self.assertIsNone(markup)
            self.assertIn("ПОДТВЕРЖДЕНО",
                          callback.bot.edit_message_caption.await_args.kwargs["caption"])
            callback.message.edit_caption.assert_awaited_once()
            callback.bot.send_message.assert_not_awaited()
            callback.message.answer.assert_not_awaited()
            randomizer.assert_not_awaited()
            board.assert_not_awaited()
            db.review_collection_receipt.assert_called_once()
        asyncio.run(run("ruby", None))
        asyncio.run(run("donat", {"actor": 42, "approval_id": 71}))

    def test_newer_pending_receipt_is_never_decided_by_old_button(self):
        async def run():
            token = hashlib.sha256(b"old-photo").hexdigest()[:16]
            callback = SimpleNamespace(
                data=f"scm2_receipt:yes:123:{token}",
                from_user=SimpleNamespace(id=9),
                message=SimpleNamespace(
                    chat=SimpleNamespace(type="private"),
                    edit_reply_markup=AsyncMock(),
                ),
                bot=SimpleNamespace(
                    edit_message_caption=AsyncMock(), send_message=AsyncMock()),
                answer=AsyncMock(),
            )
            db = MagicMock()
            db.review_collection_receipt.side_effect = ValueError(
                "Нет чека, ожидающего проверки")
            db.get_collection_entry.return_value = SimpleNamespace(
                receipt_file_id="new-photo", receipt_status="pending")
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (patch.object(handlers, "Database", return_value=cm),
                  patch.object(handlers, "is_admin", return_value=True)):
                await handlers.collection_two_review_receipt(callback)
            self.assertIn("устарела", callback.answer.await_args.args[0])
            callback.message.edit_reply_markup.assert_awaited_once_with(
                reply_markup=None)
            callback.bot.edit_message_caption.assert_not_awaited()
            callback.bot.send_message.assert_not_awaited()
        asyncio.run(run())

    def test_success_marks_all_copies_and_notifies_user_once(self):
        async def run():
            token = hashlib.sha256(b"proof").hexdigest()[:16]
            callback = SimpleNamespace(
                data=f"scm2_receipt:yes:123:{token}",
                from_user=SimpleNamespace(
                    id=9, full_name="Admin", username="admin"),
                message=SimpleNamespace(
                    chat=SimpleNamespace(type="private"), caption="Receipt",
                    edit_caption=AsyncMock(), edit_reply_markup=AsyncMock(),
                    answer=AsyncMock(),
                ),
                bot=SimpleNamespace(
                    edit_message_caption=AsyncMock(),
                    edit_message_reply_markup=AsyncMock(),
                    send_message=AsyncMock(),
                ),
                answer=AsyncMock(),
            )
            db = MagicMock()
            db.review_collection_receipt.return_value = SimpleNamespace(
                role="ruby", tickets=0, ruby_amount=400, total_price=0,
                receipt_file_id="proof", game_nickname="Nick",
                game_tag="Tag", display_name="Name")
            db.get_setting.return_value = "[[9,100],[10,200]]"
            db.get_collection_two_time.return_value = "21:00"
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (patch.object(handlers, "Database", return_value=cm),
                  patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "maybe_trigger_collection_two_randomizer",
                               new_callable=AsyncMock),
                  patch.object(handlers, "update_collection_two_slots_message",
                               new_callable=AsyncMock)):
                await handlers.collection_two_review_receipt(callback)
            self.assertEqual(callback.bot.edit_message_caption.await_count, 2)
            self.assertEqual(callback.bot.send_message.await_count, 1)
            self.assertIn("400 алмазов",
                          callback.bot.send_message.await_args.args[1])
            self.assertIn("подтверждён",
                          callback.bot.send_message.await_args.args[1])
        asyncio.run(run())

    def test_delivery_remembers_message_ids_for_each_admin(self):
        async def run():
            bot = SimpleNamespace(send_photo=AsyncMock(
                side_effect=[SimpleNamespace(message_id=11),
                             SimpleNamespace(message_id=22)]),
                send_document=AsyncMock())
            with (patch.object(handlers, "get_all_admin_ids",
                               return_value=[9, 10]),
                  patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "remember_collection_two_receipt_copies")
                               as remember):
                count = await handlers.deliver_collection_two_receipt_to_admins(
                    bot, user_id=123, role="ruby", tickets=0,
                    ruby_amount=400, total_price=0, file_id="proof",
                    is_document=False)
            self.assertEqual(count, 2)
            remember.assert_called_once()
            self.assertEqual(sorted(remember.call_args.args[2]),
                             [(9, 11), (10, 22)])
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
