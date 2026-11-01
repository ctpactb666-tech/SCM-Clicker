"""Regression for removed player-to-player E transfer UI.

The authoritative BOT transfer ledger tests remain in test_clicker_transfer_idempotency.py.
The public Mini App now exposes only idempotent tap-outbox synchronization.
"""
import unittest
from pathlib import Path


class TransferUiIdempotencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = (Path(__file__).resolve().parents[1] / "index.html").read_text(encoding="utf-8")

    def test_legacy_player_transfer_interface_is_absent(self):
        for obsolete in (
            "async function sendE()", "request_id:pending.request_id",
            "scm_pending_e_transfer_v1", "recipientPickerList",
            '/api/transfer', 'id="recipient"', 'id="sendAmount"',
        ):
            with self.subTest(obsolete=obsolete):
                self.assertNotIn(obsolete, self.index)

    def test_sync_is_automatic_without_a_manual_spend_control(self):
        for obsolete in ("async function syncToMainBot()", "'/api/bot/sync'",
                         'id="botSyncResult"', 'id="syncMainBotButton"'):
            self.assertNotIn(obsolete, self.index)
        self.assertIn("'/api/me'", self.index)
        self.assertNotIn("function buyGift(", self.index)


if __name__ == "__main__":
    unittest.main()
