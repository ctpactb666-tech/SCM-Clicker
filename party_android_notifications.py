"""Private native notification inbox. No Telegram broadcast or background push yet."""
import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from sqlalchemy import (Table, Column, BigInteger, String, Boolean, Float, select,
                        func, and_, or_, delete)
from party_android_profiles import upsert

PREFS = ('chat', 'support', 'receipts', 'reminder_30', 'reminder_15', 'reminder_10',
         'updates', 'sound', 'lockscreen_preview', 'collection_opened')
DEFAULTS = {key: key != 'lockscreen_preview' for key in PREFS}
TTL = 30 * 86400


def install(md):
    prefs = Table('party_android_notification_prefs', md,
        Column('uid', BigInteger, primary_key=True),
        *(Column(key, Boolean, nullable=False, default=value) for key, value in DEFAULTS.items()))
    seen = Table('party_android_notification_seen', md,
        Column('uid', BigInteger, primary_key=True), Column('event', String(96), primary_key=True),
        Column('seen_at', Float, nullable=False, index=True))
    return prefs, seen


def event_key(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def reminder_events(now, timezone, rounds, prefs):
    """Only current local-day, open, non-test rounds. No late catch-up bursts."""
    local = datetime.fromtimestamp(now, ZoneInfo(timezone))
    events = []
    for slot, walltime, token in rounds:
        if slot not in (1, 2) or not token or not isinstance(walltime, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', walltime):
            continue
        hour, minute = map(int, walltime.split(':'))
        start = local.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
        remaining = start - now
        # Windows partition the interval; after downtime send only the current reminder.
        threshold = next((m for m in (5, 10, 15, 30) if 0 < remaining <= m*60), None)
        if threshold is None or not prefs[f'reminder_{10 if threshold == 5 else threshold}']:
            continue
        events.append(dict(id='reminder:'+event_key(slot, token, local.date().isoformat(), walltime, threshold),
            kind='reminder', slot=slot, minutes=threshold, created=start-threshold*60,
            expires=start, title=f'Сбор №{slot}', body=f'До начала не более {threshold} минут'+('! Успейте принять участие.' if threshold == 5 else '')))
    return events


def staff_receipt_events(conn, now, snapshot=None):
    """Only current, unprocessed proofs, shared across staff."""
    from models import Settings, CollectionSlot, Participant, CollectionEntry, CollectionTopup
    from config import config
    if snapshot is None:
        settings=dict(conn.execute(select(Settings.key,Settings.value).where(Settings.key.in_(
            ('collection_open','collection_test_mode','collection_1_collector_round_token')))).all())
        slots={r.slot_number:r for r in conn.execute(select(CollectionSlot.__table__).where(CollectionSlot.slot_number.in_((1,2))))}
    else:
        _, settings, slots = snapshot
    events=[]
    def add(slot, uid, role, file_id, stamp, rnd, topup_id=None):
        role=getattr(role,'value',role)
        if role not in ('donat','ruby') or not file_id: return
        label='Дилер' if role=='donat' else 'Спонсор'
        if stamp and stamp.tzinfo is None: stamp=stamp.replace(tzinfo=ZoneInfo(config.BOT_TIMEZONE))
        created=min(now,stamp.timestamp()) if stamp else now
        events.append(dict(id='staff_receipt:'+event_key(slot,rnd,uid,file_id,topup_id),
            kind='staff_receipt',slot=slot,target_uid=uid,role=role,topup_id=topup_id,
            created=created,expires=now+300,title=f'Сбор №{slot} · Проверить чек',
            body=f'{label} · '+('докупка ожидает проверки' if topup_id is not None else 'новая заявка ожидает проверки')))
    if settings.get('collection_open')=='1' and settings.get('collection_test_mode')!='1' and (1 not in slots or slots[1].mode!='test'):
        p=Participant.__table__
        for r in conn.execute(select(p.c.user_id,p.c.pending_role,p.c.receipt_file_id,p.c.updated_at).where(p.c.receipt_status=='pending',p.c.receipt_file_id.is_not(None))):
            add(1,r.user_id,r.pending_role,r.receipt_file_id,r.updated_at,settings.get('collection_1_collector_round_token'))
    second=slots.get(2)
    if second and second.status=='open' and second.mode!='test':
        try: cfg=json.loads(second.settings_json or '{}')
        except (ValueError,TypeError): cfg={}
        rnd=cfg.get('collector_round_token') if isinstance(cfg,dict) else None
        e=CollectionEntry.__table__
        t=CollectionTopup.__table__
        from sqlalchemy import literal, cast, union_all
        entries=select(e.c.user_id,cast(e.c.role,String).label('role'),e.c.receipt_file_id,e.c.joined_at.label('stamp'),literal(None, type_=t.c.id.type).label('topup_id')).where(e.c.collection_id==second.id,e.c.receipt_status=='pending',e.c.receipt_file_id.is_not(None))
        topups=select(t.c.user_id,cast(t.c.role,String).label('role'),t.c.receipt_file_id,t.c.created_at.label('stamp'),t.c.id.label('topup_id')).where(t.c.collection_id==second.id,t.c.status=='pending_review',t.c.receipt_file_id.is_not(None))
        for r in conn.execute(union_all(entries,topups)):
            add(2,r.user_id,r.role,r.receipt_file_id,r.stamp,rnd,r.topup_id)
    return events


def _open_rounds(conn, uid):
    """Read authoritative SCM data; never accept dates or receipt statuses from clients."""
    from models import Settings, CollectionSlot, Participant, CollectionEntry, CollectionTopup
    from config import config
    keys = ('party_time','collection_open','collection_1_collector_round_token','collection_test_mode',f'primary_receipt_token:{uid}')
    settings = dict(conn.execute(select(Settings.key, Settings.value).where(Settings.key.in_(keys))).all())
    slots = {r.slot_number:r for r in conn.execute(select(CollectionSlot.__table__).where(CollectionSlot.slot_number.in_((1,2))))}
    rounds = []
    if settings.get('collection_open') == '1' and settings.get('collection_test_mode') != '1' and (1 not in slots or slots[1].mode != 'test'):
        rounds.append((1,settings.get('party_time'),settings.get('collection_1_collector_round_token')))
    second = slots.get(2)
    if second and second.status == 'open' and second.mode != 'test':
        try: cfg = json.loads(second.settings_json or '{}')
        except (TypeError, ValueError): cfg = {}
        if isinstance(cfg, dict): rounds.append((2,cfg.get('start_time'),cfg.get('collector_round_token')))
    return rounds, settings, slots


def staff_overlay_schedule(conn, uid, now, snapshot=None):
    """Only called after staff authorization. No participant data in the schedule."""
    from config import config
    rounds, _, _ = snapshot if snapshot is not None else _open_rounds(conn,uid)
    local = datetime.fromtimestamp(now, ZoneInfo(config.BOT_TIMEZONE))
    events=[]
    for slot, walltime, key in rounds:
        if not key or not isinstance(walltime,str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',walltime): continue
        hour,minute=map(int,walltime.split(':'))
        start=local.replace(hour=hour,minute=minute,second=0,microsecond=0).timestamp()
        if start<=now: continue
        events.append(dict(slot=slot,round=str(key),start_ms=int(start*1000),due_ms=int((start-600)*1000),time=walltime))
    return {'actor':uid,'events':events}


def live_events(conn, uid, now, prefs, snapshot=None):
    from config import config
    from models import Participant, CollectionEntry, CollectionTopup
    rounds, settings, slots = snapshot if snapshot is not None else _open_rounds(conn,uid)
    second=slots.get(2)
    events = reminder_events(now,config.BOT_TIMEZONE,rounds,prefs)
    from party_android_invites import personal_events
    events.extend(personal_events(conn,uid,now,rounds))
    if prefs.get('collection_opened',True) and rounds:
        from party_android_collections import AUDIT
        # Fetch the latest 100 launch records per active slot in one round trip.
        active_slots=[slot for slot, _, token in rounds if token]
        ranked=select(AUDIT.c.slot,AUDIT.c.detail,AUDIT.c.created,func.row_number().over(partition_by=AUDIT.c.slot,order_by=AUDIT.c.id.desc()).label('rank')).where(AUDIT.c.action=='open_round',AUDIT.c.slot.in_(active_slots),AUDIT.c.created>=now-TTL,AUDIT.c.created<=now).subquery()
        launches={slot:[] for slot in active_slots}
        if active_slots:
            for row in conn.execute(select(ranked).where(ranked.c.rank<=100).order_by(ranked.c.slot,ranked.c.rank)):
                launches[row.slot].append(row)
        for slot, walltime, token in rounds:
            if not token: continue
            # Match the actual published round ID, not the mutable schedule.
            for row in launches[slot]:
                try: same=str(json.loads(row.detail).get('round'))==str(token)
                except (TypeError,ValueError,AttributeError): continue
                if same:
                    events.append(dict(id='open:'+event_key(slot,token),kind='collection_opened',slot=slot,created=row.created,expires=row.created+TTL,title=f'Сбор №{slot}',body='Открыта запись на сбор'))
                    break
    if prefs['receipts']:
        p=Participant.__table__
        rows=[(1,r.receipt_status,settings.get(f'primary_receipt_token:{uid}') or r.receipt_file_id,r.updated_at) for r in conn.execute(select(p.c.receipt_status,p.c.receipt_file_id,p.c.updated_at).where(p.c.user_id==uid,p.c.receipt_status.in_(('pending','approved','rejected'))))]
        if second:
            e=CollectionEntry.__table__
            rows += [(2,r.receipt_status,r.receipt_file_id,r.approved_at or r.joined_at) for r in conn.execute(select(e.c.receipt_status,e.c.receipt_file_id,e.c.approved_at,e.c.joined_at).where(e.c.user_id==uid,e.c.collection_id==second.id,e.c.receipt_status.in_(('pending','approved','rejected'))))]
            t=CollectionTopup.__table__
            rows += [(2,r.status,f'topup:{r.id}:{r.request_key}',r.reviewed_at) for r in conn.execute(select(t.c.id,t.c.request_key,t.c.status,t.c.reviewed_at).where(t.c.user_id==uid,t.c.collection_id==second.id,t.c.status.in_(('approved','rejected')),t.c.reviewed_at.is_not(None),t.c.reviewed_at>=datetime.fromtimestamp(now-TTL,ZoneInfo(config.BOT_TIMEZONE)).replace(tzinfo=None)).order_by(t.c.reviewed_at.desc()).limit(100))]
        for slot,status,file_id,stamp in rows:
            if status not in ('pending','approved','rejected') or not file_id or stamp is None: continue
            # Legacy timestamps are naive; treat as bot local time for the display/safety window.
            if stamp.tzinfo is None: stamp=stamp.replace(tzinfo=ZoneInfo(config.BOT_TIMEZONE))
            created=min(now,stamp.timestamp())
            if created < now-TTL: continue
            events.append(dict(id='receipt:'+event_key(slot,file_id,status),kind='receipt',slot=slot,
                created=created,expires=created+TTL,title=f'Чек · Сбор №{slot}',
                body={'pending':'Ваша заявка отправлена на проверку','approved':'Ваша заявка подтверждена','rejected':'Ваша заявка отклонена'}[status],status=status))
    return events


def handle(conn, uid, staff, now, action, data, *, live=None):
    # Imported here to avoid a circular dependency and share the exact room ACL.
    from party_android_chat import ROOM, MEMBER, MSG, READ, PREF, NOTICE_SEEN, ChatError
    row=conn.execute(select(PREF).where(PREF.c.uid==uid)).mappings().first()
    prefs={k: bool(row[k]) if row else v for k,v in DEFAULTS.items()}
    if action=='notification_settings':
        return {'settings':prefs}
    if action=='notification_settings_set':
        if not data or any(k not in DEFAULTS or type(v) is not bool for k,v in data.items()):
            raise ChatError('invalid_settings')
        prefs.update(data)
        upsert(conn,PREF,{'uid':uid},prefs)
        return {'settings':prefs}
    visible=or_(ROOM.c.kind=='public',and_(ROOM.c.kind=='support',True if staff else ROOM.c.owner==uid),
                and_(ROOM.c.kind.in_(('private','closed')),ROOM.c.id.in_(select(MEMBER.c.room).where(MEMBER.c.uid==uid))))
    kinds=[]
    if prefs['chat']: kinds.extend(('public','private','closed'))
    if prefs['support']: kinds.append('support')
    # Group unread messages by room. Only the authenticated SCM public chat feed
    # may expose a short preview. FCM remains a generic refresh event.
    query=(select(ROOM.c.id,ROOM.c.title,ROOM.c.kind,func.max(MSG.c.id).label('latest'),
                  func.max(MSG.c.created).label('created'),func.count().label('count'))
        .select_from(ROOM.join(MSG,MSG.c.room==ROOM.c.id).outerjoin(READ,and_(READ.c.room==ROOM.c.id,READ.c.uid==uid)))
        .where(ROOM.c.archived.is_(False),visible,ROOM.c.kind.in_(kinds),MSG.c.deleted.is_(False),MSG.c.uid!=uid,
               MSG.c.id>func.coalesce(READ.c.last_read,0),MSG.c.created>now-TTL)
        .group_by(ROOM.c.id,ROOM.c.title,ROOM.c.kind).order_by(func.max(MSG.c.id).desc()).limit(100))
    events=[dict(id=f'chat:{r.latest}',kind='support' if r.kind=='support' else 'chat',room=r.id,
                 created=r.created,expires=r.created+TTL,title='Поддержка' if r.kind=='support' else r.title,
                 body='Новые сообщения',count=r.count) for r in conn.execute(query)] if kinds else []
    # Resolve only the newest already-authorized public SCM event. Do not expose
    # previews from private rooms or support, even when a staff member is viewing them.
    for event in events:
        if event['room'] != 'scm' or event['kind'] != 'chat':
            continue
        latest=int(event['id'].split(':',1)[1])
        message=conn.execute(select(MSG.c.body).where(MSG.c.id==latest,MSG.c.room=='scm',
            MSG.c.deleted.is_(False),MSG.c.uid!=uid)).scalar_one_or_none()
        if message:
            words=message.split()
            excerpt=' '.join(words[:3])[:72]
            if excerpt:
                event['body']=excerpt+('…' if len(words)>3 or len(' '.join(words[:3]))>72 else '')
    snapshot=_open_rounds(conn,uid) if live is live_events else None
    if live is live_events: events.extend(live(conn,uid,now,prefs,snapshot=snapshot))
    elif live is not None: events.extend(live(conn,uid,now,prefs))
    tasks=staff_receipt_events(conn,now,snapshot=snapshot) if staff and live is live_events else []
    active_tasks=[e['id'] for e in tasks]
    if prefs['receipts']: events.extend(tasks)
    # Android APK update notifications now come from the GitHub Releases updater.
    # Do not advertise historical Bothost catalogue records as current releases.
    events=sorted(events,key=lambda e:(e['kind']=='staff_receipt',e['created'],e['id']),reverse=True)[:100]
    if action=='notification_ack':
        key=data.get('id')
        if not isinstance(key,str) or key not in {e['id'] for e in events}: raise ChatError('not_found',404)
        if key in active_tasks: return {'ok':True,'pending':True}
        upsert(conn,NOTICE_SEEN,{'uid':uid,'event':key},{'seen_at':now})
        # Bounded retention; old events cannot reappear because their source has expired.
        conn.execute(delete(NOTICE_SEEN).where(NOTICE_SEEN.c.uid==uid,NOTICE_SEEN.c.seen_at<now-TTL))
        return {'ok':True}
    seen=set(conn.scalars(select(NOTICE_SEEN.c.event).where(NOTICE_SEEN.c.uid==uid,NOTICE_SEEN.c.event.in_([e['id'] for e in events])))) if events else set()
    for e in events: e['read']=e['id'] in seen and e['kind']!='staff_receipt'
    return {'notifications':events,'unread':sum(not e['read'] for e in events),'settings':prefs,
            'delivery':'in_app','lockscreen_preview':prefs['lockscreen_preview'],'active_staff_tasks':active_tasks,
            'overlay_schedule':staff_overlay_schedule(conn,uid,now,snapshot=snapshot) if staff and live is live_events else None}
