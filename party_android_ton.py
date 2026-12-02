"""Read-only TON mainnet reconciliation. No signing keys, withdrawals or client-confirmed payments."""
import asyncio
import base64
import binascii
import logging
import os
import re
import secrets
import time
from decimal import Decimal
from sqlalchemy import Table, Column, String, BigInteger, Float, Text, select, insert, update, func
from party_android_about import WALLET

LOG = logging.getLogger(__name__)
LIFETIME = 86400
GRACE = 30 * 86400
API = 'https://toncenter.com/api/v3/transactions'

def install(md):
    return Table('party_android_ton_invoices', md,
        Column('memo', String(48), primary_key=True),
        Column('uid', BigInteger, nullable=False, index=True),
        Column('nickname', String(100), nullable=False),
        Column('requested', BigInteger, nullable=False),
        Column('received', BigInteger),
        Column('tx', String(64), unique=True),
        Column('comment', String(300), nullable=False, default=''),
        Column('created', Float, nullable=False),
        Column('paid', Float))

def table():
    from party_android_chat import ROOM
    return ROOM.metadata.tables['party_android_ton_invoices']

def raw_address(value):
    if not isinstance(value,str): return None
    if re.fullmatch(r'-?\d+:[a-fA-F0-9]{64}',value):
        wc, account=value.split(':')
        return str(int(wc))+':'+account.lower()
    try:
        b=base64.b64decode(value+'='*((-len(value))%4),altchars=b'-_',validate=True)
        if len(b)!=36 or b[0] not in (0x11,0x51) or binascii.crc_hqx(b[:-2],0)!=int.from_bytes(b[-2:],'big'): return None
        return str(int.from_bytes(b[1:2],'big',signed=True))+':'+b[2:34].hex()
    except (ValueError,TypeError): return None

def hash_hex(value):
    if not isinstance(value,str): return None
    if re.fullmatch(r'[a-fA-F0-9]{64}',value): return value.lower()
    try:
        b=base64.b64decode(value+'='*((-len(value))%4),altchars=b'-_',validate=True)
        return b.hex() if len(b)==32 else None
    except (ValueError,TypeError): return None

def integer(value):
    if type(value) is int: return value
    if isinstance(value,str) and re.fullmatch(r'[0-9]{1,30}',value): return int(value)
    raise ValueError('invalid integer')

def confirmed_credit(tx):
    """Only final successful ordinary incoming TON transfer to the configured wallet."""
    try:
        if not isinstance(tx,dict) or tx.get('emulated') is True or integer(tx.get('mc_block_seqno'))<=0: return None
        if raw_address(tx.get('account'))!=raw_address(WALLET): return None
        desc=tx['description']; msg=tx['in_msg']
        if desc.get('aborted') is not False or desc.get('destroyed') is True: return None
        if not isinstance(tx.get('out_msgs'),list) or tx['out_msgs']: return None
        if raw_address(msg.get('destination'))!=raw_address(WALLET) or not raw_address(msg.get('source')) or msg.get('bounced') is not False: return None
        if msg.get('value_extra_currencies'): return None
        compute=desc.get('compute_ph') or {}
        if compute.get('success') is False and compute.get('skipped') is not True: return None
        action=desc.get('action') or {}
        if action and action.get('success') is not True: return None
        decoded=msg['message_content']['decoded']
        if decoded.get('type',decoded.get('@type'))!='text_comment': return None
        memo=decoded.get('comment')
        if not isinstance(memo,str) or not re.fullmatch(r'SCM-[0-9a-f]{32}',memo): return None
        if integer(msg.get('opcode'))!=0: return None
        gross=integer(msg['value']); fees=integer(tx['total_fees'])
        before=integer(tx['account_state_before']['balance']); after=integer(tx['account_state_after']['balance'])
        net=after-before
        h=hash_hex(tx.get('hash')); when=integer(tx.get('now'))
        if not h or not 0<net<=gross<=10**16 or fees<0 or net!=gross-fees or when<=0: return None
        return dict(memo=memo,tx=h,gross=gross,received=net,paid=when)
    except (KeyError,TypeError,ValueError,AttributeError): return None

def create_invoice(conn,uid,nickname,now,data):
    from party_android_chat import ChatError
    if data.get('consent') is not True: raise ChatError('confirmation_required')
    amount=data.get('amount')
    if not isinstance(amount,str) or not re.fullmatch(r'[0-9]{1,7}(?:\.[0-9]{1,9})?',amount): raise ChatError('invalid_amount')
    requested=int(Decimal(amount)*1000000000)
    if not 0<requested<=10**16: raise ChatError('invalid_amount')
    t=table()
    if (conn.scalar(select(func.count()).select_from(t).where(t.c.uid==uid,t.c.created>=now-LIFETIME,t.c.paid.is_(None))) or 0)>=5:
        raise ChatError('rate_limited',429)
    memo='SCM-'+secrets.token_hex(16)
    conn.execute(insert(t).values(memo=memo,uid=uid,nickname=nickname[:100],requested=requested,created=now,comment=''))
    return dict(memo=memo,requested=requested,wallet=WALLET,expires=now+LIFETIME)

def add_comment(conn,uid,data):
    from party_android_chat import ChatError
    memo=data.get('memo'); comment=data.get('comment')
    if not isinstance(memo,str) or not re.fullmatch(r'SCM-[0-9a-f]{32}',memo): raise ChatError('invalid_text')
    if not isinstance(comment,str) or len(comment)>300 or '\x00' in comment: raise ChatError('invalid_text')
    t=table()
    count=conn.execute(update(t).where(t.c.memo==memo,t.c.uid==uid,t.c.paid.is_not(None)).values(comment=comment.strip())).rowcount
    if not count: raise ChatError('payment_not_confirmed',409)
    return {'saved':True}

def overview(conn,uid,now):
    t=table()
    from party_android_donation_feed import table as visibility_table, root_ids
    visibility=visibility_table();roots=root_ids()
    public=[]
    for r in conn.execute(select(t.c.uid,t.c.nickname,t.c.received.label('amount_nano'),t.c.comment,t.c.paid.label('created'),visibility.c.anonymous)
        .select_from(t.outerjoin(visibility,(visibility.c.kind=='ton')&(visibility.c.payment==t.c.memo)))
        .where(t.c.paid.is_not(None)).order_by(t.c.paid.desc()).limit(30)).mappings():
        row=dict(r)
        private=row.pop('anonymous') is True or row['uid'] in roots
        if private:
            row.update(uid=0,nickname='Анонимное пожертвование',comment='')
        public.append(row)
    own=[]
    for r in conn.execute(select(t.c.memo,t.c.requested,t.c.received,t.c.created,t.c.paid,t.c.comment).where(t.c.uid==uid).order_by(t.c.created.desc()).limit(20)).mappings():
        row=dict(r);row['status']='approved' if row['paid'] is not None else 'expired' if now>row['created']+LIFETIME else 'pending'
        row['amount_nano']=row['received'] if row['paid'] is not None else row['requested']
        own.append(row)
    return public,own

def pending_start(engine,now):
    t=table()
    with engine.connect() as conn:
        return conn.scalar(select(func.min(t.c.created)).where(t.c.paid.is_(None),t.c.created>=now-GRACE))

def settle(engine,credits,now):
    t=table();count=0
    with engine.begin() as conn:
        if conn.dialect.name=='sqlite': conn.exec_driver_sql('BEGIN IMMEDIATE')
        elif conn.dialect.name=='postgresql':
            from sqlalchemy import text
            conn.execute(text('SELECT pg_advisory_xact_lock(1935894637, 35)'))
        else: raise RuntimeError('unsupported database')
        for c in sorted(credits,key=lambda item:item['paid']):
            row=conn.execute(select(t).where(t.c.memo==c['memo'],t.c.paid.is_(None))).mappings().first()
            if not row or not int(row['created'])<=c['paid']<=row['created']+LIFETIME or c['paid']>now or c['gross']<row['requested']: continue
            if conn.scalar(select(t.c.memo).where(t.c.tx==c['tx'])): continue
            count+=conn.execute(update(t).where(t.c.memo==row['memo'],t.c.paid.is_(None)).values(tx=c['tx'],received=c['received'],paid=c['paid'])).rowcount
    return count

def install_worker(app,engine):
    from aiohttp import ClientSession, ClientTimeout
    from db_offload import run_background_db
    from party_android_auth import enabled
    async def loop():
        headers={'Accept':'application/json'}
        if os.getenv('SCM_TONCENTER_API_KEY'): headers['X-API-Key']=os.environ['SCM_TONCENTER_API_KEY']
        async with ClientSession(timeout=ClientTimeout(total=15),headers=headers) as client:
            while True:
                try:
                    if enabled():
                        now=time.time()
                        start=await run_background_db(pending_start,engine,now)
                        if start is not None:
                            # Fixed time range and decreasing LT, avoiding offset drift as new blocks arrive.
                            end_lt=None
                            for _ in range(100):
                                params=dict(account=WALLET,start_utime=str(max(0,int(start))),end_utime=str(int(now)),sort='desc',limit='100')
                                if end_lt is not None: params['end_lt']=str(end_lt)
                                async with client.get(API,params=params,allow_redirects=False) as response:
                                    response.raise_for_status()
                                    body=await response.json()
                                rows=body['transactions']
                                if not isinstance(rows,list): raise ValueError('invalid transaction list')
                                credits=[c for tx in rows if (c:=confirmed_credit(tx)) is not None]
                                if credits:
                                    count=await run_background_db(settle,engine,credits,now)
                                    if count: LOG.info('SCM TON donations confirmed: %s',count)
                                if len(rows)<100: break
                                end_lt=min(integer(tx['lt']) for tx in rows)-1
                                if end_lt<0: break
                                await asyncio.sleep(1.1)
                            else: LOG.warning('SCM TON scan reached page limit; payments remain pending')
                except asyncio.CancelledError: raise
                except Exception as exc: LOG.warning('SCM TON verification deferred: %s',type(exc).__name__)
                await asyncio.sleep(30)
    async def context(application):
        task=asyncio.create_task(loop())
        try: yield
        finally:
            task.cancel()
            try: await task
            except asyncio.CancelledError: pass
    app.cleanup_ctx.append(context)
