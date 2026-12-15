"""Separate slot-two topups, sharing the Telegram lifecycle and original proof."""
import hashlib,json,re
from party_android_chat import ChatError


def check_round(db,uid,profile,rnd,slot=None):
    db._android_guest_identity(uid,profile)
    slot=slot or db.get_collection_slot(2)
    db._android_check_round(2,rnd,slot,required=True)
    if not slot or slot.status!='open' or slot.mode=='test': raise ValueError('Сбор №2 закрыт или тестовый')
    db._ensure_collection_receipt_window(2,slot)
    entry=db.get_collection_entry(2,profile)
    if not entry or entry.role not in ('donat','ruby') or entry.receipt_status not in ('approved','not_required'):
        raise ValueError('Докупка доступна подтверждённым участникам')
    return slot,entry


def quote(db,uid,profile,rnd,qty,slot=None):
    slot,entry=check_round(db,uid,profile,rnd,slot)
    from party_android_payment import TERMS,SPONSOR_TERMS,details
    tariffs=db.get_collection_two_tariffs()
    if not tariffs: raise ValueError('Тарифы не настроены')
    if entry.role=='donat' and db._second_proven_ticket_total(slot.id)+qty>db.get_collection_two_thresholds()['max_tickets']:
        raise ValueError('Недостаточно билетов')
    unit=tariffs[0] if entry.role=='donat' else 0
    if entry.role=='donat' and (unit<=0 or not details(db,2,entry.role)): raise ValueError('Цена или реквизиты не настроены')
    return dict(slot=2,round=rnd,profile=profile,role=entry.role,quantity=qty,price=qty*unit,terms=TERMS if entry.role=='donat' else SPONSOR_TERMS)


def guard_begin(db,slot,profile,qty,key,args):
    uid,rnd,price,role=args
    _,entry=check_round(db,uid,profile,rnd,slot)
    from models import CollectionTopup
    existing=db.db.query(CollectionTopup).filter_by(collection_id=slot.id,request_key=key).first()
    if existing:
        if (existing.user_id,existing.quantity,existing.total_price,existing.role)!=(profile,qty,price,role) or entry.role!=role: raise ValueError('Заявка изменилась')
        return
    q=quote(db,uid,profile,rnd,qty,slot)
    if (q['price'],q['role'])!=(price,role): raise ValueError('Цена или роль изменились')
    for t in db.get_collection_two_topups(status='awaiting_receipt',user_id=profile):
        if not db._second_proof_deadline_passed(t.created_at): raise ValueError('Уже есть докупка, ожидающая чек')


def fingerprint(db,t,rnd):
    return hashlib.sha256(json.dumps([rnd,t.id,t.request_key,t.user_id,t.role,t.quantity,t.total_price,t.status,t.receipt_file_id,str(t.created_at)]).encode()).hexdigest()


def row(db,t,rnd):
    return dict(slot=2,round=rnd,profile=t.user_id,topup_id=t.id,role=t.role,quantity=t.quantity,price=t.total_price,status=t.status,deadline=t.created_at.timestamp()+300,draft=fingerprint(db,t,rnd))


def guard_upload(db,slot,profile,t,args):
    uid,rnd,draft=args
    _,entry=check_round(db,uid,profile,rnd,slot)
    if not t or t.collection_id!=slot.id or t.user_id!=profile or t.role!=entry.role or t.status not in ('awaiting_receipt','rejected') or db._second_proof_deadline_passed(t.created_at) or fingerprint(db,t,rnd)!=draft:
        raise ValueError('Докупка изменилась или срок чека истёк')


def payment(db,uid,action,data,file_id=None):
    profile,rnd=data.get('profile'),data.get('round')
    if type(data.get('slot')) is not int or data['slot']!=2 or type(profile) is not int or abs(profile)!=uid or not isinstance(rnd,str) or not 1<=len(rnd)<=128: raise ChatError('invalid_request')
    try:
        if action in ('topup_quote','topup_begin'):
            qty=data.get('quantity')
            if type(qty) is not int or not 1<=qty<=1000: raise ChatError('invalid_quantity')
            if action=='topup_quote': return quote(db,uid,profile,rnd,qty)
            price,role,key=data.get('price'),data.get('role'),data.get('request_key')
            if data.get('consent') is not True or type(price) is not int or price<0 or role not in ('donat','ruby') or not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,64}',key): raise ChatError('invalid_confirmation')
            t=db.create_collection_two_topup(profile,qty,key,android_topup=(uid,rnd,price,role))
            result=row(db,t,rnd)
            if t.status=='awaiting_receipt' and not db._second_proof_deadline_passed(t.created_at):
                from party_android_payment import details
                result['details']=details(db,2,t.role)
            return result
        slot,entry=check_round(db,uid,profile,rnd)
        if action=='topup_mine':
            return {'rows':[row(db,t,rnd) for t in db.get_collection_two_topups(user_id=profile)[:100]]}
        if action=='topup_draft':
            tid=data.get('topup_id')
            if type(tid) is not int or not 0<tid<2**31: raise ChatError('invalid_request')
            t=db.get_collection_two_topup(tid)
            if not t or t.user_id!=profile or t.role!=entry.role: raise ChatError('not_found',404)
            guard_upload(db,slot,profile,t,(uid,rnd,fingerprint(db,t,rnd)))
            result=row(db,t,rnd)
            if data.get('consent') is True:
                from party_android_payment import details
                result['details']=details(db,2,t.role)
                if t.role=='donat' and not result['details']: raise ValueError('Реквизиты не настроены. Не переводите деньги')
            return result
        tid=data.get('topup_id'); draft=data.get('draft')
        if type(tid) is not int or not 0<tid<2**31 or not isinstance(draft,str) or not re.fullmatch(r'[a-f0-9]{64}',draft): raise ChatError('invalid_request')
        t=db.get_collection_two_topup(tid)
        guard_upload(db,slot,profile,t,(uid,rnd,draft))
        if action=='topup_upload_check': return row(db,t,rnd)
        if action!='topup_upload_commit' or not file_id: raise ChatError('invalid_request')
        db.db.rollback()
        t=db.submit_collection_two_topup_receipt(tid,profile,file_id,android_topup=(uid,rnd,draft))
        return dict(row(db,t,rnd),ok=True,_topup=True)
    except ValueError as e: raise ChatError(str(e),409) from e


def staff(db,uid,action,data):
    rnd=data.get('round')
    if type(data.get('slot')) is not int or data['slot']!=2: raise ChatError('invalid_slot')
    try:
        db._android_check_receipt_admin(uid)
        slot=db.get_collection_slot(2)
        if not slot or slot.status!='open' or slot.mode=='test': raise ValueError('Сбор закрыт')
        if action=='topup_pending':
            rnd=db.android_round_token(2,slot)
            return {'round':rnd,'receipts':[dict(row(db,t,rnd),receipt_token=db.collection_two_topup_token(t)) for t in db.get_collection_two_topups(status='pending_review') if t.receipt_file_id][:100]}
        tid,proof=data.get('topup_id'),data.get('receipt_token')
        if type(tid) is not int or not 0<tid<2**31 or not isinstance(rnd,str) or not rnd or not isinstance(proof,str) or not re.fullmatch(r'[a-f0-9]{16}',proof): raise ChatError('invalid_confirmation')
        db._android_check_round(2,rnd,slot,required=True)
        t=db.get_collection_two_topup(tid)
        if not t or t.collection_id!=slot.id or t.status!='pending_review' or not t.receipt_file_id or db.collection_two_topup_token(t)!=proof: raise ValueError('Чек изменился')
        if action=='topup_media': return t.receipt_file_id
        if action!='topup_review' or data.get('confirm') is not True or type(data.get('approve')) is not bool: raise ChatError('invalid_confirmation')
        db.db.rollback()
        t=db.review_collection_two_topup(tid,data['approve'],uid,proof,sanction_actor=uid,android_round=rnd,android_actor=uid)
        return dict(row(db,t,rnd),ok=True,actor=uid,receipt_token=proof,approval_id=getattr(t,'discipline_approval_id',None))
    except PermissionError as e: raise ChatError('forbidden',403) from e
    except ValueError as e: raise ChatError(str(e),409) from e


async def notify_upload(bot,result):
    from database import Database
    from handlers import deliver_collection_two_topup_receipt,update_collection_two_slots_message
    with Database() as db:
        if db.android_round_token(2)!=result['round']: return 0
        t=db.get_collection_two_topup(result['topup_id']); entry=db.get_collection_entry(2,result['profile'])
        if not t or not entry or t.status!='pending_review': return 0
    sent=await deliver_collection_two_topup_receipt(bot,t,entry)
    await update_collection_two_slots_message(bot)
    return sent


async def notify_review(result):
    from aiogram import Bot
    from config import config
    from handlers import finish_collection_two_topup_copies,safe_send_message,update_collection_two_slots_message
    from party_android_receipts import android_reviewer_label, android_receipt_verdict_text
    async with Bot(token=config.BOT_TOKEN).context() as bot:
        await finish_collection_two_topup_copies(bot,topup_id=result['topup_id'],token=result['receipt_token'],caption=f"Сбор №2 · докупка №{result['topup_id']}",verdict=result['status'],actor=android_reviewer_label(result),approval_id=result['approval_id'])
        await safe_send_message(bot,abs(result['profile']),android_receipt_verdict_text(result,topup=True),parse_mode=None)
        await update_collection_two_slots_message(bot)
    return {'refresh_requested':True}
