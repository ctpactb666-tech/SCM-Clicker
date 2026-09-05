"""Alice (Yandex Dialogs) voice interface for SCM Party.

Reuses the existing SCM Party database, roles and capacity checks.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict

from aiohttp import web

from database import Database
from models import ParticipantRole

log = logging.getLogger("scm.alice")


def _text(data: Dict[str, Any]) -> str:
    return str(data.get("request", {}).get("command") or "").strip()


def _state(data: Dict[str, Any]) -> Dict[str, Any]:
    return dict(data.get("state", {}).get("session") or {})


def _reply(text: str, state: Dict[str, Any] | None = None, end: bool = False) -> web.Response:
    body: Dict[str, Any] = {
        "response": {
            "text": text[:5000],
            "tts": text[:5000],
            "end_session": end,
        },
        "version": "1.0",
    }
    if state is not None:
        body["session_state"] = state
    return web.json_response(body)


def _normalize(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower().replace("ё", "е")).strip()


def _extract_number(s: str) -> int | None:
    m = re.search(r"\b(\d{1,5})\b", s)
    return int(m.group(1)) if m else None


def _extract_tag(s: str) -> str | None:
    m = re.search(r"(?:тег|тэг)\s*([a-z0-9]{2,20})", s, re.I)
    if m:
        return m.group(1)
    m = re.fullmatch(r"[a-z0-9]{2,20}", s.strip(), re.I)
    return m.group(0) if m else None


def _role_from_text(s: str) -> str | None:
    n = _normalize(s)
    if "донат" in n:
        return "donat"
    if "спонсор" in n or "рубин" in n:
        return "ruby"
    if "гост" in n:
        return "guest"
    return None


def _status() -> str:
    with Database() as db:
        open_ = db.get_setting("collection_open", "0") == "1"
        date_text = db.get_setting("party_date", "Сегодня")
        donat = len(db.get_participants_by_role(ParticipantRole.DONAT))
        ruby = len(db.get_participants_by_role(ParticipantRole.RUBY))
        guest = len(db.get_participants_by_role(ParticipantRole.GUEST))
        from handlers import get_max_donat, get_max_ruby, get_max_guest, get_min_tickets_effective, get_min_ruby_effective
        max_donat = get_max_donat()
        max_ruby = get_max_ruby()
        max_guest = get_max_guest()
        min_tickets = get_min_tickets_effective()
        min_ruby = get_min_ruby_effective()

    if not open_:
        return "Сейчас запись на SCM Party закрыта. Следите за следующим сбором."

    parts = [
        f"Да, запись на SCM Party открыта. {date_text}.",
        f"Донатеры: свободно {max(0, max_donat - donat)} мест, от {min_tickets} билетов.",
        f"Спонсоры: свободно {max(0, max_ruby - ruby)} мест, от {min_ruby} рубинов.",
    ]
    if max_guest > 0:
        parts.append(f"Гости: занято {guest} из {max_guest}; гостевые места распределяются по правилам сбора.")
    parts.append("Кем вы хотите быть?")
    return " ".join(parts)


async def alice_webhook(request: web.Request) -> web.Response:
    try:
        data = await request.json()
        command = _text(data)
        normalized = _normalize(command)
        state = _state(data)
        new_session = bool(data.get("session", {}).get("new", False))

        if new_session or not command:
            return _reply(
                "Привет! Я помогу с записью на SCM Party. Спросите: есть ли сегодня запись на пати?",
                {},
            )

        if normalized in {"помощь", "что ты умеешь", "что умеешь"}:
            return _reply("Я могу проверить запись на SCM Party и принять заявку. Например: есть ли сегодня места на пати?", state)

        if any(x in normalized for x in ("есть сегодня", "есть запись", "есть места", "кто записан", "пати сегодня", "на пати")) and not state.get("role"):
            return _reply(_status(), state)

        role = state.get("role") or _role_from_text(command)
        if not role:
            return _reply("Есть три варианта: донатер, спонсор или гость. Кем хотите быть?", state)

        if not state.get("role"):
            state["role"] = role
            if role == "guest":
                return _reply("Хорошо. Для гостя я могу подать заявку кандидата. Назовите ваш игровой тег.", state)
            if role == "donat":
                return _reply("Хорошо. Сколько билетов хотите взять?", state)
            return _reply("Хорошо. Сколько рубинов хотите внести?", state)

        if role in {"donat", "ruby"} and "amount" not in state:
            amount = _extract_number(command)
            if amount is None:
                return _reply("Назовите количество.", state)
            state["amount"] = amount
            return _reply("Назовите ваш игровой тег.", state)

        if "tag" not in state:
            tag = _extract_tag(command)
            if not tag:
                return _reply("Не распознал игровой тег. Скажите, например: тег 6d8t9.", state)
            state["tag"] = tag
            label = {"donat": "донатер", "ruby": "спонсор", "guest": "гость"}[role]
            amount = state.get("amount")
            amount_text = f", {amount} {'билетов' if role == 'donat' else 'рубинов'}" if amount else ""
            return _reply(f"Проверяю профиль с тегом {tag}. Вы выбрали роль {label}{amount_text}. Сказать да для подтверждения?", state)

        if normalized in {"да", "подтверждаю", "подтвердить", "верно", "давай", "согласен", "согласна"}:
            tag = state["tag"]
            amount = int(state.get("amount", 0))
            with Database() as db:
                participant = db.get_participant_by_tag(tag)
                if not participant:
                    return _reply("Профиль с таким игровым тегом не найден. Сначала зарегистрируйтесь в SCM Party боте и укажите ник и тег, затем повторите запись через Алису.", {}, True)

                if participant.role != ParticipantRole.PENDING:
                    return _reply("Этот профиль уже участвует в текущем сборе и роль повторно выбрать нельзя.", {}, True)

                target_role = ParticipantRole.DONAT if role == "donat" else ParticipantRole.RUBY if role == "ruby" else ParticipantRole.GUEST
                ok, reason = db.can_assign_role(participant.user_id, target_role)
                if role == "guest":
                    if not ok and "гост" in reason.lower():
                        return _reply(f"Не удалось подать заявку: {reason}.", {}, True)
                    db.update_participant(participant.user_id, {"is_guest": True})
                    return _reply("Заявка кандидата в гости принята. Если администратор выберет вас, вы получите место на пати.", {}, True)

                if not ok:
                    return _reply(reason + ". Выберите другую роль или попробуйте позже.", {}, True)

                if role == "donat":
                    db.update_participant(participant.user_id, {
                        "pending_role": ParticipantRole.DONAT,
                        "pending_tickets": amount,
                        "pending_ruby_amount": 0,
                        "pending_total_price": 0,
                    })
                    return _reply("Заявка донатера создана. Оплату и подтверждение чека нужно завершить в SCM Party боте. Готово.", {}, True)

                db.update_participant(participant.user_id, {
                    "pending_role": ParticipantRole.RUBY,
                    "pending_tickets": 0,
                    "pending_ruby_amount": amount,
                    "pending_total_price": 0,
                })
                return _reply("Заявка спонсора создана. Оплату и подтверждение нужно завершить в SCM Party боте. Готово.", {}, True)

        return _reply("Скажите да, чтобы подтвердить запись, или начните заново и скажите другую роль.", state)
    except Exception:
        log.exception("Ошибка Alice webhook")
        return _reply("Не удалось обработать запрос. Попробуйте ещё раз позже.", {}, True)
