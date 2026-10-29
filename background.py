"""
Утилиты для работы с фоновым изображением SCM Party Bot
"""

import logging
from pathlib import Path
from typing import Optional
from aiogram import Bot
from aiogram.types import Message, FSInputFile, InputMediaPhoto
from config import config

logger = logging.getLogger(__name__)

# Telegram background file_id is stable until the file changes. Keep a local
# hot cache: opening every admin page must not make two SQL queries just to
# retrieve the same file_id from Settings (especially on networked PostgreSQL).
# Persistent settings remain the recovery source after process restarts.
_BACKGROUND_FILE_ID_CACHE: dict[str, tuple[str, str]] = {}



async def _get_cached_background(bg_path: Path) -> Optional[str]:
    """Достаёт закэшированный Telegram file_id фонового изображения, если он ещё
    актуален (картинка на диске не менялась с момента кэширования - сверяем по
    времени изменения файла).

    БАГ, который это чинит: раньше КАЖДЫЙ показ/переключение экрана с фоном
    (send_callback_with_background вызывается ~80 раз по всему боту, в т.ч. на
    каждом шаге мастера "Авторежим") заново читал файл с диска и заливал его
    в Telegram целиком - это самая частая причина заметных "подвисаний"/задержек
    интерфейса. Теперь картинка реально загружается только ОДИН раз, дальше
    везде переиспользуется готовый file_id (мгновенно, без перезаливки)."""
    try:
        from database import Database
        mtime = str(int(bg_path.stat().st_mtime))
        cache_key = str(bg_path)
        cached = _BACKGROUND_FILE_ID_CACHE.get(cache_key)
        if cached is not None and cached[0] == mtime:
            return cached[1]
        with Database() as db:
            cached_id = db.get_setting('background_file_id', '')
            cached_mtime = db.get_setting('background_file_mtime', '')
        if cached_id and cached_mtime == mtime:
            _BACKGROUND_FILE_ID_CACHE[cache_key] = (mtime, cached_id)
            return cached_id
        _BACKGROUND_FILE_ID_CACHE.pop(cache_key, None)
    except Exception as e:
        logger.debug(f"Не удалось прочитать кэш фонового file_id (не критично): {e}")
    return None


async def _store_cached_background(bg_path: Path, file_id: str):
    """Сохраняет file_id вместе с меткой времени изменения файла - если админ
    позже заменит картинку на сервере (новый mtime), кэш сам инвалидируется и
    картинка перезальётся один раз заново."""
    try:
        from database import Database
        mtime = str(int(bg_path.stat().st_mtime))
        _BACKGROUND_FILE_ID_CACHE[str(bg_path)] = (mtime, file_id)
        with Database() as db:
            db.set_setting('background_file_id', file_id)
            db.set_setting('background_file_mtime', mtime)
    except Exception as e:
        logger.debug(f"Не удалось сохранить кэш фонового file_id (не критично): {e}")


def _extract_photo_file_id(sent_message) -> Optional[str]:
    try:
        if sent_message and getattr(sent_message, 'photo', None):
            return sent_message.photo[-1].file_id
    except Exception:
        pass
    return None


async def send_message_with_background(
    message: Message,
    text: str,
    parse_mode: str = None,
    reply_markup=None
):
    """
    Отправляет сообщение с фоновым изображением

    Args:
        message: Объект сообщения
        text: Текст сообщения
        parse_mode: Режим парсинга (Markdown, HTML)
        reply_markup: Клавиатура с кнопками

    Returns:
        Отправленное сообщение (нужно, например, чтобы затем редактировать
        его как "заглушку" - см. handlers.py: _admin_open_via_message).
    """
    if not config.USE_BACKGROUND:
        # БАГ, который это чинит: если текст содержит непарные Markdown-символы
        # (например одиночная "*" в свободном админском вводе - рассылки,
        # анонсы и т.п.), message.answer() падает с "can't parse entities" -
        # и это ПРОБРАСЫВАЛОСЬ дальше необработанным, хотя в "фоновой" ветке
        # ниже (bg_path.exists() и после) для той же ситуации давно есть
        # обработка. На проде USE_BACKGROUND чаще всего выключен (нет файла
        # фона - см. ensure_background_exists), так что именно эта ветка
        # реально работает почти всегда - без fallback тут ломались ~80 экранов
        # бота, которые используют send_message_with_background/
        # send_callback_with_background, при любом "плохом" Markdown в тексте.
        try:
            return await message.answer(text, parse_mode=parse_mode, reply_markup=reply_markup)
        except Exception as e:
            if "can't parse entities" in str(e).lower():
                logger.warning(f"Markdown не распарсился, отправляю без форматирования: {e}")
                return await message.answer(text, reply_markup=reply_markup)
            raise

    bg_path = Path(config.PARTY_BACKGROUND)

    # Проверяем существует ли файл
    if not bg_path.exists():
        logger.warning(f"Фоновое изображение не найдено: {bg_path}")
        try:
            return await message.answer(text, parse_mode=parse_mode, reply_markup=reply_markup)
        except Exception as e:
            if "can't parse entities" in str(e).lower():
                logger.warning(f"Markdown не распарсился, отправляю без форматирования: {e}")
                return await message.answer(text, reply_markup=reply_markup)
            raise

    try:
        cached_id = await _get_cached_background(bg_path)
        photo = cached_id if cached_id else FSInputFile(str(bg_path))
        sent = await message.answer_photo(
            photo=photo,
            caption=text,
            parse_mode=parse_mode,
            reply_markup=reply_markup
        )
        if not cached_id:
            new_file_id = _extract_photo_file_id(sent)
            if new_file_id:
                await _store_cached_background(bg_path, new_file_id)
        return sent
    except Exception as e:
        logger.error(f"Ошибка отправки фонового изображения: {e}")
        # Fallback: отправляем просто текст (и снова подстраховываемся от
        # "битого" Markdown - см. комментарий выше в этой же функции)
        try:
            return await message.answer(text, parse_mode=parse_mode, reply_markup=reply_markup)
        except Exception as e2:
            if "can't parse entities" in str(e2).lower():
                return await message.answer(text, reply_markup=reply_markup)
            raise


async def _edit_text_with_markdown_fallback(message, text, parse_mode, reply_markup, context_label: str):
    """Общий помощник для всех трёх веток send_callback_with_background (без
    фона / файл фона не найден / с фоном) - если edit_text падает из-за
    непарных Markdown-символов в тексте ("can't parse entities"), пробуем
    заново БЕЗ parse_mode вместо того, чтобы просто залогировать ошибку и
    оставить экран нередактированным (админ не видел вообще никакого
    результата - ни ошибки, ни нового текста).

    БАГ, который это чинит: если message на самом деле фото/видео/файл с
    подписью (например экран предпросмотра рассылки), у Telegram для него
    ДРУГОЙ метод API (edit_caption, не edit_text) - слепой вызов edit_text
    падал с "Bad Request: there is no text in the message to edit". Реальный
    случай - кнопка "✏️ Ввести заново" на предпросмотре рассылки с
    прикреплённым фото/видео."""
    is_media_message = bool(getattr(message, 'photo', None) or getattr(message, 'video', None) or getattr(message, 'document', None) or getattr(message, 'animation', None))
    try:
        if is_media_message:
            await message.edit_caption(caption=text, parse_mode=parse_mode, reply_markup=reply_markup)
        else:
            await message.edit_text(text, parse_mode=parse_mode, reply_markup=reply_markup)
    except Exception as e:
        msg = str(e).lower()
        if "not modified" in msg:
            return
        if "can't parse entities" in msg and parse_mode:
            logger.warning(f"Markdown не распарсился ({context_label}), редактирую без форматирования: {e}")
            try:
                if is_media_message:
                    await message.edit_caption(caption=text, reply_markup=reply_markup)
                else:
                    await message.edit_text(text, reply_markup=reply_markup)
                return
            except Exception as e2:
                if "not modified" in str(e2).lower():
                    return
                logger.error(f"Не удалось отредактировать даже без форматирования ({context_label}): {e2}")
                return
        logger.error(f"Ошибка редактирования сообщения ({context_label}): {e}")


async def send_callback_with_background(
    callback,
    text: str,
    parse_mode: str = None,
    reply_markup=None,
    show_alert: bool = False
):
    """
    Отправляет сообщение в ответ на callback_query с фоном

    Args:
        callback: Объект callback_query
        text: Текст сообщения
        parse_mode: Режим парсинга
        reply_markup: Клавиатура
        show_alert: Показывать ли alert
    """
    if not config.USE_BACKGROUND:
        if callback.message:
            await _edit_text_with_markdown_fallback(callback.message, text, parse_mode, reply_markup, "без фона")
        else:
            await callback.answer(text, show_alert=show_alert)
        return

    bg_path = Path(config.PARTY_BACKGROUND)

    if not bg_path.exists():
        logger.warning(f"Фоновое изображение не найдено: {bg_path}")
        if callback.message:
            await _edit_text_with_markdown_fallback(callback.message, text, parse_mode, reply_markup, "фон не найден")
        return

    try:
        if callback.message:
            # Если есть предыдущее сообщение, редактируем его. Используем кэшированный
            # file_id, если он есть - это мгновенное редактирование без перезаливки файла.
            cached_id = await _get_cached_background(bg_path)
            photo = cached_id if cached_id else FSInputFile(str(bg_path))
            edited = await callback.message.edit_media(
                media=InputMediaPhoto(media=photo, caption=text, parse_mode=parse_mode),
                reply_markup=reply_markup
            )
            if not cached_id:
                new_file_id = _extract_photo_file_id(edited)
                if new_file_id:
                    await _store_cached_background(bg_path, new_file_id)
    except Exception as e:
        if "not modified" in str(e).lower():
            # Тот же случай - контент не изменился, редактировать нечего, это не ошибка
            return
        if "can't parse entities" in str(e).lower() and parse_mode:
            # Тот же непарный Markdown, но уже в подписи к фото - пробуем ещё
            # раз тем же edit_media, просто без parse_mode, прежде чем
            # переходить к более тяжёлому fallback (новое сообщение) ниже.
            try:
                logger.warning(f"Markdown не распарсился в подписи с фоном, редактирую без форматирования: {e}")
                cached_id = await _get_cached_background(bg_path)
                photo = cached_id if cached_id else FSInputFile(str(bg_path))
                await callback.message.edit_media(
                    media=InputMediaPhoto(media=photo, caption=text),
                    reply_markup=reply_markup
                )
                return
            except Exception:
                pass
        logger.error(f"Ошибка редактирования сообщения с фоном: {e}")
        try:
            # Если редактирование не сработало по другой причине, отправляем новое сообщение
            await send_message_with_background(
                callback.message,
                text,
                parse_mode,
                reply_markup
            )
        except Exception as e2:
            logger.error(f"Ошибка отправки fallback сообщения: {e2}")


def ensure_background_exists():
    """Проверяет что фоновое изображение существует"""
    if not config.USE_BACKGROUND:
        logger.info("Использование фонового изображения отключено")
        return

    bg_path = Path(config.PARTY_BACKGROUND)

    if bg_path.exists():
        logger.info(f"✅ Фоновое изображение найдено: {bg_path}")
        return True
    else:
        logger.warning(f"❌ Фоновое изображение не найдено: {bg_path}")
        logger.warning("Выключаю USE_BACKGROUND")
        # Отключаем использование фона если его нет
        config.USE_BACKGROUND = False
        return False
