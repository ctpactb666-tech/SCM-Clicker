"""Background scheduler for the independently configured second collection."""

import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from config import config
from database import Database

logger = logging.getLogger(__name__)


async def collection_two_auto_open_watchdog(bot, interval_seconds=20):
    """Check the configured local minute; open prepared slot 2 only once a day.

    No catch-up opening after downtime. A prepared slot must have a valid topic
    and tariffs; an already open, finished or closed slot is never changed.
    """
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    while True:
        try:
            local_now = datetime.now(ZoneInfo(config.BOT_TIMEZONE))
            with Database() as db:
                opened_topic = db.auto_open_collection_two_if_due(local_now)
                announcement = db.get_collection_two_announcement() if opened_topic else ""
                start_time = db.get_collection_two_time() if opened_topic else None
            if opened_topic is not None:
                chat_id, topic_id = opened_topic
                logger.info(
                    "Auto-opened collection 2 at %s (%s), topic %s/%s",
                    local_now.isoformat(), config.BOT_TIMEZONE, chat_id, topic_id,
                )
                try:
                    await bot.send_message(
                        chat_id=chat_id,
                        message_thread_id=topic_id,
                        text=("🔵 Сбор №2 открыт! 🎟\n"
                              + (f"🕒 Начало: {start_time} ({config.BOT_TIMEZONE})\n" if start_time else "")
                              + (announcement[:3000] + "\n\n" if announcement else "")
                              + "Чтобы подать заявку, откройте личный чат с ботом "
                                "и нажмите «🎟 УЧАСТВОВАТЬ»."),
                        parse_mode=None,
                    )
                except Exception:
                    logger.exception(
                        "Collection 2 opened, but announcement failed for %s/%s",
                        chat_id, topic_id,
                    )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error checking scheduled opening of collection 2")
        await asyncio.sleep(interval_seconds)
