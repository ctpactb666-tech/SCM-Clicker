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
