"""Performance regressions for SCM Telegram menus, group commands and media."""
import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import background
import handlers


class BotResponsivenessTests(unittest.TestCase):
    def test_legacy_message_wrapper_sends_text_without_photo(self):
        async def scenario():
            message = SimpleNamespace(answer=AsyncMock(return_value="sent"), answer_photo=AsyncMock())
            result = await background.send_message_with_background(
                message, "SCM Party", parse_mode="HTML",
            )
            self.assertEqual(result, "sent")
            message.answer.assert_awaited_once_with(
                "SCM Party", parse_mode="HTML", reply_markup=None,
            )
            message.answer_photo.assert_not_awaited()
        asyncio.run(scenario())

    def test_legacy_text_wrapper_recovers_broken_markdown(self):
        async def scenario():
            message = SimpleNamespace(answer=AsyncMock(side_effect=[
                ValueError("Bad Request: can't parse entities"), "sent",
            ]))
            result = await background.send_message_with_background(
                message, "*invalid", parse_mode="Markdown",
            )
            self.assertEqual(result, "sent")
            self.assertEqual(message.answer.await_count, 2)
            self.assertEqual(message.answer.await_args_list[-1].kwargs, {"reply_markup": None})
        asyncio.run(scenario())

    def test_legacy_callback_wrapper_edits_text_not_photo(self):
        async def scenario():
            message = SimpleNamespace(
                photo=None, video=None, document=None, animation=None,
                edit_text=AsyncMock(), edit_media=AsyncMock(),
            )
            callback = SimpleNamespace(message=message, answer=AsyncMock())
            await background.send_callback_with_background(callback, "Экран SCM", parse_mode="HTML")
            message.edit_text.assert_awaited_once_with(
                "Экран SCM", parse_mode="HTML", reply_markup=None,
            )
            message.edit_media.assert_not_awaited()
            callback.answer.assert_not_awaited()
        asyncio.run(scenario())

    def test_legacy_callback_wrapper_keeps_existing_media_caption(self):
        async def scenario():
            message = SimpleNamespace(
                photo=[object()], video=None, document=None, animation=None,
                edit_caption=AsyncMock(), edit_text=AsyncMock(),
            )
            callback = SimpleNamespace(message=message, answer=AsyncMock())
            await background.send_callback_with_background(callback, "Подпись SCM")
            message.edit_caption.assert_awaited_once_with(
                caption="Подпись SCM", parse_mode=None, reply_markup=None,
            )
            message.edit_text.assert_not_awaited()
        asyncio.run(scenario())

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
                # The reply must not wait for the activity ORM transaction.
                self.assertEqual(sequence[0], "reply")
                if handlers._GROUP_ACTIVITY_WRITE_TASKS:
                    await asyncio.gather(*list(handlers._GROUP_ACTIVITY_WRITE_TASKS))
            self.assertEqual(sequence, ["reply", "activity", "daily"])

        asyncio.run(scenario())


    def test_delayed_activity_db_does_not_hold_telegram_reply(self):
        async def scenario():
            release = asyncio.Event()
            event = SimpleNamespace(
                chat=SimpleNamespace(type="supergroup", id=-1003786224111),
                from_user=SimpleNamespace(
                    id=9181722, is_bot=False, full_name="Tester", username="test"
                ),
                text="just chatting",
            )
            async def slow_write(fn, *args):
                await release.wait()
            async def fast_handler(event, data):
                return "replied"

            try:
                with (patch("handlers.get_activity_module_enabled", return_value=True),
                      patch("handlers.is_checkin_gate_enabled", return_value=False),
                      patch("handlers._run_bot_db", side_effect=slow_write)):
                    response = await asyncio.wait_for(
                        handlers.GroupActivityMiddleware().__call__(fast_handler, event, {}), 0.2,
                    )
                    self.assertEqual(response, "replied")
                    release.set()
                    await asyncio.gather(*list(handlers._GROUP_ACTIVITY_WRITE_TASKS))
            finally:
                release.set()
        asyncio.run(scenario())

    def test_join_picker_sql_does_not_freeze_other_telegram_updates(self):
        async def scenario():
            db = MagicMock()
            def slow_collection_lookup(_slot):
                time.sleep(0.16)
                return SimpleNamespace(status="open")
            db.get_collection_slot.side_effect = slow_collection_lookup
            db.get_collection_two_time.return_value = "21:00"
            db.get_setting.side_effect = lambda key, default="": (
                "1" if key == "collection_open" else
                "14:00" if key == "party_time" else default
            )
            db.get_active_profile_slot.return_value = "1"
            context = MagicMock()
            context.__enter__.return_value = db
            message = SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                from_user=SimpleNamespace(id=123456),
                answer=AsyncMock(),
            )
            state = SimpleNamespace(clear=AsyncMock(), set_state=AsyncMock())
            with patch.object(handlers, "Database", return_value=context):
                task = asyncio.create_task(
                    handlers.handle_join_button.__wrapped__(message, state)
                )
                await asyncio.sleep(0.03)
                did_not_block_loop = not task.done()
                await asyncio.wait_for(task, timeout=2)
            return did_not_block_loop, message.answer.await_count
        self.assertEqual(asyncio.run(scenario()), (True, 1))

    def test_broadcast_pin_database_write_does_not_stall_event_loop(self):
        async def scenario():
            sequence = []
            db = MagicMock()
            db.get_setting.return_value = "42"
            def slow_write(*args):
                time.sleep(0.16)
                sequence.append("persist")
            db.set_setting.side_effect = slow_write
            context = MagicMock()
            context.__enter__.return_value = db
            async def send(*args, **kwargs):
                sequence.append("send")
                return SimpleNamespace(message_id=43)
            async def delete(*args, **kwargs):
                sequence.append("delete")
            bot = SimpleNamespace(send_message=AsyncMock(side_effect=send),
                                  delete_message=AsyncMock(side_effect=delete))
            with (patch.object(handlers, "Database", return_value=context),
                  patch.object(handlers, "get_broadcast_pin_chat_id", return_value=-100123),
                  patch.object(handlers, "get_broadcast_pin_topic_id", return_value=7)):
                task = asyncio.create_task(handlers.send_broadcast_pin_copy(bot, "text"))
                await asyncio.sleep(0.03)
                self.assertFalse(task.done())
                await asyncio.wait_for(task, timeout=2)
            self.assertEqual(sequence, ["send", "persist", "delete"])
            bot.delete_message.assert_awaited_once_with(-100123, 42)
        asyncio.run(scenario())

    def test_second_profile_lookup_does_not_freeze_telegram_updates(self):
        async def scenario():
            db = MagicMock()
            def slow_profile_lookup(user_id):
                time.sleep(0.16)
                return user_id
            db.get_effective_user_id.side_effect = slow_profile_lookup
            context = MagicMock()
            context.__enter__.return_value = db
            state = SimpleNamespace(get_data=AsyncMock(return_value={}))
            with patch.object(handlers, "Database", return_value=context):
                task = asyncio.create_task(
                    handlers.collection_two_player_id(state, 123456)
                )
                await asyncio.sleep(0.03)
                did_not_block_loop = not task.done()
                result = await asyncio.wait_for(task, timeout=2)
            return did_not_block_loop, result
        self.assertEqual(asyncio.run(scenario()), (True, 123456))


if __name__ == "__main__":
    unittest.main()
