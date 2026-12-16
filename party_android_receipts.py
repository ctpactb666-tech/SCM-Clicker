"""Native receipt review of shared Telegram records; no direct payment bypass."""
import hashlib
import hmac
import logging
import io
import re
from party_android_chat import ChatError, current_actor

log = logging.getLogger(__name__)
MAX_MEDIA = 20 * 1024 * 1024


def receipt_row(db, slot, p):
    primary = slot == 1
    role = p.pending_role if primary and p.receipt_status in ('pending','rejected') else p.role
    role = getattr(role, 'value', role)
    draft = primary and p.pending_role is not None and p.receipt_status in ('pending','rejected')
    if role is None: role=getattr(p.role,'value',p.role)
    date=getattr(p,'updated_at',None) if primary else getattr(p,'joined_at',None)
    return {'uid': int(p.user_id), 'slot': slot, 'role': role,
            'nick': p.game_nickname or '', 'tag': p.game_tag or '',
            'tickets': int((p.pending_tickets if draft else p.tickets) or 0),
            'diamonds': int((p.pending_ruby_amount if draft else p.ruby_amount) or 0),
            'price': int((p.pending_total_price if draft else p.total_price) or 0),
            'status': p.receipt_status, 'has_receipt': bool(p.receipt_file_id),
            'record_at': date.isoformat() if date else '',
            'record_at_label': 'Обновлено' if primary else 'Запись создана'}


def proof_token(db, slot, p):
    if not p.receipt_file_id or p.receipt_status != 'pending': return ''
    if slot == 1: return db.primary_receipt_token(p.user_id)
    return hashlib.sha256(p.receipt_file_id.encode()).hexdigest()[:16]


class Receipts:
    def __init__(self, engine, actor=current_actor):
        self.engine, self.actor = engine, actor

    def call(self, token, action, data):
        from database import Database
        from models import CollectionEntryArchive, ReceiptApproval, Participant
        if not isinstance(data, dict): raise ChatError('invalid_request')
        with self.engine.connect() as c: uid, role, actor_name = self.actor(c, token)
        if action == 'mine':
            with Database() as db:
                result=[]
                active=db.android_guest_profile(uid)
                for slot in (1,2):
                    if not db.is_collection_roster_open(slot): continue
                    rnd=db.android_round_token(slot)
                    for profile in (uid,-uid):
                        p=db.get_participant(profile) if slot==1 else db.get_collection_entry(slot,profile)
                        if not p: continue
                        row=receipt_row(db,slot,p)
                        pending=getattr(getattr(p,'pending_role',None),'value',None) if slot==1 else None
                        if pending in ('donat','ruby') and (not row['has_receipt'] or row['status'] in ('pending','rejected')):
                            row.update(role=pending,tickets=int(p.pending_tickets or 0),diamonds=int(p.pending_ruby_amount or 0),price=int(p.pending_total_price or 0))
                        if row['role'] not in ('donat','ruby','guest'): continue
                        row.update(active_profile=profile==active,can_resume=False,deadline=None)
                        if row['role'] in ('donat','ruby') and (not row['has_receipt'] or row['status']=='rejected'):
                            from party_android_payment import draft_snapshot
                            try:
                                d=draft_snapshot(db,uid,profile,slot,rnd)
                            except (ValueError,ChatError,PermissionError):
                                pass
                            else:
                                row.update(can_resume=True,deadline=d['deadline'])
                        if row['role']=='guest':
                            row['payment_state']='confirmed'
                        elif row['status']=='approved' and row['has_receipt']:
                            row['payment_state']='confirmed'
                        elif row['status']=='rejected' and row['has_receipt']:
                            row['payment_state']='rejected'
                        elif row['has_receipt'] and row['status'] in ('pending','processing'):
                            row['payment_state']='review'
                        elif row['can_resume']:
                            row['payment_state']='draft'
                        elif not row['has_receipt']:
                            row['payment_state']='expired'
                        else:
                            row['payment_state']='unknown'
                        result.append(row)
                return {'receipts':result}
        if action=='own_media':
            slot,profile=data.get('slot'),data.get('uid')
            if type(slot) is not int or slot not in (1,2) or type(profile) is not int or abs(profile)!=uid: raise ChatError('forbidden',403)
            with Database() as db:
                p=db.get_participant(profile) if slot==1 else db.get_collection_entry(2,profile)
                if not p or not db.is_collection_roster_open(slot) or not p.receipt_file_id: raise ChatError('not_found',404)
                return p.receipt_file_id
        if role not in ('admin','superadmin'): raise ChatError('forbidden',403)
        if action == 'event_media':
            from party_android_events import event_receipt_media
            with Database() as db:
                try: db._android_check_receipt_admin(uid)
                except PermissionError as exc: raise ChatError('forbidden',403) from exc
                return event_receipt_media(db,data)
        if action in ('applications','application_media'):
            from party_android_application_history import applications, application_media
            with Database() as db:
                try: db._android_check_receipt_admin(uid)
                except PermissionError as exc: raise ChatError('forbidden',403) from exc
                return applications(db,role) if action=='applications' else application_media(db,data)
        if action in ('topup_pending','topup_media','topup_review'):
            from party_android_topup import staff
            with Database() as db: result=staff(db,uid,action,data)
            if action=='topup_review': result.update(reviewer_name=actor_name,reviewer_role=role,review_source='android')
            return result
        if action == 'discipline':
            if role != 'superadmin': raise ChatError('forbidden',403)
            with Database() as db:
                rows=db.db.query(ReceiptApproval).order_by(ReceiptApproval.id.desc()).limit(50).all()
                return {'approvals':[{'id':p.id,'admin':p.admin_id,'uid':p.player_id,'source':p.source,'level':p.level,'approved_at':p.approved_at.isoformat()} for p in rows]}
        if action == 'warn':
            if role != 'superadmin': raise ChatError('forbidden',403)
            aid=data.get('approval_id')
            if data.get('confirm') is not True or type(aid) is not int or not 0<aid<2**31: raise ChatError('invalid_confirmation')
            from receipt_discipline import apply_warning
            try: d=apply_warning(aid,uid)
            except PermissionError as e: raise ChatError('forbidden',403) from e
            except ValueError as e: raise ChatError(str(e),409) from e
            return {'ok':True,'admin':d.admin_id,'level':d.level,'points_removed':d.points,'new':d.new}
        if action == 'archive_media':
            with Database() as db:
                try: db._android_check_receipt_admin(uid)
                except PermissionError as exc: raise ChatError('forbidden',403) from exc
            aid=data.get('id')
            if type(aid) is not int or not 0<aid<2**31: raise ChatError('invalid_request')
            with Database() as db:
                row=db.db.get(CollectionEntryArchive,aid)
                if not row or not row.receipt_file_id: raise ChatError('not_found',404)
                return row.receipt_file_id
        if action == 'archive':
            with Database() as db:
                try: db._android_check_receipt_admin(uid)
                except PermissionError as exc: raise ChatError('forbidden',403) from exc
            before=data.get('before',2**63-1)
            if type(before) is not int or not 0<before<2**63: raise ChatError('invalid_request')
            with Database() as db:
                rows=db.db.query(CollectionEntryArchive).filter(CollectionEntryArchive.id<before).order_by(CollectionEntryArchive.id.desc()).limit(50).all()
                return {'receipts':[{'id':p.id,'slot':1 if p.collection_id==0 else 2,'uid':p.user_id,'nick':p.game_nickname,'tag':p.game_tag,'role':p.role,'tickets':p.tickets,'diamonds':p.ruby_amount,'price':p.total_price,'status':p.receipt_status,'outcome':p.outcome,'has_receipt':bool(p.receipt_file_id),'archived_at':p.archived_at.isoformat()} for p in rows], 'next_before':rows[-1].id if len(rows)==50 else None}
        slot=data.get('slot')
        if type(slot) is not int or slot not in (1,2): raise ChatError('invalid_slot')
        if action in ('current','current_media'):
            # Read-only access to the exact current round and receipt snapshot.
            # Approval remains exclusively on the existing pending review endpoint.
            with Database() as db:
                try: db._android_check_receipt_admin(uid)
                except PermissionError as exc: raise ChatError('forbidden',403) from exc
                rnd=db.android_round_token(slot)
                if action=='current':
                    if not rnd or not db.is_collection_roster_open(slot):
                        return {'round':rnd,'receipts':[]}
                    candidates=db.db.query(Participant).filter(Participant.receipt_file_id.is_not(None),Participant.receipt_status.in_(['pending','approved','rejected'])).all() if slot==1 else db.get_collection_entries(2, receipt_statuses=('pending','approved','rejected'))
                    result=[]
                    for p in candidates:
                        if not p.receipt_file_id or p.receipt_status not in ('pending','approved','rejected'): continue
                        proof=hashlib.sha256(p.receipt_file_id.encode()).hexdigest()
                        result.append({**receipt_row(db,slot,p),'view_token':proof})
                    return {'round':rnd,'receipts':sorted(result,key=lambda r:(r['status']!='pending',r['nick'].casefold(),r['uid']))}
                target=data.get('uid'); selected=data.get('round'); proof=data.get('view_token')
                if type(target) is not int or not 0<abs(target)<2**63 or not isinstance(selected,str) or not isinstance(proof,str) or not re.fullmatch(r'[0-9a-f]{64}',proof):
                    raise ChatError('invalid_request')
                if not rnd or rnd!=selected or not db.is_collection_roster_open(slot): raise ChatError('stale_selection',409)
                p=db.get_participant(target) if slot==1 else db.get_collection_entry(2,target)
                if not p or not p.receipt_file_id or p.receipt_status not in ('pending','approved','rejected') or not hmac.compare_digest(hashlib.sha256(p.receipt_file_id.encode()).hexdigest(),proof):
                    raise ChatError('stale_selection',409)
                return p.receipt_file_id
        if action == 'pending':
            with Database() as db:
                try: db._android_check_receipt_admin(uid)
                except PermissionError as exc: raise ChatError('forbidden',403) from exc
            with Database() as db:
                rnd=db.android_round_token(slot)
                if not rnd or not db.is_collection_roster_open(slot): return {'round':rnd,'receipts':[]}
                candidates=db.get_pending_receipts() if slot==1 else db.get_collection_entries(2, receipt_statuses=('pending',))
                ids=[p.user_id for p in candidates if p.receipt_status=='pending' and p.receipt_file_id]
            result=[]
            for target in ids:
                with Database() as db:
                    if slot==1: db.ensure_primary_receipt_token(target)
                    if db.android_round_token(slot)!=rnd or not db.is_collection_roster_open(slot): raise ChatError('stale_selection',409)
                    p=db.get_participant(target) if slot==1 else db.get_collection_entry(slot,target)
                    if p and (proof:=proof_token(db,slot,p)):
                        result.append({**receipt_row(db,slot,p),'receipt_token':proof})
            return {'round':rnd,'receipts':result}
        if action not in ('review','media'): raise ChatError('unknown_action',404)
        target=data.get('uid'); rnd=data.get('round'); proof=data.get('receipt_token')
        if (type(target) is not int or not 0<abs(target)<2**63 or not isinstance(rnd,str) or not 1<=len(rnd)<=128 or not isinstance(proof,str) or not re.fullmatch(r'[0-9a-f]{12}' if slot==1 else r'[0-9a-f]{16}',proof)):
            raise ChatError('invalid_confirmation')
        if action=='review' and (data.get('confirm') is not True or type(data.get('approve')) is not bool): raise ChatError('invalid_confirmation')
        with Database() as db:
            try: db._android_check_receipt_admin(uid)
            except PermissionError as exc: raise ChatError('forbidden',403) from exc
            if db.android_round_token(slot)!=rnd or not db.is_collection_roster_open(slot): raise ChatError('stale_selection',409)
            p=db.get_participant(target) if slot==1 else db.get_collection_entry(slot,target)
            if not p or not hmac.compare_digest(proof_token(db,slot,p),proof): raise ChatError('stale_selection',409)
            file_id=p.receipt_file_id
            if action=='media': return file_id
            result=receipt_row(db,slot,p)
            result['_file_id']=file_id
            result['_copies']=p.receipt_admin_messages if slot==1 else None
            db.db.rollback()
            approve=data['approve']
            try:
                if slot==1:
                    if approve:
                        p,reason=db.approve_payment(target,expected_token=proof,require_identity=True,sanction_actor=uid,android_round=rnd,android_actor=uid)
                        if p is None: raise ValueError(reason)
                    else:
                        p=db.reject_payment(target,expected_token=proof,android_round=rnd,android_actor=uid)
                        if p is None: raise ValueError('Чек уже обработан')
                else:
                    p=db.review_collection_receipt(2,target,approve,proof,require_identity=True,sanction_actor=uid,android_round=rnd,android_actor=uid)
            except PermissionError as e: raise ChatError('forbidden',403) from e
            except ValueError as e: raise ChatError(str(e),409) from e
            return {**result,'ok':True,'status':p.receipt_status,'approval_id':getattr(p,'discipline_approval_id',None),'actor':uid,'reviewer_name':actor_name,'reviewer_role':role,'review_source':'android'}


def android_reviewer_label(result):
    role='Администратор' if result.get('reviewer_role')=='superadmin' else 'Модератор'
    name=' '.join(str(result.get('reviewer_name') or '').split())[:100] or f"ID {result['actor']}"
    return f'{role}: {name} · SCM Android'


def android_receipt_verdict_text(result, *, topup=False):
    approved=result['status']=='approved'
    subject=f"Докупка №{result['topup_id']}" if topup else 'Ваш чек' if result.get('role')!='ruby' else 'Ваш скриншот'
    verdict=('подтверждена' if approved else 'отклонена') if topup else ('подтверждён' if approved else 'отклонён')
    message=f"{'✅' if approved else '❌'} Сбор №{result['slot']}\n{subject} {verdict}.\n{android_reviewer_label(result)}"
    if not approved: message+='\nОбратитесь к администратору или отправьте исправленный документ.'
    return message


async def notify_warning(approval_id,result):
    from aiogram import Bot
    from config import config
    from receipt_discipline import LEVELS
    if not result.get('new'): return False
    notice=(f"⚠️ Нарушение №{result['level']} по банковскому чеку #{approval_id}.\n"
            f"Причина: подтверждение чека с нарушением правил.\n"
            f"Решение: {LEVELS[result['level']]}.")
    if result['level']==3: notice+=f"\nСписано Е-баллов: {result['points_removed']}."
    try:
        async with Bot(token=config.BOT_TOKEN).context() as bot:
            await bot.send_message(result['admin'],notice,parse_mode=None)
        return True
    except Exception:
        log.warning("Receipt discipline notice delivery failed")
        return False


def receipt_amount_caption(result):
    if result.get('role')=='donat':
        return f"Роль: Дилер\nБилеты: {result['tickets']} · Сумма: {result['price']} ₽"
    if result.get('role')=='ruby':
        return f"Роль: Спонсор\nАлмазы: {result['diamonds']}"
    return "Роль: Гость"

async def notify_review(result):
    from aiogram import Bot
    from config import config
    from handlers import (safe_send_message, update_party_slots_message, update_collection_two_slots_message,
                          update_all_admin_receipt_copies, finish_collection_two_receipt_copies, maybe_trigger_auto_randomizer)
    status=result['status']; accepted=status=='approved'; slot=result['slot']; target=result['uid']
    caption=f"Сбор №{slot} · {result['nick']} · {result['tag']}\n"+receipt_amount_caption(result)
    verdict='✅ ПОДТВЕРЖДЕНО' if accepted else '❌ ОТКЛОНЕНО'
    effects={'user_notified':False,'board_refresh':False,'cards_attempted':False}
    async with Bot(token=config.BOT_TOKEN).context() as bot:
        try:
            if slot==1:
                await update_all_admin_receipt_copies(bot,result['_copies'],caption,f'\n\n{verdict}\n{android_reviewer_label(result)}',approval_id=result['approval_id'])
            else:
                await finish_collection_two_receipt_copies(bot,user_id=target,file_id=result['_file_id'],caption=caption,verdict=status,actor=android_reviewer_label(result),approval_id=result['approval_id'])
            effects['cards_attempted']=True
        except Exception: log.exception('Receipt cards update failed')
        try:
            effects['user_notified']=bool(await safe_send_message(bot,abs(target),android_receipt_verdict_text(result),parse_mode=None))
        except Exception: log.exception('Receipt user notice failed')
        try:
            effects['board_refresh']=bool(await (update_party_slots_message(bot) if slot==1 else update_collection_two_slots_message(bot)))
            if accepted and slot==1: await maybe_trigger_auto_randomizer(bot)
        except Exception: log.exception('Receipt board update failed')
    return effects


class BoundedBuffer(io.BytesIO):
    def write(self, data):
        if self.tell()+len(data)>MAX_MEDIA: raise ValueError('receipt too large')
        return super().write(data)


def media_type(raw):
    if raw.startswith(b'%PDF-'): return 'application/pdf'
    if raw.startswith(b'\xff\xd8\xff'): return 'image/jpeg'
    if raw.startswith(b'\x89PNG\r\n\x1a\n'): return 'image/png'
    if raw.startswith(b'RIFF') and raw[8:12]==b'WEBP': return 'image/webp'
    raise ValueError('unsupported receipt')


async def fetch_receipt_media(bot_token, file_id, session_factory=None):
    """Use the official Bot API and bounded streaming for all receipt types.
    Never log the token, file ID, URL, or exception message (may contain credentials).
    """
    import aiohttp
    import asyncio
    from urllib.parse import quote
    if not isinstance(file_id,str) or not file_id or not bot_token:
        raise ChatError('media_unavailable',502)
    stage='get_file'
    try:
        factory=session_factory or aiohttp.ClientSession
        async with factory(timeout=aiohttp.ClientTimeout(total=25,connect=8)) as session:
            base='https://api.telegram.org'
            async with session.post(base+'/bot'+bot_token+'/getFile',json={'file_id':file_id},allow_redirects=False) as response:
                if response.status!=200: raise ChatError('telegram_file_unavailable',502)
                payload=await response.json()
            f=payload.get('result') if payload.get('ok') is True else None
            path=f.get('file_path') if isinstance(f,dict) else None
            size=f.get('file_size') if isinstance(f,dict) else None
            if not isinstance(path,str) or not path or any(x in ('','..','.') for x in path.split('/')):
                raise ChatError('telegram_file_unavailable',502)
            if size is not None and (type(size) is not int or size<=0):
                raise ChatError('invalid_media',409)
            if size is not None and size>MAX_MEDIA: raise ChatError('media_too_large',413)
            stage='download'
            async with session.get(base+'/file/bot'+bot_token+'/'+quote(path,safe='/'),allow_redirects=False) as response:
                if response.status!=200: raise ChatError('telegram_file_unavailable',502)
                if response.content_length is not None and response.content_length>MAX_MEDIA:
                    raise ChatError('media_too_large',413)
                raw=bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(raw)+len(chunk)>MAX_MEDIA: raise ChatError('media_too_large',413)
                    raw.extend(chunk)
                if not raw: raise ChatError('media_unavailable',502)
            stage='format'
            try: mime=media_type(raw)
            except ValueError: raise ChatError('unsupported_receipt_format',415) from None
            return bytes(raw),mime
    except asyncio.CancelledError:
        raise
    except ChatError as exc:
        log.warning('Receipt media retrieval rejected stage=%s code=%s',stage,exc.code)
        raise
    except Exception as exc:
        log.warning('Receipt media retrieval failed stage=%s type=%s',stage,type(exc).__name__)
        raise ChatError('media_unavailable',502) from None


def install_routes(app):
    from aiohttp import web
    from models import engine
    from party_android_auth import enabled
    from db_offload import run_background_db
    service=Receipts(engine)
    import asyncio
    deliveries=set()

    async def deliver_review(action,result):
        try:
            if action=='topup_review':
                from party_android_topup import notify_review as notify_topup
                await notify_topup(result)
            else:
                await notify_review(result)
        except Exception:
            log.exception('Receipt notification failed after commit')

    async def drain_review_deliveries(_app):
        if deliveries:
            _,pending=await asyncio.wait(tuple(deliveries),timeout=30)
            for task in pending: task.cancel()
            if pending: await asyncio.gather(*pending,return_exceptions=True)

    app.on_cleanup.append(drain_review_deliveries)
    async def endpoint(req):
        def reply(data,status=200): return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})
        if not enabled(): return reply({'error':'unavailable'},503)
        if req.content_length is None or req.content_length>8192: return reply({'error':'invalid_request'},400)
        auth=req.headers.get('Authorization',''); token=auth[7:] if auth.startswith('Bearer ') else ''
        action=req.match_info['action']
        try: data=await req.json()
        except (ValueError,UnicodeError): return reply({'error':'invalid_request'},400)
        try:
            result=await run_background_db(service.call,token,action,data,operation_label=f'android.receipts.{action}')
            if action in ('media','archive_media','topup_media','own_media','current_media','application_media','event_media'):
                from config import config
                raw,mime=await fetch_receipt_media(config.BOT_TOKEN,result)
                if await run_background_db(service.call,token,action,data,operation_label=f'android.receipts.{action}.recheck')!=result: raise ChatError('stale_selection',409)
                return web.Response(body=raw,content_type=mime,headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Content-Disposition':'attachment'})
            if action in ('review','topup_review'):
                # The review transaction is already committed. Network delivery
                # is not part of the decision acknowledgement.
                task=asyncio.create_task(deliver_review(action,dict(result)))
                deliveries.add(task)
                task.add_done_callback(deliveries.discard)
                result['delivery']={'pending':True}
                result.pop('_file_id',None); result.pop('_copies',None)
            if action=='warn': result['notified']=await notify_warning(data['approval_id'],result)
            return reply(result)
        except ChatError as e: return reply({'error':e.code},e.status)
    app.router.add_post('/api/party/android/receipts/{action}',endpoint)
