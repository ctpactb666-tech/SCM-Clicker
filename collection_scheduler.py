"""Background scheduler for the independently configured second collection."""

import asyncio
import logging
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from config import config
from database import Database
from db_offload import run_background_db


def _expire_primary_drafts():
    with Database() as db:
        return db.expire_primary_payment_drafts()


def _expire_second_drafts():
    with Database() as db:
        return db.expire_unsubmitted_collection_two()


def _auto_open_second(local_now):
    with Database() as db:
        return db.auto_open_collection_two_if_due(local_now)


def _invitation_due(raw, now):
    # Advisory read only. The finalizer rechecks everything under its write lock.
    if not isinstance(raw, str):
        return False
    posted = datetime.fromisoformat(raw)
    if posted.tzinfo is None:
        raise ValueError("Время приглашения без часового пояса")
    return now >= posted + timedelta(seconds=300)


def _finish_primary_after_invite():
    from models import Settings
    now = datetime.now(timezone.utc)
    with Database() as db:
        keys = ("collection_open", "collection_1_game_invitation",
                "collection_1_collector_round_token",
                "collection_1_game_invite_published_token")
        values = dict(db.db.query(Settings.key, Settings.value)
                      .filter(Settings.key.in_(keys)).all())
        if values.get("collection_open") != "1":
            return None
        batch = json.loads(values.get("collection_1_game_invitation") or "{}")
        token = values.get("collection_1_collector_round_token")
        if (not isinstance(batch, dict) or not token or batch.get("token") != token
                or values.get("collection_1_game_invite_published_token") != token
                or not _invitation_due(batch.get("posted_at"), now)):
            return None
    # Fresh session: SQLite BEGIN IMMEDIATE must not inherit a read transaction.
    with Database() as db:
        return db.finish_primary_after_invite_if_due(now=now)


def _finish_second_after_invite():
    from models import CollectionSlot
    now = datetime.now(timezone.utc)
    with Database() as db:
        row = (db.db.query(CollectionSlot.status, CollectionSlot.settings_json)
               .filter_by(slot_number=2).first())
        if row is None or row.status != "open":
            return None
        settings = json.loads(row.settings_json or "{}")
        if not isinstance(settings, dict):
            raise ValueError("Повреждены настройки второго сбора")
        batch = settings.get("game_invitation")
        if (not isinstance(batch, dict) or not batch.get("group_message_id")
                or not _invitation_due(batch.get("group_posted_at"), now)):
            return None
    with Database() as db:
        return db.finish_collection_two_after_invite_if_due(now=now)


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
            expired_primary = await run_background_db(_expire_primary_drafts)
            if expired_primary:
                from handlers import update_party_slots_message
                await update_party_slots_message(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Ошибка очистки просроченных заявок сбора №1")
        # Expire empty unpaid applications even without a Telegram callback.
        # Receipt submission also validates the deadline under a DB lock.
        try:
            expired = await run_background_db(_expire_second_drafts)
            if expired["entries"] or expired["topups"]:
                logger.info(
                    "Сбор №2: истекли сроки чека, заявок=%s, докупок=%s",
                    expired["entries"], expired["topups"],
                )
                from handlers import update_collection_two_slots_message
                try:
                    await update_collection_two_slots_message(bot)
                except Exception:
                    logger.exception("Не удалось обновить список после истечения заявок №2")
                for profile_id in sorted({abs(uid) for uid in expired["profiles"]}):
                    try:
                        await bot.send_message(
                            abs(profile_id),
                            "⌛ Сбор №2: 5 минут на отправку чека истекли. "
                            "Ваша заявка аннулирована; место и билеты не занимались. "
                            "Если сбор ещё открыт, вы можете записаться заново. "
                            "Если оплата уже сделана, обратитесь к администратору."
                        )
                    except Exception:
                        logger.warning(
                            "Не доставлено уведомление об истечении чека №2: %s",
                            profile_id, exc_info=True,
                        )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Ошибка автоматической отмены заявок №2 без чека")
        try:
            local_now = datetime.now(ZoneInfo(config.BOT_TIMEZONE))
            opened_topic = await run_background_db(_auto_open_second, local_now)
            if opened_topic is not None:
                chat_id, topic_id = opened_topic
                logger.info(
                    "Auto-opened collection 2 at %s (%s), topic %s/%s",
                    local_now.isoformat(), config.BOT_TIMEZONE, chat_id, topic_id,
                )
                try:
                    from handlers import update_collection_two_slots_message
                    await update_collection_two_slots_message(bot)
                except Exception:
                    logger.exception("Unable to publish second collection availability after auto-open")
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
        try:
            await primary_invitation_finish_once(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error checking primary game invitation finalization")
        try:
            await collection_two_invitation_finish_once(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error checking collection 2 game invitation finalization")
        await asyncio.sleep(interval_seconds)


async def primary_invitation_finish_once(bot):
    """Resume first-round completion after restart; score/cleanup commits before Telegram."""
    event = await run_background_db(_finish_primary_after_invite)
    if not isinstance(event, dict) or event.get("status") not in ("finished", "closed"):
        return
    from handlers import update_party_slots_message
    try:
        await update_party_slots_message(bot)
    except Exception:
        logger.exception("Unable to refresh collection 1 board after auto-finish")
    logger.info("Primary auto-finish: credited %s participants", event["ratings_credited"])
    if event.get("chat_id"):
        await bot.send_message(
            event["chat_id"],
            ("🏁 Сбор №1 завершён! Спасибо за участие в SCM Party!"
             if event["status"] == "finished" else "🧪 Тестовый сбор №1 закрыт."),
            message_thread_id=event.get("topic_id"), parse_mode=None,
        )


async def collection_two_invitation_finish_once(bot):
    """One restart-safe finalization check after a second-collection game invite."""
    try:
        event = await run_background_db(_finish_second_after_invite)
        if not isinstance(event, dict) or event.get("status") not in ("finished", "closed"):
            return
        # A timed finish must withdraw its public recruitment message
        # immediately, even if no new Telegram callback arrives.
        try:
            from handlers import update_collection_two_slots_message, refresh_scm_main_announcement
            await update_collection_two_slots_message(bot)
        except Exception:
            logger.exception("Unable to refresh collection 2 board after auto-finish")
        try:
            from handlers import refresh_scm_main_announcement
            await refresh_scm_main_announcement(bot)
        except Exception:
            logger.exception("Unable to refresh SCM main chat after collection-2 auto-finish")
        if event and event["chat_id"] and event["topic_id"]:
            # Like collection №1: a brief game-over notice, not an empty
            # final roster. The database has already archived and cleared
            # the round as part of finish_collection_two_after_invite_if_due.
            if event["status"] == "finished":
                message = (
                    "🏁 Игра окончена!\n\n"
                    "Сбор №2 автоматически закрыт. Спасибо всем за участие, "
                    "увидимся на следующей SCM Party! 🎉"
                )
            else:
                message = "🧪 Тестовый сбор №2 автоматически закрыт после приглашений в игру."
            await bot.send_message(
                event["chat_id"], message,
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


async def collection_backup_watchdog(interval_seconds=900):
    """Keep distinct recoverable snapshots of both open rounds every 15 min.

    No-op for closed rounds. Identical snapshots are discarded so an unchanged
    collection cannot exhaust the Bothost database. A failure in one slot
    never prevents the other slot's backup from being attempted.
    """
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    from datetime import timedelta
    from models import Backup

    def backup_one_slot(slot_number):
        # A backup may serialize the entire round. Keep it out of the loop.
        # All checks, snapshot creation and deduplication remain in one DB session.
        with Database() as db:
            if slot_number == 1:
                is_open = db._primary_live_setting("collection_open", "0") == "1"
            else:
                second = db.get_collection_slot(2)
                is_open = second is not None and second.status == "open"
            if not is_open:
                return None
            now = datetime.now()
            prefix = f"Сбор №{slot_number} — Автосохранение"
            latest = (db.db.query(Backup.id, Backup.created_at)
                      .filter(Backup.label.like(prefix + "%"))
                      .order_by(Backup.created_at.desc(), Backup.id.desc())
                      .first())
            if latest and latest.created_at and now - latest.created_at < timedelta(seconds=interval_seconds):
                return None
            # Avoid transferring a potentially large snapshot when no backup is due.
            before_json = (db.db.query(Backup.data_json)
                           .filter(Backup.id == latest.id).scalar()) if latest else None
            timestamp = now.strftime("%d.%m.%Y %H:%M")
            if slot_number == 1:
                snapshot = db.create_backup(f"{prefix} {timestamp}")
            else:
                snapshot = db.create_collection_two_backup(
                    label=f"Автосохранение {timestamp}"
                )
            if before_json == snapshot.data_json:
                db.db.delete(snapshot)
                db.db.commit()
                return None
            return snapshot.id

    while True:
        for slot_number in (1, 2):
            try:
                backup_id = await run_background_db(backup_one_slot, slot_number)
                if backup_id is not None:
                    logger.info("Автосохранение сбора №%s: снимок #%s",
                                slot_number, backup_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Не удалось автоматически сохранить сбор №%s", slot_number)
        await asyncio.sleep(interval_seconds)
