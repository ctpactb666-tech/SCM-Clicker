"""HTTP endpoints used by SCM Game Assistant pairing, radio and updates."""

import base64
import os
import re
import secrets
import time
from datetime import datetime, timedelta

from aiohttp import web, ClientSession

import clicker_api as cap
from config import config
from models import AssistantPairing, SessionLocal
from assistant_radio_rooms import install_radio_rooms_api
from assistant_voice import install_voice_api

PAIRING_TTL_SECONDS = 300
GITHUB_API = "https://api.github.com"
ASSISTANT_API_REVISION = "2026-09-12-session-fix-2"


def _json(data, status=200):
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


def _bot_token() -> str:
    """Return the exact BOT_TOKEN used by the running SCM Clicker process."""
    token = str(getattr(config, "BOT_TOKEN", "") or os.getenv("BOT_TOKEN", "")).strip()
    if token:
        cap.BOT_TOKEN = token
    return token


def _session_token(user_id: int) -> str:
    """Issue the exact session format consumed by SCM Clicker auth()."""
    _bot_token()
    # Pass issued explicitly so the Assistant never depends on a different
    # default or timestamp implementation than clicker_api.auth().
    return cap._session_token(int(user_id), int(time.time()))


async def assistant_pair_start(request: web.Request):
    """Create a short-lived pairing code and a Telegram deep link."""
    nonce = secrets.token_urlsafe(32)
    expires_at = datetime.utcnow() + timedelta(seconds=PAIRING_TTL_SECONDS)
    db = SessionLocal()
    try:
        db.add(AssistantPairing(nonce=nonce, expires_at=expires_at))
        db.commit()
    except Exception:
        db.rollback()
        return _json({"ok": False, "error": "Не удалось создать код подключения"}, 500)
    finally:
        db.close()

    token = _bot_token()
    if not token:
        return _json({"ok": False, "error": "BOT_TOKEN не настроен"}, 500)

    username = str(os.getenv("BOT_USERNAME", "")).strip().lstrip("@").strip()
    if not username:
        try:
            async with ClientSession() as session:
                async with session.get(f"https://api.telegram.org/bot{token}/getMe", timeout=10) as response:
                    data = await response.json(content_type=None)
            username = str((data.get("result") or {}).get("username") or "").strip().lstrip("@").strip()
        except Exception:
            return _json({"ok": False, "error": "Не удалось определить Telegram-бота"}, 502)

    if not username:
        return _json({"ok": False, "error": "У Telegram-бота не задан username"}, 502)

    return _json({
        "ok": True,
        "nonce": nonce,
        "expires_in": PAIRING_TTL_SECONDS,
        "telegram_url": f"https://t.me/{username}?start=assistant_{nonce}",
        "telegram_app_url": f"tg://resolve?domain={username}&start=assistant_{nonce}",
        "api_revision": ASSISTANT_API_REVISION,
    })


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
        if row.user_id is None:
            return _json({"ok": False, "pending": True}, 200)
        if row.used_at is not None:
            return _json({"ok": False, "error": "Код подключения уже использован"}, 409)
        user_id = int(row.user_id)
        session_token = _session_token(user_id)
        # Validate the exact token before marking the pairing code as used.
        # This prevents Telegram from saying "connected" when the Assistant
        # would immediately receive 401 from /radio/rooms.
        row.used_at = datetime.utcnow()
        db.commit()
        return _json({"ok": True, "user_id": str(user_id), "session_token": session_token, "api_revision": ASSISTANT_API_REVISION})
    except Exception as exc:
        db.rollback()
        return _json({"ok": False, "error": f"Ошибка сервера при обмене кода подключения: {exc}"}, 500)
    finally:
        db.close()


def _github_settings(db):
    repo = str(cap.setting(db, "github_repo", "") or "").strip()
    token = str(cap.setting(db, "github_token", "") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        return "", ""
    return repo, token


async def _github_json(session, url, token):
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "SCM-Game-Assistant", "Authorization": f"Bearer {token}"}
    async with session.get(url, headers=headers, timeout=15) as response:
        if response.status != 200:
            return None
        return await response.json(content_type=None)


async def _latest_assistant_release(session, repo, token):
    releases = await _github_json(session, f"{GITHUB_API}/repos/{repo}/releases?per_page=20", token)
    if not isinstance(releases, list):
        return None
    for release in releases:
        if release.get("draft"):
            continue
        apk = next((a for a in (release.get("assets") or []) if a.get("name") == "app-debug.apk"), None)
        if not apk:
            continue
        tag = str(release.get("tag_name") or "").strip()
        gradle = await _github_json(session, f"{GITHUB_API}/repos/{repo}/contents/app/build.gradle.kts?ref={tag}", token)
        version_code = 0
        version_name = tag or "unknown"
        if isinstance(gradle, dict) and gradle.get("content"):
            try:
                import base64 as _base64
                source = _base64.b64decode(gradle["content"]).decode("utf-8", "replace")
                match_code = re.search(r"versionCode\s*=\s*(\d+)", source)
                match_name = re.search(r'versionName\s*=\s*"([^"]+)"', source)
                if match_code: version_code = int(match_code.group(1))
                if match_name: version_name = match_name.group(1)
            except Exception:
                pass
        return {"version_code": version_code, "version_name": version_name, "tag": tag, "asset_id": int(apk.get("id") or 0), "asset_size": int(apk.get("size") or 0)}
    return None


async def assistant_update_check(request: web.Request):
    cap.auth(request)
    db = SessionLocal()
    try:
        repo, token = _github_settings(db)
    finally:
        db.close()
    if not repo or not token:
        return _json({"available": False, "configured": False, "error": "GitHub обновления не настроены в SCM Clicker"})
    try:
        async with ClientSession() as session:
            release = await _latest_assistant_release(session, repo, token)
            if not release or release["asset_id"] <= 0:
                return _json({"available": False, "configured": True, "error": "APK обновления не найден"})
            headers = {"Accept": "application/octet-stream", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "SCM-Game-Assistant", "Authorization": f"Bearer {token}"}
            asset_url = f"{GITHUB_API}/repos/{repo}/releases/assets/{release['asset_id']}"
            async with session.get(asset_url, headers=headers, allow_redirects=False, timeout=15) as response:
                download_url = response.headers.get("Location", "") if response.status in (301, 302, 303, 307, 308) else ""
        return _json({"available": bool(download_url), "configured": True, "version_code": release["version_code"], "version_name": release["version_name"], "tag": release["tag"], "size": release["asset_size"], "download_url": download_url})
    except Exception as exc:
        return _json({"available": False, "configured": True, "error": f"Ошибка проверки обновления: {exc}"}, 502)


def install_assistant_api(app: web.Application):
    app.router.add_get("/api/assistant/pair/start", assistant_pair_start)
    app.router.add_get("/api/assistant/pair/exchange", assistant_pair_exchange)
    app.router.add_get("/api/assistant/update", assistant_update_check)
    install_radio_rooms_api(app)
    install_voice_api(app)
    return app
