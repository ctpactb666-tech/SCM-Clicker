"""Lightweight Telegram-to-Assistant bridge.

The text chat mirror is intentionally disabled: SCM Assistant no longer
embeds a Telegram text chat. We keep only the useful automatic import of
the final SCM gathering list (dealers/sponsors/guests). This middleware must
never write ordinary group messages to the Clicker database or download
voice files.
"""
from aiogram import BaseMiddleware
from aiogram.types import Message
from models import SessionLocal
from clicker_api import _import_gather_from_text


class AssistantChatMirrorMiddleware(BaseMiddleware):
    async def __call__(self, handler, event: Message, data):
        try:
            if event.chat.type in ("group", "supergroup"):
                text = event.text or event.caption or ""
                low = text.lower()
                if "дилеры:" in low and ("спонсоры:" in low or "гости:" in low):
                    db = SessionLocal()
                    try:
                        _import_gather_from_text(db, text)
                    finally:
                        db.close()
        except Exception:
            # Никогда не ломаем основную обработку Telegram-апдейта.
            pass
        return await handler(event, data)
