"""Low-latency PCM voice transport for SCM Game Assistant.

Telegram is used only for identity/pairing. Voice itself travels through the
SCM Clicker web process so the Android Assistant can work as a real push-to-talk
radio without exposing text chat.
"""

import asyncio
import json
import time
from collections import defaultdict

from aiohttp import web, WSMsgType

import clicker_api as cap


VOICE_SAMPLE_RATE = 16000
VOICE_CHANNELS = 1
VOICE_SAMPLE_WIDTH = 2  # signed 16-bit PCM
VOICE_MAX_FRAME = 4096
VOICE_PRESENCE_TTL = 8

_clients = defaultdict(set)
_last_seen = {}


def _json(data, status=200):
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


def _room_for_user(db, uid, room_id):
    # Reuse the same room registry and access rules as the room list endpoint.
    from assistant_radio_rooms import _rooms
    room = next((x for x in _rooms(db) if str(x.get("id")) == room_id), None)
    if room is None:
        return None
    if room.get("access") == "admins" and not cap.is_admin(db, uid):
        return None
    return room


def _key(room):
    return f"{room.get('chat_id')}:{room.get('topic_id') or 0}"


def _presence_count(room_key):
    now = time.time()
    return sum(1 for key, ts in _last_seen.items() if key[0] == room_key and now - ts < VOICE_PRESENCE_TTL)


async def voice_stream(request: web.Request):
    auth = cap.auth(request)
    if not auth:
        return _json({"error": "Необходима авторизация SCM"}, 401)
    uid, _ = auth
    room_id = str(request.match_info.get("room_id") or "").strip()
    if not room_id:
        return _json({"error": "Комната не указана"}, 400)

    db = cap.SessionLocal()
    try:
        room = _room_for_user(db, uid, room_id)
    finally:
        db.close()
    if room is None:
        return _json({"error": "Комната недоступна"}, 403)

    ws = web.WebSocketResponse(max_msg_size=VOICE_MAX_FRAME)
    await ws.prepare(request)
    room_key = _key(room)
    clients = _clients[room_key]
    clients.add(ws)
    presence_key = (room_key, int(uid))
    _last_seen[presence_key] = time.time()

    try:
        await ws.send_json({
            "type": "ready",
            "sample_rate": VOICE_SAMPLE_RATE,
            "channels": VOICE_CHANNELS,
            "format": "pcm_s16le",
            "presence": _presence_count(room_key),
        })
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                payload = msg.data
                if not payload or len(payload) > VOICE_MAX_FRAME:
                    continue
                _last_seen[presence_key] = time.time()
                # Broadcast only to other listeners; the sender does not hear
                # its own microphone stream and therefore avoids local echo.
                stale = []
                for peer in tuple(clients):
                    if peer is ws or peer.closed:
                        if peer.closed:
                            stale.append(peer)
                        continue
                    try:
                        await peer.send_bytes(payload)
                    except Exception:
                        stale.append(peer)
                for peer in stale:
                    clients.discard(peer)
            elif msg.type == WSMsgType.TEXT:
                try:
                    command = json.loads(msg.data)
                except Exception:
                    command = {}
                if command.get("type") == "ping":
                    _last_seen[presence_key] = time.time()
                    await ws.send_json({"type": "pong"})
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                break
    finally:
        clients.discard(ws)
        _last_seen.pop(presence_key, None)
        if not clients:
            _clients.pop(room_key, None)
    return ws


def voice_health(request: web.Request):
    return _json({
        "ok": True,
        "sample_rate": VOICE_SAMPLE_RATE,
        "format": "pcm_s16le",
        "rooms": len(_clients),
    })


def install_voice_api(app: web.Application):
    app.router.add_get("/api/assistant/radio/stream/{room_id}", voice_stream)
    app.router.add_get("/api/assistant/radio/voice-health", voice_health)
    return app
