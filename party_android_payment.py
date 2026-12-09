"""Native paid-collection drafts and receipt submissions using the shared DB."""
import asyncio
import hashlib
import json
import logging
import time
import uuid
from party_android_chat import ChatError, current_actor
from party_android_receipts import MAX_MEDIA, media_type
from help_guides import BANK_RECEIPT_REQUIRED, BANK_RECEIPT_REVIEW

log = logging.getLogger(__name__)

def upload_error_location(exc):
    # Only frame names and line numbers. Never log exception text, URLs,
    # receipt bytes, credentials or local variables.
    import traceback
    from pathlib import Path
    frames=traceback.extract_tb(exc.__traceback__)
    return ' > '.join(f'{Path(frame.filename).name}:{frame.lineno}:{frame.name}' for frame in frames[-8:])

TERMS = 'Взнос в игру. '+BANK_RECEIPT_REQUIRED+' Место до отправки чека не занято. При истечении срока не оплачивайте повторно, обратитесь к администратору.'
SPONSOR_TERMS = 'Денежный перевод не требуется. Пришлите скриншот алмазов. Место до скриншота не занято.'


def quote(db, uid, profile, slot, role, amount, *, topup=False):
    from config import config
    from models import ParticipantRole
    db._android_guest_identity(uid, profile)
    rnd = db.android_round_token(slot)
    if not rnd or not db.is_collection_roster_open(slot): raise ValueError('Сбор закрыт')
    test_mode = (db._primary_live_setting('collection_test_mode','0')=='1' if slot==1 else getattr(db.get_collection_slot(2),'mode',None)=='test')
    if test_mode and topup: raise ValueError('Докупка в тестовом сборе недоступна')
    if slot == 1:
        minimum = int(db._primary_live_setting('min_tickets_override' if role=='donat' else 'min_ruby_override', '3' if role=='donat' else '200'))
        price = int(db._primary_live_setting('price_per_ticket',str(config.PRICE_PER_TICKET))) if role=='donat' else 0
        p=db.get_participant(profile)
        if not p or (p.receipt_status=='pending' and p.receipt_file_id) or p.receipt_status=='processing' or p.is_guest: raise ValueError('Уже есть чек на проверке или профиль недоступен')
        if topup:
            if p.role != ParticipantRole(role) or not (p.paid or p.approved_at): raise ValueError('Докупка доступна только подтверждённому участнику в текущей роли')
            minimum=1
        elif p.role != ParticipantRole.PENDING: raise ValueError('Уже есть участие. Используйте докупку')
        if not test_mode: db._ensure_collection_receipt_window(1)
        db._check_primary_role_capacity(p,ParticipantRole(role),amount)
    else:
        row=db.get_collection_slot(2)
        limits=db.get_collection_two_thresholds(); minimum=limits['min_tickets' if role=='donat' else 'min_ruby']
        tariffs=db.get_collection_two_tariffs()
        if not tariffs: raise ValueError('Тарифы не настроены')
        price=tariffs[0] if role=='donat' else 0
        settings=json.loads(row.settings_json or '{}')
        if settings.get('allow_'+role) is False: raise ValueError('Места недоступны')
        places=db.get_collection_two_places()
        if not places or places['slot_id']!=row.id or places['status']!='open' or places[role]['free']<=0: raise ValueError('Места недоступны')
        # The same projection already accounts for submitted registrations and
        # top-ups. The eventual write still revalidates capacity under its lock.
        if role=='donat' and amount>places['tickets']['free']: raise ValueError('Билеты закончились')
        if db.get_collection_entry(2,profile): raise ValueError('Уже есть заявка')
        if not test_mode: db._ensure_collection_receipt_window(2,row)
    if not max(1,minimum)<=amount<=((100 if role=='donat' else (100000 if topup else 10000)) if slot==1 else 1000): raise ValueError('Недопустимое количество')
    if role=='donat' and price<=0: raise ValueError('Тариф не настроен')
    return {'slot':slot,'round':rnd,'profile':profile,'role':role,'amount':amount,'price':price*amount,'topup':topup,'test_mode':test_mode,'terms':'Предварительная запись без оплаты и чека' if test_mode else (TERMS if role=='donat' else SPONSOR_TERMS)}


def details(db, slot, role):
    from config import config
    if role!='donat': return ''
    if slot==1:
        method=db._primary_live_setting('payment_method',config.CURRENT_PAYMENT_METHOD)
        return db._primary_live_setting('payment_details_'+method,config.PAYMENT_PHONE or config.PAYMENT_ACCOUNT or '').strip()
    return str(json.loads(db.get_collection_slot(2).settings_json or '{}').get('payment_details') or '').strip()


def draft_snapshot(db, uid, profile, slot, expected_round):
    """Only current own unsubmitted/rejected proof. The fingerprint includes the draft timer."""
    from models import ParticipantRole
    db._android_guest_identity(uid,profile)
    db._android_check_round(slot,expected_round)
    if not db.is_collection_roster_open(slot): raise ValueError('Сбор закрыт')
    if slot==1:
        p=db.get_participant(profile)
        if not p or p.pending_role not in (ParticipantRole.DONAT,ParticipantRole.RUBY) or (p.receipt_status=='pending' and p.receipt_file_id): raise ValueError('Нет заявки, ожидающей чек')
        if db._primary_live_setting('collection_test_mode','0')=='1': raise ValueError('Тестовый сбор')
        started=db._primary_live_setting(f'primary_payment_started:{profile}','')
        if p.receipt_status!='rejected' and (not started or not 0<=time.time()-float(started)<300): raise ValueError('5 минут истекли. Если уже оплатили, обратитесь к администратору')
        role=p.pending_role.value; tickets=int(p.pending_tickets or 0); diamonds=int(p.pending_ruby_amount or 0); price=int(p.pending_total_price or 0)
        identity=[p.id,started,p.receipt_status,p.receipt_file_id,role,tickets,diamonds,price]
        deadline=None if p.receipt_status=='rejected' else float(started)+300
        db._ensure_collection_receipt_window(1)
    else:
        p=db.get_collection_entry(2,profile); row=db.get_collection_slot(2)
        if not p or p.role not in ('donat','ruby') or p.receipt_status not in ('not_submitted','rejected') or row.mode=='test': raise ValueError('Нет заявки, ожидающей чек')
        if p.receipt_status=='not_submitted' and db._second_proof_deadline_passed(p.joined_at): raise ValueError('5 минут истекли. Обратитесь к администратору')
        role=p.role; tickets=int(p.tickets or 0); diamonds=int(p.ruby_amount or 0); price=int(p.total_price or 0)
        identity=[p.id,str(p.joined_at),p.receipt_status,p.receipt_file_id,role,tickets,diamonds,price]
        deadline=p.joined_at.timestamp()+300 if p.receipt_status=='not_submitted' else None
        db._ensure_collection_receipt_window(2,row)
    fingerprint=hashlib.sha256(json.dumps([expected_round,profile,slot,identity],ensure_ascii=False).encode()).hexdigest()
    return dict(slot=slot,round=expected_round,profile=profile,role=role,tickets=tickets,diamonds=diamonds,price=price,deadline=deadline,draft=fingerprint,topup=(slot==1 and p.role==p.pending_role),terms=TERMS if role=='donat' else SPONSOR_TERMS)


def check_draft(db, uid, profile, slot, rnd, expected):
    snapshot=draft_snapshot(db,uid,profile,slot,rnd)
    if snapshot['draft']!=expected: raise ValueError('Заявка изменилась. Обновите экран')
    return snapshot


def participation_state(db, uid, profile, slot, rnd):
    from models import ParticipantRole
    from party_android_topup import row as topup_row, quote as topup_quote
    db._android_guest_identity(uid,profile)
    db._android_check_round(slot,rnd)
    p=db.get_participant(profile) if slot==1 else db.get_collection_entry(2,profile)
    opened=db.is_collection_roster_open(slot)
    current=getattr(getattr(p,'role',None),'value',getattr(p,'role',None))
    pending=getattr(getattr(p,'pending_role',None),'value',None) if slot==1 else current
    status=getattr(p,'receipt_status','none') or 'none'
    result=dict(state='new',role=None,status=status,can_resume=False,can_topup=False,
                can_dealer=False,can_sponsor=False,has_receipt=bool(getattr(p,'receipt_file_id',None)),
                tickets=int(getattr(p,'tickets',0) or 0),diamonds=int(getattr(p,'ruby_amount',0) or 0),
                price=int(getattr(p,'total_price',0) or 0),topups=[])
    if not opened:
        result['state']='closed'
        return result
    test_mode = (db._primary_live_setting('collection_test_mode','0')=='1' if slot==1 else getattr(db.get_collection_slot(2),'mode',None)=='test')
    if test_mode and current in ('donat','ruby'):
        result.update(state='test_registered',role=current)
        return result
    if current=='guest':
        result.update(state='confirmed',role='guest')
        return result
    if pending in ('donat','ruby') and status in ('pending','processing') and (getattr(p,'receipt_file_id',None) or status=='processing'):
        result.update(state='review',role=pending)
    elif pending in ('donat','ruby') and (status=='rejected' or (slot==2 and status=='not_submitted') or (slot==1 and (current not in ('donat','ruby') or db._primary_live_setting(f'primary_payment_started:{profile}','')))):
        result.update(state='rejected' if status=='rejected' else 'draft',role=pending)
        try: draft_snapshot(db,uid,profile,slot,rnd)
        except ValueError: result['state']='expired'
        else: result['can_resume']=True
    elif current in ('donat','ruby'):
        result.update(state='confirmed',role=current)
        try:
            if slot==1: quote(db,uid,profile,slot,current,1,topup=True)
            else: topup_quote(db,uid,profile,rnd,1)
        except ValueError: pass
        else: result['can_topup']=True
        if slot==2:
            rows=db.get_collection_two_topups(user_id=profile)[:100]
            result['topups']=[topup_row(db,t,rnd) for t in rows]
            if any(t.status in ('awaiting_receipt','pending_review','rejected') for t in rows):
                result['can_topup']=False
    if result['state']=='new':
        for role,key in (('donat','can_dealer'),('ruby','can_sponsor')):
            if slot==1:
                minimum=int(db._primary_live_setting('min_tickets_override' if role=='donat' else 'min_ruby_override','3' if role=='donat' else '200'))
            else: minimum=db.get_collection_two_thresholds()['min_tickets' if role=='donat' else 'min_ruby']
            try: quote(db,uid,profile,slot,role,max(1,minimum))
            except ValueError: pass
            else: result[key]=True
    if slot==1 and result['state'] in ('draft','review','rejected','expired'):
        result.update(tickets=int(getattr(p,'pending_tickets',0) or 0),diamonds=int(getattr(p,'pending_ruby_amount',0) or 0),price=int(getattr(p,'pending_total_price',0) or 0))
    return result


class Payments:
    def __init__(self,engine,actor=current_actor): self.engine,self.actor=engine,actor
    def call(self,token,action,data,file_id=None):
        from database import Database
        from models import ParticipantRole, Settings
        if not isinstance(data,dict): raise ChatError('invalid_request')
        with self.engine.connect() as c: uid,_,_=self.actor(c,token)
        if action.startswith('topup_'):
            from party_android_topup import payment
            with Database() as db: return payment(db,uid,action,data,file_id)
        slot=data.get('slot'); profile=data.get('profile'); rnd=data.get('round')
        if type(slot) is not int or slot not in (1,2) or type(profile) is not int or abs(profile)!=uid or not isinstance(rnd,str) or not 1<=len(rnd)<=128: raise ChatError('invalid_request')
        try:
            with Database() as db:
                if action=='state': return participation_state(db,uid,profile,slot,rnd)
                if action in ('quote','begin'):
                    role=data.get('role'); amount=data.get('amount')
                    topup=data.get('topup',False)
                    if type(topup) is not bool or (topup and slot!=1) or role not in ('donat','ruby') or type(amount) is not int or not 1<=amount<=(100000 if topup else 10000): raise ChatError('invalid_request')
                    if action=='begin' and (data.get('consent') is not True or type(data.get('price')) is not int): raise ChatError('confirmation_required')
                    if action=='begin' and slot==1: db._lock_primary_collection_capacity()
                    q=quote(db,uid,profile,slot,role,amount,topup=topup)
                    if q['round']!=rnd: raise ValueError('Сбор изменился')
                    if action=='quote': return q
                    if q['price']!=data['price']: raise ValueError('Цена изменилась')
                    if q['test_mode'] != (data.get('test_mode') is True): raise ValueError('Режим сбора изменился. Повторите выбор')
                    if q['test_mode']:
                        if slot==1:
                            db.db.rollback()
                            db.confirm_primary_test_role(profile,ParticipantRole(role),amount,q['price'],android_test=(uid,rnd))
                        else:
                            db.db.rollback()
                            db.register_collection_two(profile,role,amount,require_identity=True,android_test=(uid,rnd,q['price']))
                        return {'ok':True,'state':'test_registered','test_mode':True}
                    payment_details=details(db,slot,role)
                    if role=='donat' and not payment_details: raise ValueError('Реквизиты не настроены. Не переводите деньги')
                    if slot==1:
                        p=db.get_participant(profile)
                        started=db._primary_live_setting(f'primary_payment_started:{profile}','')
                        if started and 0<=time.time()-float(started)<300: raise ValueError('Уже есть действующая заявка. Откройте её')
                        p.pending_role=ParticipantRole(role); p.pending_tickets=amount if role=='donat' else 0; p.pending_ruby_amount=amount if role=='ruby' else 0; p.pending_total_price=q['price']
                        timer=db.db.query(Settings).filter_by(key=f'primary_payment_started:{profile}').first()
                        if timer is None: timer=Settings(key=f'primary_payment_started:{profile}'); db.db.add(timer)
                        timer.value=str(time.time())
                        db._android_collection_audit(uid,'topup_begin' if topup else 'payment_begin',slot,profile,{'role':role,'amount':amount,'price':q['price'],'consent':True})
                        db.db.commit()
                    else:
                        db.db.rollback()
                        db.register_collection_two(profile,role,amount,require_identity=True,android_payment=(uid,rnd,q['price'],payment_details))
                    return {**draft_snapshot(db,uid,profile,slot,rnd),'details':payment_details}
                if action=='draft':
                    d=draft_snapshot(db,uid,profile,slot,rnd)
                    # No requisites unless explicit acknowledgement, including drafts created in Telegram.
                    if data.get('consent') is True: d['details']=details(db,slot,d['role'])
                    return d
                if action not in ('upload_check','upload_commit'): raise ChatError('unknown_action',404)
                expected=data.get('draft')
                if not isinstance(expected,str) or len(expected)!=64: raise ChatError('invalid_request')
                d=check_draft(db,uid,profile,slot,rnd,expected)
                if action=='upload_check': return d
                if not file_id: raise ChatError('invalid_media')
                db.db.rollback()
                if slot==1:
                    p=db.set_pending_payment(profile,ParticipantRole(d['role']),d['tickets'],d['diamonds'],d['price'],file_id,require_deadline=True,android_payment=(uid,rnd,expected))
                    if not p: raise ValueError('Профиль недоступен')
                    proof=p._android_receipt_token
                else:
                    p=db.submit_collection_receipt(2,profile,file_id,require_identity=True,android_payment=(uid,rnd,expected)); proof=hashlib.sha256(file_id.encode()).hexdigest()[:16]
                return {**d,'ok':True,'status':'pending','receipt_token':proof,'_file_id':file_id,'_nick':p.game_nickname or '', '_tag':p.game_tag or ''}
        except ValueError as exc: raise ChatError(str(exc),409) from exc


async def notify_admins(bot,result):
    from handlers import (deliver_collection_two_receipt_to_admins,update_collection_two_slots_message,update_party_slots_message,get_all_admin_ids,update_all_admin_receipt_copies)
    from keyboards import Keyboards
    from database import Database
    from db_offload import run_background_db
    from utils import is_admin
    profile=result['profile']; file_id=result['_file_id']; proof=result['receipt_token']
    if result['slot']==2:
        delivered=await deliver_collection_two_receipt_to_admins(bot,user_id=profile,role=result['role'],game_nickname=result['_nick'],game_tag=result['_tag'],display_name=result['_nick'],tickets=result['tickets'],ruby_amount=result['diamonds'],total_price=result['price'],file_id=file_id,is_document=result.get('_is_document',True))
        await update_collection_two_slots_message(bot)
        return delivered
    from party_android_receipts import receipt_amount_caption
    caption=f"Новый чек Android · сбор №1\n{result['_nick']} · {result['_tag']}\n"+receipt_amount_caption(result)
    if result['role']=='donat': caption+='\n'+BANK_RECEIPT_REVIEW
    def admins(): return [a for a in get_all_admin_ids() if int(a)>0 and is_admin(int(a))]
    async def send(a):
        try:
            sender=bot.send_document if result.get('_is_document',True) else bot.send_photo
            msg=await asyncio.wait_for(sender(a,file_id,caption=caption,parse_mode=None,reply_markup=Keyboards.receipt_review_keyboard(profile,proof)),12)
            return str(a),msg.message_id
        except Exception: return None
    copies=dict(x for x in await asyncio.gather(*(send(a) for a in await run_background_db(admins))) if x)
    def save():
        with Database() as db: return db.append_primary_receipt_admin_messages(profile,proof,copies)
    state=await run_background_db(save)
    if copies and state!='pending': await update_all_admin_receipt_copies(bot,json.dumps(copies),caption,'\nКарточка уже обработана')
    await update_party_slots_message(bot)
    return len(copies)


def validate_media(raw):
    from PIL import Image
    import io
    mime=media_type(raw)
    if mime=='application/pdf':
        # Only basic structural validation; administrator must check actual content.
        if b'%%EOF' not in raw[-4096:]: raise ValueError('invalid PDF')
    else:
        with Image.open(io.BytesIO(raw)) as im:
            if im.width*im.height>25_000_000 or im.format != {'image/jpeg':'JPEG','image/png':'PNG','image/webp':'WEBP'}[mime]: raise ValueError('invalid image')
            im.verify()
    return mime


async def read_upload_body(stream, size):
    if type(size) is not int or not 0<size<=MAX_MEDIA:
        raise ChatError('invalid_size',413)
    raw=bytearray()
    async for chunk in stream.iter_chunked(65536):
        if len(raw)+len(chunk)>size or len(raw)+len(chunk)>MAX_MEDIA:
            raise ChatError('invalid_size',413)
        raw.extend(chunk)
    if len(raw)!=size:
        raise ChatError('invalid_size',400)
    return bytes(raw)


async def stage_receipt(bot, uid, raw, ext):
    """Acquire a Telegram file ID in an authorized private chat, then remove the staging message."""
    from aiogram.types import BufferedInputFile
    from aiogram.exceptions import TelegramForbiddenError, TelegramBadRequest
    from handlers import get_all_admin_ids
    from utils import is_admin
    from db_offload import run_background_db
    def reviewers():
        return list(dict.fromkeys(int(a) for a in get_all_admin_ids() if int(a)>0 and is_admin(int(a)) and int(a)!=uid))
    async def send(target):
        # Render screenshots inline like ordinary Telegram receipts. For a PDF,
        # very large image, or unsupported photo proportions preserve the document.
        if ext in ('jpg','png','webp') and len(raw)<=10*1024*1024:
            try:
                m=await asyncio.wait_for(bot.send_photo(target,BufferedInputFile(raw,filename='receipt.'+ext),disable_notification=True),35)
                if m.photo: return m.photo[-1].file_id,False,target,m.message_id
            except TelegramBadRequest:
                pass
        m=await asyncio.wait_for(bot.send_document(target,BufferedInputFile(raw,filename='receipt.'+ext),disable_notification=True),35)
        if not getattr(m,'document',None) or not m.document.file_id:
            raise ChatError('receipt_storage_unavailable',502)
        return m.document.file_id,True,target,m.message_id
    try:
        return await send(uid)
    except (TelegramForbiddenError,TelegramBadRequest):
        for target in await run_background_db(reviewers):
            if not await run_background_db(is_admin,target): continue
            try:
                return await send(target)
            except (TelegramForbiddenError,TelegramBadRequest):
                continue
        raise ChatError('receipt_storage_unavailable',502)

async def remove_staging(bot, target, message_id):
    try:
        await asyncio.wait_for(bot.delete_message(target,message_id),8)
    except Exception as exc:
        log.warning('SCM receipt temporary message cleanup failed: %s',type(exc).__name__)


def install_routes(app):
    from aiohttp import web
    from models import engine
    from party_android_auth import enabled
    from db_offload import run_background_db
    service=Payments(engine); lock=asyncio.Lock()
    deliveries=set()

    def enqueue_delivery(coro):
        task=asyncio.create_task(coro)
        deliveries.add(task)
        task.add_done_callback(deliveries.discard)

    async def cleanup_staging(target,message_id):
        # Own bot session: the upload request's session may already be closed.
        from aiogram import Bot
        from config import config
        try:
            async with Bot(token=config.BOT_TOKEN).context() as bot:
                await remove_staging(bot,target,message_id)
        except Exception as exc:
            log.warning('SCM receipt cleanup session failed: %s',type(exc).__name__)

    async def deliver_committed(result, is_topup):
        # The receipt is already committed and visible in the authoritative
        # moderator inbox. Telegram fan-out must not delay the HTTP response.
        from aiogram import Bot
        from config import config
        try:
            async with Bot(token=config.BOT_TOKEN).context() as bot:
                # The user's Telegram confirmation is independent of moderator
                # fan-out; a slow or unavailable moderator cannot suppress it.
                async def confirm_owner():
                    try:
                        doc = 'Скриншот' if result['role']=='ruby' else 'Чек'
                        suffix = ' · докупка' if is_topup else ''
                        await asyncio.wait_for(bot.send_message(
                            abs(result['profile']),
                            f"✅ {doc} сохранён · сбор №{result['slot']}{suffix}.\n"
                            "Заявка передана на проверку. Статус общий для SCM Bot и Android. "
                            "Повторно оплачивать участие не нужно.",
                            parse_mode=None), timeout=12)
                    except Exception:
                        log.warning('Native receipt owner confirmation delivery failed')
                async def deliver_staff():
                    try:
                        if is_topup:
                            from party_android_topup import notify_upload
                            count=await notify_upload(bot,result)
                        else:
                            count=await notify_admins(bot,result)
                        if not count:
                            log.warning('Committed native receipt has no confirmed Telegram moderator deliveries')
                    except Exception:
                        log.exception('Receipt admin delivery failed after commit')
                await asyncio.gather(confirm_owner(),deliver_staff())
        except Exception:
            log.exception('Committed receipt notification session failed')

    async def drain_deliveries(_app):
        if deliveries:
            done,pending=await asyncio.wait(tuple(deliveries),timeout=30)
            for task in pending: task.cancel()
            if pending: await asyncio.gather(*pending,return_exceptions=True)

    app.on_cleanup.append(drain_deliveries)
    def response(data,status=200): return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})
    def token(req):
        value=req.headers.get('Authorization',''); return value[7:] if value.startswith('Bearer ') else ''
    async def endpoint(req):
        if not enabled(): return response({'error':'unavailable'},503)
        action=req.match_info['action']
        if action not in ('state','quote','begin','draft','topup_quote','topup_begin','topup_mine','topup_draft'): return response({'error':'unknown_action'},404)
        if req.content_length is None or req.content_length>8192: return response({'error':'invalid_request'},400)
        try: data=await req.json(); result=await run_background_db(service.call,token(req),action,data,operation_label=f'android.payment.{action}'); return response(result)
        except ChatError as e: return response({'error':e.code},e.status)
        except (ValueError,UnicodeError): return response({'error':'invalid_request'},400)
    async def upload(req):
        if not enabled(): return response({'error':'unavailable'},503)
        size=req.content_length
        if size is None or not 0<size<=MAX_MEDIA or req.headers.get('Content-Encoding','identity').lower()!='identity': return response({'error':'invalid_size'},413)
        try: data=dict(slot=int(req.query.get('slot','')),profile=int(req.query.get('profile','')),round=req.query.get('round',''),draft=req.query.get('draft',''))
        except ValueError: return response({'error':'invalid_request'},400)
        is_topup='topup_id' in req.query
        if is_topup:
            try: data['topup_id']=int(req.query['topup_id'])
            except ValueError: return response({'error':'invalid_request'},400)
        prefix='topup_' if is_topup else ''
        if lock.locked(): return response({'error':'busy'},429)
        async with lock:
            trace=uuid.uuid4().hex[:12]
            phase='draft_check'
            started=time.monotonic()
            phase_started=started
            def advance(next_phase):
                nonlocal phase,phase_started
                now=time.monotonic()
                log.info('SCM_RECEIPT trace=%s phase=%s duration_ms=%.0f',trace,phase,(now-phase_started)*1000)
                phase=next_phase;phase_started=now
            try:
                await run_background_db(service.call,token(req),prefix+'upload_check',data,operation_label=f'android.payment.{prefix}upload_check')
                advance('read_body')
                raw=await asyncio.wait_for(read_upload_body(req.content,size),35)
                advance('validate_media')
                try: mime=await asyncio.to_thread(validate_media,raw)
                except Exception: return response({'error':'invalid_media'},400)
                advance('telegram_session')
                from aiogram import Bot
                from config import config
                ext={'application/pdf':'pdf','image/jpeg':'jpg','image/png':'png','image/webp':'webp'}[mime]
                async with Bot(token=config.BOT_TOKEN).context() as bot:
                    advance('telegram_storage')
                    try:
                        file_id,is_document,stage_chat,stage_message=await stage_receipt(bot,abs(data['profile']),raw,ext)
                    except ChatError:
                        raise
                    except Exception as exc:
                        log.warning('SCM_RECEIPT trace=%s phase=%s exception=%s location=%s',trace,phase,type(exc).__name__,upload_error_location(exc))
                        raise ChatError('receipt_storage_unavailable',502) from exc
                    advance('database_commit')
                    try:
                        result=await run_background_db(service.call,token(req),prefix+'upload_commit',data,file_id,operation_label=f'android.payment.{prefix}upload_commit')
                    finally:
                        # Cleanup must happen on both success and failure, without holding the HTTP response or upload lock.
                        enqueue_delivery(cleanup_staging(stage_chat,stage_message))
                    result['_is_document']=is_document
                    advance('response')
                    # Queue notifications only after the transactional commit;
                    # returning 201 means the proof is stored and reviewable.
                    enqueue_delivery(deliver_committed(result,is_topup))
                    log.info('SCM_RECEIPT trace=%s committed_ms=%.0f',trace,(time.monotonic()-started)*1000)
                    result['admin_delivery_pending']=True
                    return response({k:v for k,v in result.items() if not k.startswith('_') and k!='receipt_token'},201)
            except ChatError as e:
                log.warning('SCM_RECEIPT trace=%s phase=%s status=%s',trace,phase,e.status)
                return response({'error':e.code,'trace':trace,'phase':phase},e.status)
            except asyncio.TimeoutError:
                log.warning('SCM_RECEIPT trace=%s phase=%s exception=TimeoutError',trace,phase)
                return response({'error':'upload_failed_check_status','trace':trace,'phase':phase},502)
            except Exception as exc:
                log.error('SCM_RECEIPT trace=%s phase=%s exception=%s location=%s',trace,phase,type(exc).__name__,upload_error_location(exc))
                return response({'error':'upload_failed_check_status','trace':trace,'phase':phase},502)
    app.router.add_post('/api/party/android/payment/upload',upload)
    app.router.add_post('/api/party/android/payment/{action}',endpoint)
