"""Android manual admissions and independent collection threshold controls."""
from party_android_chat import ChatError, number, string
from sqlalchemy import func

KEYS = {'min_tickets':'min_tickets_override','min_ruby':'min_ruby_override',
        'max_donat':'max_donat','max_ruby':'max_ruby','max_guest':'max_guest',
        'max_tickets':'max_tickets','price_per_ticket':'price_per_ticket'}

def settings(db, slot):
    from config import config
    import json
    if slot == 2:
        row = db.get_collection_slot(2)
        raw = json.loads(row.settings_json or '{}') if row else {}
        values = db.get_collection_two_thresholds()
        mode = raw.get('guest_admission_mode','none')
        cost = raw.get('guest_e_cost',0)
    else:
        cap = db._primary_capacity_limits()
        values = dict(max_donat=cap['donat'],max_ruby=cap['ruby'],max_guest=cap['guest'],max_tickets=cap['tickets'],
            min_tickets=int(db._primary_live_setting('min_tickets_override','3')),
            min_ruby=int(db._primary_live_setting('min_ruby_override','200')),
            price_per_ticket=int(db._primary_live_setting('price_per_ticket',str(config.PRICE_PER_TICKET))))
        mode = db._primary_guest_mode()
        try: cost = db._primary_guest_e_cost() if mode in ('e','legacy') else 0
        except ValueError: cost=0
    return dict(slot=slot,round=db.android_round_token(slot),open=db.is_collection_roster_open(slot),values=values,guest_mode=mode,guest_cost=cost,guest_config=guest_config(db,slot))

def guest_config(db, slot):
    """Editable config; legacy paid ratio is intentionally read-only."""
    import json
    if slot == 1:
        mode=db._primary_guest_mode()
        auto=db._primary_live_setting('auto_randomizer_enabled','0')=='1'
        drawn=db._primary_live_setting('randomizer_triggered','0')=='1'
        cap=db._primary_capacity_limits()['guest']
        try: cost=db._primary_guest_e_cost() if mode=='e' else 0
        except ValueError: cost=0
    else:
        row=db.get_collection_slot(2)
        raw=json.loads(row.settings_json or '{}') if row else {}
        mode=raw.get('guest_admission_mode','legacy')
        auto=raw.get('auto_randomizer_enabled') is True
        drawn=raw.get('randomizer_triggered') is True
        cap=db.get_collection_two_thresholds()['max_guest']
        cost=raw.get('guest_e_cost',0) if mode=='e' else 0
        if type(cost) is not int or not 1<=cost<=10**9: cost=0
    return dict(mode=mode,cost=cost,limit=cap,auto=auto,drawn=drawn)


def update_guest_config(db, actor, slot, expected, previous, desired):
    from models import Settings, Participant, ParticipantRole, CollectionSlot, CollectionEntry
    from sqlalchemy import text
    import json
    try:
        if slot==1:
            db._lock_primary_collection_capacity()
            row=None
            if db._primary_live_setting('collection_1_game_invite_published_token','')==expected:
                raise ValueError('Приглашение уже опубликовано')
            test=db._primary_live_setting('collection_test_mode','0')=='1'
            donor_cap=db._primary_capacity_limits()['donat']
        else:
            if db.db.get_bind().dialect.name=='sqlite': db.db.execute(text('BEGIN IMMEDIATE'))
            row=db.db.query(CollectionSlot).filter_by(slot_number=2).with_for_update().first()
            if row is None: raise ValueError('Сбор не настроен')
            raw=json.loads(row.settings_json or '{}')
            if raw.get('game_invitation'): raise ValueError('Приглашение уже опубликовано')
            test=row.mode=='test'
            donor_cap=db.get_collection_two_thresholds()['max_donat']
        db._android_check_receipt_admin(actor)
        db._android_check_round(slot,expected,row)
        if not db.is_collection_roster_open(slot): raise ValueError('Сбор закрыт')
        current=guest_config(db,slot)
        if current!=previous: raise ValueError('Настройки изменились. Обновите экран.')
        mode,cost,cap,auto=(desired[k] for k in ('mode','cost','limit','auto'))
        if mode=='e' and test: raise ValueError('В тестовом сборе списание Е запрещено')
        if mode=='random' and donor_cap<=0: raise ValueError('В сборе только спонсоров рандомайзер недоступен')
        # Never change admission method after a guest signed up, or restart an already triggered draw.
        if slot==1:
            rows=db.db.query(Participant).filter((Participant.role==ParticipantRole.GUEST)|(Participant.is_guest.is_(True))).all()
            occupied=sum(p.role==ParticipantRole.GUEST for p in rows)
        else:
            rows=db.db.query(CollectionEntry).filter_by(collection_id=row.id,role='guest').all()
            rows=[p for p in rows if p.receipt_status!='rejected']
            occupied=sum(p.approved_at is not None for p in rows)
        changed=mode!=current['mode'] or auto!=current['auto']
        if changed and (rows or current['drawn']): raise ValueError('Гости уже записаны или рандомайзер запускался. Режим менять нельзя.')
        if current['drawn'] and cap!=current['limit']: raise ValueError('Рандомайзер уже запускался. Лимит менять нельзя.')
        if cap<occupied: raise ValueError('Лимит меньше занятых мест')
        fields={'guest_admission_mode':mode,'guest_e_cost':cost,'max_guest':cap,'auto_randomizer_enabled':auto}
        if slot==1:
            for key,value in fields.items():
                value=str(int(value)) if type(value) is bool else str(value)
                item=db.db.query(Settings).filter_by(key=key).with_for_update().first()
                if item is None: db.db.add(Settings(key=key,value=value))
                else: item.value=value
        else:
            raw.update(fields); row.settings_json=json.dumps(raw,ensure_ascii=False)
        db._android_collection_audit(actor,'guest_config',slot,0,{'previous':current,'value':desired})
        db.db.commit()
        if slot==1:
            for key in fields: db.__class__._settings_cache.pop(key,None)
        return dict(ok=True,slot=slot,guest_config=guest_config(db,slot))
    except Exception:
        db.db.rollback(); raise


def update_primary(db, actor, expected, code, previous, value):
    from models import Settings, Participant, ParticipantRole
    try:
        db._lock_primary_collection_capacity()
        db._android_check_receipt_admin(actor)
        db._android_check_round(1,expected)
        if not db.is_collection_roster_open(1) or db._primary_live_setting('collection_1_game_invite_published_token','') == expected:
            raise ValueError('Сбор не открыт для изменений')
        current=settings(db,1)['values']
        if current[code]!=previous: raise ValueError('Настройки изменились. Обновите экран.')
        if code=='max_guest' and db._primary_guest_mode()=='none': raise ValueError('Гости отключены')
        limits=dict(current,**{code:value})
        if limits['max_donat'] and (limits['max_tickets']<1 or limits['min_tickets']>limits['max_tickets']):
            raise ValueError('Минимум билетов превышает общий лимит')
        rows=db.db.query(Participant).all()
        def proof(p): return p.receipt_status in ('pending','processing') and bool((p.receipt_file_id or '').strip())
        donat=ParticipantRole.DONAT; ruby=ParticipantRole.RUBY; guest=ParticipantRole.GUEST; pending=ParticipantRole.PENDING
        occupied={r:sum(p.role==r or (p.role==pending and p.pending_role==r and proof(p)) for p in rows) for r in (donat,ruby)}
        tickets=sum(max(0,p.tickets or 0) for p in rows if p.role==donat)+sum(max(0,p.pending_tickets or 0) for p in rows if p.pending_role==donat and proof(p))
        if (occupied[donat]>limits['max_donat'] or occupied[ruby]>limits['max_ruby'] or tickets>limits['max_tickets'] or sum(p.role==guest for p in rows)>limits['max_guest']):
            raise ValueError('Новый лимит меньше уже занятых мест или билетов')
        key=KEYS[code]; row=db.db.query(Settings).filter_by(key=key).with_for_update().first()
        if row is None: db.db.add(Settings(key=key,value=str(value)))
        else: row.value=str(value)
        db._android_collection_audit(actor,'threshold',1,0,dict(code=code,previous=previous,value=value))
        db.db.commit(); db.__class__._settings_cache.pop(key,None)
    except Exception:
        db.db.rollback(); raise

def call(db, actor, slot, action, data):
    from models import Participant, ParticipantRole
    from account_access import complete_identity
    from sqlalchemy.exc import IntegrityError
    if action=='settings': return settings(db,slot)
    if action=='find_participant':
        tag=string(data.get('tag'),50)
        rows=db.db.query(Participant).filter(func.lower(Participant.game_tag)==tag.lower()).limit(3).all()
        return {'rows':[dict(uid=p.user_id,nick=p.game_nickname,tag=p.game_tag,unregistered=(-1000000<p.user_id<0 and p.external_member is True and p.name=='Без регистрации')) for p in rows]}
    expected=string(data.get('round'),128)
    if data.get('confirm') is not True: raise ChatError('invalid_confirmation')
    try:
        if action=='guest_config':
            previous=data.get('previous'); desired=data.get('value')
            if not isinstance(previous,dict) or set(previous)!={'mode','cost','limit','auto','drawn'} or not isinstance(desired,dict) or set(desired)!={'mode','cost','limit','auto'}:
                raise ChatError('invalid_guest_config')
            for obj in (previous,desired):
                if not isinstance(obj['mode'],str) or type(obj['cost']) is not int or type(obj['limit']) is not int or type(obj['auto']) is not bool:
                    raise ChatError('invalid_guest_config')
            if type(previous['drawn']) is not bool: raise ChatError('invalid_guest_config')
            mode,cost,cap,auto=(desired[k] for k in ('mode','cost','limit','auto'))
            if mode not in ('e','random','none') or not 0<=cap<=1000 or (mode=='none' and (cap or cost or auto)) or (mode=='e' and (not 1<=cost<=10**9 or cap<1 or auto)) or (mode=='random' and (cost or cap<1)):
                raise ChatError('invalid_guest_config')
            return update_guest_config(db,actor,slot,expected,previous,desired)
        if action=='threshold':
            code=data.get('code')
            if not isinstance(code,str) or code not in KEYS: raise ChatError('invalid_threshold')
            low=0 if slot==2 and code.startswith('max_') else 1
            high=1000 if code in ('min_tickets','min_ruby','max_donat','max_ruby','max_guest') else 1000000
            value=number(data.get('value'),low,high); previous=number(data.get('previous'),0,1000000)
            if slot==2: db.update_collection_two_threshold(code,value,android_actor=actor,android_round=expected,android_previous=previous)
            else: update_primary(db,actor,expected,code,previous,value)
            return dict(ok=True,slot=slot,code=code,previous=previous,value=value)
        if action!='manual_add': raise ChatError('unknown_action',404)
        role=data.get('role')
        if role not in ('donat','ruby','guest'): raise ChatError('invalid_role')
        amount=number(data.get('amount'),1,100000)
        if role!='guest' and data.get('external_payment_confirmed') is not True: raise ChatError('payment_confirmation_required')
        reason=string(data.get('reason'),500); tag=string(data.get('tag'),20 if data.get('new_unregistered') is True else 50)
        allocate=data.get('new_unregistered') is True
        profile=None
        if allocate:
            if data.get('uid') is not None: raise ChatError('invalid_confirmation')
            nick=string(data.get('nick'),64)
            if not complete_identity(nick,tag) or any(ord(ch)<32 or ch in '<>' for ch in nick+tag): raise ChatError('invalid_identity')
            target=-1; profile=dict(user_id=target,name='Без регистрации',game_nickname=nick,game_tag=tag,external_member=True)
        else:
            target=data.get('uid')
            if type(target) is not int or not 0<abs(target)<2**63: raise ChatError('invalid_number')
        result=db.admin_place_participant_in_round(slot,target,ParticipantRole(role),amount,new_profile=profile,expected_round_token=expected,android_actor=actor,android_tag=tag,android_reason=reason,android_allocate=allocate)
        return dict(ok=True,slot=slot,uid=result.user_id,role=role,amount=amount,unregistered=-1000000<result.user_id<0)
    except PermissionError as exc: raise ChatError('forbidden',403) from exc
    except IntegrityError as exc: raise ChatError('conflict',409) from exc
    except ValueError as exc: raise ChatError(str(exc),409) from exc
