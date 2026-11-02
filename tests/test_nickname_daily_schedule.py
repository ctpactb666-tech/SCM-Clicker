"""Exercise the real publication function without Telegram or a database."""
import ast
import asyncio
import json
import logging
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo


class DailyNicknameScheduleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / "handlers.py").read_text())
        function = next(x for x in tree.body if isinstance(x, ast.AsyncFunctionDef)
                        and x.name == "publish_nickname_commands_if_due")
        self.saved = {}
        self.deleted = AsyncMock()
        self.bot = SimpleNamespace(send_message=AsyncMock(
            return_value=SimpleNamespace(message_id=999)))
        async def run(fn, *args):
            return fn(*args)
        def persist(payload):
            self.saved.update(payload)
        self.ns = dict(datetime=datetime, ZoneInfo=ZoneInfo, json=json,
                       logger=logging.getLogger(__name__),
                       NICKNAME_COMMANDS_POST_HOUR=9, NICKNAME_COMMANDS_HELP_VERSION=3,
                       NICKNAME_COMMANDS_HELP="help", _run_bot_db=run,
                       _nickname_help_state_snapshot=lambda: (-100123, 10, json.dumps(self.saved)),
                       _persist_nickname_help_state=persist,
                       _delete_nickname_message_refs=self.deleted)
        exec(compile(ast.Module(body=[function], type_ignores=[]), "handlers.py", "exec"), self.ns)
        self.publish = self.ns["publish_nickname_commands_if_due"]

    def at(self, day, hour, minute=0):
        return datetime(2026, 11, day, hour, minute, tzinfo=ZoneInfo("Europe/Moscow"))

    async def test_no_post_before_nine_then_once_even_after_restart(self):
        self.assertFalse(await self.publish(self.bot, self.at(2, 8, 59)))
        self.assertTrue(await self.publish(self.bot, self.at(2, 9)))
        self.assertFalse(await self.publish(self.bot, self.at(2, 13)))
        self.assertFalse(await self.publish(self.bot, self.at(3, 8, 59)))
        self.saved["message_id"] = 111
        self.assertTrue(await self.publish(self.bot, self.at(3, 9)))
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.deleted.assert_awaited_once_with(self.bot, [(-100123, 111)])

    async def test_legacy_same_day_post_does_not_trigger_offschedule_duplicate(self):
        self.saved.update(chat_id=-100123, topic_id=10, message_id=111,
                          timestamp=self.at(2, 6).astimezone(timezone.utc).isoformat(),
                          help_version=1)
        self.assertFalse(await self.publish(self.bot, self.at(2, 14)))
        self.assertTrue(await self.publish(self.bot, self.at(3, 9)))

    async def test_downtime_catches_up_once_and_send_failure_is_retryable(self):
        self.bot.send_message.side_effect = RuntimeError("offline")
        with self.assertRaises(RuntimeError):
            await self.publish(self.bot, self.at(2, 9))
        self.assertEqual(self.saved, {})
        self.bot.send_message.side_effect = None
        self.assertTrue(await self.publish(self.bot, self.at(2, 11)))
        self.assertFalse(await self.publish(self.bot, self.at(2, 15)))

    async def test_utc_schedule_and_naive_time_rejection(self):
        self.assertFalse(await self.publish(self.bot, datetime(2026, 11, 2, 5, 59, tzinfo=timezone.utc)))
        self.assertTrue(await self.publish(self.bot, datetime(2026, 11, 2, 6, tzinfo=timezone.utc)))
        with self.assertRaises(ValueError):
            await self.publish(self.bot, datetime(2026, 11, 3, 9))
