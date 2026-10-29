"""Three exclusive SCM guest admission modes: wizard and round-local policy."""
import unittest
import handlers


class GuestModesThreeWayTests(unittest.TestCase):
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
        self.assertIn("Если никто не заплатит", handlers._guest_mode_prompt(5))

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
