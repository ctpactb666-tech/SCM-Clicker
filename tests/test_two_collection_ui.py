"""Menu and final-list regressions for two simultaneous SCM collections."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


class DualCollectionMenuTests(unittest.TestCase):
    def test_start_deep_links_skip_collection_picker_and_open_selected_role(self):
        async def run(payload, expected):
            message = SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                from_user=SimpleNamespace(
                    id=123456789, full_name="Test user", username="tester"),
                bot=object(), answer=AsyncMock(),
            )
            state = SimpleNamespace(clear=AsyncMock())
            handler = AsyncMock()
            video = AsyncMock()
            with (
                patch.object(handlers, "collection_participation_choice", handler),
                patch.object(handlers, "maybe_send_welcome_video", video),
            ):
                await handlers.cmd_start.__wrapped__(
                    message, state, SimpleNamespace(args=payload))
            state.clear.assert_awaited_once()
            handler.assert_awaited_once()
            adapter, forwarded_state = handler.await_args.args
            self.assertIs(forwarded_state, state)
            self.assertEqual(adapter.data, expected)
            self.assertEqual(adapter.from_user.id, 123456789)
            message.answer.assert_not_awaited()
            video.assert_not_awaited()

        asyncio.run(run("scmjoin1", "scm_choose:1"))
        asyncio.run(run("scmjoin2", "scm_choose:2"))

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
                await handlers.handle_join_button.__wrapped__(msg, SimpleNamespace(clear=AsyncMock()))
            msg.answer.assert_awaited_once()
            options = msg.answer.await_args.kwargs["reply_markup"].keyboard
            self.assertEqual(
                [btn.text for row in options for btn in row],
                ["🟢 Сбор №1 — 14:00", "🔵 Сбор №2 — 21:00", "⬅️ Назад"],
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
                    await handlers.handle_join_button.__wrapped__(msg, SimpleNamespace(clear=AsyncMock()))
            self.assertEqual(msg.answer.await_count, 3)
            for call in msg.answer.await_args_list:
                markup = call.kwargs["reply_markup"]
                labels = [button.text
                          for row in markup.keyboard for button in row]
                self.assertEqual(labels, [
                    "🟢 Сбор №1 — 14:00", "🔵 Сбор №2 — 21:00", "⬅️ Назад",
                ])
        asyncio.run(run())

    def test_collection_choice_reply_adapter_uses_correct_slot(self):
        async def run():
            selected = AsyncMock()
            msg = SimpleNamespace(
                text="🔵 Сбор №2 — 20:30",
                chat=SimpleNamespace(type="private"),
                from_user=SimpleNamespace(id=777, full_name="Test", username=None),
                bot=object(), answer=AsyncMock(),
            )
            with patch.object(handlers, "collection_participation_choice", selected):
                await handlers.collection_select_reply(msg, object())
            adapter = selected.await_args.args[0]
            self.assertEqual(adapter.data, "scm_choose:2")
            self.assertEqual(adapter.from_user.id, 777)
        asyncio.run(run())

    def test_bottom_slot_two_role_callback_maps_sponsor_correctly(self):
        async def run():
            msg = SimpleNamespace(
                text="💎 Спонсор — сбор №2", chat=SimpleNamespace(type="private"),
                from_user=SimpleNamespace(id=777),
                bot=object(), answer=AsyncMock(),
            )
            with patch.object(handlers, "collection_two_select_role", new_callable=AsyncMock) as handler:
                await handlers.collection_two_role_reply(msg, object())
            self.assertEqual(handler.await_args.args[0].data, "scm2_role:ruby")
        asyncio.run(run())

    def test_public_roster_separates_first_from_second_and_hides_unapproved(self):
        primary = [
            SimpleNamespace(role=handlers.ParticipantRole.RUBY, user_id=1,
                            name="Primary", username="", game_nickname="P1",
                            game_tag="TAG1", ruby_amount=200),
        ]
        second = [
            SimpleNamespace(role="ruby", user_id=2, display_name="Second",
                            username="", game_nickname="P2", game_tag="TAG2",
                            tickets=0, ruby_amount=400, approved_at="yes",
                            receipt_status="approved"),
            SimpleNamespace(role="donat", user_id=3, display_name="Unpaid",
                            username="", game_nickname="P3", game_tag="TAG3",
                            tickets=5, ruby_amount=0, approved_at=None,
                            receipt_status="pending"),
        ]
        result = handlers.format_two_collection_public_roster(primary, second)
        self.assertIn("*СБОР №1*", result)
        self.assertIn("*СБОР №2*", result)
        self.assertIn("Primary", result)
        self.assertIn("Second", result)
        self.assertNotIn("Unpaid", result)
        self.assertIn("Всего в сборе №2: 1", result)

    def test_admin_compact_list_is_isolated_by_collection(self):
        db = MagicMock()
        db.get_all_participants.return_value = [
            SimpleNamespace(role=handlers.ParticipantRole.RUBY, user_id=1,
                            name="First", game_nickname="F", game_tag="F1",
                            ruby_amount=200),
        ]
        db.get_collection_entries.return_value = [
            SimpleNamespace(role="ruby", user_id=2, display_name="Second",
                            game_nickname="S", game_tag="S2", ruby_amount=400,
                            approved_at="yes", receipt_status="approved"),
        ]
        first = handlers.format_admin_round_roster(db, 1, compact=True)
        second = handlers.format_admin_round_roster(db, 2, compact=True)
        self.assertIn("F1", first)
        self.assertNotIn("S2", first)
        self.assertIn("S2", second)
        self.assertNotIn("F1", second)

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
