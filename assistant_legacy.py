"""Compatibility API for the original SCM Assistant Android client."""

import os
import secrets
import time
from datetime import datetime, timedelta

from aiohttp import web
from aiogram.types import FSInputFile

import clicker_api as cap
from config import config
from models import AssistantPairing, SessionLocal, Participant

PAIRING_TTL_SECONDS = 300


def _json(data, status=200):
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


def _group_id(db):
    return str(cap.setting(db, "assistant_group_id", "") or "").strip() or str(getattr(config, "REQUIRED_CHAT_ID", "") or "").strip()


def _target(data, db):
    data = data or {}
    chat_id = str(data.get("chat_id") or data.get("room_id") or _group_id(db)).strip()
    topic_raw = data.get("topic_id")
    room_id = str(data.get("room_id") or "").strip()
    if room_id:
        try:
            from assistant_radio_rooms import _rooms
            room = next((x for x in _rooms(db) if str(x.get("id")) == room_id), None)
            if room:
                chat_id = str(room.get("chat_id") or chat_id)
                topic_raw = room.get("topic_id")
        except Exception:
            pass
    try:
        topic_id = int(topic_raw) if topic_raw not in (None, "", 0, "0") else 0
    except (TypeError, ValueError):
        topic_id = 0
    return chat_id, (topic_id or None)


async def legacy_pair_create(request: web.Request):
    nonce = (request.query.get("nonce") or "").strip()
    if len(nonce) < 24:
        nonce = secrets.token_urlsafe(32)
    expires_at = datetime.utcnow() + timedelta(seconds=PAIRING_TTL_SECONDS)
    db = SessionLocal()
    try:
        db.add(AssistantPairing(nonce=nonce, expires_at=expires_at))
        db.commit()
        return _json({"ok": True, "nonce": nonce, "expires_in": PAIRING_TTL_SECONDS})
    except Exception as exc:
        db.rollback()
        return _json({"ok": False, "error": f"Не удалось создать код подключения: {exc}"}, 500)
    finally:
        db.close()


async def legacy_config(request: web.Request):
    uid, _ = cap.auth(request)
    db = SessionLocal()
    try:
        participant = db.query(Participant).filter_by(user_id=int(uid)).first()
        return _json({"ok": True, "group_id": _group_id(db), "is_admin": cap.is_admin(db, int(uid)), "user_id": str(uid), "participant": participant is not None, "new_api_url": str(os.getenv("ASSISTANT_NEW_API_URL", "")).strip()})
    finally:
        db.close()


async def legacy_radio_start(request: web.Request):
    uid, _ = cap.auth(request)
    try:
        data = await request.json()
    except Exception:
        data = {}
    db = SessionLocal()
    try:
        chat_id, topic_id = _target(data, db)
        if not chat_id:
            return _json({"ok": False, "error": "Основная группа SCM не настроена"}, 400)
        key = cap.radio_key(int(chat_id), topic_id)
        cap.RADIO_PRESENCE.setdefault(key, {})[int(uid)] = {"last_seen": time.time(), "speaking": True}
        return _json({"ok": True, "chat_id": chat_id, "room_id": chat_id, "topic_id": topic_id, "user_id": str(uid)})
    finally:
        db.close()


async def legacy_radio_stop(request: web.Request):
    uid, _ = cap.auth(request)
    try:
        data = await request.json()
    except Exception:
        data = {}
    db = SessionLocal()
    try:
        chat_id, topic_id = _target(data, db)
        if chat_id:
            presence = cap.RADIO_PRESENCE.get(cap.radio_key(int(chat_id), topic_id), {})
            if int(uid) in presence:
                presence[int(uid)]["last_seen"] = time.time()
                presence[int(uid)]["speaking"] = False
        return _json({"ok": True})
    finally:
        db.close()


async def legacy_presence(request: web.Request):
    uid, _ = cap.auth(request)
    chat_id = str(request.query.get("chat_id") or request.query.get("room_id") or "").strip()
    try:
        topic_id = int(request.query.get("topic_id")) if request.query.get("topic_id") else None
    except (TypeError, ValueError):
        topic_id = None
    if not chat_id:
        return _json({"ok": False, "error": "chat_id обязателен"}, 400)
    key = cap.radio_key(int(chat_id), topic_id)
    now = time.time()
    db = SessionLocal()
    try:
        users = []
        for user_id, value in list(cap.RADIO_PRESENCE.get(key, {}).items()):
            if now - value.get("last_seen", 0) >= cap.RADIO_PRESENCE_STALE_SEC:
                continue
            p = db.query(Participant).filter_by(user_id=int(user_id)).first()
            name = (getattr(p, "name", "") or getattr(p, "username", "") or f"Пользователь {user_id}") if p else f"Пользователь {user_id}"
            users.append({"user_id": str(user_id), "name": str(name), "speaking": bool(value.get("speaking", False)), "blocked": False, "role_label": "👤 Пользователь"})
        return _json({"ok": True, "users": users, "speakers": [u["user_id"] for u in users if u["speaking"]], "blocked_users": []})
    finally:
        db.close()


async def legacy_send_voice(request: web.Request):
    uid, _ = cap.auth(request)
    chat_id = str(request.query.get("chat_id") or request.query.get("room_id") or "").strip()
    topic_raw = request.query.get("topic_id")
    try:
        topic_id = int(topic_raw) if topic_raw else None
    except (TypeError, ValueError):
        topic_id = None
    if not chat_id:
        db = SessionLocal()
        try:
            chat_id, topic_id = _target({}, db)
        finally:
            db.close()
    if not chat_id:
        return _json({"ok": False, "error": "chat_id обязателен"}, 400)
    reader = await request.multipart()
    field = await reader.next()
    if field is None or field.name != "file":
        return _json({"ok": False, "error": "Файл голосовой передачи не найден"}, 400)
    os.makedirs("data/assistant_voice", exist_ok=True)
    safe_name = os.path.basename(field.filename or f"radio_{uid}_{int(time.time())}.m4a")
    path = os.path.join("data/assistant_voice", f"{int(uid)}_{int(time.time()*1000)}_{safe_name}")
    try:
        with open(path, "wb") as out:
            while True:
                chunk = await field.read_chunk()
                if not chunk:
                    break
                out.write(chunk)
        bot = request.app.get("bot")
        if bot is None:
            return _json({"ok": False, "error": "Бот ещё не готов"}, 503)
        kwargs = {"chat_id": int(chat_id), "voice": FSInputFile(path)}
        if topic_id:
            kwargs["message_thread_id"] = topic_id
        await bot.send_voice(**kwargs)
        return _json({"ok": True})
    except Exception as exc:
        return _json({"ok": False, "error": f"Не удалось передать голос: {exc}"}, 502)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def install_legacy_assistant_api(app: web.Application):
    app.router.add_get("/api/assistant/pair/create", legacy_pair_create)
    app.router.add_get("/api/assistant/config", legacy_config)
    app.router.add_post("/api/assistant/radio/start", legacy_radio_start)
    app.router.add_post("/api/assistant/radio/stop", legacy_radio_stop)
    app.router.add_get("/api/assistant/radio/presence", legacy_presence)
    app.router.add_post("/api/assistant/topic/send_voice", legacy_send_voice)
    return app
