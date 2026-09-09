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
import asyncio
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
                    # Media downloads are deliberately detached from the main
                    # update path. A large video/photo must never make the bot
                    # wait on Telegram file download before processing the next
                    # button/message. The task has its own exception boundary.
                    asyncio.create_task(self._mirror(event, data.get("bot")))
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
        if bot:
            media = None
            ext = ''
            if message.voice:
                media = message.voice; ext = '.oga'
            elif message.document:
                media = message.document; ext = os.path.splitext(message.document.file_name or '')[1].lower()
            elif message.video:
                media = message.video; ext = '.mp4'
            elif message.animation:
                media = message.animation; ext = '.mp4'
            elif message.photo:
                media = message.photo[-1]; ext = '.jpg'
            if media is not None:
                try:
                    base_dir = VOICE_UPLOAD_DIR if message.voice else os.path.join(os.path.dirname(VOICE_UPLOAD_DIR),'assistant_files')
                    os.makedirs(base_dir, exist_ok=True)
                    fname = f"{uuid.uuid4().hex}{ext or '.bin'}"
                    fpath = os.path.join(base_dir, fname)
                    await bot.download(media, destination=fpath)
                    subdir = 'voice' if message.voice else 'assistant_files'
                    attachment_url = f"/assets/uploads/{subdir}/{fname}"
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
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
