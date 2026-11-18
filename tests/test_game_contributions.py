"""SCM money-contribution invariants: consent, private evidence and bank verification."""
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import game_contributions as money
import models


class ContributionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_engine("sqlite:///" + str(Path(self.tmp.name) / "money.db"))
        self.session = sessionmaker(bind=self.engine)
        models.Base.metadata.create_all(self.engine)
        self.patches = [
            patch.object(money, "engine", self.engine),
            patch.object(money, "SessionLocal", self.session),
            patch.object(money, "DOC_DIR", Path(self.tmp.name) / "private"),
            patch.object(money, "staff", lambda db, uid: uid in (1, 2)),
            patch.object(money, "director", lambda uid: uid == 1),
        ]
        for item in self.patches:
            item.start()
        money.init()
        money.command(1, {"action": "toggle", "enabled": True})
        self.terms = ("Я направляю взнос организатору для совместной покупки игрового пакета. "
                      "Зачисление подтверждается банковской выпиской. Возвраты учитываются отдельно. "
                      "Это не депозит в SCM E Банк и не покупка игровых ебалов.")
        self.collection = money.command(1, {
            "action": "create", "name": "Тестовый сбор", "package": "Игровой пакет A",
            "seller": "Продавец по договору", "recipient": "Организатор",
            "target_minor": 100000, "currency": "RUB", "terms": self.terms,
        })["id"]
        self.terms_hash = money.get_state(3, {})["collections"][0]["terms_hash"]
        self.png = io.BytesIO()
        Image.new("RGB", (40, 30), "white").save(self.png, "PNG")
        self.receipt = self.png.getvalue()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.engine.dispose()
        self.tmp.cleanup()

    def pledge(self):
        return money.command(3, {
            "action": "pledge", "collection_id": self.collection,
            "amount_minor": 40000, "consent": True, "terms_hash": self.terms_hash,
        })["id"]

    def document(self, pledge, kind="receipt", uid=3, extra=None):
        return money.persist_evidence(uid, kind, pledge, self.collection,
                                      self.receipt, "bank-check.png", extra or {})

    def test_requires_exact_consent_before_creating_transfer_request(self):
        with self.assertRaisesRegex(ValueError, "условия"):
            money.command(3, {"action": "pledge", "collection_id": self.collection,
                              "amount_minor": 40000, "consent": True, "terms_hash": "wrong"})
        pledge = self.pledge()
        with self.assertRaisesRegex(ValueError, "уже есть"):
            self.pledge()
        state = money.get_state(3, {})
        self.assertEqual(state["contributions"][0]["status"], "awaiting_receipt")
        self.assertEqual(state["contributions"][0]["id"], pledge)

    def test_receipt_waits_for_review_and_cannot_approve_without_bank_check(self):
        pledge = self.pledge()
        self.document(pledge)
        with self.assertRaises(PermissionError):
            money.command(3, {"action": "review", "contribution_id": pledge, "approved": True,
                              "bank_verified": True, "bank_operation": "BANK-0001"})
        with self.assertRaisesRegex(ValueError, "выпиской"):
            money.command(2, {"action": "review", "contribution_id": pledge,
                              "approved": True, "bank_verified": False,
                              "bank_operation": "BANK-0001"})
        money.command(2, {"action": "review", "contribution_id": pledge,
                          "approved": True, "bank_verified": True,
                          "bank_operation": "BANK-0001"})
        self.assertEqual(money.get_state(3, {})["contributions"][0]["status"], "approved")
        with self.assertRaises(ValueError):
            self.document(pledge)

    def test_rejected_receipt_is_replaceable_but_preserved(self):
        pledge = self.pledge()
        self.document(pledge)
        money.command(2, {"action": "review", "contribution_id": pledge,
                          "approved": False, "reason": "Неверная сумма"})
        self.assertEqual(money.get_state(3, {})["contributions"][0]["status"], "rejected")
        self.document(pledge)
        record = money.get_state(3, {})["contributions"][0]
        self.assertEqual(record["status"], "pending")
        self.assertEqual(len(record["evidence"]), 2)

    def test_cannot_download_other_players_bank_receipts(self):
        pledge = self.pledge()
        evidence = self.document(pledge)["evidence_id"]
        with self.assertRaises(PermissionError):
            money.evidence_access(4, evidence)
        self.assertTrue(money.evidence_access(3, evidence)[0].is_file())
        with self.assertRaises(PermissionError):
            money.packet(4, pledge)

    def test_refund_requires_verified_bank_operation_and_is_capped(self):
        pledge = self.pledge()
        self.document(pledge)
        money.command(2, {"action": "review", "contribution_id": pledge, "approved": True,
                          "bank_verified": True, "bank_operation": "BANK-0001"})
        with self.assertRaisesRegex(ValueError, "выпиской"):
            self.document(pledge, "refund", 2, {"amount_minor": "20000",
                          "bank_operation": "RETURN-001", "bank_verified": "false"})
        self.document(pledge, "refund", 2, {"amount_minor": "20000",
                      "bank_operation": "RETURN-001", "bank_verified": "true"})
        with self.assertRaisesRegex(ValueError, "превышает"):
            self.document(pledge, "refund", 2, {"amount_minor": "30000",
                          "bank_operation": "RETURN-002", "bank_verified": "true"})
        self.assertEqual(money.get_state(3, {})["contributions"][0]["refunded_minor"], 20000)

    def test_pdf_and_archive_keep_originals_and_purchase_document(self):
        pledge = self.pledge()
        self.document(pledge)
        money.command(2, {"action": "review", "contribution_id": pledge, "approved": True,
                          "bank_verified": True, "bank_operation": "BANK-0001"})
        self.document(0, "purchase", 1, {"amount_minor": "100000",
                        "bank_operation": "BUY-PACKAGE-001", "bank_verified": "true"})
        pdf = money.packet(3, pledge)
        self.assertTrue(pdf.startswith(b"%PDF-"))
        z = money.archive(1, {"years": "2", "collection_id": str(self.collection)})
        with zipfile.ZipFile(io.BytesIO(z)) as archive:
            self.assertIn(f"applications/{pledge}.pdf", archive.namelist())
            self.assertTrue(any(n.startswith("originals/") for n in archive.namelist()))
            self.assertTrue(any(n.startswith("purchases/") for n in archive.namelist()))
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["contributions"][0]["id"], pledge)
        with self.assertRaises(PermissionError):
            money.archive(2, {"years": "2"})

    def test_closed_collection_stops_new_pledges_but_preserves_existing_payer_proof(self):
        pledge = self.pledge()
        money.command(1, {"action": "close", "collection_id": self.collection})
        money.command(1, {"action": "toggle", "enabled": False})
        self.assertEqual(money.get_state(3, {})["contributions"][0]["id"], pledge)
        with self.assertRaises(PermissionError):
            money.get_state(4, {})
        self.assertEqual(self.document(pledge)["contribution_id"], pledge)
        with self.assertRaises(PermissionError):
            money.command(4, {"action": "pledge", "collection_id": self.collection,
                              "amount_minor": 40000, "consent": True,
                              "terms_hash": self.terms_hash})

    def test_malformed_documents_are_rejected(self):
        pledge = self.pledge()
        with self.assertRaises(ValueError):
            money.persist_evidence(3, "receipt", pledge, self.collection,
                                   b"not a receipt", "text.png", {})
        with self.assertRaises(ValueError):
            money.persist_evidence(3, "receipt", pledge, self.collection,
                                   b"%PDF-1.7 garbage", "receipt.pdf", {})


if __name__ == "__main__":
    unittest.main()
