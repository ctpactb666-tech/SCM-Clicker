"""Appointed SCM admins can operate round two but not access superadmin controls."""
import ast
import asyncio
import inspect
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import handlers


OPERATIONAL_HANDLERS = (
    "collection_two_test_convert", "collection_two_begin_new_round",
    "collection_two_manual_roles", "scm_two_settings_entry",
    "scm_two_settings_callback", "collection_two_time_start",
    "collection_two_time_save", "collection_two_tariffs_start",
    "collection_two_tariffs_save", "collection_two_limits_start",
    "collection_two_limits_save", "collection_two_add_participant_start",
    "collection_two_add_participant_save", "collection_two_auto_open_toggle",
    "collection_two_auto_open_menu", "collection_two_status_menu",
    "_apply_collection_two_status", "collection_two_status_change",
    "collection_two_status_confirm", "collection_two_archive",
    "publish_collection_two_from_wizard", "edit_collection_two_party_counter",
    "save_collection_two_party_counter", "send_collection_two_game_invitations",
)
SUPERADMIN_ONLY = (
    "admin_bind_collection_two", "admin_collection_topics",
    "handle_admin_backups_btn", "handle_add_admin_btn",
    "admin_fix_wrong_collection_two_profile",
    "collection_two_fix_profile_preview",
)


def role_checks(handler):
    node = ast.parse(inspect.getsource(handler))
    return {call.func.id for call in ast.walk(node)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)}


class CollectionTwoAdminRoleAccessTests(unittest.TestCase):
    def test_operational_handlers_allow_admins(self):
        for name in OPERATIONAL_HANDLERS:
            with self.subTest(name=name):
                checks = role_checks(getattr(handlers, name))
                self.assertIn("is_admin", checks)
                self.assertNotIn("is_super_admin", checks)

    def test_superadmin_only_handlers_remain_superadmin_only(self):
        for name in SUPERADMIN_ONLY:
            with self.subTest(name=name):
                self.assertIn("is_super_admin",
                              role_checks(getattr(handlers, name)))

    def test_threshold_role_boundaries(self):
        with (patch.object(handlers, "is_admin",
                           side_effect=lambda user_id: user_id == 111),
              patch.object(handlers, "is_super_admin", return_value=False)):
            self.assertTrue(handlers._threshold_slot_allowed(111, 1))
            self.assertTrue(handlers._threshold_slot_allowed(111, 2))
            self.assertFalse(handlers._threshold_slot_allowed(222, 1))
            self.assertFalse(handlers._threshold_slot_allowed(222, 2))
            self.assertFalse(handlers._threshold_slot_allowed(111, 0))

    def test_added_admin_can_open_round_two_time_settings(self):
        cb = SimpleNamespace(
            from_user=SimpleNamespace(id=111),
            message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                    answer=AsyncMock()),
            answer=AsyncMock(),
        )
        state = SimpleNamespace(set_state=AsyncMock())
        with (patch.object(handlers, "is_admin", return_value=True),
              patch.object(handlers, "is_super_admin", return_value=False)):
            asyncio.run(handlers.collection_two_time_start(cb, state))
        state.set_state.assert_awaited_once()
        cb.message.answer.assert_awaited_once()
        cb.answer.assert_awaited_once()

    def test_regular_user_cannot_open_round_two_time_settings(self):
        cb = SimpleNamespace(
            from_user=SimpleNamespace(id=222),
            message=SimpleNamespace(chat=SimpleNamespace(type="private"),
                                    answer=AsyncMock()),
            answer=AsyncMock(),
        )
        state = SimpleNamespace(set_state=AsyncMock())
        with patch.object(handlers, "is_admin", return_value=False):
            asyncio.run(handlers.collection_two_time_start(cb, state))
        state.set_state.assert_not_awaited()
        cb.message.answer.assert_not_awaited()
        self.assertTrue(cb.answer.await_args.kwargs.get("show_alert"))


if __name__ == "__main__":
    unittest.main()
