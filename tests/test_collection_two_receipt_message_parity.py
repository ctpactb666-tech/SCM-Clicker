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


if __name__ == "__main__":
    unittest.main()
