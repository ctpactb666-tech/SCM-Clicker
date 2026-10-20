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


# While collection registration is open, its start snapshot may still be
# empty. Periodic snapshots protect applications and reviewed receipts added
# after launch. They use the SAME slot-scoped backup/restore implementation.
async def collection_backup_watchdog(interval_seconds=900):
    """Refresh active collection snapshots every 15 minutes, independently.

    On restart an active collection is checked immediately; a snapshot from
    the last interval is reused to avoid unnecessary near-duplicates.
    Non-open collections are not modified. Failures are logged and retried.
    """
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    from datetime import timedelta
    from models import Backup
    from collection_backups import SLOT_PREFIXES
    while True:
        try:
            current = datetime.now()
            with Database() as db:
                for number in (1, 2):
                    active = (
                        db.get_setting("collection_open", "0") == "1"
                        if number == 1 else bool(
                            (slot := db.get_collection_slot(2))
                            and slot.status == "open"
                        )
                    )
                    if not active:
                        continue
                    latest = db.get_named_collection_backups(number, limit=1)
                    if (latest and latest[0].created_at
                            and current - latest[0].created_at
                            < timedelta(seconds=interval_seconds)):
                        continue
                    db.create_collection_backup(number, "Автосохранение")
                    logger.info("Created periodic snapshot for collection #%s", number)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error creating periodic Party collection snapshots")
        await asyncio.sleep(interval_seconds)
