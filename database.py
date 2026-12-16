

from sqlalchemy.orm import Session
from sqlalchemy import func
from models import SessionLocal, Participant, Settings, Statistic, ParticipationHistory,PartyEvent, PartyReport, ParticipantRole, NicknameRegistry, Backup, UserCollection, UserCollectionVote, UserCollectionParticipant, UserRatingStats, ChatMember, ChatActivityDaily, Giveaway, GiveawayParticipant, PlusPoint, PlusResetRequest, PlusWeeklyRank, SalariedAdmin
from typing import Optional, List, Dict, Tuple
from datetime import datetime, timedelta, timezone
import json
import logging
import time


logger = logging.getLogger(__name__)


class Database:
    def __init__(self):

        self.db: Session = SessionLocal()


    def __enter__(self):
        return self


    def __exit__(self, exc_type, exc_val, exc_tb):
        self.db.close()


    # ===== НЕЗАВИСИМЫЕ СБОРЫ: ИЗОЛИРОВАННОЕ ХРАНИЛИЩЕ =====
    # Не заменяет legacy Participant до переноса всех обработчиков.

    def get_collection_slot(self, slot_number: int):
        from models import CollectionSlot
        if slot_number not in (1, 2):
            raise ValueError("Допустимы только сборы №1 и №2")
        return self.db.query(CollectionSlot).filter_by(slot_number=slot_number).first()

    def is_collection_roster_open(self, slot_number: int) -> bool:
        """Read live status, bypassing the settings cache and ORM identity map."""
        if slot_number == 1:
            return self.db.query(Settings.value).filter_by(key="collection_open").scalar() == "1"
        if slot_number == 2:
            from models import CollectionSlot
            return self.db.query(CollectionSlot.status).filter_by(slot_number=2).scalar() == "open"
        raise ValueError("Выберите сбор №1 или №2")

    def get_current_collection_roster(self, slot_number: int):
        """Closed-round data stays available to backups/history, never live lists."""
        if not self.is_collection_roster_open(slot_number):
            return []
        return self.get_all_participants() if slot_number == 1 else self.get_collection_entries(2)

    @staticmethod
    def _second_entry_has_proof(entry):
        """Paid seats count only after uploading an actual proof.

        Test-mode approvals without receipts remain explicitly accepted.
        A merely selected role or a rejected proof holds no seat or tickets.
        """
        return (entry.role in ("donat", "ruby") and (
            entry.receipt_status == "approved"
            or (entry.receipt_status == "pending" and isinstance(entry.receipt_file_id, str) and bool(entry.receipt_file_id.strip()))
            or (entry.receipt_status == "not_required"
                and entry.approved_at is not None)
        ))

    @staticmethod
    def _second_topup_has_proof(topup):
        return (topup.role == "donat" and topup.status == "pending_review"
                and isinstance(topup.receipt_file_id, str) and bool(topup.receipt_file_id.strip()))

    def _second_proven_ticket_total(self, slot_id: int) -> int:
        from models import CollectionEntry, CollectionTopup
        entries = self.db.query(CollectionEntry.role, CollectionEntry.receipt_status,
            CollectionEntry.receipt_file_id, CollectionEntry.approved_at, CollectionEntry.tickets).filter(
            CollectionEntry.collection_id==slot_id, CollectionEntry.role=="donat",
            CollectionEntry.receipt_status.in_(("approved", "pending", "not_required"))).all()
        topups = self.db.query(CollectionTopup.role, CollectionTopup.status,
            CollectionTopup.receipt_file_id, CollectionTopup.quantity).filter(
            CollectionTopup.collection_id==slot_id, CollectionTopup.role=="donat",
            CollectionTopup.status=="pending_review").all()
        return (
            sum(max(0, int(e.tickets or 0)) for e in entries
                if self._second_entry_has_proof(e))
            + sum(max(0, int(t.quantity or 0)) for t in topups
                  if self._second_topup_has_proof(t))
        )

    @staticmethod
    def _second_proof_deadline_passed(created_at, now=None):
        from datetime import timedelta
        now = now or datetime.now()
        return created_at is None or created_at <= now - timedelta(minutes=5)

    def _reject_unproven_collection_two_entry(self, entry, reason: str):
        """Immediately void a late/over-capacity unproven application.

        Keep an immutable audit record. A paid/approved or uploaded proof must
        never be purged by the late-submission rejection path.
        """
        from models import CollectionEntryArchive
        if entry.receipt_status not in ("not_submitted",):
            raise ValueError("Нельзя аннулировать заявку с действующим чеком")
        self.db.add(CollectionEntryArchive(
            collection_id=entry.collection_id, user_id=entry.user_id,
            display_name=entry.display_name, username=entry.username,
            game_nickname=entry.game_nickname, game_tag=entry.game_tag,
            role=entry.role, tickets=entry.tickets,
            ruby_amount=entry.ruby_amount, total_price=entry.total_price,
            receipt_file_id=entry.receipt_file_id,
            receipt_status=entry.receipt_status, is_guest=entry.is_guest,
            joined_at=entry.joined_at, approved_at=entry.approved_at,
            outcome=reason,
        ))
        self.db.delete(entry)
        self.db.commit()

    def expire_unsubmitted_collection_two(self):
        """Remove unproven paid applications and unanswered topups after 5m.

        Archive the original selections for later disputes; never delete any
        receipt, approved payment or current guest application.
        """
        from models import CollectionEntry, CollectionEntryArchive, CollectionSlot, CollectionTopup
        now = datetime.now()
        expired_entries, expired_topups = 0, 0
        expired_profiles = []
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot).filter_by(slot_number=2)
                    .with_for_update().first())
            if slot is None:
                self.db.rollback()
                return {"entries": 0, "topups": 0, "profiles": []}
            from sqlalchemy import or_
            deadline = now - timedelta(minutes=5)
            for entry in self.db.query(CollectionEntry).filter_by(
                    collection_id=slot.id, receipt_status="not_submitted").filter(
                    CollectionEntry.role.in_(("donat", "ruby")),
                    or_(CollectionEntry.joined_at.is_(None), CollectionEntry.joined_at<=deadline)).all():
                if entry.role not in ("donat", "ruby"):
                    continue
                if not self._second_proof_deadline_passed(entry.joined_at, now):
                    continue
                self.db.add(CollectionEntryArchive(
                    collection_id=entry.collection_id,
                    user_id=entry.user_id, display_name=entry.display_name,
                    username=entry.username, game_nickname=entry.game_nickname,
                    game_tag=entry.game_tag, role=entry.role,
                    tickets=entry.tickets, ruby_amount=entry.ruby_amount,
                    total_price=entry.total_price,
                    receipt_file_id=entry.receipt_file_id,
                    receipt_status=entry.receipt_status,
                    is_guest=entry.is_guest, joined_at=entry.joined_at,
                    approved_at=entry.approved_at, outcome="receipt_timeout",
                ))
                expired_profiles.append(int(entry.user_id))
                self.db.delete(entry)
                expired_entries += 1
            for topup in self.db.query(CollectionTopup).filter_by(
                    collection_id=slot.id, status="awaiting_receipt").filter(
                    or_(CollectionTopup.created_at.is_(None), CollectionTopup.created_at<=deadline)).all():
                if self._second_proof_deadline_passed(topup.created_at, now):
                    topup.status = "expired"
                    expired_topups += 1
            if expired_entries or expired_topups:
                self.db.commit()
            else:
                self.db.rollback()
            return {"entries": expired_entries, "topups": expired_topups,
                    "profiles": expired_profiles}
        except Exception:
            self.db.rollback()
            raise

    def configure_collection_slot(self, slot_number: int, **changes):
        from models import CollectionSlot
        allowed = {"status", "mode", "chat_id", "topic_id", "announcement_message_id", "settings_json"}
        if set(changes) - allowed:
            raise ValueError("Недопустимые поля настроек сбора")
        if "status" in changes and changes["status"] not in ("closed", "draft", "open", "finished"):
            raise ValueError("Недопустимый статус сбора")
        if "settings_json" in changes:
            raw_settings = changes["settings_json"]
            if not isinstance(raw_settings, str):
                raise ValueError("Настройки сбора должны быть JSON-строкой")
            try:
                decoded_settings = json.loads(raw_settings)
            except (ValueError, TypeError) as exc:
                raise ValueError("Повреждены настройки сбора") from exc
            if not isinstance(decoded_settings, dict):
                raise ValueError("Настройки сбора должны быть объектом JSON")
        slot = self.get_collection_slot(slot_number)
        if slot is None:
            slot = CollectionSlot(slot_number=slot_number)
            self.db.add(slot)
        for field, value in changes.items():
            setattr(slot, field, value)
        self.db.commit()
        self.db.refresh(slot)
        return slot

    def maybe_draw_collection_two_guests(self):
        """Idempotent round-local guest lottery after approved paid roles fill.

        Only runs for slot 2 with auto_randomizer_enabled. Never accesses
        legacy Participants or legacy randomizer_triggered global Setting.
        """
        import random
        from models import CollectionEntry, CollectionSlot
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=2).with_for_update().first())
            if slot is None or slot.status != "open":
                self.db.rollback()
                return []
            try:
                settings = json.loads(slot.settings_json or "{}")
            except (ValueError, TypeError):
                self.db.rollback()
                return []
            if (not isinstance(settings, dict) or
                    settings.get("guest_admission_mode", "legacy") in ("e", "none") or
                     settings.get("auto_randomizer_enabled") is not True or
                    settings.get("randomizer_triggered") is True):
                self.db.rollback()
                return []
            limits = self.get_collection_two_limits()
            if not any(limits.get(role, 0) > 0 for role in ("donat", "ruby")):
                self.db.rollback()
                return []
            entries = (self.db.query(CollectionEntry)
                       .filter_by(collection_id=slot.id).all())
            for role in ("donat", "ruby"):
                if limits[role] and sum(bool(
                    e.role == role and e.approved_at is not None
                ) for e in entries) < limits[role]:
                    self.db.rollback()
                    return []
            free = limits["guest"] - sum(
                bool(e.is_guest and e.approved_at is not None) for e in entries
            )
            candidates = [
                e for e in entries if e.is_guest and e.approved_at is None
                and e.receipt_status != "rejected"
            ]
            if free <= 0 or not candidates:
                self.db.rollback()
                return []
            winners = random.sample(candidates, min(free, len(candidates)))
            for entry in winners:
                entry.approved_at = datetime.now()
                entry.receipt_status = "not_required"
            settings["randomizer_triggered"] = True
            slot.settings_json = json.dumps(settings, ensure_ascii=False)
            selected = [(e.user_id, e.game_nickname or e.display_name or
                         f"Участник {e.user_id}") for e in winners]
            self.db.commit()
            return selected
        except Exception:
            self.db.rollback()
            raise

    def convert_primary_test_to_real(self, *, android_actor, android_round):
        """Atomic primary conversion using the shared admission lock."""
        try:
            self._lock_primary_collection_capacity()
            self._android_check_receipt_admin(android_actor)
            self._android_check_round(1, android_round, required=android_actor is not None)
            if self._primary_live_setting("collection_open", "0") != "1" or self._primary_live_setting("collection_test_mode", "0") != "1":
                raise ValueError("Сбор №1 не в тестовом режиме")
            self.create_backup(label="перед переводом тестового сбора №1", _commit=False)
            rows = self.db.query(Participant).filter(Participant.role.in_([ParticipantRole.DONAT, ParticipantRole.RUBY])).all()
            def put(key, value):
                row = self.db.query(Settings).filter_by(key=key).first()
                if row is None:
                    self.db.add(Settings(key=key, value=value))
                else:
                    row.value = value
            users = []
            for p in rows:
                p.pending_role = p.role
                p.pending_tickets = p.tickets
                p.pending_ruby_amount = p.ruby_amount
                p.pending_total_price = p.total_price
                p.role = ParticipantRole.PENDING
                p.tickets = p.ruby_amount = p.total_price = 0
                p.paid = False
                p.approved_at = None
                p.receipt_status = "none"
                put(f"primary_payment_started:{p.user_id}", str(time.time()))
                users.append(p.user_id)
            put("collection_test_mode", "0")
            self._android_collection_audit(android_actor, "test_to_real", 1, 0, {"participants": len(users)})
            self.db.commit()
            return users
        except Exception:
            self.db.rollback()
            raise

    def convert_collection_two_test_to_real(self, *, android_actor=None, android_round=None):
        """Convert test signups to payment review without touching collection 1.

        Save a restorable snapshot in the same transaction. Paid-role test
        approvals are revoked until the participants submit real receipts.
        """
        from models import CollectionEntry, CollectionSlot
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=2).with_for_update().first())
            if slot is None or slot.status != "open" or slot.mode != "test":
                raise ValueError("Второй сбор сейчас не в тестовом режиме")
            if android_actor is not None:
                self._android_check_receipt_admin(android_actor)
                self._android_check_round(2, android_round, slot, required=android_actor is not None)
            self.create_collection_two_backup(
                label="перед переводом тестового сбора №2 в реальный", _commit=False
            )
            entries = (self.db.query(CollectionEntry)
                       .filter_by(collection_id=slot.id).all())
            users = []
            for entry in entries:
                if entry.role in ("donat", "ruby") and entry.receipt_status == "not_required":
                    entry.receipt_status = "not_submitted"
                    entry.approved_at = None
                    entry.joined_at = datetime.now()
                    users.append(entry.user_id)
            import json
            settings = json.loads(slot.settings_json or "{}")
            if not isinstance(settings, dict):
                raise ValueError("Повреждены настройки тестового сбора №2")
            settings["test_mode"] = False
            slot.settings_json = json.dumps(settings, ensure_ascii=False)
            slot.mode = "auto"
            if android_actor is not None:
                self._android_collection_audit(android_actor, "test_to_real", 2, 0, {"participants": len(users)})
            self.db.commit()
            return users
        except Exception:
            self.db.rollback()
            raise

    def launch_collection_two_from_wizard(self, *, mode: str, settings: dict,
                                          announcement_message_id: int, android_actor=None, android_revision=None):
        """Atomically open slot 2 with its own wizard settings.

        Never touches the legacy global Settings table or slot 1. A concurrent
        administrator can only open the same draft once (conditional UPDATE).
        Telegram publication is done separately, with compensating deletion
        if this database transition fails.
        """
        import json
        from models import CollectionSlot
        if mode not in ("auto", "manual", "test"):
            raise ValueError("Недопустимый режим сбора №2")
        if not isinstance(settings, dict):
            raise ValueError("Некорректные параметры сбора №2")
        if not isinstance(announcement_message_id, int) or announcement_message_id <= 0:
            raise ValueError("Некорректный идентификатор анонса")
        for key in ("start_time", "announcement_text", "ticket_price", "ruby_price",
                    "max_donat", "max_ruby", "max_guest"):
            if key not in settings:
                raise ValueError(f"Не заполнена настройка сбора №2: {key}")
        prices = (settings["ticket_price"], settings["ruby_price"])
        limits = (settings["max_donat"], settings["max_ruby"], settings["max_guest"])
        if any(type(p) is not int or not 1 <= p <= 1000000 for p in prices):
            raise ValueError("Некорректные тарифы сбора №2")
        if any(type(n) is not int or not 0 <= n <= 1000 for n in limits):
            raise ValueError("Некорректные лимиты сбора №2")
        import re
        if not isinstance(settings["start_time"], str) or not re.fullmatch(
                r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", settings["start_time"]):
            raise ValueError("Неправильное время начала сбора №2")
        if not isinstance(settings["announcement_text"], str) or not settings["announcement_text"].strip():
            raise ValueError("Не заполнен анонс сбора №2")
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=2).with_for_update().first())
            if slot is None or not slot.chat_id or not slot.topic_id:
                raise ValueError("Сначала привяжите топик сбора №2")
            if slot.status != "draft":
                raise ValueError("Сбор №2 не в подготовке. Завершите или создайте новый раунд")
            if android_actor is not None:
                from party_android_launch import fingerprint, validate
                self._android_check_receipt_admin(android_actor)
                if fingerprint(slot) != android_revision:
                    raise ValueError("Настройки изменились после публикации анонса")
                expected = validate(self, slot)
                expected["collector_round_token"] = str(announcement_message_id)
                if settings != expected or mode != slot.mode:
                    raise ValueError("Параметры запуска изменились")
                self._android_collection_audit(android_actor,"open_round",2,0,{"round":str(announcement_message_id)})
            from models import CollectionEntry
            if self.db.query(CollectionEntry).filter_by(collection_id=slot.id).count():
                raise ValueError("В подготовке сбора №2 остались заявки; сначала создайте новый раунд")
            updated = (self.db.query(CollectionSlot)
                       .filter_by(id=slot.id, status="draft")
                       .update({
                           "status": "open", "mode": mode,
                           "settings_json": json.dumps(settings, ensure_ascii=False),
                           "announcement_message_id": announcement_message_id,
                       }, synchronize_session=False))
            if updated != 1:
                raise ValueError("Сбор №2 уже был запущен другим администратором")
            # Commit the initial backup and the new round status together.
            # A failed snapshot must roll back the opening as well.
            self.db.expire_all()
            self.create_collection_two_backup(label="Старт сбора №2", _commit=False)
            self.db.commit()
            return self.get_collection_slot(2)
        except Exception:
            self.db.rollback()
            raise

    def set_collection_two_tariffs(self, ticket_price: int, ruby_price: int):
        """Persist validated tariffs for slot 2 without touching the legacy slot."""
        import json
        if (type(ticket_price) is not int or type(ruby_price) is not int
                or not 0 < ticket_price <= 1000000
                or not 0 < ruby_price <= 1000000):
            raise ValueError("Тарифы должны быть целыми числами от 1 до 1000000")
        slot = self.get_collection_slot(2)
        if slot is None:
            raise ValueError("Сначала настройте сбор №2")
        if slot.status == "open":
            raise ValueError("Закройте приём заявок сбора №2 перед изменением тарифов")
        settings = json.loads(slot.settings_json or "{}")
        if not isinstance(settings, dict):
            raise ValueError("Некорректные настройки сбора")
        settings["ticket_price"] = ticket_price
        settings["ruby_price"] = ruby_price
        slot.settings_json = json.dumps(settings, ensure_ascii=False)
        self.db.commit()
        return settings

    def get_collection_two_limits(self):
        """Independent slot-two maxima, with defaults from bot configuration."""
        from config import config
        defaults = {
            "donat": max(0, int(config.MAX_DONAT)),
            "ruby": max(0, int(config.MAX_RUBY)),
            "guest": max(0, int(config.MAX_GUEST)),
        }
        slot = self.get_collection_slot(2)
        if slot is None:
            return defaults
        try:
            settings = json.loads(slot.settings_json or "{}")
        except (ValueError, TypeError):
            return defaults
        if not isinstance(settings, dict):
            return defaults
        for role, field in (("donat", "max_donat"), ("ruby", "max_ruby"), ("guest", "max_guest")):
            val = settings.get(field)
            if type(val) is int and 0 <= val <= 1000:
                defaults[role] = val
        # Sponsor-only rounds allow paid-E guests, never legacy free guests.
        if (defaults["donat"] == 0 and settings.get("guest_admission_mode") != "e"
                or settings.get("guest_admission_mode") == "none"):
            defaults["guest"] = 0
        return defaults

    def get_collection_two_places(self):
        """Slot-two seat count: one sponsor takes one seat, regardless of diamonds."""
        from models import CollectionEntry, CollectionTopup
        slot = self.get_collection_slot(2)
        if slot is None:
            return None
        limits = self.get_collection_two_thresholds()
        entries = self.db.query(
            CollectionEntry.role, CollectionEntry.approved_at,
            CollectionEntry.receipt_status, CollectionEntry.receipt_file_id,
            CollectionEntry.tickets, CollectionEntry.ruby_amount,
        ).filter(CollectionEntry.collection_id == slot.id,
                 CollectionEntry.role.in_(("donat", "ruby", "guest"))).all()
        topups = self.db.query(
            CollectionTopup.role, CollectionTopup.status,
            CollectionTopup.receipt_file_id, CollectionTopup.quantity,
        ).filter(CollectionTopup.collection_id == slot.id,
                 CollectionTopup.role == "donat",
                 CollectionTopup.status == "pending_review",
                 CollectionTopup.receipt_file_id.is_not(None)).all()
        def confirmed(e):
            return (e.receipt_status == "approved" or
                    (e.approved_at is not None and e.receipt_status == "not_required"))
        def role_state(code, maximum):
            selected = [e for e in entries
                        if e.role == code and self._second_entry_has_proof(e)]
            approved = sum(confirmed(e) for e in selected)
            cap = max(0, int(limits[maximum]))
            return {"limit": cap, "occupied": len(selected), "confirmed": approved,
                    "waiting": len(selected) - approved, "free": max(0, cap-len(selected))}
        dealers = [e for e in entries if e.role == "donat"]
        sponsors = [e for e in entries if e.role == "ruby"]
        ticket_occupied = (
            sum(max(0, int(e.tickets or 0)) for e in dealers
                if self._second_entry_has_proof(e))
            + sum(max(0, int(t.quantity or 0)) for t in topups
                  if self._second_topup_has_proof(t))
        )
        ticket_approved = sum(max(0, int(e.tickets or 0)) for e in dealers
                              if confirmed(e))
        ticket_limit = max(0,int(limits["max_tickets"]))
        guests_approved = sum(e.role=="guest" and e.approved_at is not None for e in entries)
        guest_cap = max(0,int(limits["max_guest"]))
        return {
            "slot_id": slot.id, "status": slot.status, "chat_id": slot.chat_id,
            "topic_id": slot.topic_id, "donat": role_state("donat","max_donat"),
            "ruby": role_state("ruby","max_ruby"),
            "tickets": {"limit": ticket_limit,"occupied":ticket_occupied,
                        "confirmed":ticket_approved,"waiting":ticket_occupied-ticket_approved,
                        "free":max(0,ticket_limit-ticket_occupied)},
            "diamonds":{"declared":sum(max(0,int(e.ruby_amount or 0)) for e in sponsors
                                        if self._second_entry_has_proof(e)),
                        "confirmed":sum(max(0,int(e.ruby_amount or 0)) for e in sponsors if confirmed(e))},
            "guest":{"limit":guest_cap,"confirmed":guests_approved,
                     "candidates":sum(e.role=="guest" and e.approved_at is None
                         and e.receipt_status!="rejected" for e in entries),
                     "free":max(0,guest_cap-guests_approved)},
        }

    def set_collection_two_limits(self, donat: int, ruby: int, guest: int):
        if any(type(n) is not int or not 0 <= n <= 1000 for n in (donat, ruby, guest)):
            raise ValueError("Лимиты должны быть целыми числами от 0 до 1000")
        from models import CollectionSlot
        slot = self.db.query(CollectionSlot).filter_by(slot_number=2).with_for_update().first()
        if slot is None:
            raise ValueError("Сначала настройте сбор №2")
        if slot.status != "draft":
            raise ValueError("Лимиты можно менять только в подготовке сбора №2")
        try:
            settings = json.loads(slot.settings_json or "{}")
        except (ValueError, TypeError) as exc:
            raise ValueError("Повреждены настройки сбора №2") from exc
        if not isinstance(settings, dict):
            raise ValueError("Повреждены настройки сбора №2")
        from models import CollectionEntry
        existing = self.db.query(CollectionEntry).filter_by(collection_id=slot.id).all()
        if (sum(e.role == "donat" for e in existing) > donat or
                sum(e.role == "ruby" for e in existing) > ruby or
                sum(bool(e.is_guest and e.approved_at) for e in existing) > guest):
            raise ValueError("Новые лимиты меньше уже подтверждённых или занятых мест")
        settings.update(max_donat=donat, max_ruby=ruby, max_guest=guest)
        slot.settings_json = json.dumps(settings, ensure_ascii=False)
        self.db.commit()
        return self.get_collection_two_limits()

    def get_collection_two_payment(self):
        """Payment method/details belonging only to collection №2."""
        slot = self.get_collection_slot(2)
        if slot is None:
            return {"method": "", "method_name": "не указан", "details": ""}
        try:
            settings = json.loads(slot.settings_json or "{}")
        except (ValueError, TypeError) as exc:
            raise ValueError("Повреждены настройки сбора №2") from exc
        if not isinstance(settings, dict):
            raise ValueError("Повреждены настройки сбора №2")
        method = settings.get("payment_method", "")
        details = settings.get("payment_details", "")
        if not isinstance(method, str) or not isinstance(details, str):
            raise ValueError("Повреждены реквизиты сбора №2")
        from config import config
        return {
            "method": method,
            "method_name": config.PAYMENT_METHODS.get(method, method) if method else "не указан",
            "details": details,
        }

    def update_collection_two_payment(self, method: str, details: str):
        """Change only collection 2 credentials, not global legacy payment Settings."""
        if method not in ("sbp", "self_employed", "ip"):
            raise ValueError("Неизвестный способ оплаты")
        if (not isinstance(details, str) or not 3 <= len(details.strip()) <= 2000):
            raise ValueError("Укажите корректные реквизиты оплаты")
        from models import CollectionSlot
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot).filter_by(slot_number=2)
                    .with_for_update().first())
            if slot is None or slot.status not in ("draft", "open"):
                raise ValueError("Настройки сбора №2 доступны при подготовке или открытом сборе")
            try:
                settings = json.loads(slot.settings_json or "{}")
            except (ValueError, TypeError) as exc:
                raise ValueError("Повреждены настройки сбора №2") from exc
            if not isinstance(settings, dict):
                raise ValueError("Повреждены настройки сбора №2")
            settings["payment_method"] = method
            settings["payment_details"] = details.strip()
            slot.settings_json = json.dumps(settings, ensure_ascii=False)
            self.db.commit()
            return self.get_collection_two_payment()
        except Exception:
            self.db.rollback()
            raise

    def get_collection_two_thresholds(self):
        """Independent threshold view for slot 2; never read slot-1 Settings."""
        from config import config
        defaults = {
            "min_tickets": 3,
            "min_ruby": 200,
            "max_donat": max(0, int(config.MAX_DONAT)),
            "max_ruby": max(0, int(config.MAX_RUBY)),
            "max_guest": max(0, int(config.MAX_GUEST)),
            "max_tickets": max(0, int(config.MAX_DONAT)),
            "price_per_ticket": max(1, int(config.PRICE_PER_TICKET)),
        }
        slot = self.get_collection_slot(2)
        if slot is None:
            return defaults
        try:
            settings = json.loads(slot.settings_json or "{}")
        except (ValueError, TypeError) as exc:
            raise ValueError("Повреждены настройки сбора №2") from exc
        if not isinstance(settings, dict):
            raise ValueError("Повреждены настройки сбора №2")
        limits = {
            "min_tickets": (0, 1000), "min_ruby": (0, 1000),
            "max_donat": (0, 1000), "max_ruby": (0, 1000),
            "max_guest": (0, 1000), "max_tickets": (0, 1000000),
            "price_per_ticket": (1, 1000000),
        }
        for code, (lower, upper) in limits.items():
            field = "ticket_price" if code == "price_per_ticket" else code
            value = settings.get(field)
            if type(value) is int and lower <= value <= upper:
                defaults[code] = value
        if (defaults["max_donat"] == 0 and settings.get("guest_admission_mode") != "e"
                or settings.get("guest_admission_mode") == "none"):
            defaults["max_guest"] = 0
        return defaults

    def update_collection_two_threshold(self, code: str, value: int, *, android_actor=None, android_round=None, android_previous=None):
        """Atomically update only slot 2; preserve existing registrations and costs.

        Both draft and open slots can be edited. Reducing capacity below the
        number of existing applications, reserved tickets or approved guests
        is forbidden. A price change affects new registrations only.
        """
        from models import CollectionSlot, CollectionEntry
        ranges = {
            "min_tickets": (1, 1000), "min_ruby": (1, 1000),
            "max_donat": (0, 1000), "max_ruby": (0, 1000),
            "max_guest": (0, 1000), "max_tickets": (0, 1000000),
            "price_per_ticket": (1, 1000000),
        }
        if code not in ranges or type(value) is not int:
            raise ValueError("Неизвестный порог сбора №2")
        low, high = ranges[code]
        if not low <= value <= high:
            raise ValueError(f"Допустимое значение: от {low} до {high}")
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot).filter_by(slot_number=2)
                    .with_for_update().first())
            if slot is None:
                raise ValueError("Сначала привяжите топик сбора №2")
            if slot.status not in ("draft", "open"):
                raise ValueError("Настраивать пороги №2 можно в подготовке или открытом сборе")
            try:
                settings = json.loads(slot.settings_json or "{}")
            except (TypeError, ValueError) as exc:
                raise ValueError("Повреждены настройки сбора №2") from exc
            if not isinstance(settings, dict):
                raise ValueError("Повреждены настройки сбора №2")

            if android_actor is not None:
                self._android_check_receipt_admin(android_actor)
                self._android_check_round(2, android_round, slot, required=android_actor is not None)
                if slot.status != "open" or settings.get("game_invitation"):
                    raise ValueError("Сбор не открыт для изменений")
            limits = self.get_collection_two_thresholds()
            if android_actor is not None and limits[code] != android_previous:
                raise ValueError("Настройки уже изменились. Обновите экран.")
            limits[code] = value
            if limits["max_donat"] > 0:
                if limits["max_tickets"] < 1 or limits["min_tickets"] > limits["max_tickets"]:
                    raise ValueError("Минимум билетов превышает общий лимит или лимит равен нулю")

            entries = (self.db.query(CollectionEntry)
                       .filter_by(collection_id=slot.id).all())
            occupied_donat = sum(e.role == "donat" and self._second_entry_has_proof(e)
                                 for e in entries)
            occupied_ruby = sum(e.role == "ruby" and self._second_entry_has_proof(e)
                                for e in entries)
            occupied_tickets = self._second_proven_ticket_total(slot.id)
            reserved_tickets = 0
            accepted_guests = sum(bool(e.is_guest and e.approved_at) for e in entries)
            if (occupied_donat > limits["max_donat"] or
                    occupied_ruby > limits["max_ruby"] or
                    occupied_tickets + reserved_tickets > limits["max_tickets"] or
                    accepted_guests > limits["max_guest"]):
                raise ValueError("Новый лимит меньше уже занятых мест или билетов")

            field = "ticket_price" if code == "price_per_ticket" else code
            settings[field] = value
            slot.settings_json = json.dumps(settings, ensure_ascii=False)
            if android_actor is not None:
                self._android_collection_audit(android_actor, "threshold", 2, 0,
                    {"code":code,"previous":android_previous,"value":value})
            self.db.commit()
            return value
        except Exception:
            self.db.rollback()
            raise

    def set_collection_two_party_count(self, count: int) -> int:
        """Change only the second collection's public party counter.

        Unlike the legacy global counter, the slot-two value belongs to its
        settings_json. The transaction serializes edits with live registration
        and never touches participant records or collection #1.
        """
        from models import CollectionSlot
        if type(count) is not int or not 0 <= count <= 1000000:
            raise ValueError("Количество вечеринок №2 должно быть от 0 до 1000000")
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot).filter_by(slot_number=2)
                    .with_for_update().first())
            if slot is None or slot.status not in ("draft", "open"):
                raise ValueError("Счётчик сбора №2 доступен в подготовке или во время сбора")
            try:
                settings = json.loads(slot.settings_json or "{}")
            except (ValueError, TypeError) as exc:
                raise ValueError("Повреждены настройки второго сбора") from exc
            if not isinstance(settings, dict):
                raise ValueError("Повреждены настройки второго сбора")
            settings["party_count"] = count
            slot.settings_json = json.dumps(settings, ensure_ascii=False)
            self.db.commit()
            return count
        except Exception:
            self.db.rollback()
            raise

    def set_collection_two_time(self, time_hhmm: str):
        """Store display time for slot 2; does not schedule automatic opening."""
        import json
        import re
        if not isinstance(time_hhmm, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", time_hhmm):
            raise ValueError("Время должно быть в формате ЧЧ:ММ (00:00–23:59)")
        slot = self.get_collection_slot(2)
        if slot is None:
            raise ValueError("Сначала настройте сбор №2")
        try:
            settings = json.loads(slot.settings_json or "{}")
        except (ValueError, TypeError) as exc:
            raise ValueError("Некорректные настройки сбора") from exc
        if not isinstance(settings, dict):
            raise ValueError("Некорректные настройки сбора")
        old_time = settings.get("start_time")
        if isinstance(old_time, str) and old_time and old_time != time_hhmm:
            announcement = settings.get("announcement_text")
            if isinstance(announcement, str):
                settings["announcement_text"] = re.sub(
                    r"(?<!\d)" + re.escape(old_time) + r"(?!\d)",
                    time_hhmm, announcement
                )
        settings["start_time"] = time_hhmm
        # A manual time edit must not be overwritten by the next
        # automatic/manual/test wizard.
        settings["announce_override_enabled"] = True
        slot.settings_json = json.dumps(settings, ensure_ascii=False)
        self.db.commit()
        return time_hhmm

    def set_collection_two_auto_open(self, enabled: bool):
        """Explicit opt-in for automatic opening of slot 2."""
        import json
        if type(enabled) is not bool:
            raise ValueError("Некорректное значение автозапуска")
        slot = self.get_collection_slot(2)
        if slot is None:
            raise ValueError("Сначала настройте сбор №2")
        if enabled and not self.get_collection_two_time():
            raise ValueError("Сначала установите время сбора №2")
        settings = json.loads(slot.settings_json or "{}")
        if not isinstance(settings, dict):
            raise ValueError("Некорректные настройки сбора")
        settings["auto_open"] = enabled
        slot.settings_json = json.dumps(settings, ensure_ascii=False)
        self.db.commit()
        return enabled

    def get_collection_two_auto_open(self):
        import json
        slot = self.get_collection_slot(2)
        if slot is None:
            return False
        try:
            return json.loads(slot.settings_json or "{}").get("auto_open") is True
        except (ValueError, TypeError, AttributeError):
            return False

    def auto_open_collection_two_if_due(self, now):
        """Open slot 2 at its configured local minute, at most once per calendar day.

        Only prepared/draft collections can open. The compare-and-swap UPDATE
        makes the status and last-open date change in one transaction. No late
        catch-up after missed minutes, and no automatic re-open on the same day.
        Returns the (chat_id, topic_id) for a newly opened collection or None.
        """
        import re
        from models import CollectionSlot
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Нужно локальное время с указанным часовым поясом")
        slot = self.get_collection_slot(2)
        if slot is None or slot.status != "draft":
            return None
        initial_json = slot.settings_json
        try:
            settings = json.loads(initial_json or "{}")
        except (TypeError, ValueError):
            return None
        if not isinstance(settings, dict) or settings.get("auto_open") is not True:
            return None
        configured_time = settings.get("start_time")
        if not isinstance(configured_time, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", configured_time):
            return None
        local_day = now.strftime("%Y-%m-%d")
        if (now.strftime("%H:%M") != configured_time
                or settings.get("last_auto_open_date") == local_day
                or not slot.chat_id or not slot.topic_id):
            return None
        ticket, ruby = settings.get("ticket_price"), settings.get("ruby_price")
        if (type(ticket) is not int or type(ruby) is not int
                or not 0 < ticket <= 1000000 or not 0 < ruby <= 1000000):
            return None
        settings["last_auto_open_date"] = local_day
        next_json = json.dumps(settings, ensure_ascii=False)
        try:
            count = (self.db.query(CollectionSlot)
                     .filter(CollectionSlot.id == slot.id,
                             CollectionSlot.status == "draft",
                             CollectionSlot.settings_json == initial_json)
                     .update({"status": "open", "settings_json": next_json},
                             synchronize_session=False))
            if count != 1:
                self.db.rollback()
                return None
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return slot.chat_id, slot.topic_id

    def get_collection_two_announcement(self) -> str:
        """Independent text for collection №2; never use party_announce_text."""
        slot = self.get_collection_slot(2)
        if slot is None:
            return ""
        try:
            settings = json.loads(slot.settings_json or "{}")
        except (TypeError, ValueError) as exc:
            raise ValueError("Повреждены настройки анонса второго сбора") from exc
        if not isinstance(settings, dict):
            raise ValueError("Повреждены настройки анонса второго сбора")
        value = settings.get("announcement_text", "")
        return value if isinstance(value, str) else ""

    def set_collection_two_announcement(self, announcement: str, time_hhmm: str):
        """Atomically store the text and local wall-clock time only in slot 2."""
        import re
        from models import CollectionSlot
        if not isinstance(announcement, str) or not 1 <= len(announcement.strip()) <= 3000:
            raise ValueError("Анонс должен содержать от 1 до 3000 символов")
        if (not isinstance(time_hhmm, str)
                or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", time_hhmm)):
            raise ValueError("Введите время в формате ЧЧ:ММ, например 21:00")
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot).filter_by(slot_number=2)
                    .with_for_update().first())
            if slot is None or slot.status == "finished":
                raise ValueError("Сначала подготовьте второй сбор")
            settings = json.loads(slot.settings_json or "{}")
            if not isinstance(settings, dict):
                raise ValueError("Повреждены настройки второго сбора")
            settings.update(announcement_text=announcement.strip(),
                            start_time=time_hhmm,
                            announce_override_enabled=True)
            slot.settings_json = json.dumps(settings, ensure_ascii=False)
            self.db.commit()
            return time_hhmm
        except Exception:
            self.db.rollback()
            raise

    def get_collection_two_time(self):
        """Return the configured wall-clock label for slot 2, if any."""
        import json
        import re
        slot = self.get_collection_slot(2)
        if slot is None:
            return None
        try:
            value = json.loads(slot.settings_json or "{}").get("start_time")
            return value if isinstance(value, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value) else None
        except (ValueError, TypeError, AttributeError):
            return None

    def get_collection_two_tariffs(self):
        """Return tariffs only when both are valid positive integers."""
        import json
        slot = self.get_collection_slot(2)
        if slot is None:
            return None
        try:
            settings = json.loads(slot.settings_json or "{}")
            ticket = settings.get("ticket_price")
            ruby = settings.get("ruby_price")
            if (type(ticket) is int and type(ruby) is int
                    and 0 < ticket <= 1000000 and 0 < ruby <= 1000000):
                return ticket, ruby
        except (ValueError, TypeError, AttributeError):
            pass
        return None

    def get_collection_two_capacity(self) -> dict:
        """Live seat and ticket counts from uploaded proofs, slot 2 only.

        Selecting a role without an uploaded proof takes NO place or ticket.
        A submitted proof awaiting review counts until approved or rejected.
        Sponsor capacity counts PEOPLE, not diamond quantities.
        """
        from models import CollectionEntry, CollectionTopup
        slot = self.get_collection_slot(2)
        limits = self.get_collection_two_limits()
        thresholds = self.get_collection_two_thresholds()
        entries = (self.db.query(
            CollectionEntry.role, CollectionEntry.approved_at,
            CollectionEntry.receipt_status, CollectionEntry.receipt_file_id,
            CollectionEntry.tickets, CollectionEntry.ruby_amount,
        ).filter(CollectionEntry.collection_id == slot.id,
                 CollectionEntry.role.in_(("donat", "ruby", "guest"))).all()) if slot else []
        topups = (self.db.query(
            CollectionTopup.role, CollectionTopup.status,
            CollectionTopup.receipt_file_id, CollectionTopup.quantity,
        ).filter(CollectionTopup.collection_id == slot.id,
                 CollectionTopup.role == "donat",
                 CollectionTopup.status == "pending_review",
                 CollectionTopup.receipt_file_id.is_not(None)).all()) if slot else []
        roles = {}
        for role in ("donat", "ruby"):
            rows = [e for e in entries if e.role == role]
            with_proof = [e for e in rows if self._second_entry_has_proof(e)]
            confirmed = sum(e.approved_at is not None for e in with_proof)
            booked = len(with_proof)
            maximum = limits[role]
            roles[role] = {
                "limit": maximum, "occupied": booked,
                "confirmed": confirmed, "unconfirmed": booked-confirmed,
                "free": max(0, maximum-booked),
            }
        def approved(entry):
            return entry.receipt_status == "approved" or (
                entry.receipt_status == "not_required"
                and entry.approved_at is not None)
        confirmed_tickets = sum(
            max(0, int(e.tickets or 0)) for e in entries
            if e.role == "donat" and approved(e))
        tickets_waiting_check = sum(
            max(0, int(e.tickets or 0)) for e in entries
            if e.role == "donat" and self._second_entry_has_proof(e)
            and not approved(e))
        tickets_topups_waiting_check = sum(
            max(0, int(t.quantity or 0)) for t in topups
            if self._second_topup_has_proof(t))
        tickets_with_proof = (confirmed_tickets + tickets_waiting_check
                              + tickets_topups_waiting_check)
        guests_confirmed = sum(e.role == "guest" and e.approved_at is not None
                               for e in entries)
        try:
            public_settings = json.loads(slot.settings_json or "{}") if slot else {}
        except (TypeError, ValueError):
            public_settings = {}
        party_count = (public_settings.get("party_count", 0)
                       if isinstance(public_settings, dict) else 0)
        if type(party_count) is not int or party_count < 0:
            party_count = 0
        return {
            "slot": 2, "status": slot.status if slot else "not_configured",
            "party_count": party_count,
            "chat_id": slot.chat_id if slot else None,
            "topic_id": slot.topic_id if slot else None,
            "donat": roles["donat"], "ruby": roles["ruby"],
            "guest": {
                "limit": limits["guest"],
                "confirmed": guests_confirmed,
                "free": max(0,limits["guest"]-guests_confirmed),
                "candidates": sum(e.role == "guest" and e.approved_at is None
                                  and e.receipt_status != "rejected" for e in entries),
            },
            "tickets": {
                "limit": thresholds["max_tickets"],
                "registered": tickets_with_proof,
                "confirmed": confirmed_tickets,
                "pending_registrations": tickets_waiting_check,
                "pending_topups": tickets_topups_waiting_check,
                "free": max(0, thresholds["max_tickets"] - tickets_with_proof),
            },
            "diamonds_registered": sum(
                max(0, int(e.ruby_amount or 0)) for e in entries
                if e.role == "ruby" and self._second_entry_has_proof(e)
            ),
        }

    def get_collection_summary(self, slot_number: int) -> dict:
        """Collection-local counters; never mixes entries from the other slot."""
        from models import CollectionEntry
        slot = self.get_collection_slot(slot_number)
        if slot is None:
            return {"slot": slot_number, "status": "not_configured",
                    "total": 0, "dealers": 0, "sponsors": 0,
                    "guests": 0, "pending_receipts": 0, "guest_candidates": 0,
                    "final_total": 0, "final_dealers": 0,
                    "final_sponsors": 0, "final_guests": 0}
        entries = (self.db.query(CollectionEntry)
                   .filter_by(collection_id=slot.id).all())
        # Slot 2 never advertises unpaid role selections as occupied seats.
        # An uploaded proof being reviewed counts until accepted/rejected,
        # but a user with no photo does not appear in public/admin totals.
        counted = (entries if slot_number == 1 else [
            e for e in entries
            if (e.is_guest and e.approved_at is not None)
            or self._second_entry_has_proof(e)
        ])
        return {
            "slot": slot_number,
            "status": slot.status,
            "total": len(counted),
            "dealers": sum(e.role == "donat" for e in counted),
            "sponsors": sum(e.role == "ruby" for e in counted),
            "guests": sum(bool(e.is_guest and (slot_number == 1 or e.approved_at)) for e in entries),
            "guest_candidates": sum(bool(slot_number == 2 and e.is_guest and not e.approved_at and e.receipt_status != "rejected") for e in entries),
            "pending_receipts": sum(e.receipt_status == "pending" and not e.is_guest for e in entries),
            # Final roster contains *approved* applications only. Keep the legacy
            # total/dealers/sponsors counters as application counts for UI callers.
            "final_total": sum(bool(
                (e.is_guest and e.approved_at is not None) or
                (not e.is_guest and e.receipt_status == "approved")
            ) for e in entries),
            "final_dealers": sum(e.role == "donat" and e.receipt_status == "approved" for e in entries),
            "final_sponsors": sum(e.role == "ruby" and e.receipt_status == "approved" for e in entries),
            "final_guests": sum(e.role == "guest" and e.approved_at is not None for e in entries),
        }

    def change_collection_status(self, slot_number: int, new_status: str, *, android_actor=None, android_round=None, android_reason=None, refund_details=None):
        """Atomic status transition; never alters the other collection."""
        from models import CollectionSlot
        transitions = {
            "closed": {"draft"},
            "draft": {"open", "closed"},
            "open": {"finished", "closed"},
            "finished": {"draft"},
        }
        if new_status not in {"closed", "draft", "open", "finished"}:
            raise ValueError("Недопустимый статус сбора")
        if slot_number not in (1, 2):
            raise ValueError("Недопустимый номер сбора")
        try:
            # SQLite ignores SELECT FOR UPDATE. Serialize status transitions
            # with registration, guest approvals and receipt processing.
            if slot_number == 2 and self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=slot_number)
                    .with_for_update().first())
            if slot is None:
                raise ValueError("Сбор ещё не настроен")
            if android_actor is not None:
                self._android_check_receipt_admin(android_actor)
                self._android_check_round(slot_number, android_round, slot, required=android_actor is not None)
                if slot_number != 2 or slot.status != "open" or new_status not in ("closed", "finished"):
                    raise ValueError("Действие доступно только для открытого сбора №2")
                if json.loads(slot.settings_json or "{}").get("game_invitation"):
                    raise ValueError("Приглашения уже начаты. Используйте штатное завершение в Telegram.")
                self._android_collection_audit(android_actor, "cancel_round" if new_status == "closed" else "finish_round", 2, 0,
                    {"round": android_round, "reason": android_reason})
            if new_status not in transitions.get(slot.status, set()):
                raise ValueError(f"Переход {slot.status} → {new_status} запрещён")
            if new_status == "open" and (not slot.chat_id or not slot.topic_id):
                raise ValueError("Перед запуском привяжите топик сбора")
            if new_status == "open" and slot_number == 2 and not self.get_collection_two_tariffs():
                raise ValueError("Перед открытием сбора №2 настройте билеты и алмазы")
            if slot_number == 2 and new_status == "finished":
                from models import CollectionTopup
                unsettled = (self.db.query(CollectionTopup).filter_by(
                    collection_id=slot.id, status="pending_review").count())
                if unsettled:
                    raise ValueError("Проверьте ожидающие чеки докупки №2 перед завершением")
                from models import CollectionEntry
                entries = self.db.query(CollectionEntry).filter_by(collection_id=slot.id).all()
                if any(e.receipt_status == "pending" and e.receipt_file_id for e in entries):
                    raise ValueError("Проверьте все ожидающие чеки сбора №2 перед завершением")
                eligible = [e for e in entries if (
                    (e.role == "guest" and e.is_guest
                     and e.approved_at is not None
                     and e.receipt_status != "rejected")
                    or (e.role in ("donat", "ruby") and
                        (e.receipt_status == "approved" or
                         (slot.mode == "test" and e.receipt_status == "not_required"
                          and e.approved_at is not None)))
                )]
                if not eligible:
                    raise ValueError("Нельзя завершить сбор №2 без подтверждённых участников. Для отмены выберите закрытие.")
                # The exact same transaction archives and finishes this round.
                # Status open -> finished is a one-time transition, so the
                # guests and paid roles cannot be credited twice by callbacks.
                # Test collections never contribute to the public rating.
                if slot.mode != "test":
                    role_map = {
                        "donat": ParticipantRole.DONAT,
                        "ruby": ParticipantRole.RUBY,
                        "guest": ParticipantRole.GUEST,
                    }
                    for e in sorted(eligible, key=lambda item: item.user_id):
                        if e.role not in role_map:
                            continue
                        self._stage_completed_rating_credit(
                            e.user_id, e.display_name, e.username, role_map[e.role],
                            tickets=e.tickets, ruby_amount=e.ruby_amount)
            if slot_number == 2 and (
                    new_status in ("closed", "finished") or
                    (new_status == "draft" and slot.status in ("closed", "finished"))):
                self.create_collection_two_backup(
                    label=f"перед {new_status} {datetime.now():%Y-%m-%d %H:%M:%S}",
                    _commit=False,
                )
                if new_status == "closed" and slot.status == "open":
                    self._refund_cancelled_guest_payments(2, details=refund_details)
                self._clear_guest_payment_links(2)
                self._archive_clear_collection_two(slot, new_status if new_status != "draft" else slot.status)
            if slot_number == 2 and new_status in ("closed", "finished", "draft"):
                from models import CollectionTopup
                # Never allow old-round offer links to affect a later round.
                (self.db.query(CollectionTopup)
                 .filter_by(collection_id=slot.id)
                 .filter(CollectionTopup.status.in_(("awaiting_receipt", "pending_review")))
                 .update({"status": "expired"}, synchronize_session=False))
            slot.status = new_status
            self.db.commit()
            self.db.refresh(slot)
            return slot
        except Exception:
            self.db.rollback()
            raise

    def _archive_clear_collection_two(self, slot, outcome):
        """Caller holds the collection lock and saved its full backup."""
        from models import CollectionEntry, CollectionEntryArchive, CollectionTopup
        from party_android_recovery_barrier import BARRIERS, WriteBarrierError
        if self.db.execute(BARRIERS.select().limit(1)).first():
            raise WriteBarrierError("account_frozen")
        self._guard_migration_wallet(*(uid for uid, in self.db.query(CollectionEntry.user_id).filter_by(collection_id=slot.id).all()),
                                     *(uid for uid, in self.db.query(CollectionTopup.user_id).filter_by(collection_id=slot.id).all()))
        if outcome=="finished" and slot.mode!="test":
            from party_android_shortlists import stage
            stage(self,2,slot)
        self._clear_guest_payment_links(2)
        entries = self.db.query(CollectionEntry).filter_by(collection_id=slot.id).all()
        fields = ("collection_id", "user_id", "display_name", "username",
                  "game_nickname", "game_tag", "role", "tickets", "ruby_amount",
                  "total_price", "receipt_file_id", "receipt_status", "is_guest",
                  "joined_at", "approved_at")
        for entry in entries:
            self.db.add(CollectionEntryArchive(
                **{key: getattr(entry, key) for key in fields}, outcome=outcome))
            self.db.delete(entry)
        self.db.flush()
        return len(entries)

    def cleanup_closed_collection_two(self):
        """Repair old closed/finished rounds once, without touching an open round."""
        from models import CollectionSlot, CollectionEntry, CollectionTopup
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = self.db.query(CollectionSlot).filter_by(slot_number=2).with_for_update().first()
            if slot is None or slot.status not in ("closed", "finished"):
                self.db.rollback()
                return 0
            if not self.db.query(CollectionEntry.id).filter_by(collection_id=slot.id).first():
                self.db.rollback()
                return 0
            self.create_collection_two_backup(label="Очистка остатков закрытого сбора №2", _commit=False)
            count = self._archive_clear_collection_two(slot, slot.status)
            self.db.query(CollectionTopup).filter_by(collection_id=slot.id).filter(
                CollectionTopup.status.in_(("awaiting_receipt", "pending_review"))
            ).update({"status": "expired"}, synchronize_session=False)
            self.db.commit()
            return count
        except Exception:
            self.db.rollback()
            raise

    def open_primary_round(self, *, new_round=True):
        """Open/reset lifecycle markers in one transaction, preserving backup-resume markers."""
        try:
            self._lock_primary_collection_capacity()
            values = {"collection_open": "1"}
            if new_round:
                values.update(rating_primary_round_counted="0", collection_test_mode="0",
                              collection_1_game_invitation="{}",
                              collection_1_game_invite_published_token="")
            for key, value in values.items():
                row = self.db.query(Settings).filter_by(key=key).first()
                if row is None:
                    self.db.add(Settings(key=key, value=value))
                else:
                    row.value = value
            self.db.commit()
            for key in values:
                Database._settings_cache.pop(key, None)
        except Exception:
            self.db.rollback()
            raise

    def _stage_primary_round_close(self):
        """Caller holds the primary admission lock; commit is owned by caller."""
        from party_android_recovery_barrier import BARRIERS, WriteBarrierError
        if self.db.execute(BARRIERS.select().limit(1)).first():
            raise WriteBarrierError("account_frozen")
        self._guard_migration_wallet(*(uid for uid, in self.db.query(Participant.user_id).all()))
        from party_android_shortlists import stage
        if self._primary_live_setting("rating_primary_round_counted","0")=="1" and self._primary_live_setting("collection_test_mode","0")!="1":
            stage(self,1)
        self.create_backup("Перед очисткой текущего состава сбора №1", _commit=False)
        self._clear_guest_payment_links(1)
        self.db.query(Participant).update({
            "role": ParticipantRole.PENDING, "tickets": 0, "ruby_amount": 0,
            "total_price": 0, "paid": False, "is_guest": False, "guest_via_plus": False,
            "approved_at": None, "invite_sent": False, "meeting_confirmed": False,
            "pending_role": None, "pending_tickets": 0, "pending_ruby_amount": 0,
            "pending_total_price": 0, "receipt_file_id": None,
            "receipt_status": "none", "receipt_admin_messages": None,
        }, synchronize_session=False)
        for key, value in (("collection_open", "0"), ("plus_guest_extra_slots", "0")):
            setting = self.db.query(Settings).filter_by(key=key).first()
            if setting is None:
                self.db.add(Settings(key=key, value=value))
            else:
                setting.value = value
        self.db.query(Settings).filter(
            Settings.key.like("primary_payment_started:%") |
            Settings.key.like("primary_receipt_token:%") |
            Settings.key.like("scm_transfer_pending_receipt:1:%")
        ).delete(synchronize_session=False)
        self.db.query(Statistic).delete()
        for key in ("collection_open", "plus_guest_extra_slots"):
            Database._settings_cache.pop(key, None)

    def close_primary_round(self, *, only_if_closed=False, refund_cancelled=False, android_actor=None, android_round=None, android_reason=None, refund_details=None):
        """Snapshot and clear all round-specific fields atomically; keep profiles/balances."""
        try:
            self._lock_primary_collection_capacity()
            if android_actor is not None:
                self._android_check_receipt_admin(android_actor)
                self._android_check_round(1, android_round, required=android_actor is not None)
                if not refund_cancelled or only_if_closed or not self.is_collection_roster_open(1):
                    raise ValueError("Отмена доступна только для открытого сбора №1")
                if (self._primary_live_setting("rating_primary_round_counted", "0") == "1" or
                    self._primary_live_setting("collection_1_game_invite_published_token", "") == android_round or
                    json.loads(self._primary_live_setting("collection_1_game_invitation", "{}"))):
                    raise ValueError("Сбор уже завершён или приглашения начаты. Используйте штатное завершение в Telegram.")
                self._android_collection_audit(android_actor, "cancel_round", 1, 0,
                    {"round": android_round, "reason": android_reason})
            if only_if_closed and self._primary_live_setting("collection_open", "0") == "1":
                self.db.rollback()
                return 0
            rows = self.get_all_participants()
            count = sum(bool(p.role != ParticipantRole.PENDING or p.pending_role or
                             p.receipt_file_id or p.is_guest or p.paid or p.tickets or p.ruby_amount or
                             p.receipt_status not in (None, "none") or p.pending_tickets or
                             p.pending_ruby_amount or p.pending_total_price or p.invite_sent or
                             p.meeting_confirmed or p.guest_via_plus)
                        for p in rows)
            if only_if_closed and not count:
                self.db.rollback()
                return 0
            if refund_cancelled and self._primary_live_setting("rating_primary_round_counted", "0") != "1":
                self._refund_cancelled_guest_payments(1, details=refund_details)
            self._stage_primary_round_close()
            self.db.commit()
            self.db.expire_all()
            Database._settings_cache.pop("collection_open", None)
            Database._settings_cache.pop("plus_guest_extra_slots", None)
            return count
        except Exception:
            self.db.rollback()
            raise

    def get_collection_entries(self, slot_number: int, *, receipt_statuses=None):
        from models import CollectionEntry
        slot = self.get_collection_slot(slot_number)
        if slot is None:
            return []
        query = self.db.query(CollectionEntry).filter_by(collection_id=slot.id)
        if receipt_statuses is not None:
            query = query.filter(CollectionEntry.receipt_status.in_(receipt_statuses),
                                 CollectionEntry.receipt_file_id.is_not(None))
        return (query.order_by(CollectionEntry.approved_at.is_(None),
                          CollectionEntry.approved_at, CollectionEntry.id).all())

    def get_collection_two_invite_recipients(self, exclude_id=None):
        """Only approved participants from slot 2, never legacy eligible participants."""
        slot = self.get_collection_slot(2)
        if slot is None or slot.status != "open":
            return []
        rows = self.get_collection_entries(2)
        return [
            e for e in rows
            if e.user_id != exclude_id and e.approved_at is not None
            and (
                (e.is_guest and e.role == "guest" and e.receipt_status != "rejected")
                or (
                    e.role in ("donat", "ruby")
                    and (
                        e.receipt_status == "approved"
                        or (slot.mode == "test" and e.receipt_status == "not_required")
                    )
                )
            )
        ]

    def _lock_collection_two_invitation(self):
        """Serialize the invitation outbox on PostgreSQL and SQLite."""
        from models import CollectionSlot
        if self.db.get_bind().dialect.name == "sqlite":
            from sqlalchemy import text
            self.db.execute(text("BEGIN IMMEDIATE"))
        slot = (self.db.query(CollectionSlot)
                .filter_by(slot_number=2).with_for_update().first())
        if slot is None or slot.status != "open":
            raise ValueError("Приглашения доступны только для открытого сбора №2")
        settings = json.loads(slot.settings_json or "{}")
        if not isinstance(settings, dict):
            raise ValueError("Повреждены настройки второго сбора")
        return slot, settings

    def start_collection_two_game_invites(self, collector: dict):
        """Persist a round-local recipient snapshot; resumes may retry explicitly failed IDs.

        Successful and failed attempts are recorded independently. Marking an
        attempt BEFORE Telegram send guarantees a repeated callback will not
        dispatch the same recipient again; after a crash, unresolved attempts
        require manual verification rather than risking a duplicate.
        """
        if (not isinstance(collector, dict) or not collector.get("name")
                or not collector.get("tag")):
            raise ValueError("Выберите собирателя с игровым ником и тегом")
        identity = {
            "user_id": int(collector.get("user_id") or 0),
            "name": str(collector.get("name") or "")[:255],
            "username": str(collector.get("username") or "")[:255],
            "nick": str(collector.get("nick") or "")[:100],
            "tag": str(collector.get("tag") or "")[:100],
        }
        try:
            slot, settings = self._lock_collection_two_invitation()
            batch = settings.get("game_invitation")
            if batch is None:
                recipients = [
                    e.user_id for e in self.get_collection_two_invite_recipients(
                        identity["user_id"] if identity["user_id"] > 0 else None
                    )
                ]
                if not recipients:
                    raise ValueError("Во втором сборе нет подтверждённых участников для приглашения")
                batch = {
                    "collector": identity,
                    "recipients": recipients,
                    "attempted": [],
                    "delivered": [],
                    "failed": [],
                    "skipped": [uid for uid in recipients if uid < 0 and not self._valid_collection_profile_id(uid)],
                    "group_attempted": False,
                    "group_message_id": None,
                    "started_at": datetime.now().isoformat(),
                }
                settings["game_invitation"] = batch
                slot.settings_json = json.dumps(settings, ensure_ascii=False)
                self.db.commit()
            elif not isinstance(batch, dict) or batch.get("collector") != identity:
                raise ValueError(
                    "Приглашения сбора №2 уже начаты с другим собирателем. "
                    "Повторная рассылка заблокирована."
                )
            else:
                # Reuse the existing round snapshot without leaving an open
                # SQLite BEGIN IMMEDIATE transaction after a read-only resume.
                skipped = [uid for uid in batch["recipients"] if uid < 0 and not self._valid_collection_profile_id(uid) and uid not in batch["attempted"]]
                if batch.get("skipped", []) != skipped:
                    batch["skipped"] = skipped
                    slot.settings_json = json.dumps(settings, ensure_ascii=False)
                    self.db.commit()
                else:
                    self.db.rollback()
            return batch
        except Exception:
            self.db.rollback()
            raise

    def mark_collection_two_invite_attempt(self, user_id: int, *, result=None):
        """Atomic per-user claim or completion; never modifies slot 1."""
        # Negative profile IDs represent a verified second game profile.
        # Telegram delivery uses abs(profile_id), but the outbox must retain
        # the signed game-profile ID so one person can receive both profiles'
        # separate invitations without lost or duplicated claims.
        if type(user_id) is not int or not 0 < abs(user_id) < (1 << 63):
            raise ValueError("Неверный получатель приглашения")
        if result not in (None, True, False):
            raise ValueError("Неверный результат отправки")
        try:
            slot, settings = self._lock_collection_two_invitation()
            # Validate negative IDs only *after* acquiring the SQLite writer
            # lock; an earlier ORM lookup could start a read transaction and
            # break BEGIN IMMEDIATE on SQLite.
            if not self._valid_collection_profile_id(user_id):
                raise ValueError("Неверный получатель приглашения")
            batch = settings.get("game_invitation")
            if not isinstance(batch, dict) or user_id not in batch.get("recipients", []):
                raise ValueError("Получатель отсутствует в рассылке")
            attempted = batch["attempted"]
            if result is None:
                if user_id in batch["delivered"] or (user_id in attempted and user_id not in batch["failed"]):
                    self.db.rollback()
                    return False
                if user_id in batch["failed"]:
                    batch["failed"].remove(user_id)
                if user_id not in attempted:
                    attempted.append(user_id)
            else:
                if user_id not in attempted:
                    raise ValueError("Сначала зарезервируйте отправку")
                if user_id in batch["delivered"] or user_id in batch["failed"]:
                    self.db.rollback()
                    return False
                batch["delivered" if result else "failed"].append(user_id)
            slot.settings_json = json.dumps(settings, ensure_ascii=False)
            self.db.commit()
            return True
        except Exception:
            self.db.rollback()
            raise

    def claim_collection_two_game_post(self):
        """Publish game-entry button to topic №2 at most once per round."""
        try:
            slot, settings = self._lock_collection_two_invitation()
            batch = settings.get("game_invitation")
            if not isinstance(batch, dict):
                raise ValueError("Сначала разошлите приглашения участникам №2")
            if batch.get("group_attempted"):
                self.db.rollback()
                return None
            resolved = set(batch.get("delivered", [])) | set(batch.get("failed", [])) | set(batch.get("skipped", []))
            if resolved != set(batch.get("recipients", [])):
                raise ValueError(
                    "Не все приглашения завершены. Проверьте недоставленные "
                    "и незавершённые попытки перед публикацией."
                )
            batch["group_attempted"] = True
            slot.settings_json = json.dumps(settings, ensure_ascii=False)
            self.db.commit()
            return slot.chat_id, slot.topic_id, batch
        except Exception:
            self.db.rollback()
            raise

    def record_collection_two_game_post(self, message_id: int):
        if type(message_id) is not int or message_id <= 0:
            raise ValueError("Неверный ID сообщения в топике")
        try:
            slot, settings = self._lock_collection_two_invitation()
            batch = settings.get("game_invitation")
            if not isinstance(batch, dict) or not batch.get("group_attempted"):
                raise ValueError("Публикация приглашения не была запрошена")
            batch["group_message_id"] = message_id
            batch["group_posted_at"] = datetime.now(timezone.utc).isoformat()
            slot.settings_json = json.dumps(settings, ensure_ascii=False)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def finish_collection_two_after_invite_if_due(self, *, now=None, delay_seconds=300):
        """Five-minute auto-finish for ONLY the launched second-collection round.

        The posted game-entry message is the clock source, not the separately
        configured start time. Database locking, the backup, and status change
        happen in one transaction. Incomplete payments delay finalization,
        rather than discarding pending receipts.
        """
        from models import CollectionEntry, CollectionSlot, CollectionTopup
        if type(delay_seconds) is not int or delay_seconds < 0:
            raise ValueError("Некорректная задержка закрытия")
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ValueError("Требуется время с часовым поясом")
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=2).with_for_update().first())
            if slot is None or slot.status != "open":
                self.db.rollback()
                return None
            settings = json.loads(slot.settings_json or "{}")
            if not isinstance(settings, dict):
                raise ValueError("Повреждены настройки второго сбора")
            batch = settings.get("game_invitation")
            if not isinstance(batch, dict) or not batch.get("group_message_id"):
                self.db.rollback()
                return None
            raw = batch.get("group_posted_at")
            if not isinstance(raw, str):
                self.db.rollback()
                return None
            posted = datetime.fromisoformat(raw)
            if posted.tzinfo is None:
                raise ValueError("Время приглашения без часового пояса")
            if now.astimezone(timezone.utc) < posted.astimezone(timezone.utc) + timedelta(seconds=delay_seconds):
                self.db.rollback()
                return None
            entries = (self.db.query(CollectionEntry)
                       .filter_by(collection_id=slot.id).all())
            if slot.mode == "test":
                new_status = "closed"
            else:
                # Parity with manual finish: do not discard a paid topup that
                # admins have not yet approved or rejected. It remains reviewable
                # until a decision is recorded, including after a bot restart.
                pending_topups = (self.db.query(CollectionTopup)
                                  .filter_by(collection_id=slot.id, status="pending_review")
                                  .count())
                if pending_topups:
                    self.db.rollback()
                    return None
                if any(e.receipt_status == "pending" and e.receipt_file_id for e in entries):
                    self.db.rollback()
                    return None
                if not any(
                    (e.is_guest and e.approved_at is not None) or
                    (not e.is_guest and e.receipt_status == "approved")
                    for e in entries
                ):
                    self.db.rollback()
                    return None
                new_status = "finished"
                # Match manual open -> finished rating accounting. The
                # five-minute auto-finish previously bypassed it entirely.
                # This runs only while slot.status == open, under the row lock;
                # ratings, archive and status commit in a single transaction.
                for e in sorted(entries, key=lambda item: item.user_id):
                    approved_guest = (
                        e.role == "guest" and e.is_guest
                        and e.approved_at is not None
                        and e.receipt_status != "rejected"
                    )
                    approved_paid = (
                        e.role in ("donat", "ruby")
                        and e.receipt_status == "approved"
                    )
                    if not (approved_guest or approved_paid):
                        continue
                    role = {
                        "guest": ParticipantRole.GUEST,
                        "donat": ParticipantRole.DONAT,
                        "ruby": ParticipantRole.RUBY,
                    }[e.role]
                    self._stage_completed_rating_credit(
                        e.user_id, e.display_name, e.username, role,
                        tickets=e.tickets, ruby_amount=e.ruby_amount)
            self.create_collection_two_backup(
                label="Авто: перед завершением через 5 мин после приглашения в игру",
                _commit=False,
            )
            # Never carry over unfinished offers into the following round.
            # Pending review is blocked above for real sessions; test offers
            # and unsubmitted offers become expired after the final backup.
            (self.db.query(CollectionTopup)
             .filter_by(collection_id=slot.id)
             .filter(CollectionTopup.status.in_(("awaiting_receipt", "pending_review")))
             .update({"status": "expired"}, synchronize_session=False))
            self._archive_clear_collection_two(slot, new_status)
            slot.status = new_status
            batch["auto_finished_at"] = now.astimezone(timezone.utc).isoformat()
            slot.settings_json = json.dumps(settings, ensure_ascii=False)
            topic = (slot.chat_id, slot.topic_id)
            self.db.commit()
            return {"status": new_status, "chat_id": topic[0], "topic_id": topic[1]}
        except Exception:
            self.db.rollback()
            raise

    def get_collection_two_archive(self, limit: int = 50):
        """Inspect archived rounds without exposing them as current participants."""
        from models import CollectionEntryArchive
        limit = max(1, min(200, int(limit)))
        return (self.db.query(CollectionEntryArchive)
                .order_by(CollectionEntryArchive.id.desc())
                .limit(limit).all())

    def _valid_collection_profile_id(self, user_id: int) -> bool:
        """Accept real Telegram ID or its registered secondary-game-profile ID."""
        if type(user_id) is not int or not 0 < abs(user_id) < (1 << 63):
            return False
        if user_id > 0:
            return True
        return abs(user_id) >= 1_000_000 and self.get_second_profile(-user_id) is not None

    def get_collection_entry(self, slot_number: int, user_id: int):
        from models import CollectionEntry
        slot = self.get_collection_slot(slot_number)
        if slot is None:
            return None
        return (self.db.query(CollectionEntry)
                .filter_by(collection_id=slot.id, user_id=user_id).first())

    def get_collection_two_receipt_review(self, entry):
        """Only reuse discipline links for the exact approved receipt and decision."""
        if entry is None or entry.receipt_status != 'approved' or not entry.approved_at:
            return None
        from hashlib import sha256
        raw = self.db.query(Settings.value).filter_by(key=f'scm2_review:{entry.user_id}').scalar()
        try:
            review = json.loads(raw or '{}')
            if (review.get('entry_id') != entry.id or review.get('approved_at') != entry.approved_at.isoformat()
                    or review.get('proof') != sha256(entry.receipt_file_id.encode('utf-8')).hexdigest()):
                return None
            approval_id = review.get('approval_id')
            actor = review.get('actor')
            if approval_id is not None:
                from models import ReceiptApproval
                approval = self.db.get(ReceiptApproval, approval_id)
                if approval is None or approval.player_id != entry.user_id or approval.admin_id != actor or approval.source != 'Сбор №2':
                    return None
            return review
        except (ValueError, TypeError, AttributeError):
            return None

    def transfer_approved_collection_two_to_second_profile(
            self, real_user_id: int, expected_entry_id: int) -> dict:
        """Superadmin-confirmed correction of a wrongly attributed slot-2 receipt.

        Never creates a new purchase or repeats receipt approval. Atomic across
        current entry, its topups and the immutable correction audit snapshot.
        """
        from models import CollectionSlot, CollectionEntry, CollectionTopup, CollectionEntryArchive
        if (type(real_user_id) is not int or real_user_id < 1_000_000
                or type(expected_entry_id) is not int or expected_entry_id <= 0):
            raise ValueError("Некорректный ID для переноса игрового профиля")
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=2).with_for_update().first())
            if slot is None or slot.status not in ("open", "closed"):
                raise ValueError("Коррекция возможна только для текущего незавершённого сбора №2")
            second = self.get_second_profile(real_user_id)
            if second is None or not (second.game_nickname or "").strip() or not (second.game_tag or "").strip():
                raise ValueError("Дополнительный игровой профиль с ником и тегом не найден")
            source = (self.db.query(CollectionEntry)
                      .filter_by(collection_id=slot.id, user_id=real_user_id)
                      .with_for_update().first())
            if source is None or source.id != expected_entry_id:
                raise ValueError("Исходная заявка изменена. Откройте проверку переноса заново")
            if source.receipt_status != "approved" or source.approved_at is None:
                raise ValueError("Перенос допускается только для уже подтверждённой заявки")
            if (self.db.query(CollectionEntry)
                    .filter_by(collection_id=slot.id, user_id=-real_user_id)
                    .first()) is not None:
                raise ValueError("У второго профиля уже есть заявка в сбор №2. Автоматически объединять их нельзя")

            # Audit records the exact original primary-profile allocation.
            self.db.add(CollectionEntryArchive(
                collection_id=slot.id, user_id=source.user_id,
                display_name=source.display_name, username=source.username,
                game_nickname=source.game_nickname, game_tag=source.game_tag,
                role=source.role, tickets=source.tickets,
                ruby_amount=source.ruby_amount, total_price=source.total_price,
                receipt_file_id=source.receipt_file_id,
                receipt_status=source.receipt_status, is_guest=source.is_guest,
                joined_at=source.joined_at, approved_at=source.approved_at,
                outcome="corrected_to_second_profile",
            ))
            old_id, new_id = source.user_id, -real_user_id
            topups = (self.db.query(CollectionTopup)
                      .filter_by(collection_id=slot.id, user_id=old_id)
                      .with_for_update().all())
            if any(t.status in ("awaiting_receipt", "pending_review") for t in topups):
                raise ValueError(
                    "Есть незавершённые докупки. Сначала обработайте их чеки."
                )
            for topup in topups:
                topup.user_id = new_id
            moved_topups = len(topups)
            source.user_id = new_id
            source.display_name = str(second.name or source.display_name or "")[:255]
            source.username = str(second.username or source.username or "")[:255]
            source.game_nickname = str(second.game_nickname)[:100]
            source.game_tag = str(second.game_tag)[:50]
            result = {
                "entry_id": source.id, "old_profile_id": old_id,
                "new_profile_id": new_id, "role": source.role,
                "tickets": int(source.tickets or 0),
                "diamonds": int(source.ruby_amount or 0),
                "receipt_status": source.receipt_status,
                "game_nickname": source.game_nickname,
                "game_tag": source.game_tag,
                "moved_topups": int(moved_topups),
            }
            self.db.commit()
            return result
        except Exception:
            self.db.rollback()
            raise

    def upsert_collection_entry(self, slot_number: int, user_id: int, **changes):
        from models import CollectionEntry
        allowed = {"role", "tickets", "ruby_amount", "total_price",
                   "receipt_file_id", "receipt_status", "is_guest", "approved_at"}
        if set(changes) - allowed:
            raise ValueError("Недопустимые поля участника сбора")
        if not self._valid_collection_profile_id(user_id):
            raise ValueError("Игровой профиль не найден или недопустим")
        if "role" in changes and changes["role"] not in ("pending", "donat", "ruby", "guest"):
            raise ValueError("Недопустимая роль участника")
        if "tickets" in changes and (not isinstance(changes["tickets"], int) or changes["tickets"] < 0):
            raise ValueError("Количество билетов не может быть отрицательным")
        if "ruby_amount" in changes and (not isinstance(changes["ruby_amount"], int) or changes["ruby_amount"] < 0):
            raise ValueError("Количество алмазов не может быть отрицательным")
        if "total_price" in changes and (not isinstance(changes["total_price"], int) or changes["total_price"] < 0):
            raise ValueError("Стоимость не может быть отрицательной")
        if "receipt_status" in changes and changes["receipt_status"] not in (
            "pending", "approved", "rejected", "not_required", "not_submitted"
        ):
            raise ValueError("Недопустимый статус чека")
        slot = self.get_collection_slot(slot_number)
        if slot is None:
            raise ValueError("Сначала настройте выбранный сбор")
        entry = self.get_collection_entry(slot_number, user_id)
        if entry is None:
            entry = CollectionEntry(collection_id=slot.id, user_id=user_id)
            self.db.add(entry)
        for field, value in changes.items():
            setattr(entry, field, value)
        self.db.commit()
        self.db.refresh(entry)
        return entry

    def android_round_token(self, slot, row=None):
        if slot == 1:
            return self._primary_live_setting("collection_1_collector_round_token", "")
        row = row if row is not None else self.get_collection_slot(2)
        return str(json.loads(row.settings_json or "{}").get("collector_round_token") or "") if row else ""

    def _android_check_round(self, slot, expected, row=None, *, required=False):
        if (required or expected is not None) and (not isinstance(expected, str) or not expected or self.android_round_token(slot, row) != expected):
            raise ValueError("Сбор изменился. Обновите список.")

    def _android_check_receipt_admin(self, actor):
        if actor is None:
            return
        from config import config
        from account_access import access_reason
        from receipt_discipline import staff_setting, staff_values
        if access_reason(self.db, actor, staff=True):
            raise PermissionError("Доступ заблокирован")
        if actor not in config.ADMIN_IDS and str(actor) not in staff_values(staff_setting(self.db)):
            raise PermissionError("Права администратора отозваны")

    def _android_collection_audit(self, actor, action, slot, uid, detail):
        if actor is not None:
            from party_android_collections import AUDIT
            self.db.execute(AUDIT.insert().values(actor=actor, action=action, slot=slot,
                target=uid, detail=json.dumps(detail, ensure_ascii=False), created=int(time.time())))

    def move_participant_between_collections(self, source_slot: int, user_id: int, *,
                                             expected_role: str | None = None,
                                             expected_amount: int | None = None,
                                             android_rounds=None, android_actor=None, android_status=None) -> dict:
        """Admin move #1 <-> #2 with a single commit and an immutable receipt audit.

        New dealer/sponsor receipt is required in the destination; old payment
        proof is archived, never automatically reused or marked approved.
        """
        from models import (CollectionSlot, CollectionEntry, CollectionEntryArchive,
                            CollectionTopup, Participant, ParticipantRole)
        if source_slot not in (1, 2) or not self._valid_collection_profile_id(user_id):
            raise ValueError("Некорректный сбор или игровой профиль")
        target = 3 - source_slot
        try:
            # Always lock in the same order (primary admission, then slot #2).
            # SQLite requires a write lock before aggregate capacity checks.
            self._lock_primary_collection_capacity()
            self._guard_migration_wallet(user_id, android_actor or 0)
            self._android_check_receipt_admin(android_actor)
            second = (self.db.query(CollectionSlot).filter_by(slot_number=2)
                      .with_for_update().first())
            if second is None or second.status != "open":
                raise ValueError("Сбор №2 должен быть открыт")
            if android_actor is not None or android_rounds is not None:
                if not isinstance(android_rounds, (tuple, list)) or len(android_rounds) != 2:
                    raise ValueError("Укажите актуальные идентификаторы обоих сборов")
                self._android_check_round(1, android_rounds[0], required=True)
                self._android_check_round(2, android_rounds[1], second, required=True)
            if self._primary_live_setting("collection_open", "0") != "1":
                raise ValueError("Сбор №1 должен быть открыт")
            if self._primary_live_setting("collection_test_mode", "0") == "1" or second.mode == "test":
                raise ValueError("Перенос между тестовыми и реальными сборами запрещён")
            primary = self.db.query(Participant).filter_by(user_id=user_id).with_for_update().first()
            entry = (self.db.query(CollectionEntry)
                     .filter_by(collection_id=second.id, user_id=user_id)
                     .with_for_update().first())
            if android_status is not None:
                source = primary if source_slot == 1 else entry
                if source is None or (source.receipt_status or "none") != android_status:
                    raise ValueError("Статус заявки изменился. Обновите список.")
            if source_slot == 1:
                if entry is not None:
                    raise ValueError("Пользователь уже записан в сбор №2")
                if primary is None:
                    raise ValueError("Участник первого сбора не найден")
                if (primary.role == ParticipantRole.PENDING
                        and primary.pending_role not in (ParticipantRole.DONAT, ParticipantRole.RUBY)
                        and not primary.is_guest):
                    raise ValueError("В первом сборе нет действующей заявки")
                if primary.role in (ParticipantRole.DONAT, ParticipantRole.RUBY):
                    if primary.receipt_status == "pending":
                        raise ValueError("Сначала проверьте чек докупки первого сбора")
                    role = primary.role.value
                    amount = int(primary.tickets if role == "donat" else primary.ruby_amount)
                    approved = True
                elif primary.role == ParticipantRole.GUEST:
                    if primary.guest_via_plus:
                        raise ValueError("Гость за Е: сначала согласуйте возврат Е с администратором")
                    role, amount, approved = "guest", 1, True
                elif primary.pending_role in (ParticipantRole.DONAT, ParticipantRole.RUBY):
                    # Do not orphan a submitted proof while administrators are reviewing it.
                    # Pending reservations without a file may be moved as new applications.
                    if (primary.receipt_status in ("pending", "processing")
                            and primary.receipt_file_id):
                        raise ValueError("Сначала подтвердите или отклоните чек сбора №1")
                    role = primary.pending_role.value
                    amount = int(primary.pending_tickets if role == "donat" else primary.pending_ruby_amount)
                    approved = False
                else:
                    role, amount, approved = "guest", 1, False
                if expected_role is not None and (role != expected_role or amount != expected_amount):
                    raise ValueError("Роль или количество заявки изменилось после выбора")
                if role != "guest" and not 1 <= amount <= 1000:
                    raise ValueError("Некорректное количество билетов или алмазов (1–1000)")
                try:
                    slot_settings = json.loads(second.settings_json or "{}")
                except (TypeError, ValueError) as exc:
                    raise ValueError("Повреждены настройки второго сбора") from exc
                if not isinstance(slot_settings, dict):
                    raise ValueError("Некорректные настройки второго сбора")
                if role == "donat" and slot_settings.get("allow_donat") is False:
                    raise ValueError("Дилеры отключены во втором сборе")
                if role == "ruby" and slot_settings.get("allow_ruby") is False:
                    raise ValueError("Спонсоры отключены во втором сборе")
                thresholds = self.get_collection_two_thresholds()
                if role in ("donat", "ruby"):
                    minimum = thresholds["min_tickets" if role == "donat" else "min_ruby"]
                    if amount < minimum:
                        raise ValueError(f"Для сбора №2 необходимо минимум {minimum}; сейчас {amount}")
                    available = self.get_collection_two_places()[role]["free"]
                    if available < 1:
                        raise ValueError("В сборе №2 нет свободных мест выбранной роли")
                    if role == "donat" and self.get_collection_two_capacity()["tickets"]["free"] < amount:
                        raise ValueError("Во втором сборе недостаточно свободных билетов")
                elif role == "guest":
                    if thresholds["max_guest"] < 1:
                        raise ValueError("Гости отключены во втором сборе")
                    if approved and self.get_collection_two_capacity()["guest"]["free"] < 1:
                        raise ValueError("Во втором сборе закончились гостевые места")
                slot_one = self.get_collection_slot(1)
                self.db.add(CollectionEntryArchive(
                    collection_id=slot_one.id if slot_one else 0,
                    user_id=user_id, display_name=primary.name or "",
                    username=primary.username or "",
                    game_nickname=primary.game_nickname or "",
                    game_tag=primary.game_tag or "", role=role,
                    tickets=amount if role == "donat" else 0,
                    ruby_amount=amount if role == "ruby" else 0,
                    total_price=(int(primary.total_price or 0) if primary.role != ParticipantRole.PENDING
                                 else int(primary.pending_total_price or 0)),
                    receipt_file_id=primary.receipt_file_id,
                    receipt_status=primary.receipt_status or "none",
                    is_guest=role == "guest", joined_at=primary.registered_at,
                    approved_at=primary.approved_at, outcome="transfer_1_to_2",
                ))
                cost = (amount * self.get_collection_two_tariffs()[0] if role == "donat" else 0)
                self.db.add(CollectionEntry(
                    collection_id=second.id, user_id=user_id, role=role,
                    display_name=(primary.name or "")[:255],
                    username=(primary.username or "")[:255],
                    game_nickname=(primary.game_nickname or "")[:100],
                    game_tag=(primary.game_tag or "")[:50],
                    tickets=amount if role == "donat" else 0,
                    ruby_amount=amount if role == "ruby" else 0,
                    total_price=cost, is_guest=role == "guest",
                    receipt_file_id=None,
                    receipt_status="not_required" if role == "guest" else "not_submitted",
                    approved_at=datetime.now() if role == "guest" and approved else None,
                ))
                primary.role = ParticipantRole.PENDING
                primary.tickets = primary.ruby_amount = primary.total_price = 0
                primary.paid = False
                primary.approved_at = None
                # Attendance/invitation flags belong to the old first-round entry.
                primary.invite_sent = False
                primary.meeting_confirmed = False
                primary.pending_role = None
                primary.pending_tickets = primary.pending_ruby_amount = primary.pending_total_price = 0
                primary.receipt_file_id = None
                primary.receipt_status = "none"
                primary.receipt_admin_messages = None
                primary.is_guest = primary.guest_via_plus = False
            else:
                if entry is None:
                    raise ValueError("Заявка второго сбора не найдена")
                if primary is not None and (
                    primary.role != ParticipantRole.PENDING
                    or primary.pending_role is not None or primary.is_guest
                    or primary.receipt_status == "pending"
                ):
                    raise ValueError("У пользователя уже есть действующая заявка сбора №1")
                if entry.receipt_status == "redeemed_e":
                    raise ValueError("Гость за Е: сначала согласуйте возврат Е с администратором")
                if (entry.receipt_status in ("pending", "processing")
                        and entry.receipt_file_id):
                    raise ValueError("Сначала подтвердите или отклоните чек сбора №2")
                topups = (self.db.query(CollectionTopup).filter_by(
                    collection_id=second.id, user_id=user_id).with_for_update().all())
                if any(t.status in ("awaiting_receipt", "pending_review") for t in topups):
                    raise ValueError("Сначала обработайте незавершённые докупки сбора №2")
                role = entry.role
                amount = int(entry.tickets if role == "donat" else entry.ruby_amount) if role != "guest" else 1
                approved = entry.approved_at is not None
                if expected_role is not None and (role != expected_role or amount != expected_amount):
                    raise ValueError("Роль или количество заявки изменилось после выбора")
                if role not in ("donat", "ruby", "guest") or not 1 <= amount <= 1000:
                    raise ValueError("Некорректная роль или количество во втором сборе")
                limits = self._primary_capacity_limits()
                if role == "guest":
                    if limits["guest"] < 1:
                        raise ValueError("Гости отключены в первом сборе")
                    if approved and len(self.get_participants_by_role(ParticipantRole.GUEST)) >= limits["guest"]:
                        raise ValueError("Гостевые места первого сбора заняты")
                else:
                    minimum = int(self._primary_live_setting(
                        "min_tickets_override" if role == "donat" else "min_ruby_override", "1"))
                    if amount < minimum:
                        raise ValueError(f"Для первого сбора требуется минимум {minimum}")
                    applicant = primary or Participant(user_id=user_id, name=entry.display_name or "Участник",
                                                        role=ParticipantRole.PENDING)
                    selected_role = ParticipantRole.DONAT if role == "donat" else ParticipantRole.RUBY
                    self._check_primary_role_capacity(applicant, selected_role, amount)
                self.db.add(CollectionEntryArchive(
                    collection_id=second.id, user_id=entry.user_id,
                    display_name=entry.display_name, username=entry.username,
                    game_nickname=entry.game_nickname, game_tag=entry.game_tag,
                    role=role, tickets=entry.tickets, ruby_amount=entry.ruby_amount,
                    total_price=entry.total_price, receipt_file_id=entry.receipt_file_id,
                    receipt_status=entry.receipt_status, is_guest=entry.is_guest,
                    joined_at=entry.joined_at, approved_at=entry.approved_at,
                    outcome="transfer_2_to_1",
                ))
                for topup in topups:
                    if topup.status in ("approved", "rejected"):
                        topup.status = "cancelled_after_transfer"
                self.db.delete(entry)
                if primary is None:
                    primary = Participant(
                        user_id=user_id, name=(entry.display_name or "Участник")[:255],
                        username=entry.username,
                        game_nickname=entry.game_nickname, game_tag=entry.game_tag,
                        role=ParticipantRole.PENDING,
                    )
                    self.db.add(primary)
                if role == "guest":
                    primary.role = ParticipantRole.GUEST if approved else ParticipantRole.PENDING
                    primary.is_guest = True
                    primary.paid = False
                    primary.approved_at = datetime.now() if approved else None
                    primary.receipt_status = "none"
                    primary.pending_role = None
                    primary.pending_tickets = primary.pending_ruby_amount = primary.pending_total_price = 0
                    primary.receipt_file_id = None
                    primary.receipt_admin_messages = None
                    primary.tickets = primary.ruby_amount = primary.total_price = 0
                else:
                    primary.role = ParticipantRole.PENDING
                    primary.pending_role = selected_role
                    primary.pending_tickets = amount if role == "donat" else 0
                    primary.pending_ruby_amount = amount if role == "ruby" else 0
                    primary.pending_total_price = (
                        amount * int(self._primary_live_setting("price_per_ticket", "0"))
                        if role == "donat" else 0)
                    # Reserve pending slot/tickets now, but no receipt can be approved
                    # until a new file has actually been attached.
                    primary.receipt_status = "pending"
                    primary.receipt_file_id = None
                    primary.receipt_admin_messages = None
                    primary.approved_at = None
                    primary.paid = False
                    primary.tickets = primary.ruby_amount = primary.total_price = 0
                    primary.is_guest = False
                    primary.guest_via_plus = False
                # Do not inherit confirmation from a previous first-round signup.
                primary.invite_sent = False
                primary.meeting_confirmed = False
            # Retire any unfinished transfer label for the round being left.
            # Otherwise a later, unrelated signup can inherit the old origin.
            previous_marker = self.db.query(Settings).filter_by(
                key=f"scm_transfer_pending_receipt:{source_slot}:{user_id}").first()
            if previous_marker is not None:
                previous_marker.value = ""
            marker = f"scm_transfer_pending_receipt:{target}:{user_id}"
            current_marker = self.db.query(Settings).filter_by(key=marker).first()
            if current_marker is not None:
                current_marker.value = str(source_slot) if role != "guest" else ""
            elif role != "guest":
                self.db.add(Settings(key=marker, value=str(source_slot)))
            result = {
                "user_id": user_id, "from": source_slot, "to": target,
                "role": role, "amount": amount, "guest_approved": approved,
                "name": ((primary.name if primary else "") or
                         (entry.display_name if entry else "") or str(user_id)),
            }
            self._android_collection_audit(android_actor, "move", source_slot, user_id, result)
            self.db.commit()
            return result
        except Exception:
            self.db.rollback()
            raise

    def recent_transfer_origin(self, target_slot: int, user_id: int) -> int | None:
        """Pending cross-collection receipt label; no previously approved proof reused."""
        if target_slot not in (1, 2):
            return None
        key = f"scm_transfer_pending_receipt:{target_slot}:{user_id}"
        row = self.db.query(Settings).filter_by(key=key).first()
        if row is None or row.value != str(3 - target_slot):
            return None
        if target_slot == 1:
            current = self.get_participant(user_id)
            if (current is None or current.role != ParticipantRole.PENDING
                    or current.pending_role not in (ParticipantRole.DONAT, ParticipantRole.RUBY)):
                return None
        else:
            current = self.get_collection_entry(2, user_id)
            if (current is None or current.role not in ("donat", "ruby")
                    or current.receipt_status not in ("not_submitted", "pending", "rejected")):
                return None
        return 3 - target_slot

    def register_collection_two(self, user_id: int, role: str, amount: int = 1, *, display_name: str = "", username: str = "", require_identity: bool = False, android_payment=None, android_test=None):
        """Insert a slot-2 application exactly once, never modifying old approvals.

        The unique DB constraint prevents duplicate applications from parallel
        Telegram callbacks, even if both callbacks checked before either commit.
        """
        from sqlalchemy.exc import IntegrityError
        from models import CollectionEntry, CollectionSlot
        if not self._valid_collection_profile_id(user_id):
            raise ValueError("Игровой профиль не найден или недопустим")
        if role not in ("donat", "ruby", "guest"):
            raise ValueError("Выберите допустимую роль")
        if type(amount) is not int or (amount != 1 if role == "guest" else not 1 <= amount <= 1000):
            raise ValueError("Недопустимое количество")
        try:
            # SQLite ignores SELECT ... FOR UPDATE. Acquire the writer lock
            # before reading capacity so concurrent callbacks cannot oversubscribe.
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=2).with_for_update().first())
            if require_identity:
                from account_access import require_collection_identity
                registered_pair = require_collection_identity(self.db, user_id)
            if slot is None or slot.status != "open":
                raise ValueError("Сбор №2 сейчас закрыт")
            if self.get_collection_entry(2, user_id):
                raise ValueError("Вы уже зарегистрированы в сборе №2")
            tariffs = self.get_collection_two_tariffs()
            if not tariffs:
                raise ValueError("Тарифы сбора №2 не настроены")
            import json
            try:
                settings = json.loads(slot.settings_json or "{}")
            except (ValueError, TypeError) as exc:
                raise ValueError("Повреждены настройки сбора №2") from exc
            if not isinstance(settings, dict):
                raise ValueError("Повреждены настройки сбора №2")
            if role == "donat" and settings.get("allow_donat") is False:
                raise ValueError("Дилеры отключены в текущем сборе №2")
            if role == "ruby" and settings.get("allow_ruby") is False:
                raise ValueError("Спонсоры отключены в текущем сборе №2")
            if role == "guest" and settings.get("max_guest") == 0:
                raise ValueError("Гости отключены в текущем сборе №2")
            if role == "guest" and settings.get("guest_admission_mode", "legacy") in ("e", "none"):
                raise ValueError("Бесплатные гости в сборе №2 недоступны: только оплата Е")
            if role in ("donat", "ruby"):
                key = "min_tickets" if role == "donat" else "min_ruby"
                minimum = settings.get(key, 1)
                if type(minimum) is int and amount < minimum:
                    raise ValueError(f"Минимальное количество для выбранной роли: {minimum}")
            limits = self.get_collection_two_limits()
            if role == "donat":
                pool = self.get_collection_two_thresholds()["max_tickets"]
                if self._second_proven_ticket_total(slot.id) + amount > pool:
                    raise ValueError("Для заявленного количества билетов уже нет свободного лимита")
            # Guest registrations are candidates: the guest limit applies to
            # *approvals*, not to the queue of pending guest applications.
            # review_collection_guest() enforces the approved guest cap.
            if role in ("donat", "ruby"):
                places = self.get_collection_two_places()[role]
                if places["free"] <= 0:
                    label = "дилеров" if role == "donat" else "спонсоров"
                    raise ValueError(
                        f"Места для {label} в сборе №2 закончились: "
                        f"занято {places['occupied']} из {places['limit']}. "
                        "Места занимают только заявки с присланными чеками."
                    )
            # Dealers pay for tickets; sponsors provide diamonds, never a ruble charge.
            # Ignore legacy sponsor_payment_required=True to avoid charging
            # sponsors cash when an older round is restored from a backup.
            cost = amount * tariffs[0] if role == "donat" else 0
            if android_test is not None:
                actor, rnd, expected_price = android_test
                self._android_guest_identity(actor, user_id)
                self._android_check_round(2, rnd, slot)
                if slot.mode != "test" or cost != expected_price:
                    raise ValueError("Условия сбора изменились")
                self._android_collection_audit(actor, "test_signup", 2, user_id, {"role":role,"amount":amount})
            if android_payment is not None:
                from party_android_payment import details
                actor, rnd, expected_price, expected_details = android_payment
                self._android_guest_identity(actor, user_id)
                self._android_check_round(2, rnd, slot)
                self._ensure_collection_receipt_window(2, slot)
                if slot.mode == "test" or cost != expected_price or details(self, 2, role) != expected_details:
                    raise ValueError("Условия сбора изменились")
                self._android_collection_audit(actor, "payment_begin", 2, user_id, {"role":role,"amount":amount,"price":cost,"consent":True})
            test_mode = slot.mode == "test"
            registry = self.get_nickname_tag(user_id)
            participant = self.get_participant(user_id)
            game_nickname = (
                (registry.game_nickname if registry else None) or
                (participant.game_nickname if participant else None) or ""
            )
            game_tag = (
                (registry.game_tag if registry else None) or
                (participant.game_tag if participant else None) or ""
            )
            if require_identity:
                game_nickname, game_tag = registered_pair
            entry = CollectionEntry(
                collection_id=slot.id,
                user_id=user_id,
                display_name=str(display_name or (participant.name if participant else "") or "")[:255],
                username=str(username or (participant.username if participant else "") or "")[:255],
                game_nickname=str(game_nickname)[:100],
                game_tag=str(game_tag)[:50],
                role=role,
                tickets=amount if role == "donat" else 0,
                ruby_amount=amount if role == "ruby" else 0,
                total_price=cost,
                is_guest=(role == "guest"),
                receipt_status="not_required" if role == "guest" or test_mode else "not_submitted",
                approved_at=datetime.now() if test_mode and role != "guest" else None,
            )
            self.db.add(entry)
            self.db.commit()
            self.db.refresh(entry)
            return entry
        except IntegrityError as exc:
            self.db.rollback()
            raise ValueError("Вы уже зарегистрированы в сборе №2") from exc
        except Exception:
            self.db.rollback()
            raise

    def create_collection_two_topup(self, user_id: int, quantity: int, request_key: str, *, android_topup=None):
        """Create a pending topup without changing tickets or the original receipt."""
        from models import CollectionEntry, CollectionSlot, CollectionTopup
        if not self._valid_collection_profile_id(user_id) or type(quantity) is not int or not 1 <= quantity <= 1000:
            raise ValueError("Некорректный пользователь или количество")
        if not isinstance(request_key, str) or not 8 <= len(request_key) <= 64:
            raise ValueError("Некорректный идентификатор заявки")
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = self.db.query(CollectionSlot).filter_by(slot_number=2).with_for_update().first()
            if slot is None or slot.status != "open" or slot.mode == "test":
                raise ValueError("Докупка №2 доступна только в открытом реальном сборе")
            if android_topup is not None:
                from party_android_topup import guard_begin
                guard_begin(self,slot,user_id,quantity,request_key,android_topup)
            existing = self.db.query(CollectionTopup).filter_by(collection_id=slot.id, request_key=request_key).first()
            if existing:
                if existing.user_id != user_id or existing.quantity != quantity:
                    raise ValueError("Идентификатор заявки уже используется")
                return existing
            entry = self.db.query(CollectionEntry).filter_by(collection_id=slot.id, user_id=user_id).with_for_update().first()
            if entry is None or entry.role not in ("donat", "ruby") or entry.receipt_status not in ("approved", "not_required"):
                raise ValueError("Докупка доступна только подтверждённым участникам")
            if entry.role == "donat":
                limits = self.get_collection_two_thresholds()
                cap = limits.get("max_tickets")
                if type(cap) is int:
                    occupied = self._second_proven_ticket_total(slot.id)
                    if occupied + quantity > cap:
                        raise ValueError("Недостаточно билетов для докупки")
            tariffs = self.get_collection_two_tariffs()
            if not tariffs:
                raise ValueError("Тарифы второго сбора не настроены")
            # Sponsors contribute diamonds, not a ruble payment.
            unit_price = tariffs[0] if entry.role == "donat" else 0
            if type(unit_price) is not int or unit_price < 0:
                raise ValueError("Некорректная цена")
            topup = CollectionTopup(collection_id=slot.id, user_id=user_id, request_key=request_key,
                                    role=entry.role, quantity=quantity, unit_price=unit_price,
                                    total_price=quantity * unit_price)
            self.db.add(topup)
            if android_topup is not None:
                self._android_collection_audit(android_topup[0],'topup_begin',2,user_id,{'quantity':quantity,'price':quantity*unit_price,'consent':True})
            self.db.commit()
            self.db.refresh(topup)
            return topup
        except Exception:
            self.db.rollback()
            raise

    def get_collection_two_topup(self, topup_id: int):
        from models import CollectionTopup
        slot = self.get_collection_slot(2)
        if slot is None or type(topup_id) is not int or topup_id <= 0:
            return None
        return self.db.query(CollectionTopup).filter_by(
            id=topup_id, collection_id=slot.id).first()

    def get_collection_two_topups(self, *, status: str = None, user_id: int = None):
        """Return collection-2 topups only, never legacy slot-1 purchases."""
        from models import CollectionTopup
        slot = self.get_collection_slot(2)
        if slot is None:
            return []
        query = self.db.query(CollectionTopup).filter_by(collection_id=slot.id)
        if status is not None:
            query = query.filter_by(status=status)
        if user_id is not None:
            query = query.filter_by(user_id=user_id)
        return query.order_by(CollectionTopup.id.desc()).all()

    @staticmethod
    def collection_two_topup_token(topup) -> str:
        """Tie admin decision to one topup and its current uploaded receipt."""
        import hashlib
        raw = f"{topup.id}:{topup.request_key}:{topup.receipt_file_id or ''}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def submit_collection_two_topup_receipt(self, topup_id: int, user_id: int, file_id: str, *, android_topup=None):
        from models import CollectionSlot, CollectionTopup
        if type(topup_id) is not int or topup_id <= 0 or not self._valid_collection_profile_id(user_id):
            raise ValueError("Некорректная заявка")
        if not isinstance(file_id, str) or not 1 <= len(file_id.strip()) <= 512:
            raise ValueError("Некорректный чек")
        file_id = file_id.strip()
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            self._guard_migration_wallet(user_id)
            slot = self.db.query(CollectionSlot).filter_by(slot_number=2).with_for_update().first()
            topup = self.db.query(CollectionTopup).filter_by(id=topup_id, collection_id=slot.id if slot else -1, user_id=user_id).with_for_update().first()
            if (slot is None or slot.status != "open" or slot.mode == "test"
                    or topup is None or topup.status not in ("awaiting_receipt", "rejected")):
                raise ValueError("Заявка недоступна для отправки чека")
            if android_topup is not None:
                from party_android_topup import guard_upload
                guard_upload(self,slot,user_id,topup,android_topup)
                self._android_collection_audit(android_topup[0],'topup_submit',2,user_id,{'id':topup_id})
            self._ensure_collection_receipt_window(2, slot)
            if self._second_proof_deadline_passed(topup.created_at):
                raise ValueError("Время на чек истекло: 5 минут. Докупка аннулирована.")
            if topup.status == "rejected" and topup.receipt_file_id == file_id:
                raise ValueError("Этот чек отклонён. Создайте новую заявку докупки.")
            if topup.role == "donat":
                cap = self.get_collection_two_thresholds()["max_tickets"]
                if self._second_proven_ticket_total(slot.id) + topup.quantity > cap:
                    raise ValueError("Билеты уже закончились. Поздняя докупка не принимается.")
            topup.receipt_file_id = file_id
            topup.status = "pending_review"
            self.db.commit()
            return topup
        except Exception:
            self.db.rollback()
            raise

    def review_collection_two_topup(self, topup_id: int, approve: bool, admin_id: int,
                                    expected_receipt_token: str = None, *, sanction_actor=None, android_round=None, android_actor=None):
        """Apply an approved topup once, inside the same transaction as the decision."""
        from models import CollectionEntry, CollectionSlot, CollectionTopup
        if (type(topup_id) is not int or topup_id <= 0 or
                type(approve) is not bool or type(admin_id) is not int or admin_id <= 0):
            raise ValueError("Некорректное подтверждение")
        if not isinstance(expected_receipt_token, str) or len(expected_receipt_token) != 16:
            raise ValueError("Для подтверждения нужен актуальный токен чека")
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = self.db.query(CollectionSlot).filter_by(slot_number=2).with_for_update().first()
            if slot is None or slot.status != "open" or slot.mode == "test":
                raise ValueError("Сбор №2 закрыт или работает в тестовом режиме")
            self._android_check_round(2,android_round,slot,required=android_actor is not None)
            self._android_check_receipt_admin(android_actor)
            topup = self.db.query(CollectionTopup).filter_by(id=topup_id, collection_id=slot.id).with_for_update().first()
            if topup is None or topup.status != "pending_review" or not topup.receipt_file_id:
                raise ValueError("Чек уже обработан или не отправлен")
            import hmac
            if not hmac.compare_digest(self.collection_two_topup_token(topup), expected_receipt_token):
                raise ValueError("Кнопка устарела. Откройте актуальный чек докупки")
            entry = self.db.query(CollectionEntry).filter_by(collection_id=slot.id, user_id=topup.user_id).with_for_update().first()
            if entry is None or entry.role != topup.role or entry.receipt_status not in ("approved", "not_required"):
                raise ValueError("Подтверждённый участник не найден")
            if approve:
                if topup.role == "donat":
                    # Revalidate even after receipt submission: imported legacy
                    # rows or manual edits must never push sold tickets over cap.
                    cap = self.get_collection_two_thresholds()["max_tickets"]
                    occupied = self._second_proven_ticket_total(slot.id)
                    # This pending-review topup already contributes to occupied.
                    if occupied > cap:
                        raise ValueError(
                            "Лимит билетов сбора №2 исчерпан. "
                            "Чек оставлен на проверке без начисления"
                        )
                    entry.tickets += topup.quantity
                else:
                    entry.ruby_amount += topup.quantity
                entry.total_price += topup.total_price
            topup.status = "approved" if approve else "rejected"
            topup.reviewed_by = admin_id
            from datetime import datetime
            topup.reviewed_at = datetime.now()
            approval_id = None
            if approve and topup.role == "donat" and sanction_actor is not None:
                from receipt_discipline import record_approval
                approval_id = record_approval(self.db, sanction_actor, topup.user_id, "Сбор №2 · докупка")
            from party_android_application_history import record_decision
            record_decision(self,2,entry,topup.status,admin_id,approval_id,topup=topup)
            self._android_collection_audit(android_actor,'topup_review',2,topup.user_id,{'id':topup_id,'approve':approve,'approval_id':approval_id})
            self.db.commit()
            topup.discipline_approval_id = approval_id
            return topup
        except Exception:
            self.db.rollback()
            raise

    def cancel_collection_two_application(self, user_id: int, *,
                                           allow_confirmed: bool = False,
                                           admin_id: int | None = None,
                                           block_user: bool = False,
                                           expected_role: str | None = None,
                                           expected_amount: int | None = None,
                                           expected_status: str | None = None,
                                           return_refund: bool = False,
                                           block_reason: str = "", android_round=None, android_actor=None):
        """Withdraw the selected game profile from slot 2 and release its seat.

        Keep approved/pending receipt evidence in CollectionEntryArchive.
        An opt-in self-cancellation does NOT reassign payment to another round.
        Pending topups are cancelled, not silently applied to a future signup.
        """
        from models import CollectionEntry, CollectionEntryArchive, CollectionSlot, CollectionTopup
        if not self._valid_collection_profile_id(user_id):
            raise ValueError("Некорректный игровой профиль")
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=2).with_for_update().first())
            if (slot is None or (slot.status != "open"
                    and (admin_id is None or slot.status not in ("draft", "closed")))):
                raise ValueError("Сбор №2 закрыт — обратитесь к администратору")
            self._android_check_round(2, android_round, slot, required=android_actor is not None)
            entry = (self.db.query(CollectionEntry)
                     .filter_by(collection_id=slot.id, user_id=user_id)
                     .with_for_update().first())
            if entry is None:
                raise ValueError("В этом профиле нет заявки на сбор №2")
            if admin_id is not None:
                if type(admin_id) is not int or admin_id <= 0:
                    raise ValueError("Неверный администратор")
                actual_amount = int(
                    entry.tickets if entry.role == "donat"
                    else entry.ruby_amount if entry.role == "ruby" else 1)
                if (entry.role != expected_role or actual_amount != expected_amount
                        or entry.receipt_status != expected_status):
                    raise ValueError("Заявка изменилась. Обновите список и подтвердите заново.")
            if entry.receipt_status == "redeemed_e" and (admin_id is None or block_user):
                raise ValueError(
                    "Гость за Е-баллы: для отмены и возврата Е обратитесь к администратору"
                )
            if (not allow_confirmed and
                    (entry.approved_at is not None or entry.receipt_status not in
                     ("not_submitted", "not_required", "rejected"))):
                raise ValueError("Подтверждённую заявку или чек на проверке может отменить только администратор")
            refund = {"e": 0, "pass": False}
            if entry.receipt_status == "redeemed_e":
                refund = self._refund_removed_guest_payment(2, user_id)
            self.db.add(CollectionEntryArchive(
                collection_id=entry.collection_id, user_id=entry.user_id,
                display_name=entry.display_name, username=entry.username,
                game_nickname=entry.game_nickname, game_tag=entry.game_tag,
                role=entry.role, tickets=entry.tickets, ruby_amount=entry.ruby_amount,
                total_price=entry.total_price, receipt_file_id=entry.receipt_file_id,
                receipt_status=entry.receipt_status, is_guest=entry.is_guest,
                joined_at=entry.joined_at, approved_at=entry.approved_at,
                outcome=("admin_blocked" if block_user else "admin_removed")
                        if admin_id is not None else
                        ("self_withdrawn" if allow_confirmed else "withdrawn"),
            ))
            for topup in self.db.query(CollectionTopup).filter_by(
                collection_id=slot.id, user_id=user_id,
            ).all():
                if topup.status in ("awaiting_receipt", "pending_review", "rejected"):
                    topup.status = "cancelled"
                elif topup.status == "approved":
                    topup.status = "cancelled_after_approval"
            self.db.delete(entry)
            transfer_marker = self.db.query(Settings).filter_by(
                key=f"scm_transfer_pending_receipt:2:{user_id}").first()
            if transfer_marker is not None:
                transfer_marker.value = ""
            if block_user:
                self._admin_block_in_transaction(user_id, admin_id, reason=block_reason)
            self._android_collection_audit(android_actor, "remove", 2, user_id, refund)
            self.db.commit()
            return refund if return_refund else True
        except Exception:
            self.db.rollback()
            raise

    @staticmethod
    def _receipt_cutoff_reached(posted_at, *, now=None):
        """A due round stops accepting proofs even while admins review old ones."""
        if not posted_at:return False
        try:
            posted = datetime.fromisoformat(posted_at)
            if posted.tzinfo is None:raise ValueError('Missing timezone')
        except (ValueError, TypeError):
            raise ValueError("Не удалось проверить срок сбора. Обратитесь к администратору")
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:raise ValueError("Требуется время с часовым поясом")
        return now.astimezone(timezone.utc) >= posted.astimezone(timezone.utc)+timedelta(seconds=300)

    def _ensure_collection_receipt_window(self, slot_number, slot=None):
        # Call only inside the same collection lock as the eventual write.
        # Read the current round directly, never the process-local settings cache.
        if slot_number == 1:
            token = self._primary_live_setting("collection_1_collector_round_token", "")
            raw = self._primary_live_setting("collection_1_game_invitation", "{}")
            try:batch = json.loads(raw)
            except (ValueError, TypeError):raise ValueError("Не удалось проверить срок сбора №1")
            if (not token or not isinstance(batch, dict) or batch.get('token') != token
                    or self._primary_live_setting("collection_1_game_invite_published_token", "") != token):return
            posted = batch.get('posted_at')
        else:
            settings = json.loads(slot.settings_json or '{}')
            batch = settings.get('game_invitation')
            if not isinstance(batch, dict) or not batch.get('group_message_id'):return
            posted = batch.get('group_posted_at')
        if not posted or self._receipt_cutoff_reached(posted):
            raise ValueError(f"Сбор №{slot_number} завершён: срок отправки новых чеков истёк. Ранее отправленные чеки остаются на проверке")

    def submit_collection_receipt(self, slot_number: int, user_id: int, file_id: str, *, require_identity=False, android_payment=None):
        """Store a receipt in the selected collection only; no auto-approval."""
        if slot_number not in (1, 2) or not self._valid_collection_profile_id(user_id):
            raise ValueError("Некорректный сбор или пользователь")
        if not isinstance(file_id, str) or not file_id.strip() or len(file_id) > 512:
            raise ValueError("Некорректный файл чека")
        try:
            from models import CollectionEntry, CollectionSlot
            # Keep receipt submission atomic with closing and review for slot 2.
            if slot_number == 2 and self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            self._guard_migration_wallet(user_id)
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=slot_number).with_for_update().first())
            if require_identity:
                from account_access import require_collection_identity
                require_collection_identity(self.db, user_id)
            if slot is None or slot.status != "open":
                raise ValueError("Сбор закрыт для отправки чеков")
            self._ensure_collection_receipt_window(slot_number, slot)
            entry = (self.db.query(CollectionEntry)
                     .filter_by(collection_id=slot.id, user_id=user_id)
                     .with_for_update().first())
            if require_identity and entry is not None:
                from account_access import complete_identity
                if not complete_identity(entry.game_nickname, entry.game_tag):
                    raise ValueError("В заявке отсутствуют игровой ник и тег. Подайте заявку заново.")
            if entry is None or entry.role not in ("donat", "ruby"):
                raise ValueError("Участник не зарегистрирован для оплаты")
            if entry.role == "donat" and (entry.tickets <= 0 or entry.total_price <= 0):
                raise ValueError("Для дилера сначала нужно указать билеты и стоимость")
            if slot_number == 2 and slot.mode == "test":
                raise ValueError("Во время тестового сбора чеки не требуются")
            if entry.role == "ruby" and entry.ruby_amount <= 0:
                raise ValueError("Для спонсора сначала укажите количество алмазов")
            if entry.receipt_status == "approved":
                raise ValueError("Чек уже подтверждён")
            if (slot_number == 2 and entry.receipt_status == "rejected"
                    and entry.receipt_file_id == file_id.strip()):
                raise ValueError("Этот чек уже отклонён. Пришлите новый файл чека")
            if entry.receipt_status == "pending" and entry.receipt_file_id:
                raise ValueError("Чек уже ожидает проверки администратором")
            if android_payment is not None:
                from party_android_payment import check_draft
                actor, rnd, expected = android_payment
                check_draft(self, actor, user_id, slot_number, rnd, expected)
            if slot_number == 2:
                if entry.receipt_status == "not_submitted" and self._second_proof_deadline_passed(entry.joined_at):
                    self._reject_unproven_collection_two_entry(entry, "receipt_timeout")
                    raise ValueError(
                        "Истекли 5 минут на фото чека. Заявка уже аннулирована. "
                        "Если оплатили, обратитесь к администратору.")
                # A replacement proof follows the same capacity checks as a
                # first upload. Rejection freed the seat, so it must be claimed
                # again; it must never redirect to another collection.
                limits = self.get_collection_two_thresholds()
                proven = self.get_collection_two_places()[entry.role]
                if proven["free"] <= 0:
                    if entry.receipt_status == "not_submitted":
                        self._reject_unproven_collection_two_entry(entry, "capacity_full")
                    raise ValueError(
                        "Все места этой роли уже заняты чеками других участников. "
                        "Ваша заявка аннулирована, скрин не принят. "
                        "Если оплатили, обратитесь к администратору.")
                if (entry.role == "donat"
                        and self._second_proven_ticket_total(slot.id) + int(entry.tickets or 0)
                        > limits["max_tickets"]):
                    if entry.receipt_status == "not_submitted":
                        self._reject_unproven_collection_two_entry(entry, "tickets_full")
                    raise ValueError(
                        "Билеты уже закончились, заявка аннулирована, чек не принят. "
                        "Если оплатили, обратитесь к администратору.")
            if android_payment is not None:
                self._android_collection_audit(actor, "receipt_submit", slot_number, user_id, {})
            entry.receipt_file_id = file_id.strip()
            entry.receipt_status = "pending"
            entry.approved_at = None
            self.db.commit()
            self.db.refresh(entry)
            return entry
        except Exception:
            self.db.rollback()
            raise

    def _remember_guest_payment(self, slot_number, profile_id, payment):
        """Link the exact debit to this live admission without a schema migration."""
        self.db.add(payment)
        self.db.flush()
        key = f"guest_e_payment:{slot_number}:{profile_id}"
        row = self.db.query(Settings).filter_by(key=key).first()
        if row is None:
            self.db.add(Settings(key=key, value=str(payment.id)))
        else:
            row.value = str(payment.id)

    def _clear_guest_payment_links(self, slot_number):
        self.db.query(Settings).filter(
            Settings.key.like(f"guest_e_payment:{slot_number}:%")
        ).delete(synchronize_session=False)

    def _refund_removed_guest_payment(self, slot_number, profile_id):
        """Restore the original debit or prize, atomically with admin removal."""
        self._guard_migration_wallet(profile_id)
        key = f"guest_e_payment:{slot_number}:{profile_id}"
        link = self.db.query(Settings).filter_by(key=key).first()
        value = link.value if link is not None else None
        result = {"e": 0, "pass": False}
        if link is not None and (not isinstance(value, str) or not (
                (value.isascii() and value.isdecimal()) or
                (value.startswith("pass:") and value[5:].isascii() and
                 value[5:].isdecimal() and int(value[5:]) > 0))):
            raise ValueError("invalid guest payment reference")
        if value == "0" or (value and value.startswith("pass:")):
            from roulette_features import RouletteInventory
            self._lock_plus_wallet(abs(profile_id))
            query = self.db.query(RouletteInventory).filter_by(
                user_id=abs(profile_id), kind="pass", status="used")
            if value != "0":
                pass_id = int(value.split(":", 1)[1])
                other_links = self.db.query(Settings).filter(
                    Settings.key.like("guest_e_payment:%"),
                    Settings.key != key,
                    Settings.value.like("pass:%"),
                ).all()
                if any(
                    isinstance(row.value, str)
                    and row.value[5:].isascii()
                    and row.value[5:].isdecimal()
                    and int(row.value[5:]) == pass_id
                    for row in other_links
                ):
                    raise ValueError("Пропуск связан с несколькими заявками. Возврат отменён.")
                query = query.filter(RouletteInventory.id == pass_id)
            else:
                # Legacy links recorded zero, not the actual inventory ID.
                # Never guess if multiple historical passes could match.
                other_keys = [f"guest_e_payment:{s}:{uid}"
                              for s in (1, 2) for uid in (abs(profile_id), -abs(profile_id))
                              if f"guest_e_payment:{s}:{uid}" != key]
                if self.db.query(Settings).filter(
                        Settings.key.in_(other_keys),
                        Settings.value == "0").first():
                    raise ValueError("Несколько старых пропусков: обратитесь к суперадминистратору.")
                linked = [row.value for row in self.db.query(Settings).filter(
                    Settings.key.in_(other_keys), Settings.value.like("pass:%")).all()]
                if linked:
                    query = query.filter(~RouletteInventory.id.in_(
                        [int(v.split(":", 1)[1]) for v in linked]))
            items = query.with_for_update().limit(2).all()
            if len(items) != 1:
                raise ValueError("Не удалось однозначно найти использованный пропуск. Удаление отменено.")
            item = items[0]
            from guest_usage import record_pass
            record_pass(self, item, slot_number, profile_id, returned=True)
            item.status = "active"
            item.activated_at = None
            item.expires_at = None
            result["pass"] = True
        else:
            result["e"] = self._refund_cancelled_guest_payments(
                slot_number, only_profile_id=profile_id)
        if link is not None:
            self.db.delete(link)
        return result

    def _refund_cancelled_guest_payments(self, slot_number, *, only_profile_id=None, details=None):
        """Caller holds the round lock; refund, archive and close commit together.

        Refund the original debit into its original wallet, independent of the
        current tariff/chat settings. The debit-specific reason prevents repeats.
        For admissions made before payment links existed, only a live E-paid
        guest may select the latest matching debit from that collection.
        """
        if slot_number == 1:
            profiles = [p.user_id for p in self.get_all_participants()
                        if p.role == ParticipantRole.GUEST and p.guest_via_plus]
        else:
            profiles = [e.user_id for e in self.get_collection_entries(2)
                        if e.role == "guest" and e.receipt_status == "redeemed_e"]
        if only_profile_id is not None:
            if only_profile_id not in profiles:
                raise ValueError("Активная оплата гостя не найдена")
            if any(uid != only_profile_id and abs(uid) == abs(only_profile_id)
                   for uid in profiles):
                link = self.db.query(Settings).filter_by(
                    key=f"guest_e_payment:{slot_number}:{only_profile_id}").first()
                if link is None:
                    raise ValueError("Неоднозначная старая оплата гостя. Обратитесь к суперадминистратору.")
            profiles = [only_profile_id]
        if profiles:
            self._guard_migration_wallet(*profiles)
        reason = "redeem_guest" if slot_number == 1 else "redeem_guest2"
        refunded = 0
        selected_payments = set()
        for profile_id in sorted(profiles, key=lambda uid: (abs(uid), uid)):
            self._lock_plus_wallet(abs(profile_id))
            link = self.db.query(Settings).filter_by(
                key=f"guest_e_payment:{slot_number}:{profile_id}").first()
            if link is not None:
                value = link.value
                if not isinstance(value, str) or not (
                    value.isascii() and value.isdecimal()
                    or value.startswith("pass:") and value[5:].isascii()
                    and value[5:].isdecimal() and int(value[5:]) > 0
                ):
                    raise ValueError("Повреждена ссылка на оплату гостя. Возврат отменён; обратитесь к суперадминистратору.")
            if link is not None and (link.value == "0" or link.value.startswith("pass:")):
                restored = self._refund_removed_guest_payment(slot_number, profile_id)
                if details is not None and restored["pass"]:
                    details.append({"uid": abs(profile_id), "profile": profile_id, "e": 0, "pass": True})
                continue
            query = self.db.query(PlusPoint).filter(
                PlusPoint.receiver_id == abs(profile_id),
                PlusPoint.reason == reason, PlusPoint.amount < 0)
            if selected_payments:
                query = query.filter(~PlusPoint.id.in_(selected_payments))
            if link is not None:
                query = query.filter(PlusPoint.id == int(link.value))
            payment = query.order_by(PlusPoint.id.desc()).first()
            if link is None:
                # Legacy free passes shared the paid-guest flags. Refuse an
                # ambiguous historical debit rather than minting E.
                from sqlalchemy import inspect, text
                if inspect(self.db.connection()).has_table("scm_roulette_inventory"):
                    last_pass = self.db.execute(text(
                        "SELECT MAX(activated_at) FROM scm_roulette_inventory "
                        "WHERE user_id=:uid AND kind='pass' AND status='used'"
                    ), {"uid": abs(profile_id)}).scalar()
                    if last_pass is not None and (payment is None or
                            str(last_pass) >= str(payment.created_at)):
                        raise ValueError("Старый гость с пропуском: источник оплаты неоднозначен. Обратитесь к суперадминистратору до закрытия сбора.")
            if payment is None:
                raise ValueError("Не найдено списание Е за гостя. Закрытие отменено; обратитесь к суперадминистратору.")
            selected_payments.add(payment.id)
            refund_reason = f"e_refund:{payment.id}"
            previous_refunds = self.db.query(PlusPoint).filter_by(reason=refund_reason).limit(2).all()
            if previous_refunds:
                if len(previous_refunds) != 1 or any(
                    refund.chat_id != payment.chat_id
                    or refund.receiver_id != payment.receiver_id
                    or refund.amount != -payment.amount
                    for refund in previous_refunds
                ):
                    raise ValueError("Повреждена запись возврата Е. Операция отменена; обратитесь к суперадминистратору.")
                continue
            self.db.add(PlusPoint(
                chat_id=payment.chat_id, giver_id=payment.giver_id,
                receiver_id=payment.receiver_id, amount=-payment.amount,
                reason=refund_reason))
            self.db.flush()
            refunded += -payment.amount
            if details is not None:
                details.append({"uid": abs(profile_id), "profile": profile_id, "e": -payment.amount, "pass": False})
        return refunded

    def _lock_plus_wallet(self, user_id: int):
        """Use the exact per-user PostgreSQL advisory lock shared with Clicker E spending.

        SQLite's caller must already have obtained BEGIN IMMEDIATE.
        """
        from sqlalchemy import text
        if self.db.get_bind().dialect.name == "postgresql":
            self.db.execute(text("SELECT pg_advisory_xact_lock(:uid)"), {"uid": user_id})

    def paid_guest_wait_message(self, real_user_id: int, *, now=None) -> str:
        """One admission per rolling 336 hours per Telegram wallet across both rounds.

        Use durable payment and used guest pass history, including admissions
        before this update. Reading under _lock_plus_wallet serializes both
        payment methods for the same Telegram account.
        """
        now = now or datetime.now()
        from sqlalchemy import cast, String
        from sqlalchemy.orm import aliased
        refund = aliased(PlusPoint)
        refunded = self.db.query(refund.id).filter(
            refund.reason == "e_refund:" + cast(PlusPoint.id, String),
            refund.receiver_id == PlusPoint.receiver_id,
            refund.chat_id == PlusPoint.chat_id,
            refund.amount == -PlusPoint.amount,
        ).exists()
        recent = self.db.query(PlusPoint.created_at).filter(
            PlusPoint.receiver_id == abs(real_user_id),
            PlusPoint.amount < 0,
            PlusPoint.reason.in_(("redeem_guest", "redeem_guest2")),
            ~refunded,
            PlusPoint.created_at > now - timedelta(days=14),
        ).order_by(PlusPoint.created_at.desc(), PlusPoint.id.desc()).limit(1).all()
        latest = recent[0][0] if recent else None
        # Roulette is optional on the bot. Its inventory is in the same DB,
        # and used passes have their own timestamp instead of a wallet debit.
        from sqlalchemy import inspect, text, DateTime
        if inspect(self.db.connection()).has_table("scm_roulette_inventory"):
            last_pass = self.db.execute(text(
                "SELECT MAX(activated_at) AS last_pass FROM scm_roulette_inventory "
                "WHERE user_id=:uid AND kind='pass' AND status='used'"
            ).columns(last_pass=DateTime()), {"uid": abs(real_user_id)}).scalar()
            if last_pass is not None:
                last_pass = last_pass.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
                if latest is None or last_pass > latest:
                    latest = last_pass
        if latest is None:
            return ""
        available_at = latest + timedelta(days=14)
        seconds = (available_at - now).total_seconds()
        if seconds <= 0:
            return ""
        minutes = max(1, int((seconds + 59) // 60))
        days, minutes = divmod(minutes, 1440)
        hours, minutes = divmod(minutes, 60)
        return (f"Гость за Е: использовано 1 из 1 за 14 суток. Осталось {days} дн. {hours} ч. {minutes} мин. "
                f"Доступно с {available_at.astimezone(timezone.utc):%d.%m.%Y %H:%M} UTC. "
                "Можно участвовать дилером или спонсором.")

    def _check_paid_guest_weekly_limit(self, real_user_id: int):
        message = self.paid_guest_wait_message(real_user_id)
        if message:
            raise ValueError(message)

    def _live_plus_guest_cost(self) -> int:
        value = int(self._primary_live_setting("plus_redeem_cost", "100"))
        if value <= 0:
            raise ValueError("Цена гостевого места настроена неверно")
        return value

    def _live_plus_guest_ratio(self) -> int:
        value = int(self._primary_live_setting("plus_guest_ratio_percent", "50"))
        if not 0 <= value <= 100:
            raise ValueError("Некорректная доля мест за Е-баллы")
        return value

    def get_guest_wallet_chat_id(self) -> int:
        """Same authoritative PlusPoint ledger chat as SCM Clicker."""
        from config import config
        keys = ("plus_points_chat_id", "welcome_chat_id")
        values = dict(self.db.query(Settings.key, Settings.value).filter(Settings.key.in_(keys)).all())
        for key in keys:
            raw = values.get(key) or ""
            if raw and raw.lstrip("-").isascii() and raw.lstrip("-").isdigit():
                return int(raw)
        return int(config.REQUIRED_CHAT_ID_INT or 0)

    def get_collection_two_e_guest_availability(self):
        """Public display only; redemption rechecks all fields under locks."""
        slot = self.get_collection_slot(2)
        if slot is None or slot.status != "open" or slot.mode == "test":
            return {"available": 0, "cost": self._live_plus_guest_cost()}
        from models import CollectionEntry
        try:
            settings = json.loads(slot.settings_json or "{}")
        except (ValueError, TypeError):
            settings = {}
        if not isinstance(settings, dict):
            settings = {}
        mode = settings.get("guest_admission_mode", "legacy")
        if mode in ("random", "none"):
            return {"available": 0, "cost": 0}
        cap = self.get_collection_two_limits()["guest"]
        if mode == "e":
            cost = settings.get("guest_e_cost")
            if type(cost) is not int or not 1 <= cost <= 1000000000:
                return {"available": 0, "cost": 0}
            paid_cap = cap
        else:
            cost = self._live_plus_guest_cost()
            paid_cap = cap * self._live_plus_guest_ratio() // 100
        approved = (self.db.query(CollectionEntry.receipt_status)
                    .filter(CollectionEntry.collection_id == slot.id,
                            CollectionEntry.role == "guest",
                            CollectionEntry.approved_at.is_not(None)).all())
        e_paid = sum(x.receipt_status == "redeemed_e" for x in approved)
        return {
            "available": max(0, min(cap-len(approved),paid_cap-e_paid)),
            "cost": cost,
        }

    def redeem_collection_two_e_guest(self, user_id: int, expected_cost: int,
                                      *, display_name: str = "", username: str = "",
                                      android_round=None, android_actor=None):
        """Atomically pay from shared E ledger and approve exactly one slot-two guest."""
        from models import CollectionEntry, CollectionSlot, PlusPoint
        if not self._valid_collection_profile_id(user_id):
            raise ValueError("Игровой профиль не найден или недопустим")
        if type(expected_cost) is not int or not 0 < expected_cost <= 10**9:
            raise ValueError("Некорректная стоимость участия")
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            self._guard_migration_wallet(user_id)
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=2).with_for_update().first())
            if slot is None or slot.status != "open":
                raise ValueError("Сбор №2 уже закрыт — Е не списаны")
            self._android_check_round(2, android_round, slot, required=android_actor is not None)
            if slot.mode == "test":
                raise ValueError("В тестовом сборе Е не списываются")
            if (self.db.query(CollectionEntry)
                    .filter_by(collection_id=slot.id, user_id=user_id).first()) is not None:
                raise ValueError("Вы уже подали заявку в сбор №2 — Е не списаны")
            limit = self.get_collection_two_e_guest_availability()
            if limit["available"] <= 0:
                raise ValueError("Места гостя за Е в сборе №2 закончились — Е не списаны")
            if limit["cost"] != expected_cost:
                raise ValueError("Стоимость участия изменилась — подтвердите новую цену")
            wallet_user_id = abs(user_id)
            self._lock_plus_wallet(wallet_user_id)
            if android_actor is not None:
                self._android_guest_identity(wallet_user_id, user_id)
            self._check_paid_guest_weekly_limit(wallet_user_id)
            chat_id = self.get_guest_wallet_chat_id()
            if not chat_id:
                raise ValueError("Общий Е-баланс не настроен — Е не списаны")
            balance = self.get_user_plus_total(chat_id, wallet_user_id)
            if balance < expected_cost:
                raise ValueError("Недостаточно Е-баллов для участия гостем")
            registry = self.get_nickname_tag(user_id)
            primary = self.get_participant(user_id)
            self.db.add(CollectionEntry(
                collection_id=slot.id, user_id=user_id,
                display_name=str(display_name or (primary.name if primary else "") or "")[:255],
                username=str(username or (primary.username if primary else "") or "")[:255],
                game_nickname=str((registry.game_nickname if registry else None)
                                  or (primary.game_nickname if primary else "") or "")[:100],
                game_tag=str((registry.game_tag if registry else None)
                             or (primary.game_tag if primary else "") or "")[:50],
                role="guest", is_guest=True, tickets=0, ruby_amount=0, total_price=0,
                receipt_status="redeemed_e", approved_at=datetime.now(),
            ))
            self._remember_guest_payment(2, user_id, PlusPoint(chat_id=chat_id, giver_id=wallet_user_id,
                                  receiver_id=wallet_user_id, amount=-expected_cost,
                                  reason="redeem_guest2"))
            self._android_collection_audit(android_actor, "guest_e", 2, user_id, {"charged": expected_cost})
            self.db.commit()
            return {"charged": expected_cost, "balance": balance-expected_cost}
        except Exception:
            self.db.rollback()
            raise

    def admin_confirm_guest_tags(self, slot_number: int, tags: list, *, expected_round_token: str, android_actor=None, random_draw=False):
        """Confirm a pasted winner list atomically in one explicitly pinned round."""
        from models import CollectionSlot, CollectionEntry
        from sqlalchemy import text
        if slot_number not in (1, 2) or not isinstance(expected_round_token, str):
            raise ValueError("Выберите сбор заново")
        if random_draw and android_actor is None:
            raise ValueError("Требуется администратор")
        if not random_draw and (not tags or any(not isinstance(tag, str) or not tag.strip() for tag in tags)):
            raise ValueError("Пришлите теги гостей по одному на строку")
        tags = list(dict.fromkeys(tag.strip().casefold() for tag in tags))
        try:
            if slot_number == 1:
                self._lock_primary_collection_capacity()
                if self._primary_live_setting("collection_open", "0") != "1":
                    raise ValueError("Сбор №1 закрыт")
                token = self._primary_live_setting("collection_1_collector_round_token", "")
                if self._primary_guest_mode() in ("e", "none"):
                    raise ValueError("Бесплатные гости в сборе №1 отключены")
                rows = self.db.query(Participant).with_for_update().all()
                candidates = [p for p in rows if p.role == ParticipantRole.PENDING and p.is_guest
                              and p.pending_role not in (ParticipantRole.DONAT, ParticipantRole.RUBY)
                              and p.receipt_status not in ("pending", "processing")]
                free = self._primary_capacity_limits()["guest"] - sum(
                    p.role == ParticipantRole.GUEST for p in rows)
            else:
                if self.db.get_bind().dialect.name == "sqlite":
                    self.db.execute(text("BEGIN IMMEDIATE"))
                slot = self.db.query(CollectionSlot).filter_by(slot_number=2).with_for_update().first()
                if slot is None or slot.status != "open":
                    raise ValueError("Сбор №2 закрыт")
                settings = json.loads(slot.settings_json or "{}")
                if not isinstance(settings, dict):
                    raise ValueError("Настройки сбора №2 повреждены")
                token = str(settings.get("collector_round_token") or "")
                if settings.get("guest_admission_mode", "legacy") in ("e", "none"):
                    raise ValueError("Бесплатные гости в сборе №2 отключены")
                rows = self.db.query(CollectionEntry).filter_by(collection_id=slot.id).with_for_update().all()
                candidates = [e for e in rows if e.role == "guest" and e.is_guest
                              and e.approved_at is None and e.receipt_status != "rejected"]
                free = self.get_collection_two_capacity()["guest"]["free"]
            if str(token or "") != expected_round_token:
                raise ValueError(f"Сбор №{slot_number} сменился. Выберите его заново")
            matched = []
            if random_draw:
                from account_access import require_collection_identity
                from secrets import SystemRandom
                self._android_check_receipt_admin(android_actor)
                if slot_number == 1:
                    if (self._primary_guest_mode() != "random" or
                        self._primary_live_setting("collection_test_mode", "0") == "1" or
                        self._primary_live_setting("randomizer_triggered", "0") == "1" or
                        self._primary_live_setting("collection_1_game_invite_published_token", "") == token):
                        raise ValueError("Рандомайзер недоступен или уже запускался")
                elif (settings.get("guest_admission_mode") != "random" or slot.mode == "test" or
                      settings.get("randomizer_triggered") is True or settings.get("game_invitation")):
                    raise ValueError("Рандомайзер недоступен или уже запускался")
                eligible = []
                for person in candidates:
                    try:
                        require_collection_identity(self.db, person.user_id)
                    except ValueError:
                        continue
                    eligible.append(person)
                if free <= 0 or not eligible:
                    raise ValueError("Нет свободных мест или подходящих кандидатов")
                matched = SystemRandom().sample(eligible, min(free, len(eligible)))
            for tag in tags:
                matches = [p for p in candidates if (p.game_tag or "").strip().casefold() == tag]
                if len(matches) != 1:
                    raise ValueError(f"Тег {tag} не найден среди однозначных кандидатов сбора №{slot_number}")
                matched.append(matches[0])
            if len(matched) > free:
                raise ValueError(f"В сборе №{slot_number} свободно гостевых мест: {max(0, free)}")
            result = []
            for person in matched:
                person.approved_at = datetime.now()
                person.receipt_status = "none" if slot_number == 1 else "not_required"
                if slot_number == 1:
                    person.role = ParticipantRole.GUEST
                    person.tickets = person.ruby_amount = person.total_price = 0
                    person.paid = person.guest_via_plus = False
                result.append((person.user_id, person.game_nickname or
                               (person.name if slot_number == 1 else person.display_name) or str(person.user_id)))
            if slot_number == 1:
                marker = self.db.query(Settings).filter_by(key="randomizer_triggered").first()
                if marker is None:
                    self.db.add(Settings(key="randomizer_triggered", value="1"))
                else:
                    marker.value = "1"
            else:
                settings["randomizer_triggered"] = True
                slot.settings_json = json.dumps(settings, ensure_ascii=False)
            if random_draw:
                self._android_collection_audit(android_actor, "random_draw", slot_number, 0,
                    {"round": expected_round_token, "winners": [uid for uid, _ in result]})
            self.db.commit()
            if slot_number == 1:
                Database._settings_cache.pop("randomizer_triggered", None)
            return result
        except Exception:
            self.db.rollback()
            raise

    def review_collection_guest(self, user_id: int, approve: bool):
        """Approve or reject a guest candidate without requiring payment."""
        from models import CollectionEntry, CollectionSlot
        if not self._valid_collection_profile_id(user_id) or type(approve) is not bool:
            raise ValueError("Некорректное решение по гостю")
        try:
            # SQLite ignores SELECT FOR UPDATE. Serialize guest approvals
            # before checking the capacity to prevent concurrent overbooking.
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=2).with_for_update().first())
            if slot is None or slot.status != "open":
                raise ValueError("Гостевые заявки можно проверять только в открытом сборе")
            settings = json.loads(slot.settings_json or "{}")
            if settings.get("guest_admission_mode", "legacy") in ("e", "none"):
                raise ValueError("Бесплатное подтверждение гостей отключено")
            entry = (self.db.query(CollectionEntry)
                     .filter_by(collection_id=slot.id, user_id=user_id)
                     .with_for_update().first())
            if (entry is None or not entry.is_guest or entry.role != "guest"
                    or entry.approved_at is not None or entry.receipt_status == "rejected"):
                raise ValueError("Заявка гостя уже обработана или не существует")
            if approve:
                accepted = (self.db.query(CollectionEntry)
                            .filter_by(collection_id=slot.id, is_guest=True)
                            .filter(CollectionEntry.approved_at.is_not(None)).count())
                if accepted >= self.get_collection_two_limits()["guest"]:
                    raise ValueError("Лимит гостей сбора №2 исчерпан")
            entry.approved_at = datetime.now() if approve else None
            entry.receipt_status = "not_required" if approve else "rejected"
            self.db.commit()
            self.db.refresh(entry)
            return entry
        except Exception:
            self.db.rollback()
            raise

    def review_collection_receipt(self, slot_number: int, user_id: int, approve: bool, expected_receipt_token: str = None, *, require_identity=False, sanction_actor=None, android_round=None, android_actor=None):
        """Approve/reject only an actually pending receipt in the given slot."""
        if slot_number not in (1, 2) or not self._valid_collection_profile_id(user_id):
            raise ValueError("Некорректный сбор или пользователь")
        if not isinstance(approve, bool):
            raise ValueError("Решение должно быть логическим значением")
        try:
            from models import CollectionEntry, CollectionSlot
            # SQLite ignores SELECT FOR UPDATE, so take the write lock before
            # reading collection status and the pending receipt.
            if slot_number == 2 and self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            self._guard_migration_wallet(user_id, android_actor or 0)
            # Lock collection status before entry, matching collection closing
            # lock order. A late review cannot race with finalization.
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=slot_number)
                    .with_for_update().first())
            self._android_check_round(slot_number, android_round, slot, required=android_actor is not None)
            self._android_check_receipt_admin(android_actor)
            if require_identity and approve:
                from account_access import require_collection_identity
                require_collection_identity(self.db, user_id)
            if slot is None:
                raise ValueError("Сбор не найден")
            if slot_number == 2 and (slot.status != "open" or slot.mode == "test"):
                raise ValueError("Чеки второго сбора можно проверять только в открытом реальном сборе")
            entry = (self.db.query(CollectionEntry)
                     .filter_by(collection_id=slot.id, user_id=user_id)
                     .with_for_update().first())
            if require_identity and approve and entry is not None:
                from account_access import complete_identity
                if not complete_identity(entry.game_nickname, entry.game_tag):
                    raise ValueError("В заявке отсутствуют игровой ник и тег. Подайте заявку заново.")
            if (entry is None or entry.receipt_status != "pending"
                    or not isinstance(entry.receipt_file_id, str)
                    or not entry.receipt_file_id.strip()):
                raise ValueError("Нет чека, ожидающего проверки")
            if expected_receipt_token is not None:
                import hashlib
                actual_token = hashlib.sha256(entry.receipt_file_id.encode("utf-8")).hexdigest()[:16]
                if not __import__("hmac").compare_digest(actual_token, expected_receipt_token):
                    raise ValueError("Этот чек устарел. Откройте актуальные чеки сбора №2")
            if slot_number == 2 and approve:
                # Imported/legacy applications may predate registration limits.
                # Revalidate the *approved* roster under the slot row lock.
                thresholds = self.get_collection_two_thresholds()
                accepted = (self.db.query(CollectionEntry)
                            .filter_by(collection_id=slot.id, role=entry.role)
                            .filter(CollectionEntry.approved_at.is_not(None)).all())
                role_cap = thresholds["max_donat" if entry.role == "donat" else "max_ruby"]
                if len(accepted) >= role_cap:
                    raise ValueError("Места этой роли в сборе №2 уже заняты")
                if entry.role == "donat":
                    total = sum(max(0, int(item.tickets or 0)) for item in accepted)
                    if total + int(entry.tickets or 0) > thresholds["max_tickets"]:
                        raise ValueError("Лимит билетов сбора №2 уже исчерпан")
            entry.receipt_status = "approved" if approve else "rejected"
            entry.approved_at = datetime.now() if approve else None
            if slot_number == 2 and approve:
                marker = self.db.query(Settings).filter_by(
                    key=f"scm_transfer_pending_receipt:2:{user_id}").first()
                if marker is not None:
                    marker.value = ""
            approval_id = None
            if approve and entry.role == "donat" and sanction_actor is not None:
                from receipt_discipline import record_approval
                approval_id = record_approval(self.db, sanction_actor, user_id, f"Сбор №{slot_number}")
            if slot_number == 2 and approve:
                from hashlib import sha256
                # Store the verdict and its warning link in the same transaction.
                key = f"scm2_review:{user_id}"
                value = json.dumps({"entry_id": entry.id, "proof": sha256(entry.receipt_file_id.encode("utf-8")).hexdigest(),
                                    "approved_at": entry.approved_at.isoformat(), "actor": sanction_actor,
                                    "approval_id": approval_id}, ensure_ascii=False)
                saved = self.db.query(Settings).filter_by(key=key).first()
                if saved is None:
                    self.db.add(Settings(key=key, value=value))
                else:
                    saved.value = value
            from party_android_application_history import record_decision
            record_decision(self,slot_number,entry,entry.receipt_status,sanction_actor or android_actor,approval_id)
            self._android_collection_audit(android_actor, "receipt_approve" if approve else "receipt_reject", slot_number, user_id, {"approval_id": approval_id})
            self.db.commit()
            self.db.refresh(entry)
            entry.discipline_approval_id = approval_id
            return entry
        except Exception:
            self.db.rollback()
            raise

    def admin_place_participant_in_round(self, slot_number: int, user_id: int,
                                         role: ParticipantRole, amount: int = 1,
                                         *, new_profile: dict = None,
                                         expected_round_token: str = None,
                                         android_actor=None, android_tag=None,
                                         android_reason=None, android_allocate=False):
        """Atomic admin-paid/manual registration into explicitly selected live round.

        For round #1 the Participant carries participation as before. For #2
        only CollectionEntry carries role, approval and quantities; the global
        Participant is only a pending bot profile. A stale/closed round never
        receives a participant, and no existing receipt is silently replaced.
        """
        from sqlalchemy import text
        from models import CollectionSlot, CollectionEntry
        if slot_number not in (1, 2):
            raise ValueError("Сначала выберите сбор №1 или №2")
        if not isinstance(role, ParticipantRole) or role not in (
                ParticipantRole.DONAT, ParticipantRole.RUBY, ParticipantRole.GUEST):
            raise ValueError("Выберите корректную роль")
        if type(user_id) is not int or user_id == 0:
            raise ValueError("Некорректный Telegram ID")
        if type(amount) is not int or amount < 1 or amount > 100000:
            raise ValueError("Количество должно быть положительным")
        if role == ParticipantRole.GUEST and amount != 1:
            raise ValueError("Гостевое место назначается только одно")
        existing_no_id = (self.get_participant(user_id)
                          if -1_000_000 < user_id < 0 else None)
        valid_existing_no_id = (
            existing_no_id is not None
            and existing_no_id.external_member is True
            and existing_no_id.name == "Без регистрации"
            and bool((existing_no_id.game_nickname or "").strip())
            and bool((existing_no_id.game_tag or "").strip())
        )
        if user_id < 0 and not valid_existing_no_id and not (
            new_profile is not None and -1_000_000 < user_id < 0
            and new_profile.get("external_member") is True
            and new_profile.get("name") == "Без регистрации"
        ) and not self._valid_collection_profile_id(user_id):
            raise ValueError("Второй профиль или участник «Без ID» не найден")
        if new_profile is not None:
            if new_profile.get("user_id") != user_id:
                raise ValueError("Данные нового профиля не совпадают с Telegram ID")
            if not (new_profile.get("game_nickname") and new_profile.get("game_tag")):
                raise ValueError("Для нового участника нужны ник и тег")

        try:
            # Android manual identities share the primary lock across both rounds.
            if android_actor is not None:
                self._lock_primary_collection_capacity()
                self._android_check_receipt_admin(android_actor)
            if slot_number == 1:
                if android_actor is None:
                    self._lock_primary_collection_capacity()
                if self._primary_live_setting("collection_open", "0") != "1":
                    raise ValueError("Сбор №1 закрыт — участник не добавлен")
                if expected_round_token is not None:
                    token = self._primary_live_setting("collection_1_collector_round_token", "")
                    if str(token) != str(expected_round_token):
                        raise ValueError("Сбор №1 уже сменился. Откройте форму заново")
            else:
                if android_actor is None and self.db.get_bind().dialect.name == "sqlite":
                    self.db.execute(text("BEGIN IMMEDIATE"))
                round_row = (self.db.query(CollectionSlot)
                             .filter_by(slot_number=2).with_for_update().first())
                if round_row is None or round_row.status != "open":
                    raise ValueError("Сбор №2 закрыт — участник не добавлен")
                try:
                    round_settings = json.loads(round_row.settings_json or "{}")
                except (TypeError, ValueError) as exc:
                    raise ValueError("Настройки сбора №2 повреждены") from exc
                if not isinstance(round_settings, dict):
                    raise ValueError("Настройки сбора №2 повреждены")
                if expected_round_token is not None and str(
                    round_settings.get("collector_round_token") or ""
                ) != str(expected_round_token):
                    raise ValueError("Сбор №2 уже сменился. Откройте форму заново")
                if round_settings.get("game_invitation"):
                    raise ValueError("Приглашения сбора №2 уже отправлены")

            if android_actor is not None:
                from account_access import access_reason, complete_identity
                if slot_number == 1 and self._primary_live_setting("collection_1_game_invite_published_token", "") == expected_round_token:
                    raise ValueError("Приглашения сбора №1 уже отправлены")
                if android_allocate:
                    if not new_profile or user_id != -1 or new_profile.get("name") != "Без регистрации":
                        raise ValueError("Неверный временный профиль")
                    nick, tag = new_profile["game_nickname"], new_profile["game_tag"]
                    if (self.get_participant_by_tag(tag) or self.find_claimable_no_registration(nick, tag)
                            or self.db.query(NicknameRegistry.id).filter(func.lower(NicknameRegistry.game_tag) == tag.lower()).first()):
                        raise ValueError("Ник или тег уже используется. Выберите существующую запись.")
                    # Reserve an unused synthetic ID in the same transaction as admission.
                    counter = self.db.query(Settings).filter_by(key="next_synthetic_user_id").with_for_update().first()
                    smallest = self.db.query(func.min(Participant.user_id)).filter(Participant.user_id < 0, Participant.user_id > -1000000).scalar() or 0
                    user_id = min(0, int(counter.value) if counter else 0, smallest) - 1
                    if user_id <= -1000000:
                        raise ValueError("Исчерпан диапазон временных профилей")
                    if counter is None:
                        self.db.add(Settings(key="next_synthetic_user_id", value=str(user_id)))
                    else:
                        counter.value = str(user_id)
                    new_profile = dict(new_profile, user_id=user_id)
                else:
                    existing = self.get_participant(user_id)
                    if not existing or not complete_identity(existing.game_nickname, existing.game_tag) or (existing.game_tag or "").strip().casefold() != android_tag.casefold():
                        raise ValueError("Игровой профиль изменился. Выберите участника заново.")
                    if not (-1000000 < user_id < 0) and access_reason(self.db, abs(user_id), staff=True):
                        raise ValueError("Пользователь заблокирован")
                    if slot_number == 1 and (existing.pending_role in (ParticipantRole.DONAT, ParticipantRole.RUBY) or existing.receipt_status in ("pending", "processing")):
                        raise ValueError("У пользователя уже есть заявка или чек. Обработайте их отдельно.")

            participant = (self.db.query(Participant).filter_by(user_id=user_id)
                           .with_for_update().first())
            if new_profile is not None and participant is not None:
                raise ValueError("Пользователь уже зарегистрирован в базе")
            if new_profile is None and participant is None:
                raise ValueError("Пользователь не найден в базе")
            if participant is None:
                # Never create a paid legacy participant for collection #2:
                # its primary profile must remain neutral/pending.
                participant = Participant(
                    **{key: value for key, value in new_profile.items()
                       if hasattr(Participant, key)},
                )
                participant.role = ParticipantRole.PENDING
                participant.tickets = 0
                participant.ruby_amount = 0
                participant.total_price = 0
                participant.paid = False
                participant.receipt_status = "none"
                self.db.add(participant)

            if slot_number == 1:
                if new_profile is None and (
                    participant.role != ParticipantRole.PENDING
                    or participant.receipt_status in ("pending", "processing", "approved")
                    and participant.receipt_file_id
                ):
                    raise ValueError("У участника уже есть роль или чек в сборе №1")
                if role in (ParticipantRole.DONAT, ParticipantRole.RUBY):
                    self._check_primary_role_capacity(participant, role, amount)
                else:
                    if self._primary_guest_mode() in ("e", "none"):
                        raise ValueError("Бесплатные гости в сборе №1 отключены")
                    if len(self.get_participants_by_role(ParticipantRole.GUEST)) >= (
                            self._primary_capacity_limits()["guest"]):
                        raise ValueError("В сборе №1 закончились гостевые места")
                participant.role = role
                participant.tickets = amount if role == ParticipantRole.DONAT else 0
                participant.ruby_amount = amount if role == ParticipantRole.RUBY else 0
                participant.total_price = (amount * int(
                    self._primary_live_setting("price_per_ticket", "0") or 0)
                    if role == ParticipantRole.DONAT else 0)
                participant.paid = role in (ParticipantRole.DONAT, ParticipantRole.RUBY)
                participant.receipt_status = "approved" if participant.paid else "none"
                participant.approved_at = datetime.now()
                participant.is_guest = role == ParticipantRole.GUEST
                result = participant
            else:
                if self.get_collection_entry(2, user_id) is not None:
                    raise ValueError("Пользователь уже записан в сбор №2")
                capacity = self.get_collection_two_capacity()
                kind = role.value
                if kind in ("donat", "ruby"):
                    if round_settings.get("allow_" + kind) is False:
                        raise ValueError("Эта роль отключена в сборе №2")
                    if capacity[kind]["free"] < 1:
                        raise ValueError("Свободных мест для этой роли в сборе №2 нет")
                    lower_limit = round_settings.get(
                        "min_tickets" if kind == "donat" else "min_ruby", 1)
                    if isinstance(lower_limit, int) and amount < lower_limit:
                        raise ValueError(f"Минимальное количество: {lower_limit}")
                    if kind == "donat" and amount > capacity["tickets"]["free"]:
                        raise ValueError("Билетов в сборе №2 недостаточно")
                else:
                    if round_settings.get("guest_admission_mode", "none") in ("none", "e"):
                        raise ValueError("Бесплатные гости в сборе №2 отключены")
                    if capacity["guest"]["free"] < 1:
                        raise ValueError("Гостевые места в сборе №2 закончились")
                tariffs = self.get_collection_two_tariffs()
                ticket_cost = int(tariffs[0]) if tariffs else 0
                entry = CollectionEntry(
                    collection_id=round_row.id, user_id=user_id,
                    display_name=str(participant.name or "")[:255],
                    username=str(participant.username or "")[:255],
                    game_nickname=str(participant.game_nickname or "")[:100],
                    game_tag=str(participant.game_tag or "")[:50],
                    role=kind,
                    tickets=amount if kind == "donat" else 0,
                    ruby_amount=amount if kind == "ruby" else 0,
                    total_price=amount * ticket_cost if kind == "donat" else 0,
                    is_guest=kind == "guest",
                    receipt_status="approved" if kind != "guest" else "not_required",
                    approved_at=datetime.now(),
                )
                self.db.add(entry)
                result = entry
            if android_actor is not None:
                self._android_collection_audit(android_actor, "manual_add", slot_number, user_id,
                    {"role": role.value, "amount": amount, "reason": android_reason,
                     "external_payment": role != ParticipantRole.GUEST, "new_profile": bool(android_allocate)})
            self.db.commit()
            if android_allocate:
                self.__class__._settings_cache.pop("next_synthetic_user_id", None)
            self.db.refresh(result)
            return result
        except Exception:
            self.db.rollback()
            raise

    def register_primary_manual_participant(self, data: Dict) -> Participant:
        """Manual insertion respects the sold-out limit in a single transaction."""
        user_id = data.get("user_id")
        role = data.get("role", ParticipantRole.PENDING)
        # The admin wizard uses -1, -2... for people without Telegram IDs.
        # Permit those IDs ONLY when the wizard marks this explicitly as an
        # external, no-registration record. Ordinary negative IDs remain invalid
        # here, including the second profile of a real Telegram user.
        no_id = (type(user_id) is int and -1000000 < user_id < 0
                 and data.get("external_member") is True
                 and data.get("name") == "Без регистрации")
        if type(user_id) is not int or (user_id <= 0 and not no_id):
            raise ValueError("Некорректный ID пользователя")
        try:
            self._lock_primary_collection_capacity()
            if self.get_participant(user_id):
                raise ValueError("Пользователь уже существует")
            if role in (ParticipantRole.DONAT, ParticipantRole.RUBY):
                amount = data.get("tickets") if role == ParticipantRole.DONAT else data.get("ruby_amount")
                candidate = Participant(user_id=user_id, name=str(data.get("name") or ""),
                                        role=ParticipantRole.PENDING)
                self._check_primary_role_capacity(candidate, role, amount)
            elif role == ParticipantRole.GUEST:
                if self._primary_guest_mode() in ("e", "none"):
                    raise ValueError("Бесплатные гостевые места в этом сборе недоступны")
                if self._primary_live_setting("collection_open", "0") != "1":
                    raise ValueError("Сбор №1 уже закрыт")
                if len(self.get_participants_by_role(ParticipantRole.GUEST)) >= self._primary_capacity_limits()["guest"]:
                    raise ValueError("Места для гостей уже заняты")
            return self.add_participant(data)
        except Exception:
            self.db.rollback()
            raise

    # ===== УЧАСТНИКИ =====


    def add_participant(self, participant_data: Dict) -> Participant:
        try:
            participant = Participant(**participant_data)
            self.db.add(participant)
            self.db.commit()
            self.db.refresh(participant)
            logger.info(f"✅ Добавлен участник: {participant.name}")
            return participant
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка добавления участника: {e}")
            raise


    def get_participant(self, user_id: int) -> Optional[Participant]:
        return self.db.query(Participant).filter(Participant.user_id == user_id).first()

    def import_participant(self, data: Dict) -> Participant:
        """Восстанавливает участника из полного экспорта - находит по
        user_id (не по username/тегу - они могут меняться, id постоянен),
        обновляет если уже есть, создаёт если нет. Используется при
        переустановке/переносе бота через "📥 Импорт SCM"."""
        user_id = data['user_id']
        p = self.get_participant(user_id)
        if p:
            for key, value in data.items():
                if key != 'user_id' and hasattr(p, key):
                    setattr(p, key, value)
        else:
            p = Participant(**{k: v for k, v in data.items() if hasattr(Participant, k)})
            self.db.add(p)
        self.db.commit()
        return p

    # ===== ВТОРОЙ ПРОФИЛЬ (один Telegram-аккаунт - до двух игровых профилей) =====
    # Второй профиль хранится КАК ОБЫЧНЫЙ Participant, только с "виртуальным"
    # user_id = -(реальный Telegram ID). Отрицательные ID никогда не возникают
    # у настоящих Telegram-аккаунтов, поэтому это безопасно и не пересекается
    # с реальными людьми. Благодаря этому трюку второй профиль АВТОМАТИЧЕСКИ
    # правильно участвует во всех списках/статистике/лимитах и т.д. -
    # им не нужно ничего знать про "виртуальность", это просто ещё один участник.
    # Единственное, что требует ручной обработки - реальная отправка сообщений
    # в Telegram (там всегда используется abs(user_id), см. resolve_chat_id
    # в handlers.py) и переключение "от чьего лица сейчас действует человек".

    def get_second_profile(self, real_user_id: int) -> Optional[Participant]:
        return self.get_participant(-real_user_id)

    def create_second_profile(self, real_user_id: int, name: str, username: str,
                               nickname: str, tag: str) -> Participant:
        return self.add_participant({
            'user_id': -real_user_id,
            'name': name,
            'username': username,
            'game_nickname': nickname,
            'game_tag': tag,
            'role': ParticipantRole.PENDING,
            'tickets': 0,
            'ruby_amount': 0,
            'total_price': 0,
        })

    def delete_second_profile(self, real_user_id: int) -> bool:
        p = self.get_second_profile(real_user_id)
        if not p:
            return False
        if self.get_collection_entry(2, -real_user_id) is not None:
            raise ValueError(
                "Второй профиль участвует в сборе №2. Удаление до окончания "
                "и очистки этого сбора невозможно."
            )
        from models import ParticipantRole
        if (p.role != ParticipantRole.PENDING or
                p.receipt_status in ("pending", "approved", "processing")):
            raise ValueError(
                "У второго профиля есть участие или чек по сбору №1. "
                "Удаление до окончания и очистки этого сбора невозможно."
            )
        self.db.delete(p)
        self.db.commit()
        self.set_setting(f'active_profile_{real_user_id}', '1')
        return True

    def get_active_profile_slot(self, real_user_id: int) -> str:
        """'1' - основной профиль (обычный Telegram ID), '2' - второй профиль."""
        return self.get_setting(f'active_profile_{real_user_id}', '1')

    def set_active_profile_slot(self, real_user_id: int, slot: str):
        self.set_setting(f'active_profile_{real_user_id}', slot)

    def get_effective_user_id(self, real_user_id: int) -> int:
        """ID, с которым сейчас нужно работать при регистрации/оплате/профиле -
        реальный Telegram ID, либо виртуальный ID второго профиля, если он
        сейчас выбран активным."""
        if self.get_active_profile_slot(real_user_id) == '2' and self.get_second_profile(real_user_id):
            return -real_user_id
        return real_user_id

    def get_participant_by_username(self, username: str) -> Optional[Participant]:
        """Ищет участника по юзернейму (без @, регистр не важен)."""
        clean = username.lstrip('@')
        return self.db.query(Participant).filter(Participant.username.ilike(clean)).first()

    def get_participant_by_tag(self, tag: str) -> Optional[Participant]:
        """Exact case-insensitive tag lookup; underscores and % are literal.

        Using ILIKE(tag) treated '_' and '%' as SQL wildcards, which could
        incorrectly report another player's distinct tag as already occupied.
        """
        from sqlalchemy import func
        tag = (tag or "").strip()
        if not tag:
            return None
        return (self.db.query(Participant)
                .filter(func.lower(Participant.game_tag) == tag.lower())
                .order_by(Participant.user_id).first())

    def get_all_participants(self) -> List[Participant]:
        """Сортировка по времени первого одобрения чека (approved_at) - так
        список отражает порядок ОПЛАТЫ, а не порядок регистрации ника/тега в
        группе (участник мог написать +ник давно, а оплатить позже - раньше
        список путал людей этим, кто заплатил первым визуально был не первым).
        У кого approved_at ещё нет (не оплачено/PENDING) - идут в конце."""
        return (self.db.query(Participant)
                .order_by(Participant.approved_at.is_(None), Participant.approved_at, Participant.id)
                .all())

    def get_participants_by_role(self, role: ParticipantRole) -> List[Participant]:
        return (self.db.query(Participant).filter(Participant.role == role)
                .order_by(Participant.approved_at.is_(None), Participant.approved_at, Participant.id)
                .all())


    def get_participants_by_type(self, ptype: str) -> List[Participant]:
        if ptype == 'donat':
            return self.get_participants_by_role(ParticipantRole.DONAT)
        elif ptype == 'ruby':
            return self.get_participants_by_role(ParticipantRole.RUBY)
        elif ptype == 'guest':
            return self.get_participants_by_role(ParticipantRole.GUEST)
        return []


    def get_guests(self) -> List[Participant]:
        return self.get_participants_by_role(ParticipantRole.GUEST)


    def get_eligible_participants(self) -> List[Participant]:
        all_participants = self.get_all_participants()
        eligible = []
        for p in all_participants:
            if p.role == ParticipantRole.PENDING:
                continue
            if p.role == ParticipantRole.GUEST:
                eligible.append(p)
            elif p.paid:
                eligible.append(p)
        return eligible

    def get_pending_receipts(self) -> List[Participant]:
        """Only uploaded first-round receipts; a reserved seat is not an uploaded check."""
        candidates = (self.db.query(Participant)
                      .filter(Participant.receipt_status == 'pending')
                      .filter(Participant.receipt_file_id.is_not(None))
                      .all())
        return [p for p in candidates if isinstance(p.receipt_file_id, str)
                and p.receipt_file_id.strip()]

    def confirm_meeting_attendance(self, user_id: int) -> bool:
        """Отмечает, что участник подтвердил присутствие на встрече"""
        try:
            participant = self.get_participant(user_id)
            if not participant:
                return False
            participant.meeting_confirmed = True
            self.db.commit()
            return True
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка подтверждения встречи: {e}")
            return False

    def all_eligible_confirmed(self) -> bool:
        """Проверяет, подтвердили ли ВСЕ приглашённые участие во встрече"""
        eligible = self.get_eligible_participants()
        if not eligible:
            return False
        return all(p.meeting_confirmed for p in eligible)

    def reset_meeting_confirmations(self):
        """Сбрасывает отметки подтверждения (для нового сбора)"""
        try:
            for p in self.get_all_participants():
                p.meeting_confirmed = False
            self.db.commit()
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка сброса подтверждений встречи: {e}")


    def delete_participant(self, user_id: int) -> bool:
        try:
            self._guard_migration_wallet(user_id)
            participant = self.get_participant(user_id)
            if participant:
                name = participant.name  # забираем ДО delete+commit - после этого
                # обращение к полям удалённой строки может кинуть ObjectDeletedError
                self.db.query(ParticipationHistory).filter(ParticipationHistory.user_id == user_id).delete()
                self.db.delete(participant)
                self.db.commit()
                logger.info(f"✅ Удален участник: {name}")
                return True
            return False
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка удаления участника: {e}")
            return False


    def update_participant(self, user_id: int, data: Dict) -> Optional[Participant]:
        try:
            starting_payment = data.get('pending_role') in (ParticipantRole.DONAT, ParticipantRole.RUBY)
            if starting_payment:
                self._lock_primary_collection_capacity()
            self._guard_migration_wallet(user_id)
            participant = self.get_participant(user_id)
            if participant:
                if starting_payment:
                    if participant.receipt_status == 'pending' and participant.receipt_file_id:
                        raise ValueError("Чек уже на проверке — дождитесь решения администратора")
                    key = f"primary_payment_started:{user_id}"
                    timer = self.db.query(Settings).filter_by(key=key).first()
                    if timer is None:
                        timer = Settings(key=key)
                        self.db.add(timer)
                    timer.value = str(time.time())
                for key, value in data.items():
                    if hasattr(participant, key):
                        setattr(participant, key, value)
                # Explicit edits of the primary game identity must reach the
                # topic registry as well. Never overwrite a second profile.
                if user_id > 0 and ("game_nickname" in data or "game_tag" in data):
                    nickname = (participant.game_nickname or "").strip()
                    tag = (participant.game_tag or "").strip()
                    if nickname and tag:
                        registry = self.db.query(NicknameRegistry).filter_by(
                            user_id=user_id).first()
                        if registry is not None:
                            registry.game_nickname = nickname
                            registry.game_tag = tag
                        self._sync_active_collection_identity(user_id, nickname, tag)
                self.db.commit()
                self.db.refresh(participant)
                logger.info(f"✅ Обновлен участник: {participant.name}")
                return participant
            return None
        except ValueError:
            self.db.rollback()
            raise
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка обновления участника: {e}")
            return None


    def clear_all_participants(self):
        try:
            self._lock_primary_collection_capacity()
            from party_android_recovery_barrier import BARRIERS, WriteBarrierError
            if self.db.execute(BARRIERS.select().limit(1)).first():
                raise WriteBarrierError('account_frozen')
            self._guard_migration_wallet(*(uid for uid, in self.db.query(Participant.user_id).all()),
                                         *(uid for uid, in self.db.query(ParticipationHistory.user_id).distinct().all()))
            self.db.query(ParticipationHistory).delete()
            self.db.query(Participant).delete()
            self.db.commit()
            logger.info("✅ Все участники и история удалены")
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка очистки участников: {e}")


    def set_user_role(self, user_id: int, role: ParticipantRole) -> bool:
        try:
            self._guard_migration_wallet(user_id)
            participant = self.get_participant(user_id)
            if not participant:
                return False
            participant.role = role
            self.db.commit()
            return True
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка установки роли: {e}")
            return False


    def can_assign_role(self, user_id: int, role: ParticipantRole) -> tuple[bool, str]:
        participant = self.get_participant(user_id)
        if not participant:
            return False, "Пользователь не найден"


        if participant.role != ParticipantRole.PENDING:
            return False, f"У вас уже есть роль: {participant.role.value}"


        # БАГ, который это чинит: тут проверялись только лимиты МЕСТ
        # (max_donat/max_ruby/max_guest), но не то, открыт ли сбор вообще.
        # Из-за этого, если админ уже ЗАКРЫЛ сбор, но у кого-то ещё оставались
        # свободные места по счётчику (например донатеров мало, а лимит
        # большой), человек всё равно мог выбрать роль и записаться в уже
        # закрытый сбор - "сбор закончился, а люди ещё записываются".
        collection_open = self.get_setting('collection_open', '0') == '1'
        if not collection_open and role != ParticipantRole.GUEST:
            return False, "Сбор участников уже закрыт"

        from config import config

        if role == ParticipantRole.DONAT:
            # Место резервирует только реально отправленный чек, который сейчас
            # ждёт решения администратора. Раньше сюда попадал ЛЮБОЙ pending_role:
            # человек мог выбрать роль, не прислать чек (или получить reject) и
            # навсегда занять последнее место. Отсюда визуально было 1-2 места,
            # а следующий пользователь получал «мест нет».
            pending_count = self.db.query(Participant).filter(
                Participant.role == ParticipantRole.PENDING,
                Participant.pending_role == ParticipantRole.DONAT,
                Participant.receipt_status == 'pending',
                func.length(func.trim(Participant.receipt_file_id)) > 0,
                Participant.user_id != user_id
            ).count()
            count = len(self.get_participants_by_role(ParticipantRole.DONAT)) + pending_count
            max_donat = int(self.get_setting('max_donat', str(config.MAX_DONAT)))
            if count >= max_donat:
                return False, "Места для донатеров заняты"
        elif role == ParticipantRole.RUBY:
            pending_count = self.db.query(Participant).filter(
                Participant.role == ParticipantRole.PENDING,
                Participant.pending_role == ParticipantRole.RUBY,
                Participant.receipt_status == 'pending',
                func.length(func.trim(Participant.receipt_file_id)) > 0,
                Participant.user_id != user_id
            ).count()
            count = len(self.get_participants_by_role(ParticipantRole.RUBY)) + pending_count
            max_ruby = int(self.get_setting('max_ruby', str(config.MAX_RUBY)))
            if count >= max_ruby:
                return False, "Места для спонсоров заняты"
        elif role == ParticipantRole.GUEST:
            count = len(self.get_participants_by_role(ParticipantRole.GUEST))
            max_guest = int(self.get_setting('max_guest', str(config.MAX_GUEST)))
            if count >= max_guest:
                return False, "Места для гостей заняты"


        return True, "OK"


    def _lock_primary_collection_capacity(self):
        """One shared admission lock for slot #1 across bot workers/administrators.

        SQLite SELECT FOR UPDATE is a no-op; PostgreSQL row locks on different
        participants are insufficient when checking aggregate remaining places.
        """
        from sqlalchemy import text
        dialect = self.db.get_bind().dialect.name
        if dialect == "sqlite":
            self.db.execute(text("BEGIN IMMEDIATE"))
        elif dialect == "postgresql":
            self.db.execute(text("SELECT pg_advisory_xact_lock(1396919601)"))

    def _primary_live_setting(self, key: str, default: str = "") -> str:
        """Never use the process-local 30s settings cache for admission checks."""
        row = self.db.query(Settings).filter(Settings.key == key).first()
        return row.value if row is not None and row.value else default

    def _primary_capacity_limits(self):
        from config import config
        # One fresh SQL projection, no process cache or stale ORM setting objects.
        keys = ("max_donat", "max_ruby", "max_guest", "max_tickets", "guest_admission_mode")
        values = dict(self.db.query(Settings.key, Settings.value).filter(Settings.key.in_(keys)).all())
        donat = int(values.get("max_donat") or str(config.MAX_DONAT))
        ruby = int(values.get("max_ruby") or str(config.MAX_RUBY))
        guest = int(values.get("max_guest") or str(config.MAX_GUEST))
        tickets = int(values.get("max_tickets") or str(donat))
        mode = values.get("guest_admission_mode") or "legacy"
        if (donat <= 0 and mode != "e") or mode == "none":
            guest = 0
        return {"donat": max(0, donat), "ruby": max(0, ruby),
                "guest": max(0, guest), "tickets": max(0, tickets)}

    def _primary_capacity_rows(self):
        """Read only capacity-relevant fields; do not materialize or sort every profile.

        Keep Python's existing whitespace/proof checks, including legacy records.
        Callers performing writes must still hold the admission lock.
        """
        from sqlalchemy import and_, or_
        return self.db.query(
            Participant.user_id, Participant.role, Participant.pending_role,
            Participant.receipt_status, Participant.receipt_file_id,
            Participant.tickets, Participant.pending_tickets,
        ).filter(or_(
            Participant.role.in_((ParticipantRole.DONAT, ParticipantRole.RUBY, ParticipantRole.GUEST)),
            and_(Participant.pending_role.in_((ParticipantRole.DONAT, ParticipantRole.RUBY)),
                 Participant.receipt_status == "pending",
                 Participant.receipt_file_id.is_not(None)),
        )).all()

    def _check_primary_role_capacity(self, participant, role, amount):
        """Must run *under* _lock_primary_collection_capacity, before a write.

        All submitted checks reserve a place/tickets; rejected or abandoned
        drafts do not. Approved topups add tickets, never a new dealer place.
        """
        if self._primary_live_setting("collection_open", "0") != "1":
            raise ValueError("Сбор №1 уже закрыт для регистрации")
        if role not in (ParticipantRole.DONAT, ParticipantRole.RUBY):
            raise ValueError("Неверная роль участника")
        if type(amount) is not int or amount <= 0:
            raise ValueError("Количество должно быть положительным")
        if participant.role not in (ParticipantRole.PENDING, role):
            raise ValueError("Другая роль уже подтверждена")
        limits = self._primary_capacity_limits()
        rows = self._primary_capacity_rows()
        approved = [p for p in rows if p.role == role]
        new_role = participant.role != role
        # Legacy pending records without an uploaded photo are not reservations.
        # Only submitted receipts consume a paid role's capacity.
        reserved = [p for p in rows if p.role == ParticipantRole.PENDING
                    and p.pending_role == role and p.receipt_status == "pending"
                    and isinstance(p.receipt_file_id, str)
                    and bool(p.receipt_file_id.strip())
                    and p.user_id != participant.user_id]
        if new_role and len(approved) + len(reserved) >= limits[role.value]:
            raise ValueError("Места для выбранной роли уже заняты")
        if role == ParticipantRole.DONAT:
            confirmed_tickets = sum(max(0, int(p.tickets or 0))
                                    for p in rows if p.role == ParticipantRole.DONAT)
            reserved_tickets = sum(max(0, int(p.pending_tickets or 0))
                                   for p in rows if p.pending_role == ParticipantRole.DONAT
                                   and p.receipt_status == "pending"
                                   and isinstance(p.receipt_file_id, str)
                                   and bool(p.receipt_file_id.strip())
                                   and p.user_id != participant.user_id)
            if confirmed_tickets + reserved_tickets + amount > limits["tickets"]:
                raise ValueError("Все билеты сбора №1 уже выкуплены или зарезервированы")

    def confirm_primary_test_role(self, user_id: int, role: ParticipantRole,
                                  amount: int, total_price: int = 0, *, android_test=None) -> Participant:
        """Commit test-mode assignment only if the role and ticket pool still fit."""
        try:
            self._lock_primary_collection_capacity()
            if self._primary_live_setting("collection_test_mode", "0") != "1":
                raise ValueError("Тестовый режим уже закончился")
            if android_test is not None:
                actor, rnd = android_test
                self._android_guest_identity(actor, user_id)
                self._android_check_round(1, rnd)
                if self._primary_live_setting("collection_open", "0") != "1":
                    raise ValueError("Сбор закрыт")
                minimum = int(self._primary_live_setting("min_tickets_override" if role == ParticipantRole.DONAT else "min_ruby_override", "3" if role == ParticipantRole.DONAT else "200"))
                if amount < max(1, minimum):
                    raise ValueError("Минимум изменился")
            participant = self.get_participant(user_id)
            if participant is None or participant.role != ParticipantRole.PENDING:
                raise ValueError("Роль уже назначена или профиль недоступен")
            self._check_primary_role_capacity(participant, role, amount)
            participant.role = role
            participant.tickets = amount if role == ParticipantRole.DONAT else 0
            participant.ruby_amount = amount if role == ParticipantRole.RUBY else 0
            participant.total_price = total_price if role == ParticipantRole.DONAT else 0
            participant.paid = False
            participant.receipt_status = "none"
            participant.approved_at = datetime.now()
            self.db.commit()
            self.db.refresh(participant)
            return participant
        except Exception:
            self.db.rollback()
            raise

    def add_primary_no_id_quantity(self, user_id: int, amount: int) -> Participant:
        """Manual additional packages cannot bypass the remaining ticket pool."""
        if type(user_id) is not int or type(amount) is not int or amount <= 0:
            raise ValueError("Некорректное количество")
        try:
            self._lock_primary_collection_capacity()
            if self._primary_live_setting("collection_open", "0") != "1":
                raise ValueError("Сбор №1 уже закрыт")
            participant = self.get_participant(user_id)
            if participant is None or participant.role not in (ParticipantRole.DONAT, ParticipantRole.RUBY):
                raise ValueError("Подтверждённый дилер или спонсор не найден")
            if participant.role == ParticipantRole.DONAT:
                rows = self.db.query(Participant).all()
                occupied = sum(int(p.tickets or 0) for p in rows
                               if p.role == ParticipantRole.DONAT)
                reserved = sum(int(p.pending_tickets or 0) for p in rows
                               if p.pending_role == ParticipantRole.DONAT
                               and p.receipt_status == "pending")
                if occupied + reserved + amount > self._primary_capacity_limits()["tickets"]:
                    raise ValueError("Лимит билетов исчерпан — докупка невозможна")
                participant.tickets = int(participant.tickets or 0) + amount
            else:
                participant.ruby_amount = int(participant.ruby_amount or 0) + amount
            self.db.commit()
            self.db.refresh(participant)
            return participant
        except Exception:
            self.db.rollback()
            raise

    def _primary_guest_mode(self) -> str:
        return self._primary_live_setting("guest_admission_mode", "legacy")

    def _primary_guest_e_cost(self) -> int:
        if self._primary_guest_mode() != "e":
            return self._live_plus_guest_cost()
        raw = self._primary_live_setting("guest_e_cost", "")
        try:
            cost = int(raw)
        except (ValueError, TypeError):
            cost = 0
        if not 1 <= cost <= 1000000000:
            raise ValueError("Стоимость гостевого места за Е не настроена")
        return cost

    def assign_primary_guest(self, user_id: int) -> Participant:
        """Assign an approved guest under the same atomic participant cap."""
        try:
            self._lock_primary_collection_capacity()
            if self._primary_live_setting("collection_open", "0") != "1":
                raise ValueError("Сбор №1 уже закрыт")
            if self._primary_guest_mode() in ("e", "none"):
                raise ValueError("Бесплатные гостевые места в этом сборе недоступны")
            participant = self.get_participant(user_id)
            if participant is None or participant.role != ParticipantRole.PENDING:
                raise ValueError("Кандидат уже выбрал роль или недоступен")
            if len(self.get_participants_by_role(ParticipantRole.GUEST)) >= self._primary_capacity_limits()["guest"]:
                raise ValueError("Гостевые места закончились")
            participant.role = ParticipantRole.GUEST
            participant.is_guest = True
            self.db.commit()
            self.db.refresh(participant)
            return participant
        except Exception:
            self.db.rollback()
            raise

    def android_guest_profile(self, uid):
        # Bypass the process-local settings cache when validating confirmation.
        active = self._primary_live_setting(f'active_profile_{uid}', '1')
        return -uid if active == '2' and self.get_second_profile(uid) is not None else uid

    def _android_guest_identity(self, uid, profile):
        from account_access import require_collection_identity
        require_collection_identity(self.db, uid)
        # For the main profile this would repeat exactly the same live check.
        # Alternate profiles still require their own complete registration.
        if profile != uid:
            require_collection_identity(self.db, profile)
        if self.android_guest_profile(uid) != profile:
            raise ValueError("Игровой профиль изменился. Обновите предложение.")

    def _android_primary_guest_guard(self, profile):
        participant = self.get_participant(profile)
        if participant is None or participant.pending_role in (ParticipantRole.DONAT, ParticipantRole.RUBY) or participant.receipt_status in ("pending", "processing"):
            raise ValueError("Есть незавершённая заявка. Сначала завершите её в боте.")

    def redeem_primary_guest_slot(self, user_id: int, real_user_id: int,
                                  chat_id: int, cost: int, plus_slot_cap: int, *,
                                  android_round=None, android_actor=None) -> int:
        """Spend reputation and reserve a guest seat in one database transaction."""
        if (not self._valid_collection_profile_id(user_id)
                or type(real_user_id) is not int or real_user_id <= 0
                or abs(user_id) != real_user_id
                or type(cost) is not int or cost <= 0):
            raise ValueError("Некорректные параметры гостевого места")
        if type(plus_slot_cap) is not int or plus_slot_cap <= 0:
            raise ValueError("Гостевые места за баллы закончились")
        try:
            self._lock_primary_collection_capacity()
            self._guard_migration_wallet(real_user_id)
            self._android_check_round(1, android_round, required=android_actor is not None)
            if self._primary_live_setting("collection_open", "0") != "1":
                raise ValueError("Сбор участников уже закрыт — баллы не списаны")
            if self._primary_live_setting("collection_test_mode", "0") == "1":
                raise ValueError("В тестовом сборе Е не списываются")
            if self._primary_guest_mode() in ("random", "none"):
                raise ValueError("Гости за Е в этом сборе отключены — Е не списаны")
            if self._primary_guest_mode() == "e":
                plus_slot_cap = self._primary_capacity_limits()["guest"]
            if cost != self._primary_guest_e_cost():
                raise ValueError("Цена гостевого места изменилась — Е не списаны")
            if chat_id != self.get_guest_wallet_chat_id():
                raise ValueError("Настройка общего Е-баланса изменилась — Е не списаны")
            participant = self.get_participant(user_id)
            if participant is None or participant.role != ParticipantRole.PENDING:
                raise ValueError("Место уже назначено или профиль недоступен")
            self._lock_plus_wallet(real_user_id)
            if android_actor is not None:
                self._android_guest_identity(real_user_id, user_id)
                self._android_primary_guest_guard(user_id)
                capacity = self._primary_capacity_limits()["guest"]
                if self._primary_guest_mode() == "legacy":
                    plus_slot_cap = capacity * self._live_plus_guest_ratio() // 100 + max(0, int(self._primary_live_setting("plus_guest_extra_slots", "0")))
            self._check_paid_guest_weekly_limit(real_user_id)
            points = self.get_user_plus_total(chat_id, real_user_id)
            if points < cost:
                raise ValueError("Недостаточно баллов для гостевого места")
            approved_guests = self.get_participants_by_role(ParticipantRole.GUEST)
            if len(approved_guests) >= self._primary_capacity_limits()["guest"]:
                raise ValueError("Гостевые места закончились — баллы не списаны")
            if sum(bool(p.guest_via_plus) for p in approved_guests) >= plus_slot_cap:
                raise ValueError("Места за Е-баллы уже заняты — баллы не списаны")
            self._remember_guest_payment(1, user_id, PlusPoint(
                chat_id=chat_id, giver_id=real_user_id, receiver_id=real_user_id,
                amount=-cost, reason="redeem_guest",
            ))
            participant.role = ParticipantRole.GUEST
            participant.is_guest = True
            participant.guest_via_plus = True
            self._android_collection_audit(android_actor, "guest_e", 1, user_id, {"charged": cost})
            self.db.commit()
            return points - cost
        except Exception:
            self.db.rollback()
            raise

    # ===== ЧЕКИ И ПОДТВЕРЖДЕНИЕ ОПЛАТЫ =====

    @staticmethod
    def _primary_has_uploaded_proof(participant):
        return (participant.receipt_status in ("pending", "approved")
                and isinstance(participant.receipt_file_id, str)
                and bool(participant.receipt_file_id.strip()))

    @staticmethod
    def _clear_unsubmitted_primary_draft(participant):
        """Only clear an unpaid offer; never touch a confirmed role or wallet."""
        participant.pending_role = None
        participant.pending_tickets = 0
        participant.pending_ruby_amount = 0
        participant.pending_total_price = 0
        if participant.receipt_status == "pending":
            participant.receipt_status = "none"
            participant.receipt_file_id = None
            participant.receipt_admin_messages = None

    def expire_primary_payment_drafts(self, *, now=None):
        """Expire five-minute unpaid offers, including orphan drafts without timers.

        Legacy missing-file 'pending' rows are not reservations. Timestamp
        fallback protects newly created timerless drafts for five minutes.
        """
        now = time.time() if now is None else now
        expired = []
        try:
            self._lock_primary_collection_capacity()
            known_timers = set()
            timers = self.db.query(Settings).filter(
                Settings.key.like("primary_payment_started:%")).all()
            for timer in timers:
                try:
                    uid = int(timer.key.rsplit(":", 1)[1])
                except (TypeError, ValueError):
                    self.db.delete(timer)
                    continue
                known_timers.add(uid)
                try:
                    overdue = now - float(timer.value) >= 300
                except (TypeError, ValueError):
                    overdue = True
                if not overdue:
                    continue
                participant = self.get_participant(uid)
                if (participant and participant.pending_role in (
                        ParticipantRole.DONAT, ParticipantRole.RUBY)
                        and not (participant.receipt_status == "pending"
                                 and self._primary_has_uploaded_proof(participant))):
                    self._clear_unsubmitted_primary_draft(participant)
                    expired.append(uid)
                self.db.delete(timer)

            # Existing installations may have abandoned drafts that predate
            # persistent payment timers. Leave recently edited rows untouched.
            cutoff = datetime.fromtimestamp(now) - timedelta(minutes=5)
            orphan_drafts = self.db.query(Participant).filter(
                Participant.pending_role.in_((ParticipantRole.DONAT, ParticipantRole.RUBY))
            ).all()
            for participant in orphan_drafts:
                if participant.user_id in known_timers:
                    continue
                if (participant.receipt_status == "pending"
                        and self._primary_has_uploaded_proof(participant)):
                    continue
                last_change = participant.updated_at or participant.registered_at
                if last_change is None or last_change > cutoff:
                    continue
                self._clear_unsubmitted_primary_draft(participant)
                expired.append(participant.user_id)
            self.db.commit()
            if expired:
                logger.info("SCM #1 expired unpaid drafts: %s", len(expired))
            return expired
        except Exception:
            self.db.rollback()
            raise

    def primary_receipt_token(self, user_id):
        key = f"primary_receipt_token:{user_id}"
        return self._primary_live_setting(key, "")

    def ensure_primary_receipt_token(self, user_id):
        """Issue a nonce for a legacy pending proof when an admin reopens it."""
        try:
            self._lock_primary_collection_capacity()
            token = self.primary_receipt_token(user_id)
            p = self.get_participant(user_id)
            if not token and p and p.receipt_status == "pending" and p.receipt_file_id:
                import uuid
                token = uuid.uuid4().hex[:12]
                self.db.add(Settings(key=f"primary_receipt_token:{user_id}", value=token))
            self.db.commit()
            return token
        except Exception:
            self.db.rollback()
            raise

    def _archive_primary_proof(self, participant, outcome, status, *, legacy=False):
        """Keep each submitted proof on the same transaction as its decision.

        Legacy approved rows may have cumulative totals rather than a reliable
        per-proof delta; mark them explicitly as a snapshot, not revenue.
        """
        from models import CollectionEntryArchive
        if not participant.receipt_file_id:
            return
        if legacy and self.db.query(CollectionEntryArchive).filter_by(
                collection_id=0, user_id=participant.user_id,
                receipt_file_id=participant.receipt_file_id,
                receipt_status="approved").first():
            return
        role = participant.role if legacy else participant.pending_role
        if role not in (ParticipantRole.DONAT, ParticipantRole.RUBY):
            return
        self.db.add(CollectionEntryArchive(
            collection_id=0, user_id=participant.user_id,
            display_name=participant.name or "", username=participant.username or "",
            game_nickname=participant.game_nickname or "", game_tag=participant.game_tag or "",
            role=role.value, tickets=int((participant.tickets if legacy else participant.pending_tickets) or 0),
            ruby_amount=int((participant.ruby_amount if legacy else participant.pending_ruby_amount) or 0),
            total_price=int((participant.total_price if legacy else participant.pending_total_price) or 0),
            receipt_file_id=participant.receipt_file_id, receipt_status=status,
            approved_at=datetime.now() if status=="approved" else None,
            outcome=outcome))

    def set_pending_payment(self, user_id: int, role: ParticipantRole, tickets: int,
                             ruby_amount: int, total_price: int, receipt_file_id: str, *, require_deadline=False, android_payment=None) -> Optional[Participant]:
        """Only an actual uploaded proof can claim a first-round seat."""
        if (not isinstance(receipt_file_id, str) or not receipt_file_id.strip()
                or len(receipt_file_id) > 255):
            raise ValueError("Для участия сначала прикрепите действительный чек")
        if role not in (ParticipantRole.DONAT, ParticipantRole.RUBY):
            raise ValueError("Недопустимая роль")
        if (type(tickets) is not int or type(ruby_amount) is not int
                or type(total_price) is not int
                or min(tickets, ruby_amount, total_price) < 0):
            raise ValueError("Некорректное количество или сумма")
        if (role == ParticipantRole.DONAT and (tickets <= 0 or total_price <= 0)
                or role == ParticipantRole.RUBY and ruby_amount <= 0):
            raise ValueError("Не указано количество билетов или алмазов")
        try:
            self._lock_primary_collection_capacity()
            participant = self.get_participant(user_id)
            if not participant:
                self.db.rollback()
                return None
            # A submitted receipt is immutable until an administrator decides.
            # Otherwise a stale button could silently replace a paid user's
            # proof and take another role without an explicit cancellation.
            if self._primary_live_setting("collection_open", "0") != "1":
                raise ValueError("Сбор №1 уже закрыт")
            if (participant.receipt_status == "pending"
                    and isinstance(participant.receipt_file_id, str)
                    and participant.receipt_file_id.strip()):
                raise ValueError("Чек уже отправлен на проверку — дождитесь решения администратора")
            self._ensure_collection_receipt_window(1)
            if require_deadline:
                started = self._primary_live_setting(f"primary_payment_started:{user_id}", "")
                try:
                    valid = 0 <= time.time() - float(started) < 300
                except (TypeError, ValueError):
                    valid = False
                if not valid and not (android_payment is not None and participant.receipt_status == 'rejected'):
                    raise ValueError("5 минут на отправку чека истекли. Начните заявку заново; если уже оплатили, обратитесь к администратору")
                if (participant.pending_role != role
                        or int(participant.pending_tickets or 0) != tickets
                        or int(participant.pending_ruby_amount or 0) != ruby_amount
                        or int(participant.pending_total_price or 0) != total_price):
                    raise ValueError("Заявка отменена или изменена. Выберите роль и сумму заново")
            if participant.role not in (ParticipantRole.PENDING, role):
                raise ValueError("Сначала отмените участие в текущей роли через профиль")
            amount = tickets if role == ParticipantRole.DONAT else ruby_amount
            self._check_primary_role_capacity(participant, role, amount)
            if android_payment is not None:
                from party_android_payment import check_draft
                actor, rnd, expected = android_payment
                check_draft(self, actor, user_id, 1, rnd, expected)
                self._android_collection_audit(actor, "receipt_submit", 1, user_id, {})
            if participant.receipt_status == "approved" and participant.receipt_file_id:
                if participant.receipt_file_id == receipt_file_id:
                    raise ValueError("Этот чек уже подтверждён. Прикрепите новый чек.")
                self._archive_primary_proof(participant, "primary_prior_proof", "approved", legacy=True)
            participant.pending_role = role
            participant.pending_tickets = tickets
            participant.pending_ruby_amount = ruby_amount
            participant.pending_total_price = total_price
            participant.receipt_file_id = receipt_file_id
            participant.receipt_status = 'pending'
            # Every uploaded proof gets a new cohort of admin cards. Do not
            # attach cards from an earlier rejected/confirmed receipt.
            participant.receipt_admin_messages = None
            import uuid
            token_key = f"primary_receipt_token:{user_id}"
            token = self.db.query(Settings).filter_by(key=token_key).first()
            if token is None:
                token = Settings(key=token_key)
                self.db.add(token)
            token.value = uuid.uuid4().hex[:12]
            issued_token = token.value
            self.db.query(Settings).filter_by(key=f"primary_payment_started:{user_id}").delete()
            self.db.commit()
            self.db.refresh(participant)
            if android_payment is not None:
                participant._android_receipt_token = issued_token
            return participant
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка сохранения чека: {e}")
            raise

    def append_primary_receipt_admin_messages(self, user_id: int,
                                              expected_token: str,
                                              delivered: dict) -> str:
        """Track every admin card for the SAME live proof without losing older copies.

        An administrator can decide a receipt while Telegram is still sending
        the rest of the copies. Never reattach cards after that decision.
        Returns pending / approved / rejected / stale / missing.
        """
        import json
        try:
            self._lock_primary_collection_capacity()
            participant = self.get_participant(user_id)
            if participant is None:
                self.db.rollback()
                return "missing"
            if (not expected_token
                    or expected_token != self.primary_receipt_token(user_id)):
                self.db.rollback()
                return "stale"
            if (participant.receipt_status != "pending"
                    or not self._primary_has_uploaded_proof(participant)):
                status = participant.receipt_status or "missing"
                self.db.rollback()
                return status
            try:
                previous = json.loads(participant.receipt_admin_messages or "{}")
                if not isinstance(previous, dict):
                    previous = {}
            except (TypeError, ValueError):
                previous = {}
            for admin_id, message_id in delivered.items():
                try:
                    key = str(int(admin_id))
                    mid = int(message_id)
                    if mid <= 0:
                        continue
                except (ValueError, TypeError):
                    continue
                existing = previous.get(key)
                ids = existing if isinstance(existing, list) else (
                    [existing] if existing is not None else [])
                try:
                    ids = [int(x) for x in ids if int(x) > 0]
                except (ValueError, TypeError):
                    ids = []
                if mid not in ids:
                    ids.append(mid)
                previous[key] = ids
            participant.receipt_admin_messages = json.dumps(previous)
            self.db.commit()
            return "pending"
        except Exception:
            self.db.rollback()
            raise

    def approve_payment(self, user_id: int, *, expected_token=None, require_identity=False, sanction_actor=None, android_round=None, android_actor=None) -> tuple[Optional[Participant], str]:
        """Подтверждает чек ровно один раз даже при одновременном нажатии
        нескольких администраторов.

        Раньше два админа могли оба прочитать receipt_status='pending' до
        первого commit. Для докупки это означало двойное прибавление рубинов/
        билетов. Сначала атомарно "захватываем" чек UPDATE ... WHERE pending,
        затем в той же транзакции применяем изменения и переводим в approved.
        """
        from config import config
        try:
            self._lock_primary_collection_capacity()
            self._android_check_round(1, android_round, required=android_actor is not None)
            self._android_check_receipt_admin(android_actor)
            if android_round is not None and not self.is_collection_roster_open(1):
                raise ValueError("Сбор №1 закрыт")
            if require_identity:
                from account_access import require_collection_identity, complete_identity, REGISTRATION_REQUIRED
                try:
                    require_collection_identity(self.db, user_id)
                    profile = self.get_participant(user_id)
                    if profile is None or not complete_identity(profile.game_nickname, profile.game_tag):
                        raise ValueError(REGISTRATION_REQUIRED)
                except ValueError as exc:
                    self.db.rollback()
                    return None, str(exc)
            if expected_token is not None and (not expected_token or expected_token != self.primary_receipt_token(user_id)):
                self.db.rollback()
                return None, "Эта карточка устарела. Откройте актуальный чек в разделе «Все чеки»"
            claimed = (
                self.db.query(Participant)
                .filter(Participant.user_id == user_id, Participant.receipt_status == 'pending',
                        Participant.receipt_file_id.is_not(None))
                .update({Participant.receipt_status: 'processing'}, synchronize_session=False)
            )
            if claimed != 1:
                self.db.rollback()
                return None, "Заявка не найдена или уже обработана"

            participant = self.get_participant(user_id)
            if not participant:
                self.db.rollback()
                return None, "Пользователь не найден"
            if (not isinstance(participant.receipt_file_id, str)
                    or not participant.receipt_file_id.strip()):
                self.db.rollback()
                return None, "Чек не загружен — место свободно"

            role = participant.pending_role
            if role not in (ParticipantRole.DONAT, ParticipantRole.RUBY):
                self.db.rollback()
                return None, "В заявке не указана роль"

            is_topup = participant.role == role
            if self._primary_live_setting("collection_open", "0") != "1":
                self.db.rollback()
                return None, "Сбор №1 уже закрыт"
            # Re-check after locking. Old/outstanding receipts may be overbooked.
            if role == ParticipantRole.DONAT:
                limits = self._primary_capacity_limits()
                rows = self.db.query(Participant).all()
                approved_tickets = sum(max(0, int(p.tickets or 0))
                                       for p in rows if p.role == ParticipantRole.DONAT)
                new_tickets = int(participant.pending_tickets or 0)
                if approved_tickets + new_tickets > limits["tickets"]:
                    self.db.rollback()
                    return None, "Лимит билетов исчерпан — подтвердить нельзя"

            if not is_topup:
                if role == ParticipantRole.DONAT:
                    count = len(self.get_participants_by_role(ParticipantRole.DONAT))
                    max_donat = self._primary_capacity_limits()["donat"]
                    if count >= max_donat:
                        self.db.rollback()
                        return None, "Места для донатеров уже заняты - подтвердить нельзя"
                elif role == ParticipantRole.RUBY:
                    count = len(self.get_participants_by_role(ParticipantRole.RUBY))
                    max_ruby = self._primary_capacity_limits()["ruby"]
                    if count >= max_ruby:
                        self.db.rollback()
                        return None, "Места для спонсоров уже заняты - подтвердить нельзя"

            participant.role = role
            if is_topup:
                participant.tickets = int(participant.tickets or 0) + int(participant.pending_tickets or 0)
                participant.ruby_amount = int(participant.ruby_amount or 0) + int(participant.pending_ruby_amount or 0)
                participant.total_price = int(participant.total_price or 0) + int(participant.pending_total_price or 0)
            else:
                participant.tickets = int(participant.pending_tickets or 0)
                participant.ruby_amount = int(participant.pending_ruby_amount or 0)
                participant.total_price = int(participant.pending_total_price or 0)
                if participant.approved_at is None:
                    participant.approved_at = datetime.now()

            participant.paid = True
            participant.receipt_status = 'approved'
            # Record the payment delta in the same transaction as approval.
            # A topup must not count its previous payments or a new attendee.
            for stat_key, delta in (("total_registrations", int(not is_topup)),
                                    ("total_revenue", int(participant.pending_total_price or 0))):
                if delta:
                    stat = self.db.query(Statistic).filter_by(key=stat_key).first()
                    if stat is None:
                        self.db.add(Statistic(key=stat_key, value=delta))
                    else:
                        stat.value = int(stat.value or 0) + delta
            marker = self.db.query(Settings).filter_by(
                key=f"scm_transfer_pending_receipt:1:{user_id}").first()
            if marker is not None:
                marker.value = ""
            approval_id = None
            if role == ParticipantRole.DONAT and sanction_actor is not None:
                from receipt_discipline import record_approval
                approval_id = record_approval(self.db, sanction_actor, user_id, "Сбор №1 · докупка" if is_topup else "Сбор №1")
            from party_android_application_history import record_decision
            record_decision(self,1,participant,"approved",sanction_actor or android_actor,approval_id,primary_draft=True)
            self._archive_primary_proof(participant, "primary_topup_approved" if is_topup else "primary_receipt_approved", "approved")
            self._android_collection_audit(android_actor, "receipt_approve", 1, user_id, {"approval_id": approval_id})
            self.db.commit()
            self.db.refresh(participant)
            participant.discipline_approval_id = approval_id
            return participant, "OK"
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка подтверждения чека: {e}")
            raise

    def reject_payment(self, user_id: int, *, expected_token=None, android_round=None, android_actor=None, sanction_actor=None) -> Optional[Participant]:
        """Отклоняет чек атомарно. Одновременное подтверждение/отклонение
        одного чека теперь может выиграть только один обработчик."""
        try:
            self._lock_primary_collection_capacity()
            self._android_check_round(1, android_round, required=android_actor is not None)
            self._android_check_receipt_admin(android_actor)
            if android_round is not None and not self.is_collection_roster_open(1):
                raise ValueError("Сбор №1 закрыт")
            if expected_token is not None and (not expected_token or expected_token != self.primary_receipt_token(user_id)):
                self.db.rollback()
                return None
            claimed = (
                self.db.query(Participant)
                .filter(Participant.user_id == user_id, Participant.receipt_status == 'pending',
                        Participant.receipt_file_id.is_not(None))
                .update({Participant.receipt_status: 'processing'}, synchronize_session=False)
            )
            if claimed != 1:
                self.db.rollback()
                return None

            participant = self.get_participant(user_id)
            if not participant:
                self.db.rollback()
                return None
            if (not isinstance(participant.receipt_file_id, str)
                    or not participant.receipt_file_id.strip()):
                self.db.rollback()
                return None

            # pending_role и сумма сохраняются, чтобы пользователь мог просто
            # прислать исправленный чек, не проходя выбор роли заново.
            from party_android_application_history import record_decision
            record_decision(self,1,participant,"rejected",sanction_actor or android_actor,None,primary_draft=True)
            self._archive_primary_proof(participant, "primary_topup_rejected" if participant.role == participant.pending_role else "primary_receipt_rejected", "rejected")
            participant.receipt_file_id = None
            participant.receipt_status = 'rejected'
            self._android_collection_audit(android_actor, "receipt_reject", 1, user_id, {})
            self.db.commit()
            self.db.refresh(participant)
            return participant
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка отклонения чека: {e}")
            raise

    def cancel_primary_unconfirmed_application(self, user_id: int, *,
                                               admin_id: int | None = None,
                                               block_user: bool = False,
                                               expected_role: str | None = None,
                                               expected_amount: int | None = None,
                                               expected_status: str | None = None,
                                               return_refund: bool = False,
                                               block_reason: str = "", android_round=None, android_actor=None):
        """Cancel the active first-round registration without losing its audit trail.

        Owner initiates this explicitly, and must still submit a NEW application
        to join another collection. Past receipts/amounts do not transfer.
        """
        if not self._valid_collection_profile_id(user_id):
            raise ValueError("Игровой профиль не найден")
        from models import CollectionEntryArchive
        try:
            self._lock_primary_collection_capacity()
            if (admin_id is None
                    and self._primary_live_setting("collection_open", "0") != "1"):
                raise ValueError("Сбор №1 закрыт — отменить участие может администратор")
            self._android_check_round(1, android_round, required=android_actor is not None)
            participant = self.get_participant(user_id)
            if participant is None:
                raise ValueError("Профиль не найден")
            if admin_id is not None:
                if type(admin_id) is not int or admin_id <= 0:
                    raise ValueError("Неверный администратор")
                real_role = (participant.role.value if participant.role != ParticipantRole.PENDING
                             else participant.pending_role.value if participant.pending_role
                             in (ParticipantRole.DONAT, ParticipantRole.RUBY)
                             else "guest" if participant.is_guest else None)
                real_amount = int(
                    (participant.tickets if participant.role != ParticipantRole.PENDING
                     else participant.pending_tickets) if real_role == "donat" else
                    (participant.ruby_amount if participant.role != ParticipantRole.PENDING
                     else participant.pending_ruby_amount) if real_role == "ruby" else 1)
                if (real_role != expected_role or real_amount != expected_amount
                        or (participant.receipt_status or "none") != expected_status):
                    raise ValueError("Заявка изменилась. Обновите список и подтвердите заново.")
            if participant.guest_via_plus and (admin_id is None or block_user):
                raise ValueError(
                    "Гость за Е-баллы: для отмены и возврата Е обратитесь к администратору"
                )
            if participant.role == ParticipantRole.PENDING and not (
                participant.pending_role or participant.is_guest or participant.guest_via_plus
            ):
                raise ValueError("Активной заявки в сбор №1 нет")
            effective_role = (
                participant.role if participant.role != ParticipantRole.PENDING
                else participant.pending_role or ParticipantRole.GUEST
            )
            refund = {"e": 0, "pass": False}
            if participant.guest_via_plus:
                refund = self._refund_removed_guest_payment(1, user_id)
            self.db.add(CollectionEntryArchive(
                # 0 is a sentinel for the legacy Participant-based first round,
                # not the ID of any live collection slot.
                collection_id=0, user_id=user_id,
                display_name=participant.name or "",
                username=participant.username or "",
                game_nickname=participant.game_nickname or "",
                game_tag=participant.game_tag or "",
                role=effective_role.value,
                tickets=(participant.tickets or 0) if participant.role != ParticipantRole.PENDING
                        else (participant.pending_tickets or 0),
                ruby_amount=(participant.ruby_amount or 0) if participant.role != ParticipantRole.PENDING
                            else (participant.pending_ruby_amount or 0),
                total_price=(participant.total_price or 0) if participant.role != ParticipantRole.PENDING
                            else (participant.pending_total_price or 0),
                receipt_file_id=participant.receipt_file_id,
                receipt_status=participant.receipt_status or "none",
                is_guest=bool(participant.is_guest or participant.role == ParticipantRole.GUEST),
                approved_at=participant.approved_at,
                outcome=("admin_blocked" if block_user else "admin_removed")
                        if admin_id is not None else "self_withdrawn",
            ))
            participant.role = ParticipantRole.PENDING
            participant.tickets = 0
            participant.ruby_amount = 0
            participant.total_price = 0
            participant.paid = False
            participant.approved_at = None
            participant.invite_sent = False
            participant.meeting_confirmed = False
            participant.pending_role = None
            participant.pending_tickets = 0
            participant.pending_ruby_amount = 0
            participant.pending_total_price = 0
            participant.receipt_status = "none"
            participant.receipt_file_id = None
            participant.receipt_admin_messages = None
            participant.is_guest = False
            participant.guest_via_plus = False
            transfer_marker = self.db.query(Settings).filter_by(
                key=f"scm_transfer_pending_receipt:1:{user_id}").first()
            if transfer_marker is not None:
                transfer_marker.value = ""
            self.db.query(Settings).filter(Settings.key.in_((
                f"primary_payment_started:{user_id}", f"primary_receipt_token:{user_id}"
            ))).delete(synchronize_session=False)
            if block_user:
                self._admin_block_in_transaction(user_id, admin_id, reason=block_reason)
            self._android_collection_audit(android_actor, "remove", 1, user_id, refund)
            self.db.commit()
            return refund if return_refund else True
        except Exception:
            self.db.rollback()
            raise

    def _admin_block_in_transaction(self, user_id: int, admin_id: int, *, reason: str = ""):
        """Record a persistent SCM account block within the cancellation transaction."""
        from config import config
        from models import BotUserBlock
        if admin_id is None or type(admin_id) is not int or admin_id <= 0:
            raise ValueError("Неверный администратор")
        telegram_id = abs(user_id)
        dynamic = self.db.query(Settings.value).filter_by(key="dynamic_admin_ids").first()
        dynamic_ids = set((dynamic[0] or "").split(",")) if dynamic else set()
        if telegram_id in config.ADMIN_IDS or str(telegram_id) in {
                item.strip() for item in dynamic_ids}:
            raise ValueError("Администраторов SCM блокировать нельзя")
        self._lock_plus_wallet(telegram_id)
        block = self.db.query(BotUserBlock).filter_by(user_id=telegram_id).with_for_update().first()
        if block is not None and reason:
            raise ValueError("Пользователь уже заблокирован. Для освобождения места выберите удаление.")
        if block is None:
            self.db.add(BotUserBlock(user_id=telegram_id, admin_id=admin_id))
            from party_android_store import invalidate_generation
            invalidate_generation(self.db, telegram_id)
            if reason:
                self._record_manual_block_reason(telegram_id, admin_id, reason)

    def admin_remove_collection_participant(
            self, slot: int, user_id: int, *, admin_id: int,
            expected_role: str, expected_amount: int, expected_status: str,
            block_user: bool = False, return_refund: bool = False,
            block_reason: str = ""):
        """Release ONLY the chosen collection place, with an archived payment snapshot.

        Blocking additionally blocks the real Telegram account (both game profiles).
        Admin removal restores the original E debit or guest pass atomically.
        With return_refund, return a dict containing the credited E and pass status.
        Self-withdrawal and combined blocking of E-paid guests remain protected.
        """
        if slot not in (1, 2) or not self._valid_collection_profile_id(user_id):
            raise ValueError("Некорректный сбор или игровой профиль")
        if type(admin_id) is not int or admin_id <= 0 or type(block_user) is not bool:
            raise ValueError("Некорректное административное действие")
        if expected_role not in ("donat", "ruby", "guest") or type(expected_amount) is not int:
            raise ValueError("Неверные данные заявки")
        if not isinstance(expected_status, str):
            raise ValueError("Неверный статус чека")
        if block_user:
            changed = self.set_user_blocked(abs(user_id), admin_id, True, reason=block_reason)
            if not changed:
                raise ValueError("Пользователь уже заблокирован.")
            return {"e": 0, "pass": False} if return_refund else True
        if slot == 1:
            return self.cancel_primary_unconfirmed_application(
                user_id, admin_id=admin_id, block_user=block_user,
                expected_role=expected_role, expected_amount=expected_amount,
                expected_status=expected_status, return_refund=return_refund,
                block_reason=block_reason)
        return self.cancel_collection_two_application(
            user_id, allow_confirmed=True, admin_id=admin_id,
            block_user=block_user, expected_role=expected_role,
            expected_amount=expected_amount, expected_status=expected_status,
            return_refund=return_refund, block_reason=block_reason)

    def reset_participant_to_pending(self, user_id: int) -> bool:
        """Сбрасывает роль/оплату участника обратно в "ожидает выбора роли" -
        используется при закрытии/завершении сбора и при самостоятельном выходе
        участника, не только для возвратов."""
        try:
            self._guard_migration_wallet(user_id)
            participant = self.get_participant(user_id)
            if not participant:
                return False
            participant.role = ParticipantRole.PENDING
            participant.tickets = 0
            participant.ruby_amount = 0
            participant.total_price = 0
            participant.paid = False
            participant.receipt_status = 'none'
            participant.approved_at = None
            participant.invite_sent = False
            participant.meeting_confirmed = False
            participant.pending_role = None
            participant.pending_tickets = 0
            participant.pending_ruby_amount = 0
            participant.pending_total_price = 0
            participant.receipt_file_id = None
            # Заявка "хочу быть гостем" (is_guest) действует только на ТЕКУЩИЙ
            # сбор - при сбросе в ожидание (закрытие/завершение сбора) обнуляем,
            # иначе на следующем сборе человек окажется кандидатом в рандомайзер,
            # хотя заново кнопку не нажимал.
            participant.is_guest = False
            participant.guest_via_plus = False
            transfer_marker = self.db.query(Settings).filter_by(
                key=f"scm_transfer_pending_receipt:1:{user_id}").first()
            if transfer_marker is not None:
                transfer_marker.value = ""
            self.db.commit()
            return True
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка сброса роли участника: {e}")
            return False

    def clear_pending_guest_flags(self) -> int:
        """БАГ, который это чинит: reset_participant_to_pending (см. выше)
        сбрасывает is_guest только тем, у кого была РЕАЛЬНАЯ роль
        (донатер/спонсор/гость) на момент закрытия сбора. Но если человек
        нажал "🎲 Хочу быть гостем", остался в PENDING (рандомайзер до него
        не дошёл или вообще не запускался) - reset_participant_to_pending для
        него НЕ вызывается вообще (он не входит в список "кого сбрасывать",
        там перечислены только DONAT/RUBY/GUEST) - is_guest у таких людей
        зависал НАВСЕГДА, переживая закрытие сбора, и они продолжали
        числиться кандидатами в "Предварительный список гостей" даже в
        следующих, никак не связанных с ними сборах. Отдельно, явно
        сбрасываем этот флаг всем, кто сейчас PENDING - используется при
        каждом закрытии/завершении сбора, наравне с обычным сбросом.
        Возвращает, скольким участникам сбросили флаг."""
        rows = self.db.query(Participant).filter(
            Participant.role == ParticipantRole.PENDING, Participant.is_guest == True
        ).all()
        self._guard_migration_wallet(*(p.user_id for p in rows))
        for p in rows:
            self.db.refresh(p)
            if p.role == ParticipantRole.PENDING:
                p.is_guest = False
        self.db.commit()
        return len(rows)



    # ===== ПОИСК, УДАЛЕНИЕ РЕГИСТРАЦИИ И БЛОКИРОВКА =====


    def find_claimable_no_registration(self, nickname: str, tag: str):
        """Find exactly one manual placeholder by its old tag or game nickname.

        A nickname alone is usable only when unambiguous. This is a preview;
        the actual claim rechecks everything under a database transaction.
        """
        from sqlalchemy import or_, func
        nickname = (nickname or "").strip()
        tag = (tag or "").strip()
        if not nickname or not tag:
            return None
        candidates = (self.db.query(Participant).filter(
            Participant.user_id < 0,
            Participant.user_id > -1000000,
            Participant.external_member.is_(True),
            Participant.name == "Без регистрации",
            or_(func.lower(Participant.game_nickname) == nickname.lower(),
                func.lower(Participant.game_tag) == tag.lower()),
        ).all())
        if len(candidates) > 1:
            raise ValueError(
                "Найдено несколько записей «Без регистрации» с этим ником "
                "или тегом. Уточните данные, чтобы не привязать чужую запись."
            )
        return candidates[0] if candidates else None

    def claim_no_registration_user(
            self, synthetic_id: int, telegram_id: int, nickname: str, tag: str,
            *, name: str = None, username: str = None, admin_id: int):
        """Superadmin-only atomic conversion of a manual placeholder into a user.

        Moves existing active participation, both collection receipts, topups,
        histories and roster display fields without booking another seat,
        approving a payment, or touching the Clicker wallet. Refuses collisions
        instead of silently discarding a paid entry or an active registration.
        """
        from sqlalchemy import func, text
        from models import (
            CollectionSlot, CollectionEntry, CollectionTopup,
            UserCollectionParticipant, UserCollectionVote, GiveawayParticipant,
        )
        from utils import is_super_admin
        if not is_super_admin(admin_id):
            raise PermissionError("Только супер-админ может привязать участника без регистрации")
        if (type(synthetic_id) is not int or not -1000000 < synthetic_id < 0
                or type(telegram_id) is not int or telegram_id < 1000000):
            raise ValueError("Некорректный ID привязки")
        if (not isinstance(nickname, str) or not nickname.strip()
                or len(nickname.strip()) > 30
                or not isinstance(tag, str) or not tag.strip()
                or len(tag.strip()) > 20):
            raise ValueError("Некорректный игровой ник или тег")
        nickname, tag = nickname.strip(), tag.strip()
        try:
            # Lock slot records first, as in collection receipt/closing paths.
            # On SQLite take a write lock before examining any source rows.
            if self.db.get_bind().dialect.name == "sqlite":
                self.db.execute(text("BEGIN IMMEDIATE"))
            self.db.query(CollectionSlot).order_by(
                CollectionSlot.slot_number).with_for_update().all()
            source = (self.db.query(Participant)
                      .filter_by(user_id=synthetic_id).with_for_update().first())
            if (source is None or source.external_member is not True
                    or source.name != "Без регистрации"):
                raise ValueError("Запись без регистрации уже отсутствует или привязана")
            if (str(source.game_tag or "").casefold() != tag.casefold()
                    and str(source.game_nickname or "").casefold() != nickname.casefold()):
                raise ValueError("Исходные ник и тег изменились. Повторите поиск.")
            # The chosen target must be unambiguous even if someone registered
            # a matching tag between the preview and confirmation clicks.
            contenders = (self.db.query(Participant).filter(
                func.lower(Participant.game_tag) == tag.lower()).all())
            if any(p.user_id not in (synthetic_id, telegram_id)
                   for p in contenders):
                raise ValueError("Тег уже принадлежит другому зарегистрированному игроку")
            other_placeholders = (self.db.query(Participant).filter(
                Participant.user_id < 0,
                Participant.user_id > -1000000,
                Participant.external_member.is_(True),
                Participant.name == "Без регистрации",
                Participant.user_id != synthetic_id,
                func.lower(Participant.game_nickname) == nickname.lower(),
            ).first())
            if other_placeholders:
                raise ValueError("Этот ник также числится у другого игрока без регистрации")
            target = (self.db.query(Participant)
                      .filter_by(user_id=telegram_id).with_for_update().first())
            if target and (
                target.external_member is True
                or target.role != ParticipantRole.PENDING
                or bool(target.is_guest) or bool(target.guest_via_plus)
                or target.pending_role is not None
                or bool(target.receipt_file_id)
                or target.receipt_status not in (None, "none", "rejected")
                or any((target.tickets or 0, target.ruby_amount or 0,
                        target.pending_tickets or 0,
                        target.pending_ruby_amount or 0))
            ):
                raise ValueError(
                    "Telegram ID уже имеет активный сбор или чек. "
                    "Объединение этих двух заявок запрещено: нельзя терять оплаты."
                )
            # Check every per-event unique key before changing anything.
            collection_entries = (self.db.query(CollectionEntry)
                                  .filter_by(user_id=synthetic_id).all())
            for row in collection_entries:
                if self.db.query(CollectionEntry.id).filter_by(
                        collection_id=row.collection_id, user_id=telegram_id).first():
                    raise ValueError("Оба профиля уже участвуют в одном сборе")
            user_collection_rows = (self.db.query(UserCollectionParticipant)
                                    .filter_by(user_id=synthetic_id).all())
            for row in user_collection_rows:
                if self.db.query(UserCollectionParticipant.id).filter_by(
                        collection_id=row.collection_id, user_id=telegram_id).first():
                    raise ValueError("Обнаружены две оплаты в пользовательском сборе")
            vote_rows = (self.db.query(UserCollectionVote)
                         .filter_by(user_id=synthetic_id).all())
            for row in vote_rows:
                if self.db.query(UserCollectionVote.id).filter_by(
                        collection_id=row.collection_id, user_id=telegram_id).first():
                    raise ValueError("Уже есть голос этого Telegram ID в том же сборе")
            giveaway_rows = (self.db.query(GiveawayParticipant)
                             .filter_by(user_id=synthetic_id).all())
            for row in giveaway_rows:
                if self.db.query(GiveawayParticipant.id).filter_by(
                        giveaway_id=row.giveaway_id, user_id=telegram_id).first():
                    raise ValueError("Уже есть участие Telegram ID в этом розыгрыше")

            old_nick, old_tag = source.game_nickname, source.game_tag
            resolved_name = (name or "").strip() if isinstance(name, str) else ""
            resolved_username = (username or "").strip() if isinstance(username, str) else ""
            if target is None:
                target = source
                target.user_id = telegram_id
                target.name = resolved_name or nickname
            else:
                primary_fields = (
                    "role", "tickets", "ruby_amount", "total_price",
                    "is_guest", "guest_via_plus", "paid", "invite_sent",
                    "meeting_confirmed", "pending_role", "pending_tickets",
                    "pending_ruby_amount", "pending_total_price",
                    "receipt_file_id", "receipt_status",
                    "receipt_admin_messages", "approved_at",
                )
                for field in primary_fields:
                    setattr(target, field, getattr(source, field))
                # Keep the real user's consent, registration date and phone.
                target.name = resolved_name or target.name or nickname
                self.db.delete(source)
            target.username = resolved_username or target.username
            target.game_nickname = nickname
            target.game_tag = tag
            target.external_member = False

            for row in collection_entries:
                row.user_id = telegram_id
                row.display_name = target.name
                row.username = target.username or ""
                row.game_nickname = nickname
                row.game_tag = tag
            for row in self.db.query(CollectionTopup).filter_by(user_id=synthetic_id).all():
                row.user_id = telegram_id
            for row in self.db.query(ParticipationHistory).filter_by(user_id=synthetic_id).all():
                row.user_id = telegram_id
            for row in user_collection_rows:
                row.user_id = telegram_id
                row.name = target.name
                row.username = target.username
                row.game_nickname = nickname
                row.game_tag = tag
            for row in vote_rows:
                row.user_id = telegram_id
                row.name = target.name
            for row in giveaway_rows:
                row.user_id = telegram_id
                row.name = target.name
                row.username = target.username or ""
                row.game_nickname = nickname
                row.game_tag = tag

            source_rating = self.db.query(UserRatingStats).filter_by(user_id=synthetic_id).first()
            target_rating = self.db.query(UserRatingStats).filter_by(user_id=telegram_id).first()
            if source_rating:
                if target_rating:
                    for field in ("times_donat", "times_ruby", "times_guest",
                                  "tickets_total", "ruby_total"):
                        setattr(target_rating, field, (getattr(target_rating, field) or 0)
                                + (getattr(source_rating, field) or 0))
                    self.db.delete(source_rating)
                else:
                    source_rating.user_id = telegram_id
                    target_rating = source_rating
                target_rating.name = target.name
                target_rating.username = target.username

            # NicknameRegistry is keyed by Telegram ID; preserve the real
            # profile's command message ID where it already has one.
            synthetic_registry = self.db.query(NicknameRegistry).filter_by(
                user_id=synthetic_id).first()
            target_registry = self.db.query(NicknameRegistry).filter_by(
                user_id=telegram_id).first()
            occupied_registry = (self.db.query(NicknameRegistry).filter(
                func.lower(NicknameRegistry.game_tag) == tag.lower()).all())
            if any(row.user_id not in (synthetic_id, telegram_id)
                   for row in occupied_registry):
                raise ValueError("Тег уже привязан к другому Telegram ID в реестре")
            if target_registry is None and synthetic_registry is not None:
                synthetic_registry.user_id = telegram_id
                target_registry = synthetic_registry
            elif target_registry is not None and synthetic_registry is not None:
                self.db.delete(synthetic_registry)
            if target_registry is None:
                target_registry = NicknameRegistry(
                    user_id=telegram_id, name=target.name,
                    game_nickname=nickname, game_tag=tag)
                self.db.add(target_registry)
            else:
                target_registry.name = target.name
                target_registry.game_nickname = nickname
                target_registry.game_tag = tag

            # Transfer pending receipt-reassignment markers without leaving
            # an orphan keyed to the old synthetic identity.
            for slot_number in (1, 2):
                old_key = f"scm_transfer_pending_receipt:{slot_number}:{synthetic_id}"
                new_key = f"scm_transfer_pending_receipt:{slot_number}:{telegram_id}"
                marker = self.db.query(Settings).filter_by(key=old_key).first()
                if marker:
                    existing_marker = self.db.query(Settings).filter_by(key=new_key).first()
                    if existing_marker and existing_marker.value and marker.value:
                        raise ValueError("Есть конфликт незавершённых переносов чеков")
                    if existing_marker:
                        existing_marker.value = existing_marker.value or marker.value
                        self.db.delete(marker)
                    else:
                        marker.key = new_key

            # Persistent audit: important for an administrator-only identity
            # reassignment. Archived receipt snapshots themselves stay immutable.
            audit_key = f"scm_claim_no_reg:{abs(synthetic_id)}"
            if self.db.query(Settings).filter_by(key=audit_key).first():
                raise ValueError("Эта запись ранее уже была перепривязана")
            self.db.add(Settings(
                key=audit_key,
                value=json.dumps({
                    "actor": admin_id, "from": synthetic_id, "to": telegram_id,
                    "old_nickname": old_nick, "old_tag": old_tag,
                    "nickname": nickname, "tag": tag,
                    "at": datetime.now(timezone.utc).isoformat(),
                }, ensure_ascii=False),
            ))
            self.db.commit()
            self.db.refresh(target)
            logger.info(
                "Superadmin %s claimed synthetic SCM player %s -> Telegram %s",
                admin_id, synthetic_id, telegram_id)
            return target
        except Exception:
            self.db.rollback()
            raise

    def search_bot_users(self, query: str, limit: int = 20) -> List[Participant]:
        """Search ALL roles and both in-bot profiles, not only pending users."""
        from sqlalchemy import or_
        value = query.strip().lstrip('@')[:80]
        if not value:
            return []
        # Literal substring search: '_' in actual game tags is not an SQL
        # wildcard and must not cause the wrong player to be displayed.
        escaped = (value.replace("\\", "\\\\")
                   .replace("%", "\\%").replace("_", "\\_"))
        pattern = f"%{escaped}%"
        clauses = [
            Participant.game_nickname.ilike(pattern, escape="\\"),
            Participant.game_tag.ilike(pattern, escape="\\"),
            Participant.name.ilike(pattern, escape="\\"),
            Participant.username.ilike(pattern, escape="\\"),
        ]
        if (value.isdigit() or (value.startswith("-") and value[1:].isdigit())) and len(value.lstrip("-")) <= 18:
            clauses.append(Participant.user_id == int(value))
        return (self.db.query(Participant).filter(or_(*clauses))
                .order_by(Participant.user_id).limit(limit).all())

    def is_user_blocked(self, user_id: int) -> bool:
        from models import BotUserBlock
        return self.db.query(BotUserBlock.id).filter_by(user_id=abs(user_id)).first() is not None

    def get_blocked_users(self, limit: int = 40):
        from models import BotUserBlock
        return self.db.query(BotUserBlock).order_by(BotUserBlock.created_at.desc()).limit(limit).all()

    @staticmethod
    def _assert_block_release_owner(row, admin_id: int):
        from utils import is_super_admin
        if row.admin_id > 0 and row.admin_id != admin_id:
            raise ValueError("Разблокировать пользователя может только администратор, который его заблокировал.")
        if row.admin_id <= 0 and not is_super_admin(admin_id):
            raise ValueError("Автоматическую блокировку может снять только суперадминистратор.")

    def _record_manual_block_reason(self, user_id: int, admin_id: int, reason: str):
        reason = reason.strip()
        if len(reason) > 500:
            raise ValueError("Причина блокировки: не более 500 символов")
        key = f"manual_bot_block_reason:{user_id}"
        note = self.db.query(Settings).filter_by(key=key).first()
        payload = json.dumps({"reason": reason, "admin_id": admin_id,
                              "at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False)
        if note is None:
            self.db.add(Settings(key=key, value=payload))
        else:
            note.value = payload

    def set_user_blocked(self, user_id: int, admin_id: int, blocked: bool, *, reason: str = "", android_actor=None) -> bool:
        from models import BotUserBlock
        if user_id <= 0 or admin_id <= 0:
            raise ValueError("Required positive Telegram IDs")
        from models import SecurityCase
        from utils import is_super_admin
        try:
            if blocked:
                from account_sanction import lock_collections
                lock_collections(self)
                self._lock_plus_wallet(user_id)
            elif self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            else:
                self._lock_plus_wallet(user_id)
            if android_actor is not None:
                if android_actor != admin_id or not is_super_admin(admin_id):
                    raise PermissionError("Требуются права суперадминистратора")
                self._android_check_receipt_admin(android_actor)
            row = self.db.query(BotUserBlock).filter_by(user_id=user_id).with_for_update().first()
            if android_actor is not None and not blocked and row is None:
                self.db.rollback()
                return False
            if not blocked and row is not None:
                self._assert_block_release_owner(row, admin_id)
            case = self.db.get(SecurityCase, user_id)
            if not blocked and case and case.status in ('blocked', 'quarantined'):
                if not is_super_admin(admin_id) and not (row and row.admin_id == admin_id):
                    raise ValueError("Блокировку безопасности может снять только суперадминистратор")
                case.status = 'released'
                case.reviewed_by = admin_id
                case.reviewed_at = datetime.utcnow()
            reason = reason.strip()
            if blocked and len(reason) > 500:
                raise ValueError("Причина блокировки: не более 500 символов")
            if blocked and row is not None:
                return False
            if blocked:
                from utils import is_admin
                if is_admin(user_id):
                    raise ValueError("Администраторов SCM блокировать нельзя")
                self.db.add(BotUserBlock(user_id=user_id, admin_id=admin_id))
                from party_android_store import invalidate_generation
                invalidate_generation(self.db, user_id)
                self._record_manual_block_reason(user_id, admin_id, reason)
                from account_sanction import stage_sanction
                stage_sanction(self, user_id, admin_id)
            elif row is not None:
                self.db.delete(row)
                self.db.query(Settings).filter_by(key=f"manual_bot_block_reason:{user_id}").delete()
                from account_sanction import mark_release
                mark_release(self.db,user_id)
            self._android_collection_audit(android_actor, "block" if blocked else "unblock", 0, user_id, {"reason": reason})
            self.db.commit()
            return True
        except Exception:
            self.db.rollback()
            raise

    def get_admin_user_directory_page(self, section: str, page: int = 0,
                                      per_page: int = 10, query: str = None):
        """Search and paginate two disjoint admin directories.

        'telegram': registered bot users (including genuine second profiles).
        'no_registration': admin-created users with OR without Telegram ID.
        The small negative synthetic IDs of legacy no-ID users remain included.
        No schema changes or migrations are needed.
        """
        from sqlalchemy import or_, and_
        if section not in ("telegram", "no_registration"):
            raise ValueError("Неизвестный список пользователей")
        if (type(page) is not int or type(per_page) is not int
                or not 0 <= page <= 1000000 or not 1 <= per_page <= 20):
            raise ValueError("Некорректная страница")
        if query is not None and (not isinstance(query, str)
                                 or not 1 <= len(query.strip()) <= 80):
            raise ValueError("Введите ID, ник или тег (до 80 символов)")
        # Legacy entries sometimes have no external_member flag, but the
        # negative synthetic ID is enough to establish the data source.
        synthetic = and_(Participant.user_id < 0,
                         Participant.user_id > -1000000)
        manual = or_(Participant.external_member.is_(True), synthetic)
        records = self.db.query(Participant)
        if section == "no_registration":
            records = records.filter(manual)
        else:
            records = records.filter(
                Participant.external_member.is_not(True), ~synthetic)
        if query is not None:
            value = query.strip().lstrip("@")
            # Literal search: wildcard symbols entered by an admin are not SQL
            # LIKE metacharacters and must not unexpectedly return everything.
            escaped = (value.replace("\\", "\\\\")
                       .replace("%", "\\%").replace("_", "\\_"))
            pattern = f"%{escaped}%"
            filters = [
                Participant.game_nickname.ilike(pattern, escape="\\"),
                Participant.game_tag.ilike(pattern, escape="\\"),
                Participant.name.ilike(pattern, escape="\\"),
                Participant.username.ilike(pattern, escape="\\"),
            ]
            number = value.lstrip("-")
            if number.isascii() and number.isdecimal() and len(number) <= 18:
                user_id = int(value)
                if user_id != 0:
                    # A registered second profile uses -TelegramID. A manual
                    # no-ID record uses -1, -2... Show the exact signed match
                    # and allow the positive version as a convenient lookup.
                    filters.append(Participant.user_id.in_(
                        (user_id, -user_id)))
            records = records.filter(or_(*filters))
        total = records.count()
        pages = max(1, (total + per_page - 1) // per_page)
        current = min(page, pages - 1)
        rows = (records.order_by(Participant.id.desc())
                .offset(current * per_page).limit(per_page).all())
        return rows, current, pages, total

    def delete_synthetic_bot_user(self, user_id: int) -> bool:
        """Remove ONLY one admin-created no-registration entry and active links.

        Never abs() its negative ID: -3 is NOT Telegram user 3, and it is
        NOT a second profile of another Telegram account. Keep backups, all
        PlusPoint E transactions, Clicker wallet and financial archives.
        """
        from models import (CollectionEntry, CollectionTopup, UserRatingStats,
                            UserCollectionVote, UserCollectionParticipant,
                            GiveawayParticipant)
        if type(user_id) is not int or not -1000000 < user_id < 0:
            raise ValueError("Нужен ID участника без регистрации")
        try:
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            entry = (self.db.query(Participant).filter_by(user_id=user_id)
                     .with_for_update().first())
            if entry is None:
                self.db.rollback()
                return False
            if entry.external_member is not True or entry.name != "Без регистрации":
                raise ValueError("Этот ID не принадлежит созданному администратором игроку без регистрации")
            if entry.receipt_status == "pending" and entry.receipt_file_id:
                raise ValueError("Сначала проверьте ожидающий чек участника")
            pending_slot_receipts = self.db.query(CollectionEntry).filter_by(user_id=user_id).all()
            if any(row.receipt_status == "pending" and row.receipt_file_id
                   for row in pending_slot_receipts):
                raise ValueError("Сначала проверьте ожидающий чек выбранного сбора")
            # Preserve payment evidence; never silently discard a receipt still
            # awaiting admin review. Unpaid offers are expired to free capacity.
            topups = self.db.query(CollectionTopup).filter_by(user_id=user_id).all()
            if any(t.status == "pending_review" for t in topups):
                raise ValueError("Сначала проверьте ожидающий чек докупки игрока")
            for topup in topups:
                if topup.status == "awaiting_receipt":
                    topup.status = "expired"
            for model in (CollectionEntry, ParticipationHistory, UserRatingStats,
                          UserCollectionVote, UserCollectionParticipant,
                          GiveawayParticipant):
                self.db.query(model).filter_by(user_id=user_id).delete(
                    synchronize_session=False)
            self.db.delete(entry)
            self.db.commit()
            logger.info("Deleted synthetic SCM bot user with id %s", user_id)
            return True
        except Exception:
            self.db.rollback()
            raise

    def delete_user_registration(self, user_id: int) -> tuple:
        """Atomically remove bot registration and BOTH game profiles.

        Active slot-2 entries and user-collection registrations are removed.
        Backups, completed collection archives, group plus-points, and
        Clicker game progress are retained (shared accounting/history).
        Returns (changed, group_nickname_message_id).
        """
        from models import (
            CollectionEntry, UserRatingStats, UserCollectionVote,
            UserCollectionParticipant, GiveawayParticipant,
            NicknameTopicMessage, NicknameDeletePrompt, PrivateDeletePrompt
        )
        if user_id <= 0:
            raise ValueError("Telegram user_id must be positive")
        ids = (user_id, -user_id)
        registry = self.get_nickname_tag(user_id)
        message_id = registry.message_id if registry else None
        exists = (
            registry is not None or
            self.db.query(Participant.id).filter(Participant.user_id.in_(ids)).first() is not None or
            self.db.query(CollectionEntry.id).filter(CollectionEntry.user_id.in_(ids)).first() is not None
        )
        if not exists:
            return False, None
        try:
            for model in (Participant, ParticipationHistory, UserRatingStats,
                          CollectionEntry, UserCollectionVote, UserCollectionParticipant,
                          GiveawayParticipant):
                self.db.query(model).filter(model.user_id.in_(ids)).delete(synchronize_session=False)
            self.db.query(NicknameRegistry).filter_by(user_id=user_id).delete(synchronize_session=False)
            self.db.query(NicknameTopicMessage).filter_by(user_id=user_id).delete(synchronize_session=False)
            self.db.query(NicknameDeletePrompt).filter_by(user_id=user_id).delete(synchronize_session=False)
            self.db.query(PrivateDeletePrompt).filter_by(user_id=user_id).delete(synchronize_session=False)
            self.db.query(Settings).filter_by(key=f'active_profile_{user_id}').delete(synchronize_session=False)
            from party_android_store import invalidate_generation
            invalidate_generation(self.db, user_id)
            self.db.commit()
            Database._settings_cache.pop(f'active_profile_{user_id}', None)
            logger.info("SCM bot registration deleted for Telegram ID %s", user_id)
            return True, message_id
        except Exception:
            self.db.rollback()
            logger.exception("Registration deletion failed for Telegram ID %s", user_id)
            raise

    # ===== СЛУЖЕБНЫЕ СООБЩЕНИЯ ТОПИКА «НИКИ И ТЕГИ» =====

    def remember_nickname_topic_message(self, user_id: int, chat_id: int, message_id: int):
        """Persist command message IDs so /delete_me can remove old posts."""
        from models import NicknameTopicMessage
        if not (user_id > 0 and chat_id < 0 and message_id > 0):
            raise ValueError("Invalid nickname topic message metadata")
        if self.db.query(NicknameTopicMessage.id).filter_by(
                chat_id=chat_id, message_id=message_id).first():
            return
        try:
            self.db.add(NicknameTopicMessage(
                user_id=user_id, chat_id=chat_id, message_id=message_id))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def get_nickname_topic_messages(self, user_id: int, nickname_chat_id: int = None):
        """Return stored (chat_id, message_id) plus legacy registry last post."""
        from models import NicknameTopicMessage
        refs = {
            (row.chat_id, row.message_id)
            for row in self.db.query(NicknameTopicMessage).filter_by(user_id=user_id).all()
        }
        reg = self.get_nickname_tag(user_id)
        if reg and reg.message_id and nickname_chat_id:
            refs.add((nickname_chat_id, reg.message_id))
        return sorted(refs)

    def get_nickname_delete_prompt(self, user_id: int):
        from models import NicknameDeletePrompt
        return self.db.query(NicknameDeletePrompt).filter_by(user_id=user_id).first()

    def save_nickname_delete_prompt(self, user_id: int, chat_id: int, topic_id: int,
                                    command_message_id: int, prompt_message_id: int):
        """Exactly one currently valid dialog per user, restart-safe."""
        from models import NicknameDeletePrompt
        if not (user_id > 0 and chat_id < 0 and topic_id > 0
                and command_message_id > 0 and prompt_message_id > 0):
            raise ValueError("Invalid topic deletion prompt")
        try:
            row = self.get_nickname_delete_prompt(user_id)
            if row is None:
                row = NicknameDeletePrompt(user_id=user_id)
                self.db.add(row)
            row.chat_id = chat_id
            row.topic_id = topic_id
            row.command_message_id = command_message_id
            row.prompt_message_id = prompt_message_id
            row.created_at = datetime.now()
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def clear_nickname_delete_prompt(self, user_id: int, prompt_message_id: int = None):
        from models import NicknameDeletePrompt
        query = self.db.query(NicknameDeletePrompt).filter_by(user_id=user_id)
        if prompt_message_id is not None:
            query = query.filter_by(prompt_message_id=prompt_message_id)
        try:
            changed = query.delete(synchronize_session=False)
            self.db.commit()
            return bool(changed)
        except Exception:
            self.db.rollback()
            raise

    # ===== PRIVATE /delete_me CONFIRMATIONS =====

    def save_private_delete_prompt(self, user_id: int, chat_id: int, message_id: int):
        """Persist only the newest active private deletion confirmation."""
        from models import PrivateDeletePrompt
        if user_id <= 0 or chat_id != user_id or message_id <= 0:
            raise ValueError("Deletion prompt must be in user's own private chat")
        try:
            row = self.db.query(PrivateDeletePrompt).filter_by(user_id=user_id).first()
            if row is None:
                row = PrivateDeletePrompt(user_id=user_id)
                self.db.add(row)
            row.chat_id = chat_id
            row.message_id = message_id
            row.created_at = datetime.now()
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def is_private_delete_prompt_valid(self, user_id: int, chat_id: int,
                                       message_id: int, minutes: int = 15) -> bool:
        from models import PrivateDeletePrompt
        if user_id <= 0 or chat_id != user_id or message_id <= 0:
            return False
        row = self.db.query(PrivateDeletePrompt).filter_by(
            user_id=user_id, chat_id=chat_id, message_id=message_id
        ).first()
        return bool(row and row.created_at >= datetime.now() - timedelta(minutes=minutes))

    def clear_private_delete_prompt(self, user_id: int, chat_id: int = None,
                                    message_id: int = None) -> bool:
        """Clear only the prompt that the user actually clicked."""
        from models import PrivateDeletePrompt
        try:
            q = self.db.query(PrivateDeletePrompt).filter_by(user_id=user_id)
            if chat_id is not None:
                q = q.filter_by(chat_id=chat_id)
            if message_id is not None:
                q = q.filter_by(message_id=message_id)
            result = q.delete(synchronize_session=False)
            self.db.commit()
            return bool(result)
        except Exception:
            self.db.rollback()
            raise

    def expire_private_delete_prompts(self, minutes: int = 15) -> int:
        from models import PrivateDeletePrompt
        try:
            old = self.db.query(PrivateDeletePrompt).filter(
                PrivateDeletePrompt.created_at < datetime.now() - timedelta(minutes=minutes)
            ).delete(synchronize_session=False)
            self.db.commit()
            return old
        except Exception:
            self.db.rollback()
            raise

    def expire_nickname_delete_prompts(self, minutes: int = 15):
        from models import NicknameDeletePrompt
        cutoff = datetime.now() - timedelta(minutes=minutes)
        try:
            expired = self.db.query(NicknameDeletePrompt).filter(
                NicknameDeletePrompt.created_at < cutoff).all()
            refs = [
                (row.chat_id, row.command_message_id, row.prompt_message_id)
                for row in expired
            ]
            for row in expired:
                self.db.delete(row)
            self.db.commit()
            return refs
        except Exception:
            self.db.rollback()
            raise

    # ===== НИКИ И ТЕГИ ИЗ ГРУППЫ =====

    def _sync_active_collection_identity(self, user_id: int, nickname: str, tag: str):
        """Keep live roster copies current without rewriting finished-round history.

        Only the positive Telegram ID is touched: -user_id is an independent
        second game profile and must never inherit the primary tag.
        Caller commits the registry, primary user and roster in one transaction.
        """
        if user_id <= 0:
            return
        from models import CollectionEntry, CollectionSlot
        open_slots = (self.db.query(CollectionSlot.id)
                      .filter(CollectionSlot.status == "open").all())
        slot_ids = [slot_id for (slot_id,) in open_slots]
        if slot_ids:
            (self.db.query(CollectionEntry)
             .filter(CollectionEntry.collection_id.in_(slot_ids),
                     CollectionEntry.user_id == user_id)
             .update({"game_nickname": nickname, "game_tag": tag},
                     synchronize_session="fetch"))

    def reconcile_legacy_duplicate_tags(self, *, dry_run: bool = True) -> tuple[int, int]:
        """Repair only provable *_дубль disagreements for the SAME primary ID.

        A suffix alone is NOT proof of corruption: a genuine second profile or
        unrelated tag is never rewritten. If the topic registry and primary
        participant disagree by exactly this artificial suffix, the unsuffixed
        value wins only when no different profile or registry owns that tag.
        All other disagreements need an administrator's explicit decision.
        Returns (safe_matches, ambiguous_or_conflicting_matches).
        """
        from sqlalchemy import or_, func
        suffix = "_дубль"
        candidates = (
            self.db.query(NicknameRegistry, Participant)
            .join(Participant, Participant.user_id == NicknameRegistry.user_id)
            .filter(Participant.user_id > 0)
            .filter(or_(
                NicknameRegistry.game_tag.ilike("%\\_дубль", escape="\\"),
                Participant.game_tag.ilike("%\\_дубль", escape="\\"),
            ))
            .all()
        )
        corrected, skipped = 0, 0
        try:
            for registry, primary in candidates:
                profile_tag = (primary.game_tag or "").strip()
                registry_tag = (registry.game_tag or "").strip()
                if (profile_tag.casefold().endswith(suffix)
                        and profile_tag[:-len(suffix)].casefold() == registry_tag.casefold()):
                    canonical = registry_tag
                elif (registry_tag.casefold().endswith(suffix)
                      and registry_tag[:-len(suffix)].casefold() == profile_tag.casefold()):
                    canonical = profile_tag
                else:
                    skipped += 1
                    continue
                if not canonical:
                    skipped += 1
                    continue
                other_user = self.db.query(Participant.id).filter(
                    Participant.user_id != primary.user_id,
                    func.lower(Participant.game_tag) == canonical.lower(),
                ).first()
                other_registry = self.db.query(NicknameRegistry.id).filter(
                    NicknameRegistry.user_id != primary.user_id,
                    func.lower(NicknameRegistry.game_tag) == canonical.lower(),
                ).first()
                if other_user or other_registry:
                    skipped += 1
                    continue
                corrected += 1
                if not dry_run:
                    primary.game_tag = canonical
                    registry.game_tag = canonical
                    self._sync_active_collection_identity(
                        primary.user_id, (primary.game_nickname or "").strip(), canonical)
                    logger.info("Reconciled legacy SCM duplicate tag for Telegram ID %s",
                                primary.user_id)
            if not dry_run and corrected:
                self.db.commit()
            return corrected, skipped
        except Exception:
            self.db.rollback()
            raise

    def save_nickname_tag(self, user_id: int, name: str, nickname: str, tag: str, message_id: int = None) -> NicknameRegistry:
        """Сохраняет/обновляет ник и тег пользователя, полученные из темы 'Ники и теги'.
        message_id - id сообщения "+ник/*ник" в группе, запоминаем его, чтобы при следующей
        смене ника (команда "*ник ...") можно было удалить это старое сообщение из темы."""
        try:
            record = self.db.query(NicknameRegistry).filter(NicknameRegistry.user_id == user_id).first()
            if record:
                record.name = name
                record.game_nickname = nickname
                record.game_tag = tag
                if message_id is not None:
                    record.message_id = message_id
            else:
                record = NicknameRegistry(
                    user_id=user_id, name=name,
                    game_nickname=nickname, game_tag=tag,
                    message_id=message_id
                )
                self.db.add(record)
            # Registration and subsequent *ник edits update the PRIMARY
            # profile atomically with the nickname-topic registry. This also
            # makes bot search, /profile and the current roster agree.
            if user_id > 0:
                primary = self.db.query(Participant).filter_by(user_id=user_id).first()
                if primary is not None:
                    primary.game_nickname = nickname
                    primary.game_tag = tag
                    self._sync_active_collection_identity(user_id, nickname, tag)
            self.db.commit()
            self.db.refresh(record)
            logger.info(f"✅ Ник/тег сохранён: {name} -> {nickname} / {tag}")
            return record
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка сохранения ник/тег: {e}")
            raise

    def get_nickname_tag(self, user_id: int) -> Optional[NicknameRegistry]:
        """Возвращает сохранённый ник/тег пользователя (или None, если он ещё не писал в теме)"""
        return self.db.query(NicknameRegistry).filter(NicknameRegistry.user_id == user_id).first()

    def delete_nickname_tag(self, user_id: int) -> Optional[int]:
        """Удаляет запись ник/тег пользователя (например, когда он покинул группу).
        Возвращает message_id последнего сообщения с ником/тегом (чтобы вызывающий код
        мог удалить само сообщение из группы) или None, если записи не было."""
        try:
            record = self.db.query(NicknameRegistry).filter(NicknameRegistry.user_id == user_id).first()
            if not record:
                return None
            message_id = record.message_id
            self.db.delete(record)
            self.db.commit()
            logger.info(f"🗑 Ник/тег удалён (пользователь {user_id} покинул группу)")
            return message_id
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка удаления ник/тег: {e}")
            return None

    # ===== ИСТОРИЯ =====


    def add_participation_history(self, history_data: Dict) -> ParticipationHistory:
        try:
            history = ParticipationHistory(**history_data)
            self.db.add(history)
            self.db.commit()
            self.db.refresh(history)
            return history
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка добавления истории: {e}")
            raise


    def get_participation_history(self, user_id: int) -> List[ParticipationHistory]:
        return self.db.query(ParticipationHistory).filter(
            ParticipationHistory.user_id == user_id
        ).order_by(ParticipationHistory.created_at.desc()).all()

    def get_rating_leaderboard(self, period_start, limit: int = 15) -> List[tuple]:
        """Топ по количеству участий за текущий период рейтинга (с period_start
        по сейчас) - (user_id, имя, количество), отсортировано по убыванию.
        Имя берётся из текущей карточки участника (Participant), а не из
        истории - так актуальнее, если человек потом менял ник/имя."""
        from collections import Counter
        rows = self.db.query(ParticipationHistory.user_id).filter(
            ParticipationHistory.created_at >= period_start
        ).all()
        counts = Counter(r[0] for r in rows)
        result = []
        for user_id, count in counts.most_common(limit):
            p = self.get_participant(user_id)
            name = p.name if p else f"ID {user_id}"
            result.append((user_id, name, count))
        return result


    def get_all_history(self) -> List[ParticipationHistory]:
        return self.db.query(ParticipationHistory).all()

    # ===== БЕЙДЖИ / РЕЙТИНГ (только успешно ЗАВЕРШЁННЫЕ сборы) =====

    def _stage_completed_rating_credit(self, user_id: int, name: str,
                                      username: Optional[str], role: ParticipantRole,
                                      tickets: int = 0, ruby_amount: int = 0):
        """Stage a completed-game score without committing separately.

        The caller commits ratings together with the finished-round transition
        or a primary-round completion marker, preventing partial/duplicate wins.
        """
        if role not in (ParticipantRole.DONAT, ParticipantRole.RUBY, ParticipantRole.GUEST):
            raise ValueError("Invalid rating role")
        # Different collections hold different locks. A Python read/modify/write
        # loses one increment when they finish for the same person concurrently.
        # UPSERT makes both first insertion and every counter increment atomic.
        dialect = self.db.get_bind().dialect.name
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        elif dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
        else:
            raise ValueError("Unsupported rating database")
        increments = {
            "times_donat": int(role == ParticipantRole.DONAT),
            "times_ruby": int(role == ParticipantRole.RUBY),
            "times_guest": int(role == ParticipantRole.GUEST),
            "tickets_total": max(0, int(tickets or 0)) if role == ParticipantRole.DONAT else 0,
            "ruby_total": max(0, int(ruby_amount or 0)) if role == ParticipantRole.RUBY else 0,
        }
        values = dict(user_id=int(user_id), name=name or f"ID {user_id}", username=username,
                      updated_at=datetime.now(), **increments)
        updates = {field: func.coalesce(getattr(UserRatingStats, field), 0) + amount
                   for field, amount in increments.items()}
        updates.update(name=name or UserRatingStats.name, username=username, updated_at=datetime.now())
        self.db.execute(insert(UserRatingStats).values(**values).on_conflict_do_update(
            index_elements=[UserRatingStats.user_id], set_=updates))
        for loaded in list(self.db.identity_map.values()):
            if isinstance(loaded, UserRatingStats) and loaded.__dict__.get("user_id") == int(user_id):
                self.db.expire(loaded)

    def _stage_completed_primary_round_credit(self) -> int:
        """Stage scores and the once-per-round marker under the primary lock."""
        marker_key = "rating_primary_round_counted"
        if (self._primary_live_setting("collection_open", "0") != "1"
                or self._primary_live_setting("collection_test_mode", "0") == "1"
                or self._primary_live_setting(marker_key, "0") == "1"):
            return 0
        participants = self.get_eligible_participants()
        if not participants:
            return 0
        for person in sorted(participants, key=lambda item: item.user_id):
            self._stage_completed_rating_credit(
                person.user_id, person.name, person.username, person.role,
                tickets=person.tickets, ruby_amount=person.ruby_amount)
        marker = self.db.query(Settings).filter_by(key=marker_key).first()
        if marker is None:
            self.db.add(Settings(key=marker_key, value="1"))
        else:
            marker.value = "1"
        Database._settings_cache.pop(marker_key, None)
        return len(participants)

    def credit_completed_primary_round(self) -> int:
        """Credit every confirmed role once, including manually added/E-paid guests."""
        try:
            if self.db.get_bind().dialect.name == "sqlite" and self.db.in_transaction():
                self.db.commit()
            self._lock_primary_collection_capacity()
            count = self._stage_completed_primary_round_credit()
            self.db.commit()
            return count
        except Exception:
            self.db.rollback()
            raise

    def record_primary_game_invitation(self, expected_round_token: str, *, chat_id=None, topic_id=None):
        """Persist the real post time; restarts must not lose rating finalization."""
        token = str(expected_round_token or "")
        if not token:
            raise ValueError("Не задан идентификатор сбора №1")
        try:
            self._lock_primary_collection_capacity()
            if (self._primary_live_setting("collection_open", "0") != "1"
                    or self._primary_live_setting("collection_1_collector_round_token", "") != token):
                raise ValueError("Сбор №1 уже сменился или закрыт")
            key = "collection_1_game_invitation"
            current = self.db.query(Settings).filter_by(key=key).first()
            try:
                saved = json.loads(current.value or "{}") if current else {}
            except (ValueError, TypeError):
                saved = {}
            # Retrying a published round must not push its deadline forward.
            if not isinstance(saved, dict) or saved.get("token") != token:
                saved = {"token": token, "posted_at": datetime.now(timezone.utc).isoformat(),
                         "chat_id": chat_id, "topic_id": topic_id}
            for setting_key, value in (
                (key, json.dumps(saved, ensure_ascii=False)),
                ("collection_1_game_invite_published_token", token),
            ):
                row = self.db.query(Settings).filter_by(key=setting_key).first()
                if row is None:
                    self.db.add(Settings(key=setting_key, value=value))
                else:
                    row.value = value
                Database._settings_cache.pop(setting_key, None)
            self.db.commit()
            return saved
        except Exception:
            self.db.rollback()
            raise

    def finish_primary_after_invite_if_due(self, *, now=None, delay_seconds=300, android_actor=None, android_round=None, android_reason=None):
        """Atomically rate and clear only the posted primary round, after its deadline."""
        if type(delay_seconds) is not int or delay_seconds < 0:
            raise ValueError("Некорректная задержка завершения")
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ValueError("Требуется время с часовым поясом")
        try:
            self._lock_primary_collection_capacity()
            if android_actor is not None:
                self._android_check_receipt_admin(android_actor)
                self._android_check_round(1, android_round, required=android_actor is not None)
            if self._primary_live_setting("collection_open", "0") != "1":
                self.db.rollback()
                return None
            raw = self._primary_live_setting("collection_1_game_invitation", "{}")
            batch = json.loads(raw)
            token = self._primary_live_setting("collection_1_collector_round_token", "")
            if (not isinstance(batch, dict) or not token or batch.get("token") != token
                    or self._primary_live_setting("collection_1_game_invite_published_token", "") != token):
                self.db.rollback()
                return None
            posted = datetime.fromisoformat(batch["posted_at"])
            if posted.tzinfo is None:
                raise ValueError("Время приглашения без часового пояса")
            if now.astimezone(timezone.utc) < posted + timedelta(seconds=delay_seconds):
                self.db.rollback()
                return None
            test_mode = self._primary_live_setting("collection_test_mode", "0") == "1"
            if not test_mode and (self.get_pending_receipts() or not self.get_eligible_participants()):
                self.db.rollback()
                return None
            if android_actor is not None and (test_mode or self.db.query(Participant).filter_by(receipt_status="processing").first()):
                self.db.rollback()
                return None
            credited = self._stage_completed_primary_round_credit()
            if android_actor is not None:
                self._android_collection_audit(android_actor, "finish_round", 1, 0,
                    {"round": android_round, "reason": android_reason, "ratings_credited": credited})
            self._stage_primary_round_close()
            self.db.commit()
            self.db.expire_all()
            for key in ("collection_open", "plus_guest_extra_slots", "rating_primary_round_counted"):
                Database._settings_cache.pop(key, None)
            return {"status": "closed" if test_mode else "finished", "ratings_credited": credited,
                    "chat_id": batch.get("chat_id"), "topic_id": batch.get("topic_id")}
        except Exception:
            self.db.rollback()
            raise

    def increment_badge_stats(self, user_id: int, name: str, username: Optional[str], role: ParticipantRole, amount: int = 0):
        """Засчитывает +1 участие нужной роли (+ суммирует потраченное - билеты
        для донатера, рубины для спонсора) - вызывается ТОЛЬКО при настоящем
        "🎯 Завершить сбор" (сбор состоялся), никогда при "⏸ Закрыть сбор"
        (досрочная отмена) - именно это отличает рейтинг от обычной статистики."""
        try:
            self._stage_completed_rating_credit(
                user_id, name, username, role,
                tickets=amount if role == ParticipantRole.DONAT else 0,
                ruby_amount=amount if role == ParticipantRole.RUBY else 0)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def get_badge_leaderboard(self, limit: int = 20) -> List[UserRatingStats]:
        """Топ по общему числу участий (донатер+спонсор+гость) за текущий
        полугодовой период, по убыванию."""
        entries = self.db.query(UserRatingStats).all()
        entries.sort(key=lambda e: (e.times_donat + e.times_ruby + e.times_guest), reverse=True)
        return [e for e in entries if (e.times_donat + e.times_ruby + e.times_guest) > 0][:limit]

    def get_user_badge_stats(self, user_id: int) -> Optional[UserRatingStats]:
        return self.db.query(UserRatingStats).filter(UserRatingStats.user_id == user_id).first()

    def get_user_badge_rank(self, user_id: int) -> Optional[int]:
        """Место пользователя в общем рейтинге (1 = первое место), или None,
        если у него вообще нет ни одного зачтённого участия."""
        entries = self.db.query(UserRatingStats).all()
        entries = [e for e in entries if (e.times_donat + e.times_ruby + e.times_guest) > 0]
        entries.sort(key=lambda e: (e.times_donat + e.times_ruby + e.times_guest), reverse=True)
        for i, e in enumerate(entries, 1):
            if e.user_id == user_id:
                return i
        return None

    _BADGE_ROLE_COUNT_FIELD = {
        'donat': 'times_donat',
        'ruby': 'times_ruby',
        'guest': 'times_guest',
    }
    _BADGE_ROLE_SORT_FIELD = {
        'donat': 'tickets_total',
        'ruby': 'ruby_total',
        'guest': 'times_guest',
    }

    def get_badge_leaderboard_by_role(self, role_key: str, limit: int = 20) -> List[UserRatingStats]:
        """Топ отдельно по одной роли ('donat'/'ruby'/'guest') - для донатеров
        и спонсоров сортировка по СУММЕ потраченного (билеты/рубины), не по
        числу игр (у гостей суммы нет - там по числу игр)."""
        count_field = self._BADGE_ROLE_COUNT_FIELD[role_key]
        sort_field = self._BADGE_ROLE_SORT_FIELD[role_key]
        entries = self.db.query(UserRatingStats).all()
        entries = [e for e in entries if getattr(e, count_field) > 0]
        entries.sort(key=lambda e: getattr(e, sort_field), reverse=True)
        return entries[:limit]

    def get_user_badge_rank_by_role(self, role_key: str, user_id: int) -> Optional[int]:
        count_field = self._BADGE_ROLE_COUNT_FIELD[role_key]
        sort_field = self._BADGE_ROLE_SORT_FIELD[role_key]
        entries = self.db.query(UserRatingStats).all()
        entries = [e for e in entries if getattr(e, count_field) > 0]
        entries.sort(key=lambda e: getattr(e, sort_field), reverse=True)
        for i, e in enumerate(entries, 1):
            if e.user_id == user_id:
                return i
        return None

    def reset_all_badge_stats(self):
        """Полное обнуление рейтинга раз в полгода - см. вызов в сторожевом цикле."""
        self.db.query(UserRatingStats).update({
            UserRatingStats.times_donat: 0,
            UserRatingStats.times_ruby: 0,
            UserRatingStats.times_guest: 0,
            UserRatingStats.tickets_total: 0,
            UserRatingStats.ruby_total: 0,
        })
        self.db.commit()

    # ===== АКТИВНОСТЬ ГРУППЫ (капча + трекинг + автокик неактивных) =====

    def get_chat_member_activity(self, chat_id: int, user_id: int) -> Optional[ChatMember]:
        return self.db.query(ChatMember).filter(
            ChatMember.chat_id == chat_id, ChatMember.user_id == user_id
        ).first()

    def import_chat_member(self, data: Dict) -> ChatMember:
        """Восстанавливает запись активности/ника из полного экспорта -
        находит по (chat_id, user_id), обновляет если уже есть, создаёт
        если нет."""
        m = self.get_chat_member_activity(data['chat_id'], data['user_id'])
        if m:
            for key, value in data.items():
                if hasattr(m, key):
                    setattr(m, key, value)
        else:
            m = ChatMember(**{k: v for k, v in data.items() if hasattr(ChatMember, k)})
            self.db.add(m)
        self.db.commit()
        return m

    def touch_chat_member_activity(self, chat_id: int, user_id: int, full_name: str, username: Optional[str]):
        """Вызывается на любое сообщение участника в группе - обновляет last_seen,
        снимает пометку "предупреждён" (раз снова активен) и помечает как
        verified (раз пишет - точно прошёл капчу или писал ещё до её появления)."""
        member = self.get_chat_member_activity(chat_id, user_id)
        now = datetime.now()
        if member:
            member.last_seen = now
            member.verified = True
            member.warned_at = None
            member.full_name = full_name
            if username:
                member.username = username
        else:
            member = ChatMember(
                chat_id=chat_id, user_id=user_id, full_name=full_name,
                username=username or "", verified=True, last_seen=now, joined_at=now,
            )
            self.db.add(member)
        self.db.commit()

    def mark_chat_member_verified(self, chat_id: int, user_id: int, full_name: str, username: Optional[str]):
        """Прошёл капчу при входе - создаёт/обновляет запись как verified."""
        member = self.get_chat_member_activity(chat_id, user_id)
        now = datetime.now()
        if member:
            member.verified = True
            member.last_seen = now
            member.warned_at = None
        else:
            member = ChatMember(
                chat_id=chat_id, user_id=user_id, full_name=full_name,
                username=username or "", verified=True, last_seen=now, joined_at=now,
            )
            self.db.add(member)
        self.db.commit()

    def get_all_chat_members_activity(self, chat_id: int) -> List[ChatMember]:
        return self.db.query(ChatMember).filter(
            ChatMember.chat_id == chat_id, ChatMember.verified == True
        ).all()

    def delete_chat_member_activity(self, chat_id: int, user_id: int):
        member = self.get_chat_member_activity(chat_id, user_id)
        if member:
            self.db.delete(member)
            self.db.commit()

    def reset_group_activity(self, chat_id: int) -> int:
        """Полный сброс модуля активности для группы: удаляет ВСЕХ
        отслеживаемых участников (ChatMember) и всю дневную статистику
        (ChatActivityDaily, включая чек-ины "Я здесь") - с завтрашнего дня
        счётчики "N/7 дней активен" начинают копиться заново с нуля.
        Возвращает, сколько участников было удалено из трекинга."""
        deleted = self.db.query(ChatMember).filter(ChatMember.chat_id == chat_id).delete()
        self.db.query(ChatActivityDaily).filter(ChatActivityDaily.chat_id == chat_id).delete()
        self.db.commit()
        return deleted

    def increment_daily_activity(self, chat_id: int, user_id: int, date_str: str):
        """+1 к счётчику сообщений за этот день - вызывается на каждое
        сообщение в группе (см. GroupActivityMiddleware)."""
        entry = self.db.query(ChatActivityDaily).filter(
            ChatActivityDaily.chat_id == chat_id, ChatActivityDaily.user_id == user_id,
            ChatActivityDaily.date == date_str
        ).first()
        if entry:
            entry.message_count = (entry.message_count or 0) + 1
        else:
            entry = ChatActivityDaily(chat_id=chat_id, user_id=user_id, date=date_str, message_count=1)
            self.db.add(entry)
        self.db.commit()

    def mark_daily_checkin(self, chat_id: int, user_id: int, date_str: str) -> bool:
        """Persist one per-person daily mark and detect repeated clicks safely.

        A per-(chat,user,date) PostgreSQL advisory transaction lock prevents two
        simultaneous button presses from both seeing an absent row. Existing
        activity rows remain unchanged except for checked_in; no schema migration.
        Duplicate historical activity rows may already exist, so search ALL.
        """
        try:
            if self.db.get_bind().dialect.name == "postgresql":
                import hashlib
                from sqlalchemy import text
                lock_data = f"scm_daily_checkin:{chat_id}:{user_id}:{date_str}".encode()
                lock_key = int.from_bytes(
                    hashlib.blake2b(lock_data, digest_size=8).digest(),
                    "big", signed=True,
                )
                self.db.execute(
                    text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key},
                )
            entries = self.db.query(ChatActivityDaily).filter(
                ChatActivityDaily.chat_id == chat_id,
                ChatActivityDaily.user_id == user_id,
                ChatActivityDaily.date == date_str,
            ).all()
            if any(bool(row.checked_in) for row in entries):
                self.db.rollback()  # release the advisory transaction lock
                return False
            if entries:
                for row in entries:
                    row.checked_in = True
            else:
                self.db.add(ChatActivityDaily(
                    chat_id=chat_id, user_id=user_id,
                    date=date_str, message_count=0, checked_in=True,
                ))
            self.db.commit()
            return True
        except Exception:
            self.db.rollback()
            raise

    def get_checkin_days_by_user(self, chat_id: int, since_date_str: str) -> Dict[int, int]:
        """{user_id: сколько_дней_из_периода_отметился_кнопкой} - параллельно
        get_active_days_by_user (тот же период, но по явным чек-инам, а не по
        факту хотя бы одного сообщения)."""
        rows = self.db.query(ChatActivityDaily.user_id, ChatActivityDaily.date).filter(
            ChatActivityDaily.chat_id == chat_id, ChatActivityDaily.date >= since_date_str,
            ChatActivityDaily.checked_in == True
        ).all()
        result: Dict[int, int] = {}
        for user_id, _date in rows:
            result[user_id] = result.get(user_id, 0) + 1
        return result

    def get_checkin_dates_by_user(self, chat_id: int, since_date_str: str) -> Dict[int, set]:
        """{user_id: {множество дат 'YYYY-MM-DD', когда реально отмечался}} -
        в отличие от get_checkin_days_by_user (только счётчик), тут видно
        КОНКРЕТНО какие дни - нужно для подробного просмотра по дням, чтобы
        можно было точно проверить утверждение "я отмечался такого-то
        числа", а не верить/не верить на слово."""
        rows = self.db.query(ChatActivityDaily.user_id, ChatActivityDaily.date).filter(
            ChatActivityDaily.chat_id == chat_id, ChatActivityDaily.date >= since_date_str,
            ChatActivityDaily.checked_in == True
        ).all()
        result: Dict[int, set] = {}
        for user_id, date_str in rows:
            result.setdefault(user_id, set()).add(date_str)
        return result

    def get_today_checkin_user_ids(self, chat_id: int, date_str: str) -> set:
        """user_id всех, кто уже отметился сегодня - чтобы не показывать
        повторно активную кнопку тем, кто уже нажал (и для счётчика в самом
        сообщении с кнопкой)."""
        rows = self.db.query(ChatActivityDaily.user_id).filter(
            ChatActivityDaily.chat_id == chat_id, ChatActivityDaily.date == date_str,
            ChatActivityDaily.checked_in == True
        ).all()
        return {r[0] for r in rows}

    def has_checked_in_today(self, chat_id: int, user_id: int, date_str: str) -> bool:
        # Old deployments could create duplicate activity rows during parallel
        # callbacks. A False first row must never mask a True check-in.
        return self.db.query(ChatActivityDaily.id).filter(
            ChatActivityDaily.chat_id == chat_id,
            ChatActivityDaily.user_id == user_id,
            ChatActivityDaily.date == date_str,
            ChatActivityDaily.checked_in.is_(True),
        ).first() is not None

    def was_gate_nudged_today(self, chat_id: int, user_id: int, date_str: str) -> bool:
        entry = self.db.query(ChatActivityDaily).filter(
            ChatActivityDaily.chat_id == chat_id, ChatActivityDaily.user_id == user_id,
            ChatActivityDaily.date == date_str
        ).first()
        return bool(entry and entry.gate_nudged)

    def mark_gate_nudged(self, chat_id: int, user_id: int, date_str: str, message_id: int = None):
        entry = self.db.query(ChatActivityDaily).filter(
            ChatActivityDaily.chat_id == chat_id, ChatActivityDaily.user_id == user_id,
            ChatActivityDaily.date == date_str
        ).first()
        if entry:
            entry.gate_nudged = True
            if message_id:
                entry.gate_nudge_message_id = message_id
        else:
            entry = ChatActivityDaily(chat_id=chat_id, user_id=user_id, date=date_str, message_count=0,
                                       gate_nudged=True, gate_nudge_message_id=message_id)
            self.db.add(entry)
        self.db.commit()

    def pop_gate_nudge_message_id(self, chat_id: int, user_id: int, date_str: str) -> Optional[int]:
        """Возвращает id сообщения-напоминания (если было) и сразу очищает
        поле - чтобы не пытаться удалить одно и то же сообщение повторно."""
        entry = self.db.query(ChatActivityDaily).filter(
            ChatActivityDaily.chat_id == chat_id, ChatActivityDaily.user_id == user_id,
            ChatActivityDaily.date == date_str
        ).first()
        if not entry or not entry.gate_nudge_message_id:
            return None
        message_id = entry.gate_nudge_message_id
        entry.gate_nudge_message_id = None
        self.db.commit()
        return message_id

    # ===== СИСТЕМА "+" (репутация в группе) =====

    def _guard_wallet_credit(self, *user_ids):
        from models import BotUserBlock
        ids = sorted({abs(int(uid)) for uid in user_ids})
        self._guard_migration_wallet(*ids)
        if self.db.get_bind().dialect.name == "postgresql":
            for uid in ids:
                self._lock_plus_wallet(uid)
        elif self.db.get_bind().dialect.name == "sqlite":
            from sqlalchemy import text
            if not self.db.connection().connection.driver_connection.in_transaction:
                self.db.execute(text("BEGIN IMMEDIATE"))
        pending_keys = [f"manual_sanction_pending:{uid}" for uid in ids]
        if (self.db.query(BotUserBlock.id).filter(BotUserBlock.user_id.in_(ids)).first() or
                self.db.query(Settings.id).filter(Settings.key.in_(pending_keys)).first()):
            self.db.rollback()
            raise ValueError("Участник заблокирован: операции с Е недоступны.")

    def _guard_migration_wallet(self, *user_ids):
        from party_android_recovery_barrier import guard_writes
        ids = sorted({abs(int(uid)) for uid in user_ids if int(uid) != 0})
        if ids:
            guard_writes(self.db.connection(), *ids)

    def add_plus_point(self, chat_id: int, giver_id: int, receiver_id: int):
        self._guard_wallet_credit(giver_id, receiver_id)
        entry = PlusPoint(chat_id=chat_id, giver_id=giver_id, receiver_id=receiver_id, amount=1, reason='group_plus')
        self.db.add(entry)
        self.db.commit()

    def count_plus_given_today(self, chat_id: int, giver_id: int, day_start: datetime) -> int:
        """Сколько ОБЫЧНЫХ (не списание/не обнуление) плюсов человек уже
        выдал с начала сегодняшнего дня - для дневного лимита (5/день).
        day_start - начало суток, посчитанное вызывающим кодом по
        московскому времени (now_local()), не серверному."""
        return self.db.query(PlusPoint).filter(
            PlusPoint.chat_id == chat_id, PlusPoint.giver_id == giver_id,
            PlusPoint.reason == 'group_plus', PlusPoint.amount > 0,
            PlusPoint.created_at >= day_start
        ).count()

    def has_given_to_today(self, chat_id: int, giver_id: int, receiver_id: int, day_start: datetime) -> bool:
        """Уже ставил ли этот человек балл ИМЕННО этому получателю сегодня -
        отдельный лимит от общего дневного (5/день суммарно): нельзя просто
        накрутить весь дневной лимит одному и тому же человеку, максимум
        +1 в сутки на пару "кто кому"."""
        exists = self.db.query(PlusPoint).filter(
            PlusPoint.chat_id == chat_id, PlusPoint.giver_id == giver_id,
            PlusPoint.receiver_id == receiver_id, PlusPoint.reason == 'group_plus',
            PlusPoint.amount > 0, PlusPoint.created_at >= day_start
        ).first()
        return exists is not None

    def get_user_plus_total(self, chat_id: int, user_id: int) -> int:
        total = self.db.query(func.coalesce(func.sum(PlusPoint.amount), 0)).filter(
            PlusPoint.chat_id == chat_id, PlusPoint.receiver_id == user_id
        ).scalar()
        return int(total or 0)

    def get_last_received_plus_points(self, chat_id: int, user_id: int, limit: int = 3) -> List[PlusPoint]:
        """Последние N начислений "Е", которые ПОЛУЧИЛ этот человек - именно
        обычные person-to-person подарки (reason='group_plus'), не ручные
        начисления/списания админом - для профиля, "от кого был подарок",
        чтобы человек видел, кому сказать спасибо."""
        return (self.db.query(PlusPoint)
                .filter(PlusPoint.chat_id == chat_id, PlusPoint.receiver_id == user_id,
                        PlusPoint.reason == 'group_plus', PlusPoint.amount > 0)
                .order_by(PlusPoint.created_at.desc())
                .limit(limit).all())

    def get_plus_givers_since(self, chat_id: int, user_id: int, since: datetime) -> List[Tuple[int, int]]:
        """[(giver_id, сколько_раз)] - кто дарил "Е" этому человеку с
        момента since (например последние 24 часа) - для команды "/Е" в
        топике баллов. Обычно 1 раз от каждого (дневной лимит - не больше
        1 конкретному человеку в сутки), но если окно "последние 24 часа"
        зацепило границу суток - теоретически может быть и 2."""
        rows = (self.db.query(PlusPoint.giver_id, func.count(PlusPoint.id))
                .filter(PlusPoint.chat_id == chat_id, PlusPoint.receiver_id == user_id,
                        PlusPoint.reason == 'group_plus', PlusPoint.amount > 0,
                        PlusPoint.created_at >= since)
                .group_by(PlusPoint.giver_id)
                .order_by(func.max(PlusPoint.created_at).desc())
                .all())
        return [(giver_id, count) for giver_id, count in rows]

    def get_all_plus_points_raw(self, chat_id: int) -> List[PlusPoint]:
        """Полная история начислений "Е" (не итоговые суммы) - для полного
        экспорта, чтобы после восстановления продолжали работать "последние
        подарки" в профиле и стрик по еженедельному топ-3."""
        return self.db.query(PlusPoint).filter(PlusPoint.chat_id == chat_id).all()

    def import_plus_point(self, data: Dict):
        entry = PlusPoint(**{k: v for k, v in data.items() if hasattr(PlusPoint, k)})
        entry._bank_skip = True  # Historical import is not a new bank payment.
        self.db.add(entry)

    def get_all_plus_totals(self, chat_id: int) -> Dict[int, int]:
        """{user_id: сумма_баллов} по всем, у кого хоть раз менялся баланс в
        этой группе - для админ-списка "➕ Система +", отсортировать/
        отфильтровать (например только > 0) вызывающий код может сам."""
        rows = self.db.query(
            PlusPoint.receiver_id, func.coalesce(func.sum(PlusPoint.amount), 0)
        ).filter(PlusPoint.chat_id == chat_id).group_by(PlusPoint.receiver_id).all()
        return {user_id: int(total) for user_id, total in rows}

    def reset_user_plus_points(self, chat_id: int, user_id: int, admin_id: int):
        """Обнуление за нарушение правил/накрутку - записывает списывающую
        строку на "минус текущий баланс" (а не удаляет историю целиком) -
        видно в логе, что баланс был обнулён явно админом, а не просто
        никогда не начислялся."""
        self._guard_migration_wallet(user_id)
        current = self.get_user_plus_total(chat_id, user_id)
        if current == 0:
            return
        entry = PlusPoint(chat_id=chat_id, giver_id=admin_id, receiver_id=user_id,
                           amount=-current, reason='admin_reset')
        self.db.add(entry)
        self.db.commit()

    def deduct_plus_points(self, chat_id: int, user_id: int, amount: int, giver_id: int):
        self._guard_migration_wallet(user_id)
        entry = PlusPoint(chat_id=chat_id, giver_id=giver_id, receiver_id=user_id,
                           amount=-amount, reason='redeem_guest')
        self.db.add(entry)
        self.db.commit()

    def admin_grant_points(self, chat_id: int, admin_id: int, user_id: int, amount: int):
        """Ручное начисление баллов админом из "🚫 НЕ ТРОГАТЬ" -> "Управление
        системой +" -> "➕ Начислить баллы" - в отличие от обычного
        group_plus (всегда +1, от любого участника), тут произвольная сумма,
        только от админа."""
        self._guard_wallet_credit(user_id)
        entry = PlusPoint(chat_id=chat_id, giver_id=admin_id, receiver_id=user_id,
                           amount=amount, reason='admin_grant')
        self.db.add(entry)
        self.db.commit()

    def pay_salary(self, chat_id: int, user_id: int, amount: int):
        """Credit gross salary to the shared ledger.

        The ledger's central session listener atomically withholds the
        configured salary tax for both scheduled and manual salary credits.
        """
        self._guard_wallet_credit(user_id)
        entry = PlusPoint(chat_id=chat_id, giver_id=chat_id, receiver_id=user_id,
                          amount=amount, reason='salary')
        self.db.add(entry)
        self.db.commit()

    def admin_direct_send_points(self, chat_id: int, giver_id: int, receiver_id: int, amount: int):
        """Личная отправка баллов зарплатным админом другому человеку -
        кнопка "📤 Отправить Е-баллы" в профиле, свой отдельный лимит
        (50/сутки, см. get_admin_direct_send_total_today), НЕ тот же
        дневной лимит, что у обычного триггера "Е" в группе.

        БАГ, который это чинит: раньше это было ТОЛЬКО начисление получателю,
        без списания у отправителя - зарплатный админ мог "печатать" баллы
        из ниоткуда себе/другу до 50 в день, без всяких затрат со своей
        стороны. Теперь это настоящий перевод: у отправителя баланс
        УМЕНЬШАЕТСЯ ровно на ту же сумму, что получает получатель - двумя
        отдельными строками, чтобы get_user_plus_total (сумма по
        receiver_id) корректно учла обе стороны без изменения самой этой
        функции подсчёта."""
        if type(amount) is not int or not 0 < amount <= 2_000_000_000 or giver_id == receiver_id:
            raise ValueError("Некорректная сумма или получатель")
        self._guard_wallet_credit(giver_id, receiver_id)
        if self.get_user_plus_total(chat_id, giver_id) < amount:
            self.db.rollback()
            raise ValueError("Недостаточно Е для перевода")
        debit = PlusPoint(chat_id=chat_id, giver_id=giver_id, receiver_id=giver_id,
                           amount=-amount, reason='admin_direct_send')
        credit = PlusPoint(chat_id=chat_id, giver_id=giver_id, receiver_id=receiver_id,
                            amount=amount, reason='admin_direct_send')
        self.db.add(debit)
        self.db.add(credit)
        self.db.commit()

    def admin_deduct_points(self, chat_id: int, admin_id: int, user_id: int, amount: int) -> int:
        """Ручное списание - если запрошенная сумма больше текущего баланса,
        списывает ровно сколько есть (баланс не должен уходить в минус).
        Возвращает, сколько реально списали."""
        self._guard_migration_wallet(user_id)
        current = self.get_user_plus_total(chat_id, user_id)
        actual = min(amount, current)
        if actual <= 0:
            return 0
        entry = PlusPoint(chat_id=chat_id, giver_id=admin_id, receiver_id=user_id,
                           amount=-actual, reason='admin_deduct')
        self.db.add(entry)
        self.db.commit()
        return actual

    def create_plus_reset_request(self, chat_id: int, requested_by: int, target_user_ids: list, reason: str) -> PlusResetRequest:
        req = PlusResetRequest(
            chat_id=chat_id, requested_by=requested_by,
            target_user_ids=",".join(str(x) for x in target_user_ids),
            reason=reason, status='pending'
        )
        self.db.add(req)
        self.db.commit()
        self.db.refresh(req)
        return req

    def get_plus_reset_request(self, request_id: int) -> Optional[PlusResetRequest]:
        return self.db.query(PlusResetRequest).filter(PlusResetRequest.id == request_id).first()

    def get_pending_plus_reset_requests(self, chat_id: int) -> List[PlusResetRequest]:
        """Для "📩 Заявки на обнуление" - экран-инбокс на случай, если
        супер-админ пропустил/смахнул присланное push-уведомление с
        кнопками, но заявка всё ещё ждёт решения."""
        return (self.db.query(PlusResetRequest)
                .filter(PlusResetRequest.chat_id == chat_id, PlusResetRequest.status == 'pending')
                .order_by(PlusResetRequest.created_at.asc()).all())

    def update_plus_reset_request(self, request_id: int, data: Dict) -> Optional[PlusResetRequest]:
        req = self.get_plus_reset_request(request_id)
        if req:
            for key, value in data.items():
                setattr(req, key, value)
            self.db.commit()
            self.db.refresh(req)
        return req

    # ===== ЕЖЕНЕДЕЛЬНЫЙ ТОП-3 "Е" =====

    def get_weekly_points_totals(self, chat_id: int, week_start: datetime, week_end: datetime) -> Dict[int, int]:
        """{user_id: суммарный прирост баллов ЗА ЭТУ НЕДЕЛЮ} - НЕ общий
        баланс, а именно сколько набрано в интервале [week_start, week_end).
        Учитывает вообще все изменения баланса за неделю (и обычные +1 от
        участников, и ручные начисления/списания админом) - честный "чистый"
        прирост за неделю, а не только group_plus."""
        rows = self.db.query(
            PlusPoint.receiver_id, func.coalesce(func.sum(PlusPoint.amount), 0)
        ).filter(
            PlusPoint.chat_id == chat_id,
            PlusPoint.created_at >= week_start, PlusPoint.created_at < week_end
        ).group_by(PlusPoint.receiver_id).all()
        return {user_id: int(total) for user_id, total in rows}

    def save_weekly_rank(self, chat_id: int, user_id: int, position: int, week_points: int, week_start_str: str):
        entry = PlusWeeklyRank(chat_id=chat_id, user_id=user_id, position=position,
                                week_points=week_points, week_start=week_start_str)
        self.db.add(entry)
        self.db.commit()

    def get_position_streak(self, chat_id: int, user_id: int, position: int, before_week_start_str: str) -> int:
        """Сколько НЕДЕЛЬ ПОДРЯД (включая только уже сохранённые, более
        ранние недели - текущая неделя сохраняется отдельно ДО вызова этого
        метода) человек держит именно эту позицию, без единого пропуска.
        Идём от недели, предшествующей before_week_start_str, назад - как
        только позиция на какой-то неделе не совпала (или недели не было
        вообще - человек выпал из топ-3) - серия обрывается."""
        rows = (self.db.query(PlusWeeklyRank.week_start, PlusWeeklyRank.position)
                .filter(PlusWeeklyRank.chat_id == chat_id, PlusWeeklyRank.user_id == user_id,
                        PlusWeeklyRank.week_start < before_week_start_str)
                .order_by(PlusWeeklyRank.week_start.desc()).all())

        streak = 0
        expected_week = (datetime.strptime(before_week_start_str, '%Y-%m-%d') - timedelta(days=7))
        for week_start_str, pos in rows:
            if week_start_str != expected_week.strftime('%Y-%m-%d'):
                break
            if pos != position:
                break
            streak += 1
            expected_week -= timedelta(days=7)
        return streak

    # ===== ЗАРПЛАТА АДМИНОВ ГРУППЫ (Е-баллы) =====

    def add_salaried_admin(self, chat_id: int, user_id: int, monthly_salary: int = 0) -> SalariedAdmin:
        existing = self.get_salaried_admin(chat_id, user_id)
        if existing:
            return existing
        entry = SalariedAdmin(chat_id=chat_id, user_id=user_id, monthly_salary=monthly_salary)
        self.db.add(entry)
        self.db.commit()
        self.db.refresh(entry)
        return entry

    def remove_salaried_admin(self, chat_id: int, user_id: int) -> bool:
        entry = self.get_salaried_admin(chat_id, user_id)
        if not entry:
            return False
        self.db.delete(entry)
        self.db.commit()
        return True

    def get_salaried_admin(self, chat_id: int, user_id: int) -> Optional[SalariedAdmin]:
        return (self.db.query(SalariedAdmin)
                .filter(SalariedAdmin.chat_id == chat_id, SalariedAdmin.user_id == user_id)
                .first())

    def _payroll_admin_ids(self) -> List[int]:
        """Источник списка зарплаты — действующие роли бота, не ручная таблица."""
        from config import config
        raw = self.get_setting('dynamic_admin_ids', '')
        dynamic = {int(value.strip()) for value in raw.split(',')
                   if value.strip().isdigit() and int(value.strip()) > 0}
        return sorted({int(uid) for uid in config.ADMIN_IDS if int(uid) > 0} | dynamic)

    def is_salaried_admin(self, chat_id: int, user_id: int) -> bool:
        return int(user_id) in self._payroll_admin_ids()

    def get_all_salaried_admins(self, chat_id: int) -> List[SalariedAdmin]:
        """Включает всех текущих админов, даже если оклад ещё не назначен (0)."""
        ids = self._payroll_admin_ids()
        if not ids:
            return []
        stored = {row.user_id: row for row in
                  self.db.query(SalariedAdmin).filter(
                      SalariedAdmin.chat_id == chat_id,
                      SalariedAdmin.user_id.in_(ids)).all()}
        return [stored.get(uid) or SalariedAdmin(
            chat_id=chat_id, user_id=uid, monthly_salary=0) for uid in ids]

    def set_salaried_admin_salary(self, chat_id: int, user_id: int, monthly_salary: int):
        """Настраивать оклад можно только текущему админу или суперадмину."""
        if int(user_id) not in self._payroll_admin_ids() or int(monthly_salary) < 0:
            return False
        entry = self.get_salaried_admin(chat_id, user_id)
        if entry is None:
            entry = SalariedAdmin(chat_id=chat_id, user_id=user_id,
                                 monthly_salary=monthly_salary)
            self.db.add(entry)
        else:
            entry.monthly_salary = monthly_salary
        self.db.commit()
        return True

    def mark_salary_paid(self, chat_id: int, user_id: int, paid_at: datetime):
        entry = self.get_salaried_admin(chat_id, user_id)
        if entry:
            entry.last_paid_at = paid_at
            self.db.commit()

    def get_admin_direct_send_total_today(self, chat_id: int, giver_id: int, day_start: datetime) -> int:
        """Сколько баллов зарплатный админ УЖЕ отправил сегодня через личную
        отправку (кнопка "📤 Отправить Е-баллы" в профиле) - для лимита
        50/сутки. Считается СУММОЙ отправленного, а не количеством операций -
        можно одним переводом на 50, можно пятью по 10."""
        total = self.db.query(func.coalesce(func.sum(PlusPoint.amount), 0)).filter(
            PlusPoint.chat_id == chat_id, PlusPoint.giver_id == giver_id,
            PlusPoint.reason == 'admin_direct_send', PlusPoint.amount > 0,
            PlusPoint.created_at >= day_start
        ).scalar()
        return int(total or 0)

    def get_active_days_by_user(self, chat_id: int, since_date_str: str) -> Dict[int, int]:
        """{user_id: сколько_дней_из_периода_писал} - одним запросом на всех
        сразу, чтобы не гонять по отдельному запросу на каждого в списке."""
        rows = self.db.query(ChatActivityDaily.user_id, ChatActivityDaily.date).filter(
            ChatActivityDaily.chat_id == chat_id, ChatActivityDaily.date >= since_date_str
        ).all()
        result: Dict[int, int] = {}
        for user_id, _date in rows:
            result[user_id] = result.get(user_id, 0) + 1
        return result

    def get_today_message_counts(self, chat_id: int, date_str: str) -> Dict[int, int]:
        """{user_id: сколько_сообщений_сегодня} одним запросом на всех сразу."""
        rows = self.db.query(ChatActivityDaily.user_id, ChatActivityDaily.message_count).filter(
            ChatActivityDaily.chat_id == chat_id, ChatActivityDaily.date == date_str
        ).all()
        return {user_id: count for user_id, count in rows}

    def cleanup_old_daily_activity(self, days: int = 30):
        """Чистит записи дневной активности старше N дней - иначе таблица
        растёт бесконечно (по записи на человека в день, каждый день)."""
        cutoff_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
        self.db.query(ChatActivityDaily).filter(ChatActivityDaily.date < cutoff_date).delete()
        self.db.commit()

    # ===== НАСТРОЙКИ =====


    # БАГ, который это чинит: раньше get_setting() открывал новый запрос к
    # базе НА КАЖДЫЙ вызов, а несколько функций (get_activity_module_enabled,
    # is_checkin_gate_enabled и другие) вызывают его на КАЖДОЕ сообщение в
    # группе через middleware - то есть даже обычная переписка людей друг
    # с другом ("Погоди", "Обана" и т.п.), не команды боту, каждый раз
    # тянула за собой несколько отдельных сетевых запросов к PostgreSQL
    # (~90 мс каждый). В реальных логах это давало больше 1 секунды на
    # ОБЫЧНОЕ сообщение в группе. Настройки меняются крайне редко (админ
    # переключает что-то раз в день-неделю, не каждую секунду) - поэтому
    # кэшируем на короткое время вместо запроса на каждый вызов.
    _settings_cache = {}  # key -> (raw_value_or_None, fetched_at)
    _SETTINGS_CACHE_TTL = 30  # секунд

    def consume_once_user_action(self, key: str, expected_value: str) -> bool:
        """Compare-and-consume a one-use approval/cancellation token in SQL.

        Never use the process-local Settings cache for authorization. Atomic
        UPDATE prevents a second worker from replaying a stale cancellation
        button after the player has re-registered.
        """
        if not (isinstance(key, str) and key.startswith("scm_cancel_nonce_")
                and isinstance(expected_value, str) and len(expected_value) <= 100):
            raise ValueError("Неверный одноразовый запрос")
        try:
            changed = (self.db.query(Settings)
                       .filter(Settings.key == key, Settings.value == expected_value)
                       .update({"value": ""}, synchronize_session=False))
            self.db.commit()
            Database._settings_cache.pop(key, None)
            return changed == 1
        except Exception:
            self.db.rollback()
            raise

    def get_setting(self, key: str, default: str = '') -> str:
        if key == "dynamic_admin_ids":
            # Authorization must not stack the general settings TTL on top
            # of the short role cache; payroll also reads the current roster.
            return self.db.query(Settings.value).filter_by(key=key).scalar() or default
        now = time.monotonic()
        cached = Database._settings_cache.get(key)
        if cached and now - cached[1] < Database._SETTINGS_CACHE_TTL:
            raw = cached[0]
        else:
            setting = self.db.query(Settings).filter(Settings.key == key).first()
            raw = setting.value if setting else None
            Database._settings_cache[key] = (raw, now)
        # Пустая строка в БД означает "сброшено на авто/дефолт" (так пишут функции
        # вида "сбросить порог") - в этом случае тоже отдаём default, а не пустоту,
        # иначе вызывающий код, ожидающий int(...), падает на пустой строке.
        return raw if raw else default


    def set_setting(self, key: str, value: str):
        try:
            # Configuration writes must wait for in-flight capacity decisions.
            if key in ("collection_open", "max_donat", "max_ruby",
                       "max_guest", "max_tickets"):
                self._lock_primary_collection_capacity()
            setting = self.db.query(Settings).filter(Settings.key == key).first()
            if setting:
                setting.value = value
            else:
                setting = Settings(key=key, value=value)
                self.db.add(setting)
            self.db.commit()
            # Обновляем кэш СРАЗУ - админ, переключивший настройку, не должен
            # ждать до 30 секунд, чтобы увидеть эффект.
            Database._settings_cache[key] = (value, time.monotonic())
            if key == "dynamic_admin_ids":
                from utils import invalidate_dynamic_admin_cache
                invalidate_dynamic_admin_cache()
            # Never emit raw settings (payment details, receipt links, tokens).
            logger.info("✅ Настройка обновлена: %s", key)
        except Exception as e:
            self.db.rollback()
            logger.error("❌ Ошибка установки настройки %s: %s", key, type(e).__name__)
            if key == "dynamic_admin_ids":
                raise

    def get_all_settings(self) -> Dict[str, str]:
        """Для полного экспорта - ВСЕ настройки бота разом (не только
        куратируемый список ключевых, как раньше в /📤 Экспорт SCM), чтобы
        при переустановке/переносе бота ничего не терялось."""
        return {s.key: s.value for s in self.db.query(Settings).all()}

    def import_settings(self, settings: Dict[str, str]):
        for key, value in settings.items():
            self.set_setting(key, value)


    # ===== СТАТИСТИКА =====


    def get_stat(self, key: str) -> int:
        stat = self.db.query(Statistic).filter(Statistic.key == key).first()
        return stat.value if stat else 0



    def increment_stat(self, key: str, amount: int = 1):
        try:
            stat = self.db.query(Statistic).filter(Statistic.key == key).first()
            if stat:
                stat.value += amount
            else:
                stat = Statistic(key=key, value=amount)
                self.db.add(stat)
            self.db.commit()
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка обновления статистики: {e}")


    def reset_stats(self):
        try:
            self.db.query(Statistic).delete()
            self.db.commit()
            logger.info("✅ Статистика сброшена")
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка сброса статистики: {e}")


    # ===== СОБЫТИЯ =====


    def add_party_event(self, event_data: Dict) -> PartyEvent:
        try:
            event = PartyEvent(**event_data)
            self.db.add(event)
            self.db.commit()
            self.db.refresh(event)
            return event
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка добавления события: {e}")
            raise


    def get_active_event(self) -> Optional[PartyEvent]:
        return self.db.query(PartyEvent).filter(
            PartyEvent.status == 'active'
        ).first()


    def get_completed_events(self) -> List[PartyEvent]:
        return self.db.query(PartyEvent).filter(
            PartyEvent.status == 'completed'
        ).order_by(PartyEvent.completed_at.desc()).all()


    # ===== ОТЧЕТЫ =====


    def save_report(self, event_id: int, report_data: str) -> PartyReport:
        try:
            report = PartyReport(
                event_id=event_id,
                report_data=report_data
            )
            self.db.add(report)
            self.db.commit()
            self.db.refresh(report)
            return report
        except Exception as e:
            self.db.rollback()
            logger.error(f"❌ Ошибка сохранения отчета: {e}")

            raise


    def get_latest_report(self) -> Optional[PartyReport]:
        return self.db.query(PartyReport).order_by(
            PartyReport.generated_at.desc()
        ).first()

    def create_collection_two_backup(self, label: str = "", *, _commit: bool = True):
        """Save slot 2, registrations and topup requests independently of slot 1."""
        from models import Backup, CollectionEntry, CollectionTopup
        slot = self.get_collection_slot(2)
        if slot is None:
            raise ValueError("Сбор №2 ещё не создан")
        entries = sorted(
            self.db.query(CollectionEntry).filter_by(collection_id=slot.id).all(),
            key=lambda entry: (entry.user_id, entry.id),
        )
        fields = (
            "user_id", "display_name", "username", "game_nickname", "game_tag",
            "role", "tickets", "ruby_amount", "total_price", "receipt_file_id",
            "receipt_status", "is_guest", "joined_at", "approved_at",
        )
        saved_entries = []
        for entry in entries:
            item = {}
            for name in fields:
                value = getattr(entry, name)
                item[name] = value.isoformat() if isinstance(value, datetime) else value
            saved_entries.append(item)
        # Keep v1 format and add an optional topups collection for backward
        # compatibility with snapshots made before this feature was introduced.
        topup_fields = (
            "user_id", "request_key", "role", "quantity", "unit_price",
            "total_price", "status", "receipt_file_id", "reviewed_by",
            "created_at", "reviewed_at",
        )
        topups = sorted(
            self.db.query(CollectionTopup).filter_by(collection_id=slot.id).all(),
            key=lambda topup: (topup.user_id, topup.id),
        )
        saved_topups = [
            {name: (getattr(topup, name).isoformat()
                    if isinstance(getattr(topup, name), datetime)
                    else getattr(topup, name)) for name in topup_fields}
            for topup in topups
        ]
        slot_fields = (
            "status", "mode", "chat_id", "topic_id", "announcement_message_id",
            "settings_json",
        )
        snapshot = {
            "format": "scm_collection_2_v1",
            "slot_number": 2,
            "slot": {name: getattr(slot, name) for name in slot_fields},
            "entries": saved_entries,
            "topups": saved_topups,
        }
        backup = Backup(
            label=f"Сбор №2 — {label}"[:255],
            data_json=json.dumps(snapshot, ensure_ascii=False),
        )
        self.db.add(backup)
        if _commit:
            self.db.commit()
            self.db.refresh(backup)
        else:
            self.db.flush()
        return backup

    def restore_collection_two_backup(self, backup_id: int) -> int:
        """Validate completely before replacing entries and topups for slot 2."""
        from models import CollectionEntry, CollectionTopup
        backup = self.get_backup(backup_id)
        if backup is None:
            raise ValueError("Резервная копия не найдена")
        try:
            snapshot = json.loads(backup.data_json)
        except (TypeError, ValueError) as exc:
            raise ValueError("Некорректный JSON резервной копии") from exc
        if (not isinstance(snapshot, dict) or
                snapshot.get("format") != "scm_collection_2_v1" or
                snapshot.get("slot_number") != 2):
            raise ValueError("Это не резервная копия второго сбора")
        data = snapshot.get("slot")
        entries = snapshot.get("entries")
        topups = snapshot.get("topups", [])
        slot_fields = (
            "status", "mode", "chat_id", "topic_id", "announcement_message_id",
            "settings_json",
        )
        entry_fields = (
            "user_id", "display_name", "username", "game_nickname", "game_tag",
            "role", "tickets", "ruby_amount", "total_price", "receipt_file_id",
            "receipt_status", "is_guest", "joined_at", "approved_at",
        )
        if (not isinstance(data, dict) or set(data) != set(slot_fields) or
                not isinstance(entries, list) or len(entries) > 100000 or
                not isinstance(topups, list) or len(topups) > 100000):
            raise ValueError("Резервная копия повреждена")
        if not isinstance(data["settings_json"], str):
            raise ValueError("Повреждены настройки сбора")
        try:
            settings = json.loads(data["settings_json"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Повреждены настройки сбора") from exc
        if not isinstance(settings, dict):
            raise ValueError("Повреждены настройки сбора")
        # Validate the complete payload *before* deleting the current entries.
        # SQLite does not enforce String column lengths, so verify those here.
        if (data["status"] not in ("draft", "open", "closed", "finished") or
                (data["mode"] is not None and
                 (not isinstance(data["mode"], str) or len(data["mode"]) > 30)) or
                any(value is not None and
                    (type(value) is not int or not -(1 << 63) < value < (1 << 63))
                    for value in (data["chat_id"], data["topic_id"],
                                  data["announcement_message_id"]))):
            raise ValueError("Повреждено состояние второго сбора")
        if data["status"] == "open" and (
                not data["chat_id"] or not data["topic_id"]):
            raise ValueError("Открытый сбор в резервной копии не привязан к топику")
        prepared = []
        seen = set()
        for item in entries:
            if not isinstance(item, dict) or set(item) != set(entry_fields):
                raise ValueError("Повреждена запись участника")
            uid = item["user_id"]
            if type(uid) is not int or not 0 < uid < (1 << 63) or uid in seen:
                raise ValueError("Некорректный или повторяющийся ID участника")
            seen.add(uid)
            if (item["role"] not in ("donat", "ruby", "guest", "pending") or
                    type(item["is_guest"]) is not bool or
                    any(type(item[field]) is not int or not 0 <= item[field] <= 1000000000
                        for field in ("tickets", "ruby_amount", "total_price")) or
                    any(not isinstance(item[field], str) or
                        len(item[field]) > limit
                        for field, limit in (
                            ("display_name", 255), ("username", 255),
                            ("game_nickname", 100), ("game_tag", 50),
                            ("receipt_status", 30))) or
                    (item["receipt_file_id"] is not None and
                     (not isinstance(item["receipt_file_id"], str) or
                      len(item["receipt_file_id"]) > 512))):
                raise ValueError("Повреждены поля участника в резервной копии")
            cleaned = dict(item)
            for field in ("joined_at", "approved_at"):
                if cleaned[field] is not None:
                    try:
                        cleaned[field] = datetime.fromisoformat(cleaned[field])
                    except (TypeError, ValueError) as exc:
                        raise ValueError("Повреждена дата регистрации") from exc
            prepared.append(cleaned)
        # Validate every new topup before any delete/replace. Legacy snapshots
        # have no topups key and restore with an empty collection-two topup list.
        topup_fields = (
            "user_id", "request_key", "role", "quantity", "unit_price",
            "total_price", "status", "receipt_file_id", "reviewed_by",
            "created_at", "reviewed_at",
        )
        prepared_topups = []
        topup_keys = set()
        for item in topups:
            if not isinstance(item, dict) or set(item) != set(topup_fields):
                raise ValueError("Повреждена запись докупки")
            uid = item["user_id"]
            key = item["request_key"]
            if (type(uid) is not int or not 0 < uid < (1 << 63) or
                    not isinstance(key, str) or not 8 <= len(key) <= 64 or
                    key in topup_keys or item["role"] not in ("donat", "ruby") or
                    item["status"] not in (
                        "awaiting_receipt", "pending_review", "approved",
                        "rejected", "expired") or
                    any(type(item[k]) is not int or item[k] < 0
                        for k in ("quantity", "unit_price", "total_price")) or
                    not 1 <= item["quantity"] <= 1000 or
                    not 0 <= item["unit_price"] <= 1000000 or
                    item["total_price"] != item["quantity"] * item["unit_price"] or
                    (item["role"] == "ruby" and item["total_price"] != 0) or
                    (item["receipt_file_id"] is not None and
                     (not isinstance(item["receipt_file_id"], str) or
                      not 1 <= len(item["receipt_file_id"]) <= 512)) or
                    (item["reviewed_by"] is not None and
                     (type(item["reviewed_by"]) is not int or item["reviewed_by"] <= 0))):
                raise ValueError("Повреждены поля докупки")
            topup_keys.add(key)
            cleaned_topup = dict(item)
            for field in ("created_at", "reviewed_at"):
                if cleaned_topup[field] is not None:
                    try:
                        cleaned_topup[field] = datetime.fromisoformat(cleaned_topup[field])
                    except (TypeError, ValueError) as exc:
                        raise ValueError("Повреждена дата докупки") from exc
                elif field == "created_at":
                    raise ValueError("Не задана дата докупки")
            prepared_topups.append(cleaned_topup)
        # Prevent restoring a historical snapshot while a participant is
        # registering or an administrator is reviewing a receipt. Lock the
        # collection row in the same order as normal mutations.
        try:
            from models import CollectionSlot
            if self.db.get_bind().dialect.name == "sqlite":
                from sqlalchemy import text
                self.db.execute(text("BEGIN IMMEDIATE"))
            slot = (self.db.query(CollectionSlot)
                    .filter_by(slot_number=2).with_for_update().first())
            if slot is None:
                raise ValueError("Сбор №2 не найден")
            # Restore both registries atomically. This changes only slot 2.
            self.db.query(CollectionTopup).filter_by(collection_id=slot.id).delete(
                synchronize_session="fetch"
            )
            self.db.query(CollectionEntry).filter_by(collection_id=slot.id).delete(
                synchronize_session="fetch"
            )
            for field in slot_fields:
                setattr(slot, field, data[field])
            for item in prepared:
                self.db.add(CollectionEntry(collection_id=slot.id, **item))
            for item in prepared_topups:
                self.db.add(CollectionTopup(collection_id=slot.id, **item))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return len(prepared)

    # ===== БЭКАПЫ =====

    def create_backup(self, label: str = "", *, _commit: bool = True) -> Backup:
        """Снимает текущее состояние ВСЕХ участников (роль, билеты, рубины,
        оплата, ник/тег) в JSON. Не трогает саму таблицу участников."""
        participants = sorted(self.get_all_participants(), key=lambda p: p.user_id)
        snapshot = [{
            'user_id': p.user_id,
            'name': p.name,
            'username': p.username,
            'role': p.role.value if p.role else None,
            'tickets': p.tickets,
            'ruby_amount': p.ruby_amount,
            'total_price': p.total_price,
            'paid': p.paid,
            'game_nickname': p.game_nickname,
            'game_tag': p.game_tag,
            'external_member': getattr(p, 'external_member', False),
            'receipt_status': p.receipt_status,
            'receipt_file_id': p.receipt_file_id,
            'pending_role': p.pending_role.value if p.pending_role else None,
            'pending_tickets': p.pending_tickets,
            'pending_ruby_amount': p.pending_ruby_amount,
            'pending_total_price': p.pending_total_price,
            'is_guest': p.is_guest,
            'guest_via_plus': p.guest_via_plus,
            'approved_at': p.approved_at.isoformat() if p.approved_at else None,
        } for p in participants]

        backup = Backup(label=label, data_json=json.dumps(snapshot))
        self.db.add(backup)
        if not _commit:
            self.db.flush()
            return backup
        self.db.commit()
        self.db.refresh(backup)
        logger.info(f"✅ Бэкап создан: {label} ({len(snapshot)} участников)")

        # Бэкап создаётся очень часто (при каждом подтверждении чека, закрытии
        # сбора и т.д.) - без очистки таблица растёт бесконечно. Чистим сразу
        # тут же, а не отдельным сторожевым циклом - каждый новый бэкап заодно
        # подчищает то, что уже устарело.
        self.cleanup_old_backups(days=3)

        return backup

    def cleanup_old_backups(self, days: int = 3) -> int:
        """Удаляет бэкапы старше N дней. Возвращает, сколько удалено."""
        import os
        if os.getenv("SCM_AUTO_DELETE_BACKUPS", "false").lower() != "true":
            return 0
        try:
            cutoff = datetime.now() - timedelta(days=days)
            # Collection №2 snapshots may be the only way to restore an older
            # completed round. Never prune them through the legacy cleanup.
            deleted = (self.db.query(Backup)
                       .filter(Backup.created_at < cutoff)
                       .filter(~Backup.label.like("Сбор №2%"))
                       .delete(synchronize_session=False))
            if deleted:
                self.db.commit()
                logger.info(f"🗑 Автоочистка бэкапов: удалено {deleted} старше {days} дн.")
            return deleted
        except Exception as e:
            self.db.rollback()
            logger.warning(f"Не удалось очистить старые бэкапы: {e}")
            return 0

    def get_backups(self, limit: int = 20) -> List[Backup]:
        return self.db.query(Backup).order_by(Backup.created_at.desc()).limit(limit).all()

    def get_backup(self, backup_id: int) -> Optional[Backup]:
        return self.db.query(Backup).filter(Backup.id == backup_id).first()

    def restore_backup(self, backup_id: int) -> list:
        """Восстанавливает участников из бэкапа: у существующих - перезаписывает
        поля, отсутствующих - создаёт заново. Возвращает список восстановленных
        (user_id, role, amount) - для последующего уведомления людей."""
        backup = self.get_backup(backup_id)
        if not backup:
            return []

        try:
            snapshot = json.loads(backup.data_json)
        except (ValueError, TypeError) as exc:
            raise ValueError("Повреждён JSON резервной копии первого сбора") from exc
        if not isinstance(snapshot, list):
            raise ValueError("Резервная копия относится к другому типу сбора")
        if len(snapshot) > 100000:
            raise ValueError("Слишком много участников в резервной копии")
        # Validate all entries before modifying a single participant.
        prepared = []
        seen = set()
        # A legacy first-round export includes virtual negative IDs for second
        # game profiles and negative admin-created no-Telegram participants.
        # Validate their ownership/shape instead of rejecting a valid backup.
        snapshot_ids = {
            item.get("user_id") for item in snapshot
            if isinstance(item, dict) and type(item.get("user_id")) is int
        }
        for item in snapshot:
            if not isinstance(item, dict):
                raise ValueError("Повреждена запись участника в резервной копии")
            uid = item.get("user_id")
            if type(uid) is not int or not 0 < abs(uid) < (1 << 63) or uid in seen:
                raise ValueError("Некорректный или повторяющийся ID участника")
            if uid < 0:
                is_admin_external = (
                    -1000000 < uid < 0
                    and item.get("external_member") is True
                    and item.get("name") == "Без регистрации"
                )
                is_secondary_profile = (
                    abs(uid) >= 1000000
                    and (abs(uid) in snapshot_ids
                         or self.get_participant(abs(uid)) is not None)
                )
                if not (is_admin_external or is_secondary_profile):
                    raise ValueError("Некорректный отрицательный ID игрового профиля")
            seen.add(uid)
            try:
                role = ParticipantRole(item.get("role") or ParticipantRole.PENDING.value)
            except (ValueError, TypeError) as exc:
                raise ValueError("Недопустимая роль в резервной копии") from exc
            for field in ("tickets", "ruby_amount", "total_price"):
                amount = item.get(field, 0)
                if type(amount) is not int or not 0 <= amount <= 1000000000:
                    raise ValueError("Некорректное количество или стоимость в резервной копии")
            if item.get("name") is not None and not isinstance(item["name"], str):
                raise ValueError("Повреждено имя участника в резервной копии")
            for field in ("pending_tickets", "pending_ruby_amount", "pending_total_price"):
                if field in item and (type(item[field]) is not int
                                      or not 0 <= item[field] <= 1000000000):
                    raise ValueError("Некорректная сумма заявки в резервной копии")
            raw_pending = item.get("pending_role")
            try:
                pending_role = ParticipantRole(raw_pending) if raw_pending else None
            except (ValueError, TypeError) as exc:
                raise ValueError("Недопустимая ожидающая роль в резервной копии") from exc
            if pending_role not in (None, ParticipantRole.DONAT, ParticipantRole.RUBY):
                raise ValueError("Недопустимая ожидающая роль в резервной копии")
            proof = item.get("receipt_file_id")
            if proof is not None and (not isinstance(proof, str) or len(proof) > 255):
                raise ValueError("Повреждён файл чека в резервной копии")
            raw_approved = item.get("approved_at")
            try:
                approved_at = (datetime.fromisoformat(raw_approved)
                               if raw_approved else None)
            except (ValueError, TypeError) as exc:
                raise ValueError("Повреждена дата одобрения в резервной копии") from exc
            for field in ("is_guest", "guest_via_plus"):
                if field in item and type(item[field]) is not bool:
                    raise ValueError("Некорректный гостевой статус в резервной копии")
            prepared.append((item, role, pending_role, approved_at))
        restored = []
        try:
            for item, role, pending_role, approved_at in prepared:
                participant = self.get_participant(item['user_id'])
                if participant:
                    participant.name = item.get('name') or participant.name
                    participant.username = item.get('username')
                    participant.role = role
                    participant.tickets = item.get('tickets', 0)
                    participant.ruby_amount = item.get('ruby_amount', 0)
                    participant.total_price = item.get('total_price', 0)
                    participant.paid = item.get('paid', False)
                    participant.game_nickname = item.get('game_nickname')
                    participant.game_tag = item.get('game_tag')
                    participant.external_member = item.get('external_member', False)
                    participant.receipt_status = item.get('receipt_status', 'none')
                else:
                    participant = Participant(
                        user_id=item['user_id'],
                        name=item.get('name') or 'Без имени',
                        username=item.get('username'),
                        role=role,
                        tickets=item.get('tickets', 0),
                        ruby_amount=item.get('ruby_amount', 0),
                        total_price=item.get('total_price', 0),
                        paid=item.get('paid', False),
                        game_nickname=item.get('game_nickname'),
                        game_tag=item.get('game_tag'),
                        external_member=item.get('external_member', False),
                        receipt_status=item.get('receipt_status', 'none'),
                    )
                    self.db.add(participant)

                # Legacy snapshots contain no proof metadata. A pending status
                # without a receipt file must never turn into a held seat.
                proof = item.get('receipt_file_id')
                participant.receipt_file_id = proof if proof and proof.strip() else None
                if participant.receipt_status == 'pending' and not participant.receipt_file_id:
                    participant.receipt_status = 'none'
                participant.pending_role = pending_role
                participant.pending_tickets = item.get('pending_tickets', 0)
                participant.pending_ruby_amount = item.get('pending_ruby_amount', 0)
                participant.pending_total_price = item.get('pending_total_price', 0)
                if 'approved_at' in item:
                    participant.approved_at = approved_at
                if 'is_guest' in item:
                    participant.is_guest = item['is_guest']
                if 'guest_via_plus' in item:
                    participant.guest_via_plus = item['guest_via_plus']

                amount = item.get('tickets', 0) if role == ParticipantRole.DONAT else (
                    item.get('ruby_amount', 0) if role == ParticipantRole.RUBY else 0
                )
                restored.append((item['user_id'], role, amount))

            self.db.query(Settings).filter(
                Settings.key.like("primary_receipt_token:%") |
                Settings.key.like("primary_payment_started:%")
            ).delete(synchronize_session=False)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        logger.info(f"✅ Восстановлено из бэкапа #{backup_id}: {len(restored)} участников")
        return restored

    # ===== СБОР ПОЛЬЗОВАТЕЛЯ (за алмазы, ведёт сам создатель, не админ) =====

    def get_active_user_collection(self) -> Optional[UserCollection]:
        """Единственный сбор пользователя, который сейчас 'жив' (voting/voted/active) -
        системно может существовать только один такой одновременно."""
        return (self.db.query(UserCollection)
                .filter(UserCollection.status.in_(['voting', 'voted', 'active']))
                .order_by(UserCollection.created_at.desc()).first())

    def get_last_user_collection(self) -> Optional[UserCollection]:
        """Самый последний созданный сбор пользователя (любой статус) - для лимита
        '1 раз в 3 часа на всех сразу'."""
        return self.db.query(UserCollection).order_by(UserCollection.created_at.desc()).first()

    def create_user_collection(self, creator_id: int, creator_name: str, creator_username: str,
                                vote_options: List[str], vote_duration_minutes: int,
                                max_participants: int) -> UserCollection:
        uc = UserCollection(
            creator_id=creator_id, creator_name=creator_name, creator_username=creator_username,
            status='voting', max_participants=max_participants,
            vote_options=','.join(vote_options),
            vote_duration_minutes=vote_duration_minutes,
            vote_ends_at=datetime.now() + timedelta(minutes=vote_duration_minutes),
        )
        self.db.add(uc)
        self.db.commit()
        self.db.refresh(uc)
        logger.info(f"✅ Создан сбор пользователя: {creator_name} (лимит {max_participants} чел., голосование {vote_duration_minutes} мин.)")
        return uc

    def get_user_collection(self, collection_id: int) -> Optional[UserCollection]:
        return self.db.query(UserCollection).filter(UserCollection.id == collection_id).first()

    def set_user_collection_vote_message(self, collection_id: int, chat_id: int, message_id: int):
        uc = self.get_user_collection(collection_id)
        if uc:
            uc.vote_chat_id = chat_id
            uc.vote_message_id = message_id
            self.db.commit()

    def get_expired_user_collection_votes(self) -> List[UserCollection]:
        """Голосования, у которых время истекло - сторожевой цикл подводит итог."""
        return (self.db.query(UserCollection)
                .filter(UserCollection.status == 'voting', UserCollection.vote_ends_at <= datetime.now())
                .all())

    def cast_user_collection_vote(self, collection_id: int, user_id: int, name: str, time_option: str) -> tuple:
        """Строго один голос на человека - изменить нельзя, повторное нажатие отклоняется."""
        existing = self.db.query(UserCollectionVote).filter(
            UserCollectionVote.collection_id == collection_id, UserCollectionVote.user_id == user_id
        ).first()
        if existing:
            return False, f"Вы уже проголосовали за {existing.time_option} - изменить нельзя"
        vote = UserCollectionVote(collection_id=collection_id, user_id=user_id, name=name, time_option=time_option)
        self.db.add(vote)
        self.db.commit()
        return True, "Голос учтён"

    def get_user_collection_votes(self, collection_id: int) -> List[UserCollectionVote]:
        """Все голоса по порядку - для списка 'кто за что проголосовал' под кнопками."""
        return (self.db.query(UserCollectionVote)
                .filter(UserCollectionVote.collection_id == collection_id)
                .order_by(UserCollectionVote.voted_at).all())

    def get_user_collection_vote_results(self, collection_id: int) -> Dict[str, int]:
        votes = self.db.query(UserCollectionVote).filter(UserCollectionVote.collection_id == collection_id).all()
        results: Dict[str, int] = {}
        for v in votes:
            results[v.time_option] = results.get(v.time_option, 0) + 1
        return results

    def close_user_collection_vote(self, collection_id: int, winner_time: Optional[str]):
        uc = self.get_user_collection(collection_id)
        if uc:
            uc.status = 'voted'
            uc.winner_time = winner_time
            self.db.commit()

    def activate_user_collection(self, collection_id: int, chat_id: int = None, message_id: int = None):
        """Создатель нажал 'Запустить сбор' по итогам голосования - открываем приём алмазов."""
        uc = self.get_user_collection(collection_id)
        if uc:
            uc.status = 'active'
            uc.started_at = datetime.now()
            if chat_id:
                uc.announce_chat_id = chat_id
            if message_id:
                uc.announce_message_id = message_id
            self.db.commit()

    def finish_user_collection(self, collection_id: int):
        """Создатель нажал 'Завершить сбор' - игра запускается, финальный список готов."""
        uc = self.get_user_collection(collection_id)
        if uc:
            uc.status = 'finished'
            uc.finished_at = datetime.now()
            self.db.commit()

    def close_user_collection(self, collection_id: int):
        """Создатель нажал 'Закрыть сбор' - полная отмена, всё аннулируется."""
        uc = self.get_user_collection(collection_id)
        if uc:
            uc.status = 'closed'
            uc.finished_at = datetime.now()
            self.db.commit()

    def add_user_collection_participant(self, collection_id: int, user_id: int, name: str,
                                         username: Optional[str], game_nickname: Optional[str],
                                         game_tag: Optional[str], ruby_amount: int,
                                         receipt_file_id: Optional[str] = None) -> UserCollectionParticipant:
        p = UserCollectionParticipant(
            collection_id=collection_id, user_id=user_id, name=name, username=username,
            game_nickname=game_nickname, game_tag=game_tag, ruby_amount=ruby_amount,
            receipt_status='pending', receipt_file_id=receipt_file_id,
        )
        self.db.add(p)
        self.db.commit()
        self.db.refresh(p)
        return p

    def get_user_collection_participant(self, participant_id: int) -> Optional[UserCollectionParticipant]:
        return self.db.query(UserCollectionParticipant).filter(UserCollectionParticipant.id == participant_id).first()

    def get_user_collection_participant_by_user(self, collection_id: int, user_id: int) -> Optional[UserCollectionParticipant]:
        return (self.db.query(UserCollectionParticipant)
                .filter(UserCollectionParticipant.collection_id == collection_id,
                        UserCollectionParticipant.user_id == user_id).first())

    def get_user_collection_participants(self, collection_id: int, approved_only: bool = False) -> List[UserCollectionParticipant]:
        q = self.db.query(UserCollectionParticipant).filter(UserCollectionParticipant.collection_id == collection_id)
        if approved_only:
            q = q.filter(UserCollectionParticipant.receipt_status == 'approved')
        return q.order_by(UserCollectionParticipant.joined_at).all()

    def count_user_collection_claimed_slots(self, collection_id: int) -> int:
        """Занятые места - approved + pending (чек ещё не проверен, но место уже
        "бронирует" - иначе лимит легко обойти, если несколько человек шлют чеки
        одновременно, пока собиратель их не разобрал)."""
        return self.db.query(UserCollectionParticipant).filter(
            UserCollectionParticipant.collection_id == collection_id,
            UserCollectionParticipant.receipt_status.in_(['approved', 'pending'])
        ).count()

    def set_user_collection_participant_status(self, participant_id: int, status: str) -> Optional[UserCollectionParticipant]:
        p = self.get_user_collection_participant(participant_id)
        if p:
            p.receipt_status = status
            self.db.commit()
        return p

    def clear_user_collection_participants(self, collection_id: int):
        self.db.query(UserCollectionParticipant).filter(UserCollectionParticipant.collection_id == collection_id).delete()
        self.db.commit()

    def create_user_collection_backup(self, collection_id: int, label: str) -> Backup:
        """Бэкап именно этого сбора пользователя (не общей SCM Party) - отдельная
        подпись в общем списке бэкапов, чтобы не путать с админскими."""
        participants = self.get_user_collection_participants(collection_id)
        snapshot = [{
            'user_id': p.user_id, 'name': p.name, 'username': p.username,
            'game_nickname': p.game_nickname, 'game_tag': p.game_tag,
            'ruby_amount': p.ruby_amount, 'receipt_status': p.receipt_status,
        } for p in participants]
        backup = Backup(label=f"👤 Сбор пользователя: {label}", data_json=json.dumps(snapshot))
        self.db.add(backup)
        self.db.commit()
        self.db.refresh(backup)
        logger.info(f"✅ Бэкап сбора пользователя: {label} ({len(snapshot)} участников)")
        self.cleanup_old_backups(days=3)
        return backup

    # ===== РОЗЫГРЫШ =====

    def get_active_giveaway(self) -> Optional[Giveaway]:
        return self.db.query(Giveaway).filter(Giveaway.is_active == True).order_by(Giveaway.created_at.desc()).first()

    def get_giveaway(self, giveaway_id: int) -> Optional[Giveaway]:
        return self.db.query(Giveaway).filter(Giveaway.id == giveaway_id).first()

    def create_giveaway(self, **kwargs) -> Giveaway:
        """Черновик розыгрыша: старый активный не трогаем до успешной публикации."""
        g = Giveaway(is_active=False, **kwargs)
        self.db.add(g)
        self.db.commit()
        self.db.refresh(g)
        return g

    def activate_published_giveaway(self, giveaway_id: int, media_message_id: int,
                                   list_message_id: int) -> Giveaway:
        """Атомарно активируем опубликованный розыгрыш и закрываем предыдущий."""
        g = self.get_giveaway(giveaway_id)
        if not g or g.is_active:
            raise ValueError("Черновик розыгрыша не найден либо уже активен")
        if not media_message_id or not list_message_id:
            raise ValueError("Не все сообщения розыгрыша опубликованы")
        self.db.query(Giveaway).filter(
            Giveaway.is_active == True, Giveaway.id != giveaway_id
        ).update({'is_active': False}, synchronize_session=False)
        g.media_message_id = media_message_id
        g.list_message_id = list_message_id
        g.is_active = True
        self.db.commit()
        self.db.refresh(g)
        return g

    def delete_giveaway_draft(self, giveaway_id: int) -> bool:
        """Удалить не опубликованный черновик, не затрагивая действующие розыгрыши."""
        g = self.get_giveaway(giveaway_id)
        if not g or g.is_active or g.media_message_id or g.list_message_id:
            return False
        self.db.delete(g)
        self.db.commit()
        return True

    def update_giveaway(self, giveaway_id: int, data: Dict) -> Optional[Giveaway]:
        g = self.get_giveaway(giveaway_id)
        if g:
            for key, value in data.items():
                setattr(g, key, value)
            self.db.commit()
            self.db.refresh(g)
        return g

    def get_giveaway_participants(self, giveaway_id: int, status: str = 'paid') -> List[GiveawayParticipant]:
        q = self.db.query(GiveawayParticipant).filter(GiveawayParticipant.giveaway_id == giveaway_id)
        if status:
            q = q.filter(GiveawayParticipant.status == status)
        return q.order_by(GiveawayParticipant.created_at).all()

    def get_giveaway_ticket_totals(self, giveaway_id: int):
        """Paid ticket totals by account, without loading payment records."""
        from sqlalchemy import case, func
        tickets = func.coalesce(GiveawayParticipant.tickets, 0)
        return dict(self.db.query(GiveawayParticipant.user_id,
                                  func.sum(case((tickets > 0, tickets), else_=0)))
                    .filter(GiveawayParticipant.giveaway_id == giveaway_id,
                            GiveawayParticipant.status == 'paid')
                    .group_by(GiveawayParticipant.user_id).all())

    def get_giveaway_participant(self, participant_id: int) -> Optional[GiveawayParticipant]:
        return self.db.query(GiveawayParticipant).filter(GiveawayParticipant.id == participant_id).first()

    def get_giveaway_participant_by_user(self, giveaway_id: int, user_id: int) -> Optional[GiveawayParticipant]:
        return self.db.query(GiveawayParticipant).filter(
            GiveawayParticipant.giveaway_id == giveaway_id,
            GiveawayParticipant.user_id == user_id
        ).first()

    def create_giveaway_participant(self, **kwargs) -> GiveawayParticipant:
        p = GiveawayParticipant(**kwargs)
        self.db.add(p)
        self.db.commit()
        self.db.refresh(p)
        return p

    def update_giveaway_participant(self, participant_id: int, data: Dict) -> Optional[GiveawayParticipant]:
        p = self.get_giveaway_participant(participant_id)
        if p:
            for key, value in data.items():
                setattr(p, key, value)
            self.db.commit()
            self.db.refresh(p)
        return p

    def delete_giveaway_participant(self, participant_id: int) -> bool:
        p = self.get_giveaway_participant(participant_id)
        if not p:
            return False
        self.db.delete(p)
        self.db.commit()
        return True




