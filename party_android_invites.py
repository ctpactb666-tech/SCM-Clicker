"""Single claim shared by Telegram and Android. Private, round-scoped invitation inbox."""
import json
import time
from sqlalchemy import select
from collector_config import configured_collector, collector_round_token
from collector_ready import manual_invite_snapshot
from models import Settings, ParticipantRole
from config import config

def stage(db, slot, token):
    collector=configured_collector(db,slot)
    if not collector or collector_round_token(db,slot)!=token:
        return
    if slot==1:
        if db.get_setting('collection_test_mode','0')=='1':
            rows=[p for p in db.get_current_collection_roster(1) if p.role==ParticipantRole.GUEST or (p.role in (ParticipantRole.DONAT,ParticipantRole.RUBY) and (p.paid or p.approved_at is not None))]
        else:
            rows=db.get_eligible_participants()
    else:
        rows=db.get_collection_two_invite_recipients(None)
    recipients=sorted({abs(p.user_id) for p in rows if p.user_id and p.user_id!=collector['user_id'] and not (p.user_id<0 and abs(p.user_id)<1000000)})
    value=json.dumps(dict(token=token,created=time.time(),collector=collector,recipients=recipients),ensure_ascii=False)
    key=f'collection_android_invitation_{slot}'
    row=db.db.query(Settings).filter_by(key=key).first()
    if row is None: db.db.add(Settings(key=key,value=value))
    else: row.value=value

def staff_status(db):
    result=[]
    for slot in (1,2):
        token=collector_round_token(db,slot)
        if not token or not db.is_collection_roster_open(slot): continue
        ready=manual_invite_snapshot(db,slot)
        claimed=db._primary_live_setting(f'collection_ready_invite_claim_{slot}','')==token
        result.append(dict(slot=slot,round=token,available=bool(ready) and not claimed,sent=claimed,participants=ready['participants'] if ready else 0))
    return {'rounds':result}

def dispatch_data(slot, token):
    from database import Database
    with Database() as db:
        if not db.is_collection_roster_open(slot) or collector_round_token(db,slot)!=token: return None
        if db._primary_live_setting(f'collection_ready_invite_claim_{slot}','')!=token: return None
        raw=db._primary_live_setting(f'collection_android_invitation_{slot}','{}')
        try: saved=json.loads(raw)
        except (ValueError,TypeError): return None
        collector=configured_collector(db,slot)
        if not isinstance(saved,dict) or saved.get('token')!=token or not collector or collector!=saved.get('collector'): return None
        return dict(invite_collection_slot=slot,invite_round_token=token,invite_collector_from_setup=True,
                    invite_collector_id=collector['user_id'],invite_collector_name=collector['name'],
                    invite_collector_username=collector['username'],invite_collector_nick=collector['nick'],invite_collector_tag=collector['tag'])

def personal_events(conn,uid,now,rounds):
    from party_android_notifications import event_key
    keys={f'collection_android_invitation_{slot}':(slot,token) for slot,_,token in rounds if token}
    if not keys: return []
    events=[]
    for key,raw in conn.execute(select(Settings.key,Settings.value).where(Settings.key.in_(keys))):
        try:
            saved=json.loads(raw); slot,token=keys[key]; created=float(saved['created']); collector=saved['collector']
            if saved['token']!=str(token) or uid not in saved['recipients'] or not created<=now<created+300: continue
            events.append(dict(id='invite:'+event_key(slot,token),kind='invite',slot=slot,created=created,expires=created+300,
                title=f'Сбор №{slot} — входим в игру!',body='Собиратель готов. Откройте приглашение.',collector_nick=collector['nick'],collector_tag=collector['tag'],game_link=config.GAME_LINK))
        except (ValueError,TypeError,KeyError): continue
    return events
