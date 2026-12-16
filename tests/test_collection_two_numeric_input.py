"""Slot two numeric amount input must match slot one's free-entry registration flow."""
import asyncio
import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


class MemoryState:
    def __init__(self, role="donat"):
        self.data = {"collection_two_role": role}
        self.cleared = False
        self.active_state = None

    async def get_data(self):
        return dict(self.data)

    async def clear(self):
        self.cleared = True
        self.data.clear()

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def set_state(self, new_state):
        self.active_state = new_state


class CollectionTwoNumericInputTests(unittest.TestCase):
    def message(self, text):
        return SimpleNamespace(
            text=text, bot=MagicMock(),
            from_user=SimpleNamespace(id=123, full_name="Member", username="member"),
            answer=AsyncMock(),
        )

    def test_second_collection_scoreboard_separates_occupied_and_confirmed(self):
        snapshot={
            "slot":2,"status":"open","donat":{
                "limit":1,"occupied":1,"confirmed":0,"unconfirmed":1,"free":0},
            "ruby":{
                "limit":2,"occupied":1,"confirmed":1,"unconfirmed":0,"free":1},
            "tickets":{
                "limit":20,"registered":3,"pending_topups":2,"free":15},
            "guest":{"limit":3,"confirmed":0,"candidates":2,"free":3},
            "diamonds_registered":400,
        }
        board=handlers.format_collection_two_capacity_message(snapshot)
        for expected in ("СБОР №2", "*Дилеры:* 1/1", "мест нет", "*Спонсоры:* 1/2", "*Билетов по чекам:* 3/20", "*Гости:* 0/3"):
            self.assertIn(expected, board)
        with self.assertRaises(ValueError):
            handlers.format_collection_two_capacity_message({**snapshot,"slot":1})

    def test_withdrawal_clears_receipt_upload_state(self):
        async def run():
            callback = SimpleNamespace(
                from_user=SimpleNamespace(id=123),
                bot=SimpleNamespace(send_message=AsyncMock(),delete_message=AsyncMock()),
                message=SimpleNamespace(
                    chat=SimpleNamespace(type="private"),
                    edit_reply_markup=AsyncMock(), answer=AsyncMock(),
                ),
                answer=AsyncMock(),
            )
            state = MemoryState()
            state.active_state = handlers.SecondCollectionUserStates.waiting_receipt
            db = MagicMock()
            db.get_effective_user_id.side_effect = lambda uid: uid
            cm = MagicMock()
            cm.__enter__.return_value = db
            with patch.object(handlers, "Database", return_value=cm):
                await handlers.collection_two_cancel_confirm(callback, state)
            db.cancel_collection_two_application.assert_called_once_with(123)
            self.assertTrue(state.cleared)
            callback.answer.assert_awaited_once()
        asyncio.run(run())

    def test_arbitrary_valid_quantity_is_saved_without_presets(self):
        async def run():
            message = self.message("7")
            state = MemoryState()
            saver = AsyncMock(return_value=None)
            with (
                patch.object(handlers, "check_subscription", new_callable=AsyncMock, return_value=(True, "")),
                patch.object(handlers, "save_collection_two_quantity", saver),
                patch.object(handlers, "collection_two_player_id", new_callable=AsyncMock, return_value=123),
                patch.object(handlers, "begin_collection_two_receipt_after_registration", new_callable=AsyncMock) as activate_receipt,
            ):
                await handlers.collection_two_quantity_message(message, state)
            saver.assert_awaited_once_with(message, message.from_user, "donat", 7, profile_id=123)
            activate_receipt.assert_awaited_once_with(state, 123)
        asyncio.run(run())

    def test_signup_waits_for_receipt_except_in_test_mode(self):
        async def run(mode, role, amount, status, expected):
            entry = SimpleNamespace(
                role=role, total_price=amount, receipt_status=status,
            )
            slot = SimpleNamespace(mode=mode, status="open")
            db = MagicMock()
            db.get_effective_user_id.side_effect = lambda uid: uid
            db.get_collection_slot.return_value = slot
            db.get_collection_entry.return_value = entry
            cm = MagicMock()
            cm.__enter__.return_value = db
            state = MemoryState()
            with patch.object(handlers, "Database", return_value=cm):
                await handlers.begin_collection_two_receipt_after_registration(state, 123)
            self.assertEqual(state.cleared, not expected)
            self.assertEqual(state.data == {}, not expected)

        asyncio.run(run("auto", "donat", 600, "not_submitted", True))
        asyncio.run(run("manual", "ruby", 0, "not_submitted", True))
        asyncio.run(run("test", "donat", 600, "not_required", False))
        asyncio.run(run("auto", "donat", 600, "pending", False))

    def test_receipt_photo_is_stored_and_admin_notified(self):
        async def run():
            state = MemoryState()
            photo = SimpleNamespace(file_id="receipt-image-telegram-id")
            msg = self.message(None)
            msg.chat = SimpleNamespace(type="private")
            msg.photo = [photo]
            msg.document = None
            db = MagicMock()
            db.get_effective_user_id.side_effect = lambda uid: uid
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (
                patch.object(handlers, "Database", return_value=cm),
                patch.object(handlers, "deliver_collection_two_receipt_to_admins", new_callable=AsyncMock, return_value=2) as notice,
            ):
                await handlers.collection_two_receipt_save(msg, state)
            db.submit_collection_receipt.assert_called_once_with(
                2, 123, "receipt-image-telegram-id", require_identity=True,
            )
            self.assertTrue(state.cleared)
            self.assertIn("отправлен администраторам на проверку", msg.answer.await_args.args[0])
            notice.assert_awaited_once()
            self.assertEqual(notice.await_args.kwargs["file_id"], "receipt-image-telegram-id")
            self.assertFalse(notice.await_args.kwargs["is_document"])
        asyncio.run(run())

    def test_second_receipt_photo_sent_to_superadmins_and_moderators(self):
        async def run():
            bot = SimpleNamespace(send_photo=AsyncMock(), send_document=AsyncMock())
            with (
                patch.object(handlers, "get_all_admin_ids", return_value=["101", "102", "101"]),
                patch.object(handlers, "is_admin", return_value=True),
            ):
                result = await handlers.deliver_collection_two_receipt_to_admins(
                    bot, user_id=123, role="donat", tickets=5,
                    ruby_amount=0, total_price=600, file_id="test-photo-id",
                    is_document=False,
                )
            self.assertEqual(result, 2)
            self.assertEqual(bot.send_photo.await_count, 2)
            self.assertEqual(
                {call.args[0] for call in bot.send_photo.await_args_list},
                {101, 102},
            )
            for call in bot.send_photo.await_args_list:
                self.assertEqual(call.args[1], "test-photo-id")
                buttons = [button for row in
                           call.kwargs["reply_markup"].inline_keyboard
                           for button in row]
                token = hashlib.sha256(b"test-photo-id").hexdigest()[:16]
                self.assertEqual(
                    [b.callback_data for b in buttons],
                    [
                        f"scm2_receipt:yes:123:{token}",
                        f"scm2_receipt:no:123:{token}",
                        f"scm2_q:r:123:{token}",
                    ],
                )
                self.assertEqual(buttons[2].text, "❓ Вопрос")
            bot.send_document.assert_not_awaited()
        asyncio.run(run())

    def test_second_receipt_document_delivery_failure_is_reported(self):
        async def run():
            bot = SimpleNamespace(
                send_photo=AsyncMock(),
                send_document=AsyncMock(side_effect=RuntimeError("blocked")),
            )
            with (
                patch.object(handlers, "get_all_admin_ids", return_value=["101"]),
                patch.object(handlers, "is_admin", return_value=True),
            ):
                delivered = await handlers.deliver_collection_two_receipt_to_admins(
                    bot, user_id=123, role="ruby", tickets=0, ruby_amount=10,
                    total_price=0, file_id="document-id", is_document=True,
                )
            self.assertEqual(delivered, 0)
            bot.send_document.assert_awaited_once()
        asyncio.run(run())

    def test_slot_two_moderator_can_approve_receipt(self):
        async def run():
            callback = SimpleNamespace(
                data=f"scm2_receipt:yes:123:{hashlib.sha256(b'test-photo-id').hexdigest()[:16]}",
                from_user=SimpleNamespace(id=102),
                message=SimpleNamespace(
                    chat=SimpleNamespace(type="private"),
                    edit_reply_markup=AsyncMock(),
                    answer=AsyncMock(),
                ),
                bot=SimpleNamespace(send_message=AsyncMock()),
                answer=AsyncMock(),
            )
            db = MagicMock()
            db.get_effective_user_id.side_effect = lambda uid: uid
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (
                patch.object(handlers, "is_admin", return_value=True),
                patch.object(handlers, "is_super_admin", return_value=False),
                patch.object(handlers, "Database", return_value=cm),
                patch.object(handlers, "maybe_trigger_collection_two_randomizer", new_callable=AsyncMock),
            ):
                await handlers.collection_two_review_receipt(callback)
            db.review_collection_receipt.assert_called_once_with(2, 123, approve=True, expected_receipt_token=hashlib.sha256(b"test-photo-id").hexdigest()[:16], require_identity=True, sanction_actor=102)
            callback.answer.assert_awaited_once()
        asyncio.run(run())

    def test_legacy_receipt_buttons_are_rejected_without_database_write(self):
        async def run():
            callback = SimpleNamespace(
                data="scm2_receipt:yes:123",
                from_user=SimpleNamespace(id=102),
                message=SimpleNamespace(
                    chat=SimpleNamespace(type="private"),
                    edit_reply_markup=AsyncMock(),
                    answer=AsyncMock(),
                ),
                bot=SimpleNamespace(send_message=AsyncMock()),
                answer=AsyncMock(),
            )
            db = MagicMock()
            db.get_effective_user_id.side_effect = lambda uid: uid
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (
                patch.object(handlers, "is_admin", return_value=True),
                patch.object(handlers, "Database", return_value=cm),
            ):
                await handlers.collection_two_review_receipt(callback)
            db.review_collection_receipt.assert_not_called()
            self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
            self.assertIn("Старая кнопка", callback.answer.await_args.args[0])
        asyncio.run(run())

    def test_rejected_receipt_restarts_photo_upload_from_participate(self):
        async def run():
            cb = SimpleNamespace(
                data="scm_choose:2",
                bot=MagicMock(),
                from_user=SimpleNamespace(id=123, full_name="Member", username="member"),
                message=SimpleNamespace(
                    chat=SimpleNamespace(type="private"), answer=AsyncMock(),
                ),
                answer=AsyncMock(),
            )
            db = MagicMock()
            db.get_effective_user_id.side_effect = lambda uid: uid
            db.get_collection_slot.return_value = SimpleNamespace(
                status="open", mode="auto", settings_json="{}"
            )
            db.get_collection_entry.return_value = SimpleNamespace(
                receipt_status="rejected", role="donat",
                tickets=5, total_price=600, ruby_amount=0, approved_at=None,
            )
            cm = MagicMock()
            cm.__enter__.return_value = db
            state = MemoryState()
            with (
                patch.object(handlers, "Database", return_value=cm),
                patch.object(handlers, "check_subscription", new_callable=AsyncMock,
                             return_value=(True, "")),
            ):
                await handlers.collection_participation_choice(cb, state)
            self.assertTrue(state.cleared)
            self.assertIn("waiting_receipt", str(state.active_state))
            content = cb.message.answer.await_args.args[0]
            self.assertIn("отклонил", content)
            self.assertIn("5", content)
            self.assertIn("новое фото чека", content)
            markup = cb.message.answer.await_args.kwargs["reply_markup"]
            self.assertEqual(
                markup.inline_keyboard[0][0].callback_data, "scm2_cancel_request"
            )
            cb.answer.assert_awaited_once()
        asyncio.run(run())

    def test_pending_receipt_is_not_resent_on_participate(self):
        async def run():
            cb = SimpleNamespace(
                data="scm_choose:2", bot=MagicMock(),
                from_user=SimpleNamespace(id=123),
                message=SimpleNamespace(
                    chat=SimpleNamespace(type="private"), answer=AsyncMock(),
                ),
                answer=AsyncMock(),
            )
            db = MagicMock()
            db.get_effective_user_id.side_effect = lambda uid: uid
            db.get_collection_slot.return_value = SimpleNamespace(
                status="open", mode="auto", settings_json="{}"
            )
            db.get_collection_entry.return_value = SimpleNamespace(
                receipt_status="pending", role="donat",
                tickets=5, total_price=600, ruby_amount=0, approved_at=None,
            )
            cm = MagicMock()
            cm.__enter__.return_value = db
            state = MemoryState()
            with (
                patch.object(handlers, "Database", return_value=cm),
                patch.object(handlers, "check_subscription", new_callable=AsyncMock,
                             return_value=(True, "")),
            ):
                await handlers.collection_participation_choice(cb, state)
            self.assertIsNone(state.active_state)
            self.assertIn("ожидает проверки", cb.message.answer.await_args.args[0])
        asyncio.run(run())

    def test_existing_unpaid_signup_shows_receipt_button_not_command(self):
        async def run():
            cb = SimpleNamespace(
                data="scm_choose:2", bot=MagicMock(),
                from_user=SimpleNamespace(id=123),
                message=SimpleNamespace(
                    chat=SimpleNamespace(type="private"), answer=AsyncMock(),
                ),
                answer=AsyncMock(),
            )
            db = MagicMock()
            db.get_effective_user_id.side_effect = lambda uid: uid
            db.get_collection_slot.return_value = SimpleNamespace(
                status="open", mode="manual", settings_json="{}"
            )
            db.get_collection_entry.return_value = SimpleNamespace(
                receipt_status="not_submitted", role="donat",
                approved_at=None, tickets=5, total_price=600, ruby_amount=0,
            )
            cm = MagicMock()
            cm.__enter__.return_value = db
            with (
                patch.object(handlers, "Database", return_value=cm),
                patch.object(handlers, "check_subscription", new_callable=AsyncMock,
                             return_value=(True, "")),
            ):
                await handlers.collection_participation_choice(cb, MemoryState())
            message = cb.message.answer.await_args
            self.assertNotIn("/scm2", message.args[0])
            buttons = [
                button.callback_data
                for row in message.kwargs["reply_markup"].inline_keyboard
                for button in row
            ]
            self.assertIn("scm2_send_receipt", buttons)
            self.assertIn("scm2_cancel_request", buttons)
        asyncio.run(run())

    def test_invalid_quantity_never_registers(self):
        async def run():
            for value in ("abc", "0", "1001", "3.5"):
                message = self.message(value)
                state = MemoryState()
                saver = AsyncMock()
                await handlers.collection_two_quantity_message(message, state)
                saver.assert_not_awaited()
                self.assertFalse(state.cleared)
                message.answer.assert_awaited_once()
        asyncio.run(run())

    def test_registration_error_allows_retry_without_losing_role(self):
        async def run():
            message = self.message("6")
            state = MemoryState("ruby")
            with (
                patch.object(handlers, "check_subscription", new_callable=AsyncMock, return_value=(True, "")),
                patch.object(handlers, "save_collection_two_quantity", new_callable=AsyncMock, return_value="Места заняты") as saver,
                patch.object(handlers, "collection_two_player_id", new_callable=AsyncMock, return_value=123),
            ):
                await handlers.collection_two_quantity_message(message, state)
                saver.assert_awaited_once()
            self.assertFalse(state.cleared)
            self.assertEqual(state.data["collection_two_role"], "ruby")
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
