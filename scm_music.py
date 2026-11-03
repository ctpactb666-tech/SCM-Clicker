"""SCM MUSIC: independent, initially disabled Telegram Mini App preview.

The only shared state is the existing SCM settings/registration tables.
No audio is fetched, cached or published until licensed catalogs are added.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path

from aiohttp import web
from models import SessionLocal, Settings
from config import SCM_ROOT_ADMINS

log = logging.getLogger("scm.music")
ROOT_IDS = set(SCM_ROOT_ADMINS)
FLAG = "scm_music_public_enabled"
_BUTTON_CACHE = {"until": 0.0, "value": False}


def is_super(uid: int) -> bool:
    return int(uid) in ROOT_IDS


def public_enabled(db) -> bool:
    """Absent setting means disabled. Fail closed."""
    return db.query(Settings.value).filter_by(key=FLAG).scalar() == "1"


def public_enabled_for_keyboard() -> bool:
    """Low-cost menu check; a stale menu never grants API access."""
    now = time.monotonic()
    if now < _BUTTON_CACHE["until"]:
        return _BUTTON_CACHE["value"]
    try:
        with SessionLocal() as db:
            enabled = public_enabled(db)
    except Exception:
        log.exception("SCM_MUSIC_MENU_FLAG_READ_FAILED")
        enabled = False
    _BUTTON_CACHE.update(until=now + 5, value=enabled)
    return enabled


def toggle_public() -> bool:
    """This must only be called by a verified root-admin bot handler."""
    with SessionLocal() as db:
        setting = db.query(Settings).filter_by(key=FLAG).first()
        enabled = not (setting and setting.value == "1")
        if setting is None:
            db.add(Settings(key=FLAG, value="1" if enabled else "0"))
        else:
            setting.value = "1" if enabled else "0"
        db.commit()
    _BUTTON_CACHE["until"] = 0
    return enabled


def _access_info(uid: int):
    """Blocking, always evaluated on a worker for web requests."""
    from account_access import access_reason
    from config import config
    with SessionLocal() as db:
        enabled = public_enabled(db)
        root = is_super(uid)
        if root:
            return {"allowed": True, "enabled": enabled, "preview": True,
                    "reason": "", "chat_id": None}
        if not enabled:
            return {"allowed": False, "enabled": False, "preview": False,
                    "reason": "SCM MUSIC пока выключен суперадминистратором.",
                    "chat_id": None}
        reason = access_reason(db, uid, staff=False)
        if reason:
            return {"allowed": False, "enabled": enabled, "preview": False,
                    "reason": reason, "chat_id": None}
        raw_chat = (db.query(Settings.value).filter_by(key="welcome_chat_id").scalar()
                    or config.REQUIRED_CHAT_ID or "")
        try:
            chat_id = int(raw_chat)
        except (TypeError, ValueError):
            chat_id = 0
        return {"allowed": True, "enabled": enabled, "preview": False,
                "reason": "", "chat_id": chat_id}


async def check_access(uid: int):
    """Membership must be verified live; Telegram failure denies access."""
    result = await asyncio.to_thread(_access_info, uid)
    if not result["allowed"] or result["preview"]:
        return result
    if not result["chat_id"]:
        result.update(allowed=False, reason="Проверка участия в SCM временно недоступна.")
        return result
    from roulette_features import _membership
    if not await _membership(uid, chat_id=result["chat_id"]):
        result.update(allowed=False, reason=(
            "SCM MUSIC доступен только участникам основной группы SCM "
            "с зарегистрированными игровыми ником и тегом."
        ))
    return result


async def music_state(request: web.Request) -> web.Response:
    from clicker_api import valid_init
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    user = valid_init(init_data)
    if not user:
        return web.json_response(
            {"ok": False, "error": "Откройте SCM MUSIC через SCM Bot в Telegram."},
            status=401, headers={"Cache-Control": "no-store"})
    result = await check_access(int(user["id"]))
    if not result["allowed"]:
        return web.json_response(
            {"ok": False, "error": result["reason"], "enabled": result["enabled"]},
            status=403, headers={"Cache-Control": "no-store"})
    # The catalog and personal playlist endpoints do not exist yet.
    # Do not expose recordings or make speculative audio requests.
    return web.json_response({
        "ok": True,
        "enabled": result["enabled"],
        "preview": result["preview"],
        "catalog_ready": False,
        "catalog": [],
        "playlists": [],
        "user": {
            "first_name": str(user.get("first_name") or "")[:80],
        },
    }, headers={"Cache-Control": "no-store"})


def install_routes(app: web.Application) -> None:
    async def music_page(request: web.Request) -> web.StreamResponse:
        return web.FileResponse(
            Path(__file__).with_name("scm_music.html"),
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

    app.router.add_get("/music", music_page)
    app.router.add_get("/api/music/state", music_state)
