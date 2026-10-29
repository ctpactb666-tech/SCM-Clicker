"""Performance regressions for SCM Telegram menus, group commands and media."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import background
import handlers


class BotResponsivenessTests(unittest.TestCase):
    def test_background_file_id_uses_process_cache_after_first_read(self):
        with tempfile.TemporaryDirectory() as temp:
            filename = Path(temp) / "background.png"
            filename.write_bytes(b"test-data")
            background._BACKGROUND_FILE_ID_CACHE.clear()
            db = MagicMock()
            db.get_setting.side_effect = lambda key, default="": {
                "background_file_id": "cached-file-id",
                "background_file_mtime": str(int(filename.stat().st_mtime)),
            }.get(key, default)
            cm = MagicMock()
            cm.__enter__.return_value = db
            with patch("database.Database", return_value=cm) as factory:
                first = asyncio.run(background._get_cached_background(filename))
                second = asyncio.run(background._get_cached_background(filename))
            self.assertEqual((first, second), ("cached-file-id", "cached-file-id"))
            factory.assert_called_once()
            self.assertEqual(db.get_setting.call_count, 2)
            background._BACKGROUND_FILE_ID_CACHE.clear()

    def test_changed_background_rechecks_persistent_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            filename = Path(temp) / "background.png"
            filename.write_bytes(b"old")
            background._BACKGROUND_FILE_ID_CACHE.clear()
            original_time = str(int(filename.stat().st_mtime))
            db = MagicMock()
            db.get_setting.side_effect = lambda key, default="": {
                "background_file_id": "outdated-file-id",
                "background_file_mtime": original_time,
            }.get(key, default)
            cm = MagicMock()
            cm.__enter__.return_value = db
            with patch("database.Database", return_value=cm) as factory:
                self.assertEqual(
                    asyncio.run(background._get_cached_background(filename)),
                    "outdated-file-id",
                )
                later = filename.stat().st_mtime + 4
                os.utime(filename, (later, later))
                self.assertIsNone(asyncio.run(background._get_cached_background(filename)))
            self.assertEqual(factory.call_count, 2)
            background._BACKGROUND_FILE_ID_CACHE.clear()

    def test_old_admin_tab_deletion_does_not_delay_new_tab(self):
        async def scenario():
            user_id = 111555999
            handlers._last_tab_messages[user_id] = [42, 43]
            gate = asyncio.Event()

            async def slow_delete(*_args, **_kwargs):
                await gate.wait()

            bot = SimpleNamespace(delete_message=AsyncMock(side_effect=slow_delete))
            message = SimpleNamespace(
                bot=bot, chat=SimpleNamespace(id=user_id),
            )
            try:
                # This must complete before the remote deleteMessage calls.
                await asyncio.wait_for(
                    handlers.clear_previous_tab_after(message, user_id, 44),
                    timeout=0.5,
                )
                self.assertEqual(handlers._last_tab_messages[user_id], [44])
                gate.set()
                await asyncio.sleep(0.02)
                self.assertEqual(bot.delete_message.await_count, 2)
                self.assertEqual(
                    [a.args for a in bot.delete_message.await_args_list],
                    [(user_id, 42), (user_id, 43)],
                )
            finally:
                gate.set()
                handlers._last_tab_messages.pop(user_id, None)

        asyncio.run(scenario())

    def test_group_reply_precedes_nonessential_activity_database_writes(self):
        async def scenario():
            sequence = []
            db = MagicMock()
            db.touch_chat_member_activity.side_effect = lambda *_: sequence.append("activity")
            db.increment_daily_activity.side_effect = lambda *_: sequence.append("daily")
            cm = MagicMock()
            cm.__enter__.return_value = db
            event = SimpleNamespace(
                chat=SimpleNamespace(type="supergroup", id=-1003786224111),
                from_user=SimpleNamespace(
                    id=51234, is_bot=False, full_name="Игрок",
                    username="player",
                ),
                text="/party",
            )

            async def handler(_event, _data):
                sequence.append("reply")
                return "handled"

            with (patch("handlers.get_activity_module_enabled", return_value=True),
                  patch("handlers.is_checkin_gate_enabled", return_value=False),
                  patch("handlers.Database", return_value=cm)):
                result = await handlers.GroupActivityMiddleware().__call__(
                    handler, event, {}
                )
            self.assertEqual(result, "handled")
            self.assertEqual(sequence, ["reply", "activity", "daily"])

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
