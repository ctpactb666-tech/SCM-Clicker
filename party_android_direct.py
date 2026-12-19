"""SCM Direct. Device-bound opaque envelopes, no room history or content notifications."""
import base64
import binascii
import hashlib
import re
from sqlalchemy import (Table, Column, BigInteger, String, Float, LargeBinary, Integer,
                        select, insert, update, delete, func, or_, and_)

ACTIONS = {'direct_register','direct_keys','direct_put','direct_pull','direct_ack',
           'direct_status','direct_block','direct_blocks','direct_unregister'}
TTL = 86400
MAX_PACKET = 96 * 1024
MAX_PENDING = 256
MAX_TOTAL = 128 * 1024 * 1024


def install(md):
    Table('party_direct_keys', md,
          Column('uid',BigInteger,primary_key=True),
          Column('device',String(64),primary_key=True),
          Column('generation',String(64),nullable=False),
          Column('kid',String(64),nullable=False,unique=True),
          Column('public_key',LargeBinary,nullable=False),
          Column('expires',Float,nullable=False,index=True))
    Table('party_direct_blocks',md,Column('owner',BigInteger,primary_key=True),
          Column('peer',BigInteger,primary_key=True))
    Table('party_direct_queue',md,
          Column('sender',BigInteger,primary_key=True),
          Column('source',String(64),primary_key=True),
          Column('target',String(64),primary_key=True),
          Column('nonce',String(32),primary_key=True),
          Column('recipient',BigInteger,nullable=False,index=True),
          Column('payload',LargeBinary),Column('size',Integer,nullable=False),
          Column('digest',String(64),nullable=False),
          Column('state',String(12),nullable=False),
          Column('created',Float,nullable=False),
          Column('expires',Float,nullable=False,index=True))


def expire(conn,md,now):
    queue=md.tables['party_direct_queue']
    keys=md.tables['party_direct_keys']
    conn.execute(delete(queue).where(queue.c.expires<=now))
    conn.execute(delete(keys).where(keys.c.expires<=now))


def handle(conn,md,uid,token,now,action,data):
    from party_android_chat import ChatError,number
    from party_android_store import SESSION_DEVICES as D, SESSIONS as S, digest
    from party_android_trusted_devices import DEVICES as T
    K=md.tables['party_direct_keys']
    Q=md.tables['party_direct_queue']
    B=md.tables['party_direct_blocks']
    session=conn.execute(select(D.c.fingerprint,S.c.generation,S.c.expires).select_from(
        D.join(S,D.c.token_hash==S.c.token_hash).join(T,and_(T.c.user_id==D.c.user_id,T.c.fingerprint==D.c.fingerprint,T.c.revoked_at.is_(None),T.c.generation==S.c.generation))).where(D.c.user_id==uid,S.c.user_id==uid,
        D.c.token_hash==digest(token),S.c.expires>now)).first()
    if not session or not session.fingerprint:
        raise ChatError('direct_device_required',403)
    device=session.fingerprint
    mine=and_(K.c.uid==uid,K.c.device==device)
    def field(name,n):
        value=data.get(name)
        if not isinstance(value,str) or not re.fullmatch('[a-f0-9]{%s}'%n,value):
            raise ChatError('invalid_direct_id')
        return value
    def decode(name,low,high):
        value=data.get(name)
        if not isinstance(value,str) or len(value)>4*((high+2)//3):
            raise ChatError('invalid_direct_packet')
        try: raw=base64.b64decode(value,validate=True)
        except (ValueError,binascii.Error): raise ChatError('invalid_direct_packet')
        if not low<=len(raw)<=high: raise ChatError('invalid_direct_packet')
        return raw
    def encode(raw): return base64.b64encode(raw).decode('ascii')
    def target():
        peer=number(data.get('peer'))
        if peer==uid: raise ChatError('invalid_peer')
        return peer
    def allowed(peer):
        if conn.scalar(select(B.c.owner).where(or_(and_(B.c.owner==uid,B.c.peer==peer),
                                                   and_(B.c.owner==peer,B.c.peer==uid)))):
            raise ChatError('direct_unavailable',403)
    def discard(kid):
        conn.execute(delete(Q).where(or_(Q.c.source==kid,Q.c.target==kid)))
        conn.execute(delete(K).where(mine))
    if action=='direct_blocks':
        return {'peers':list(conn.scalars(select(B.c.peer).where(B.c.owner==uid)))}
    if action=='direct_block':
        peer=target()
        if type(data.get('blocked')) is not bool: raise ChatError('invalid_block')
        conn.execute(delete(B).where(B.c.owner==uid,B.c.peer==peer))
        if data['blocked']:
            if conn.scalar(select(func.count()).select_from(B).where(B.c.owner==uid))>=2000:
                raise ChatError('direct_block_limit',429)
            conn.execute(insert(B).values(owner=uid,peer=peer))
            conn.execute(delete(Q).where(or_(and_(Q.c.sender==uid,Q.c.recipient==peer),
                                              and_(Q.c.sender==peer,Q.c.recipient==uid))))
        return {'ok':True}
    old=conn.execute(select(K).where(mine)).mappings().first()
    if action=='direct_unregister':
        if old: discard(old['kid'])
        return {'ok':True}
    if action=='direct_register':
        raw=decode('public_key',32,2048)
        kid=hashlib.sha256(f"{uid}:{device}:{session.generation}:".encode()+raw).hexdigest()
        expire(conn,md,now)
        if old and old['kid']!=kid and old['expires']>now and old['generation']==session.generation:
            raise ChatError('direct_key_conflict',409)
        if conn.scalar(select(K.c.kid).where(K.c.kid==kid,~mine)):
            raise ChatError('direct_key_conflict',409)
        if old and old['generation']!=session.generation: discard(old['kid'])
        conn.execute(delete(K).where(mine))
        if conn.scalar(select(func.count()).select_from(K).where(K.c.uid==uid))>=10:
            raise ChatError('direct_device_limit',429)
        conn.execute(insert(K).values(uid=uid,device=device,generation=session.generation,
            kid=kid,public_key=raw,expires=min(session.expires,now+30*TTL)))
        return {'kid':kid}
    if not old or old['generation']!=session.generation or old['expires']<=now:
        raise ChatError('direct_registration_required',403)
    kid=old['kid']
    active=select(S.c.user_id).select_from(S.join(D,S.c.token_hash==D.c.token_hash).join(T,and_(T.c.user_id==D.c.user_id,T.c.fingerprint==D.c.fingerprint,T.c.revoked_at.is_(None),T.c.generation==S.c.generation))).where(
        S.c.user_id==K.c.uid,D.c.user_id==K.c.uid,D.c.fingerprint==K.c.device,
        S.c.generation==K.c.generation,S.c.expires>now).correlate(K).exists()
    if action=='direct_keys':
        peer=target()
        allowed(peer)
        rows=conn.execute(select(K.c.kid,K.c.public_key).where(K.c.uid==peer,K.c.expires>now,active))
        return {'keys':[{'kid':r.kid,'public_key':encode(r.public_key)} for r in rows]}
    if action=='direct_pull':
        filters=[]
        if 'peer' in data:
            peer=target()
            allowed(peer)
            filters.extend([Q.c.sender==peer,Q.c.source==field('source',64)])
        rows=conn.execute(select(Q).where(*filters,Q.c.recipient==uid,Q.c.target==kid,Q.c.expires>now,
            Q.c.state=='pending').order_by(Q.c.created,Q.c.nonce,Q.c.source).limit(4)).mappings()
        return {'packets':[dict(sender=r['sender'],source=r['source'],nonce=r['nonce'],
                                 payload=encode(r['payload'])) for r in rows]}
    peer=target()
    allowed(peer)
    if action=='direct_status' and 'nonces' in data:
        nonces=data['nonces']
        if not isinstance(nonces,list) or len(nonces)>100 or any(
            not isinstance(v,str) or not re.fullmatch('[a-f0-9]{32}',v) for v in nonces):
            raise ChatError('invalid_direct_id')
        rows=conn.execute(select(Q.c.nonce,Q.c.state).where(Q.c.sender==uid,Q.c.source==kid,
            Q.c.recipient==peer,Q.c.target==field('target',64),Q.c.nonce.in_(nonces),Q.c.expires>now))
        return {'states':{r.nonce:r.state for r in rows}}
    nonce=field('nonce',32)
    if action=='direct_ack':
        state=data.get('state')
        if state not in ('delivered','read'): raise ChatError('invalid_direct_state')
        cond=and_(Q.c.sender==peer,Q.c.recipient==uid,Q.c.source==field('source',64),
                  Q.c.target==kid,Q.c.nonce==nonce,Q.c.expires>now)
        previous=conn.scalar(select(Q.c.state).where(cond))
        if not previous: raise ChatError('direct_missing',404)
        if previous!='read' and previous!=state:
            conn.execute(update(Q).where(cond).values(state=state,payload=None,size=0))
        return {'ok':True}
    dest=field('target',64)
    cond=and_(Q.c.sender==uid,Q.c.source==kid,Q.c.recipient==peer,Q.c.target==dest,
              Q.c.nonce==nonce,Q.c.expires>now)
    row=conn.execute(select(Q.c.state,Q.c.digest).where(cond)).first()
    if action=='direct_status':
        return {'state':row.state if row else 'unknown'}
    if action!='direct_put': raise ChatError('unknown_action',404)
    if set(data)!={'peer','target','nonce','payload'}: raise ChatError('invalid_direct_packet')
    packet=decode('payload',48,MAX_PACKET)
    checksum=hashlib.sha256(packet).hexdigest()
    if row:
        if row.digest!=checksum: raise ChatError('direct_conflict',409)
        return {'state':row.state}
    if not conn.scalar(select(K.c.kid).where(K.c.uid==peer,K.c.kid==dest,K.c.expires>now,active)):
        raise ChatError('direct_unavailable',403)
    expire(conn,md,now)
    if conn.scalar(select(func.count()).select_from(Q).where(Q.c.sender==uid))>=4096:
        raise ChatError('direct_limit',429)
    for endpoint in (Q.c.sender==uid,Q.c.recipient==peer):
        if conn.scalar(select(func.count()).select_from(Q).where(endpoint,Q.c.state=='pending'))>=MAX_PENDING:
            raise ChatError('direct_limit',429)
    if (conn.scalar(select(func.sum(Q.c.size))) or 0)+len(packet)>MAX_TOTAL:
        raise ChatError('direct_limit',429)
    conn.execute(insert(Q).values(sender=uid,recipient=peer,source=kid,target=dest,nonce=nonce,
        payload=packet,size=len(packet),digest=checksum,created=now,expires=now+TTL,state='pending'))
    return {'state':'pending'}

def install_cleanup(app,engine,md):
    import asyncio
    import logging
    import time
    from db_offload import run_background_db
    def sweep():
        with engine.begin() as conn:
            expire(conn,md,time.time())
    async def worker():
        while True:
            try: await run_background_db(sweep,operation_label='android.direct.expire')
            except Exception:
                logging.getLogger(__name__).warning('Direct expiry sweep failed')
            await asyncio.sleep(300)
    async def lifecycle(_):
        task=asyncio.create_task(worker())
        try: yield
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
    app.cleanup_ctx.append(lifecycle)
