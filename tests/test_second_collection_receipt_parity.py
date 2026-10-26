"""Second collection role-specific receipts and start-notification regressions."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import handlers


class SecondReceiptParity(unittest.TestCase):
    def test_dealer_tickets_rubles_only(self):
        value = handlers.format_collection_two_receipt_caption(
            user_id=12, role="donat", tickets=3, ruby_amount=98,
            total_price=600, game_nickname="Nick_*", game_tag="[Tag]")
        for part in ("Дилер", "билетов: 3", "600 ₽", "Nick_*", "[Tag]", "12"):
            self.assertIn(part, value)
        self.assertNotIn("Алмазы:", value)
        self.assertNotIn("Рубинов", value)

    def test_sponsor_diamonds_only(self):
        value = handlers.format_collection_two_receipt_caption(
            user_id=12, role="ruby", tickets=99, ruby_amount=4,
            total_price=0, game_nickname="Nick", game_tag="TAG")
        for part in ("Спонсор", "Алмазы: 4", "Денежный перевод не требуется"):
            self.assertIn(part, value)
        for part in ("Билетов", "Рубинов", "₽"):
            self.assertNotIn(part, value)

    def test_delivered_media_uses_literal_nickname(self):
        async def run():
            bot = SimpleNamespace(send_photo=AsyncMock(), send_document=AsyncMock())
            with (patch.object(handlers, "get_all_admin_ids", return_value=[42]),
                  patch.object(handlers, "is_admin", return_value=True)):
                count = await handlers.deliver_collection_two_receipt_to_admins(
                    bot, user_id=12, role="donat", tickets=2, ruby_amount=0,
                    total_price=400, file_id="photo", is_document=False,
                    game_nickname="Nick_*", game_tag="[tag]")
            self.assertEqual(count, 1)
            self.assertIsNone(bot.send_photo.await_args.kwargs["parse_mode"])
            self.assertIn("Nick_*", bot.send_photo.await_args.kwargs["caption"])
        asyncio.run(run())

    def test_admin_pending_view_has_correct_sponsor_caption(self):
        async def run():
            entry = SimpleNamespace(user_id=12, role="ruby", tickets=0,
                ruby_amount=4, total_price=0, game_nickname="Nick", game_tag="Tag",
                receipt_status="pending", receipt_file_id="file-id")
            db = MagicMock()
            db.get_collection_entries.return_value = [entry]
            cm = MagicMock()
            cm.__enter__.return_value = db
            message = SimpleNamespace(chat=SimpleNamespace(type="private"),
                answer=AsyncMock(), answer_document=AsyncMock(), answer_photo=AsyncMock())
            cb = SimpleNamespace(from_user=SimpleNamespace(id=42), message=message,
                                 data="collection_two_pending_receipts", answer=AsyncMock())
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "Database", return_value=cm)):
                await handlers.collection_two_pending_receipts(cb)
            info = message.answer_document.await_args.kwargs
            self.assertIn("Алмазы: 4", info["caption"])
            self.assertNotIn("Билетов:", info["caption"])
            self.assertIsNone(info["parse_mode"])
        asyncio.run(run())

    def test_second_notification_button_never_opens_first(self):
        async def run():
            db = MagicMock()
            db.get_participants_by_role.return_value = [SimpleNamespace(user_id=12)]
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (patch.object(handlers, "Database", return_value=cm),
                  patch.object(handlers, "is_synthetic_no_id", return_value=False),
                  patch.object(handlers, "resolve_chat_id", side_effect=lambda v:v),
                  patch.object(handlers, "send_freeform_text_safe", new_callable=AsyncMock, return_value=True) as send,
                  patch.object(handlers.asyncio, "sleep", new_callable=AsyncMock)):
                count = await handlers.notify_pending_users_collection_started(
                    object(), "Сбор №2", deep_link="https://t.me/test",
                    collection_slot=2)
            self.assertEqual(count, 1)
            self.assertEqual(send.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data, "scm_choose:2")
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
