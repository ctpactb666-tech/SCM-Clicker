"""Issue audience-bound, short-lived radio credentials from the primary SCM identity."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time

from aiohttp import web
from db_offload import run_background_db

TTL = 90
AUDIENCE = "scm-party-radio-v1"

def _b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

def bridge_key():
    key = os.getenv("SCM_RADIO_BRIDGE_KEY", "")
    return key.encode("utf-8") if len(key) >= 32 else None

def issue_grant(token, key):
    from models import engine
    from party_android_chat import current_actor
    with engine.connect() as conn:
        uid, role, nickname = current_actor(conn, token)
    now = int(time.time())
    payload = {"aud": AUDIENCE, "sub": str(uid), "role": role,
               "name": nickname or str(uid), "iat": now, "exp": now + TTL,
               "jti": secrets.token_urlsafe(18)}
    body = _b64(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
    signature = _b64(hmac.new(key, body.encode("ascii"), hashlib.sha256).digest())
    return body + "." + signature

def install_routes(app):
    from party_android_auth import enabled, TOKEN
    from party_android_chat import ChatError

    async def grant(request):
        headers = {"Cache-Control": "no-store"}
        key = bridge_key()
        if not enabled() or not key:
            return web.json_response({"error": "radio_unavailable"}, status=503, headers=headers)
        auth = request.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else ""
        if not TOKEN.fullmatch(token):
            return web.json_response({"error": "unauthorized"}, status=401, headers=headers)
        try:
            ticket = await run_background_db(issue_grant, token, key, operation_label="android.radio.grant")
        except ChatError as exc:
            return web.json_response({"error": exc.code}, status=exc.status, headers=headers)
        return web.json_response({"ticket": ticket, "expires_in": TTL}, headers=headers)

    app.router.add_post("/api/party/android/radio/grant", grant)
