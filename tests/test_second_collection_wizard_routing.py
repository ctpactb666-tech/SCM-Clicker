"""Regression tests: same wizard navigation for both collection slots.

Publication of slot two stays fail-closed until its independent writer exists.
"""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


class MemoryState:
    def __init__(self, **data):
        self.data = dict(data)
        self.active_state = None

    async def get_data(self):
        return dict(self.data)

    async def clear(self):
        self.data.clear()
        self.active_state = None

    async def update_data(self, **changes):
        self.data.update(changes)

    async def set_state(self, state):
        self.active_state = state


def fake_callback(action="auto", slot=2):
    message = SimpleNamespace(
        chat=SimpleNamespace(type="private"),
        answer=AsyncMock(),
        model_copy=lambda update: SimpleNamespace(
            from_user=update["from_user"], answer=AsyncMock()
        ),
    )
    return SimpleNamespace(
        data=f"collection_slot:{action}:{slot}",
        from_user=SimpleNamespace(id=123, full_name="Test admin"),
        message=message,
        answer=AsyncMock(),
    )


class SecondCollectionWizardRoutingTests(unittest.TestCase):
    def test_all_modes_start_from_selected_slot(self):
        async def run():
            for action, handler_name in (
                ("auto", "admin_auto_mode_start"),
                ("test", "admin_test_mode_start"),
            ):
                with self.subTest(mode=action):
                    cb = fake_callback(action)
                    state = MemoryState(unrelated_key="old")
                    starter = AsyncMock()
                    db = MagicMock()
                    db.get_collection_slot.return_value = SimpleNamespace(
                        status="draft", chat_id=-100222, topic_id=22,
                    )
                    ctx = MagicMock()
                    ctx.__enter__.return_value = db
                    with (
                        patch.object(handlers, "is_admin", return_value=True),
                        patch.object(handlers, "is_super_admin", return_value=True),
                        patch.object(handlers, "Database", return_value=ctx),
                        patch.object(handlers, handler_name, starter),
                    ):
                        await handlers.handle_collection_slot_choice(cb, state)
                    starter.assert_awaited_once_with(
                        cb, state, collection_slot=2
                    )
        asyncio.run(run())

    def test_manual_second_collects_roles_before_announcement(self):
        async def run():
            cb = fake_callback("manual")
            db = MagicMock()
            db.get_collection_slot.return_value = SimpleNamespace(
                status="draft", chat_id=-100222, topic_id=22,
            )
            ctx = MagicMock()
            ctx.__enter__.return_value = db
            with (
                patch.object(handlers, "is_admin", return_value=True),
                patch.object(handlers, "is_super_admin", return_value=True),
                patch.object(handlers, "Database", return_value=ctx),
            ):
                await handlers.handle_collection_slot_choice(cb, MemoryState())
            buttons = [
                btn.callback_data
                for row in cb.message.answer.await_args.kwargs["reply_markup"].inline_keyboard
                for btn in row
            ]
            self.assertEqual(buttons, [
                "scm2_manual_roles:donat",
                "scm2_manual_roles:ruby",
                "scm2_manual_roles:both",
            ])
            cb.data = "scm2_manual_roles:both"
            wizard = AsyncMock()
            state = MemoryState()
            with (
                patch.object(handlers, "is_super_admin", return_value=True),
                patch.object(handlers, "start_manual_collection_wizard", wizard),
                patch.object(handlers, "is_admin", return_value=True),
            ):
                await handlers.collection_two_manual_roles(cb, state)
            self.assertEqual(wizard.await_args.kwargs, {
                "include_donat": True,
                "include_ruby": True,
                "collection_slot": 2,
            })
        asyncio.run(run())

    def test_mode_starters_keep_explicit_slot_and_reset_old_state(self):
        async def run():
            for kind in ("auto", "test"):
                with self.subTest(mode=kind):
                    state = MemoryState(collection_slot=1, old="stale")
                    cb = fake_callback(kind)
                    starter = (
                        handlers.admin_auto_mode_start
                        if kind == "auto" else handlers.admin_test_mode_start
                    )
                    with (
                        patch.object(handlers, "is_admin", return_value=True),
                        patch.object(handlers, "send_callback_with_background", new_callable=AsyncMock),
                    ):
                        await starter(cb, state, collection_slot=2)
                    self.assertEqual(state.data["collection_slot"], 2)
                    self.assertNotIn("old", state.data)
                    self.assertEqual(
                        bool(state.data.get("test_mode")), kind == "test"
                    )
        asyncio.run(run())

    def test_manual_master_preserves_slot_two(self):
        async def run():
            state = MemoryState(collection_slot=1, old="stale")
            message = SimpleNamespace(answer=AsyncMock())
            await handlers.start_manual_collection_wizard(
                message, state, True, False, collection_slot=2,
            )
            self.assertEqual(state.data, {
                "collection_slot": 2,
                "manual_include_donat": True,
                "manual_include_ruby": False,
            })
            self.assertIsNotNone(state.active_state)
            self.assertIn("waiting_manual_announce", str(state.active_state))
        asyncio.run(run())

    def test_second_confirmation_uses_isolated_publisher_not_legacy_settings(self):
        async def run():
            auto = {
                "collection_slot": 2, "auto_announce": "Test", "auto_time": "21:00",
                "auto_payment_method": "sbp", "auto_payment_phone": "111",
                "auto_payment_bank": "Test", "auto_party_count": 1,
                "auto_max_donat": 2, "auto_max_tickets": 20,
                "auto_min_tickets": 1, "auto_price_per_ticket": 10,
                "auto_max_ruby": 1, "auto_min_ruby": 2,
                "auto_max_guest": 1, "auto_randomizer_enabled": False,
                "collector_nick": "LeadA", "collector_tag": "TAG-A",
            }
            manual = {
                "collection_slot": 2, "manual_announce": "Test",
                "manual_time": "21:00", "manual_include_donat": False,
                "manual_include_ruby": True,
                "collector_nick": "LeadB", "collector_tag": "TAG-B",
            }
            for fn, payload, expected in (
                (handlers.admin_auto_mode_confirm, auto, "auto"),
                (handlers.admin_manual_collection_confirm, manual, "manual"),
            ):
                with self.subTest(fn=fn.__name__):
                    cb = fake_callback()
                    publisher = AsyncMock()
                    with (
                        patch.object(handlers, "is_admin", return_value=True),
                        patch.object(handlers, "Database", side_effect=AssertionError("legacy DB touched")),
                        patch.object(handlers, "publish_collection_two_from_wizard", publisher),
                    ):
                        await fn(cb, MemoryState(**payload))
                    self.assertEqual(publisher.await_args.kwargs["mode"], expected)
                    cb.answer.assert_not_awaited()
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
