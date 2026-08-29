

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
from clicker_api import make_app, cleanup_old_chat_messages
from ecash_payments import ecash_payments_router
from ecash_manual_payments import ecash_manual_router
from assistant_pairing import assistant_pair_router


from config import config, build_miniapp_url
from handlers import router, group_router, debug_router, game_reminder_watchdog, GroupActivityMiddleware, DeleteMenuButtonPressMiddleware
from models import init_db
from background import ensure_background_exists


# Создаем папку для данных
os.makedirs('data', exist_ok=True)


# Настройка логирования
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
    команда, либо callback_data нажатой кнопки)."""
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
    while True:
        try:
            await cleanup_old_chat_messages()
        except Exception:
            logger.exception("❌ Ошибка суточной очистки SCM Chat")
        await asyncio.sleep(24 * 60 * 60)


async def main():
    """Запуск SCM Party Bot"""
    logger.info("🚀 Запуск SCM Party Bot...")

    init_db()
    logger.info("✅ База данных SCM Party инициализирована")
    ensure_background_exists()

    # SCM Clicker Mini App + API: один процесс Bothost обслуживает и бота, и web API.
    web_runner = web.AppRunner(make_app())
    await web_runner.setup()
    web_site = web.TCPSite(web_runner, config.WEB_HOST, config.WEB_PORT)
    await web_site.start()
    logger.info(f"🌐 SCM Clicker web/API запущен на {config.WEB_HOST}:{config.WEB_PORT}")

    if not config.BOT_TOKEN:
        logger.error("❌ BOT_TOKEN не найден в .env файле!")
        return

    bot = Bot(token=config.BOT_TOKEN, session=AiohttpSession(timeout=15))

    # Перед первым открытием Assistant-подключения API должен знать username
    # именно текущего Telegram-бота. Получаем его через официальный getMe и
    # кладём в окружение; /api/health читает это значение при запросе.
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

    dp.include_router(assistant_pair_router)
    dp.include_router(ecash_payments_router)
    dp.include_router(ecash_manual_router)
    dp.include_router(router)
    dp.include_router(group_router)
    dp.include_router(debug_router)

    logger.info("🤖 SCM Party Bot запущен!")
    logger.info(f"👑 Администраторы SCM: {config.ADMIN_IDS}")
    logger.info(f"📊 Лимиты SCM: донатеры {config.MAX_DONAT}, рубины {config.MAX_RUBY}")
    logger.info(f"💵 Цена билета SCM: {config.PRICE_PER_TICKET}₽")
    logger.info(f"🎉 SCM Party: {config.PARTY_TITLE}")

    if config.MINIAPP_URL:
        try:
            from aiogram.types import MenuButtonWebApp, WebAppInfo
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text=config.MINIAPP_BUTTON_TEXT, web_app=WebAppInfo(url=build_miniapp_url()))
            )
            logger.info("🪙 SCM Clicker подключен как menu-button Telegram")
        except Exception as e:
            logger.warning(f"⚠️ Не удалось установить menu-button SCM Clicker: {e}")

    asyncio.create_task(game_reminder_watchdog(bot))
    asyncio.create_task(clicker_chat_cleanup_watchdog())
    logger.info("🧹 Суточная очистка SCM Chat запущена")
    logger.info("⏰ Сторожевой цикл напоминания о начале игры запущен")

    try:
        await dp.start_polling(bot)
    except KeyboardInterrupt:
        logger.info("⏹ SCM Party Bot остановлен")
    except Exception as e:
        logger.error(f"❌ Ошибка SCM Party: {e}")
        raise
    finally:
        await bot.session.close()
        try:
            await web_runner.cleanup()
        except Exception:
            pass


if __name__ == "__main__":
    asyncio.run(main())
