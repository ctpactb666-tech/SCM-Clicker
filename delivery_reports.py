"""Actionable private delivery reports for the administrator who sent a message."""
import json
import logging
import re
import secrets
from datetime import datetime, timezone
from bulk_delivery import failure_reason
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.exceptions import TelegramBadRequest
from database import Database
from db_offload import run_background_db
from models import Participant, NicknameRegistry

logger = logging.getLogger(__name__)
PAGE_SIZE = 5
REASONS = {
    "blocked": "Пользователь заблокировал бота. Попросите его разблокировать SCM Bot и нажать «Старт».",
    "missing": "Личный чат недоступен. Попросите пользователя открыть SCM Bot и нажать «Старт». Если он уже запускал бота — проверьте Telegram ID.",
    "deactivated": "Telegram сообщил, что аккаунт деактивирован. Уточните актуальный аккаунт у участника.",
}


def record_delivery_failure(failures, chat_id, error):
    if failures is None or type(chat_id) is not int or chat_id <= 0:
        return
    reason = failure_reason(chat_id, error)
    if reason:
        failures[chat_id] = reason


def _save_report(admin_id, failures):
    token = secrets.token_hex(6)
    with Database() as db:
        ids = list(failures)
        people = {p.user_id: p for p in db.db.query(Participant).filter(Participant.user_id.in_(ids)).all()}
        registry = {p.user_id: p for p in db.db.query(NicknameRegistry).filter(NicknameRegistry.user_id.in_(ids)).all()}
        items = []
        for uid, reason in failures.items():
            person = people.get(uid) or registry.get(uid)
            items.append({"user_id": uid, "reason": reason,
                          "name": str(getattr(person, "name", None) or
                                      getattr(person, "game_nickname", None) or "Пользователь")[:80],
                          "username": getattr(person, "username", None)})
        report = {"token": token, "items": items, "created_at": datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")}
        db.set_setting(f"delivery_report_{admin_id}", json.dumps(report, ensure_ascii=False))
    return report


def load_report(admin_id, token):
    with Database() as db:
        raw = db.get_setting(f"delivery_report_{admin_id}", "")
    try:
        report = json.loads(raw)
        return report if report.get("token") == token else None
    except (ValueError, TypeError, AttributeError):
        return None


def render_report(admin_id, report, page=0):
    items = report["items"]
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    lines = ["⚠️ <b>НЕ УДАЛОСЬ ДОСТАВИТЬ СООБЩЕНИЯ</b>",
             f"Пользователей: {len(items)} · Страница {page + 1}/{pages}", ""]
    cached = sum(str(item.get("reason", "")).startswith("cached_") for item in items)
    if report.get("created_at"):
        lines.extend([f"Отчёт: {escape(str(report['created_at']))}", f"Ошибки при отправке: {len(items)-cached} · Пропущено по предыдущим ошибкам: {cached}", ""])
    buttons = []
    for item in items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
        uid, name = item["user_id"], str(item["name"])
        username = str(item.get("username") or "").lstrip("@")
        url = (f"https://t.me/{username}" if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", username)
               else f"tg://user?id={uid}")
        reason = str(item.get("reason", ""))
        previous = reason.startswith("cached_")
        detail = REASONS.get(reason.removeprefix("cached_"), "Причина недоставки неизвестна.")
        if previous:
            detail = "Пропущено: предыдущая ошибка (до 6 часов). Сейчас не проверялось. " + detail
        elif not report.get("created_at"):
            detail = "Сохранённая причина недоставки: " + detail
        lines.extend([f"👤 <b>{escape(name)}</b>", f"🆔 <code>{uid}</code>", detail, ""])
        buttons.append([InlineKeyboardButton(text=f"👤 Открыть профиль · {name[:30]}", url=url)])
    lines.append("Откройте профиль и напишите человеку лично. Доступность личной переписки зависит от настроек Telegram пользователя.")
    nav = []
    for label, target in (("◀️ Назад", page - 1), ("Далее ▶️", page + 1)):
        if 0 <= target < pages:
            nav.append(InlineKeyboardButton(
                text=label, callback_data=f"delivery_report:{admin_id}:{report['token']}:{target}"))
    if nav:
        buttons.append(nav)
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


def is_profile_button_error(error):
    return isinstance(error, TelegramBadRequest) and any(
        code in str(error).lower() for code in (
            "button_user_invalid", "button_user_privacy_restricted",
            "button_url_invalid", "user_id_invalid",
        )
    )


def without_profile_buttons(keyboard):
    """Preserve pagination even if Telegram rejects one profile link."""
    rows = [[button for button in row if not button.url]
            for row in keyboard.inline_keyboard]
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if row])


async def send_delivery_failure_report(bot, admin_id, failures):
    """Never publish user IDs to the public group or fail a completed broadcast."""
    if not failures:
        return
    try:
        report = await run_background_db(_save_report, admin_id, failures)
        text, keyboard = render_report(admin_id, report)
        try:
            await bot.send_message(admin_id, text, parse_mode="HTML", reply_markup=keyboard)
        except TelegramBadRequest as error:
            if not is_profile_button_error(error):
                raise
            logger.info("DELIVERY_REPORT_PROFILE_FALLBACK")
            # Retry once with only pagination. Names, IDs and reasons remain.
            await bot.send_message(admin_id, text, parse_mode="HTML",
                                   reply_markup=without_profile_buttons(keyboard))
    except Exception:
        logger.exception("Не удалось доставить администратору отчёт о недоставке")
