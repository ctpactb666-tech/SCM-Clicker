"""Admin receipt cards are single-use even with several admins and resends."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from database import Database
from models import ParticipantRole
from test_primary_collection_capacity import PrimaryCollectionCapacityTests
from handlers import (primary_receipt_card_outcome,
                      update_all_admin_receipt_copies,
                      dismiss_processed_primary_receipt_card)


class PrimaryReceiptCardLifecycleTests(unittest.TestCase):
    setUp = PrimaryCollectionCapacityTests.setUp
    new_participant = staticmethod(PrimaryCollectionCapacityTests.new_participant)

    def test_multiple_admin_copies_remain_tracked_across_resends(self):
        with Database() as db:
            self.new_participant(db, 801101)
            db.set_pending_payment(801101, ParticipantRole.RUBY, 0, 200, 0, "first-proof")
            token = db.primary_receipt_token(801101)
            self.assertEqual(db.append_primary_receipt_admin_messages(
                801101, token, {"11": 201, "22": 301}), "pending")
            self.assertEqual(db.append_primary_receipt_admin_messages(
                801101, token, {"11": 202, "33": 401}), "pending")
            found = json.loads(db.get_participant(801101).receipt_admin_messages)
            self.assertEqual(found, {"11": [201, 202], "22": [301], "33": [401]})

            approved, reason = db.approve_payment(801101, expected_token=token)
            self.assertIsNotNone(approved)
            self.assertEqual(reason, "OK")
            self.assertEqual(db.append_primary_receipt_admin_messages(
                801101, token, {"22": 302}), "approved")
            self.assertEqual(json.loads(db.get_participant(801101).receipt_admin_messages),
                             found)
            self.assertEqual(db.get_participant(801101).ruby_amount, 200)
            again, _ = db.approve_payment(801101, expected_token=token)
            self.assertIsNone(again)
            explanation, dismiss = primary_receipt_card_outcome(db, 801101, token)
            self.assertTrue(dismiss)
            self.assertIn("уже ПОДТВЕРЖДЁН", explanation)
            self.assertEqual(db.get_participant(801101).ruby_amount, 200)

    def test_new_receipt_discards_prior_cards_and_old_buttons_are_stale(self):
        with Database() as db:
            self.new_participant(db, 801102)
            db.set_pending_payment(801102, ParticipantRole.RUBY, 0, 200, 0, "first")
            old_token = db.primary_receipt_token(801102)
            db.append_primary_receipt_admin_messages(801102, old_token, {"11": 111})
            db.reject_payment(801102, expected_token=old_token)
            db.set_pending_payment(801102, ParticipantRole.RUBY, 0, 200, 0, "replacement")
            new_token = db.primary_receipt_token(801102)
            self.assertNotEqual(old_token, new_token)
            self.assertIsNone(db.get_participant(801102).receipt_admin_messages)
            label, dismiss = primary_receipt_card_outcome(db, 801102, old_token)
            self.assertTrue(dismiss)
            self.assertIn("старая", label)
            current_label, current_dismiss = primary_receipt_card_outcome(db, 801102, new_token)
            self.assertIsNone(current_label)
            self.assertFalse(current_dismiss)

    def test_missing_uploaded_proof_is_not_misrepresented_as_confirmed(self):
        with Database() as db:
            self.new_participant(db, 801103)
            db.set_pending_payment(801103, ParticipantRole.RUBY, 0, 200, 0, "proof")
            token = db.primary_receipt_token(801103)
            p = db.get_participant(801103)
            p.receipt_file_id = None
            db.db.commit()
            label, dismiss = primary_receipt_card_outcome(db, 801103, token)
            self.assertTrue(dismiss)
            self.assertIn("отсутствует файл чека", label)

    def test_update_all_copies_includes_deciding_card_even_if_untracked(self):
        bot = SimpleNamespace(edit_message_caption=AsyncMock())
        asyncio.run(update_all_admin_receipt_copies(
            bot, json.dumps({"11": [201, 202], "22": 301}),
            "Исходный чек", "\n✅ Подтверждено", clicked=(33, 401)))
        targets = {(call.kwargs["chat_id"], call.kwargs["message_id"])
                   for call in bot.edit_message_caption.await_args_list}
        self.assertEqual(targets, {(11, 201), (11, 202), (22, 301), (33, 401)})
        self.assertTrue(all(call.kwargs["reply_markup"] is None
                            for call in bot.edit_message_caption.await_args_list))

    def test_stale_button_is_removed_and_reports_approved_status(self):
        bot = SimpleNamespace(edit_message_reply_markup=AsyncMock())
        callback = SimpleNamespace(
            bot=bot,
            message=SimpleNamespace(chat=SimpleNamespace(id=33), message_id=555),
            answer=AsyncMock())
        asyncio.run(dismiss_processed_primary_receipt_card(
            callback, "✅ Этот чек уже ПОДТВЕРЖДЁН"))
        bot.edit_message_reply_markup.assert_awaited_once_with(
            chat_id=33, message_id=555, reply_markup=None)
        self.assertIn("ПОДТВЕРЖДЁН", callback.answer.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
