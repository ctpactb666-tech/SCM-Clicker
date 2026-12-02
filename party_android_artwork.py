"""Per-slot artwork: a bounded active item and private draft, never a revision history."""
import hashlib
import io
import time
from sqlalchemy import Table, Column, Integer, String, LargeBinary, Float, select, insert, delete, text

MAX_MEDIA = 16 * 1024 * 1024
MAX_IMAGE = 6 * 1024 * 1024

def install(md):
    return Table('party_android_artwork', md,
        Column('slot', Integer, primary_key=True, autoincrement=False),
        Column('kind', String(8), primary_key=True),
        Column('revision', String(64), nullable=False),
        Column('mime', String(30), nullable=False),
        Column('content', LargeBinary, nullable=False),
        Column('created', Float, nullable=False))

def validate_media(raw):
    from party_android_chat import ChatError
    if not raw or len(raw)>MAX_MEDIA: raise ChatError('artwork_too_large',413)
    if raw.startswith(b'\xff\xd8\xff') or raw.startswith(b'\x89PNG\r\n\x1a\n'):
        if len(raw)>MAX_IMAGE: raise ChatError('artwork_too_large',413)
        from PIL import Image
        try:
            with Image.open(io.BytesIO(raw)) as im:
                if im.format not in ('JPEG','PNG') or not (0<im.width<=4096 and 0<im.height<=4096):
                    raise ValueError()
                mime='image/jpeg' if im.format=='JPEG' else 'image/png'
                im.verify()
            return mime
        except Exception as exc: raise ChatError('invalid_artwork',415) from exc
    if len(raw)>=16 and raw[4:8]==b'ftyp':
        # Check the complete top-level MP4 container, not only its magic bytes.
        offset=0; kinds=set(); valid=True
        while offset<len(raw):
            if len(raw)-offset<8: valid=False; break
            size=int.from_bytes(raw[offset:offset+4],'big')
            kind=raw[offset+4:offset+8]; header=8
            if size==1:
                if len(raw)-offset<16: valid=False; break
                size=int.from_bytes(raw[offset+8:offset+16],'big'); header=16
            elif size==0: size=len(raw)-offset
            if size<header or offset+size>len(raw): valid=False; break
            if size>header: kinds.add(kind)
            offset+=size
        if valid and {b'ftyp',b'moov',b'mdat'}<=kinds: return 'video/mp4'
    raise ChatError('invalid_artwork',415)

class Artwork:
    def __init__(self,engine,actor=None):
        from party_android_chat import current_actor
        self.engine=engine; self.actor=actor or current_actor
    def call(self,token,action,slot,revision='',raw=None,confirm=False,event_id=None):
        from party_android_chat import ChatError
        from models import Base
        t=Base.metadata.tables['party_android_artwork']
        if type(slot) is not int or slot not in (0,1,2): raise ChatError('invalid_slot')
        if slot==0 and (type(event_id) is not int or not 0<event_id<2**31): raise ChatError('invalid_event')
        if slot!=0 and event_id is not None: raise ChatError('invalid_event')
        writing=action in ('upload','activate','reset','discard')
        with self.engine.begin() as c:
            if writing:
                if c.dialect.name=='sqlite': c.exec_driver_sql('BEGIN IMMEDIATE')
                elif c.dialect.name=='postgresql': c.execute(text('SELECT pg_advisory_xact_lock(1935894637, 71)'))
                else: raise ChatError('unavailable',503)
            _,role,_=self.actor(c,token)
            root=role=='superadmin'
            if action not in ('status','active_media') and not root: raise ChatError('forbidden',403)
            if slot==0:
                from models import Giveaway
                current=c.scalar(select(Giveaway.id).where(Giveaway.is_active.is_(True)).order_by(Giveaway.created_at.desc()).limit(1))
                if current!=event_id: raise ChatError('not_found',404)
                slot=-event_id # event-specific namespace, never overlaps the two collection slots
                if writing: c.execute(delete(t).where(t.c.slot<0,t.c.slot!=slot))
            def metadata(kind):
                return c.execute(select(t.c.revision,t.c.mime,t.c.created).where(t.c.slot==slot,t.c.kind==kind)).mappings().first()
            def status():
                active=metadata('active')
                draft=metadata('draft') if root else None
                return {'active':dict(active) if active else None,'draft':dict(draft) if draft else None}
            if action=='status': return status()
            if action in ('active_media','draft_media'):
                kind='active' if action=='active_media' else 'draft'
                row=c.execute(select(t).where(t.c.slot==slot,t.c.kind==kind,t.c.revision==revision)).mappings().first()
                if not row: raise ChatError('not_found',404)
                return bytes(row['content']),row['mime']
            if action=='upload':
                mime=validate_media(raw)
                c.execute(delete(t).where(t.c.slot==slot,t.c.kind=='draft'))
                c.execute(insert(t).values(slot=slot,kind='draft',revision=hashlib.sha256(raw).hexdigest(),mime=mime,content=raw,created=time.time()))
            elif action=='activate':
                if confirm is not True: raise ChatError('confirmation_required')
                row=c.execute(select(t).where(t.c.slot==slot,t.c.kind=='draft',t.c.revision==revision)).mappings().first()
                if not row: raise ChatError('stale_selection',409)
                # One transaction: remove the old active bytes and promote the draft.
                c.execute(delete(t).where(t.c.slot==slot,t.c.kind=='active'))
                c.execute(delete(t).where(t.c.slot==slot,t.c.kind=='draft'))
                c.execute(insert(t).values(**{**dict(row),'kind':'active'}))
            elif action in ('reset','discard'):
                if confirm is not True: raise ChatError('confirmation_required')
                kind='active' if action=='reset' else 'draft'
                row=metadata(kind)
                if not row or row['revision']!=revision: raise ChatError('stale_selection',409)
                c.execute(delete(t).where(t.c.slot==slot,t.c.kind==kind))
            else: raise ChatError('unknown_action',404)
            return status()

def install_routes(app):
    from aiohttp import web
    from models import engine
    from party_android_auth import enabled
    from party_android_chat import ChatError
    from db_offload import run_background_db
    service=Artwork(engine)
    async def endpoint(req):
        def reply(data,status=200): return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})
        if not enabled(): return reply({'error':'unavailable'},503)
        token=req.headers.get('Authorization','')
        token=token[7:] if token.startswith('Bearer ') else ''
        action=req.match_info['action']
        try:
            if action=='upload':
                # Authenticate and reject non-owners before accepting the body.
                def authorize():
                    with engine.connect() as c:
                        if service.actor(c,token)[1]!='superadmin': raise ChatError('forbidden',403)
                await run_background_db(authorize)
                slot=int(req.query.get('slot','0'))
                raw=bytearray()
                async for chunk in req.content.iter_chunked(65536):
                    raw.extend(chunk)
                    if len(raw)>MAX_MEDIA: raise ChatError('artwork_too_large',413)
                event_id=int(req.query['event_id']) if 'event_id' in req.query else None
                result=await run_background_db(service.call,token,action,slot,'',bytes(raw),False,event_id)
            else:
                if req.content_length is None or req.content_length>8192: raise ChatError('invalid_request')
                data=await req.json()
                if not isinstance(data,dict): raise ChatError('invalid_request')
                result=await run_background_db(service.call,token,action,data.get('slot'),data.get('revision',''),None,data.get('confirm',False),data.get('event_id'))
            if action in ('active_media','draft_media'):
                raw,mime=result
                return web.Response(body=raw,content_type=mime,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
            return reply(result)
        except ChatError as e: return reply({'error':e.code},e.status)
        except (ValueError,TypeError): return reply({'error':'invalid_request'},400)
    app.router.add_post('/api/party/android/artwork/{action}',endpoint)
