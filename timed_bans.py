"""Persistent countdown for admin-issued ID ... /delete in SCM Telegram chats.

Blocking applies to SCM Bot access (BotUserBlock), not Telegram group membership.
"""
import asyncio
import logging
import math
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.types import FSInputFile, Message
from sqlalchemy import text

from database import Database
from models import BotUserBlock, TimedBotUserBan, Settings
from utils import is_admin, is_super_admin

logger = logging.getLogger(__name__)
timed_ban_router = Router(name="scm_timed_user_bans")

# An ID must start the message; /delete must be the final token.
COMMAND_RE = re.compile(r"^\s*id\s*(\d{6,18})\b\s+([\s\S]{1,1200}?)\s*/delete\s*$", re.I)
MINUTES_RE = re.compile(r"\bчерез\s+(\d{1,4})\s+минут(?:у|ы)?\b", re.I)
CANCEL_RE = re.compile(r"^/cancel_delete(?:@\w+)?\s+(\d{6,18})\s*$", re.I)


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_timed_ban(value: str):
    match = COMMAND_RE.fullmatch(value or "")
    if not match:
        return None
    user_id = int(match.group(1))
    warning = match.group(2).strip()
    duration = MINUTES_RE.search(warning)
    if user_id <= 0 or not duration:
        raise ValueError("Укажите ID и срок: id1658607103 через 10 минут ... /delete")
    minutes = int(duration.group(1))
    if minutes < 1 or minutes > 1440:
        raise ValueError("Допустимый срок блокировки — от 1 до 1440 минут.")
    if len(warning) > 1000:
        raise ValueError("Предупреждение слишком длинное (максимум 1000 символов).")
    return user_id, minutes, warning


def _write_lock(db):
    # SQLite does not implement SELECT FOR UPDATE. Lock writers before the read.
    if db.db.get_bind().dialect.name == "sqlite":
        db.db.execute(text("BEGIN IMMEDIATE"))


def _is_protected_admin(db, user_id):
    """Read the real admin list, bypassing the dynamic permissions cache."""
    from config import config
    if user_id in config.ADMIN_IDS:
        return True
    row = db.db.query(Settings.value).filter(Settings.key == "dynamic_admin_ids").first()
    return bool(row and str(user_id) in {x.strip() for x in (row[0] or "").split(",")})


def start_timed_ban(*, user_id, admin_id, chat_id, thread_id, warning, minutes, now=None):
    if not is_admin(admin_id):
        raise ValueError("Только администратор SCM может запустить блокировку.")
    if user_id == admin_id or is_admin(user_id):
        raise ValueError("Нельзя назначить блокировку администратору SCM.")
    if not (1 <= minutes <= 1440):
        raise ValueError("Некорректный срок.")
    now = now or utcnow()
    with Database() as db:
        try:
            _write_lock(db)
            if _is_protected_admin(db, user_id):
                raise ValueError("Нельзя назначить блокировку администратору SCM.")
            if db.is_user_blocked(user_id):
                raise ValueError("Этот пользователь уже заблокирован в SCM Bot.")
            job = db.db.query(TimedBotUserBan).filter_by(user_id=user_id).with_for_update().first()
            if job is not None and job.state == "active":
                raise ValueError("Для этого пользователя уже идёт отсчёт. /cancel_delete ID — отмена.")
            if job is None:
                job = TimedBotUserBan(user_id=user_id)
                db.db.add(job)
            job.admin_id = admin_id
            job.chat_id = chat_id
            job.thread_id = thread_id
            job.warning = warning
            job.deadline_utc = now + timedelta(minutes=minutes)
            job.state = "active"
            job.last_remaining = -1
            job.last_attempt_at = None
            job.message_id = None
            job.started_at = now
            job.finished_at = None
            db.db.commit()
        except Exception:
            db.db.rollback()
            raise


def cancel_timed_ban(*, user_id, admin_id):
    if not is_admin(admin_id):
        raise ValueError("Доступ запрещён.")
    with Database() as db:
        try:
            _write_lock(db)
            job = db.db.query(TimedBotUserBan).filter_by(user_id=user_id).with_for_update().first()
            if job is None or job.state != "active":
                raise ValueError("Активный таймер для этого ID не найден.")
            job.state = "cancelled"
            job.finished_at = utcnow()
            old_id, chat_id = job.message_id, job.chat_id
            db.db.commit()
            return chat_id, old_id
        except Exception:
            db.db.rollback()
            raise


def claim_timed_ban_step(user_id: int, now=None):
    """One database transaction claims the next minute or executes final bot block."""
    now = now or utcnow()
    with Database() as db:
        try:
            _write_lock(db)
            job = db.db.query(TimedBotUserBan).filter_by(user_id=user_id).with_for_update().first()
            if job is None or job.state not in ("active", "announcing"):
                return None
            if job.state == "announcing":
                # The bot block has committed; retry a failed final notice.
                if (job.last_attempt_at is not None and
                        now - job.last_attempt_at < timedelta(seconds=20)):
                    return None
                remaining = 0
            else:
                seconds = (job.deadline_utc - now).total_seconds()
                remaining = max(0, math.ceil(seconds / 60))
                if remaining == job.last_remaining:
                    return None
            info = {
                "user_id": job.user_id,
                "admin_id": job.admin_id,
                "chat_id": job.chat_id,
                "thread_id": job.thread_id,
                "warning": job.warning,
                "minutes": remaining,
                "previous_message_id": job.message_id,
                "started_at": job.started_at,
            }
            if remaining == 0:
                # Block atomically. A failed media publication remains retryable.
                if _is_protected_admin(db, user_id):
                    job.state = "cancelled"
                    job.finished_at = now
                    info["cancelled_admin"] = True
                else:
                    block = db.db.query(BotUserBlock).filter_by(user_id=user_id).first()
                    if block is None:
                        db.db.add(BotUserBlock(user_id=user_id, admin_id=job.admin_id))
                    job.state = "announcing"
                    job.finished_at = now
                    job.last_attempt_at = now
            job.last_remaining = remaining
            db.db.commit()
            return info
        except Exception:
            db.db.rollback()
            raise


def store_countdown_message(user_id: int, started_at, minutes: int, message_id: int):
    with Database() as db:
        try:
            _write_lock(db)
            job = db.db.query(TimedBotUserBan).filter_by(user_id=user_id).with_for_update().first()
            if (job is not None and job.started_at == started_at
                    and job.last_remaining == minutes):
                job.message_id = message_id
                if minutes == 0 and job.state == "announcing":
                    job.state = "done"
                db.db.commit()
        except Exception:
            db.db.rollback()
            raise


def get_active_timers():
    with Database() as db:
        return [row[0] for row in db.db.query(TimedBotUserBan.user_id)
                .filter(TimedBotUserBan.state.in_(("active", "announcing"))).all()]


def _notice(info):
    if info["minutes"] == 0:
        return (f"⛔ ВРЕМЯ ВЫШЛО\n🆔 ID: {info['user_id']}\n"
                "🚫 Доступ к SCM Bot заблокирован.")
    return (f"⚠️ ПРЕДУПРЕЖДЕНИЕ SCM\n🆔 ID: {info['user_id']}\n"
            f"📝 {info['warning']}\n\n"
            f"⏳ До блокировки: {info['minutes']} мин.")


async def _send_final_media(bot: Bot, info):
    caption = _notice(info)
    # Optional pre-uploaded Telegram media ID; otherwise a local MP4 or GIF.
    with Database() as db:
        saved = db.db.query(Settings).filter(Settings.key.in_(
            ("scm_ban_media_file_id", "scm_ban_media_type"))).all()
    values = {row.key: row.value for row in saved}
    file_id = (os.getenv("SCM_BAN_MEDIA_FILE_ID", "").strip()
               or values.get("scm_ban_media_file_id", ""))
    kind = (os.getenv("SCM_BAN_MEDIA_TYPE", "").strip().lower()
            or values.get("scm_ban_media_type", "video"))
    path_value = os.getenv("SCM_BAN_MEDIA", "assets/zablokirovan.mp4").strip()
    media = file_id or (FSInputFile(path_value) if path_value and Path(path_value).is_file() else None)
    if media is None:
        return await bot.send_message(info["chat_id"], caption,
                                      message_thread_id=info["thread_id"])
    try:
        if kind == "animation" or (not file_id and path_value.lower().endswith(".gif")):
            return await bot.send_animation(info["chat_id"], media, caption=caption,
                                            message_thread_id=info["thread_id"])
        return await bot.send_video(info["chat_id"], media, caption=caption,
                                   message_thread_id=info["thread_id"])
    except Exception:
        logger.exception("Timed ban media failed; sending text notice for %s", info["user_id"])
        return await bot.send_message(info["chat_id"], caption,
                                      message_thread_id=info["thread_id"])


async def run_timed_ban_tick(bot: Bot, now=None):
    for user_id in get_active_timers():
        try:
            info = claim_timed_ban_step(user_id, now=now)
            if not info:
                continue
            if info.get("cancelled_admin"):
                sent = await bot.send_message(info["chat_id"],
                    f"✅ Отсчёт для ID {user_id} отменён: пользователь стал администратором.",
                    message_thread_id=info["thread_id"])
            elif info["minutes"] == 0:
                sent = await _send_final_media(bot, info)
            else:
                sent = await bot.send_message(info["chat_id"], _notice(info),
                    message_thread_id=info["thread_id"])
            if info["previous_message_id"] and info["previous_message_id"] != sent.message_id:
                try:
                    await bot.delete_message(info["chat_id"], info["previous_message_id"])
                except Exception:
                    logger.warning("Cannot delete prior countdown in chat %s",
                                   info["chat_id"], exc_info=True)
            store_countdown_message(user_id, info["started_at"], info["minutes"], sent.message_id)
        except Exception:
            logger.exception("Timed ban watchdog failed user_id=%s", user_id)


async def timed_ban_watchdog(bot: Bot):
    """Poll DB, not in-memory timers: schedules survive a Bothost restart."""
    while True:
        try:
            await run_timed_ban_tick(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Timed ban watchdog iteration failed")
        await asyncio.sleep(5)


@timed_ban_router.message(F.caption == "/set_ban_media")
async def save_timed_ban_media(message: Message):
    """Superadmin uploads video/GIF once; store reusable Telegram file_id."""
    if not message.from_user or not is_super_admin(message.from_user.id):
        return
    if message.chat.type != "private":
        await message.answer("⚠️ Пришлите файл с подписью /set_ban_media в личный чат бота.")
        return
    if message.video:
        file_id, kind = message.video.file_id, "video"
    elif message.animation:
        file_id, kind = message.animation.file_id, "animation"
    else:
        await message.answer("❌ Пришлите MP4 как видео или GIF как анимацию.")
        return
    with Database() as db:
        db.set_setting("scm_ban_media_file_id", file_id)
        db.set_setting("scm_ban_media_type", kind)
    await message.answer("✅ Финальная анимация блокировки сохранена. Она будет отправляться после завершения таймера.")


@timed_ban_router.message(F.text.regexp(COMMAND_RE))
async def timed_ban_from_admin_message(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        return
    try:
        user_id, minutes, warning = parse_timed_ban(message.text)
        start_timed_ban(user_id=user_id, admin_id=message.from_user.id,
                        chat_id=message.chat.id, thread_id=message.message_thread_id,
                        warning=warning, minutes=minutes)
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    await message.answer(
        f"✅ Для ID {user_id} запущен отсчёт на {minutes} мин.\n"
        f"Отменить: /cancel_delete {user_id}\n"
        "По завершении доступ к SCM Bot будет заблокирован.")
    # The first countdown message appears on the next watchdog iteration.


@timed_ban_router.message(F.text.regexp(CANCEL_RE))
async def cancel_timed_ban_from_admin_message(message: Message):
    if not message.from_user or not is_admin(message.from_user.id):
        return
    target = int(CANCEL_RE.fullmatch(message.text.strip()).group(1))
    try:
        chat_id, old_msg = cancel_timed_ban(user_id=target, admin_id=message.from_user.id)
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    if old_msg:
        try:
            await message.bot.delete_message(chat_id, old_msg)
        except Exception:
            logger.warning("Cannot remove cancelled warning", exc_info=True)
    await message.answer(f"✅ Отсчёт для ID {target} отменён. Блокировка не выполнялась.")
