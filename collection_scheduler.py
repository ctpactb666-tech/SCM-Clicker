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
                              "Чтобы подать заявку, откройте личный чат с ботом "
                              "и нажмите «🎟 УЧАСТВОВАТЬ».")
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


async def collection_two_invitation_finish_watchdog(bot, interval_seconds=20):
    """Finish only collection №2 five minutes after its game-entry post.

    Uses persistent database time, so a Bothost restart does not reset the
    countdown. Pending receipts in a real round postpone finalization.
    """
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    while True:
        try:
            with Database() as db:
                event = db.finish_collection_two_after_invite_if_due()
                if event and event["status"] == "finished":
                    from handlers import collection_two_roster_text
                    roster = collection_two_roster_text(db)
                else:
                    roster = None
            if event and event["chat_id"] and event["topic_id"]:
                from handlers import split_roster_message
                if event["status"] == "finished":
                    message = "🏁 Сбор №2 завершён через 5 минут после входа в игру.\n\n" + roster
                else:
                    message = "🧪 Тестовый сбор №2 автоматически закрыт после приглашений в игру."
                for page in split_roster_message(message):
                    await bot.send_message(
                        event["chat_id"], page,
                        message_thread_id=event["topic_id"],
                        parse_mode=None,
                    )
                logger.info(
                    "Collection 2 auto-finished after invite in topic %s/%s",
                    event["chat_id"], event["topic_id"],
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error auto-finishing collection 2 after game invitations")
        await asyncio.sleep(interval_seconds)
