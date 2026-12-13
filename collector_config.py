"""Round-scoped SCM PARTY game collector: one wizard step, persistent result.

The collector is a GAME nickname/tag, not necessarily a registered Telegram user.
This module never modifies participants, their payment state or member rosters.
"""
from __future__ import annotations

import json
import re


def validate_collector(nick, tag):
    if not isinstance(nick, str) or not isinstance(tag, str):
        raise ValueError("Введите игровой ник и тег собирателя")
    nick, tag = nick.strip(), tag.strip()
    if not (2 <= len(nick) <= 64 and 1 <= len(tag) <= 64):
        raise ValueError("Ник должен быть 2–64 символа, тег — 1–64 символа")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in nick + tag):
        raise ValueError("Ник и тег должны быть в одной строке")
    if any(ch in "<>\u200b" for ch in nick + tag):
        raise ValueError("Уберите служебные символы из ника и тега")
    return nick, tag


def parse_collector_step(raw):
    """One message: 'ИгровойНик | ИгровойТег'; also accepts two lines."""
    if not isinstance(raw, str):
        raise ValueError("Введите ник и тег одним сообщением: Ник | Тег")
    normalized = raw.strip()
    if "|" in normalized:
        pieces = normalized.split("|")
    else:
        pieces = normalized.splitlines()
    if len(pieces) != 2:
        raise ValueError("Введите оба поля в одном сообщении: ИгровойНик | ИгровойТег")
    return validate_collector(pieces[0], pieces[1])


def wizard_collector(data):
    return validate_collector(data.get("collector_nick"), data.get("collector_tag"))


def configured_collector(db, slot):
    """Current collector for the selected collection, never a cross-slot fallback.

    Returns stable identity for the existing invitation path. A reserved
    negative sentinel is NOT a Telegram member and cannot clash with ordinary
    unregistered profile IDs (-1, -2, ...).
    """
    if slot == 1:
        nick = db.get_setting("collection_1_collector_nick", "")
        tag = db.get_setting("collection_1_collector_tag", "")
    elif slot == 2:
        reader = getattr(db, "get_collection_slot", None)
        if not callable(reader):
            return None
        record = reader(2)
        if record is None or getattr(record, "status", None) != "open":
            return None
        try:
            settings = json.loads(record.settings_json or "{}")
        except (ValueError, TypeError):
            return None
        if not isinstance(settings, dict):
            return None
        nick = settings.get("collector_nick")
        tag = settings.get("collector_tag")
    else:
        raise ValueError("Неизвестный номер сбора")
    try:
        nick, tag = validate_collector(nick, tag)
    except ValueError:
        return None
    return {
        "user_id": -(1 << 62) - slot,
        "name": nick,
        "username": None,
        "nick": nick,
        "tag": tag,
    }


def collector_round_token(db, slot):
    """Stable launch identity; does not change when a 30-min announcement rolls."""
    if slot == 1:
        value = db.get_setting("collection_1_collector_round_token", "")
        return value if isinstance(value, str) else ""
    if slot == 2:
        reader = getattr(db, "get_collection_slot", None)
        if not callable(reader):
            return ""
        current = reader(2)
        if not current:
            return ""
        try:
            values = json.loads(current.settings_json or "{}")
        except (ValueError, TypeError):
            return ""
        value = values.get("collector_round_token") if isinstance(values, dict) else ""
        return str(value) if isinstance(value, (str, int)) else ""
    raise ValueError("Неизвестный номер сбора")


def collector_plain_lines(data):
    """For plain-text published rosters; no Telegram Markdown escaping needed."""
    return ["👑 Собиратель: " + data["nick"], "🏷 Игровой тег: " + data["tag"]]


def replace_round_collector(db, slot: int, nick: str, tag: str, *, expected_token: str, android_actor=None):
    """Change ONLY the selected open round's game collector.

    Keep the existing round token, participant/receipt state, invitations and
    all other settings unchanged. A stale admin confirmation must not edit a
    newly created round. The replacement is all-or-nothing.
    """
    from models import Settings, CollectionSlot
    from sqlalchemy import text
    import time

    if slot not in (1, 2):
        raise ValueError("Выберите сбор №1 или №2")
    nick, tag = validate_collector(nick, tag)
    if not isinstance(expected_token, str) or not expected_token.strip():
        raise ValueError("Не найден номер текущего сбора. Откройте выбор заново.")

    session = db.db
    try:
        if session.get_bind().dialect.name == "sqlite":
            session.execute(text("BEGIN IMMEDIATE"))
        # Recheck privileges in the same transaction as the mutation, even if
        # the Android session passed authorization just before this operation.
        if android_actor is not None:
            db._android_check_receipt_admin(android_actor)

        if slot == 1:
            # Query directly instead of the settings cache; serialize against
            # transitions of this round and recheck the same token.
            state = (session.query(Settings).filter_by(key="collection_open")
                     .with_for_update().first())
            if state is None or state.value != "1":
                raise ValueError("Сбор №1 уже закрыт. Собиратель не изменён.")
            rows = {row.key: row for row in session.query(Settings).filter(
                Settings.key.in_((
                    "collection_1_collector_round_token",
                    "collection_1_game_invite_published_token",
                    "collection_1_collector_nick",
                    "collection_1_collector_tag",
                ))
            ).all()}
            current_token = (rows.get("collection_1_collector_round_token").value
                             if rows.get("collection_1_collector_round_token") else "")
            if current_token != expected_token:
                raise ValueError("Сбор №1 изменился. Выберите сбор заново.")
            posted = rows.get("collection_1_game_invite_published_token")
            if posted and posted.value == current_token:
                raise ValueError("Приглашения сбора №1 уже опубликованы. Замена собирателя заблокирована.")
            for key, value in (
                ("collection_1_collector_nick", nick),
                ("collection_1_collector_tag", tag),
            ):
                row = rows.get(key)
                if row is None:
                    session.add(Settings(key=key, value=value))
                else:
                    row.value = value
            if android_actor is not None:
                db._android_collection_audit(android_actor, "collector", slot, 0, {"changed": True})
            session.commit()
            # Clear stale read-through cache on successful commit only.
            db.__class__._settings_cache.pop("collection_1_collector_nick", None)
            db.__class__._settings_cache.pop("collection_1_collector_tag", None)
        else:
            record = (session.query(CollectionSlot).filter_by(slot_number=2)
                      .with_for_update().first())
            if record is None or record.status != "open":
                raise ValueError("Сбор №2 уже закрыт. Собиратель не изменён.")
            try:
                values = json.loads(record.settings_json or "{}")
            except (TypeError, ValueError) as exc:
                raise ValueError("Настройки сбора №2 повреждены.") from exc
            if not isinstance(values, dict):
                raise ValueError("Настройки сбора №2 повреждены.")
            if str(values.get("collector_round_token") or "") != expected_token:
                raise ValueError("Сбор №2 изменился. Выберите сбор заново.")
            if values.get("game_invitation"):
                raise ValueError("Приглашения сбора №2 уже опубликованы. Замена собирателя заблокирована.")
            values["collector_nick"] = nick
            values["collector_tag"] = tag
            record.settings_json = json.dumps(values, ensure_ascii=False)
            if android_actor is not None:
                db._android_collection_audit(android_actor, "collector", slot, 0, {"changed": True})
            session.commit()
        return {"slot": slot, "nick": nick, "tag": tag, "round_token": expected_token}
    except Exception:
        session.rollback()
        raise
