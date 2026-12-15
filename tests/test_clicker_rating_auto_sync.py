"""The visible ranking uses common E, and Clicker awards sync without a button."""
import asyncio
import ast
import inspect
import json
from pathlib import Path
import unittest
import threading
from unittest.mock import MagicMock, patch

import clicker_api as api


class OneRatingAutomaticSyncTests(unittest.TestCase):
    def test_single_leaderboard_and_no_manual_sync_controls(self):
        html=(Path(__file__).resolve().parents[1]/'index.html').read_text('utf-8')
        self.assertIn('Общий рейтинг',html)
        self.assertNotIn('Игроки и администраторы',html)
        self.assertIn("api('/api/leaderboard?period=all')",html)
        self.assertNotIn("loadRating('week'",html)
        self.assertNotIn("loadRating('month'",html)
        self.assertNotIn("syncToMainBot()",html)
        self.assertNotIn('id="botSyncAction"',html)
        self.assertNotIn('id="syncMainBotCard"',html)
        self.assertNotIn('Игроки и администраторы',html)

    def test_service_registers_automatic_recovery_watchdog(self):
        bot=(Path(__file__).resolve().parents[1]/'bot.py').read_text('utf-8')
        # Match the actual call, allowing task names and other keyword options.
        registrations = [
            node for node in ast.walk(ast.parse(bot))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == 'asyncio'
            and node.func.attr == 'create_task'
            and node.args
            and isinstance(node.args[0], ast.Call)
            and isinstance(node.args[0].func, ast.Name)
            and node.args[0].func.id == 'pending_tap_credits_watchdog'
        ]
        self.assertEqual(len(registrations), 1)
        src=inspect.getsource(api.pending_tap_credits_watchdog)
        self.assertIn('_USER_LOCKS[uid % len(_USER_LOCKS)]',src)
        self.assertIn('_submit_clicker_db(_pending_tap_user_ids)',src)
        self.assertIn('_submit_clicker_db(_deliver_pending_taps_for_user, uid',src)
        self.assertIn('_submit_clicker_db(_settle_offline_auto_for_user,uid)',src)
        self.assertNotIn('run_in_executor',src)
        submit=inspect.getsource(api._submit_clicker_db)
        self.assertIn('_CLICKER_ADMISSION.acquire',submit)
        self.assertIn('_DB_EXECUTOR.submit',submit)
        self.assertIn('_deliver_pending_taps_for_user',src)
        # The same immutable outbox event key is used for every retry.
        sender=inspect.getsource(api.dispatch_pending_tap_credits)
        self.assertIn('event_key=row.event_key',sender)
        self.assertIn('post_tap_credit_once(',sender)

    def test_retries_only_stored_outbox_events(self):
        session=MagicMock()
        with (patch.object(api,'SessionLocal',return_value=session),
              patch.object(api,'dispatch_pending_tap_credits',
                           return_value={'delivered':2,'remaining':0}) as dispatch):
            result=api._deliver_pending_taps_for_user(123)
        self.assertEqual(result,{'delivered':2,'remaining':0})
        dispatch.assert_called_once_with(session,123,max_events=32)
        session.close.assert_called_once()

    def test_single_rating_defaults_for_legacy_clients(self):
        src=inspect.getsource(api.leaderboard)
        self.assertIn("earned_by_taps_and_auto",src)
        self.assertIn("earned.desc()",src)
        self.assertEqual(api.LEADERBOARD_CACHE_SECONDS,300)


class DatabaseAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_running_worker_retains_lane(self):
        started = threading.Event()
        release = threading.Event()
        lane = asyncio.Lock()
        def operation():
            started.set()
            release.wait(5)
        async def request():
            async with lane:
                await api._submit_clicker_db(operation)
        task = asyncio.create_task(request())
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            task.cancel()
            await asyncio.sleep(0)
            self.assertTrue(lane.locked())
            self.assertFalse(task.done())
        finally:
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 5)
        self.assertFalse(lane.locked())

    async def test_full_queue_rejects_without_submitting(self):
        gate = threading.BoundedSemaphore(1)
        gate.acquire()
        with patch.object(api, '_CLICKER_ADMISSION', gate), patch.object(api, '_DB_EXECUTOR') as executor:
            with self.assertRaises(api._BackgroundDBBusy):
                await api._submit_clicker_db(lambda: None)
            executor.submit.assert_not_called()
        gate.release()


if __name__=='__main__':
    unittest.main()
