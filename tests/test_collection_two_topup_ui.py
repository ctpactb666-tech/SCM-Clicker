"""Telegram topup interface never touches legacy participant payment handlers."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import handlers


class SecondTopupUiTests(unittest.TestCase):
    def test_offer_start_requires_superadmin(self):
        async def run():
            cb = SimpleNamespace(
                data="topup_two_offer:456",
                from_user=SimpleNamespace(id=5),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                        answer=AsyncMock()),
                answer=AsyncMock(),
            )
            state = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock(), update_data=AsyncMock())
            with patch.object(handlers, "_threshold_slot_allowed", return_value=False):
                await handlers.collection_two_topup_offer(cb, state)
            state.set_state.assert_not_awaited()
            self.assertIn("Доступ", cb.answer.await_args.args[0])
        asyncio.run(run())

    def test_topup_user_cannot_upload_for_another_user(self):
        async def run():
            cb = SimpleNamespace(
                data="scm2_topup_receipt:12",
                from_user=SimpleNamespace(id=4),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                        answer=AsyncMock()),
                answer=AsyncMock(),
            )
            state = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock(), update_data=AsyncMock())
            db = MagicMock()
            db.get_collection_slot.return_value = SimpleNamespace(status="open")
            db.get_collection_two_topup.return_value = SimpleNamespace(
                user_id=77, status="awaiting_receipt")
            cm = MagicMock()
            cm.__enter__.return_value = db
            with patch.object(handlers, "Database", return_value=cm):
                await handlers.collection_two_topup_receipt_start(cb, state)
            state.set_state.assert_not_awaited()
            self.assertIn("недоступна", cb.answer.await_args.args[0])
        asyncio.run(run())

    def test_admin_receipt_token_remains_bound_to_topup(self):
        from types import SimpleNamespace
        a = SimpleNamespace(id=10, request_key="abc", receipt_file_id="file1")
        b = SimpleNamespace(id=10, request_key="abc", receipt_file_id="file2")
        from database import Database
        self.assertNotEqual(Database.collection_two_topup_token(a),
                            Database.collection_two_topup_token(b))

    def test_incoming_receipt_is_not_automatically_approved(self):
        async def run():
            cb = SimpleNamespace(
                data="scm2_topup_review:yes:12:0011223344556677",
                from_user=SimpleNamespace(id=5),
                message=SimpleNamespace(chat=SimpleNamespace(type="private"), answer=AsyncMock()),
                answer=AsyncMock(), bot=SimpleNamespace(send_message=AsyncMock()),
            )
            with patch.object(handlers, "is_admin", return_value=False):
                await handlers.collection_two_topup_review(cb)
            self.assertIn("Доступ", cb.answer.await_args.args[0])
            cb.bot.send_message.assert_not_awaited()
        asyncio.run(run())


    def test_cumulative_ticket_preview_before_and_after_approval(self):
        pending = handlers.format_collection_two_quantity_summary(
            "donat", 4, pending=4, total_price=400,
        )
        self.assertIn("Подтверждено: 4 билетов", pending)
        self.assertIn("на проверке: +4 билетов", pending)
        self.assertIn("будет: 8 билетов", pending)
        self.assertIn("400 ₽", pending)
        approved = handlers.format_collection_two_quantity_summary(
            "donat", 8, pending=0, total_price=800,
        )
        self.assertIn("Подтверждено: 8 билетов", approved)
        self.assertNotIn("на проверке", approved)
        self.assertNotIn("16 билетов", approved)

    def test_diamonds_never_mixed_with_tickets_or_ruble_payments(self):
        value = handlers.format_collection_two_quantity_summary(
            "ruby", 4, pending=4, total_price=700,
        )
        self.assertIn("Подтверждено: 4 алмазов", value)
        self.assertIn("будет: 8 алмазов", value)
        self.assertNotIn("билетов", value)
        self.assertNotIn("₽", value)
        self.assertNotIn("рубинов", value)

    def test_receipt_sent_shows_confirmed_and_pending_not_credited(self):
        async def run():
            msg = SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                text=None, photo=[SimpleNamespace(file_id="receipt-image")],
                document=None, from_user=SimpleNamespace(id=501),
                bot=SimpleNamespace(), answer=AsyncMock(),
            )
            state = SimpleNamespace(
                get_data=AsyncMock(return_value={"topup_two_id": 17}),
                clear=AsyncMock(),
            )
            topup = SimpleNamespace(id=17, role="donat", quantity=4, user_id=501)
            entry = SimpleNamespace(role="donat", tickets=4, ruby_amount=0, total_price=400)
            db = MagicMock()
            db.get_collection_two_topup.return_value = topup
            db.submit_collection_two_topup_receipt.return_value = topup
            db.get_collection_entry.return_value = entry
            db.get_collection_two_topups.return_value = [
                SimpleNamespace(role="donat", quantity=4),
            ]
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (patch.object(handlers, "Database", return_value=cm),
                  patch.object(handlers, "deliver_collection_two_topup_receipt",
                               new_callable=AsyncMock, return_value=1)):
                await handlers.collection_two_topup_receipt_save(msg, state)
            notice = msg.answer.await_args.args[0]
            self.assertIn("Подтверждено: 4 билетов", notice)
            self.assertIn("на проверке: +4 билетов", notice)
            self.assertIn("будет: 8 билетов", notice)
            self.assertIn("только после подтверждения", notice)
            self.assertEqual(entry.tickets, 4)
        asyncio.run(run())

    def test_admin_approval_notifies_new_total_and_rejection_keeps_old(self):
        async def run(approved):
            topup = SimpleNamespace(
                id=17, user_id=501, role="donat", quantity=4,
                total_price=400,
            )
            entry = SimpleNamespace(
                role="donat", tickets=8 if approved else 4,
                ruby_amount=0, total_price=800 if approved else 400,
            )
            db = MagicMock()
            db.review_collection_two_topup.return_value = topup
            db.get_collection_entry.return_value = entry
            db.get_collection_two_topups.return_value = []
            ctx = MagicMock()
            ctx.__enter__.return_value = db
            cb = SimpleNamespace(
                data=f"scm2_topup_review:{'yes' if approved else 'no'}:17:0123456789abcdef",
                from_user=SimpleNamespace(id=900),
                message=SimpleNamespace(
                    chat=SimpleNamespace(type="private"),
                    edit_reply_markup=AsyncMock(), answer=AsyncMock(),
                ),
                bot=SimpleNamespace(send_message=AsyncMock()),
                answer=AsyncMock(),
            )
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "Database", return_value=ctx)):
                await handlers.collection_two_topup_review(cb)
            notice = cb.bot.send_message.await_args.args[1]
            expected = 8 if approved else 4
            self.assertIn(f"Подтверждено: {expected} билетов", notice)
            if approved:
                self.assertIn("Добавлено: +4 билетов", notice)
                self.assertIn("800 ₽", notice)
            else:
                self.assertIn("не начислены", notice)
                self.assertIn("400 ₽", notice)
            self.assertEqual(cb.bot.send_message.await_args.kwargs["parse_mode"], None)
        asyncio.run(run(True))
        asyncio.run(run(False))

    def test_scm2_status_updates_as_soon_as_topup_is_approved(self):
        async def run(tickets, pending):
            entry = SimpleNamespace(
                role="donat", receipt_status="approved",
                tickets=tickets, ruby_amount=0,
                total_price=100 * tickets,
            )
            db = MagicMock()
            db.get_collection_slot.return_value = SimpleNamespace(status="open")
            db.get_collection_entry.return_value = entry
            db.get_collection_two_topups.return_value = (
                [SimpleNamespace(role="donat", quantity=4)] if pending else []
            )
            ctx = MagicMock()
            ctx.__enter__.return_value = db
            msg = SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                from_user=SimpleNamespace(id=501),
                answer=AsyncMock(),
            )
            with patch.object(handlers, "Database", return_value=ctx):
                await handlers.collection_two_user_menu(msg)
            return msg.answer.await_args.args[0]
        before = asyncio.run(run(4, True))
        after = asyncio.run(run(8, False))
        self.assertIn("Подтверждено: 4 билетов", before)
        self.assertIn("будет: 8 билетов", before)
        self.assertIn("Подтверждено: 8 билетов", after)
        self.assertNotIn("на проверке", after)


if __name__ == "__main__":
    unittest.main()
