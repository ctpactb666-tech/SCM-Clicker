"""Opt-in FCM HTTP v1 delivery. Generic payloads; authoritative inbox remains in SCM."""
import asyncio
import logging
import json
import os
import re
import time
from contextlib import contextmanager
from sqlalchemy import Table, Column, String, Integer, Float, select, delete, insert, update, text

LOG = logging.getLogger(__name__)
BATCH = 32
INTERVAL = 30
RETENTION = 31 * 86400
MAX_ATTEMPTS = 4


def install(md):
    return Table('party_android_push_log', md,
        Column('installation', String(64), primary_key=True),
        Column('event', String(96), primary_key=True),
        Column('push_hash', String(64), nullable=False),
        Column('state', String(12), nullable=False),
        Column('attempts', Integer, nullable=False),
        Column('next_try', Float, nullable=False),
        Column('updated', Float, nullable=False, index=True))


def fcm_configured():
    return (os.getenv('SCM_PARTY_FCM_ENABLED') == '1' and
            bool(re.fullmatch(r'[a-z][a-z0-9-]{4,62}', os.getenv('SCM_PARTY_FCM_PROJECT',''))) and
            bool(os.getenv('SCM_PARTY_FCM_CREDENTIALS_JSON') or os.getenv('GOOGLE_APPLICATION_CREDENTIALS')))


def hms_configured():
    return (os.getenv('SCM_PARTY_HMS_ENABLED') == '1' and
            bool(re.fullmatch(r'[0-9]{6,32}', os.getenv('SCM_PARTY_HMS_APP_ID',''))) and
            bool(os.getenv('SCM_PARTY_HMS_CLIENT_SECRET')))


def configured():
    return fcm_configured() or hms_configured()


@contextmanager
def locked(engine, read_only=False, background=False):
    with engine.begin() as conn:
        if conn.dialect.name == 'sqlite': conn.exec_driver_sql('BEGIN' if read_only else 'BEGIN IMMEDIATE')
        elif conn.dialect.name == 'postgresql':
            if background and not read_only:
                if not conn.scalar(text('SELECT pg_try_advisory_xact_lock(1935894637, 35)')):
                    yield None
                    return
            else:
                conn.execute(text('SELECT pg_advisory_xact_lock_shared(1935894637, 35)' if read_only else 'SELECT pg_advisory_xact_lock(1935894637, 35)'))
        else: raise RuntimeError('unsupported database')
        yield conn


def device_batch(engine, after=''):
    from party_android_chat import DEVICE, PUSH_LOG
    now=time.time()
    with locked(engine, read_only=bool(after)) as conn:
        # Prune once per full device scan, not once per page.
        if not after:
            conn.execute(delete(PUSH_LOG).where(PUSH_LOG.c.updated<now-RETENTION))
        return list(conn.scalars(select(DEVICE.c.installation).where(DEVICE.c.installation>after)
                                 .order_by(DEVICE.c.installation).limit(BATCH)))


def security_events(conn, uid, session_hash, now):
    """Only active requests for a currently trusted, session-bound installation."""
    from party_android_store import SESSIONS, SESSION_DEVICES
    from party_android_trusted_devices import DEVICES
    from party_android_device_approval import APPROVALS, TTL
    trusted=SESSIONS.join(SESSION_DEVICES, SESSIONS.c.token_hash==SESSION_DEVICES.c.token_hash).join(
        DEVICES, (DEVICES.c.user_id==SESSIONS.c.user_id) &
        (DEVICES.c.generation==SESSIONS.c.generation) &
        (DEVICES.c.fingerprint==SESSION_DEVICES.c.fingerprint))
    rows=conn.execute(select(APPROVALS.c.request_id, APPROVALS.c.expires_at).select_from(
        trusted.join(APPROVALS, (APPROVALS.c.user_id==SESSIONS.c.user_id) &
        (APPROVALS.c.generation==SESSIONS.c.generation))).where(
        SESSIONS.c.token_hash==session_hash, SESSIONS.c.user_id==uid,
        SESSION_DEVICES.c.user_id==uid, SESSIONS.c.expires>now,
        DEVICES.c.revoked_at.is_(None), APPROVALS.c.state=='waiting',
        APPROVALS.c.code_hash.is_(None), APPROVALS.c.expires_at>now,
        APPROVALS.c.device_key_hash!=DEVICES.c.fingerprint).order_by(APPROVALS.c.expires_at.asc())).all()
    return [dict(id='security:'+r.request_id,kind='security',created=r.expires_at-TTL,
                 expires=r.expires_at,read=False) for r in rows]


def claim(engine, installation, now=None, actor=None, live=None, enabled_providers=None, background=False):
    from party_android_chat import DEVICE, PUSH_LOG, ChatError, actor_by_hash
    from party_android_notifications import handle, live_events
    now=time.time() if now is None else now
    actor=actor or actor_by_hash
    with locked(engine, background=background) as conn:
        if conn is None: return None
        d=conn.execute(select(DEVICE).where(DEVICE.c.installation==installation)).mappings().first()
        if not d: return None
        try:
            uid, role, _=actor(conn,d['session_hash'])
            if uid!=d['uid']: raise ChatError('access_denied',403)
        except ChatError:
            conn.execute(delete(DEVICE).where(DEVICE.c.installation==installation))
            conn.execute(delete(PUSH_LOG).where(PUSH_LOG.c.installation==installation))
            return None
        provider='hms' if d['push_token'].startswith('hms:') else 'fcm'
        if enabled_providers is not None and provider not in enabled_providers: return None
        feed=handle(conn,uid,role in ('admin','superadmin'),now,'notifications',{},live=live_events if actor is actor_by_hash else live)
        events=list(feed['notifications'])
        if actor is actor_by_hash:
            events=security_events(conn,uid,d['session_hash'],now)+events
        if actor is actor_by_hash and feed['settings'].get('updates',True):
            from models import Settings
            published=conn.scalar(select(Settings.__table__.c.value).where(Settings.__table__.c.key=='android_public_version'))
            if published and str(published).isdigit() and int(published)>d['version_code']:
                code=int(published)
                events.append(dict(id=f'update:{code}',kind='update',version_code=code,
                                   created=now,expires=now+300,read=False))

        if 'active_staff_tasks' in feed:
            active=set(feed['active_staff_tasks'])
            previous=conn.scalars(select(PUSH_LOG.c.event).where(PUSH_LOG.c.installation==installation,PUSH_LOG.c.state=='sent',PUSH_LOG.c.event.like('staff_receipt:%'))).all()
            events.extend(dict(id='staff_done:'+key.split(':',1)[1],kind='staff_done',created=now,expires=now+300,read=False) for key in previous if key not in active)
        eligible=[]
        for event in events:
            # Never replay historical inbox on first registration. An active reminder can still arrive.
            if event['read'] or event['expires']<=now or (event['created']<d['updated'] and event['kind'] not in ('reminder','staff_receipt','staff_done','invite','security')): continue
            if event['kind']=='update' and event['version_code']<=d['version_code']: continue
            eligible.append(event)
        if not eligible: return None
        existing={row['event']:row for row in conn.execute(select(PUSH_LOG).where(
            PUSH_LOG.c.installation==installation,
            PUSH_LOG.c.event.in_([event['id'] for event in eligible]))).mappings()}
        for event in eligible:
            where=(PUSH_LOG.c.installation==installation,PUSH_LOG.c.event==event['id'])
            old=existing.get(event['id'])
            if old and (old['state'] in ('sent','failed') or old['attempts']>=MAX_ATTEMPTS or old['next_try']>now): continue
            attempts=old['attempts']+1 if old else 1
            values=dict(push_hash=d['push_hash'],state='pending',attempts=attempts,next_try=now+max(120,60*2**attempts),updated=now)
            if old: conn.execute(update(PUSH_LOG).where(*where).values(**values))
            else: conn.execute(insert(PUSH_LOG).values(installation=installation,event=event['id'],**values))
            return dict(installation=installation,event=event['id'],push_hash=d['push_hash'],session_hash=d['session_hash'],token=d['push_token'],
                        attempts=attempts,kind=event['kind'],sound=feed['settings']['sound'] and event['kind']!='staff_done',expires=event['expires'])
    return None


def finish(engine, job, result, now=None):
    from party_android_chat import DEVICE, PUSH_LOG
    now=time.time() if now is None else now
    with locked(engine) as conn:
        where=(PUSH_LOG.c.installation==job['installation'],PUSH_LOG.c.event==job['event'],
               PUSH_LOG.c.push_hash==job['push_hash'],PUSH_LOG.c.attempts==job['attempts'])
        if result=='unregistered':
            conn.execute(delete(DEVICE).where(DEVICE.c.installation==job['installation'],DEVICE.c.push_hash==job['push_hash'],DEVICE.c.session_hash==job['session_hash']))
        state='sent' if result=='sent' else 'pending' if result=='retry' and job['attempts']<MAX_ATTEMPTS else 'failed'
        conn.execute(update(PUSH_LOG).where(*where).values(state=state,updated=now))


def payload(job, now=None):
    # No UID, room, sender or message text in FCM. Client fetches inbox with its own session.
    now=time.time() if now is None else now
    ttl=max(0,min(300,int(job['expires']-now)))
    return {'message':{'token':job['token'],'data':{'type':'refresh','event':'security_refresh' if job['kind']=='security' else job['event'],'sound':'1' if job['sound'] else '0'},
        'android':{'priority':'HIGH','ttl':f'{ttl}s'}}}


class FCM:
    def __init__(self):
        self.credentials=None
    def access_token(self):
        # Optional dependency imported only when explicitly enabled.
        import google.auth
        from google.auth.transport.requests import Request
        if self.credentials is None:
            scopes=['https://www.googleapis.com/auth/firebase.messaging']
            raw=os.getenv('SCM_PARTY_FCM_CREDENTIALS_JSON')
            if raw:
                from google.oauth2 import service_account
                info=json.loads(raw)
                if info.get('type')!='service_account' or info.get('project_id')!=os.environ['SCM_PARTY_FCM_PROJECT'] or info.get('token_uri')!='https://oauth2.googleapis.com/token':
                    raise ValueError('Invalid FCM service account configuration')
                self.credentials=service_account.Credentials.from_service_account_info(info,scopes=scopes)
            else:
                self.credentials,_=google.auth.default(scopes=scopes)
        if not self.credentials.valid:
            self.credentials.refresh(Request())
        return self.credentials.token
    async def send(self, http, job):
        if job['expires']<=time.time(): return 'failed'
        try:
            token=await asyncio.to_thread(self.access_token)
            if job['expires']<=time.time(): return 'failed'
            project=os.environ['SCM_PARTY_FCM_PROJECT']
            async with http.post(f'https://fcm.googleapis.com/v1/projects/{project}/messages:send',
                headers={'Authorization':'Bearer '+token},json=payload(job),allow_redirects=False) as r:
                LOG.info('SCM_FCM_SEND http_status=%s', r.status)
                if 200<=r.status<300: return 'sent'
                if r.status==404:
                    data=await r.json(content_type=None)
                    if any(d.get('errorCode')=='UNREGISTERED' for d in data.get('error',{}).get('details',[]) if isinstance(d,dict)): return 'unregistered'
                if r.status in (401,403,429,500,502,503,504): return 'retry'
                return 'failed'
        except Exception as exc:
            LOG.warning('SCM_FCM_ERROR type=%s', type(exc).__name__)
            # Do not log tokens, credential file paths, private messages, or response bodies.
            LOG.warning('SCM Party FCM request failed')
            return 'retry'


class HMS:
    def __init__(self):
        self.token = None
        self.expires = 0

    async def access_token(self, http):
        if self.token and time.monotonic() < self.expires:
            return self.token
        async with http.post('https://oauth-login.cloud.huawei.com/oauth2/v3/token',
            data={'grant_type':'client_credentials','client_id':os.environ['SCM_PARTY_HMS_APP_ID'],
                  'client_secret':os.environ['SCM_PARTY_HMS_CLIENT_SECRET']},allow_redirects=False) as r:
            if r.status != 200: raise RuntimeError('HMS authorization failed')
            data = await r.json(content_type=None)
            self.token = data['access_token']
            self.expires = time.monotonic() + max(0,int(data['expires_in'])-60)
            return self.token

    async def send(self, http, job):
        if job['expires'] <= time.time(): return 'failed'
        try:
            token = await self.access_token(http)
            ttl = min(300,int(job['expires']-time.time()))
            if ttl <= 0: return 'failed'
            app_id = os.environ['SCM_PARTY_HMS_APP_ID']
            message = {'validate_only':False,'message':{'token':[job['token'][4:]],
                'data':json.dumps(payload(job)['message']['data']),
                'android':{'urgency':'HIGH','ttl':f'{ttl}s'}}}
            async with http.post(f'https://push-api.cloud.huawei.com/v1/{app_id}/messages:send',
                headers={'Authorization':'Bearer '+token},json=message,allow_redirects=False) as r:
                if r.status in (401,403):
                    self.token = None
                    return 'retry'
                if r.status == 429 or r.status >= 500: return 'retry'
                if r.status != 200: return 'failed'
                data = await r.json(content_type=None)
                if str(data.get('code')) == '80000000': return 'sent'
                # Do not delete registrations on ambiguous provider responses.
                return 'retry'
        except Exception:
            LOG.warning('SCM Party HMS request failed')
            return 'retry'


def install_worker(app, engine):
    from aiohttp import ClientSession, ClientTimeout
    from db_offload import run_background_db
    from party_android_auth import enabled
    from party_android_collection_live import _lock, _subscribers
    tasks=[]
    async def worker():
        signal=asyncio.Event()
        listener=(asyncio.get_running_loop(),signal)
        with _lock: _subscribers.add(listener)
        try:
            await deliver(signal)
        finally:
            with _lock: _subscribers.discard(listener)
    async def deliver(signal):
        fcm=FCM(); hms=HMS(); cursor=''
        async with ClientSession(timeout=ClientTimeout(total=15)) as http:
            while enabled() and configured():
                signal.clear()
                try:
                    ids=await run_background_db(device_batch,engine,cursor)
                    cursor=ids[-1] if len(ids)==BATCH else ''
                    for installation in ids:
                        providers={name for name,ready in (('fcm',fcm_configured()),('hms',hms_configured())) if ready}
                        job=await run_background_db(claim,engine,installation,None,None,None,providers,True)
                        if job:
                            provider=hms if job['token'].startswith('hms:') else fcm
                            result=await provider.send(http,job)
                            await run_background_db(finish,engine,job,result)
                except Exception:
                    LOG.warning('SCM Party push cycle failed')
                try:
                    await asyncio.wait_for(signal.wait(),timeout=0.25 if cursor else INTERVAL)
                    cursor=''
                except asyncio.TimeoutError:
                    pass
    async def start(app):
        LOG.info('SCM_PUSH_START android_enabled=%s fcm_enabled=%s fcm_project_valid=%s fcm_credentials_present=%s fcm_configured=%s hms_configured=%s',
                 enabled(), os.getenv('SCM_PARTY_FCM_ENABLED') == '1',
                 bool(re.fullmatch(r'[a-z][a-z0-9-]{4,62}', os.getenv('SCM_PARTY_FCM_PROJECT',''))),
                 bool(os.getenv('SCM_PARTY_FCM_CREDENTIALS_JSON') or os.getenv('GOOGLE_APPLICATION_CREDENTIALS')),
                 fcm_configured(), hms_configured())
        if enabled() and configured(): tasks.append(asyncio.create_task(worker()))
    async def stop(app):
        for t in tasks: t.cancel()
        if tasks: await asyncio.gather(*tasks,return_exceptions=True)
    app.on_startup.append(start); app.on_cleanup.append(stop)
