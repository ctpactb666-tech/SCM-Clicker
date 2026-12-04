"""Public SCM Party recruitment board for the shared announcements topic.

The board uses live collection capacity, replaces its own previous message,
and survives restarts through the existing Settings table.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import time

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database import Database
from db_offload import run_background_db
from models import ParticipantRole

logger = logging.getLogger(__name__)

# User-specified main discussion topic (not a message URL as a topic identifier).
ANNOUNCEMENT_CHAT_ID = -1003786224111
ANNOUNCEMENT_TOPIC_ID = 327246
# Legacy message links are deliberately not used for joining:
# tap should open SCMParty bot's role selection, not a group topic.
DAY_START_PAYLOAD = "scmjoin1"
EVENING_START_PAYLOAD = "scmjoin2"
STATE_SETTING = "scm_registration_announcement_state"
REPOST_SECONDS = 30 * 60
POLL_SECONDS = 60
_update_lock = asyncio.Lock()


def _remaining(limit, occupied):
    return max(0, int(limit or 0) - max(0, int(occupied or 0)))


def _day_capacity(db):
    """Primary collection: use the same pending-reservation accounting as its board."""
    first_time = db._primary_live_setting("party_time", "")
    if db._primary_live_setting("collection_open", "0") != "1":
        # Closed sections are hidden. Do not query four
        # capacity settings or any old participants on each 60-second tick.
        return dict(open=False, time=first_time, dealer_limit=0,
                    sponsor_limit=0, guest_limit=0, ticket_limit=0,
                    dealer_free=0, sponsor_free=0, guest_free=0, ticket_free=0)
    limits = db._primary_capacity_limits()
    people = db._primary_capacity_rows()
    dealers = [p for p in people if p.role == ParticipantRole.DONAT]
    sponsors = [p for p in people if p.role == ParticipantRole.RUBY]
    guests = [p for p in people if p.role == ParticipantRole.GUEST]
    dealer_pending = [
        p for p in people if p.role == ParticipantRole.PENDING
        and p.pending_role == ParticipantRole.DONAT and p.receipt_status == "pending"
        and isinstance(p.receipt_file_id, str) and bool(p.receipt_file_id.strip())
    ]
    sponsor_pending = [
        p for p in people if p.role == ParticipantRole.PENDING
        and p.pending_role == ParticipantRole.RUBY and p.receipt_status == "pending"
        and isinstance(p.receipt_file_id, str) and bool(p.receipt_file_id.strip())
    ]
    used_tickets = (sum(max(0, int(p.tickets or 0)) for p in dealers)
                    + sum(max(0, int(p.pending_tickets or 0)) for p in dealer_pending))
    return dict(
        open=True, time=first_time, dealer_limit=limits["donat"],
        sponsor_limit=limits["ruby"], guest_limit=limits["guest"],
        ticket_limit=limits["tickets"],
        guest_mode=db._primary_guest_mode(),
        guest_cost=db._primary_guest_e_cost() if db._primary_guest_mode() in ("e", "legacy") else 0,
        dealer_confirmed=len(dealers), dealer_pending=len(dealer_pending),
        sponsor_confirmed=len(sponsors), sponsor_pending=len(sponsor_pending),
        guest_confirmed=len(guests), guest_pending=0,
        dealer_free=_remaining(limits["donat"], len(dealers) + len(dealer_pending)),
        sponsor_free=_remaining(limits["ruby"], len(sponsors) + len(sponsor_pending)),
        guest_free=_remaining(limits["guest"], len(guests)),
        ticket_free=_remaining(limits["tickets"], used_tickets),
    )


def _evening_capacity(db):
    # An inactive second round needs no entry/top-up/limit scans. The
    # announcement omits the closed round entirely.
    slot = db.get_collection_slot(2)
    if slot is None or slot.status != "open":
        start_time = None
        if slot is not None:
            try:
                value = json.loads(slot.settings_json or "{}").get("start_time")
                if isinstance(value, str) and re.fullmatch(
                        r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
                    start_time = value
            except (TypeError, ValueError, AttributeError):
                pass
        return dict(open=False, time=start_time, dealer_limit=0,
                    sponsor_limit=0, guest_limit=0, ticket_limit=0,
                    dealer_free=0, sponsor_free=0, guest_free=0, ticket_free=0)
    try:
        guest_settings = json.loads(slot.settings_json or "{}")
    except (TypeError, ValueError):
        guest_settings = {}
    if not isinstance(guest_settings, dict):
        guest_settings = {}
    snapshot = db.get_collection_two_capacity()
    start_time = db.get_collection_two_time()
    dealers = snapshot["donat"]
    sponsors = snapshot["ruby"]
    guests = snapshot["guest"]
    tickets = snapshot["tickets"]
    return dict(
        open=snapshot.get("status") == "open",
        dealer_limit=dealers["limit"], sponsor_limit=sponsors["limit"],
        guest_limit=guests["limit"], ticket_limit=tickets["limit"],
        dealer_confirmed=dealers["confirmed"], dealer_pending=dealers["unconfirmed"],
        sponsor_confirmed=sponsors["confirmed"], sponsor_pending=sponsors["unconfirmed"],
        guest_confirmed=guests["confirmed"], guest_pending=0,
        dealer_free=dealers["free"], sponsor_free=sponsors["free"],
        guest_free=guests["free"], ticket_free=tickets["free"],
        time=start_time,
        guest_mode=guest_settings.get("guest_admission_mode", "legacy"),
        guest_cost=db.get_collection_two_e_guest_availability()["cost"],
    )


def available_roles(state):
    """No dealer invitation when the ticket quota itself is exhausted."""
    if not state["open"]:
        return []
    roles = []
    if state["dealer_limit"] > 0 and state["dealer_free"] > 0 and state["ticket_free"] > 0:
        roles.append("dealer")
    if state["sponsor_limit"] > 0 and state["sponsor_free"] > 0:
        roles.append("sponsor")
    if state["guest_limit"] > 0 and state["guest_free"] > 0:
        roles.append("guest")
    return roles


def _place_word(count):
    number = int(count)
    if number % 10 == 1 and number % 100 != 11:
        return "место"
    if 2 <= number % 10 <= 4 and not 12 <= number % 100 <= 14:
        return "места"
    return "мест"


def collection_bot_deep_link(username: str, slot: int) -> str:
    """Validated Telegram /start link to the requested collection, not its chat."""
    value = str(username or "").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", value):
        raise ValueError("Не получен корректный username SCMParty-бота")
    if slot not in (1, 2):
        raise ValueError("Неизвестный сбор")
    payload = DAY_START_PAYLOAD if slot == 1 else EVENING_START_PAYLOAD
    return f"https://t.me/{value}?start={payload}"


async def _resolve_bot_username(bot):
    """Bot.main already caches getMe in BOT_USERNAME; validate before using."""
    cached = os.environ.get("BOT_USERNAME", "").strip().lstrip("@")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", cached):
        return cached
    me = await bot.get_me()
    value = str(getattr(me, "username", "") or "").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", value):
        raise ValueError("SCM бот не имеет публичного username для диплинка")
    return value


def _round_section(state, *, day):
    name = "☀️ <b>ДНЕВНОЙ СБОР №1</b>" if day else "🌙 <b>ВЕЧЕРНИЙ СБОР №2</b>"
    time_label = state.get("time")
    if time_label:
        name += f" — {time_label}"
    lines = [name]
    roles = available_roles(state)
    if not state["open"]:
        lines.append("🔒 Набор закрыт.")
        return "\n".join(lines)
    if not roles:
        lines.append("🔴 Набор завершён — свободных мест нет.")
        return "\n".join(lines)
    lines.append("🟢 Идёт набор участников!")
    if state["dealer_limit"] > 0:
        if "dealer" in roles:
            lines.append(f"🎟 Дилеры: свободно {state['dealer_free']} {_place_word(state['dealer_free'])}")
            lines.append(f"🎫 Билеты: осталось {state['ticket_free']}")
        else:
            lines.append("🎟 Дилеры: мест нет")
            if state["ticket_free"] <= 0:
                lines.append("🎫 Билеты закончились")
    if state["sponsor_limit"] > 0:
        lines.append(
            f"💎 Спонсоры: свободно {state['sponsor_free']} {_place_word(state['sponsor_free'])}"
            if "sponsor" in roles else "💎 Спонсоры: мест нет"
        )
    if state["guest_limit"] > 0:
        mode = state.get("guest_mode", "legacy")
        guest_label = "🎲 Гости — рандомайзер" if mode == "random" else (
            "🎖 Гости за ебалы" if mode == "e" else "🎲 Гости"
        )
        lines.append(
            f"{guest_label}: свободно {state['guest_free']} {_place_word(state['guest_free'])}"
            if "guest" in roles else f"{guest_label}: мест нет"
        )
        if mode == "e":
            cost = f"{int(state.get('guest_cost', 0)):,}".replace(",", " ")
            lines.append(f"🪙 Стоимость входа: {cost} ебалов")
    return "\n".join(lines)


def recruitment_inline_keyboard(day, evening, *, bot_username: str):
    """Two full-row Telegram buttons, shown only for rounds accepting players."""
    rows = []
    if available_roles(day):
        rows.append([InlineKeyboardButton(
            text="☀️ Перейти к сбору №1",
            url=collection_bot_deep_link(bot_username, 1),
        )])
    if available_roles(evening):
        rows.append([InlineKeyboardButton(
            text="🌙 Перейти к сбору №2",
            url=collection_bot_deep_link(bot_username, 2),
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def format_recruitment_announcement(day, evening, *, bot_username: str):
    active = bool(available_roles(day) or available_roles(evening))
    intro = ("🔥 <b>ИДЁТ НАБОР УЧАСТНИКОВ!</b> 🔥" if active
             else "🔒 <b>НАБОР УЧАСТНИКОВ ЗАВЕРШЁН</b>")
    sections = [
        "🎉 <b>SCM PARTY</b> 🎉",
        intro,
    ]
    for state, is_day in ((day, True), (evening, False)):
        if state["open"]:
            sections.extend(["━━━━━━━━━━━━━━━━━━━━━━",
                             _round_section(state, day=is_day)])
    sections.append(
        "⚡ Не упустите свой шанс — выбирайте доступный сбор и записывайтесь!"
        if active else
        "Спасибо всем участникам! Следите за следующими сборами."
    )
    sections.append(
        "🔎 <b>ПРОВЕРЬТЕ СВОЮ ЗАПИСЬ</b>\n"
        "Напишите в этом чате <code>/party</code> или <code>/пати</code>.\n"
        "Бот покажет ваш сбор №1/№2, роль и статус подтверждения.\n"
        "Команда и ответ бота удаляются через 5 секунд."
    )
    return "\n\n".join(sections), active


def _parse_state(raw):
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def _save_state(state):
    raw = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
    with Database() as db:
        db.set_setting(STATE_SETTING, raw)
        if db.get_setting(STATE_SETTING, "") != raw:
            raise RuntimeError("Не удалось сохранить указатель анонса SCM Party")


async def _remove_previous(bot, state):
    """Persist unsuccessful deletions and retry on subsequent watchdog ticks."""
    pending = state.get("to_delete", [])
    if not isinstance(pending, list):
        pending = []
    keep = []
    for message_id in pending:
        if type(message_id) is not int or message_id <= 0:
            continue
        if message_id == state.get("message_id"):
            continue
        try:
            await asyncio.wait_for(
                bot.delete_message(ANNOUNCEMENT_CHAT_ID, message_id), timeout=12,
            )
        except Exception as exc:
            if ("message to delete not found" not in str(exc).lower()
                    and "message can't be deleted" not in str(exc).lower()):
                logger.warning("Не удалось удалить старый анонс SCM %s: %s", message_id, exc)
                keep.append(message_id)
            elif "message can't be deleted" in str(exc).lower():
                logger.warning("Telegram запрещает удаление анонса SCM %s", message_id)
    if keep != pending:
        state["to_delete"] = keep
        await run_background_db(_save_state, state)


def _load_recruitment_snapshot():
    """Read both round capacities and the published ID in one DB session."""
    with Database() as db:
        return (
            _day_capacity(db),
            _evening_capacity(db),
            _parse_state(db.get_setting(STATE_SETTING, "")),
        )


async def publish_recruitment_announcement(bot, *, now=None):
    """Refresh changed content immediately and unchanged content every 30 minutes."""
    async with _update_lock:
        day, evening, previous = await run_background_db(_load_recruitment_snapshot)
        now = time.time() if now is None else float(now)
        known = (previous.get("chat_id") == ANNOUNCEMENT_CHAT_ID
                 and previous.get("topic_id") == ANNOUNCEMENT_TOPIC_ID)
        if not known:
            previous = {}
        if previous.get("to_delete"):
            await _remove_previous(bot, previous)
        previous_id = previous.get("message_id")
        if type(previous_id) is not int or previous_id <= 0:
            previous_id = None

        # An OPEN collection is the sole condition for recurring publicity.
        # Being full does not close a collection; when BOTH are closed, even
        # a final "recruitment ended" post would be unwanted spam.
        any_collection_open = bool(day["open"] or evening["open"])
        if not any_collection_open:
            pending = [n for n in previous.get("to_delete", [])
                       if type(n) is int and n > 0]
            if previous_id and previous_id not in pending:
                pending.append(previous_id)
            if not pending:
                return False
            # Clear the currently published ID FIRST, then attempt deletion.
            # Failed deletes are retried on subsequent ticks, without posting
            # any more messages or requiring Telegram getMe when closed.
            cleared = {
                "chat_id": ANNOUNCEMENT_CHAT_ID,
                "topic_id": ANNOUNCEMENT_TOPIC_ID,
                "message_id": None,
                "sent_at": 0,
                "digest": "",
                "active": False,
                "to_delete": pending,
            }
            await run_background_db(_save_state, cleared)
            await _remove_previous(bot, cleared)
            logger.info("Оба SCM сбора закрыты: анонс из основного чата снимается")
            return True

        bot_username = await _resolve_bot_username(bot)
        content, active = format_recruitment_announcement(
            day, evening, bot_username=bot_username,
        )
        keyboard = recruitment_inline_keyboard(day, evening, bot_username=bot_username)
        # The keyboard is part of the public board: a changed bot link or
        # available round must refresh the post even if text stays identical.
        keyboard_signature = keyboard.model_dump_json(exclude_none=True) if keyboard else ""
        digest = hashlib.sha256(
            f"{content}\n{keyboard_signature}".encode("utf-8")
        ).hexdigest()
        elapsed = now - float(previous.get("sent_at") or 0)
        changed = digest != previous.get("digest")
        if previous_id and not changed and elapsed < REPOST_SECONDS:
            return False
        sent = await asyncio.wait_for(
            bot.send_message(
                ANNOUNCEMENT_CHAT_ID, content,
                message_thread_id=ANNOUNCEMENT_TOPIC_ID,
                parse_mode="HTML", disable_web_page_preview=True,
                reply_markup=keyboard,
            ), timeout=15,
        )
        next_state = {
            "chat_id": ANNOUNCEMENT_CHAT_ID,
            "topic_id": ANNOUNCEMENT_TOPIC_ID,
            "message_id": sent.message_id,
            "sent_at": now,
            "digest": digest,
            "active": active,
            "to_delete": [
                message_id for message_id in
                (previous.get("to_delete", []) + ([previous_id] if previous_id else []))
                if type(message_id) is int and message_id > 0
                and message_id != sent.message_id
            ],
        }
        await run_background_db(_save_state, next_state)
        await _remove_previous(bot, next_state)
        logger.info("Обновлён анонс SCM в основном топике: %s; приём открыт=%s",
                    sent.message_id, active)
        return True


async def recruitment_announcement_watchdog(bot, interval_seconds=POLL_SECONDS):
    """Runs in the SCM bot process on Bothost; survives redeploy/restart."""
    if interval_seconds <= 0:
        raise ValueError("Интервал обновления должен быть положительным")
    while True:
        try:
            await publish_recruitment_announcement(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Не удалось обновить общий анонс SCM Party")
        await asyncio.sleep(interval_seconds)
