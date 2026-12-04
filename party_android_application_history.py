"""Current-round staff applications, with exact proof and verdict history."""
import hashlib
import hmac
import json
import time
from datetime import datetime
from party_android_chat import ChatError


def reviewer(db, actor):
    from config import config
    from models import Participant
    if not actor:
        return '', ''
    p=db.db.query(Participant).filter_by(user_id=actor).first()
    name=(p.name or p.game_nickname or p.username or str(actor)) if p else str(actor)
    return name, 'superadmin' if actor in config.ADMIN_IDS else 'admin'


def record_decision(db,slot,p,status,actor,approval_id,*,primary_draft=False,topup=None):
    from models import ReceiptApplicationDecision
    rnd=db.android_round_token(slot)
    file=topup.receipt_file_id if topup is not None else p.receipt_file_id
    if not rnd or not file:
        return
    role=topup.role if topup is not None else (p.pending_role if primary_draft else p.role)
    role=getattr(role,'value',role)
    if role not in ('donat','ruby'):
        return
    name,staff_role=reviewer(db,actor)
    tickets=(topup.quantity if role=='donat' else 0) if topup is not None else (p.pending_tickets if primary_draft else p.tickets)
    diamonds=(topup.quantity if role=='ruby' else 0) if topup is not None else (p.pending_ruby_amount if primary_draft else p.ruby_amount)
    price=topup.total_price if topup is not None else (p.pending_total_price if primary_draft else p.total_price)
    db.db.add(ReceiptApplicationDecision(slot=slot,round_token=rnd,user_id=p.user_id,topup_id=topup.id if topup is not None else None,
        receipt_file_id=file,nickname=p.game_nickname or '',tag=p.game_tag or '',role=role,tickets=int(tickets or 0),diamonds=int(diamonds or 0),
        price=int(price or 0),status=status,reviewer_id=actor,reviewer_name=name,reviewer_role=staff_role,approval_id=approval_id))


def digest(file):
    return hashlib.sha256(file.encode()).hexdigest()


def active_round(db,slot):
    if not db.is_collection_roster_open(slot): return ''
    return db.android_round_token(slot)


def _batched_lookup(db, model, column, values):
    """Bound IN-list size for SQLite and PostgreSQL; never query once per card."""
    keys=list(set(values))
    for i in range(0,len(keys),400):
        yield from db.db.query(model).filter(column.in_(keys[i:i+400])).all()


def applications(db,role):
    from models import ReceiptApplicationDecision, ReceiptApproval, Participant, Settings
    from config import config
    from party_android_notifications import staff_receipt_events, event_key
    from party_android_receipts import receipt_row
    from receipt_discipline import staff_values, protected
    pending=staff_receipt_events(db.db.connection(),time.time())
    tasks=[]
    current_staff=set(staff_values(db.db.query(Settings).filter_by(key='dynamic_admin_ids').first()))
    decorations=[]
    def decorate(row,actor,aid,name='',staff_role=''):
        decorations.append((row,actor,aid,name,staff_role))
        return row
    for slot in (1,2):
        rnd=active_round(db,slot)
        if not rnd: continue
        decided=db.db.query(ReceiptApplicationDecision).filter_by(slot=slot,round_token=rnd).order_by(ReceiptApplicationDecision.id.desc()).all()
        represented=set()
        for p in decided:
            represented.add((p.user_id,p.topup_id,digest(p.receipt_file_id),p.status))
            row=dict(id='decision:'+str(p.id),decision_id=p.id,slot=slot,round=rnd,uid=p.user_id,target_uid=p.user_id,topup_id=p.topup_id,
                role=p.role,nick=p.nickname,nickname=p.nickname,tag=p.tag,tickets=p.tickets,diamonds=p.diamonds,price=p.price,status=p.status,
                has_receipt=True,view_token=digest(p.receipt_file_id),record_at=p.reviewed_at.isoformat(),record_at_label='Проверено (UTC)')
            tasks.append(decorate(row,p.reviewer_id,p.approval_id,p.reviewer_name,p.reviewer_role))
        candidates=db.db.query(Participant).filter(Participant.receipt_file_id.is_not(None),Participant.receipt_status.in_(('pending','approved','rejected'))).all() if slot==1 else db.get_collection_entries(2)
        entries={p.user_id:p for p in candidates} if slot==2 else {}
        review_keys={f'scm2_review:{p.user_id}' for p in candidates if slot==2 and p.receipt_status=='approved' and p.receipt_file_id and (p.user_id,None,digest(p.receipt_file_id),p.receipt_status) not in represented}
        legacy_reviews={p.key:p.value for p in _batched_lookup(db,Settings,Settings.key,review_keys)}
        for p in candidates:
            if not p.receipt_file_id or p.receipt_status not in ('pending','approved','rejected'): continue
            proof=digest(p.receipt_file_id)
            if p.receipt_status!='pending' and (p.user_id,None,proof,p.receipt_status) in represented: continue
            row=receipt_row(db,slot,p)
            row.update(id='staff_receipt:'+event_key(slot,rnd,p.user_id,p.receipt_file_id,None),round=rnd,target_uid=p.user_id,nickname=row['nick'],view_token=proof)
            actor=aid=None
            if slot==2 and p.receipt_status=='approved':
                saved=legacy_reviews.get(f'scm2_review:{p.user_id}')
                try:
                    v=json.loads(saved) if saved else {}
                    if v.get('entry_id')==p.id and v.get('proof')==proof and p.approved_at and v.get('approved_at')==p.approved_at.isoformat():
                        actor=v.get('actor');aid=v.get('approval_id')
                except (ValueError,TypeError,AttributeError): pass
            tasks.append(decorate(row,actor,aid))
        if slot==2:
            for p in db.get_collection_two_topups():
                if not p.receipt_file_id or p.status not in ('pending_review','approved','rejected'): continue
                status='pending' if p.status=='pending_review' else p.status
                proof=digest(p.receipt_file_id)
                if status!='pending' and (p.user_id,p.id,proof,status) in represented: continue
                entry=entries.get(p.user_id)
                row=dict(id='staff_receipt:'+event_key(2,rnd,p.user_id,p.receipt_file_id,p.id),round=rnd,slot=2,uid=p.user_id,target_uid=p.user_id,topup_id=p.id,
                    role=p.role,nick=entry.game_nickname if entry else '',nickname=entry.game_nickname if entry else '',tag=entry.game_tag if entry else '',
                    tickets=p.quantity if p.role=='donat' else 0,diamonds=p.quantity if p.role=='ruby' else 0,price=p.total_price,status=status,
                    has_receipt=True,view_token=proof,record_at=(p.reviewed_at or p.created_at).isoformat(),record_at_label='Обновлено')
                tasks.append(decorate(row,p.reviewed_by,None))
    pending_ids={p['id'] for p in pending}
    # Exclude non-reviewable pending rows (test mode, invalid role, closed collection).
    tasks=[r for r in tasks if r['status']!='pending' or r['id'] in pending_ids]
    # Resolve the current Telegram display name in one batch, never substitute
    # the current game nickname/tag for the historical receipt identity.
    ids={abs(r['uid']) for r in tasks if r['uid']}
    visible_ids={id(r) for r in tasks}
    decorations=[d for d in decorations if id(d[0]) in visible_ids]
    approvals={p.id:p for p in _batched_lookup(db,ReceiptApproval,ReceiptApproval.id,{aid for _,_,aid,_,_ in decorations if aid})}
    ids.update(actor for _,actor,_,name,_ in decorations if actor and not name)
    profiles={p.user_id:p for p in _batched_lookup(db,Participant,Participant.user_id,ids)}
    for row,actor,aid,name,staff_role in decorations:
        approval=approvals.get(aid)
        if approval and (approval.admin_id!=actor or approval.player_id!=row['uid']): approval=None
        if actor and not name:
            person=profiles.get(actor)
            name=(person.name or person.game_nickname or person.username or str(actor)) if person else str(actor)
            staff_role='superadmin' if actor in config.ADMIN_IDS else 'admin'
        row.update(reviewer_id=actor,reviewer_name=name,reviewer_role=staff_role,
            approval_id=approval.id if approval else None,warning_level=approval.level if approval else None,
            can_warn=bool(role=='superadmin' and approval and approval.level is None and not protected(actor) and str(actor) in current_staff))
    for row in tasks:
        uid=row['uid']
        person=profiles.get(abs(uid))
        row['telegram_name']=(person.name or '') if person else ''
        row['game_profile']=2 if uid<0 else 1
    tasks.sort(key=lambda r:(r['record_at'],r.get('decision_id',0)),reverse=True)
    tasks.sort(key=lambda r:r['status']!='pending')
    return {'tasks':tasks,'count':sum(r['status']=='pending' for r in tasks)}


def application_media(db,data):
    from models import ReceiptApplicationDecision
    slot=data.get('slot');rnd=data.get('round');uid=data.get('uid');proof=data.get('view_token');decision=data.get('decision_id',0);topup=data.get('topup_id',0)
    if type(slot) is not int or slot not in (1,2) or type(uid) is not int or not uid or not isinstance(proof,str) or len(proof)!=64 or type(decision) is not int or type(topup) is not int:
        raise ChatError('invalid_request')
    if not rnd or rnd!=active_round(db,slot): raise ChatError('stale_selection',409)
    if decision:
        p=db.db.get(ReceiptApplicationDecision,decision)
        if not p or (p.slot,p.round_token,p.user_id,p.topup_id or 0)!=(slot,rnd,uid,topup): raise ChatError('stale_selection',409)
    elif topup and slot==2:
        p=db.get_collection_two_topup(topup)
        if not p or p.user_id!=uid or p.status not in ('pending_review','approved','rejected'): raise ChatError('stale_selection',409)
    else:
        p=db.get_participant(uid) if slot==1 else db.get_collection_entry(2,uid)
        if not p or p.receipt_status not in ('pending','approved','rejected'): raise ChatError('stale_selection',409)
    if not p.receipt_file_id or not hmac.compare_digest(digest(p.receipt_file_id),proof): raise ChatError('stale_selection',409)
    return p.receipt_file_id
