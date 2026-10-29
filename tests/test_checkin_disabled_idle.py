"""Disabled check-ins must use no per-message or 60-second DB work."""
import asyncio
import inspect
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


class CheckinDisabledIdleTests(unittest.TestCase):
    def test_warm_flags_reads_once_but_not_for_every_message(self):
        previous = dict(handlers._ACTIVITY_RUNTIME_FLAGS)
        db = MagicMock()
        db.get_setting.side_effect = lambda key, default='': {
            'activity_module_enabled': '0', 'checkin_gate_enabled': '0'
        }.get(key, default)
        ctx = MagicMock()
        ctx.__enter__.return_value = db
        try:
            with patch.object(handlers, 'Database', return_value=ctx) as factory:
                handlers.warm_activity_runtime_flags()
                factory.reset_mock()
                for _ in range(200):
                    self.assertFalse(handlers.get_activity_module_enabled())
                    self.assertFalse(handlers.is_checkin_gate_enabled())
                factory.assert_not_called()
        finally:
            handlers._ACTIVITY_RUNTIME_FLAGS.update(previous)

    def test_group_messages_skip_activity_db_worker_while_off(self):
        async def scenario():
            event = SimpleNamespace(
                chat=SimpleNamespace(type='supergroup', id=-1003786224111),
                from_user=SimpleNamespace(id=123, is_bot=False),
                text='ordinary text'
            )
            handler = AsyncMock(return_value='ok')
            with (patch.object(handlers, 'get_activity_module_enabled', return_value=False),
                  patch.object(handlers, '_run_bot_db', new_callable=AsyncMock) as db_work):
                result = await handlers.GroupActivityMiddleware()(handler, event, {})
                self.assertEqual(result, 'ok')
                db_work.assert_not_awaited()
        asyncio.run(scenario())

    def test_timer_checks_flag_before_scheduling_daily_post(self):
        src = inspect.getsource(handlers.game_reminder_watchdog)
        self.assertIn('if is_checkin_gate_enabled():', src)
        self.assertIn('await maybe_post_daily_checkin(bot)', src)
        source = inspect.getsource(handlers._daily_checkin_post_snapshot)
        self.assertIn('if not is_checkin_gate_enabled()', source)

    def test_disabling_does_not_change_unrelated_activity_setting(self):
        src = inspect.getsource(handlers.handle_checkin_gate_toggle_btn)
        self.assertIn('set_checkin_gate_enabled(new_state)', src)
        self.assertIn('_clear_disabled_checkin_message', src)
        self.assertIn('if new_state and not get_activity_module_enabled():', src)
        self.assertNotIn('set_activity_module_enabled(False)', src)


if __name__ == '__main__':
    unittest.main()
