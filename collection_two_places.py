"""Keep the public available-places message of collection #2 current.

One application reserves ONE dealer or sponsor place, regardless of
how many tickets or diamonds the applicant selected. Collection #1 has its
own message and settings and is never touched here.
"""
import asyncio
import json
import logging

from database import Database

log = logging.getLogger("scm.collection_two_places")
_lock = asyncio.Lock()


def format_collection_two_places(snapshot):
    """Generate public, private-data-free status for the second topic."""
    if not snapshot or snapshot["status"] != "open":
        return None
    lines = ["📊 СВОБОДНЫЕ МЕСТА SCM PARTY — СБОР №2", ""]
    for key, emoji, title in (("donat", "🎟", "Дилеры"), ("ruby", "💎", "Спонсоры")):
        places = snapshot[key]
        if places["limit"] <= 0:
            continue
        lines.append(
            f"{emoji} {title}: подтверждено {places['confirmed']}, "
            f"ожидают проверки {places['waiting']}, "
            f"занято {places['occupied']}/{places['limit']} "
            f"(свободно {places['free']})"
        )
        if key == "donat":
            tickets = snapshot["tickets"]
            lines.append(
                f"🎫 Билеты: подтверждено {tickets['confirmed']}, "
                f"зарезервировано {tickets['waiting']}, "
                f"занято {tickets['occupied']}/{tickets['limit']} "
                f"(осталось {tickets['free']})"
            )
        else:
            diamonds = snapshot["diamonds"]
            lines.append(
                f"💎 Алмазы: заявлено {diamonds['declared']}, "
                f"подтверждено {diamonds['confirmed']}"
            )
    guests = snapshot["guest"]
    if guests["limit"] > 0:
        lines.append(
            f"🎲 Гости: подтверждено {guests['confirmed']}/{guests['limit']}, "
            f"ожидают {guests['candidates']}, "
            f"свободно {guests['free']}"
        )
    lines.extend(("", "Одно место дилера или спонсора резервируется сразу "
                  "при подаче заявки. Количество алмазов не увеличивает число мест."))
    return "\n".join(lines)


async def refresh_collection_two_places(bot):
    """Best-effort publication. Never roll back an already committed application.

    Edit the previous message in place to avoid chat spam. Fall back to
    post-new-then-delete-old if the old Telegram message no longer exists.
    The old reference is always saved AFTER Telegram confirms the new post.
    """
    try:
        async with _lock:
            with Database() as db:
                snapshot = db.get_collection_two_places()
                if snapshot is None:
                    return False
                chat_id, topic_id = snapshot["chat_id"], snapshot["topic_id"]
                if not chat_id or not topic_id:
                    return False
                key = f"collection_two_places_post_{snapshot['slot_id']}"
                raw = db.get_setting(key, "")
                try:
                    previous = json.loads(raw) if raw else {}
                    if not isinstance(previous, dict):
                        previous = {}
                except (TypeError, ValueError):
                    previous = {}
            text = format_collection_two_places(snapshot)
            old_chat = previous.get("chat")
            old_msg = previous.get("message")
            if text is None:
                if old_chat and old_msg:
                    try:
                        await asyncio.wait_for(bot.delete_message(int(old_chat), int(old_msg)), timeout=12)
                    except Exception:
                        log.warning("Failed removing closed collection-two places message", exc_info=True)
                        return False
                    with Database() as db:
                        db.set_setting(key, "")
                return True

            if old_chat == chat_id and old_msg:
                try:
                    await asyncio.wait_for(bot.edit_message_text(
                        text, chat_id=int(chat_id), message_id=int(old_msg),
                        parse_mode=None), timeout=12)
                    return True
                except Exception as exc:
                    # Telegram rejects an edit when nothing changed; that's fine.
                    if "message is not modified" in str(exc).lower():
                        return True
                    log.warning("Collection-two places edit failed, publishing replacement: %s", exc)
            sent = await asyncio.wait_for(bot.send_message(
                int(chat_id), text, message_thread_id=int(topic_id),
                parse_mode=None), timeout=12)
            with Database() as db:
                db.set_setting(key, json.dumps({
                    "chat": int(chat_id), "message": int(sent.message_id),
                    "topic": int(topic_id)
                }))
            if old_chat and old_msg:
                try:
                    await asyncio.wait_for(bot.delete_message(int(old_chat), int(old_msg)), timeout=12)
                except Exception:
                    log.warning("Previous collection-two places post could not be removed", exc_info=True)
            return True
    except Exception:
        log.exception("Collection-two places publication failed; data was not altered")
        return False
