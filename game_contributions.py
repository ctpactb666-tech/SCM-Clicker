"""SCM shared game-package contributions: bank-transfer evidence, consent and audit.

Real-world money is *never* credited to an SCM wallet here. A receipt is a
claim requiring an independent bank-statement check by staff, not proof itself.
Documents remain outside the public /assets directory.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import secrets
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web
from sqlalchemy import BigInteger, Column, Integer, String, Text, UniqueConstraint, text, func
from sqlalchemy.orm import declarative_base

from models import SessionLocal, engine

log = logging.getLogger("scm.contributions")
Base = declarative_base()
FLAG = "scm_contributions_public_enabled"
MAX_FILE = 8 * 1024 * 1024
DOC_DIR = Path(os.getenv("SCM_CONTRIBUTIONS_DIR", "/app/data/contributions")).resolve()
TERMS_LIMIT = 6000
KINDS = {"receipt", "purchase", "refund"}


class Collection(Base):
    __tablename__ = "scm_money_collections"
    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    package = Column(String(240), nullable=False)
    seller = Column(String(240), nullable=False)
    recipient = Column(String(240), nullable=False)
    currency = Column(String(3), nullable=False)
    target_minor = Column(BigInteger, nullable=False)
    terms = Column(Text, nullable=False)
    terms_hash = Column(String(64), nullable=False)
    status = Column(String(20), nullable=False, default="open")
    created_by = Column(BigInteger, nullable=False)
    created_at = Column(BigInteger, nullable=False)
    purchased_at = Column(BigInteger)
    purchase_operation = Column(String(120), unique=True)
    purchase_amount_minor = Column(BigInteger)


class Contribution(Base):
    __tablename__ = "scm_money_contributions"
    id = Column(Integer, primary_key=True)
    collection_id = Column(Integer, nullable=False, index=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    amount_minor = Column(BigInteger, nullable=False)
    accepted_terms_hash = Column(String(64), nullable=False)
    accepted_terms_at = Column(BigInteger, nullable=False)
    status = Column(String(20), nullable=False, default="awaiting_receipt")
    reviewer_id = Column(BigInteger)
    reviewed_at = Column(BigInteger)
    bank_operation = Column(String(120), unique=True)
    rejection_reason = Column(String(500))
    created_at = Column(BigInteger, nullable=False)
    __table_args__ = (UniqueConstraint("collection_id", "user_id", name="uq_money_collection_user"),)


class Evidence(Base):
    __tablename__ = "scm_money_evidence"
    id = Column(Integer, primary_key=True)
    collection_id = Column(Integer, nullable=False, index=True)
    contribution_id = Column(Integer, index=True)
    kind = Column(String(12), nullable=False)
    storage_name = Column(String(120), nullable=False, unique=True)
    mime = Column(String(40), nullable=False)
    filename = Column(String(180), nullable=False)
    size = Column(BigInteger, nullable=False)
    sha256 = Column(String(64), nullable=False)
    uploader_id = Column(BigInteger, nullable=False)
    created_at = Column(BigInteger, nullable=False)


class Refund(Base):
    __tablename__ = "scm_money_refunds"
    id = Column(Integer, primary_key=True)
    contribution_id = Column(Integer, nullable=False, index=True)
    evidence_id = Column(Integer, nullable=False)
    amount_minor = Column(BigInteger, nullable=False)
    bank_operation = Column(String(120), nullable=False, unique=True)
    recorded_by = Column(BigInteger, nullable=False)
    created_at = Column(BigInteger, nullable=False)


class Audit(Base):
    __tablename__ = "scm_money_audit"
    id = Column(Integer, primary_key=True)
    collection_id = Column(Integer, nullable=False, index=True)
    contribution_id = Column(Integer)
    actor_id = Column(BigInteger, nullable=False)
    action = Column(String(40), nullable=False)
    details = Column(Text, nullable=False)
    created_at = Column(BigInteger, nullable=False)


def init():
    DOC_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        DOC_DIR.chmod(0o700)
    Base.metadata.create_all(engine, checkfirst=True)
    from models import ReceiptApproval
    ReceiptApproval.__table__.create(engine, checkfirst=True)


def now():
    return int(time.time())


def fail(message, status=400):
    return web.json_response({"error": message}, status=status,
                             headers={"Cache-Control": "no-store"})


def principal(request):
    from clicker_api import valid_init
    user = valid_init(request.headers.get("X-Telegram-Init-Data", ""))
    if not user:
        raise web.HTTPUnauthorized(text="Требуется авторизация Telegram")
    from game_profile_access import require_primary_game_profile, require_unblocked_game_account
    uid = int(user["id"])
    with SessionLocal() as db:
        privileged = staff(db, uid)
    (require_unblocked_game_account if privileged else require_primary_game_profile)(uid)
    return uid


def staff(db, uid):
    from bank import staff_ids, ROOT_IDS
    return uid in ROOT_IDS or uid in staff_ids(db)


def director(uid):
    from bank import ROOT_IDS
    return uid in ROOT_IDS


def enabled(db):
    from models import Settings
    return db.query(Settings.value).filter_by(key=FLAG).scalar() == "1"


def require_staff(db, uid):
    if not staff(db, uid):
        raise PermissionError("Доступ только сотрудникам SCM")


def require_director(uid):
    if not director(uid):
        raise PermissionError("Доступ только суперадминистратору")


def ensure_positive(value):
    if type(value) is not int or not 1 <= value <= 10_000_000_000_00:
        raise ValueError("Укажите сумму в копейках/центах целым числом")
    return value


def string(value, maximum, minimum=1):
    if not isinstance(value, str):
        raise ValueError("Некорректный текст")
    value = value.strip()
    if not minimum <= len(value) <= maximum:
        raise ValueError("Недопустимая длина текста")
    return value


def lock(db):
    if db.get_bind().dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    else:
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": -76118314})


def audit(db, collection_id, contribution_id, uid, action, **details):
    db.add(Audit(collection_id=collection_id, contribution_id=contribution_id,
                 actor_id=uid, action=action, details=json.dumps(details, ensure_ascii=False, sort_keys=True),
                 created_at=now()))


def collection_data(row):
    return dict(id=row.id, name=row.name, package=row.package, seller=row.seller,
                recipient=row.recipient, currency=row.currency, target_minor=row.target_minor,
                terms=row.terms, terms_hash=row.terms_hash, status=row.status,
                created_at=row.created_at, purchased_at=row.purchased_at,
                purchase_operation=row.purchase_operation, purchase_amount_minor=row.purchase_amount_minor)


def transfer_details(db, contribution_id):
    event = (db.query(Audit).filter_by(contribution_id=contribution_id, action="receipt_approved")
             .order_by(Audit.id.desc()).first())
    return json.loads(event.details).get("transfer") if event else None


def collect_transfer(data, pledge):
    try:
        occurred = datetime.fromisoformat(string(data.get("occurred_at"), 32))
    except ValueError as exc:
        raise ValueError("Укажите дату и время операции с часовым поясом") from exc
    if occurred.utcoffset() is None or occurred.timestamp() > now():
        raise ValueError("Укажите фактическое время операции с часовым поясом")
    amount = ensure_positive(data.get("actual_minor"))
    if amount != pledge.amount_minor:
        raise ValueError("Сумма операции не совпадает с заявкой. Отклоните чек с указанием причины")
    return dict(occurred_at=occurred.isoformat(), actual_minor=amount,
                payer=string(data.get("payer"), 160),
                recipient=string(data.get("actual_recipient"), 240),
                comment=string(data.get("bank_comment", ""), 500, 0))


def player_profile(db, uid):
    from models import NicknameRegistry, Participant
    for model in (Participant, NicknameRegistry):
        profile = db.query(model).filter_by(user_id=uid).first()
        if profile and profile.game_nickname:
            return {"nickname": profile.game_nickname, "tag": profile.game_tag}
    return {"nickname": None, "tag": None}


def pledge_data(row, db, reveal=False):
    out = dict(id=row.id, collection_id=row.collection_id,
               amount_minor=row.amount_minor, status=row.status, user_id=row.user_id,
               accepted_terms_hash=row.accepted_terms_hash,
               accepted_terms_at=row.accepted_terms_at,
               created_at=row.created_at, reviewed_at=row.reviewed_at,
               rejection_reason=row.rejection_reason)
    if reveal:
        out["bank_operation"] = row.bank_operation
        out["reviewer_id"] = row.reviewer_id
        out["transfer"] = transfer_details(db, row.id)
    out["evidence"] = [dict(id=e.id, kind=e.kind, filename=e.filename, sha256=e.sha256,
                            created_at=e.created_at)
                       for e in db.query(Evidence).filter_by(contribution_id=row.id)
                       .order_by(Evidence.id).all()]
    refunds = db.query(Refund).filter_by(contribution_id=row.id).order_by(Refund.id).all()
    out["refunded_minor"] = sum(x.amount_minor for x in refunds)
    out["refunds"] = [dict(id=x.id, amount_minor=x.amount_minor,
                            bank_operation=x.bank_operation if reveal else None,
                            evidence_id=x.evidence_id, created_at=x.created_at)
                      for x in refunds]
    return out


def get_state(uid, data):
    with SessionLocal() as db:
        is_staff = staff(db, uid)
        is_director = director(uid)
        public = enabled(db)
        if not (public or is_staff):
            has_existing = db.query(Contribution.id).filter_by(user_id=uid).first() is not None
            if not has_existing:
                raise PermissionError("Приём взносов сейчас отключён")
        coll_id = int(data.get("collection_id") or 0)
        rows = db.query(Collection).order_by(Collection.id.desc()).limit(100).all()
        if not is_staff:
            rows = [r for r in rows if r.status == "open" or
                    db.query(Contribution.id).filter_by(collection_id=r.id, user_id=uid).first()]
        q = db.query(Contribution)
        if not is_staff:
            q = q.filter_by(user_id=uid)
        if coll_id:
            q = q.filter_by(collection_id=coll_id)
        else:
            q = q.filter(Contribution.collection_id.in_([r.id for r in rows] or [-1]))
        pledges = q.order_by(Contribution.id.desc()).limit(200).all()
        pending = db.query(Contribution.id).filter_by(status="pending").count() if is_staff else 0
        summaries = {}
        if is_staff:
            relevant = [r.id for r in rows]
            if relevant:
                totals = db.query(Contribution.collection_id, Contribution.status,
                                  func.sum(Contribution.amount_minor), func.count(Contribution.id)).filter(
                    Contribution.collection_id.in_(relevant)).group_by(
                    Contribution.collection_id, Contribution.status).all()
                for cid, state, amount, count in totals:
                    record = summaries.setdefault(str(cid), {"approved_minor": 0,
                        "pending_minor": 0, "returned_minor": 0, "contributors": 0})
                    if state == "approved":
                        record["approved_minor"] += int(amount or 0)
                        record["contributors"] += int(count or 0)
                    elif state == "pending":
                        record["pending_minor"] += int(amount or 0)
                refunds = db.query(Contribution.collection_id, func.sum(Refund.amount_minor)).join(
                    Refund, Refund.contribution_id == Contribution.id).filter(
                    Contribution.collection_id.in_(relevant)).group_by(Contribution.collection_id).all()
                for cid, amount in refunds:
                    summaries.setdefault(str(cid), {"approved_minor": 0,
                        "pending_minor": 0, "returned_minor": 0, "contributors": 0}
                    )["returned_minor"] = int(amount or 0)
        own_ids = {cid for (cid,) in db.query(Contribution.collection_id).filter_by(user_id=uid)}
        visible = []
        for row in rows:
            item = collection_data(row)
            if not is_staff:
                item.pop("purchase_operation", None)
                if row.id not in own_ids:
                    item.pop("recipient", None)
            visible.append(item)
        return dict(enabled=public, staff=is_staff, director=is_director, viewer_id=uid,
                    pending=pending, summaries=summaries,
                    collections=visible,
                    contributions=[pledge_data(r, db, is_staff or r.user_id == uid)
                                   for r in pledges])


def command(uid, data):
    if not isinstance(data, dict):
        raise ValueError("Ожидается объект")
    op = data.get("action")
    with SessionLocal() as db:
        lock(db)
        is_staff = staff(db, uid)
        if op == "toggle":
            require_director(uid)
            from models import Settings
            row = db.query(Settings).filter_by(key=FLAG).first()
            if row is None:
                row = Settings(key=FLAG, value="0")
                db.add(row)
            if type(data.get("enabled")) is not bool:
                raise ValueError("Укажите включение или отключение")
            row.value = "1" if data["enabled"] else "0"
            audit(db, 0, None, uid, "toggle", enabled=data["enabled"])
            db.commit()
            return {"ok": True}
        if op == "create":
            require_director(uid)
            terms = string(data.get("terms"), TERMS_LIMIT, 60)
            amount = ensure_positive(data.get("target_minor"))
            currency = string(data.get("currency", "RUB"), 3, 3).upper()
            if not re.fullmatch(r"[A-Z]{3}", currency):
                raise ValueError("Трёхбуквенный код валюты")
            row = Collection(name=string(data.get("name"), 120),
                             package=string(data.get("package"), 240),
                             seller=string(data.get("seller"), 240),
                             recipient=string(data.get("recipient"), 240),
                             currency=currency, target_minor=amount, terms=terms,
                             terms_hash=hashlib.sha256(terms.encode("utf-8")).hexdigest(),
                             created_by=uid, created_at=now(), status="open")
            db.add(row)
            db.flush()
            audit(db, row.id, None, uid, "collection_created", terms_hash=row.terms_hash,
                  target_minor=amount, currency=currency)
            db.commit()
            return {"ok": True, "id": row.id}
        if op == "pledge":
            if not (enabled(db) or is_staff):
                raise PermissionError("Приём взносов отключён")
            row = db.get(Collection, int(data.get("collection_id") or 0))
            if row is None or row.status != "open":
                raise ValueError("Сбор не открыт")
            amount = ensure_positive(data.get("amount_minor"))
            if data.get("terms_hash") != row.terms_hash or data.get("consent") is not True:
                raise ValueError("Необходимо подтвердить актуальные условия перед переводом")
            if db.query(Contribution.id).filter_by(collection_id=row.id, user_id=uid).first():
                raise ValueError("У вас уже есть заявка в этом сборе")
            pledge = Contribution(collection_id=row.id, user_id=uid, amount_minor=amount,
                                  accepted_terms_hash=row.terms_hash, accepted_terms_at=now(),
                                  status="awaiting_receipt", created_at=now())
            db.add(pledge)
            db.flush()
            audit(db, row.id, pledge.id, uid, "consent_and_pledge", amount_minor=amount,
                  terms_hash=row.terms_hash)
            db.commit()
            return {"ok": True, "id": pledge.id}
        if op == "review":
            require_staff(db, uid)
            pledge = db.get(Contribution, int(data.get("contribution_id") or 0))
            if pledge is None or pledge.status != "pending":
                raise ValueError("Заявка не ожидает проверки")
            approved = data.get("approved")
            if type(approved) is not bool:
                raise ValueError("Укажите решение")
            transfer = None
            approval_id = None
            if approved:
                if data.get("bank_verified") is not True:
                    raise ValueError("Сверьте платёж с банковской выпиской")
                ref = string(data.get("bank_operation"), 120, 6)
                if db.query(Contribution.id).filter_by(bank_operation=ref).first() or \
                   db.query(Refund.id).filter_by(bank_operation=ref).first() or \
                   db.query(Collection.id).filter_by(purchase_operation=ref).first():
                    raise ValueError("Этот идентификатор банковской операции уже использован")
                transfer = collect_transfer(data, pledge)
                transfer["player"] = player_profile(db, pledge.user_id)
                from receipt_discipline import record_approval
                approval_id = record_approval(db, uid, pledge.user_id, "Реестр взносов",
                                              contribution_id=pledge.id)
                pledge.bank_operation = ref
                pledge.rejection_reason = None
            else:
                pledge.rejection_reason = string(data.get("reason"), 500, 5)
            pledge.status = "approved" if approved else "rejected"
            pledge.reviewer_id = uid
            pledge.reviewed_at = now()
            audit(db, pledge.collection_id, pledge.id, uid,
                  "receipt_approved" if approved else "receipt_rejected",
                  bank_operation=pledge.bank_operation if approved else None,
                  reason=pledge.rejection_reason, transfer=transfer)
            result = {"ok": True, "approval_id": approval_id,
                      "collection_id": pledge.collection_id, "contribution_id": pledge.id}
            db.commit()
            return result
        if op == "close":
            require_director(uid)
            row = db.get(Collection, int(data.get("collection_id") or 0))
            if row is None or row.status not in ("open", "purchased"):
                raise ValueError("Сбор не может быть закрыт")
            row.status = "closed"
            audit(db, row.id, None, uid, "collection_closed")
            db.commit()
            return {"ok": True}
        raise ValueError("Неизвестная операция")


def mime_of(blob):
    if blob.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if blob.startswith(b"%PDF-"):
        return "application/pdf", ".pdf"
    raise ValueError("Поддерживаются только банковские чеки JPG, PNG или PDF")


def persist_evidence(uid, kind, contribution_id, collection_id, blob, filename, extra):
    if not blob or len(blob) > MAX_FILE:
        raise ValueError("Размер документа должен быть от 1 байта до 8 МБ")
    mime, extension = mime_of(blob)
    if mime == "application/pdf":
        from pypdf import PdfReader
        try:
            pdf = PdfReader(io.BytesIO(blob), strict=True)
            if pdf.is_encrypted or len(pdf.pages) > 25 or len(pdf.pages) == 0:
                raise ValueError("Чек PDF должен содержать 1–25 открытых страниц")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("Повреждённый или неподдерживаемый PDF") from exc
    else:
        from PIL import Image, UnidentifiedImageError
        try:
            with Image.open(io.BytesIO(blob)) as picture:
                picture.verify()
                if picture.width < 10 or picture.height < 10 or picture.width * picture.height > 20_000_000:
                    raise ValueError("Недопустимые размеры изображения чека")
        except (UnidentifiedImageError, OSError) as exc:
            raise ValueError("Файл изображения повреждён") from exc
    safe_name = re.sub(r"[^a-zA-Z0-9._ -]", "_", filename or "document")[:180]
    with SessionLocal() as db:
        lock(db)
        is_staff = staff(db, uid)
        pledge = db.get(Contribution, contribution_id) if contribution_id else None
        collection = db.get(Collection, collection_id or (pledge.collection_id if pledge else 0))
        if collection is None:
            raise ValueError("Сбор не найден")
        if kind == "receipt":
            if pledge is None or pledge.collection_id != collection.id or pledge.user_id != uid:
                raise PermissionError("Нет доступа к заявке")
            if pledge.status not in ("awaiting_receipt", "rejected"):
                raise ValueError("Чек этой заявки уже проверяется или принят")
            # Disabling new pledges must not prevent an existing payer from
            # submitting proof for a transfer already initiated.
            if collection.status not in ("open", "purchased", "closed"):
                raise ValueError("Некорректное состояние сбора")
        elif kind == "purchase":
            require_director(uid)
            if contribution_id:
                raise ValueError("Документ покупки относится ко всему сбору")
            if collection.status not in ("open", "purchased"):
                raise ValueError("Сбор уже закрыт")
            amount = ensure_positive(int(extra.get("amount_minor") or 0))
            ref = string(extra.get("bank_operation"), 120, 6)
            if extra.get("bank_verified") != "true":
                raise ValueError("Подтвердите покупку по банковской выписке или договору")
            if db.query(Collection.id).filter_by(purchase_operation=ref).first() or \
               db.query(Contribution.id).filter_by(bank_operation=ref).first() or \
               db.query(Refund.id).filter_by(bank_operation=ref).first():
                raise ValueError("Идентификатор банковской операции уже использован")
            if collection.purchase_operation:
                raise ValueError("Покупка уже подтверждена; повторная покупка требует нового сбора")
        elif kind == "refund":
            require_staff(db, uid)
            if pledge is None or pledge.collection_id != collection.id or pledge.status != "approved":
                raise ValueError("Возврат возможен только по подтверждённому взносу")
            amount = ensure_positive(int(extra.get("amount_minor") or 0))
            paid_back = sum(x.amount_minor for x in db.query(Refund).filter_by(contribution_id=pledge.id))
            if paid_back + amount > pledge.amount_minor:
                raise ValueError("Сумма возвратов превышает подтверждённый взнос")
            ref = string(extra.get("bank_operation"), 120, 6)
            if extra.get("bank_verified") != "true":
                raise ValueError("Возврат необходимо сверить с банковской выпиской")
            if db.query(Refund.id).filter_by(bank_operation=ref).first() or \
               db.query(Contribution.id).filter_by(bank_operation=ref).first() or \
               db.query(Collection.id).filter_by(purchase_operation=ref).first():
                raise ValueError("Идентификатор банковской операции уже использован")
        else:
            raise ValueError("Неизвестный тип документа")
        digest = hashlib.sha256(blob).hexdigest()
        token = secrets.token_hex(20) + extension
        path = DOC_DIR / token
        with open(path, "xb") as target:
            target.write(blob)
        if os.name == "posix":
            path.chmod(0o600)
        try:
            evidence = Evidence(collection_id=collection.id,
                                contribution_id=pledge.id if pledge else None,
                                kind=kind, filename=safe_name, storage_name=token,
                                mime=mime, size=len(blob), sha256=digest,
                                uploader_id=uid, created_at=now())
            db.add(evidence)
            db.flush()
            if kind == "receipt":
                pledge.status = "pending"
                pledge.rejection_reason = None
            if kind == "purchase":
                collection.status = "purchased"
                collection.purchased_at = now()
                collection.purchase_operation = ref
                collection.purchase_amount_minor = amount
            if kind == "refund":
                db.add(Refund(contribution_id=pledge.id, evidence_id=evidence.id,
                              amount_minor=amount, bank_operation=ref,
                              recorded_by=uid, created_at=now()))
            audit(db, collection.id, pledge.id if pledge else None, uid,
                  "evidence_" + kind, evidence_id=evidence.id, sha256=digest,
                  amount_minor=amount if kind in ("refund", "purchase") else None,
                  bank_operation=ref if kind in ("refund", "purchase") else None)
            db.commit()
            return {"ok": True, "evidence_id": evidence.id,
                    "contribution_id": pledge.id if pledge else None,
                    "collection_id": collection.id}
        except Exception:
            db.rollback()
            path.unlink(missing_ok=True)
            raise


async def upload(request):
    try:
        uid = principal(request)
        reader = await request.multipart()
        fields, blob, filename = {}, None, ""
        async for part in reader:
            if part.name == "file":
                if blob is not None:
                    raise ValueError("Только один документ за один раз")
                filename = part.filename or "document"
                content = bytearray()
                while True:
                    chunk = await part.read_chunk(size=64 * 1024)
                    if not chunk:
                        break
                    content.extend(chunk)
                    if len(content) > MAX_FILE:
                        raise ValueError("Размер документа не должен превышать 8 МБ")
                blob = bytes(content)
            elif part.name in ("kind", "contribution_id", "collection_id", "amount_minor",
                               "bank_operation", "bank_verified"):
                if part.name in fields:
                    raise ValueError("Повторяющееся поле формы")
                raw = await part.read_chunk(size=1024)
                if len(raw) > 500 or not part.at_eof():
                    raise ValueError("Слишком длинное поле формы")
                fields[part.name] = raw.decode("utf-8")
            else:
                raise ValueError("Неизвестное поле формы")
        if not blob:
            raise ValueError("Обязательно прикрепите чек")
        kind = fields.get("kind")
        if kind not in KINDS:
            raise ValueError("Неверный вид документа")
        result = await asyncio.to_thread(
            persist_evidence, uid, kind, int(fields.get("contribution_id") or 0),
            int(fields.get("collection_id") or 0), blob, filename, fields)
        if kind == "receipt":
            await notify_staff(result["collection_id"], result["contribution_id"])
        return web.json_response(result, headers={"Cache-Control": "no-store"})
    except (ValueError, TypeError) as exc:
        return fail(str(exc))
    except PermissionError as exc:
        return fail(str(exc), 403)


async def notify_staff(collection_id, contribution_id, *, approval_id=None):
    """Best-effort private message; the bank statement must still be checked."""
    token = os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        return
    try:
        from bank import ROOT_IDS, staff_ids
        from config import config
        with SessionLocal() as db:
            recipients = (list(config.ADMIN_IDS) if approval_id else
                          list(dict.fromkeys([*ROOT_IDS, *staff_ids(db)]))[:20])
        if approval_id:
            message = {
                "text": (f"SCM · Чек подтверждён\nСбор №{collection_id}, заявка №{contribution_id}.\n"
                         "Сам чек доступен в реестре взносов."),
                "reply_markup": {"inline_keyboard": [[{
                    "text": "⚠️ Сделать выговор", "callback_data": f"receipt_warning:{approval_id}",
                }]]},
            }
        else:
            message = {"text": (
                f"SCM · Новый чек для проверки\nСбор №{collection_id}, заявка №{contribution_id}.\n"
                "Принимайте только настоящий банковский чек об исполненном переводе. "
                "Картинки, переписку и скриншоты незавершённых операций отклоняйте. "
                "Сверьте зачисление в банковской выписке.")}
        import aiohttp
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as client:
            async def send(uid):
                try:
                    async with client.post("https://api.telegram.org/bot" + token + "/sendMessage",
                                           json={"chat_id": uid, **message}) as response:
                        if response.status != 200:
                            log.warning("CONTRIBUTION_NOTIFY_UNAVAILABLE: HTTP %s", response.status)
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    log.warning("CONTRIBUTION_NOTIFY_UNAVAILABLE")
            await asyncio.gather(*(send(uid) for uid in recipients))
    except Exception:
        log.exception("CONTRIBUTION_NOTIFY_FAILED")


def verified_evidence(evidence):
    """Read bounded original bytes and reject missing, replaced or altered files."""
    name = evidence.storage_name
    if not re.fullmatch(r"[0-9a-f]{40}\.(?:png|jpg|jpeg|pdf)", name or ""):
        raise ValueError(f"Недопустимое имя документа №{evidence.id}")
    path = DOC_DIR / name
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Отсутствует оригинал документа №{evidence.id}")
    try:
        with path.open("rb") as source:
            blob = source.read(MAX_FILE + 1)
    except OSError as exc:
        raise ValueError(f"Не удалось прочитать документ №{evidence.id}") from exc
    if (len(blob) > MAX_FILE or len(blob) != evidence.size or
            hashlib.sha256(blob).hexdigest() != evidence.sha256):
        raise ValueError(f"Нарушена целостность документа №{evidence.id}: SHA-256 или размер не совпадает")
    return path, blob


def evidence_access(uid, evidence_id, *, include_bytes=False):
    with SessionLocal() as db:
        row = db.get(Evidence, evidence_id)
        if row is None:
            raise ValueError("Документ не найден")
        if not staff(db, uid):
            if row.contribution_id is None:
                raise PermissionError("Нет доступа к документу покупки")
            pledge = db.get(Contribution, row.contribution_id)
            if not pledge or pledge.user_id != uid:
                raise PermissionError("Нет доступа к чужому документу")
        path, blob = verified_evidence(row)
        result = (path, row.mime, row.filename, row.sha256)
        return (*result, blob) if include_bytes else result


def pdf_font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    font = "Helvetica"
    for candidate in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                      "/usr/share/fonts/dejavu/DejaVuSans.ttf"):
        if Path(candidate).is_file():
            if "SCMDejaVu" not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont("SCMDejaVu", candidate))
            font = "SCMDejaVu"
            break
    if font == "Helvetica":
        raise RuntimeError("Не установлен шрифт DejaVu для русского PDF")
    return font


def pdf_packet(db, contribution):
    """Evidence packet: metadata + consent + images / original PDF receipts."""
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas
    from pypdf import PdfReader, PdfWriter
    font = pdf_font()
    collection = db.get(Collection, contribution.collection_id)
    buf = io.BytesIO()
    canvas = Canvas(buf, pagesize=(595, 842))
    canvas.setFont(font, 12)
    lines = [
        "SCM · Карточка денежного взноса в общий игровой пакет",
        f"Сбор: {collection.name} (№{collection.id})",
        f"Игровой пакет: {collection.package}",
        f"Продавец: {collection.seller}",
        f"Получатель: {collection.recipient}",
        f"Игрок Telegram ID: {contribution.user_id}",
        f"Взнос: {contribution.amount_minor // 100}.{contribution.amount_minor % 100:02d} {collection.currency}",
        f"Статус: {contribution.status}; ID заявки: {contribution.id}",
        f"Согласие: {contribution.accepted_terms_hash}",
        f"Согласие UTC: {datetime.fromtimestamp(contribution.accepted_terms_at, timezone.utc).isoformat()}",
        f"Проверено сотрудником ID: {contribution.reviewer_id or 'нет'}",
        f"Операция банка: {contribution.bank_operation or 'не проверена'}",
        "Условия согласия на момент заявки:",
    ]
    transfer = transfer_details(db, contribution.id)
    if transfer and transfer.get("player"):
        player = transfer["player"]
        lines[-1:-1] = [f"Игровой ник: {player['nickname'] or 'не записан'}",
                        f"Игровой тег: {player['tag'] or 'не записан'}"]
    if transfer:
        lines[-1:-1] = [
            f"Дата и время перевода: {transfer['occurred_at']}",
            f"Плательщик: {transfer['payer']}",
            f"Получатель по операции: {transfer['recipient']}",
            f"Комментарий банка: {transfer['comment'] or 'отсутствует'}",
        ]
    import textwrap
    y = 808
    if hashlib.sha256(collection.terms.encode("utf-8")).hexdigest() != contribution.accepted_terms_hash:
        raise ValueError(f"Условия согласия заявки №{contribution.id} не совпадают с сохранённым SHA-256")
    for paragraph in lines + collection.terms.splitlines():
        for line in textwrap.wrap(paragraph, 67) or [""]:
            if y < 60:
                canvas.showPage()
                canvas.setFont(font, 12)
                y = 808
            canvas.drawString(40, y, line)
            y -= 20
    for refund in db.query(Refund).filter_by(contribution_id=contribution.id).all():
        for line in [
            f"Возврат №{refund.id}: {refund.amount_minor // 100}.{refund.amount_minor % 100:02d} {collection.currency}",
            f"Банковская операция возврата: {refund.bank_operation}",
            f"Дата возврата UTC: {datetime.fromtimestamp(refund.created_at, timezone.utc).isoformat()}",
        ]:
            if y < 60:
                canvas.showPage()
                canvas.setFont(font, 12)
                y = 808
            canvas.drawString(40, y, line)
            y -= 20
    evs = db.query(Evidence).filter_by(contribution_id=contribution.id).order_by(Evidence.id).all()
    for evidence in evs:
        canvas.showPage()
        canvas.setFont(font, 12)
        y = 808
        canvas.drawString(40, y, f"Приложение №{evidence.id} · {evidence.kind}")
        canvas.setFont(font, 8)
        canvas.drawString(40, y-25, f"SHA-256: {evidence.sha256}")
        canvas.setFont(font, 12)
        if evidence.mime.startswith("image/"):
            _, blob = verified_evidence(evidence)
            picture = ImageReader(io.BytesIO(blob))
            pw, ph = picture.getSize()
            scale = min(510 / pw, 680 / ph)
            canvas.drawImage(picture, 40, 95 + (680 - ph * scale) / 2,
                             width=pw * scale, height=ph * scale, preserveAspectRatio=True)
    canvas.save()
    buf.seek(0)
    writer = PdfWriter()
    writer.append(PdfReader(buf))
    for evidence in evs:
        if evidence.mime == "application/pdf":
            _, blob = verified_evidence(evidence)
            writer.append(PdfReader(io.BytesIO(blob), strict=False),
                      import_outline=False, excluded_fields=["/Annots", "/AA", "/OpenAction"])
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def packet(uid, contribution_id):
    with SessionLocal() as db:
        pledge = db.get(Contribution, contribution_id)
        if not pledge:
            raise ValueError("Заявка не найдена")
        if not staff(db, uid) and pledge.user_id != uid:
            raise PermissionError("Нет доступа к чужой заявке")
        return pdf_packet(db, pledge)


def collection_report(db, collection, rows):
    """One payment table followed by numbered individual cards and receipts."""
    from xml.sax.saxutils import escape
    from pypdf import PdfReader, PdfWriter
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle
    from zoneinfo import ZoneInfo

    def moscow(value):
        return datetime.fromtimestamp(value, ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y %H:%M МСК")

    def currency(amount):
        return f"{amount // 100}.{amount % 100:02d} {collection.currency}"

    style = ParagraphStyle("SCM", fontName=pdf_font(), fontSize=9, leading=13, splitLongWords=True)

    def cell(value):
        return Paragraph(escape(str(value)), style)

    data = [[cell(text) for text in ("Ник / Telegram ID", "Сумма", "Дата перевода и № операции",
                                    "Плательщик / получатель", "Комментарий / приложение")]]
    for row in rows:
        transfer = transfer_details(db, row.id) or {}
        player = transfer.get("player")
        if player is None:
            player = player_profile(db, row.user_id)
            nickname = f"{player['nickname']} (текущий профиль)" if player["nickname"] else "Ник не записан"
        else:
            nickname = player["nickname"] or "Ник не записан"
        data.append([cell(text) for text in (
            f"{nickname} / {player['tag'] or '—'} / {row.user_id}",
            currency(transfer.get("actual_minor", row.amount_minor)),
            f"{transfer.get('occurred_at', 'Дата не записана')} / {row.bank_operation or '—'}",
            f"{transfer.get('payer', '—')} / {transfer.get('recipient', '—')}",
            f"{transfer.get('comment') or '—'} / карточка №{row.id}",
        )])
    table = LongTable(data, colWidths=[113, 62, 114, 118, 113], repeatRows=1)
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e4ebf3")),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#aab6c4")),
    ]))
    gross = sum(r.amount_minor for r in rows)
    refunded = int(db.query(func.coalesce(func.sum(Refund.amount_minor),0))
                   .filter(Refund.contribution_id.in_([r.id for r in rows] or [-1])).scalar() or 0)
    story = [
        cell(f"SCM · Сбор №{collection.id} · {collection.name}"),
        cell(f"Открыт {moscow(collection.created_at)} · Пакет: {collection.package}"),
        cell(f"Продавец: {collection.seller} · Получатель: {collection.recipient}"),
        cell(f"Подтверждено: {len(rows)} · Получено: {currency(gross)}"),
        cell(f"Возвращено: {currency(refunded)} · Остаток после возвратов: {currency(gross-refunded)}"),
        cell("Внутренний реестр SCM. Банковские документы приложены к карточкам."),
        Spacer(1, 12), table if rows else cell("Подтверждённых оплат пока нет."),
    ]
    summary = io.BytesIO()
    SimpleDocTemplate(summary, pagesize=(595, 842), leftMargin=32, rightMargin=32).build(story)
    writer = PdfWriter()
    writer.append(PdfReader(summary))
    for row in rows:
        writer.append(PdfReader(io.BytesIO(pdf_packet(db, row))), outline_item=f"SCM #{row.id}")
    result = io.BytesIO()
    writer.write(result)
    return result.getvalue()


def collection_reports(uid, args, single_id=None):
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    require_director(uid)
    with SessionLocal() as db:
        q = db.query(Collection)
        if single_id is not None:
            selected = q.filter_by(id=single_id).first()
            if selected is None:
                raise ValueError("Сбор не найден")
            rows = db.query(Contribution).filter_by(collection_id=single_id, status="approved")
            return collection_report(db, selected, rows.order_by(Contribution.id).all())
        zone = ZoneInfo("Europe/Moscow")
        try:
            start = datetime.strptime(args["from"], "%Y-%m-%d").replace(tzinfo=zone)
            end = datetime.strptime(args["to"], "%Y-%m-%d").replace(tzinfo=zone) + timedelta(days=1)
        except (KeyError, ValueError, OverflowError) as exc:
            raise ValueError("Укажите обе даты периода") from exc
        if start >= end:
            raise ValueError("Дата начала должна быть не позже даты окончания")
        selected = q.filter(Collection.created_at >= int(start.timestamp()),
                            Collection.created_at < int(end.timestamp())).order_by(Collection.created_at, Collection.id)
        if not selected.first():
            raise ValueError("За выбранный период сборов нет")
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zipped:
            for collection in selected.yield_per(25):
                rows = (db.query(Contribution).filter_by(collection_id=collection.id, status="approved")
                        .order_by(Contribution.id).all())
                stamp = datetime.fromtimestamp(collection.created_at, zone).strftime("%Y-%m-%d")
                zipped.writestr(f"{stamp}-SCM-{collection.id}.pdf", collection_report(db, collection, rows))
                if output.tell() > 100 * 1024 * 1024:
                    raise ValueError("Слишком большой архив: выберите более короткий период")
        return output.getvalue()


def archive(uid, args):
    require_director(uid)
    years = int(args.get("years", "1"))
    if years not in (1, 2, 3):
        raise ValueError("Архив доступен за 1, 2 или 3 года")
    today = datetime.now(timezone.utc)
    try:
        anniversary = today.replace(year=today.year - years)
    except ValueError:
        anniversary = today.replace(year=today.year - years, day=28)
    since = int(anniversary.timestamp())
    until = now() + 86400
    if args.get("from"):
        try:
            start = datetime.strptime(args["from"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise ValueError("Дата начала: формат ГГГГ-ММ-ДД") from exc
        since = max(since, int(start.timestamp()))
    if args.get("to"):
        try:
            end = datetime.strptime(args["to"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise ValueError("Дата окончания: формат ГГГГ-ММ-ДД") from exc
        until = min(until, int(end.timestamp()) + 86400)
    if since >= until:
        raise ValueError("Период архива пуст или недопустим")
    collection_id = int(args.get("collection_id") or 0)
    user_id = int(args.get("user_id") or 0)
    with SessionLocal() as db:
        q = db.query(Contribution).filter(Contribution.created_at >= since,
                                          Contribution.created_at < until)
        if collection_id:
            q = q.filter_by(collection_id=collection_id)
        if user_id:
            q = q.filter_by(user_id=user_id)
        rows = q.order_by(Contribution.id.desc()).limit(1001).all()
        if len(rows) > 1000:
            raise ValueError("В выборке более 1000 платежей; укажите более короткий период или ID сбора")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            manifest = []
            for row in rows:
                record = pledge_data(row, db, True)
                manifest.append(record)
                z.writestr(f"applications/{row.id}.pdf", pdf_packet(db, row))
                for evidence in db.query(Evidence).filter_by(contribution_id=row.id).all():
                    _, blob = verified_evidence(evidence)
                    z.writestr(f"originals/{row.id}/{evidence.id}-{evidence.storage_name}", blob)
                    if buf.tell() > 100 * 1024 * 1024:
                        raise ValueError("Слишком большой архив: уточните фильтры")
                if buf.tell() > 100 * 1024 * 1024:
                    raise ValueError("Слишком большой архив: уточните фильтры")
            collection_ids = {r.collection_id for r in rows}
            if not user_id:
                purchases = db.query(Evidence.collection_id).filter(
                    Evidence.kind == "purchase", Evidence.created_at >= since, Evidence.created_at < until)
                if collection_id:
                    purchases = purchases.filter_by(collection_id=collection_id)
                collection_ids.update(cid for (cid,) in purchases.distinct())
            # A user-specific archive must not include the entire collection's
            # private purchase document or its unrelated bank details.
            if not user_id:
                for document in db.query(Evidence).filter(Evidence.collection_id.in_(collection_ids or [-1]),
                                                          Evidence.kind == "purchase").yield_per(25):
                    _, blob = verified_evidence(document)
                    z.writestr(f"purchases/{document.collection_id}/{document.id}-{document.storage_name}", blob)
                    if buf.tell() > 100 * 1024 * 1024:
                        raise ValueError("Слишком большой архив: уточните фильтры")
            coll = db.query(Collection).filter(Collection.id.in_(collection_ids or [-1])).all()
            audit_query = db.query(Audit).filter(
                Audit.collection_id.in_(collection_ids or [-1]),
                Audit.created_at >= since, Audit.created_at < until)
            if user_id:
                audit_query = audit_query.filter(Audit.contribution_id.in_([r.id for r in rows] or [-1]))
            audit_rows = audit_query.limit(10001).all()
            if len(audit_rows) > 10000:
                raise ValueError("В журнале более 10 000 событий; сузьте период, ID сбора или пользователя")
            z.writestr("manifest.json", json.dumps({
                "generated_at_utc": datetime.now(timezone.utc).isoformat(),
                "years": years, "from_utc": since, "to_utc_exclusive": until,
                "collections": [collection_data(r) for r in coll],
                "contributions": manifest,
                "audit": [dict(collection_id=a.collection_id, contribution_id=a.contribution_id,
                               actor_id=a.actor_id, action=a.action, details=json.loads(a.details),
                               created_at=a.created_at) for a in audit_rows],
                "notice": "Документы отражают внутренний учет. Подтверждение банка проверяйте отдельно."
            }, ensure_ascii=False, indent=2))
        if buf.tell() > 100 * 1024 * 1024:
            raise ValueError("Слишком большой архив: уточните фильтры")
        return buf.getvalue()


async def state_api(req):
    uid = principal(req)
    try:
        result = get_state(uid, req.query)
        return web.json_response(result, headers={"Cache-Control": "no-store"})
    except PermissionError as exc:
        return fail(str(exc), 403)


async def action_api(req):
    uid = principal(req)
    try:
        result = command(uid, await req.json())
        approval_id = result.get("approval_id")
        if approval_id:
            await notify_staff(result["collection_id"], result["contribution_id"],
                               approval_id=approval_id)
        return web.json_response(result, headers={"Cache-Control": "no-store"})
    except PermissionError as exc:
        return fail(str(exc), 403)
    except (ValueError, TypeError) as exc:
        return fail(str(exc))


async def evidence_api(req):
    uid = principal(req)
    try:
        path, mime, filename, digest, blob = evidence_access(uid, int(req.match_info["id"]), include_bytes=True)
        response = web.Response(body=blob, headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f"attachment; filename=document-{req.match_info['id']}{path.suffix}",
            "X-Content-SHA256": digest})
        response.content_type = mime
        return response
    except PermissionError as exc:
        return fail(str(exc), 403)
    except (ValueError, TypeError) as exc:
        return fail(str(exc), 404)


async def pdf_api(req):
    uid = principal(req)
    try:
        data = packet(uid, int(req.match_info["id"]))
        return web.Response(body=data, content_type="application/pdf", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f"attachment; filename=SCM-contribution-{req.match_info['id']}.pdf"})
    except PermissionError as exc:
        return fail(str(exc), 403)
    except (ValueError, TypeError) as exc:
        return fail(str(exc), 404)


async def archive_api(req):
    uid = principal(req)
    try:
        data = archive(uid, req.query)
        return web.Response(body=data, content_type="application/zip", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": 'attachment; filename="SCM-contributions-archive.zip"'})
    except PermissionError as exc:
        return fail(str(exc), 403)
    except (ValueError, TypeError) as exc:
        return fail(str(exc))


async def collection_reports_api(req):
    uid = principal(req)
    try:
        raw_id = req.match_info.get("id")
        data = collection_reports(uid, req.query, int(raw_id) if raw_id else None)
        name = f"SCM-collection-{raw_id}.pdf" if raw_id else "SCM-collection-reports.zip"
        return web.Response(body=data, content_type="application/pdf" if raw_id else "application/zip",
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                     "Content-Disposition": f'attachment; filename="{name}"'})
    except PermissionError as exc:
        return fail(str(exc), 403)
    except (ValueError, TypeError) as exc:
        return fail(str(exc))


def install_routes(app):
    from clicker_api import _offload
    init()
    async def page(req):
        return web.FileResponse(Path(__file__).with_name("contributions.html"),
                                headers={"Cache-Control": "no-store"})
    app.router.add_get("/contributions", page)
    app.router.add_get("/api/contributions/state", _offload(state_api))
    app.router.add_post("/api/contributions/action", _offload(action_api))
    # Multipart stream belongs to aiohttp's main event loop; do not offload parser.
    app.router.add_post("/api/contributions/upload", upload)
    app.router.add_get("/api/contributions/file/{id}", _offload(evidence_api))
    app.router.add_get("/api/contributions/pdf/{id}", _offload(pdf_api))
    app.router.add_get("/api/contributions/archive", _offload(archive_api))
    app.router.add_get("/api/contributions/reports/{id}", _offload(collection_reports_api))
    app.router.add_get("/api/contributions/reports", _offload(collection_reports_api))
