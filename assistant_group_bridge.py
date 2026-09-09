"""Mirrors Telegram group/topic messages into ClickerChatMessage so that SCM
Game Assistant can show a real Telegram group/topic conversation right inside
the Android overlay, without switching to the Telegram app.

This is implemented as MIDDLEWARE, not a handler - unlike a handler, a
middleware never "consumes" the update, so all of the bot's existing group
logic (nickname topic, welcome topic, plus_points topic, moderation, etc. -
see handlers.py) keeps working exactly as before. This middleware only logs
a copy of the message and then calls through to the next handler.

Voice messages are downloaded once via bot.download() into the same
assets/uploads/voice folder that /api/upload/voice already serves, so the
Assistant's chat UI can play them back with a normal URL, no extra endpoint
needed for playback.

Only messages from group_id/topic_id combinations that a person has actually
configured in their SCM Game Assistant settings are ever surfaced by the
/api/assistant/topic/* endpoints (see clicker_api.py) - this middleware just
logs everything the bot can see; filtering by chat_id/topic_id happens at
read time.

Also auto-detects the bot's own "итоговый список" (dealers/sponsors/guests
gathering) message and imports it straight into the Assistant's "Список
сбора" tool (see clicker_api.py: _import_gather_from_text) - this is the ONE
deliberate exception to "ignore bot messages", since that's exactly the
message the moderators need picked up automatically.
"""
import os
import uuid
from aiogram import BaseMiddleware
from aiogram.types import Message

from models import SessionLocal
from clicker_api import ClickerChatMessage, VOICE_UPLOAD_DIR, _import_gather_from_text


class AssistantChatMirrorMiddleware(BaseMiddleware):
    async def __call__(self, handler, event: Message, data):
        try:
            if event.chat.type in ("group", "supergroup"):
                text = event.text or event.caption or ""
                low = text.lower()
                # Единственное намеренное исключение из "игнорируем ботов" -
                # итоговый список дилеров/спонсоров/гостей приходит именно
                # от бота, и его специально нужно ловить автоматически.
                if "дилеры:" in low and ("спонсоры:" in low or "гости:" in low):
                    await self._import_gather(text)
                if event.from_user and not event.from_user.is_bot:
                    await self._mirror(event, data.get("bot"))
        except Exception:
            # Никогда не роняем обработку апдейта из-за побочного
            # зеркалирования - остальной бот должен работать как раньше,
            # даже если тут что-то пошло не так.
            pass
        return await handler(event, data)

    async def _import_gather(self, text):
        db = SessionLocal()
        try:
            _import_gather_from_text(db, text)
        except Exception:
            pass
        finally:
            db.close()

    async def _mirror(self, message: Message, bot):
        text = message.text or message.caption or ""
        attachment_url = None
        if message.voice and bot:
            try:
                os.makedirs(VOICE_UPLOAD_DIR, exist_ok=True)
                fname = f"{uuid.uuid4().hex}.oga"
                fpath = os.path.join(VOICE_UPLOAD_DIR, fname)
                await bot.download(message.voice, destination=fpath)
                attachment_url = f"/assets/uploads/voice/{fname}"
            except Exception:
                attachment_url = None
        if not text and not attachment_url:
            return
        db = SessionLocal()
        try:
            db.add(ClickerChatMessage(
                user_id=message.from_user.id,
                text=text,
                source="telegram",
                telegram_message_id=message.message_id,
                telegram_chat_id=message.chat.id,
                telegram_main_message_id=message.message_thread_id,
                author_name=message.from_user.full_name,
                author_username=message.from_user.username,
                attachment_url=attachment_url,
            ))
            db.commit()
        finally:
            db.close()
