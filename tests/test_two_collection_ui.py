"""Menu and final-list regressions for two simultaneous SCM collections."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


class DualCollectionMenuTests(unittest.TestCase):
    def test_participation_menu_always_shows_two_choices(self):
        async def run(first_open, second_status):
            db = MagicMock()
            db.get_setting.side_effect = (
                lambda key, default="": "1" if key == "collection_open" and first_open
                else "14:00" if key == "party_time" else default
            )
            db.get_collection_slot.return_value = (
                SimpleNamespace(status=second_status) if second_status else None
            )
            db.get_collection_two_time.return_value = "21:00"
            ctx = MagicMock()
            ctx.__enter__.return_value = db
            msg = SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                answer=AsyncMock(),
                from_user=SimpleNamespace(id=123456789),
            )
            with patch.object(handlers, "Database", return_value=ctx):
                # The outer subscription decorator is tested separately.
                await handlers.handle_join_button.__wrapped__(msg, None)
            msg.answer.assert_awaited_once()
            options = msg.answer.await_args.kwargs["reply_markup"].inline_keyboard
            self.assertEqual(
                [btn.callback_data for row in options for btn in row],
                ["scm_choose:1", "scm_choose:2"],
            )

        for first, second in ((True, "open"), (True, "closed"), (False, "open"), (False, None)):
            with self.subTest(first=first, second=second):
                asyncio.run(run(first, second))

    def test_participation_choices_survive_repeated_menu_open(self):
        async def run():
            db = MagicMock()
            db.get_setting.side_effect = (
                lambda key, default="": "1" if key == "collection_open"
                else "14:00" if key == "party_time" else default
            )
            db.get_collection_slot.return_value = SimpleNamespace(status="open")
            db.get_collection_two_time.return_value = "21:00"
            ctx = MagicMock()
            ctx.__enter__.return_value = db
            msg = SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                answer=AsyncMock(),
                from_user=SimpleNamespace(id=123456789),
            )
            with patch.object(handlers, "Database", return_value=ctx):
                for _ in range(3):
                    await handlers.handle_join_button.__wrapped__(msg, None)
            self.assertEqual(msg.answer.await_count, 3)
            for call in msg.answer.await_args_list:
                markup = call.kwargs["reply_markup"]
                callbacks = [button.callback_data
                             for row in markup.inline_keyboard for button in row]
                self.assertEqual(callbacks, ["scm_choose:1", "scm_choose:2"])
        asyncio.run(run())

    def test_second_final_list_excludes_unapproved_and_unpaid_entries(self):
        def entry(user_id, role, paid, guest=False, approved=False):
            return SimpleNamespace(
                user_id=user_id, role=role, tickets=2, ruby_amount=3,
                is_guest=guest, approved_at="2026-10-19" if approved else None,
                receipt_status=paid,
            )
        db = SimpleNamespace(
            get_collection_entries=lambda _: [
                entry(101, "donat", "not_submitted"),
                entry(102, "ruby", "approved", approved=True),
                entry(103, "guest", "not_required", guest=True),
                entry(104, "guest", "not_required", guest=True, approved=True),
            ],
            get_participant=lambda _: None,
        )
        result = handlers.collection_two_roster_text(db)
        self.assertIn("102", result)
        self.assertIn("104", result)
        self.assertNotIn("101", result)
        self.assertNotIn("103", result)
        guests = handlers.collection_two_roster_text(db, guests_only=True)
        self.assertIn("103", guests)
        self.assertIn("кандидат в гости", guests)


if __name__ == "__main__":
    unittest.main()
