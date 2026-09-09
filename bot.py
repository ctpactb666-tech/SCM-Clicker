

#!/usr/bin/env python3
import asyncio
import logging
from logging.handlers import RotatingFileHandler
import sys
import os
from aiogram import Bot, Dispatcher, BaseMiddleware
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Update
from aiohttp import web
from clicker_api import make_app, cleanup_old_chat_messages, mafia_presence_watchdog
from assistant_api import install_assistant_api
from ecash_payments import ecash_payments_router
from ecash_manual_payments import ecash_manual_router
from assistant_pairing import assistant_pair_router
from assistant_group_bridge import AssistantChatMirrorMiddleware
from alice_api import alice_webhook


from config import config, build_miniapp_url
from handlers import router, group_router, debug_router, game_reminder_watchdog, GroupActivityMiddleware, DeleteMenuButtonPressMiddleware
from models import init_db
from background import ensure_background_exists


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


async def clicker_chat_cleanup_watchdog():
    """Раз в час удаляет старые сообщения SCM Chat: общий Clicker-чат - по
    настройке chat_cleanup_hours (по умолчанию 7 дней = 168 часов), а
    сообщения группы SCM / рации из SCM Game Assistant - всегда через
    24 часа (см. cleanup_old_chat_messages). Раньше проверяли раз в сутки,
    но для суточного лимита это давало разброс почти до двух суток -
    теперь проверяем чаще, лимит соблюдается точнее."""
    while True:
        try:
            await cleanup_old_chat_messages()
        except Exception:
            logger.exception("❌ Ошибка очистки SCM Chat")
        await asyncio.sleep(60 * 60)


async def main():
    """Запуск SCM Party Bot"""
    logger.info("🚀 Запуск SCM Party Bot...")


    # Инициализация базы данных
    init_db()
    logger.info("✅ База данных SCM Party инициализирована")

    ensure_background_exists()

    # SCM Clicker Mini App + API: один процесс Bothost обслуживает и бота, и web API.
    # ВАЖНО: API привязки Assistant монтируется ДО запуска AppRunner. Ранее
    # Android успешно открывал Telegram, но его polling-запрос
    # /api/assistant/pair/exchange попадал в отсутствующий маршрут и Bothost
    # возвращал HTTP 502.
    web_app = make_app()
    install_assistant_api(web_app)
    web_app.router.add_post('/api/alice/webhook', alice_webhook)
    web_runner = web.AppRunner(web_app)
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

    # Делаем bot доступным для /api/assistant/topic/* хендлеров в
    # clicker_api.py - им нужно слать сообщения в Telegram-топик из SCM
    # Game Assistant. web_app уже поднят (см. web_runner.setup() выше),
    # но aiohttp.web.Application - обычный изменяемый dict-подобный объект,
    # поэтому добавить ключ уже после старта совершенно нормально.
    web_app['bot'] = bot

    # Публикуем реальный username бота в окружении до первого запроса /api/health.
    # Android использует его для Telegram deep-link /start=assistant_<nonce>,
    # чтобы привязка выполнялась внутри Telegram, а не в обычном браузере.
    try:
        me = await bot.get_me()
        if me.username:
            os.environ['BOT_USERNAME'] = me.username
            logger.info(f"🔗 BOT_USERNAME для SCM Assistant: @{me.username}")
    except Exception as e:
        logger.warning(f"⚠️ Не удалось определить BOT_USERNAME через getMe: {e}")

    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)

    dp.update.outer_middleware(UpdateLoggingMiddleware())
    dp.message.middleware(GroupActivityMiddleware())
    dp.message.middleware(DeleteMenuButtonPressMiddleware())
    # Зеркалирует сообщения из групп в базу для SCM Game Assistant (чтобы
    # можно было читать/писать в конкретный топик прямо из оверлея, не
    # переключаясь в Telegram). Это middleware, а не хендлер - остальные
    # обработчики групп продолжают получать те же апдейты как раньше.
    dp.message.middleware(AssistantChatMirrorMiddleware())

    # Роутер привязки SCM Game Assistant регистрируем раньше общих /start-обработчиков.
    dp.include_router(assistant_pair_router)
    # Роутер оплаты E-Cash - регистрируем ПЕРВЫМ, до остальных, чтобы
    # successful_payment/pre_checkout_query гарантированно обрабатывались
    # именно здесь, а не терялись в общих обработчиках.
    dp.include_router(ecash_payments_router)
    # Роутер ручной проверки чеков E-Cash - тоже ДО общих обработчиков,
    # чтобы фото от человека с незавершённой заявкой перехватывалось
    # именно здесь (и только если заявка реально есть - иначе handler
    # просто return'ится, не мешая остальным).
    dp.include_router(ecash_manual_router)
    dp.include_router(router)
    dp.include_router(group_router)
    dp.include_router(debug_router)


    logger.info("🤖 SCM Party Bot запущен!")
    logger.info(f"👑 Администраторы SCM: {config.ADMIN_IDS}")
    logger.info(f"📊 Лимиты SCM: донатеры {config.MAX_DONAT}, рубины {config.MAX_RUBY}")
    logger.info(f"💵 Цена билета SCM: {config.PRICE_PER_TICKET}₽")
    logger.info(f"🎉 SCM Party: {config.PARTY_TITLE}")

    # SCM Clicker теперь открывается через нативную menu-button Telegram
    # (значок слева от поля ввода сообщения, рядом со смайликами), а не
    # отдельной кнопкой в общем reply-меню - открывается в один тап и не
    # занимает место среди остальных кнопок меню.
    if config.MINIAPP_URL:
        try:
            from aiogram.types import MenuButtonWebApp, WebAppInfo
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text=config.MINIAPP_BUTTON_TEXT, web_app=WebAppInfo(url=build_miniapp_url()))
            )
            logger.info("🪙 SCM Clicker подключен как menu-button Telegram")
        except Exception as e:
            logger.warning(f"⚠️ Не удалось установить menu-button SCM Clicker: {e}")

    # Сторожевой цикл напоминания "за 30 минут до игры" - тоже переживает рестарт
    asyncio.create_task(game_reminder_watchdog(bot))
    asyncio.create_task(clicker_chat_cleanup_watchdog())
    asyncio.create_task(mafia_presence_watchdog())
    logger.info("🧹 Суточная очистка SCM Chat запущена (сообщения старше 24 часов)")
    logger.info("⏰ Сторожевой цикл напоминания о начале игры запущен")

    # Polling must not be allowed to take down the whole Bothost process because
    # of one transient Telegram/network/database-side failure.  start_polling()
    # normally retries network errors itself, but fatal task-level exceptions
    # (for example a temporary connection reset, Telegram conflict during a
    # redeploy, or an unexpected transport exception) can still bubble out.
    # Previously those exceptions were re-raised here, which terminated Python
    # and made the bot simply disappear for users until Bothost restarted it.
    # Keep the web/API service alive and restart polling with exponential backoff.
    retry_delay = 3.0
    try:
        while True:
            try:
                await dp.start_polling(bot)
                logger.warning("⚠️ Telegram polling завершился без исключения; перезапускаю через %.1f сек.", retry_delay)
                await asyncio.sleep(retry_delay)
                retry_delay = 3.0
            except (KeyboardInterrupt, asyncio.CancelledError):
                logger.info("⏹ SCM Party Bot остановлен")
                break
            except Exception as e:
                logger.exception("❌ Ошибка Telegram polling: %s. Перезапуск через %.1f сек.", e, retry_delay)
                await asyncio.sleep(retry_delay)
                retry_delay = min(60.0, retry_delay * 1.7)
    finally:
        await bot.session.close()
        try:
            await web_runner.cleanup()
        except Exception:
            pass


if __name__ == "__main__":
    asyncio.run(main())


