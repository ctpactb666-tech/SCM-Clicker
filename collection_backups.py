"""Independent, recoverable snapshots for SCM Party collection slots.

Slot #1 remains on the legacy Participant storage and uses its existing backup
format. Slot #2 uses a versioned envelope containing only its own records.
Snapshots are stored in the Party database, NOT as disaster-recovery DB dumps.
"""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from config import config
from models import Backup, CollectionEntry, CollectionSlot


SLOT_PREFIXES = {1: "🟢 Сбор №1", 2: "🔵 Сбор №2"}
SNAPSHOT_KIND = "scm_collection_slot"
SNAPSHOT_VERSION = 1
ENTRY_FIELDS = (
    "user_id", "display_name", "username", "game_nickname", "game_tag",
    "role", "tickets", "ruby_amount", "total_price", "receipt_file_id",
    "receipt_status", "is_guest", "joined_at", "approved_at",
)
RESTORED_SETTINGS = (
    "ticket_price", "ruby_price", "max_donat", "max_ruby", "max_guest",
    "start_time",
)


def _local_now():
    return datetime.now(ZoneInfo(config.BOT_TIMEZONE))


def _serialize_entry(entry):
    result = {key: getattr(entry, key) for key in ENTRY_FIELDS}
    for key in ("joined_at", "approved_at"):
        if result[key] is not None:
            result[key] = result[key].isoformat()
    return result


def _label(slot, hhmm, reason, now):
    # The local date is embedded, even though Backup.created_at is server-local.
    return (
        f"{SLOT_PREFIXES[slot]} — {hhmm or 'время не задано'}"
        f" · {now:%d.%m.%Y} · {reason}"
    )[:255]


def create_collection_backup(
    db, slot_number, reason="Вручную", *, time_override=None,
    status_override=None, settings_override=None, commit=True,
):
    """Take an isolated snapshot, optionally within an existing transaction.

    commit=False is used for opening/closing collection 2 so that the status
    change and its snapshot succeed or roll back together.
    """
    if slot_number not in (1, 2):
        raise ValueError("Допустимы только сборы №1 и №2")
    now = _local_now()
    if slot_number == 1:
        if not commit:
            raise ValueError("Для первого сбора требуется отдельная транзакция")
        hhmm = time_override or db.get_setting("party_time", "")
        # Backwards compatible legacy payload and existing restoration routine.
        return db.create_backup(_label(1, hhmm, reason, now))

    slot = db.get_collection_slot(2)
    if slot is None:
        raise ValueError("Сбор №2 пока не настроен")
    raw_settings = settings_override if settings_override is not None else slot.settings_json
    try:
        settings = json.loads(raw_settings or "{}")
    except (TypeError, ValueError) as exc:
        raise ValueError("Не удалось создать бэкап: повреждены настройки сбора №2") from exc
    if not isinstance(settings, dict):
        raise ValueError("Не удалось создать бэкап: настройки сбора №2 не являются объектом")
    hhmm = time_override or settings.get("start_time")
    if not isinstance(hhmm, str):
        hhmm = ""
    rows = (db.db.query(CollectionEntry)
            .filter(CollectionEntry.collection_id == slot.id)
            .order_by(CollectionEntry.id).all())
    payload = {
        "kind": SNAPSHOT_KIND,
        "version": SNAPSHOT_VERSION,
        "slot": 2,
        "saved_at": now.isoformat(),
        "timezone": config.BOT_TIMEZONE,
        "scheduled_time": hhmm,
        "status": status_override or slot.status,
        "settings": {key: settings[key] for key in RESTORED_SETTINGS if key in settings},
        "entries": [_serialize_entry(row) for row in rows],
    }
    snapshot = Backup(
        label=_label(2, hhmm, reason, now),
        data_json=json.dumps(payload, ensure_ascii=False),
    )
    db.db.add(snapshot)
    if commit:
        db.db.commit()
        db.db.refresh(snapshot)
        db.cleanup_old_backups(days=3)
    return snapshot


def collection_backup_payload(backup):
    """Parse a collection #2 backup without mistaking an old backup list for one."""
    try:
        payload = json.loads(backup.data_json)
    except (TypeError, ValueError) as exc:
        raise ValueError("Повреждён JSON резервной копии") from exc
    if isinstance(payload, list):
        return None
    if not isinstance(payload, dict) or (
        payload.get("kind") != SNAPSHOT_KIND
        or payload.get("version") != SNAPSHOT_VERSION
        or payload.get("slot") != 2
    ):
        raise ValueError("Неизвестный формат резервной копии")
    return payload


def restore_collection_backup(db, backup_id):
    """Atomically restore ONLY slot #2 entries and collection-local state.

    Never updates legacy participants, ratings, user balances, topic bindings,
    archives, or any Clicker records. Calling code creates a pre-restore
    snapshot to provide a user-visible rollback path.
    """
    backup = db.get_backup(backup_id)
    if backup is None:
        raise ValueError("Бэкап не найден")
    payload = collection_backup_payload(backup)
    if payload is None:
        raise ValueError("Это бэкап первого сбора или старого формата")
    records = payload.get("entries")
    status = payload.get("status")
    settings = payload.get("settings")
    if (not isinstance(records, list) or len(records) > 10000
            or status not in ("closed", "draft", "open", "finished")
            or not isinstance(settings, dict)):
        raise ValueError("Содержимое бэкапа №2 повреждено")

    # Validate everything before deleting a single current record.
    prepared = []
    seen = set()
    for item in records:
        if not isinstance(item, dict) or not all(key in item for key in ENTRY_FIELDS):
            raise ValueError("Некорректная запись участника в бэкапе №2")
        uid = item["user_id"]
        if type(uid) is not int or uid <= 0 or uid in seen:
            raise ValueError("В бэкапе №2 повторяется или повреждён ID участника")
        seen.add(uid)
        if item["role"] not in ("pending", "donat", "ruby", "guest"):
            raise ValueError("В бэкапе №2 некорректная роль")
        if item["receipt_status"] not in (
            "pending", "approved", "rejected", "not_required", "not_submitted"
        ):
            raise ValueError("В бэкапе №2 некорректный статус чека")
        if any(type(item[key]) is not int or item[key] < 0
               for key in ("tickets", "ruby_amount", "total_price")):
            raise ValueError("В бэкапе №2 некорректные суммы")
        if type(item["is_guest"]) is not bool:
            raise ValueError("В бэкапе №2 некорректный признак гостя")
        restored = {key: item[key] for key in ENTRY_FIELDS}
        for key in ("joined_at", "approved_at"):
            try:
                restored[key] = (datetime.fromisoformat(restored[key])
                                 if restored[key] is not None else None)
            except (TypeError, ValueError) as exc:
                raise ValueError("В бэкапе №2 некорректная дата") from exc
        prepared.append(restored)

    try:
        slot = (db.db.query(CollectionSlot)
                .filter(CollectionSlot.slot_number == 2).with_for_update().first())
        if slot is None:
            raise ValueError("Сбор №2 не настроен, восстановление отменено")
        current_settings = json.loads(slot.settings_json or "{}")
        if not isinstance(current_settings, dict):
            raise ValueError("Повреждены текущие настройки второго сбора")
        for key in RESTORED_SETTINGS:
            if key in settings:
                current_settings[key] = settings[key]
            else:
                current_settings.pop(key, None)
        # Keep current auto-open controls and last_auto_open_date; do not
        # re-trigger an automatic start by importing historical scheduler data.
        db.db.query(CollectionEntry).filter(
            CollectionEntry.collection_id == slot.id
        ).delete(synchronize_session=False)
        for item in prepared:
            db.db.add(CollectionEntry(collection_id=slot.id, **item))
        slot.status = status
        slot.settings_json = json.dumps(current_settings, ensure_ascii=False)
        db.db.commit()
        return len(prepared)
    except Exception:
        db.db.rollback()
        raise
