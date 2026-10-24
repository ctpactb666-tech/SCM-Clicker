"""Slot two numeric amount input must match slot one's free-entry registration flow."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


class MemoryState:
    def __init__(self, role="donat"):
        self.data = {"collection_two_role": role}
        self.cleared = False

    async def get_data(self):
        return dict(self.data)

    async def clear(self):
        self.cleared = True
        self.data.clear()

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def set_state(self, _state):
        pass


class CollectionTwoNumericInputTests(unittest.TestCase):
    def message(self, text):
        return SimpleNamespace(
            text=text, bot=MagicMock(),
            from_user=SimpleNamespace(id=123, full_name="Member", username="member"),
            answer=AsyncMock(),
        )

    def test_arbitrary_valid_quantity_is_saved_without_presets(self):
        async def run():
            message = self.message("7")
            state = MemoryState()
            saver = AsyncMock(return_value=None)
            with (
                patch.object(handlers, "check_subscription", new_callable=AsyncMock, return_value=(True, "")),
                patch.object(handlers, "save_collection_two_quantity", saver),
            ):
                await handlers.collection_two_quantity_message(message, state)
            saver.assert_awaited_once_with(message, message.from_user, "donat", 7)
            self.assertTrue(state.cleared)
        asyncio.run(run())

    def test_invalid_quantity_never_registers(self):
        async def run():
            for value in ("abc", "0", "1001", "3.5"):
                message = self.message(value)
                state = MemoryState()
                saver = AsyncMock()
                await handlers.collection_two_quantity_message(message, state)
                saver.assert_not_awaited()
                self.assertFalse(state.cleared)
                message.answer.assert_awaited_once()
        asyncio.run(run())

    def test_registration_error_allows_retry_without_losing_role(self):
        async def run():
            message = self.message("6")
            state = MemoryState("ruby")
            with (
                patch.object(handlers, "check_subscription", new_callable=AsyncMock, return_value=(True, "")),
                patch.object(handlers, "save_collection_two_quantity", new_callable=AsyncMock, return_value="Места заняты") as saver,
            ):
                await handlers.collection_two_quantity_message(message, state)
                saver.assert_awaited_once()
            self.assertFalse(state.cleared)
            self.assertEqual(state.data["collection_two_role"], "ruby")
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
