"""Staff directory and guarded live collection edits for the native API."""
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from party_android_chat import ChatError, number, string


def put(db, key, value):
    from models import Settings
    row = db.db.query(Settings).filter_by(key=key).with_for_update().first()
    if row is None: db.db.add(Settings(key=key, value=value))
    else: row.value = value


def directory(db, actor, action, data):
    from config import config, SCM_ROOT_ADMINS
    from models import Settings, BotUserBlock
    from account_access import native_access_reason
    from receipt_discipline import staff_setting, staff_values
    from utils import invalidate_dynamic_admin_cache
    try:
        if action not in ('users','staff_list','staff_role'): raise ChatError('unknown_action',404)
        db._lock_primary_collection_capacity()
        db._android_check_receipt_admin(actor)
        protected = set(config.ADMIN_IDS) | set(SCM_ROOT_ADMINS)
        row = staff_setting(db.db)
        ids = set(staff_values(row))
        if action == 'users':
            section = data.get('section','telegram')
            page = number(data.get('page',0),0,1000000)
            query = data.get('query')
            if query is not None: query = string(query,80)
            rows, page, pages, total = db.get_admin_user_directory_page(section,page,20,query)
            blocked = dict(db.db.query(BotUserBlock.user_id, BotUserBlock.admin_id).filter(BotUserBlock.user_id.in_([abs(p.user_id) for p in rows])).all())
            details = {}
            if actor in config.ADMIN_IDS and blocked:
                keys = {f"manual_bot_block_reason:{uid}": uid for uid in blocked}
                for key, raw in db.db.query(Settings.key, Settings.value).filter(Settings.key.in_(keys)).all():
                    try:
                        value = json.loads(raw or "{}")
                        if isinstance(value, dict) and isinstance(value.get("reason"), str):
                            details[keys[key]] = value["reason"][:500]
                    except (ValueError, TypeError):
                        pass
            return dict(page=page,pages=pages,total=total,rows=[dict(uid=p.user_id,nick=p.game_nickname,tag=p.game_tag,name=p.name,username=p.username,blocked=abs(p.user_id) in blocked,**(dict(block_reason=details.get(abs(p.user_id),''),block_actor=blocked.get(abs(p.user_id)),can_unblock=abs(p.user_id) in blocked and (blocked[abs(p.user_id)]==actor or (blocked[abs(p.user_id)] or 0)<=0)) if actor in config.ADMIN_IDS else {}),role='superadmin' if abs(p.user_id) in config.ADMIN_IDS else 'admin' if str(abs(p.user_id)) in ids else 'user') for p in rows])
        if actor not in config.ADMIN_IDS: raise ChatError('forbidden',403)
        if action == 'staff_list':
            return dict(superadmins=sorted(config.ADMIN_IDS),moderators=sorted({int(x) for x in ids if x.isascii() and x.isdigit() and int(x)>0 and int(x) not in config.ADMIN_IDS}))
        target=number(data.get('uid'))
        from party_android_recovery_barrier import guard_writes, WriteBarrierError
        try:
            guard_writes(db.db.connection(), actor, target, wait=False)
        except WriteBarrierError as exc:
            if str(exc) not in ('account_frozen', 'identity_busy'):
                raise
            raise ChatError(str(exc),409) from exc
        previous,desired=data.get('previous'),data.get('value')
        if data.get('confirm') is not True or type(previous) is not bool or type(desired) is not bool or previous==desired: raise ChatError('invalid_confirmation')
        reason=string(data.get('reason'),500)
        if target in protected or target==actor: raise ChatError('protected_account',409)
        if (str(target) in ids)!=previous: raise ChatError('stale_selection',409)
        if desired:
            if native_access_reason(db.db,target): raise ChatError('registration_required',409)
            ids.add(str(target))
        else:
            ids.remove(str(target))
            chat=int(db._primary_live_setting('welcome_chat_id','') or config.REQUIRED_CHAT_ID_INT or 0)
            if chat:
                salary=db.get_salaried_admin(chat,target)
                if salary: db.db.delete(salary)
        put(db,'dynamic_admin_ids',','.join(sorted(ids)))
        db._android_collection_audit(actor,'staff_role',0,target,dict(previous=previous,value=desired,reason=reason))
        db.db.commit()
        db.__class__._settings_cache.pop('dynamic_admin_ids',None)
        invalidate_dynamic_admin_cache()
        return dict(ok=True,uid=target,role='admin' if desired else 'user')
    except PermissionError as exc: raise ChatError('forbidden',403) from exc
    except ValueError as exc: raise ChatError(str(exc),409) from exc
    finally: db.db.rollback()


def live(db, actor, slot, action, data):
    from config import config
    from models import Settings, CollectionSlot, Participant, CollectionEntry, CollectionTopup
    from party_android_wizard import digest
    from utils import sanitize_text
    try:
        if slot==1:
            db._lock_primary_collection_capacity(); row=None; raw={}
        else:
            if db.db.get_bind().dialect.name=='sqlite': db._lock_primary_collection_capacity()
            row=db.db.query(CollectionSlot).filter_by(slot_number=2).with_for_update().first()
            raw=json.loads(row.settings_json or '{}') if row is not None else {}
        db._android_check_receipt_admin(actor)
        rnd=db.android_round_token(slot,row) if slot==1 or row is not None else None
        opened=bool(rnd and (slot==1 or row is not None) and db.is_collection_roster_open(slot))
        if slot==1:
            invited=bool(rnd and db._primary_live_setting('collection_1_game_invite_published_token','')==rnd)
            method=db._primary_live_setting('payment_method',config.CURRENT_PAYMENT_METHOD)
            current=dict(time=db._primary_live_setting('party_time',''),announcement=db._primary_live_setting('party_announce_text',''),method=method,details=db._primary_live_setting('payment_details_'+method,''))
        else:
            invited=bool(raw.get('game_invitation'))
            current=dict(time=raw.get('start_time',''),announcement=raw.get('announcement_text',''),method=raw.get('payment_method',''),details=raw.get('payment_details',''))
        revision=digest([slot,rnd,current])
        locked_reason='Сбор не настроен' if slot==2 and row is None else 'Сбор закрыт' if not opened else 'Приглашение уже опубликовано' if invited else ''
        can_edit=not locked_reason
        def pending_payment():
            if slot==1:
                return bool(db.db.query(Participant).filter(Participant.pending_role.is_not(None)).first() or db.db.query(Settings).filter(Settings.key.like('primary_payment_started:%')).first())
            if row is None: return False
            return bool(db.db.query(CollectionEntry).filter_by(collection_id=row.id,role='donat').filter(CollectionEntry.approved_at.is_(None)).first() or db.db.query(CollectionTopup).filter_by(collection_id=row.id).filter(CollectionTopup.status.in_(['pending_review','awaiting_receipt'])).first())
        if action=='live_settings':
            payment_reason=locked_reason or ('Сначала обработайте незавершённые заявки' if pending_payment() else '')
            return dict(slot=slot,round=rnd or '',revision=revision,open=opened,can_edit_announcement=can_edit,can_edit_payment=not payment_reason,locked_reason=locked_reason,payment_locked_reason=payment_reason,**current)
        if locked_reason: raise ValueError(locked_reason)
        if data.get('confirm') is not True or data.get('round')!=rnd or data.get('revision')!=revision: raise ChatError('stale_selection',409)
        if action=='live_republish':
            db._android_collection_audit(actor,action,slot,0,{})
            db.db.commit()
            return dict(ok=True,slot=slot,round=rnd)
        vals={}
        if action=='live_announcement':
            start=string(data.get('time'),5); body=string(data.get('announcement'),2400)
            if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',start): raise ValueError('Укажите время ЧЧ:ММ')
            if slot==1:
                now=datetime.now(ZoneInfo(config.BOT_TIMEZONE)).replace(tzinfo=None)
                hour,minute=map(int,start.split(':')); when=now.replace(hour=hour,minute=minute,second=0,microsecond=0)
                if when<=now: when+=timedelta(days=1)
                day_label='Сегодня' if when.date()==now.date() else 'Завтра'
                vals=dict(party_time=start,party_date=f'{day_label} в {start} (МСК)',party_datetime=when.isoformat(),party_announce_text=body)
            else: raw.update(start_time=start,announcement_text=body)
            detail=dict(previous_time=current['time'],time=start)
        elif action=='live_payment':
            method=data.get('method')
            if not isinstance(method,str) or method not in config.PAYMENT_METHODS: raise ValueError('Неизвестный способ оплаты')
            phone=string(data.get('phone'),100); bank=string(data.get('bank'),100); comment=data.get('comment','')
            if not isinstance(comment,str) or len(comment)>300 or '\x00' in comment: raise ValueError('Некорректный комментарий')
            details=f'📱 {sanitize_text(phone)}\n🏦 {sanitize_text(bank)}'
            if comment.strip(): details+=f'\n💬 {sanitize_text(comment.strip())}'
            # Do not switch credentials while a payment or review may refer to the old ones.
            if slot==1:
                if pending_payment(): raise ValueError('Сначала обработайте незавершённые заявки')
                vals={'payment_method':method,'payment_details_'+method:details}
            else:
                if pending_payment(): raise ValueError('Сначала обработайте незавершённые заявки')
                raw.update(payment_method=method,payment_details=details)
            detail=dict(previous_method=current['method'],method=method) # Never log payment credentials.
        else: raise ChatError('unknown_action',404)
        if row is not None: row.settings_json=json.dumps(raw,ensure_ascii=False)
        for k,v in vals.items(): put(db,k,v)
        db._android_collection_audit(actor,action,slot,0,detail)
        db.db.commit()
        for key in vals: db.__class__._settings_cache.pop(key,None)
        return dict(ok=True,slot=slot,round=rnd,**detail)
    except PermissionError as exc: raise ChatError('forbidden',403) from exc
    except ValueError as exc: raise ChatError(str(exc),409) from exc
    finally: db.db.rollback()
