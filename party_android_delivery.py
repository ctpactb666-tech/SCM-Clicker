"""Native device registration, release catalogue, and bounded realtime invalidation.
No push is sent until a provider and Android client are configured.
"""
import asyncio
import hashlib
import json
import os
import re
from urllib.parse import urlsplit
from sqlalchemy import (Table, Column, String, BigInteger, Float, Boolean, Text,
                        Integer, select, insert, delete, func, and_, or_)
from party_android_store import digest, SESSIONS
from party_android_profiles import upsert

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


def latest_release(conn):
    from party_android_chat import RELEASE
    row = conn.execute(select(RELEASE).order_by(RELEASE.c.version_code.desc()).limit(1)).mappings().first()
    return {k: v for k, v in row.items() if k != 'publisher'} if row else None


def approved_url(value):
    # Host must be explicitly configured, with no userinfo, redirects, queries or fragments in metadata.
    # Client must independently verify final URL, package signer and SHA256.
    host = os.getenv('SCM_PARTY_APK_HOST', '').strip().lower()
    if not host or not isinstance(value, str) or len(value) > 1024 or not value.isascii() or any(c.isspace() for c in value):
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == 'https' and parsed.netloc.lower() == host and parsed.hostname == host
                and parsed.port is None and not parsed.query and not parsed.fragment
                and re.fullmatch(r'/[A-Za-z0-9_./-]+\.apk', parsed.path) is not None
                and all(p not in ('.', '..', '') for p in parsed.path.split('/')[1:]))
    except ValueError:
        return False


def candidate_table(conn=None):
    from party_android_chat import RELEASE
    return RELEASE.metadata.tables['party_android_release_candidates']


def candidate_latest(conn):
    t=candidate_table()
    row=conn.execute(select(t).order_by(t.c.version_code.desc()).limit(1)).mappings().first()
    return dict(row) if row else None


def release_fields(data, uid, now):
    from party_android_chat import ChatError, number
    if data.get('confirm') is not True: raise ChatError('confirmation_required')
    code=number(data.get('version_code'),1,2147483647)
    version=data.get('version_name'); url=data.get('url'); checksum=data.get('sha256'); notes=data.get('notes','')
    size=number(data.get('size'),1,1024**3)
    if (not isinstance(version,str) or not re.fullmatch(r'[A-Za-z0-9._+-]{1,40}',version)
            or not approved_url(url) or not isinstance(checksum,str) or not re.fullmatch(r'[0-9a-f]{64}',checksum)
            or not isinstance(notes,str) or len(notes)>4000 or '\x00' in notes):
        raise ChatError('invalid_release')
    from party_android_apk import managed_url, root, file_matches
    directory=root()
    if directory is None or url!=managed_url(checksum) or not file_matches(directory/(checksum+'.apk'),checksum,size):
        raise ChatError('invalid_apk')
    return dict(version_code=code,version_name=version,url=url,sha256=checksum,size=size,notes=notes,created=now,publisher=uid)


def stage_candidate(conn, uid, now, data):
    from party_android_chat import ChatError
    values=release_fields(data,uid,now)
    old=latest_release(conn); previous=candidate_latest(conn)
    code=values['version_code']
    if old and code<=old['version_code']: raise ChatError('version_not_increasing',409)
    if previous and code<=previous['version_code']:
        if code==previous['version_code'] and values['sha256']==previous['sha256']:
            return {'release':previous,'candidate':True,'already_staged':True}
        raise ChatError('version_not_increasing',409)
    conn.execute(insert(candidate_table()).values(**values))
    return {'release':candidate_latest(conn),'candidate':True}


def handle(conn, uid, role, token, now, action, data):
    from party_android_chat import DEVICE, RELEASE, ChatError, number
    if action in ('release_activation_status', 'release_activate'):
        from party_android_activation import handle_activation
        return handle_activation(conn, uid, role, now, action, data)
    if action == 'release_upload_access':
        from party_android_activation import require_activated
        require_activated(conn, uid, role)
        return {'ok':True}
    if action == 'release_download_access':
        checksum=data.get('sha256')
        from party_android_apk import managed_url
        url=managed_url(checksum)
        latest=latest_release(conn)
        row=latest if url and latest and latest['sha256']==checksum and latest['url']==url else None
        if not row:
            from party_android_activation import require_activated
            try: require_activated(conn,uid,role)
            except ChatError: raise ChatError('not_found',404) from None
            candidate=candidate_latest(conn)
            row=candidate if url and candidate and candidate['sha256']==checksum and candidate['url']==url and (not latest or candidate['version_code']>latest['version_code']) else None
        if not row: raise ChatError('not_found',404)
        return {'size':row['size']}
    if action in ('release_candidate_latest','release_stage','release_promote'):
        from party_android_activation import require_activated
        require_activated(conn,uid,role)
        if action=='release_candidate_latest':
            return {'release':candidate_latest(conn)}
        if action=='release_stage':
            return stage_candidate(conn,uid,now,data)
        if data.get('confirm') is not True or data.get('tested') is not True:
            raise ChatError('confirmation_required')
        staged=candidate_latest(conn)
        code=number(data.get('version_code'),1,2147483647)
        if not staged or code!=staged['version_code'] or data.get('sha256')!=staged['sha256']:
            raise ChatError('stale_selection',409)
        # Keep public catalogue untouched until explicit owner approval.
        values=release_fields({**staged,'confirm':True},uid,now)
        old=latest_release(conn)
        if old and code<=old['version_code']: raise ChatError('version_not_increasing',409)
        conn.execute(insert(RELEASE).values(**values))
        conn.execute(delete(candidate_table()).where(candidate_table().c.version_code<=code))
        return {'release':latest_release(conn)}
    if action == 'release_history':
        from party_android_activation import require_activated
        require_activated(conn, uid, role)
        before=number(data.get('before',2147483648),1,2147483648)
        return {'releases':[dict(r) for r in conn.execute(select(RELEASE).where(RELEASE.c.version_code<before).order_by(RELEASE.c.version_code.desc()).limit(50)).mappings()]}
    if action == 'release_latest':
        release = latest_release(conn)
        code = number(data.get('version_code', 0), 0, 2147483647)
        return {'release': release, 'update_available': bool(release and release['version_code'] > code)}
    if action == 'release_publish':
        from party_android_activation import require_activated
        require_activated(conn, uid, role)
        if data.get('confirm') is not True: raise ChatError('confirmation_required')
        code = number(data.get('version_code'), 1, 2147483647)
        version = data.get('version_name'); url = data.get('url'); checksum = data.get('sha256'); notes = data.get('notes','')
        size = number(data.get('size'), 1, 1024**3)
        if (not isinstance(version,str) or not re.fullmatch(r'[A-Za-z0-9._+-]{1,40}',version)
                or not approved_url(url) or not isinstance(checksum,str) or not re.fullmatch(r'[0-9a-f]{64}',checksum)
                or not isinstance(notes,str) or len(notes)>4000 or '\x00' in notes):
            raise ChatError('invalid_release')
        from party_android_apk import managed_url, root, file_matches
        directory=root()
        if directory is None or url!=managed_url(checksum) or not file_matches(directory/(checksum+'.apk'),checksum,size):
            raise ChatError('invalid_apk')
        old = latest_release(conn)
        if old and code <= old['version_code']: raise ChatError('version_not_increasing',409)
        conn.execute(insert(RELEASE).values(version_code=code,version_name=version,url=url,sha256=checksum,
            size=size,notes=notes,created=now,publisher=uid))
        return {'release':latest_release(conn)}
    installation = data.get('installation')
    if not isinstance(installation,str) or not re.fullmatch(r'[a-f0-9]{32,64}',installation):
        raise ChatError('invalid_installation')
    existing = conn.execute(select(DEVICE).where(DEVICE.c.installation==installation)).mappings().first()
    if action == 'device_unregister':
        if existing and existing['uid'] != uid: raise ChatError('not_found',404)
        conn.execute(delete(DEVICE).where(DEVICE.c.installation==installation,DEVICE.c.uid==uid))
        return {'ok':True}
    push = data.get('push_token'); code = number(data.get('version_code'), 1, 2147483647)
    if not isinstance(push,str) or not re.fullmatch(r'[A-Za-z0-9_:\-.]{16,4096}',push): raise ChatError('invalid_push_token')
    if existing and existing['uid'] != uid: raise ChatError('device_conflict',409)
    other = conn.execute(select(DEVICE.c.installation,DEVICE.c.uid).where(DEVICE.c.push_hash==digest(push))).first()
    if other and other.installation!=installation: raise ChatError('device_conflict',409)
    # Remove inactive session registrations for this account, retaining the current installation during token refresh.
    conn.execute(delete(DEVICE).where(DEVICE.c.uid==uid, DEVICE.c.installation!=installation,
        ~DEVICE.c.session_hash.in_(select(SESSIONS.c.token_hash).where(SESSIONS.c.expires>now))))
    if not existing and conn.scalar(select(func.count()).select_from(DEVICE).where(DEVICE.c.uid==uid))>=MAX_DEVICES:
        raise ChatError('too_many_devices',409)
    upsert(conn,DEVICE,{'installation':installation},{'uid':uid,'session_hash':digest(token),'push_hash':digest(push),
        'push_token':push,'version_code':code,'updated':now})
    from party_android_push import configured
    return {'ok':True,'push_delivery':'fcm_configured' if configured() else 'not_configured'}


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
