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
        with self.session.begin() as db:
            db.add(models.Settings(key="dynamic_admin_ids", value="2"))
        money.command(1, {"action": "toggle", "enabled": True})
        self.terms = ("Я направляю взнос организатору для совместной покупки игрового пакета. "
                      "Зачисление подтверждается банковской выпиской. Возвраты учитываются отдельно. "
                      "Это не депозит в SCM E Банк и не покупка игровых ебалов.")
        self.collection = money.command(1, {
            "action": "create", "name": "Тестовый сбор", "package": "Игровой пакет A",
            "seller": "Продавец по договору", "recipient": "Организатор",
            "target_minor": 100000, "currency": "RUB", "terms": self.terms,
        })["id"]
        public_collection = money.get_state(3, {})["collections"][0]
        self.assertNotIn("recipient", public_collection)
        self.terms_hash = public_collection["terms_hash"]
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

    def test_multipart_upload_and_download_permissions(self):
        import asyncio
        from aiohttp import FormData, web
        from aiohttp.test_utils import TestClient, TestServer

        pledge = self.pledge()

        async def scenario():
            app = web.Application()
            app.router.add_post("/upload", money.upload)
            app.router.add_get("/file/{id}", money.evidence_api)
            async with TestClient(TestServer(app)) as client:
                form = FormData()
                form.add_field("kind", "receipt")
                form.add_field("collection_id", str(self.collection))
                form.add_field("contribution_id", str(pledge))
                form.add_field("file", self.receipt, filename="proof.png", content_type="image/png")
                uploaded = await client.post("/upload", data=form, headers={"X-Test-User": "3"})
                result = await uploaded.json()
                self.assertEqual(uploaded.status, 200, result)
                path = f"/file/{result['evidence_id']}"
                denied = await client.get(path, headers={"X-Test-User": "4"})
                self.assertEqual(denied.status, 403)
                money.init()
                opened = await client.get(path, headers={"X-Test-User": "3"})
                self.assertEqual(opened.status, 200)
                self.assertEqual(await opened.read(), self.receipt)

        with patch.object(money, "principal", lambda req: int(req.headers["X-Test-User"])), \
             patch.object(money, "notify_staff", new_callable=unittest.mock.AsyncMock):
            asyncio.run(scenario())

    def test_requires_exact_consent_before_creating_transfer_request(self):
        with self.assertRaisesRegex(ValueError, "условия"):
            money.command(3, {"action": "pledge", "collection_id": self.collection,
                              "amount_minor": 40000, "consent": True, "terms_hash": "wrong"})
        pledge = self.pledge()
        with self.assertRaisesRegex(ValueError, "уже есть"):
            self.pledge()
        state = money.get_state(3, {})
        self.assertEqual(state["contributions"][0]["status"], "awaiting_receipt")
        self.assertIn("recipient", state["collections"][0])
        self.assertEqual(state["contributions"][0]["id"], pledge)

    def test_receipt_waits_for_review_and_cannot_approve_without_bank_check(self):
        pledge = self.pledge()
        self.document(pledge)
        with self.assertRaises(PermissionError):
            money.command(3, {"action": "review", "contribution_id": pledge, "approved": True,
                              "bank_verified": True, "bank_operation": "BANK-0001",
                          "occurred_at": "2025-01-15T18:23:00+03:00", "actual_minor": 40000,
                          "payer": "Игрок", "actual_recipient": "Банк получателя",
                          "bank_comment": "Вклад в игру"})
        with self.assertRaisesRegex(ValueError, "выпиской"):
            money.command(2, {"action": "review", "contribution_id": pledge,
                              "approved": True, "bank_verified": False,
                              "bank_operation": "BANK-0001"})
        money.command(2, {"action": "review", "contribution_id": pledge,
                          "approved": True, "bank_verified": True,
                          "bank_operation": "BANK-0001",
                          "occurred_at": "2025-01-15T18:23:00+03:00", "actual_minor": 40000,
                          "payer": "Игрок", "actual_recipient": "Банк получателя",
                          "bank_comment": "Вклад в игру"})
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
                          "bank_verified": True, "bank_operation": "BANK-0001",
                          "occurred_at": "2025-01-15T18:23:00+03:00", "actual_minor": 40000,
                          "payer": "Игрок", "actual_recipient": "Банк получателя",
                          "bank_comment": "Вклад в игру"})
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
                          "bank_verified": True, "bank_operation": "BANK-0001",
                          "occurred_at": "2025-01-15T18:23:00+03:00", "actual_minor": 40000,
                          "payer": "Игрок", "actual_recipient": "Банк получателя",
                          "bank_comment": "Вклад в игру"})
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
            self.assertEqual(manifest["contributions"][0]["transfer"]["comment"], "Вклад в игру")
            from pypdf import PdfReader
            parsed = PdfReader(io.BytesIO(archive.read(f"applications/{pledge}.pdf")))
            self.assertIn("Вклад в игру", parsed.pages[0].extract_text())
        with self.assertRaises(PermissionError):
            money.archive(2, {"years": "2"})

    def test_collection_pdf_snapshots_nickname_and_archives_by_moscow_date(self):
        from datetime import datetime
        from pypdf import PdfReader
        from zoneinfo import ZoneInfo

        with self.session.begin() as db:
            db.add(models.NicknameRegistry(user_id=3, game_nickname="Старый ник", game_tag="SCM3"))
        pledge = self.pledge()
        self.document(pledge)
        money.command(2, {"action": "review", "contribution_id": pledge, "approved": True,
                          "bank_verified": True, "bank_operation": "BANK-0007",
                          "occurred_at": "2025-01-15T18:23:00+03:00", "actual_minor": 40000,
                          "payer": "Игрок", "actual_recipient": "Банк получателя",
                          "bank_comment": "Вклад в игру"})
        with self.session.begin() as db:
            db.query(models.NicknameRegistry).filter_by(user_id=3).one().game_nickname = "Новый ник"
            created_at = db.get(money.Collection, self.collection).created_at
        with self.assertRaises(PermissionError):
            money.collection_reports(2, {}, self.collection)
        report = PdfReader(io.BytesIO(money.collection_reports(1, {}, self.collection)))
        summary = report.pages[0].extract_text()
        self.assertIn("Старый ник", summary)
        self.assertNotIn("Новый ник", summary)
        self.assertIn("BANK-0007", summary)
        self.assertGreaterEqual(len(report.pages), 3)
        date = datetime.fromtimestamp(created_at, ZoneInfo("Europe/Moscow")).date().isoformat()
        zipped = money.collection_reports(1, {"from": date, "to": date})
        with zipfile.ZipFile(io.BytesIO(zipped)) as archive:
            self.assertEqual(archive.namelist(), [f"{date}-SCM-{self.collection}.pdf"])
        with self.assertRaisesRegex(ValueError, "сборов нет"):
            money.collection_reports(1, {"from": "2000-01-01", "to": "2000-01-01"})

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

    def test_modified_original_rejected_for_download_pdf_and_archive(self):
        pledge = self.pledge()
        evidence = self.document(pledge)["evidence_id"]
        path = money.evidence_access(3,evidence)[0]
        damaged = bytearray(path.read_bytes())
        damaged[-1] ^= 1
        path.write_bytes(damaged)
        for operation in (lambda: money.evidence_access(3,evidence),
                          lambda: money.packet(3,pledge),
                          lambda: money.archive(1,{"years":"1"})):
            with self.assertRaisesRegex(ValueError,"целостность"):
                operation()

    def test_missing_original_rejected_instead_of_partial_pdf(self):
        pledge = self.pledge()
        evidence = self.document(pledge)["evidence_id"]
        money.evidence_access(3,evidence)[0].unlink()
        with self.assertRaisesRegex(ValueError,"Отсутствует оригинал"):
            money.packet(3,pledge)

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
