"""Voice-radio room API for SCM Game Assistant.

Kept in a separate module so the deployed bot can add the room API without
rewriting the large clicker_api.py file. Rooms are Telegram forum topics and
are voice-only from the Assistant point of view: no text chat is exposed here.
"""

import json
import time

from aiohttp import web

import clicker_api as cap


ASSISTANT_RADIO_ROOMS_KEY = "assistant_radio_rooms"


def _json(data, status=200):
    return web.json_response(data, status=status)


def _rooms(db):
    raw = cap.setting(db, ASSISTANT_RADIO_ROOMS_KEY, "[]")
    try:
        items = json.loads(raw) if raw else []
    except Exception:
        items = []
    if not isinstance(items, list):
        items = []

    base = str(cap.setting(db, "assistant_group_id", "") or "").strip()
    result = []
    if base:
        result.append({
            "id": "main",
            "name": "Основной канал",
            "chat_id": base,
            "topic_id": None,
            "access": "all",
            "icon": "👑",
            "system": True,
        })

    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            chat_id = str(item.get("chat_id") or base).strip()
            topic_id = int(item.get("topic_id") or 0)
        except (TypeError, ValueError):
            continue
        if not chat_id or topic_id <= 0:
            continue
        result.append({
            "id": str(item.get("id") or f"topic:{topic_id}"),
            "name": str(item.get("name") or f"Комната {topic_id}")[:30],
            "chat_id": chat_id,
            "topic_id": topic_id,
            "access": "admins" if str(item.get("access", "all")) == "admins" else "all",
            "icon": str(item.get("icon") or "👥")[:4],
            "system": False,
        })
    return result


def _save(db, items):
    row = db.query(cap.ClickerSetting).filter_by(key=ASSISTANT_RADIO_ROOMS_KEY).first()
    value = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
    if row:
        row.value = value
    else:
        db.add(cap.ClickerSetting(key=ASSISTANT_RADIO_ROOMS_KEY, value=value))
    db.commit()


async def radio_rooms(request: web.Request):
    uid, _ = cap.auth(request)
    db = cap.SessionLocal()
    try:
        admin = cap.is_admin(db, uid)
        now = time.time()
        result = []
        for room in _rooms(db):
            key = cap.radio_key(int(room["chat_id"]), room.get("topic_id"))
            presence = cap.RADIO_PRESENCE.get(key, {})
            online = sum(
                1 for value in presence.values()
                if now - value.get("last_seen", 0) < cap.RADIO_PRESENCE_STALE_SEC
            )
            result.append({**room, "online": online})
        if not admin:
            result = [room for room in result if room.get("access") != "admins"]
        return _json({"rooms": result, "is_admin": admin})
    finally:
        db.close()


async def radio_room_create(request: web.Request):
    uid, _ = cap.auth(request)
    db = cap.SessionLocal()
    try:
        if not cap.is_admin(db, uid):
            return _json({"error": "Только администратор может создавать комнаты"}, 403)
        try:
            data = await request.json()
        except Exception:
            return _json({"error": "Некорректный JSON"}, 400)

        name = str(data.get("name") or "").strip()[:30]
        if not name:
            return _json({"error": "Название комнаты обязательно"}, 400)
        access = "admins" if str(data.get("access", "all")) == "admins" else "all"

        group_id = str(cap.setting(db, "assistant_group_id", "") or "").strip()
        if not group_id:
            return _json({"error": "Сначала настройте основную группу SCM в настройках ассистента"}, 400)
        try:
            chat_id = int(group_id)
        except (TypeError, ValueError):
            return _json({"error": "Некорректный ID основной группы"}, 400)

        bot = request.app.get("bot")
        if bot is None:
            return _json({"error": "Бот ещё не готов, попробуйте позже"}, 503)
        try:
            topic = await bot.create_forum_topic(chat_id=chat_id, name=name)
        except Exception as exc:
            return _json({"error": f"Не удалось создать комнату Telegram: {exc}"}, 502)

        topic_id = int(getattr(topic, "message_thread_id", 0) or 0)
        if topic_id <= 0:
            return _json({"error": "Telegram не вернул ID комнаты"}, 502)

        raw = cap.setting(db, ASSISTANT_RADIO_ROOMS_KEY, "[]")
        try:
            items = json.loads(raw) if raw else []
        except Exception:
            items = []
        if not isinstance(items, list):
            items = []

        room = {
            "id": f"topic:{topic_id}",
            "name": name,
            "chat_id": str(chat_id),
            "topic_id": topic_id,
            "access": access,
            "icon": str(data.get("icon") or "👥")[:4],
        }
        items.append(room)
        _save(db, items)
        return _json({"ok": True, "room": room})
    finally:
        db.close()


async def radio_room_delete(request: web.Request):
    uid, _ = cap.auth(request)
    db = cap.SessionLocal()
    try:
        if not cap.is_admin(db, uid):
            return _json({"error": "Только администратор может удалять комнаты"}, 403)
        try:
            data = await request.json()
        except Exception:
            return _json({"error": "Некорректный JSON"}, 400)

        room_id = str(data.get("id") or "").strip()
        if not room_id or room_id == "main":
            return _json({"error": "Основную комнату удалить нельзя"}, 400)

        raw = cap.setting(db, ASSISTANT_RADIO_ROOMS_KEY, "[]")
        try:
            items = json.loads(raw) if raw else []
        except Exception:
            items = []
        if not isinstance(items, list):
            items = []

        target = next((item for item in items if str(item.get("id")) == room_id), None)
        if target is None:
            return _json({"error": "Комната не найдена"}, 404)

        # Remove it from the Assistant room registry first. Telegram topic
        # deletion is best-effort because Telegram can reject it when the bot
        # lacks forum-management permission; the voice room must not remain
        # selectable in the Assistant in either case.
        items = [item for item in items if str(item.get("id")) != room_id]
        _save(db, items)

        bot = request.app.get("bot")
        if bot is not None:
            try:
                await bot.delete_forum_topic(
                    chat_id=int(target.get("chat_id")),
                    message_thread_id=int(target.get("topic_id")),
                )
            except Exception:
                pass

        return _json({"ok": True})
    finally:
        db.close()


def install_radio_rooms_api(app: web.Application):
    """Mount the voice-room endpoints on the already-created SCM API app."""
    app.router.add_get("/api/assistant/radio/rooms", radio_rooms)
    app.router.add_post("/api/admin/assistant/radio/rooms", radio_room_create)
    app.router.add_post("/api/admin/assistant/radio/rooms/delete", radio_room_delete)
    return app
