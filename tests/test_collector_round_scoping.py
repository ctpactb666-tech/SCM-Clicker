"""Collector selection must never silently switch between SCM collections."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers
from keyboards import Keyboards


def player(uid, name, tag):
    return SimpleNamespace(
        user_id=uid, name=name, username=None,
        game_nickname=name, game_tag=tag,
    )


def fake_db():
    db = MagicMock()
    db.is_collection_roster_open.return_value = True
    cm = MagicMock()
    cm.__enter__.return_value = db
    return db, cm


class CollectorRoundScopeTests(unittest.TestCase):
    def test_admin_panel_always_shows_one_manual_invite_action(self):
        keyboard = Keyboards.admin_root_keyboard()
        labels = [button.text for row in keyboard.keyboard for button in row]
        self.assertNotIn("🎮 Выбрать собирателя №1", labels)
        self.assertNotIn("🎮 Выбрать собирателя №2", labels)
        self.assertNotIn("🎮 Пригласить в игру", labels)
        self.assertEqual(labels.count("🎮 Пригласить всех в игру"), 1)
        ready = Keyboards.admin_root_keyboard(show_ready_invite=True)
        ready_labels = [button.text for row in ready.keyboard for button in row]
        self.assertEqual(ready_labels.count("🎮 Пригласить всех в игру"), 1)

    def test_first_round_candidates_never_include_non_participants(self):
        db, cm = fake_db()
        db.get_eligible_participants.return_value = [player(101, "First", "#111")]
        db.get_all_participants.return_value = [
            player(101, "First", "#111"), player(202, "Old", "#222")
        ]
        with patch.object(handlers, "Database", return_value=cm):
            rows = handlers.get_invite_collector_candidates(1)
        self.assertEqual([p.user_id for p in rows], [101])
        db.get_eligible_participants.assert_called_once()
        db.get_collection_two_invite_recipients.assert_not_called()

    def test_second_round_candidates_are_separate_from_first(self):
        db, cm = fake_db()
        db.get_eligible_participants.return_value = [player(101, "First", "#111")]
        db.get_collection_two_invite_recipients.return_value = [
            SimpleNamespace(user_id=202, display_name="Second", username=None,
                            game_nickname="Second", game_tag="#222"),
            SimpleNamespace(user_id=303, display_name="No tag", username=None,
                            game_nickname="No tag", game_tag=None),
        ]
        with patch.object(handlers, "Database", return_value=cm):
            rows = handlers.get_invite_collector_candidates(2)
        self.assertEqual([p.user_id for p in rows], [202])
        db.get_eligible_participants.assert_not_called()
        db.get_collection_two_invite_recipients.assert_called_once_with(None)

    def test_closed_collection_has_no_candidates(self):
        db, cm = fake_db()
        db.is_collection_roster_open.return_value = False
        with patch.object(handlers, "Database", return_value=cm):
            self.assertEqual(handlers.get_invite_collector_candidates(1), [])
            self.assertEqual(handlers.get_invite_collector_candidates(2), [])

    def test_picker_buttons_carry_exact_round_and_manual_fallback(self):
        with patch.object(handlers, "get_invite_collector_candidates",
                          return_value=[player(101, "Player", "#111")]):
            text, kb = handlers.build_invite_collector_list_screen(0, slot=2)
        self.assertIn("СБОР №2", text)
        values = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("invcol_pick_2_101", values)
        self.assertIn("invcol_manual:2", values)
        self.assertIn("invcol_search:2", values)

        with patch.object(handlers, "get_invite_collector_candidates", return_value=[]):
            text, kb = handlers.build_invite_collector_list_screen(0, slot=1)
        self.assertIn("СБОР №1", text)
        self.assertTrue(any(b.callback_data == "invcol_manual:1"
                            for row in kb.inline_keyboard for b in row))

    def test_obsolete_second_round_collector_button_cannot_override_wizard_collector(self):
        db, cm = fake_db()
        message = SimpleNamespace(
            chat=SimpleNamespace(type="private"),
            from_user=SimpleNamespace(id=55),
            text="🎮 Выбрать собирателя №2",
            answer=AsyncMock(),
        )
        state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock())
        with patch.object(handlers, "Database", return_value=cm), \
             patch.object(handlers, "is_admin", return_value=True), \
             patch.object(handlers, "send_invite_collector_list_new", new_callable=AsyncMock) as show:
            asyncio.run(handlers.handle_admin_invite_btn(message, state))
        db.is_collection_roster_open.assert_not_called()
        state.clear.assert_not_awaited()
        state.update_data.assert_not_awaited()
        show.assert_not_awaited()
        message.answer.assert_awaited_once()

    def test_legacy_unscoped_button_cannot_pick_first_round_silently(self):
        message = SimpleNamespace(
            chat=SimpleNamespace(type="private"),
            from_user=SimpleNamespace(id=55),
            text="🎮 Пригласить в игру",
            answer=AsyncMock(),
        )
        state = SimpleNamespace(clear=AsyncMock(), update_data=AsyncMock())
        with patch.object(handlers, "is_admin", return_value=True), \
             patch.object(handlers, "Database") as db:
            asyncio.run(handlers.handle_admin_invite_btn(message, state))
        message.answer.assert_awaited_once()
        state.clear.assert_not_awaited()
        db.assert_not_called()

    def test_stale_send_button_rejected_before_any_database_write(self):
        callback = SimpleNamespace(
            from_user=SimpleNamespace(id=55),
            data="invsel_send:1",
            answer=AsyncMock(),
        )
        state = SimpleNamespace(get_data=AsyncMock(return_value={
            "invite_collection_slot": 2, "invite_collector_id": 202
        }))
        with patch.object(handlers, "is_admin", return_value=True), \
             patch.object(handlers, "Database") as db:
            asyncio.run(handlers.invsel_send(callback, state))
        callback.answer.assert_awaited_once()
        self.assertTrue(callback.answer.await_args.kwargs["show_alert"])
        db.assert_not_called()


if __name__ == "__main__":
    unittest.main()
