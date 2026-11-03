"""Menu and final-list regressions for two simultaneous SCM collections."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers
from keyboards import Keyboards


class DualCollectionMenuTests(unittest.TestCase):
    def test_profile_no_longer_exposes_participation_history(self):
        from keyboards import Keyboards
        buttons = [
            button.text for row in Keyboards.profile_menu_keyboard(
                show_cancel=True, switcher_rows=[["🔵 Переключиться на основной профиль"]],
            ).keyboard for button in row
        ]
        self.assertNotIn("📋 История участия", buttons)
        self.assertIn("❌ Отменить участие в сборе", buttons)
        self.assertIn("🔙 Главное меню", buttons)
        self.assertNotIn("📋 История участия", handlers.KNOWN_MENU_BUTTON_TEXTS)
        for obsolete in (
            "render_participation_history", "_load_participation_history",
            "_history_nav_row", "handle_profile_history_btn",
            "handle_history_page_nav", "show_profile_history",
        ):
            self.assertFalse(hasattr(handlers, obsolete), obsolete)

    def test_admin_user_menu_does_not_duplicate_collection_receipts(self):
        from keyboards import Keyboards
        participants_menu = [button.text for row in Keyboards.admin_manage_users_reply().keyboard
                             for button in row]
        scm_menu = [button.text for row in Keyboards.admin_manage_scm_reply().keyboard
                    for button in row]
        self.assertNotIn("🧾 Неподтверждённые чеки", participants_menu)
        self.assertNotIn("🔎 Заявки, занимающие места", participants_menu)
        self.assertNotIn("👥 Участники сборов №1/№2", participants_menu)
        self.assertIn(
            "🔎 Занятые места и чеки",
            [button.text for row in Keyboards.admin_manage_scm_reply().keyboard
             for button in row],
        )
        self.assertEqual(scm_menu.count("🔎 Занятые места и чеки"), 1)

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

    def test_admin_reservation_listing_explains_unseen_two_pending_sponsors(self):
        def primary(uid, *, proof):
            return SimpleNamespace(
                user_id=uid, role=handlers.ParticipantRole.PENDING,
                pending_role=handlers.ParticipantRole.RUBY,
                receipt_status="pending", pending_ruby_amount=200,
                pending_tickets=0, game_nickname=f"Nick {uid}",
                game_tag=f"tag-{abs(uid)}", name="Owner",
                receipt_file_id=proof, registered_at=None,
            )
        db = MagicMock()
        db.get_all_participants.return_value = [
            primary(123456789, proof="telegram-file"),
            primary(-987654321, proof=None),
        ]
        text, page, max_page = handlers.format_admin_reserved_seats(db, 1)
        self.assertIn("Спонсоры без подтверждения: 1", text)
        self.assertNotIn("Nick -987654321", text)
        self.assertIn("основной профиль", text)
        self.assertNotIn("файла чека НЕТ", text)
        self.assertIn("файл есть", text)
        self.assertEqual((page, max_page), (0, 0))

    def test_secondary_drafts_and_rejected_proofs_do_not_hold_places(self):
        def entry(uid, *, status, proof=None):
            return SimpleNamespace(
                user_id=uid, role="ruby", approved_at=None,
                receipt_status=status, ruby_amount=400, tickets=0,
                game_nickname=f"Player {uid}", game_tag="123",
                receipt_file_id=proof, joined_at=None,
            )
        db = MagicMock()
        db.get_collection_entries.return_value = [
            entry(111222333, status="not_submitted"),
            entry(-111222333, status="rejected", proof="previous-file"),
            entry(999111222, status="approved", proof="accepted"),
        ]
        db.get_collection_entries.return_value[-1].approved_at = object()
        text, _, _ = handlers.format_admin_reserved_seats(db, 2)
        self.assertIn("Спонсоры без подтверждения: 2", text)
        self.assertIn("чек ещё не отправлен", text)
        self.assertIn("чек отклонён; место освобождено", text)
        self.assertNotIn("Player 999111222", text)

    def test_admin_reserved_seats_only_accessible_to_admins_in_private_chat(self):
        async def run():
            msg = SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                from_user=SimpleNamespace(id=555),
                answer=AsyncMock(),
            )
            with (patch.object(handlers, "is_admin", return_value=False),
                  patch.object(handlers, "send_admin_reserved_seats",
                               new_callable=AsyncMock) as result):
                await handlers.admin_reserved_seats_start(msg)
            result.assert_not_awaited()
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "send_admin_reserved_seats",
                               new_callable=AsyncMock) as result):
                await handlers.admin_reserved_seats_start(msg)
            result.assert_awaited_once_with(msg, 1, admin_id=555)
        asyncio.run(run())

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
            with (patch.object(handlers, "Database", return_value=ctx),
                  patch.object(handlers, "main_keyboard_for", new_callable=AsyncMock,
                               return_value=Keyboards.main_keyboard(show_join=False))):
                # The outer subscription decorator is tested separately.
                fsm = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock())
                await handlers.handle_join_button.__wrapped__(msg, fsm)
                fsm.clear.assert_awaited_once()
                if not first_open and second_status != "open":
                    fsm.set_state.assert_not_awaited()
                    msg.answer.assert_awaited_once()
                    self.assertIn("нет открытых сборов", msg.answer.await_args.args[0])
                    labels = [b.text for row in msg.answer.await_args.kwargs["reply_markup"].keyboard for b in row]
                    self.assertNotIn("🎟 УЧАСТВОВАТЬ", labels)
                    return
                fsm.set_state.assert_awaited_once_with(
                    handlers.CollectionSelectionStates.waiting_choice,
                )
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
                    fsm = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock())
                    await handlers.handle_join_button.__wrapped__(msg, fsm)
                    fsm.set_state.assert_awaited_once_with(
                        handlers.CollectionSelectionStates.waiting_choice,
                    )
            self.assertEqual(msg.answer.await_count, 3)
            for call in msg.answer.await_args_list:
                markup = call.kwargs["reply_markup"]
                labels = [button.text
                          for row in markup.keyboard for button in row]
                self.assertEqual(labels, [
                    "🟢 Сбор №1 — 14:00", "🔵 Сбор №2 — 21:00", "⬅️ Назад",
                ])
        asyncio.run(run())

    def test_collection_picker_back_returns_main_keyboard(self):
        async def run():
            msg = SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                from_user=SimpleNamespace(id=789),
                answer=AsyncMock(),
            )
            state = SimpleNamespace(clear=AsyncMock())
            menu = handlers.Keyboards.main_keyboard(is_admin_user=False)
            with (patch.object(handlers, "main_keyboard_for",
                               new_callable=AsyncMock, return_value=menu),
                  patch.object(handlers, "is_admin", return_value=False)):
                await handlers.collection_selection_back(msg, state)
            state.clear.assert_awaited_once()
            msg.answer.assert_awaited_once()
            self.assertEqual(msg.answer.await_args.kwargs["reply_markup"], menu)
            self.assertIn("Главное меню", msg.answer.await_args.args[0])
        asyncio.run(run())

    def test_picker_back_has_both_active_and_legacy_no_state_handlers(self):
        # The legacy None-state handler is essential because an old reply
        # keyboard outlives a Bothost deployment or a /start reset.
        matches = [
            item for item in handlers.router.message.handlers
            if item.callback == handlers.collection_selection_back
        ]
        self.assertEqual(len(matches), 2)
        filters = [str(filter_.callback) for item in matches for filter_ in item.filters]
        self.assertTrue(any("StateFilter" in f for f in filters))

    def test_second_role_back_reopens_collection_picker(self):
        async def run():
            msg = SimpleNamespace(chat=SimpleNamespace(type="private"))
            state = object()
            with patch.object(handlers, "handle_join_button",
                              new_callable=AsyncMock) as selection:
                await handlers.collection_two_reply_role_back(msg, state)
            selection.assert_awaited_once_with(msg, state)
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
        with patch.object(handlers, "admin_badge", return_value=""):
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
        db.is_collection_roster_open.return_value = True
        db.get_current_collection_roster.side_effect = lambda slot: (db.get_all_participants() if slot == 1 else db.get_collection_entries(2))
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
        db.get_current_collection_roster = db.get_collection_entries
        db.is_collection_roster_open = lambda slot: True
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
