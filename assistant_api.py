"""HTTP endpoints used by SCM Game Assistant pairing.

The Telegram bot handler writes Telegram's user_id into AssistantPairing when it receives /start assistant_<nonce>. Android then polls the exchange endpoint.
This endpoint was missing, so the Bothost proxy returned HTTP 502 after Telegram opened successfully.
"""

import hashlib
import hmac
import os
import secrets
from datetime import datetime

from aiohttp import web

from models import AssistantPairing, SessionLocal
from assistant_radio_rooms import install_radio_rooms_api


PAIRING_TTL_SECONDS = 300


def _json(data, status=200):
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


def _session_token(user_id: int) -> str:
    """Create a compact signed token for the Android client.

    The current Assistant stores this token locally; future authenticated API
    calls can verify it with the same BOT_TOKEN secret. No Telegram credentials
    are exposed to the Android app.
    """
    secret = os.getenv("BOT_TOKEN", "scm-assistant")
    nonce = secrets.token_urlsafe(24)
    payload = f"{user_id}:{nonce}"
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"scm1.{payload}.{signature}"


async def assistant_pair_exchange(request: web.Request):
    nonce = (request.query.get("nonce") or "").strip()
    if len(nonce) < 24 or len(nonce) > 128:
        return _json({"ok": False, "error": "Некорректный код подключения"}, 400)

    db = SessionLocal()
    try:
        row = db.query(AssistantPairing).filter_by(nonce=nonce).first()
        if row is None:
            return _json({"ok": False, "error": "Код подключения не найден"}, 404)
        if row.expires_at < datetime.utcnow():
            return _json({"ok": False, "error": "Код подключения истёк"}, 410)

        # The Android client polls every 2 seconds while the Telegram user is
        # pressing Start. Before user_id appears, this is a normal pending state,
        # not an HTTP error and never a 502.
        if row.user_id is None:
            return _json({"ok": False, "pending": True}, 200)

        if row.used_at is not None:
            return _json({"ok": False, "error": "Код подключения уже использован"}, 409)

        token = _session_token(int(row.user_id))
        user_id = int(row.user_id)
        row.used_at = datetime.utcnow()
        db.commit()
        return _json({
            "ok": True,
            "user_id": str(user_id),
            "session_token": token,
        })
    except Exception:
        db.rollback()
        return _json({"ok": False, "error": "Ошибка сервера при обмене кода подключения"}, 500)
    finally:
        db.close()


def install_assistant_api(app: web.Application):
    """Mount the Assistant APIs onto the existing SCM Clicker aiohttp app."""
    app.router.add_get("/api/assistant/pair/exchange", assistant_pair_exchange)
    install_radio_rooms_api(app)
    return app
