

#!/usr/bin/env python3
import asyncio
import logging
import time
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
from handlers import router, group_router, debug_router, game_reminder_watchdog, PartyTopicCleanMiddleware, GroupActivityMiddleware, DeleteMenuButtonPressMiddleware, BlockedUserMiddleware, nickname_commands_watchdog, update_collection_two_slots_message, update_party_slots_message, warm_activity_runtime_flags
from models import init_db
from background import ensure_background_exists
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


logger = logging.getLogger(__name__)


class RouletteReferralCaptureMiddleware(BaseMiddleware):
    """Attribute each new invitee once and privately send their group invite.

    A referrer shares ONE personal SCM Bot deep link. The new friend starts
    the bot, the normal /start handler runs, then a separate single-use private
    chat invite is sent. This does not bypass nickname/tag registration.
    """
    async def __call__(self, handler, event, data):
        captured = False
        try:
            from aiogram.types import Message
            if (isinstance(event, Message) and event.chat.type == "private"
                    and event.from_user and not event.from_user.is_bot
                    and event.text and event.text.startswith("/start ")):
                from roulette_features import parse_ref_code, capture_referral
                inviter = parse_ref_code(event.text)
                if inviter and inviter != event.from_user.id:
                    captured = bool(await asyncio.to_thread(
                        capture_referral, event.from_user.id, inviter
                    ))
        except Exception:
            logger.exception("Roulette referral attribution skipped")

        # The standard /start onboarding must finish before the invite message.
        result = await handler(event, data)

        if captured:
            try:
                from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
                from roulette_features import private_group_invite
                invite_link = await private_group_invite(event.from_user.id)
                await event.answer(
                    "👥 Добро пожаловать в SCM Sunday City Mafia!\n\n"
                    "🔐 Для вступления в закрытую группу нажми кнопку ниже. "
                    "Ссылка действует 24 часа и рассчитана на одно вступление.\n\n"
                    "После входа в группу зарегистрируй свой игровой ник и тег "
                    "в теме «Ники и теги» командой:\n"
                    "+ник ВашНик тег ВашТег\n\n"
                    "После регистрации ты будешь засчитан как приглашённый друг.",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(
                            text="🔐 Вступить в SCM Sunday City Mafia",
                            url=invite_link,
                        )
                    ]])
                )
            except Exception:
                logger.exception(
                    "ROULETTE_PRIVATE_GROUP_INVITE_FAILED user_id=%s",
                    getattr(getattr(event, "from_user", None), "id", None),
                )
                try:
                    await event.answer(
                        "⚠️ Приглашение в закрытую группу временно недоступно. "
                        "Администратор должен дать SCM Bot право приглашать участников. "
                        "Повтори попытку позже через раздел «Задания»."
                    )
                except Exception:
                    logger.exception("ROULETTE_PRIVATE_GROUP_INVITE_NOTICE_FAILED")
        return result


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
    "clicker_api.py",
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
                topic_note = f" [топик {m.message_thread_id}]" if m.message_thread_id else " [основной чат]"
                logger.info(f"📩 сообщение от {uid} ({uname}) в чате {m.chat.id}{topic_note}: {content!r}")
            elif event.callback_query:
                cq = event.callback_query
                user = cq.from_user
                uid = user.id if user else '?'
                uname = f"@{user.username}" if user and user.username else (user.full_name if user else '?')
                logger.info(f"🔘 кнопка от {uid} ({uname}): {cq.data!r}")
        except Exception as e:
            logger.debug(f"Не удалось залогировать апдейт: {e}")
        return await handler(event, data)





async def event_loop_lag_watchdog(interval: float = 1.0, warn_ms: int = 400):
    """Warn when a synchronous DB or CPU task freezes Telegram responsiveness.

    This only measures event-loop scheduling; it changes no registrations,
    balances, acknowledgements or timers.
    """
    while True:
        started = time.monotonic()
        await asyncio.sleep(interval)
        stalled_ms = max(0.0, (time.monotonic() - started - interval) * 1000)
        if stalled_ms >= warn_ms:
            logger.warning("SCM_EVENT_LOOP_STALL lag_ms=%.0f", stalled_ms)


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


    # Инициализация базы данных
    init_db()
    from database import Database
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

    ensure_background_exists()

    # SCM Clicker Mini App + API: один процесс Bothost обслуживает и бота, и web API.
    web_app = make_app()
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
    dp.message.outer_middleware(RouletteReferralCaptureMiddleware())
    dp.callback_query.outer_middleware(BlockedUserMiddleware())
    dp.message.middleware(PartyTopicCleanMiddleware())
    dp.message.middleware(GroupActivityMiddleware())
    dp.message.middleware(DeleteMenuButtonPressMiddleware())

    # The roulette is optional: one broken extension must not take down
    # Telegram handlers, both collections, or Clicker.
    try:
        from roulette_bot import router as optional_roulette_router
        dp.include_router(optional_roulette_router)
    except Exception:
        logger.exception("ROULETTE_BOT_ROUTER_INIT_FAILED: SCM Bot runs without roulette")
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
    background_tasks = [
        asyncio.create_task(event_loop_lag_watchdog()),
        asyncio.create_task(pending_tap_credits_watchdog()),
        asyncio.create_task(game_reminder_watchdog(bot)),
        asyncio.create_task(collection_two_auto_open_watchdog(bot)),
        asyncio.create_task(collection_backup_watchdog()),
        asyncio.create_task(nickname_commands_watchdog(bot)),
        asyncio.create_task(recruitment_announcement_watchdog(bot)),
    ]
    logger.info("⏰ Сторожевой цикл напоминания о начале игры запущен")
    logger.info("⏰ Планировщик автооткрытия сбора №2 запущен (по умолчанию отключён)")
    logger.info("💾 Автосохранение обоих открытых сборов каждые 15 минут запущено")
    logger.info("📌 Планировщик подсказки «Ники и теги» запущен (раз в 4 часа)")

    try:
        await dp.start_polling(bot)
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


