"""Minimal immutable completed-round rosters and per-staff checklist marks.
No phone, receipt, payment or Telegram credentials are included."""
import json
import time
from sqlalchemy import Table, Column, Integer, BigInteger, String, Text, select, delete, and_
from party_android_chat import ChatError

HISTORY = MARK = None
def install(md):
    global HISTORY, MARK
    HISTORY=Table('party_android_shortlist_history',md,
        Column('slot',Integer,primary_key=True,autoincrement=False),
        Column('round_key',String(128),primary_key=True),
        Column('created',BigInteger,nullable=False,index=True),
        Column('rows_json',Text,nullable=False))
    MARK=Table('party_android_shortlist_mark',md,
        Column('actor',BigInteger,primary_key=True,autoincrement=False),
        Column('slot',Integer,primary_key=True,autoincrement=False),
        Column('round_key',String(128),primary_key=True),
        Column('target',BigInteger,primary_key=True,autoincrement=False))

def clean(value):
    return ''.join(c if c.isprintable() else ' ' for c in str(value or '')).strip()[:160]

def quantities(p, role):
    # Counts belong to this confirmed round, not the user's wallet.
    return {'tickets': int(p.tickets or 0) if role == 'donat' else 0,
            'diamonds': int(p.ruby_amount or 0) if role == 'ruby' else 0}

def rows(db,slot):
    if slot==1:
        entries=db.get_eligible_participants()
        values=[dict(uid=p.user_id,role=p.role.value,nick=clean(p.game_nickname or p.name),tag=clean(p.game_tag),**quantities(p,p.role.value)) for p in entries]
    else:
        entries=db.get_collection_entries(2)
        values=[dict(uid=p.user_id,role=p.role,nick=clean(p.game_nickname or p.display_name),tag=clean(p.game_tag),**quantities(p,p.role)) for p in entries if (
            p.role=='guest' and p.is_guest and p.approved_at is not None and p.receipt_status!='rejected'
            or p.role in ('donat','ruby') and p.receipt_status=='approved')]
    return sorted(values,key=lambda r:({'donat':0,'ruby':1,'guest':2}.get(r['role'],3),r['nick'].casefold(),r['uid']))

def stage(db,slot,slot_row=None):
    """Called inside the existing finish transaction, before clearing."""
    key=db.android_round_token(slot,slot_row)
    if not key or len(key)>128: return
    data=rows(db,slot)
    if not data: return
    cond=and_(HISTORY.c.slot==slot,HISTORY.c.round_key==key)
    if db.db.execute(select(HISTORY.c.slot).where(cond)).first(): return
    db.db.execute(HISTORY.insert().values(slot=slot,round_key=key,created=int(time.time()),rows_json=json.dumps(data,ensure_ascii=False)))

def selected(db,slot,key=None):
    if key is None:
        if db.is_collection_roster_open(slot):
            return db.android_round_token(slot),rows(db,slot),'active',None
        record=db.db.execute(select(HISTORY).where(HISTORY.c.slot==slot).order_by(HISTORY.c.created.desc(),HISTORY.c.round_key.desc()).limit(1)).mappings().first()
    else:
        if db.is_collection_roster_open(slot) and key==db.android_round_token(slot):
            return key,rows(db,slot),'active',None
        record=db.db.execute(select(HISTORY).where(HISTORY.c.slot==slot,HISTORY.c.round_key==key)).mappings().first()
    if record: return record['round_key'],json.loads(record['rows_json']),'finished',record['created']
    if key is not None: raise ChatError('not_found',404)
    return '',[],'unavailable',None

def call(db,actor,action,data):
    slot=data.get('slot')
    if type(slot) is not int or slot not in (1,2): raise ChatError('invalid_slot')
    if action=='shortlist_history':
        before=data.get('before',2**63-1)
        if type(before) is not int or not 0<before<2**63: raise ChatError('invalid_request')
        records=db.db.execute(select(HISTORY.c.round_key,HISTORY.c.created).where(HISTORY.c.slot==slot,HISTORY.c.created<before).order_by(HISTORY.c.created.desc()).limit(50)).mappings().all()
        return {'rows':[dict(r) for r in records]}
    key=data.get('round')
    if key is not None and (not isinstance(key,str) or not 1<=len(key)<=128): raise ChatError('invalid_request')
    if action=='shortlist_mark':
        target=data.get('uid'); done=data.get('done')
        if key is None or type(target) is not int or type(done) is not bool: raise ChatError('invalid_request')
        try:
            db._lock_primary_collection_capacity()
            db._android_check_receipt_admin(actor)
            actual,roster,_,_=selected(db,slot,key)
            if actual!=key or not any(r['uid']==target for r in roster): raise ChatError('stale_selection',409)
            cond=and_(MARK.c.actor==actor,MARK.c.slot==slot,MARK.c.round_key==key,MARK.c.target==target)
            db.db.execute(delete(MARK).where(cond))
            if done: db.db.execute(MARK.insert().values(actor=actor,slot=slot,round_key=key,target=target))
            db.db.commit()
            return {'done':done,'uid':target}
        except PermissionError as exc: raise ChatError('forbidden',403) from exc
        finally: db.db.rollback()
    actual,roster,status,created=selected(db,slot,key)
    marks=set(db.db.execute(select(MARK.c.target).where(MARK.c.actor==actor,MARK.c.slot==slot,MARK.c.round_key==actual)).scalars())
    return {'slot':slot,'round':actual,'status':status,'created':created,'participants':[dict(r,done=r['uid'] in marks) for r in roster]}
