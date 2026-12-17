

#!/usr/bin/env python3
import asyncio
import logging
import time
import re
from logging.handlers import RotatingFileHandler
import sys
import os
from aiogram import Bot, Dispatcher, BaseMiddleware
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Update
from aiohttp import web
from aiohttp.web_log import AccessLogger
from clicker_api import make_app, offload_db_handler, pending_tap_credits_watchdog
# Optional roulette must never stop the existing SCM Bot + Clicker from starting.
# Do not import new feature models at module load time.
roulette_router = None


from config import config
from handlers import router, group_router, debug_router, game_reminder_watchdog, PartyTopicCleanMiddleware, GroupActivityMiddleware, DeleteMenuButtonPressMiddleware, BlockedUserMiddleware, nickname_commands_watchdog, collector_ready_invite_watchdog, update_collection_two_slots_message, update_party_slots_message, warm_activity_runtime_flags
from models import init_db
from bulk_delivery import cache_watchdog
from collection_scheduler import collection_two_auto_open_watchdog, collection_backup_watchdog
from collection_announcements import recruitment_announcement_watchdog


# Создаем папку для данных
os.makedirs('data', exist_ok=True)


# Настройка логирования
# БАГ, который это чинит: FileHandler без ограничения размера пишет в один
# файл бесконечно с самого первого запуска бота - каждое сообщение в группе
# логируется целиком. Файл только растёт годами, и большой файл на диске
# бюджетного хостинга (bothost.ru) со временем даёт лишнюю задержку на
# запись лога при каждом апдейте. RotatingFileHandler держит максимум 10 МБ
# в активном файле + 5 старых копий (scm_party_bot.log.1 ... .5) архивом -
# история не теряется, но активный файл, в который идёт запись, всегда
# маленький.
logging.basicConfig(
    level=logging.INFO if not config.DEBUG else logging.DEBUG,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        RotatingFileHandler('scm_party_bot.log', maxBytes=10 * 1024 * 1024, backupCount=5, encoding='utf-8'),
        logging.StreamHandler(sys.stdout)
    ] )


# Present log times in Moscow, without changing the timezone of stored
# legacy naive database timestamps or elapsed-time calculations.
class MoscowLogFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        stamp=datetime.fromtimestamp(record.created,ZoneInfo('Europe/Moscow'))
        return stamp.strftime(datefmt) if datefmt else stamp.strftime('%Y-%m-%d %H:%M:%S,%f')[:-3]+' MSK'

for _handler in logging.getLogger().handlers:
    _handler.setFormatter(MoscowLogFormatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))

logger = logging.getLogger(__name__)


class PrimaryGameProfileMiddleware(BaseMiddleware):
    """Prevent launching either Mini App while SCM profile #2 is selected.

    This is a user-friendly launcher check only. APIs independently recheck
    each request to enforce the rule for previously opened WebViews.
    """
    async def __call__(self, handler, event, data):
        from aiogram.types import Message
        if (isinstance(event, Message) and event.from_user
                and event.chat.type == "private"
                and (event.text or "").strip() in ("🎮 SCM Clicker", "🎰 Рулетка")):
            from game_profile_access import (
                PRIMARY_ONLY_MESSAGE, secondary_game_profile_selected,
            )
            try:
                secondary = await asyncio.to_thread(
                    secondary_game_profile_selected, event.from_user.id)
            except Exception:
                logger.exception("SCM_GAME_PROFILE_CHECK_FAILED")
                await event.answer(
                    "⚠️ Не удалось проверить выбранный профиль SCM. "
                    "Попробуйте ещё раз через «👤 Профиль».",
                    parse_mode=None,
                )
                return None
            if secondary:
                await event.answer(PRIMARY_ONLY_MESSAGE, parse_mode=None)
                return None
        return await handler(event, data)


class NicknameReferralCodeMiddleware(BaseMiddleware):
    """90-second invite CODE prompt after successful first +ник ... тег ...

    Only the configured SCM Sunday City Mafia nickname topic is handled.
    All normal registration messages still pass through the existing handlers;
    code replies are immediately removed before generic group handlers run.
    """
    async def __call__(self, handler, event, data):
        from aiogram.types import Message
        bot_api = data.get("bot")
        if bot_api is None:
            return await handler(event, data)
        if not isinstance(event, Message) or event.chat.type not in ("supergroup", "group"):
            return await handler(event, data)
        if not event.from_user or event.from_user.is_bot:
            return await handler(event, data)
        topic_id = event.message_thread_id or getattr(
            event.reply_to_message, "message_thread_id", None
        )
        if topic_id != config.NICKNAME_TOPIC_ID:
            return await handler(event, data)

        # The optional roulette extension must NEVER interrupt standard
        # '+ник' registration if its tables/config are temporarily unavailable.
        try:
            from roulette_features import (
                nickname_is_registered, get_pending_referral_prompt,
                finish_referral_prompt, start_nickname_referral_prompt,
                _main_chat_id, BotSession, REFERRAL_CODE_PATTERN
            )
        except Exception:
            logger.exception("REFERRAL_CODE_IMPORT_UNAVAILABLE")
            return await handler(event, data)
        def same_group():
            with BotSession() as db:
                return _main_chat_id(db) == event.chat.id
        try:
            correct_group = await asyncio.to_thread(same_group)
        except Exception:
            logger.exception("REFERRAL_CODE_GROUP_CHECK_FAILED")
            return await handler(event, data)
        if not correct_group:
            return await handler(event, data)

        uid = event.from_user.id
        txt = str(event.text or "").strip()
        # Accept code either as direct text in topic or as a reply to the
        # individual prompt. The bot erases the submitted code immediately.
        pending = None
        if txt and (
            event.reply_to_message is not None or
            REFERRAL_CODE_PATTERN.fullmatch(txt.upper().replace(" ", "")) or
            txt.lower() in ("отмена", "/cancel")
        ):
            try:
                pending = await asyncio.to_thread(
                    get_pending_referral_prompt, uid, event.chat.id,
                    topic_id
                )
            except Exception:
                logger.exception("REFERRAL_CODE_SESSION_LOOKUP_FAILED")
                return await handler(event, data)
        if pending:
            replying = bool(
                event.reply_to_message is not None and
                event.reply_to_message.message_id == pending["prompt_message_id"]
            )
            is_code = bool(REFERRAL_CODE_PATTERN.fullmatch(txt.upper().replace(" ", "")))
            cancelling = txt.lower() in ("отмена", "/cancel")
            if replying or is_code or cancelling:
                try:
                    status, info = await asyncio.to_thread(
                        finish_referral_prompt, uid, event.chat.id, txt,
                        cancel=cancelling
                    )
                except Exception:
                    logger.exception("REFERRAL_CODE_CONFIRMATION_FAILED")
                    # Avoid leaking typed private codes to generic group routes.
                    try:
                        await bot_api.delete_message(event.chat.id, event.message_id)
                    except Exception:
                        pass
                    return None
                async def safe_delete(message_id):
                    if not message_id:
                        return
                    try:
                        await asyncio.wait_for(bot_api.delete_message(event.chat.id, message_id), timeout=5)
                    except Exception:
                        logger.debug("REFERRAL_CODE_MESSAGE_CLEANUP_FAILED chat=%s msg=%s",
                                     event.chat.id, message_id)

                await safe_delete(event.message_id)
                if status not in ("invalid", "self", "unregistered") and info:
                    await safe_delete(info["prompt_message_id"])
                    await safe_delete(info["registration_message_id"])

                reply = {
                    "accepted": "✅ Код пригласившего принят. Спасибо!",
                    "cancelled": "✅ Пропущено. Код приглашения не указан.",
                    "expired": "⌛ Время ввода кода истекло.",
                    "already": "Этот участник уже учитывается в реферальной системе.",
                    "self": "Нельзя использовать собственный код. Введите код другого участника.",
                    "invalid": "Неверный код. Попробуйте ещё раз в течение 90 секунд.",
                    "unregistered": "Сначала зарегистрируйте ник и тег.",
                }.get(status, "")
                if reply:
                    try:
                        notice = await bot_api.send_message(
                            chat_id=event.chat.id,
                            message_thread_id=topic_id,
                            text=reply
                        )
                        async def delete_notice():
                            await asyncio.sleep(6)
                            await safe_delete(notice.message_id)
                        asyncio.create_task(delete_notice())
                    except Exception:
                        logger.exception("REFERRAL_CODE_NOTICE_FAILED")
                return None

        registration = txt.lower().startswith("+ник ")
        if not registration:
            return await handler(event, data)

        try:
            was_registered = await asyncio.to_thread(nickname_is_registered, uid)
        except Exception:
            logger.exception("REFERRAL_CODE_REGISTRATION_CHECK_FAILED")
            return await handler(event, data)
        # Existing nickname/tag registration remains authoritative.
        result = await handler(event, data)
        if was_registered:
            return result
        try:
            now_registered = await asyncio.to_thread(nickname_is_registered, uid)
        except Exception:
            logger.exception("REFERRAL_CODE_POST_REGISTRATION_CHECK_FAILED")
            return result
        if not now_registered:
            return result

        try:
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
            prompt = await bot_api.send_message(
                chat_id=event.chat.id,
                message_thread_id=topic_id,
                text=(
                    "👤 " + (event.from_user.full_name or "Участник") + "\n"
                    "✅ Игровой ник и тег зарегистрированы.\n\n"
                    "🎟 Есть код пригласившего? Нажмите «Ответить» "
                    "на это сообщение и отправьте ваш код формата SCM-XXXXXXXXXX.\n\n"
                    "⏱ Время на ввод — 1 минута 30 секунд.\n"
                    "Если кода нет, нажмите «Отмена».\n"
                    "Это сообщение и введённый код будут удалены."
                ),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(
                        text="❌ Отмена — у меня нет кода",
                        callback_data="referralcode:cancel:" + str(uid),
                    )
                ]])
            )
            stored = await asyncio.to_thread(
                start_nickname_referral_prompt,
                uid, event.chat.id, topic_id,
                prompt.message_id, event.message_id
            )
            if stored:
                # Exact 90-second timer in this bot process. The watchdog
                # deletes unfinished prompts after a Bothost restart.
                from roulette_features import expire_specific_referral_prompt
                async def expire_after_90_seconds():
                    await asyncio.sleep(90)
                    expired = await asyncio.to_thread(
                        expire_specific_referral_prompt,
                        uid, event.chat.id, prompt.message_id
                    )
                    if expired:
                        for message_id in (expired[1], expired[2]):
                            if not message_id:
                                continue
                            try:
                                await asyncio.wait_for(
                                    bot_api.delete_message(event.chat.id, message_id),
                                    timeout=5
                                )
                            except Exception:
                                logger.debug(
                                    "REFERRAL_CODE_TIMER_DELETE_FAILED chat=%s message=%s",
                                    event.chat.id, message_id
                                )
                asyncio.create_task(expire_after_90_seconds())
            if not stored:
                try:
                    await bot_api.delete_message(event.chat.id, prompt.message_id)
                except Exception:
                    pass
        except Exception:
            logger.exception("REFERRAL_CODE_PROMPT_FAILED uid=%s", uid)
        return result


async def referral_code_prompt_watchdog(bot):
    """Delete abandoned prompts at 90 seconds, surviving Bothost restarts."""
    from roulette_features import pop_expired_referral_prompts
    while True:
        try:
            expired = await asyncio.to_thread(pop_expired_referral_prompts)
            for chat_id, prompt_id, registration_id in expired:
                for message_id in (prompt_id, registration_id):
                    if not message_id:
                        continue
                    try:
                        await asyncio.wait_for(bot.delete_message(chat_id, message_id), timeout=5)
                    except Exception:
                        logger.debug("REFERRAL_PROMPT_EXPIRED_CLEANUP_FAILED chat=%s message=%s",
                                     chat_id, message_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("REFERRAL_CODE_WATCHDOG_FAILED")
        await asyncio.sleep(5)


class ImportantHTTPAccessLogger(AccessLogger):
    """Only unsuccessful HTTP statuses go to Bothost, not every successful tap.

    All 4xx/5xx requests remain visible, while SCM clicker service/security
    loggers continue independently through the application's root logger.
    """
    def log(self, request, response, elapsed):
        # Missing public Telegram avatars are normal (many users have none).
        # Keep real API errors, slow-operation diagnostics and 5xx visible.
        if request.path.startswith("/api/avatar/") and response.status == 404:
            return
        if response.status >= 400:
            super().log(request, response, elapsed)


# A deterministic runtime fingerprint distinguishes a deployed Bothost container
# from an older build, even when .git is excluded by Docker packaging.
_DEPLOY_SOURCE_FILES = (
    "bot.py", "handlers.py", "database.py", "keyboards.py",
    "models.py", "collection_scheduler.py", "collection_announcements.py",
    "clicker_api.py", "roulette_bot.py", "bank.py", "bank_finance.py",
    "bank.html", "poker.py", "poker_engine.py", "poker.html",
    "retired_features.py", "private_replies.py", "bulk_delivery.py",
    "account_access.py", "account_sanction.py", "sanction_guard.py",
    "security_cases.py", "receipt_discipline.py", "tap_credit_ledger.py",
    "combined_backup.py", "guest_usage.py", "guest_usage_admin.py",
    "roulette.py", "roulette_features.py", "slots.py", "utils.py", "db_offload.py",
    "game_contributions.py", "bank_ledger.py", "delivery_reports.py", "deployment_checks.py",
)


def deployment_source_fingerprint(source_root=None):
    """SHA-256 fingerprint of the exact SCM Bot + Clicker source on disk."""
    import hashlib
    from pathlib import Path

    root = Path(source_root) if source_root is not None else Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for name in _DEPLOY_SOURCE_FILES:
        file_path = root / name
        digest.update(name.encode("utf-8"))
        digest.update(bytes((0,)))
        digest.update(file_path.read_bytes())
        digest.update(bytes((0,)))
    return digest.hexdigest()[:20]


class UpdateTimingMiddleware(BaseMiddleware):
    """Measure update handling without logging private message contents."""
    async def __call__(self, handler, event: Update, data):
        started = time.perf_counter()
        kind = "callback" if event.callback_query else "message" if event.message else "other"
        try:
            return await handler(event, data)
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            if elapsed_ms >= (700 if kind == "callback" else 1000):
                logger.warning(
                    "SLOW_UPDATE kind=%s duration_ms=%.0f update_id=%s",
                    kind, elapsed_ms, event.update_id,
                )
            elif config.DEBUG:
                logger.debug(
                    "UPDATE_TIMING kind=%s duration_ms=%.0f update_id=%s",
                    kind, elapsed_ms, event.update_id,
                )


class UpdateLoggingMiddleware(BaseMiddleware):
    """Логирует КАЖДЫЙ входящий апдейт: от кого и что именно (текст сообщения/
    команда, либо callback_data нажатой кнопки).

    БАГ, который это чинит: aiogram сам по себе пишет в лог только голое
    "Update id=N is handled. Duration X ms" - без того, кто это прислал и что
    именно. Если хендлер не менял базу (например, /start для уже
    зарегистрированного - только отвечает текстом), в логе не оставалось вообще
    никакого следа, кем и что было отправлено - потом невозможно было
    восстановить, действительно ли конкретный человек в конкретную секунду
    нажимал ту или иную кнопку."""
    async def __call__(self, handler, event: Update, data):
        try:
            if event.message:
                m = event.message
                user = m.from_user
                uid = user.id if user else '?'
                uname = f"@{user.username}" if user and user.username else (user.full_name if user else '?')
                content = m.text or m.caption or f"[{m.content_type}]"
                if isinstance(content, str) and re.match(r"^/start(?:@\w+)?\s+pa_", content):
                    content = "/start [SCM Android challenge]"
                topic_note = f" [топик {m.message_thread_id}]" if m.message_thread_id else " [основной чат]"
                logger.info(f"📩 сообщение от {uid} ({uname}) в чате {m.chat.id}{topic_note}: {content!r}")
            elif event.callback_query:
                cq = event.callback_query
                user = cq.from_user
                uid = user.id if user else '?'
                uname = f"@{user.username}" if user and user.username else (user.full_name if user else '?')
                callback_data = "pa_confirm:[redacted]" if (cq.data or "").startswith("pa_confirm:") else cq.data
                logger.info(f"🔘 кнопка от {uid} ({uname}): {callback_data!r}")
        except Exception as e:
            logger.debug(f"Не удалось залогировать апдейт: {e}")
        return await handler(event, data)





async def event_loop_lag_watchdog(interval: float = 1.0, warn_ms: int = 400):
    """Measure scheduling lag and capture a stack during a prolonged stall."""
    import threading
    import sys
    import traceback

    if interval <= 0:
        raise ValueError("interval must be positive")
    loop_thread = threading.get_ident()
    stop = threading.Event()
    heartbeat = time.monotonic()
    threshold = max(5.0, interval * 3)
    def inspect_stall():
        last_report = 0.0
        while not stop.wait(1.0):
            now = time.monotonic()
            age = now - heartbeat
            if age < threshold or now - last_report < 60:
                continue
            frame = sys._current_frames().get(loop_thread)
            if frame is not None:
                # No locals or source text: avoid leaking credentials or user data.
                stack = " > ".join(
                    f"{os.path.basename(item.filename)}:{item.lineno}:{item.name}"
                    for item in traceback.extract_stack(frame, limit=20)
                )
                logger.warning("SCM_EVENT_LOOP_BLOCKED heartbeat_age_ms=%.0f stack=%s",
                               age * 1000, stack)
                last_report = now

    monitor = threading.Thread(target=inspect_stall, name="scm-loop-watchdog", daemon=True)
    monitor.start()
    try:
        while True:
            started = time.monotonic()
            heartbeat = started
            await asyncio.sleep(interval)
            heartbeat = time.monotonic()
            stalled_ms = max(0.0, (heartbeat - started - interval) * 1000)
            if stalled_ms >= warn_ms:
                logger.warning("SCM_EVENT_LOOP_STALL lag_ms=%.0f", stalled_ms)
    finally:
        stop.set()


async def wait_for_database():
    """Retry only a read-only connectivity probe, never schema or business writes."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError
    from models import engine

    if engine.dialect.name != "postgresql":
        return

    def probe():
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

    for attempt in range(1, 7):
        try:
            await asyncio.to_thread(probe)
            logger.info("SCM_STARTUP phase=db_connect status=ready attempt=%d", attempt)
            return
        except OperationalError:
            if attempt == 6:
                logger.error("SCM_STARTUP phase=db_connect status=failed attempt=%d", attempt)
                raise
            delay = min(30, 2 ** attempt)
            logger.warning("SCM_STARTUP phase=db_connect status=retry attempt=%d delay_s=%d", attempt, delay)
            await asyncio.sleep(delay)


async def main():
    """Запуск SCM Party Bot"""
    logger.info("🚀 Запуск SCM Party Bot...")
    try:
        source_fingerprint = deployment_source_fingerprint()
        os.environ["SCM_DEPLOY_FINGERPRINT"] = source_fingerprint
        logger.info(
            "SCM_DEPLOY_FINGERPRINT sha256=%s files=%s",
            source_fingerprint, len(_DEPLOY_SOURCE_FILES),
        )
    except OSError:
        logger.exception("SCM_DEPLOY_FINGERPRINT: cannot read deployed SCM source files")


    await wait_for_database()

    # Инициализация базы данных
    startup_phase = time.monotonic()
    logger.info("SCM_STARTUP phase=schema status=begin")
    try:
        await asyncio.to_thread(init_db)
    except Exception as exc:
        logger.error("SCM_STARTUP phase=schema status=failed error_type=%s duration_ms=%.0f", type(exc).__name__, (time.monotonic()-startup_phase)*1000)
        raise
    logger.info("SCM_STARTUP phase=schema duration_ms=%.0f", (time.monotonic()-startup_phase)*1000)
    startup_phase = time.monotonic()
    from security_cases import seed_owner_block
    await asyncio.to_thread(seed_owner_block)
    logger.info("SCM_STARTUP phase=owner_security duration_ms=%.0f", (time.monotonic()-startup_phase)*1000)
    startup_phase = time.monotonic()
    from database import Database
    # One-time, idempotent repair of the very specific legacy "_дубль"
    # disagreement. Never guess at other conflicts or touch second profiles.
    # Do this before publishing rosters / accepting new registration.
    try:
        with Database() as db:
            repaired, unresolved = db.reconcile_legacy_duplicate_tags(dry_run=False)
        logger.info("SCM nickname consistency: repaired=%s unresolved=%s",
                    repaired, unresolved)
    except Exception:
        logger.exception("SCM nickname consistency check failed; existing data preserved")
    logger.info("SCM_STARTUP phase=nickname_repair duration_ms=%.0f", (time.monotonic()-startup_phase)*1000)
    startup_phase = time.monotonic()
    with Database() as db:
        cleaned_primary = db.close_primary_round(only_if_closed=True)
    with Database() as db:
        cleaned_secondary = db.cleanup_closed_collection_two()
    logger.info("Closed-round cleanup: first=%s second=%s", cleaned_primary, cleaned_secondary)
    # Load the group activity / «Я здесь» switches just once, off the event
    # loop. Ordinary group messages must not create a DB thread job just to
    # discover that the optional feature is disabled.
    await asyncio.to_thread(warm_activity_runtime_flags)
    logger.info("✅ База данных SCM Party инициализирована")

    # SCM Clicker Mini App + API: один процесс Bothost обслуживает и бота, и web API.
    logger.info("SCM_STARTUP phase=round_cleanup_and_flags duration_ms=%.0f", (time.monotonic()-startup_phase)*1000)
    startup_phase = time.monotonic()
    web_app = make_app()
    logger.info("SCM_STARTUP phase=web_initialization duration_ms=%.0f", (time.monotonic()-startup_phase)*1000)
    # HTTP 200/204 from rapid taps/GETs are pure noise in Bothost logs.
    # Retain 4xx/5xx (abuse, auth failures, crashes) and SCM service warnings.
    web_runner = web.AppRunner(
        web_app, access_log_class=ImportantHTTPAccessLogger,
    )
    await web_runner.setup()
    web_site = web.TCPSite(web_runner, config.WEB_HOST, config.WEB_PORT)
    await web_site.start()
    logger.info(f"🌐 SCM Clicker web/API запущен на {config.WEB_HOST}:{config.WEB_PORT}")


    if not config.BOT_TOKEN:
        logger.error("❌ BOT_TOKEN не найден в .env файле!")
        return


    # БАГ, который это чинит: без явного session=... aiogram использует
    # ДЕФОЛТНЫЙ таймаут в 60 секунд НА ЛЮБОЙ запрос к Telegram API (это
    # значение зашито в самой библиотеке - aiogram.client.session.base.
    # DEFAULT_TIMEOUT = 60.0). При сетевых проблемах хостинга (bothost.ru) это
    # означает, что ЛЮБОЙ вызов bot.* - не только конкретные места, где мы
    # руками добавляли asyncio.wait_for - может зависнуть на целую минуту,
    # прежде чем упасть с TelegramNetworkError, и всё это время держит
    # обработку апдейта (реальный случай в логах: "Duration 60824 ms").
    # 15 секунд - разумный компромисс: хватает на медленную, но живую сеть
    # (отправка фото нескольким админам и т.п.), но при реальном обрыве связи
    # запрос отваливается быстро, а не через минуту.
    bot = Bot(token=config.BOT_TOKEN, session=AiohttpSession(timeout=15))

    # Публикуем реальный username бота в окружении до первого запроса /api/health -
    # общая информация, может пригодиться веб-фронтенду кликера.
    try:
        me = await bot.get_me()
        if me.username:
            os.environ['BOT_USERNAME'] = me.username
            logger.info(f"🔗 BOT_USERNAME: @{me.username}")
    except Exception as e:
        logger.warning(f"⚠️ Не удалось определить BOT_USERNAME через getMe: {e}")

    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)

    dp.update.outer_middleware(UpdateTimingMiddleware())
    dp.update.outer_middleware(UpdateLoggingMiddleware())
    # Party-топик чистим первым: сообщения обычных пользователей удаляются
    # до активности/остальных групповых обработчиков.
    # Persistent SCM user ban applies to commands, callbacks and nickname registration.
    dp.message.outer_middleware(BlockedUserMiddleware())
    dp.message.outer_middleware(NicknameReferralCodeMiddleware())
    dp.callback_query.outer_middleware(BlockedUserMiddleware())
    dp.message.middleware(PartyTopicCleanMiddleware())
    dp.message.middleware(GroupActivityMiddleware())
    dp.message.middleware(PrimaryGameProfileMiddleware())
    dp.message.middleware(DeleteMenuButtonPressMiddleware())

    # The roulette is optional: one broken extension must not take down
    # Telegram handlers, both collections, or Clicker.
    try:
        from roulette_bot import router as optional_roulette_router
        dp.include_router(optional_roulette_router)
    except Exception:
        logger.exception("ROULETTE_BOT_ROUTER_INIT_FAILED: SCM Bot runs without roulette")
    # Collector replacement is a regular-admin workflow. Register its
    # specific callbacks/messages before the broad legacy SCM handlers.
    from collector_admin import router as collector_admin_router
    dp.include_router(collector_admin_router)
    from security_cases import router as security_router
    dp.include_router(security_router)
    from guest_usage_admin import router as guest_usage_router
    dp.include_router(guest_usage_router)
    from party_android_stars import make_router as make_stars_router
    dp.include_router(make_stars_router())
    dp.include_router(router)
    dp.include_router(group_router)
    dp.include_router(debug_router)


    # Ensure the first collection board also reflects the deployed code
    # before new messages come in. Does not create or delete registrations.
    try:
        refreshed_primary = await update_party_slots_message(bot)
        if not refreshed_primary:
            logger.warning("Не удалось обновить табло сбора №1 при запуске")
    except Exception:
        logger.exception("Ошибка восстановления табло сбора №1 при запуске")

    # After a Bothost/GitHub redeploy, replace a previously published
    # collection-2 board even when there have been no new registrations.
    # Uses the same safe send-new/delete-old implementation as live updates.
    try:
        refreshed = await update_collection_two_slots_message(bot)
        if not refreshed:
            logger.warning("Не удалось обновить табло сбора №2 при запуске")
    except Exception:
        logger.exception("Ошибка восстановления табло сбора №2 при запуске")


    logger.info("🤖 SCM Party Bot запущен!")
    logger.info(f"👑 Администраторы SCM: {config.ADMIN_IDS}")
    logger.info(f"📊 Лимиты SCM: донатеры {config.MAX_DONAT}, рубины {config.MAX_RUBY}")
    logger.info(f"💵 Цена билета SCM: {config.PRICE_PER_TICKET}₽")
    logger.info(f"🎉 SCM Party: {config.PARTY_TITLE}")

    # Remove the previously configured native SCM Clicker chat-menu WebApp.
    # The full-width «SCM Clicker» reply row sends a text command,
    # answered with a signed InlineKeyboardButton(web_app), not a WebApp reply
    # button: Telegram does not provide initData for the latter.
    try:
        from aiogram.types import MenuButtonCommands
        await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
        logger.info("🎮 SCM Clicker moved to main keyboard; chat menu reset to commands")
    except Exception as e:
        logger.warning("⚠️ Не удалось убрать SCM Clicker из chat-menu: %s", e)

    # Сторожевой цикл напоминания "за 30 минут до игры" - тоже переживает рестарт
    def report_background_exit(task):
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error("SCM_BACKGROUND_TASK_FAILED task=%s", task.get_name(),
                         exc_info=(type(error), error, error.__traceback__))
        else:
            logger.error("SCM_BACKGROUND_TASK_EXITED task=%s", task.get_name())

    background_tasks = [
        asyncio.create_task(cache_watchdog(), name="bulk_delivery_cache"),
        asyncio.create_task(event_loop_lag_watchdog(), name="event_loop_lag_watchdog"),
        asyncio.create_task(pending_tap_credits_watchdog(), name="pending_tap_credits_watchdog"),
        asyncio.create_task(game_reminder_watchdog(bot), name="game_reminder_watchdog"),
        asyncio.create_task(collection_two_auto_open_watchdog(bot), name="collection_two_auto_open_watchdog"),
        asyncio.create_task(collection_backup_watchdog(), name="collection_backup_watchdog"),
        asyncio.create_task(nickname_commands_watchdog(bot), name="nickname_commands_watchdog"),
        asyncio.create_task(collector_ready_invite_watchdog(bot), name="collector_ready_invite_watchdog"),
        asyncio.create_task(referral_code_prompt_watchdog(bot), name="referral_code_prompt_watchdog"),
        asyncio.create_task(recruitment_announcement_watchdog(bot), name="recruitment_announcement_watchdog"),
    ]
    for task in background_tasks:
        task.add_done_callback(report_background_exit)
    logger.info("⏰ Сторожевой цикл напоминания о начале игры запущен")
    logger.info("⏰ Планировщик автооткрытия сбора №2 запущен (по умолчанию отключён)")
    logger.info("💾 Автосохранение обоих открытых сборов каждые 15 минут запущено")
    logger.info("📌 Планировщик подсказки «Ники и теги» запущен (раз в 4 часа)")

    try:
        from retired_features import cleanup_retired_chat_penalties
        try:
            await cleanup_retired_chat_penalties(bot)
        except Exception:
            logger.exception("SCM_RETIRED_FEATURE_CLEANUP_FAILED; normal bot startup continues")
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    except KeyboardInterrupt:
        logger.info("⏹ SCM Party Bot остановлен")
    except Exception as e:
        logger.error(f"❌ Ошибка SCM Party: {e}")
        raise
    finally:
        for task in background_tasks:
            task.cancel()
        await asyncio.gather(*background_tasks, return_exceptions=True)
        await bot.session.close()
        try:
            await web_runner.cleanup()
        except Exception:
            pass


if __name__ == "__main__":
    asyncio.run(main())




