"""Three exclusive SCM guest admission modes: wizard and round-local policy."""
import unittest
import handlers


class GuestModesThreeWayTests(unittest.TestCase):
    def test_wizard_reads_superadmin_price_once_and_skips_extra_question(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        class MemoryState:
            def __init__(self, **data):
                self.data = data
            async def get_data(self):
                return self.data.copy()
            async def update_data(self, **values):
                self.data.update(values)
            async def set_state(self, value):
                raise AssertionError("Do not enter a price input state")

        async def scenario(prefix):
            state = MemoryState(**{
                "collection_slot": 2,
                f"{prefix}_max_guest": 3,
            })
            callback = SimpleNamespace(
                data=f"{prefix}_guest_mode_e",
                from_user=SimpleNamespace(id=123),
                answer=AsyncMock(),
                message=SimpleNamespace(),
            )
            handler = (handlers.process_auto_randomizer_choice if prefix == "auto"
                       else handlers.process_manual_randomizer_choice)
            preview_name = ("show_auto_collection_confirm" if prefix == "auto"
                            else "show_manual_collection_confirm")
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "_run_bot_db", new_callable=AsyncMock,
                               return_value=8000) as price_reader,
                  patch.object(handlers, preview_name,
                               new_callable=AsyncMock) as preview):
                await handler(callback, state)
                self.assertEqual(state.data[f"{prefix}_guest_e_cost"], 8000)
                self.assertEqual(state.data[f"{prefix}_max_guest"], 3)
                self.assertEqual(state.data[f"{prefix}_guest_mode"], "e")
                price_reader.assert_awaited_once_with(
                    handlers.get_configured_guest_e_price)
                preview.assert_awaited_once_with(callback, state)

        asyncio.run(scenario("auto"))
        asyncio.run(scenario("manual"))

    def test_superadmin_cost_source_not_old_round_guest_cost(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        session = MagicMock()
        session.get_setting.side_effect = lambda key, default="": (
            "8000" if key == "plus_redeem_cost" else "9999")
        cm = MagicMock()
        cm.__enter__.return_value = session
        with patch.object(handlers, "Database", return_value=cm):
            self.assertEqual(handlers.get_configured_guest_e_price(), 8000)
        session.get_setting.assert_called_once_with("plus_redeem_cost", "100")

    def test_invalid_superadmin_price_never_opens_paid_guest_mode(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        async def run():
            state = SimpleNamespace(
                get_data=AsyncMock(return_value={"auto_max_guest": 3}),
                update_data=AsyncMock(),
            )
            cb = SimpleNamespace(data="auto_guest_mode_e",
                                 from_user=SimpleNamespace(id=11),
                                 answer=AsyncMock())
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "_run_bot_db", new_callable=AsyncMock,
                               side_effect=ValueError("Нет цены")),
                  patch.object(handlers, "show_auto_collection_confirm",
                               new_callable=AsyncMock) as preview):
                await handlers.process_auto_randomizer_choice(cb, state)
                state.update_data.assert_not_awaited()
                preview.assert_not_awaited()
                self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
        asyncio.run(run())

    def test_test_collection_still_forbids_real_e_charges(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        async def run():
            state = SimpleNamespace(
                get_data=AsyncMock(return_value={
                    "auto_max_guest": 3, "test_mode": True}),
                update_data=AsyncMock(),
            )
            cb = SimpleNamespace(data="auto_guest_mode_e",
                                 from_user=SimpleNamespace(id=11),
                                 answer=AsyncMock())
            with (patch.object(handlers, "is_admin", return_value=True),
                  patch.object(handlers, "_run_bot_db",
                               new_callable=AsyncMock) as reader):
                await handlers.process_auto_randomizer_choice(cb, state)
                state.update_data.assert_not_awaited()
                reader.assert_not_awaited()
                self.assertTrue(cb.answer.await_args.kwargs["show_alert"])
        asyncio.run(run())

    def test_step_15_three_choices_for_positive_cap(self):
        def options(prefix, count):
            kb=handlers._guest_mode_keyboard(prefix, count)
            return [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertEqual(options("auto", 5), [
            "auto_randomizer_yes", "auto_guest_mode_e", "auto_randomizer_no"
        ])
        self.assertEqual(options("manual", 2), [
            "manual_randomizer_yes", "manual_guest_mode_e", "manual_randomizer_no"
        ])
        self.assertEqual(options("auto", 0), ["auto_randomizer_no"])
        self.assertIn("Без оплаты гостей будет ноль", handlers._guest_mode_prompt(5))

    def test_second_round_has_independent_paid_guest_price_and_cap(self):
        data={
            "collection_slot": 2, "auto_announce": "Тест", "auto_time": "21:00",
            "auto_payment_method": "sbp", "auto_payment_phone": "123",
            "auto_payment_bank": "Банк", "auto_party_count": 1,
            "auto_max_donat": 2, "auto_max_tickets": 20,
            "auto_min_tickets": 1, "auto_price_per_ticket": 10,
            "auto_max_ruby": 1, "auto_min_ruby": 2,
            "auto_max_guest": 5, "auto_randomizer_enabled": False,
            "auto_guest_mode": "e", "auto_guest_e_cost": 8000,
        }
        settings=handlers.build_collection_two_wizard_settings(
            data, "auto", {"ticket_price": 5, "ruby_price": 10}
        )
        self.assertEqual(settings["max_guest"], 5)
        self.assertEqual(settings["guest_e_cost"], 8000)
        self.assertEqual(settings["guest_admission_mode"], "e")
        self.assertFalse(settings["auto_randomizer_enabled"])
        with self.assertRaisesRegex(ValueError, "стоимость"):
            handlers.build_collection_two_wizard_settings(
                dict(data, auto_guest_e_cost=0), "auto", {})
        with self.assertRaisesRegex(ValueError, "тестовом"):
            handlers.build_collection_two_wizard_settings(data, "test", {})

    def test_no_guest_round_forces_zero_guest_cap(self):
        data={
            "auto_announce": "Анонс", "auto_time": "18:00",
            "auto_max_donat": 1, "auto_max_tickets": 4,
            "auto_min_tickets": 1, "auto_price_per_ticket": 100,
            "auto_payment_method": "sbp", "auto_payment_phone": "123", "auto_payment_bank": "Банк",
            "auto_max_ruby": 0, "auto_max_guest": 5,
            "auto_guest_mode": "none", "auto_randomizer_enabled": False,
            "auto_party_count": 1,
        }
        settings=handlers.build_collection_two_wizard_settings(
            data, "auto", {"ticket_price": 100, "ruby_price": 50}
        )
        self.assertEqual(settings["max_guest"], 0)
        self.assertEqual(settings["guest_admission_mode"], "none")


if __name__ == "__main__":
    unittest.main()
