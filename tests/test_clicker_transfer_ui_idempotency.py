"""Guard that SCM Clicker actually supplies stable request IDs to the transfer API."""
import unittest
from pathlib import Path


class TransferUiIdempotencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = (Path(__file__).resolve().parents[1] / "index.html").read_text(encoding="utf-8")

    def test_api_transfer_uses_idempotency_key(self):
        self.assertIn("body:JSON.stringify({", self.index)
        self.assertIn("request_id:pending.request_id", self.index)
        self.assertIn("crypto.randomUUID()", self.index)
        self.assertIn("sessionStorage.setItem(storageKey", self.index)

    def test_retry_key_is_preserved_on_network_error(self):
        start = self.index.index("async function sendE()")
        end = self.index.index("async function loadGifts()", start)
        send = self.index[start:end]
        self.assertIn("if(scmTransferInFlight)return", send)
        self.assertIn("if(!pending||pending.fingerprint!==fingerprint)", send)
        self.assertIn("sessionStorage.removeItem(storageKey)", send)
        self.assertIn("Keep request_id across network failures", send)
        self.assertIn("d.duplicate", send)


if __name__ == "__main__":
    unittest.main()
