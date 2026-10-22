"""SCM Clicker input validation: malformed click requests must not mutate a balance."""
import unittest
import clicker_api as api


class ClickBatchInputTests(unittest.TestCase):
    def test_valid_count_defaults_and_caps(self):
        self.assertEqual(api.parse_click_count({}), 1)
        self.assertEqual(api.parse_click_count({"count": 1}), 1)
        self.assertEqual(api.parse_click_count({"count": "3"}), 3)
        self.assertEqual(api.parse_click_count({"count": 20}), 20)
        self.assertEqual(api.parse_click_count({"count": 999}), 20)

    def test_malformed_count_is_rejected(self):
        for invalid in (None, [], "not-a-number", True, False, 0, -1, 0.5, 2.0,
                        "3.0", {}, {"n": 3}, "9" * 10000):
            with self.subTest(invalid=repr(invalid)[:80]):
                with self.assertRaises(ValueError):
                    api.parse_click_count({"count": invalid})

    def test_array_and_null_body_are_rejected(self):
        for payload in ([], None, "1", 1, True):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    api.parse_click_count(payload)


if __name__ == "__main__":
    unittest.main()
