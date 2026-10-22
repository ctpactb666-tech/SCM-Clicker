"""Reject lossy or ambiguous E-transfer amounts before database access."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import clicker_api as api

from clicker_api import parse_transfer_input


class TransferInputValidationTests(unittest.TestCase):
    def test_valid_integer_transfer(self):
        self.assertEqual(
            parse_transfer_input({"amount": 25, "recipient_id": 12345}),
            (25, 12345, ""),
        )
        self.assertEqual(
            parse_transfer_input({"amount": "25", "recipient_id": "12345"}),
            (25, 12345, ""),
        )
        self.assertEqual(
            parse_transfer_input({"amount": 50, "recipient": "@player"}),
            (50, 0, "player"),
        )

    def test_fractional_amount_and_user_id_are_rejected(self):
        for bad in (1.1, 1.0, -1.0, 1e100, True, False,
                    "1.5", "1e2", " 2 ", "+2", "-2", "１２", [], {},
                    None, ""):
            with self.subTest(field="amount", value=repr(bad)):
                with self.assertRaises(ValueError):
                    parse_transfer_input({"amount": bad, "recipient_id": 123})
            if bad not in (None, ""):
                with self.subTest(field="recipient_id", value=repr(bad)):
                    with self.assertRaises(ValueError):
                        parse_transfer_input({"amount": 10, "recipient_id": bad})

    def test_nonpositive_and_out_of_range_values_rejected(self):
        self.assertEqual(parse_transfer_input({"amount": (1 << 31) - 1,
                                               "recipient_id": 1})[0], (1 << 31) - 1)
        for bad in (0, -1, 1 << 31, 1 << 63, "9" * 30):
            with self.subTest(field="amount", value=repr(bad)):
                with self.assertRaises(ValueError):
                    parse_transfer_input({"amount": bad, "recipient_id": 1})
        for bad in (-1, 1 << 63, "9" * 30):
            with self.subTest(field="recipient_id", value=repr(bad)):
                with self.assertRaises(ValueError):
                    parse_transfer_input({"amount": 10, "recipient_id": bad})

    def test_transfer_malformed_json_returns_400_without_db(self):
        req = SimpleNamespace(json=AsyncMock(side_effect=ValueError("bad JSON")))
        with patch.object(api, "auth", return_value=(123, {"id": 123})):
            with patch.object(api, "SessionLocal") as db_factory:
                response = asyncio.run(api.transfer(req))
        self.assertEqual(response.status, 400)
        self.assertIn("JSON", json.loads(response.body)["error"])
        db_factory.assert_not_called()

    def test_missing_or_invalid_request_id_never_opens_database(self):
        for body in (
            {"amount": 10, "recipient_id": 12345},
            {"amount": 10, "recipient_id": 12345, "request_id": ""},
            {"amount": 10, "recipient_id": 12345, "request_id": "short"},
        ):
            with self.subTest(body=body):
                req = SimpleNamespace(json=AsyncMock(return_value=body))
                with patch.object(api, "auth", return_value=(123, {"id": 123})):
                    with patch.object(api, "SessionLocal") as db_factory:
                        response = asyncio.run(api.transfer(req))
                self.assertEqual(response.status, 400)
                db_factory.assert_not_called()

    def test_invalid_body_rejected(self):
        for body in (None, [], "request", 10):
            with self.subTest(body=repr(body)):
                with self.assertRaises(ValueError):
                    parse_transfer_input(body)


if __name__ == "__main__":
    unittest.main()
