"""Native device registration, release catalogue, and bounded realtime invalidation.
No push is sent until a provider and Android client are configured.
"""
import asyncio
import hashlib
import json
import logging
import re
from sqlalchemy import (Table, Column, String, BigInteger, Float, Boolean, Text,
                        Integer, select, insert, delete, func, and_, or_)
from party_android_store import digest, SESSIONS
from party_android_profiles import upsert

LOG = logging.getLogger(__name__)

MAX_DEVICES = 10
POLL_SECONDS = 15
MAX_SOCKETS = 48


def install(md):
    devices = Table('party_android_devices', md,
        Column('installation', String(64), primary_key=True),
        Column('uid', BigInteger, nullable=False, index=True),
        Column('session_hash', String(64), nullable=False, index=True),
        Column('push_hash', String(64), unique=True, nullable=False),
        Column('push_token', Text, nullable=False),
        Column('version_code', Integer, nullable=False),
        Column('updated', Float, nullable=False))
    releases = Table('party_android_releases', md,
        Column('version_code', Integer, primary_key=True, autoincrement=False),
        Column('version_name', String(40), nullable=False),
        Column('url', Text, nullable=False), Column('sha256', String(64), nullable=False),
        Column('size', BigInteger, nullable=False), Column('notes', Text, nullable=False),
        Column('created', Float, nullable=False), Column('publisher', BigInteger, nullable=False))
    # Separate additive table: existing public releases remain public.
    Table('party_android_release_candidates', md,
        Column('version_code', Integer, primary_key=True, autoincrement=False),
        Column('version_name', String(40), nullable=False),
        Column('url', Text, nullable=False), Column('sha256', String(64), nullable=False),
        Column('size', BigInteger, nullable=False), Column('notes', Text, nullable=False),
        Column('created', Float, nullable=False), Column('publisher', BigInteger, nullable=False))
    Table('party_android_release_activation', md,
        Column('id', Integer, primary_key=True, autoincrement=False),
        Column('uid', BigInteger, nullable=False),
        Column('activated', Float, nullable=False))
    return devices, releases


def handle(conn, uid, role, token, now, action, data):
    from party_android_chat import DEVICE, RELEASE, ChatError, number
    if action == 'device_register': LOG.info('SCM_PUSH_REGISTER received')
    installation = data.get('installation')
    if not isinstance(installation,str) or not re.fullmatch(r'[a-f0-9]{32,64}',installation):
        LOG.info('SCM_PUSH_REGISTER rejected reason=invalid_installation')
        raise ChatError('invalid_installation')
    existing = conn.execute(select(DEVICE).where(DEVICE.c.installation==installation)).mappings().first()
    if action == 'device_unregister':
        if existing and existing['uid'] != uid: raise ChatError('not_found',404)
        conn.execute(delete(DEVICE).where(DEVICE.c.installation==installation,DEVICE.c.uid==uid))
        return {'ok':True}
    provider = data.get('push_provider', 'fcm')
    if provider not in ('fcm', 'hms'):
        LOG.info('SCM_PUSH_REGISTER rejected reason=invalid_push_provider')
        raise ChatError('invalid_push_provider')
    push = data.get('push_token'); code = number(data.get('version_code'), 1, 2147483647)
    if not isinstance(push,str) or not re.fullmatch(r'[A-Za-z0-9_:\-.]{16,4096}',push):
        LOG.info('SCM_PUSH_REGISTER rejected reason=invalid_push_token')
        raise ChatError('invalid_push_token')
    # Prefix HMS tokens internally; legacy FCM rows remain unchanged.
    if provider == 'hms': push = 'hms:' + push
    elif push.startswith('hms:'): raise ChatError('invalid_push_token')
    if existing and existing['uid'] != uid:
        LOG.info('SCM_PUSH_REGISTER rejected reason=installation_conflict')
        raise ChatError('device_conflict',409)
    other = conn.execute(select(DEVICE.c.installation,DEVICE.c.uid).where(DEVICE.c.push_hash==digest(push))).first()
    if other and other.installation!=installation:
        if other.uid != uid:
            LOG.info('SCM_PUSH_REGISTER rejected reason=token_conflict')
            raise ChatError('device_conflict',409)
        # An authenticated account presenting its existing push token may
        # replace its own installation binding. This is not device login
        # or trusted-device enrollment; no authentication state is changed.
        conn.execute(delete(DEVICE).where(DEVICE.c.installation==other.installation,
            DEVICE.c.uid==uid, DEVICE.c.push_hash==digest(push)))
        LOG.info('SCM_PUSH_REGISTER rebound reason=same_account_token')
    # Remove inactive session registrations for this account, retaining the current installation during token refresh.
    conn.execute(delete(DEVICE).where(DEVICE.c.uid==uid, DEVICE.c.installation!=installation,
        ~DEVICE.c.session_hash.in_(select(SESSIONS.c.token_hash).where(SESSIONS.c.expires>now))))
    if not existing and conn.scalar(select(func.count()).select_from(DEVICE).where(DEVICE.c.uid==uid))>=MAX_DEVICES:
        LOG.info('SCM_PUSH_REGISTER rejected reason=too_many_devices')
        raise ChatError('too_many_devices',409)
    upsert(conn,DEVICE,{'installation':installation},{'uid':uid,'session_hash':digest(token),'push_hash':digest(push),
        'push_token':push,'version_code':code,'updated':now})
    from party_android_push import fcm_configured, hms_configured
    ready = hms_configured() if provider == 'hms' else fcm_configured()
    LOG.info('SCM_PUSH_REGISTER accepted provider=%s version=%s configured=%s', provider, code, ready)
    return {'ok':True,'push_delivery':provider+'_configured' if ready else 'not_configured'}


def realtime_state(conn, uid, staff, now, live):
    from party_android_chat import ROOM, MEMBER, DETAILS
    from party_android_notifications import handle as notifications
    visible=or_(ROOM.c.kind=='public', and_(ROOM.c.kind=='support',True if staff else ROOM.c.owner==uid),
        and_(ROOM.c.kind.in_(('closed','private')),ROOM.c.id.in_(select(MEMBER.c.room).where(MEMBER.c.uid==uid))))
    rooms=[tuple(r) for r in conn.execute(select(ROOM.c.id,ROOM.c.title,ROOM.c.pinned,DETAILS.c.revision)
        .select_from(ROOM.outerjoin(DETAILS,DETAILS.c.room==ROOM.c.id)).where(ROOM.c.archived.is_(False),visible).order_by(ROOM.c.id))]
    feed=notifications(conn,uid,staff,now,'notifications',{},live=live)
    # Never transmit a private room name, body or identifier in a socket frame.
    state=json.dumps([rooms,feed],sort_keys=True,ensure_ascii=False,separators=(',',':'))
    return {'revision':hashlib.sha256(state.encode()).hexdigest()}


def wake_scm_chat(app):
    # Runs on the aiohttp event loop only, after the database transaction committed.
    for event in tuple(app.get('scm_chat_waiters',())): event.set()


def install_routes(app, service):
    from aiohttp import web, WSMsgType
    from party_android_auth import enabled
    from party_android_chat import ChatError
    from db_offload import run_background_db
    active=set()
    from party_android_collection_live import prepare_live_socket, close_live_socket
    async def socket(request):
        if not enabled(): raise web.HTTPServiceUnavailable()
        auth=request.headers.get('Authorization',''); token=auth[7:] if auth.startswith('Bearer ') else ''
        from party_android_auth import TOKEN
        if not TOKEN.fullmatch(token): raise web.HTTPUnauthorized()
        key=digest(token)
        if len(active)>=MAX_SOCKETS or key in active: raise web.HTTPTooManyRequests()
        active.add(key)
        ws=web.WebSocketResponse(heartbeat=30,max_msg_size=256,compress=False)
        try:
            try: previous=(await run_background_db(service.call,token,'realtime_state',{}))['revision']
            except ChatError as e: return web.json_response({'error':e.code},status=e.status)
            if not await prepare_live_socket(request,ws): return web.Response(status=499)
            await ws.send_json({'type':'refresh','poll_seconds':POLL_SECONDS})
            loop=asyncio.get_running_loop(); deadline=loop.time()+POLL_SECONDS
            while not ws.closed:
                remaining=max(0,deadline-loop.time())
                if remaining:
                    try:
                        msg=await ws.receive(timeout=remaining)
                        if msg.type in (WSMsgType.CLOSE,WSMsgType.CLOSED,WSMsgType.ERROR): break
                        # This channel is server-only. Mutations remain authenticated HTTP calls.
                        await ws.close(code=1008,message=b'read only'); break
                    except asyncio.TimeoutError: pass
                try: state=(await run_background_db(service.call,token,'realtime_state',{}))['revision']
                except ChatError:
                    await ws.close(code=1008,message=b'access ended'); break
                if state!=previous:
                    await ws.send_json({'type':'refresh'}); previous=state
                deadline=loop.time()+POLL_SECONDS
            return ws
        except (ConnectionError, OSError):
            return ws if ws.prepared else web.Response(status=499)
        finally:
            active.discard(key)
            await close_live_socket(ws)
    app.router.add_get('/api/party/android/realtime',socket)
    waiters=set()
    app['scm_chat_waiters']=waiters
    async def scm_chat_socket(request):
        if not enabled(): raise web.HTTPServiceUnavailable()
        from party_android_auth import TOKEN
        auth=request.headers.get('Authorization','')
        token=auth[7:] if auth.startswith('Bearer ') else ''
        if not TOKEN.fullmatch(token): raise web.HTTPUnauthorized()
        if len(waiters)>=256: raise web.HTTPTooManyRequests()
        try: state=await run_background_db(service.call,token,'chat_live_revision',{})
        except ChatError as e: return web.json_response({'error':e.code},status=e.status)
        ws=web.WebSocketResponse(heartbeat=25,max_msg_size=256,compress=False)
        signal=asyncio.Event()
        waiters.add(signal)
        try:
            if not await prepare_live_socket(request,ws): return web.Response(status=499)
            await ws.send_json({'type':'refresh','revision':state['revision']})
            signal.set() # cover a commit during the initial handshake
            while not ws.closed:
                incoming=asyncio.create_task(ws.receive())
                changed=asyncio.create_task(signal.wait())
                try:
                    done,_=await asyncio.wait((incoming,changed),timeout=15,return_when=asyncio.FIRST_COMPLETED)
                    if incoming in done:
                        msg=incoming.result()
                        if msg.type in (WSMsgType.CLOSE,WSMsgType.CLOSED,WSMsgType.ERROR): break
                        await ws.close(code=1008,message=b'read only'); break
                    signal.clear()
                finally:
                    for task in (incoming,changed):
                        if not task.done(): task.cancel()
                    await asyncio.gather(incoming,changed,return_exceptions=True)
                try: fresh=await run_background_db(service.call,token,'chat_live_revision',{})
                except ChatError:
                    await ws.close(code=1008,message=b'access ended'); break
                if fresh!=state:
                    await ws.send_json({'type':'refresh','revision':fresh['revision']})
                    state=fresh
            return ws
        except (ConnectionError, OSError):
            return ws if ws.prepared else web.Response(status=499)
        finally:
            waiters.discard(signal)
            await close_live_socket(ws)
    app.router.add_get('/api/party/android/chat-live',scm_chat_socket)
    from party_android_collection_live import install_routes as install_collection_live
    install_collection_live(app,service)
