"""Validated Android launch wizard; no financial or participant state changes in preview."""
import hashlib
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from party_android_chat import ChatError


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def normalize(raw):
    from config import config
    from collector_config import validate_collector
    from utils import sanitize_text
    if not isinstance(raw, dict):
        raise ValueError('Укажите настройки сбора')
    def integer(k, lo, hi):
        v = raw.get(k)
        if type(v) is not int or not lo <= v <= hi:
            raise ValueError('Проверьте настройку '+k)
        return v
    def string(k, limit, required=True):
        v = raw.get(k, '')
        if not isinstance(v, str) or len(v) > limit or (required and not v.strip()) or '\x00' in v:
            raise ValueError('Проверьте поле '+k)
        return v.strip()
    mode = raw.get('mode')
    if mode not in ('manual','auto','test'): raise ValueError('Выберите режим сбора')
    start = string('start_time', 5)
    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', start): raise ValueError('Укажите время ЧЧ:ММ')
    nick, tag = validate_collector(raw.get('collector_nick'),raw.get('collector_tag'))
    out = dict(start_time=start, announcement_text=string('announcement_text', 2400),collector_nick=nick,collector_tag=tag)
    for k in ('max_donat','max_ruby','max_guest','min_tickets','min_ruby'):
        out[k]=integer(k,0,1000)
    out['max_tickets']=integer('max_tickets',0,1000000)
    if not (out['max_donat'] or out['max_ruby']): raise ValueError('Выберите дилеров или спонсоров')
    if out['max_donat']:
        if not 1 <= out['min_tickets'] <= out['max_tickets']: raise ValueError('Проверьте билеты')
        method=string('payment_method',30)
        if method not in config.PAYMENT_METHODS: raise ValueError('Неизвестный способ оплаты')
        phone=string('payment_phone',100); bank=string('payment_bank',100); comment=string('payment_comment',300,False)
        details=f'📱 {sanitize_text(phone)}\n🏦 {sanitize_text(bank)}'
        if comment: details+=f'\n💬 {sanitize_text(comment)}'
        if not sanitize_text(phone) or not sanitize_text(bank): raise ValueError('Заполните реквизиты')
        out.update(ticket_price=integer('ticket_price',1,1000000),party_count=integer('party_count',1,1000000),payment_method=method,payment_details=details)
    else:
        if out['max_tickets'] or out['min_tickets']: raise ValueError('Без дилеров билеты недоступны')
        out.update(ticket_price=1,party_count=0,payment_method='',payment_details='')
    if bool(out['max_ruby']) != bool(out['min_ruby']): raise ValueError('Проверьте минимум алмазов')
    guest=raw.get('guest_admission_mode'); auto=raw.get('auto_randomizer_enabled',False)
    if guest not in ('none','e','random') or type(auto) is not bool: raise ValueError('Выберите режим гостей')
    cost=integer('guest_e_cost',0,10**9)
    if guest=='none' and (out['max_guest'] or cost or auto): raise ValueError('Режим без гостей требует нулевых лимитов')
    if guest!='none' and not out['max_guest']: raise ValueError('Укажите число мест гостей')
    if guest=='random' and (not out['max_donat'] or cost): raise ValueError('Рандомайзер доступен при наличии дилеров')
    if guest=='e' and (not cost or auto): raise ValueError('Укажите стоимость гостя за Е')
    out.update(guest_admission_mode=guest,guest_e_cost=cost,auto_randomizer_enabled=auto,
               ruby_price=1,sponsor_payment_required=False,auto_open_enabled=False,announce_override_enabled=False,
               test_mode=(mode=='test'),allow_donat=bool(out['max_donat']),allow_ruby=bool(out['max_ruby']),randomizer_triggered=False)
    return mode,out


PRIMARY_KEYS=('collection_open','collection_1_collector_round_token','collection_test_mode','party_time','party_date','party_datetime','party_announce_text','payment_method','payment_details_sbp','payment_details_ip','payment_details_self_employed','party_count','max_donat','max_ruby','max_guest','max_tickets','min_tickets_override','min_ruby_override','price_per_ticket','guest_admission_mode','guest_e_cost','auto_randomizer_enabled','randomizer_triggered','announcement_message_id','announcement_chat_id','collection_1_collector_nick','collection_1_collector_tag','collection_1_game_invitation','collection_1_game_invite_published_token','plus_guest_extra_slots','rating_primary_round_counted')


def current(db,slot):
    from config import config
    from models import Participant,ParticipantRole,CollectionEntry,CollectionTopup,Settings
    from sqlalchemy import or_
    from party_android_launch import fingerprint
    if slot==1:
        if db.is_collection_roster_open(1): raise ValueError('Сначала завершите или отмените действующий сбор №1')
        if db.db.query(Participant).filter(or_(Participant.role!=ParticipantRole.PENDING,Participant.pending_role.is_not(None),Participant.receipt_status.in_(['pending','processing']),Participant.is_guest.is_(True),Participant.paid.is_(True),Participant.guest_via_plus.is_(True))).first():
            raise ValueError('В закрытом сборе №1 остались заявки; сначала обработайте их штатным способом')
        if db.db.query(Settings).filter(Settings.key.like('primary_payment_started:%')).first(): raise ValueError('Остались незавершённые заявки')
        chat=int(db._primary_live_setting('welcome_chat_id','') or config.REQUIRED_CHAT_ID_INT or 0)
        topic=int(db._primary_live_setting('welcome_topic_id','') or config.TOPIC_ID or 0)
        state=[(k,db._primary_live_setting(k,'')) for k in PRIMARY_KEYS]
    else:
        row=db.get_collection_slot(2)
        if not row or row.status not in ('closed','finished','draft'): raise ValueError('Сначала закройте сбор №2 и привяжите топик')
        if db.db.query(CollectionEntry).filter_by(collection_id=row.id).first() or db.db.query(CollectionTopup).filter_by(collection_id=row.id).filter(CollectionTopup.status.in_(['pending_review','awaiting_receipt'])).first(): raise ValueError('Остались заявки или докупки')
        chat,topic=row.chat_id,row.topic_id
        state=fingerprint(row)
    if not chat or not topic: raise ValueError('Сначала привяжите группу и топик')
    other=db.get_collection_slot(2)
    primary=(int(db._primary_live_setting('welcome_chat_id','') or config.REQUIRED_CHAT_ID_INT or 0),int(db._primary_live_setting('welcome_topic_id','') or config.TOPIC_ID or 0))
    if other and (other.chat_id,other.topic_id)==primary: raise ValueError('Сборы должны иметь отдельные топики')
    return chat,topic,state


def plan(db,actor,slot,data):
    db._android_check_receipt_admin(actor)
    mode,settings=normalize(data.get('settings'))
    chat,topic,state=current(db,slot)
    revision=digest([actor,slot,chat,topic,state,mode,settings])
    return dict(slot=slot,actor=actor,chat=chat,topic=topic,revision=revision,mode=mode,settings=settings)


def lock(db,slot):
    if slot==1: db._lock_primary_collection_capacity()
    else:
        from models import CollectionSlot
        from sqlalchemy import text
        if db.db.get_bind().dialect.name=='sqlite': db.db.execute(text('BEGIN IMMEDIATE'))
        db.db.query(CollectionSlot).filter_by(slot_number=2).with_for_update().first()


def wizard(db,actor,slot,action,data):
    try:
        if action=='wizard_preview':
            p=plan(db,actor,slot,data)
            return {k:v for k,v in p.items() if k!='actor'}
        if data.get('confirm') is not True or not isinstance(data.get('revision'),str): raise ChatError('invalid_confirmation')
        if action=='wizard_save':
            if slot!=2: raise ValueError('Для №1 используйте открытие после предпросмотра')
            lock(db,slot)
        p=plan(db,actor,slot,data)
        if data['revision']!=p['revision']: raise ValueError('Настройки изменились. Повторите предпросмотр')
        if action=='open_round': return p
        row=db.get_collection_slot(2)
        if row.status!='draft': db.create_collection_two_backup('Перед подготовкой сбора №2',_commit=False)
        row.status='draft'; row.mode=p['mode']; row.settings_json=json.dumps(p['settings'],ensure_ascii=False); row.announcement_message_id=None
        db._android_collection_audit(actor,'wizard_save',2,0,{'time':p['settings']['start_time'],'mode':p['mode']})
        db.db.commit()
        return dict(ok=True,slot=2,status='draft')
    except PermissionError as e:
        db.db.rollback(); raise ChatError('forbidden',403) from e
    except ValueError as e:
        db.db.rollback(); raise ChatError(str(e),409) from e
    except Exception:
        db.db.rollback(); raise


def commit_primary(p,message_id):
    from database import Database
    from models import Settings,Statistic
    from config import config
    if type(message_id) is not int or message_id<=0: raise ChatError('invalid_announcement')
    try:
        with Database() as db:
            lock(db,1); db._android_check_receipt_admin(p['actor'])
            chat,topic,state=current(db,1)
            if digest([p['actor'],1,chat,topic,state,p['mode'],p['settings']])!=p['revision']: raise ValueError('Настройки изменились после публикации')
            raw=p['settings']; start=raw['start_time']; now=datetime.now(ZoneInfo(config.BOT_TIMEZONE)).replace(tzinfo=None)
            hour,minute=map(int,start.split(':')); when=now.replace(hour=hour,minute=minute,second=0,microsecond=0)
            if when<=now: when+=timedelta(days=1)
            vals=dict(collection_open='1',collection_test_mode='1' if raw['test_mode'] else '0',rating_primary_round_counted='0',collection_1_game_invitation='{}',collection_1_game_invite_published_token='',
                      party_announce_text=raw['announcement_text'],party_time=start,party_date=f'Сегодня в {start} (МСК)',party_datetime=when.isoformat(),
                      collection_1_collector_nick=raw['collector_nick'],collection_1_collector_tag=raw['collector_tag'],collection_1_collector_round_token=str(message_id),
                      announcement_message_id=str(message_id),announcement_chat_id=str(chat),collection_created_by=str(p['actor']),collection_created_by_name=str(p['actor']),
                      max_donat=str(raw['max_donat']),max_ruby=str(raw['max_ruby']),max_guest=str(raw['max_guest']),max_tickets=str(raw['max_tickets']),
                      min_tickets_override=str(raw['min_tickets']),min_ruby_override=str(raw['min_ruby']),guest_admission_mode=raw['guest_admission_mode'],guest_e_cost=str(raw['guest_e_cost']),
                      auto_randomizer_enabled='1' if raw['auto_randomizer_enabled'] else '0',randomizer_triggered='',plus_guest_extra_slots='0')
            if raw['max_donat']: vals.update(payment_method=raw['payment_method'],price_per_ticket=str(raw['ticket_price']),party_count=str(raw['party_count'])); vals['payment_details_'+raw['payment_method']]=raw['payment_details']
            db.db.query(Statistic).delete()
            for key,value in vals.items():
                row=db.db.query(Settings).filter_by(key=key).first()
                if row: row.value=value
                else: db.db.add(Settings(key=key,value=value))
            db.create_backup('Старт сбора №1',_commit=False)
            db._android_collection_audit(p['actor'],'open_round',1,0,{'round':str(message_id),'time':start,'mode':p['mode']})
            db.db.commit()
            for key in vals: Database._settings_cache.pop(key,None)
            return dict(ok=True,slot=1,round=str(message_id),status='open')
    except PermissionError as e: raise ChatError('forbidden',403) from e
    except ValueError as e: raise ChatError(str(e),409) from e
