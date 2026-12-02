"""Shared Telegram announcement media for native SCM clients."""
import hashlib
import json
import asyncio
import logging

MAX_MEDIA = 20 * 1024 * 1024
log = logging.getLogger(__name__)


def round_media(db, slot):
    try:
        value = json.loads(db.get_setting(f"scm_announcement_media:{slot}", "") or "{}")
    except (ValueError, TypeError):
        return None
    if isinstance(value, dict) and value.get("kind") in ("photo", "video") and isinstance(value.get("file_id"), str) and value["file_id"]:
        return value
    return None


def media_meta(value):
    if not value:
        return None
    kind = value.get("kind")
    file_id = value.get("file_id")
    if kind not in ("photo", "video") or not isinstance(file_id, str) or not file_id:
        return None
    return {"revision": hashlib.sha256((kind + ":" + file_id).encode()).hexdigest(),
            "mime": "video/mp4" if kind == "video" else "image/jpeg"}


def current_media(db, slot, event_id):
    if slot in (1, 2) and event_id is None:
        return round_media(db, slot)
    if slot == 0 and type(event_id) is int and event_id > 0:
        event = db.get_active_giveaway()
        if event is not None and event.id == event_id:
            return {"kind": event.media_type, "file_id": event.media_file_id}
    return None


async def download_media(token, value):
    import aiohttp
    from urllib.parse import quote
    from party_android_chat import ChatError
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=35, connect=8)) as session:
            base = "https://api.telegram.org"
            async with session.post(base + "/bot" + token + "/getFile", json={"file_id":value["file_id"]}, allow_redirects=False) as response:
                if response.status != 200: raise ChatError("media_unavailable",502)
                payload = await response.json()
            info = payload.get("result") if payload.get("ok") is True else None
            path = info.get("file_path") if isinstance(info,dict) else None
            size = info.get("file_size") if isinstance(info,dict) else None
            if not isinstance(path,str) or not path or any(x in ("", ".", "..") for x in path.split("/")): raise ChatError("media_unavailable",502)
            if size is not None and (type(size) is not int or not 0 < size <= MAX_MEDIA): raise ChatError("media_too_large",413)
            async with session.get(base + "/file/bot" + token + "/" + quote(path,safe="/"), allow_redirects=False) as response:
                if response.status != 200: raise ChatError("media_unavailable",502)
                raw = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(raw)+len(chunk)>MAX_MEDIA: raise ChatError("media_too_large",413)
                    raw.extend(chunk)
            if value["kind"] == "photo" and raw.startswith(b"\xff\xd8\xff"):
                return bytes(raw), "image/jpeg"
            if value["kind"] == "video" and len(raw)>12 and raw[4:8]==b"ftyp":
                return bytes(raw), "video/mp4"
            raise ChatError("invalid_media",415)
    except asyncio.CancelledError:
        raise
    except ChatError:
        raise
    except Exception as exc:
        log.warning("Announcement media retrieval failed: %s", type(exc).__name__)
        raise ChatError("media_unavailable",502) from None


def install_routes(app):
    from aiohttp import web
    from party_android_auth import enabled, validate
    from party_android_chat import ChatError
    from db_offload import run_background_db
    from database import Database
    from config import config

    async def endpoint(req):
        def reply(data,status=200): return web.json_response(data,status=status,headers={"Cache-Control":"no-store"})
        if not enabled(): return reply({"error":"unavailable"},503)
        bearer=req.headers.get("Authorization","")
        token=bearer[7:] if bearer.startswith("Bearer ") else ""
        uid, _, _ = await run_background_db(validate,token) if token else (None,None,None)
        if uid is None: return reply({"error":"unauthorized"},401)
        if req.content_length is None or req.content_length>4096: return reply({"error":"invalid_request"},400)
        try:
            data=await req.json()
            slot=data.get("slot",0); event_id=data.get("event_id")
            if type(slot) is not int or slot not in (0,1,2): raise ValueError()
            def load():
                with Database() as db:
                    return current_media(db,slot,event_id)
            value=await run_background_db(load)
            meta=media_meta(value)
            action=req.match_info["action"]
            if action=="status": return reply({"media":meta})
            if action!="download" or not meta or data.get("revision")!=meta["revision"]: return reply({"error":"not_found"},404)
            raw,mime=await download_media(config.BOT_TOKEN,value)
            # Do not deliver a replaced announcement after a long download.
            if media_meta(await run_background_db(load))!=meta: return reply({"error":"stale_media"},409)
            return web.Response(body=raw,content_type=mime,headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})
        except ChatError as exc: return reply({"error":exc.code},exc.status)
        except (ValueError,TypeError,AttributeError): return reply({"error":"invalid_request"},400)
    app.router.add_post("/api/party/android/announcement_media/{action}",endpoint)
