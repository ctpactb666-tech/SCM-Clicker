"""Text-only Telegram response compatibility for SCM Party.

The optional photo background was retired. Keep the public wrapper names because
SCM menus call them, and preserve Markdown and media-caption fallbacks.
"""

import logging
from aiogram.types import Message

logger = logging.getLogger(__name__)


async def send_message_with_background(
    message: Message,
    text: str,
    parse_mode: str = None,
    reply_markup=None,
):
    """Send ordinary text. The legacy API name is retained for SCM handlers."""
    try:
        return await message.answer(
            text, parse_mode=parse_mode, reply_markup=reply_markup,
        )
    except Exception as error:
        if "can't parse entities" in str(error).lower() and parse_mode:
            logger.warning("Markdown не распарсился, отправляю текст без разметки: %s", error)
            return await message.answer(text, reply_markup=reply_markup)
        raise


async def _edit_text_with_markdown_fallback(message, text, parse_mode, reply_markup, context_label: str):
    """Edit text (or existing media caption) without the retired photo overlay."""
    media = any(getattr(message, attr, None) for attr in ('photo', 'video', 'document', 'animation'))

    async def edit(mode):
        if media:
            return await message.edit_caption(
                caption=text, parse_mode=mode, reply_markup=reply_markup,
            )
        return await message.edit_text(
            text, parse_mode=mode, reply_markup=reply_markup,
        )

    try:
        await edit(parse_mode)
    except Exception as error:
        reason = str(error).lower()
        if "not modified" in reason:
            return
        if "can't parse entities" in reason and parse_mode:
            logger.warning("Markdown не распарсился (%s), повторяю без форматирования: %s", context_label, error)
            try:
                await edit(None)
            except Exception as retry_error:
                if "not modified" not in str(retry_error).lower():
                    logger.error("Не удалось изменить сообщение (%s): %s", context_label, retry_error)
            return
        logger.error("Не удалось изменить сообщение (%s): %s", context_label, error)


async def send_callback_with_background(
    callback,
    text: str,
    parse_mode: str = None,
    reply_markup=None,
    show_alert: bool = False,
):
    """Update Telegram callback text; no file lookup or photo upload."""
    if callback.message:
        await _edit_text_with_markdown_fallback(
            callback.message, text, parse_mode, reply_markup, "обычное сообщение",
        )
    else:
        await callback.answer(text, show_alert=show_alert)
