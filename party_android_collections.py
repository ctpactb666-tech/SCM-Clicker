"""Native collection management uses the same admission and refund transactions as Telegram."""
import json
import logging
import re
from sqlalchemy import Table, Column, Integer, BigInteger, String, Text, select, ForeignKey, delete
from party_android_chat import ChatError, current_actor

log = logging.getLogger(__name__)
AUDIT = None
CONTACT = None

def broadcast_delivery_result(sent, processed, total, destinations):
    complete = sent == processed == total and all(room['sent'] for room in destinations)
    return {'ok': complete, 'status': 'completed' if complete else 'incomplete',
            'sent': sent, 'failed': processed-sent, 'processed': processed,
            'total': total, 'destinations': destinations}


def install(md):
    global AUDIT, CONTACT
    from party_android_shortlists import install as install_shortlists
    install_shortlists(md)
    CONTACT = Table('party_android_staff_contact', md,
        Column('uid', BigInteger, ForeignKey('participants.user_id', ondelete='CASCADE'), primary_key=True, autoincrement=False),
        Column('phone', String(16), nullable=False))
    AUDIT = Table('party_android_collection_audit', md,
        Column('id', Integer, primary_key=True, autoincrement=True),
        Column('actor', BigInteger, nullable=False), Column('target', BigInteger, nullable=False),
        Column('action', String(20), nullable=False), Column('slot', Integer, nullable=False),
        Column('detail', Text, nullable=False), Column('created', BigInteger, nullable=False))

def staff_contact(db, actor, action, data):
    from models import Participant
    target=data.get('uid')
    if type(target) is not int or target==0 or not -(2**63)<target<2**63:
        raise ChatError('invalid_uid')
    try:
        db._lock_primary_collection_capacity()
        db._android_check_receipt_admin(actor)
        profile=db.db.query(Participant).filter_by(user_id=target).with_for_update().first()
        if profile is None: raise ChatError('not_found',404)
        old=db.db.execute(select(CONTACT.c.phone).where(CONTACT.c.uid==target)).scalar_one_or_none() or ''
        if action=='staff_contact_get':
            return {'uid':target,'phone':old}
        if data.get('confirm') is not True: raise ChatError('confirmation_required')
        raw=data.get('phone')
        if not isinstance(raw,str) or len(raw)>40 or not re.fullmatch(r'[+0-9 ()-]*',raw):
            raise ChatError('invalid_phone')
        phone=re.sub(r'[ ()-]','',raw)
        if phone and not re.fullmatch(r'\+?[0-9]{7,15}',phone): raise ChatError('invalid_phone')
        if old!=phone:
            db.db.execute(delete(CONTACT).where(CONTACT.c.uid==target))
            if phone: db.db.execute(CONTACT.insert().values(uid=target,phone=phone))
            db._android_collection_audit(actor,'staff_contact',0,target,{'changed':True,'present':bool(phone)})
        db.db.commit()
        return {'uid':target,'phone':phone}
    except PermissionError as exc: raise ChatError('forbidden',403) from exc
    finally: db.db.rollback()


def get_admin_collection_participants(db, collection_slot: int) -> list[dict]:
    """Read both independent live rosters without mixing main and extra profiles."""
    if collection_slot not in (1, 2):
        raise ValueError("Неверный номер сбора")
    from models import ParticipantRole
    rows = []
    if collection_slot == 1:
        for p in db.get_current_collection_roster(1):
            # Unsubmitted roles and guest candidates are not paid seats.
            if p.role == ParticipantRole.PENDING and not (
                    p.pending_role in (ParticipantRole.DONAT, ParticipantRole.RUBY)
                    and p.receipt_status == "pending"
                    and isinstance(p.receipt_file_id, str)
                    and p.receipt_file_id.strip()):
                continue
            role = (p.role.value if p.role != ParticipantRole.PENDING
                    else p.pending_role.value if p.pending_role in
                    (ParticipantRole.DONAT, ParticipantRole.RUBY)
                    else "guest" if p.is_guest else None)
            if role not in ("donat", "ruby", "guest"):
                continue
            quantity = int(
                (p.tickets if p.role != ParticipantRole.PENDING else p.pending_tickets)
                if role == "donat" else
                (p.ruby_amount if p.role != ParticipantRole.PENDING else p.pending_ruby_amount)
                if role == "ruby" else 1
            )
            status = ("✅ Подтверждён" if p.role != ParticipantRole.PENDING
                      else "🧾 Чек на проверке" if p.receipt_status == "pending" and p.receipt_file_id
                      else "⏳ Ожидает чек" if role != "guest"
                      else "⏳ Кандидат в гости")
            rows.append(dict(user_id=int(p.user_id), role=role, amount=quantity,
                             nick=str(p.game_nickname or p.name or p.user_id),
                             tag=str(p.game_tag or "—"), status=status,
                             raw_status=p.receipt_status or "none",
                             confirmed=p.role != ParticipantRole.PENDING,
                             has_receipt=bool(isinstance(p.receipt_file_id, str)
                                              and p.receipt_file_id.strip())))
    else:
        for p in db.get_current_collection_roster(2):
            if p.role not in ("donat", "ruby", "guest"):
                continue
            if p.role in ("donat", "ruby") and not db._second_entry_has_proof(p):
                continue
            status = ("✅ Подтверждён" if p.approved_at is not None
                      else "🧾 Чек на проверке" if p.receipt_status == "pending"
                      else "❌ Чек отклонён" if p.receipt_status == "rejected"
                      else "⏳ Ожидает чек" if p.role != "guest"
                      else "⏳ Кандидат в гости")
            rows.append(dict(user_id=int(p.user_id), role=p.role,
                             amount=int(p.tickets if p.role == "donat"
                                        else p.ruby_amount if p.role == "ruby" else 1),
                             nick=str(p.game_nickname or p.display_name or p.user_id),
                             tag=str(p.game_tag or "—"), status=status,
                             raw_status=p.receipt_status or "none",
                             confirmed=p.approved_at is not None,
                             has_receipt=bool(p.receipt_file_id)))
    order = {"donat": 0, "ruby": 1, "guest": 2}
    return sorted(rows, key=lambda row: (
        not row["confirmed"], order[row["role"]],
        row["nick"].casefold(), row["user_id"]))


def roster_projection(db, rows, *, staff=False, include_pending=False):
    """Administrative contact details never leave the staff projection."""
    from config import config
    from models import Participant
    roots=set(config.ADMIN_IDS)
    dynamic={int(v.strip()) for v in db._primary_live_setting('dynamic_admin_ids','').split(',') if v.strip().isascii() and v.strip().isdigit()}
    visible=[r for r in rows if r['confirmed'] or (staff and include_pending)]
    contacts={}
    if staff and visible:
        ids={abs(r['user_id']) for r in visible if r['user_id']!=0}
        contacts={p.user_id:p for p in db.db.query(Participant).filter(Participant.user_id.in_(ids)).all()}
    result=[]
    for r in visible:
        target=abs(r['user_id'])
        staff_role='superadmin' if target in roots else 'admin' if target in dynamic else 'user'
        public={k:r[k] for k in ('nick','tag','role')}
        public['staff_role']=staff_role
        if staff:
            p=contacts.get(target)
            public.update(r)
            public.update(staff_role=staff_role, name=(p.name if p else '') or r['nick'],
                          username=(p.username if p else '') or '',
                          telegram_uid=target if p is not None and target>0 else None)
        result.append(public)
    return result


def wallet_summary(db, uid):
    """Read the wallet independently of any collection or registration offer."""
    from sqlalchemy import inspect
    chat = db.get_guest_wallet_chat_id()
    passes=[]
    if inspect(db.db.connection()).has_table('scm_roulette_inventory'):
        from roulette_features import RouletteInventory
        passes=[{'id':p.id,'title':p.title} for p in db.db.query(RouletteInventory.id,RouletteInventory.title).filter(RouletteInventory.user_id==uid,RouletteInventory.kind=='pass',RouletteInventory.status=='active').order_by(RouletteInventory.id).limit(30)]
    return {'balance': db.get_user_plus_total(chat, uid) if chat else None,
            'passes': passes}


def guest_offer(db, uid, slot):
    from models import ParticipantRole
    profile = db.android_guest_profile(uid)
    wait = db.paid_guest_wait_message(uid)
    if slot == 1:
        cap = db._primary_capacity_limits()["guest"]
        mode = db._primary_guest_mode()
        approved = db.get_participants_by_role(ParticipantRole.GUEST)
        paid = sum(bool(p.guest_via_plus) for p in approved)
        paid_cap = cap if mode == "e" else cap * db._live_plus_guest_ratio() // 100 + max(0, int(db._primary_live_setting("plus_guest_extra_slots", "0")))
        available = max(0, min(cap-len(approved), paid_cap-paid)) if mode in ('e','legacy') and db.is_collection_roster_open(1) and db._primary_live_setting('collection_test_mode','0') != '1' else 0
        try: cost = db._primary_guest_e_cost() if available else 0
        except ValueError: cost=available=0
        p = db.get_participant(profile)
        if p is None or p.role != ParticipantRole.PENDING or p.pending_role in (ParticipantRole.DONAT, ParticipantRole.RUBY) or p.receipt_status in ('pending','processing'):
            available = 0
    else:
        offer = db.get_collection_two_e_guest_availability()
        cost, available = offer['cost'], offer['available']
        if db.get_collection_entry(2,profile) is not None: available=0
    wallet = wallet_summary(db, uid)
    from account_access import require_collection_identity
    try: require_collection_identity(db.db, profile)
    except ValueError: available=0
    return {'slot':slot,'round':db.android_round_token(slot),'profile_id':profile,'cost':cost,'available':available,
            **wallet,'wait_message':wait,'period_days':14}


def guest_action(uid, action, data):
    from database import Database
    slot=data.get('slot')
    if type(slot) is not int or slot not in (1,2): raise ChatError('invalid_slot')
    try:
        with Database() as db:
            if action=='guest_offer': return guest_offer(db,uid,slot)
            expected=data.get('round'); profile=data.get('profile_id')
            if (data.get('confirm') is not True or not isinstance(expected,str) or not 1<=len(expected)<=128 or type(profile) is not int or abs(profile)!=uid):
                raise ChatError('invalid_confirmation')
            if action=='guest_e':
                cost=data.get('cost')
                if type(cost) is not int or not 1<=cost<=10**9: raise ChatError('invalid_confirmation')
                chat=db.get_guest_wallet_chat_id()
                if not chat: raise ValueError('Общий баланс не настроен')
                db.db.rollback()
                if slot==1:
                    balance=db.redeem_primary_guest_slot(profile,uid,chat,cost,1,android_round=expected,android_actor=uid)
                    result={'charged':cost,'balance':balance}
                else: result=db.redeem_collection_two_e_guest(profile,cost,android_round=expected,android_actor=uid)
                return {'ok':True,'slot':slot,'uid':profile,**result}
        from roulette_features import apply_guest_pass
        pass_id=data.get('pass_id')
        if type(pass_id) is not int or not 1<=pass_id<=2**31-1: raise ChatError('invalid_confirmation')
        result=apply_guest_pass(uid,pass_id,slot,expected_profile_id=profile,android_round=expected,android_actor=uid)
        return {'ok':True,'uid':profile,**result}
    except ValueError as exc: raise ChatError(str(exc),409) from exc

class Collections:
    def __init__(self, engine, actor=current_actor):
        self.engine, self.actor = engine, actor

    def call(self, token, action, data):
        from database import Database
        if not isinstance(data, dict):
            raise ChatError('invalid_request')
        if action == 'overlay_schedule':
            import time
            from party_android_notifications import staff_overlay_schedule
            with self.engine.connect() as conn:
                uid, live_role, _ = self.actor(conn,token)
                if live_role not in ('admin','superadmin'): raise ChatError('forbidden',403)
                return staff_overlay_schedule(conn,uid,time.time())
        if action == 'staff_inbox':
            import time
            from party_android_notifications import staff_receipt_events
            with self.engine.connect() as conn:
                # Revalidate the actor on the same connection as the queue read.
                uid, live_role, _ = self.actor(conn,token)
                if live_role not in ('admin','superadmin'): raise ChatError('forbidden',403)
                tasks=staff_receipt_events(conn,time.time())
                from models import Participant, NicknameRegistry
                ids={e['target_uid'] for e in tasks}
                if ids:
                    p=Participant.__table__
                    names={row.user_id:(row.game_nickname,row.game_tag) for row in conn.execute(
                        select(p.c.user_id,p.c.game_nickname,p.c.game_tag).where(p.c.user_id.in_(ids)))}
                    n=NicknameRegistry.__table__
                    for row in conn.execute(select(n.c.user_id,n.c.game_nickname,n.c.game_tag).where(n.c.user_id.in_({i for i in ids if i>0}))):
                        if row.game_nickname and row.game_tag: names[row.user_id]=(row.game_nickname,row.game_tag)
                    for e in tasks:
                        nick,tag=names.get(e['target_uid'],('',''))
                        e.update(nickname=nick or '',tag=tag or '')
                return {'tasks':sorted(tasks,key=lambda e:(e['created'],e['id']),reverse=True),'count':len(tasks)}
        with self.engine.connect() as conn:
            uid, role, _ = self.actor(conn, token)
        if action in ('game_profiles','game_profile_create','game_profile_switch'):
            from party_android_game_profiles import handle
            with Database() as db: return handle(db,uid,action,data)
        if action == 'wallet':
            with Database() as db:
                return wallet_summary(db, uid)
        if action in ('guest_offer','guest_e','guest_pass'):
            return guest_action(uid, action, data)
        if action == 'eligibility':
            with Database() as db:
                wait = db.paid_guest_wait_message(uid)
                return {'paid_guest_available': not bool(wait), 'wait_message': wait, 'period_days': 14}
        if action == 'round_details':
            slot=data.get('slot')
            if type(slot) is not int or slot not in (1,2): raise ChatError('invalid_slot')
            from party_android_snapshot import round_details
            with Database() as db: return round_details(db,slot)
        if action == 'public_roster':
            slot=data.get('slot')
            if type(slot) is not int or slot not in (1,2): raise ChatError('invalid_slot')
            with Database() as db:
                if not db.is_collection_roster_open(slot): return {'participants': []}
                rows=get_admin_collection_participants(db,slot)
                return {'participants': roster_projection(db,rows,staff=role in ('admin','superadmin'))}
        if role not in ('admin', 'superadmin'):
            raise ChatError('forbidden', 403)
        if action == 'broadcast_upload_authorize':
            if role!='superadmin': raise ChatError('forbidden',403)
            return {'uid':uid}
        if action == 'broadcast_saved_media':
            if role!='superadmin': raise ChatError('forbidden',403)
            with Database() as db:
                return {'media':[kind for kind in ('photo','video','document') if db.get_setting('update_broadcast_'+kind,'')]}
        if action == 'broadcast_send':
            import hashlib
            from handlers import broadcast_recipient_ids
            from models import ParticipantRole, Settings
            mode,body=data.get('mode'),data.get('text')
            if mode not in ('normal','update') or not isinstance(body,str) or not body.strip() or len(body)>3000 or data.get('confirm') is not True:
                raise ChatError('invalid_request',400)
            if mode=='update' and role!='superadmin': raise ChatError('forbidden',403)
            with Database() as db:
                db._lock_primary_collection_capacity()
                live_uid,live_role,_=self.actor(db.db.connection(),token)
                if live_uid!=uid or live_role not in ('admin','superadmin') or mode=='update' and live_role!='superadmin':
                    raise ChatError('forbidden',403)
                media={}
                attachment=data.get('attachment')
                if attachment is not None:
                    if live_role!='superadmin' or not isinstance(attachment,str) or len(attachment)!=32 or any(ch not in '0123456789abcdef' for ch in attachment): raise ChatError('invalid_attachment',400)
                    stored=db.get_setting(f'android_broadcast_attachment_{uid}_{attachment}','')
                    if not stored: raise ChatError('invalid_attachment',409)
                    item=json.loads(stored)
                    media={item['kind']:item['file_id']}
                if data.get('saved_media') is True:
                    if attachment is not None: raise ChatError('invalid_attachment',400)
                    if mode!='update': raise ChatError('invalid_request',400)
                    media={kind:db.get_setting('update_broadcast_'+kind,'') or None for kind in ('photo','video','document')}
                    if not any(media.values()): raise ChatError('no_saved_media',409)
                recipients=broadcast_recipient_ids(db.get_participants_by_role(ParticipantRole.PENDING))
                if data.get('recipients')!=len(recipients): raise ChatError('audience_changed',409)
                if len(recipients)>200: raise ChatError('use_telegram_for_large_broadcast',409)
                key='android_broadcast_'+hashlib.sha256((mode+'\\n'+body.strip()).encode()).hexdigest()[:40]
                if db.db.query(Settings).filter_by(key=key).first(): raise ChatError('broadcast_already_claimed',409)
                db.db.add(Settings(key=key,value='claimed'))
                db._android_collection_audit(uid,'broadcast_send',0,0,{'mode':mode,'recipients':len(recipients)})
                db.db.commit()
            return {'mode':mode,'text':body.strip(),'recipients':recipients,'claim':key,'media':media}
        if action == 'broadcast_status':
            import hashlib
            from models import Settings
            mode,body=data.get('mode'),data.get('text')
            if mode not in ('normal','update') or not isinstance(body,str) or not body.strip() or len(body)>3000:
                raise ChatError('invalid_request',400)
            if mode=='update' and role!='superadmin': raise ChatError('forbidden',403)
            key='android_broadcast_'+hashlib.sha256((mode+'\\n'+body.strip()).encode()).hexdigest()[:40]
            with Database() as db:
                row=db.db.query(Settings).filter_by(key=key).first()
                if not row: return {'status':'not_started'}
                if row.value=='claimed': return {'status':'claimed'}
                return json.loads(row.value)
        if action == 'broadcast_preview':
            from handlers import broadcast_recipient_ids
            from models import ParticipantRole
            mode=data.get('mode')
            if mode not in ('normal','update'): raise ChatError('invalid_request',400)
            if mode=='update' and role!='superadmin': raise ChatError('forbidden',403)
            with Database() as db:
                recipients=broadcast_recipient_ids(db.get_participants_by_role(ParticipantRole.PENDING))
            return {'mode':mode,'recipients':len(recipients),'destinations':['welcome','broadcast'] if mode=='normal' else ['nickname']}
        if action == 'invite_by_id':
            target=data.get('uid')
            if type(target) is not int or not 0<target<2**52 or data.get('confirm') is not True:
                raise ChatError('invalid_request',400)
            from handlers import get_welcome_chat_id
            from account_access import access_reason
            chat=get_welcome_chat_id()
            if not chat: raise ChatError('not_configured',409)
            with Database() as db:
                db._lock_primary_collection_capacity()
                live_uid,live_role,_=self.actor(db.db.connection(),token)
                if live_uid!=uid or live_role not in ('admin','superadmin'): raise ChatError('forbidden',403)
                if access_reason(db.db,target): raise ChatError('target_blocked',409)
                db._android_collection_audit(uid,'invite_by_id',0,target,{})
                db.db.commit()
            return {'uid':target,'chat':chat}
        if action == 'telegram_binding_save':
            if role != 'superadmin': raise ChatError('forbidden',403)
            if data.get('confirm') is not True: raise ChatError('confirmation_required',400)
            from handlers import ROOM_BINDING_KINDS
            from models import Settings, CollectionSlot
            from config import config
            kind,chat,topic=data.get('kind'),data.get('chat'),data.get('topic')
            if not isinstance(kind,str) or kind not in ROOM_BINDING_KINDS or type(chat) is not int or not -(2**52)<chat<0 or type(topic) is not int or not 0<topic<2**31:
                raise ChatError('invalid_binding',400)
            with Database() as db:
                db._lock_primary_collection_capacity()
                live_uid,live_role,_=self.actor(db.db.connection(),token)
                if live_uid!=uid or live_role!='superadmin': raise ChatError('forbidden',403)
                slot=db.db.query(CollectionSlot).filter_by(slot_number=2).with_for_update().first()
                if kind=='welcome' and db.is_collection_roster_open(1): raise ChatError('round_open',409)
                if kind=='collection_two' and slot and slot.status=='open': raise ChatError('round_open',409)
                def number(key,default=None):
                    try: return int(db._primary_live_setting(key) or default)
                    except (ValueError,TypeError): return None
                primary=(number('welcome_chat_id',config.REQUIRED_CHAT_ID_INT),number('welcome_topic_id',config.TOPIC_ID))
                secondary=(slot.chat_id,slot.topic_id) if slot else (number('collection_two_chat_id'),number('collection_two_topic_id'))
                if kind=='collection_two' and (chat,topic)==primary or kind=='welcome' and (chat,topic)==secondary:
                    raise ChatError('duplicate_topic',409)
                cfg=ROOM_BINDING_KINDS[kind]
                for key,value in ((cfg['chat_key'],str(chat)),(cfg['topic_key'],str(topic))):
                    row=db.db.query(Settings).filter_by(key=key).first()
                    if row is None: db.db.add(Settings(key=key,value=value))
                    else: row.value=value
                if kind=='collection_two':
                    if slot is None:
                        slot=CollectionSlot(slot_number=2)
                        db.db.add(slot)
                    slot.chat_id=chat
                    slot.topic_id=topic
                db._android_collection_audit(uid,'telegram_binding',0,0,{'kind':kind,'chat':chat,'topic':topic})
                db.db.commit()
                for key in (cfg['chat_key'],cfg['topic_key']): Database._settings_cache.pop(key,None)
            return {'ok':True,'kind':kind,'chat':chat,'topic':topic}
        if action == 'telegram_binding_preview':
            if role != 'superadmin': raise ChatError('forbidden',403)
            from handlers import ROOM_BINDING_KINDS, get_welcome_chat_id, get_welcome_topic_id, get_collection_two_topic
            kind=data.get('kind')
            chat=data.get('chat')
            topic=data.get('topic')
            if not isinstance(kind,str) or kind not in ROOM_BINDING_KINDS or type(chat) is not int or not -(2**52)<chat<0 or type(topic) is not int or not 0<topic<2**31:
                raise ChatError('invalid_binding',400)
            with Database() as db:
                if kind=='welcome' and db.is_collection_roster_open(1):
                    raise ChatError('round_open',409)
                if kind=='collection_two':
                    slot=db.get_collection_slot(2)
                    if slot and slot.status=='open': raise ChatError('round_open',409)
                if kind=='collection_two' and (chat,topic)==(get_welcome_chat_id(),get_welcome_topic_id()):
                    raise ChatError('duplicate_topic',409)
                if kind=='welcome' and (chat,topic)==get_collection_two_topic():
                    raise ChatError('duplicate_topic',409)
            return {'kind':kind,'chat':chat,'topic':topic}
        if action == 'telegram_bindings':
            if role != 'superadmin': raise ChatError('forbidden',403)
            from handlers import (get_required_chat_id, get_welcome_chat_id,
                get_welcome_topic_id, get_collection_two_topic,
                get_broadcast_pin_chat_id, get_broadcast_pin_topic_id,
                get_nickname_chat_id, get_nickname_topic_id,
                get_giveaway_chat_id, get_giveaway_topic_id,
                get_plus_points_chat_id, get_plus_points_topic_id)
            second_chat, second_topic = get_collection_two_topic()
            return {'subscription_chat':get_required_chat_id(),
                'primary':{'chat':get_welcome_chat_id(),'topic':get_welcome_topic_id()},
                'secondary':{'chat':second_chat,'topic':second_topic},
                'broadcast':{'chat':get_broadcast_pin_chat_id(),'topic':get_broadcast_pin_topic_id()},
                'nickname':{'chat':get_nickname_chat_id(),'topic':get_nickname_topic_id()},
                'giveaway':{'chat':get_giveaway_chat_id(),'topic':get_giveaway_topic_id()},
                'points':{'chat':get_plus_points_chat_id(),'topic':get_plus_points_topic_id()}}
        if action == 'activity_gate_set':
            if role != 'superadmin': raise ChatError('forbidden',403)
            from handlers import get_welcome_chat_id
            if not get_welcome_chat_id(): raise ChatError('not_configured',409)
            if data.get('confirm') is not True or type(data.get('enabled')) is not bool:
                raise ChatError('invalid_request',400)
            return {'enabled':data['enabled']}
        if action == 'activity_checkins':
            from handlers import get_welcome_chat_id, now_local
            chat_id = get_welcome_chat_id()
            if not chat_id:
                raise ChatError('not_configured',409)
            page = data.get('page',0)
            if type(page) is not int or not 0 <= page <= 100000:
                raise ChatError('invalid_page',400)
            with Database() as db:
                ids = sorted(set(db.get_today_checkin_user_ids(chat_id,now_local().strftime('%Y-%m-%d'))))
                members = {m.user_id:m for m in db.get_all_chat_members_activity(chat_id)}
                pages = max(1,(len(ids)+49)//50)
                page = min(page,pages-1)
                rows = [{'id':i,'name':getattr(members.get(i),'full_name',None),
                         'username':getattr(members.get(i),'username',None)}
                        for i in ids[page*50:(page+1)*50]]
            return {'rows':rows,'page':page,'pages':pages,'total':len(ids)}
        if action == 'activity_summary':
            from handlers import (get_welcome_chat_id, get_activity_stats,
                get_activity_module_enabled, is_checkin_gate_enabled)
            chat_id = get_welcome_chat_id()
            if not chat_id:
                raise ChatError('not_configured',409)
            summary, _ = get_activity_stats(chat_id)
            return {'summary': summary.replace('*',''),
                'activity_enabled':get_activity_module_enabled(),
                'gate_enabled':is_checkin_gate_enabled()}
        if action == 'points_list':
            from party_android_points import points_list
            with Database() as db: return points_list(db, data)
        if action == 'scm_stats':
            from party_android_points import scm_stats
            with Database() as db: return scm_stats(db)
        if action in ('event_roster', 'event_applications'):
            from party_android_events import event_directory
            with Database() as db: return event_directory(db, action, data)
        if action == 'event_review':
            from party_android_events import event_review
            with Database() as db: return event_review(db, uid, data)
        if action == 'event_finish':
            from party_android_events import event_finish
            with Database() as db: return event_finish(db, uid, data)
        if action in ('shortlist','shortlist_history','shortlist_mark'):
            from party_android_shortlists import call as shortlists
            with Database() as db: return shortlists(db,uid,action,data)
        if action in ('staff_contact_get','staff_contact_set'):
            with Database() as db: return staff_contact(db,uid,action,data)
        if action in ('users','staff_list','staff_role'):
            from party_android_management import directory
            with Database() as db: return directory(db,uid,action,data)
        if action in ('block','unblock'):
            if role != 'superadmin': raise ChatError('forbidden',403)
            target=data.get('uid'); reason=data.get('reason')
            if (data.get('confirm') is not True or type(target) is not int or not 0<target<2**63 or target==uid or not isinstance(reason,str) or not 1<=len(reason.strip())<=500):
                raise ChatError('invalid_confirmation')
            with Database() as db:
                try:
                    blocked = action == 'block'
                    if not db.set_user_blocked(target,uid,blocked,reason=reason.strip(),android_actor=uid):
                        raise ChatError('already_blocked' if blocked else 'already_unblocked',409)
                except PermissionError as exc: raise ChatError('forbidden',403) from exc
                except ValueError as exc: raise ChatError(str(exc),409) from exc
            return {'ok':True,'uid':target,'blocked':blocked,'reason':reason.strip()}
        if action in ('invite_status','invite_game'):
            from party_android_invites import staff_status
            if action == 'invite_status':
                with Database() as db: return staff_status(db)
            slot=data.get('slot'); expected=data.get('round')
            if type(slot) is not int or slot not in (1,2) or not isinstance(expected,str) or not 1<=len(expected)<=128 or data.get('confirm') is not True:
                raise ChatError('invalid_confirmation')
            from handlers import _claim_ready_invite
            try: claimed=_claim_ready_invite(slot,expected,True,android_actor=uid)
            except PermissionError as exc: raise ChatError('forbidden',403) from exc
            if not claimed: raise ChatError('invitation_already_sent_or_unavailable',409)
            return {'ok':True,'slot':slot,'round':expected,'actor':uid,'delivery':'queued'}
        if action == 'audit':
            before = data.get('before', 2**63-1)
            if type(before) is not int or not 0 < before < 2**63:
                raise ChatError('invalid_request')
            with self.engine.connect() as c:
                records = [dict(r) for r in c.execute(select(AUDIT).where(AUDIT.c.id < before).order_by(AUDIT.c.id.desc()).limit(50)).mappings()]
            for r in records: r['detail'] = json.loads(r['detail'])
            return {'audit': records, 'next_before': records[-1]['id'] if len(records)==50 else None}
        slot = data.get('slot')
        if type(slot) is not int or slot not in (1, 2):
            raise ChatError('invalid_slot')
        with Database() as db:
            if action in ('collector_get','collector_set'):
                from collector_config import collector_round_token, configured_collector, replace_round_collector
                if action == 'collector_get':
                    collector = configured_collector(db, slot)
                    token = collector_round_token(db, slot)
                    if not collector or not token:
                        raise ChatError('collector_not_configured', 409)
                    return {'nick': collector['nick'], 'tag': collector['tag'], 'round_token': token}
                token = data.get('round_token')
                if data.get('confirm') is not True or not isinstance(token, str) or not 1 <= len(token) <= 128:
                    raise ChatError('invalid_confirmation')
                try:
                    return replace_round_collector(db, slot, data.get('nick'), data.get('tag'), expected_token=token, android_actor=uid)
                except PermissionError as exc:
                    raise ChatError('forbidden', 403) from exc
                except ValueError as exc:
                    raise ChatError(str(exc), 409) from exc
            if action in ('live_settings','live_announcement','live_payment','live_republish'):
                from party_android_management import live
                return live(db,uid,slot,action,data)
            if action in ('wizard_preview','wizard_save') or (action=='open_round' and slot==1):
                from party_android_wizard import wizard
                return wizard(db,uid,slot,action,data)
            if action in ('open_preview','open_round'):
                if slot!=2: raise ChatError('slot_not_supported',409)
                from party_android_launch import prepare
                return prepare(db,uid,action,data)
            if action in ('settings','find_participant','manual_add','threshold','guest_config'):
                from party_android_admin import call
                return call(db,uid,slot,action,data)
            if action == 'test_to_real':
                expected=data.get('round')
                if data.get('confirm') is not True or not isinstance(expected,str) or not 1<=len(expected)<=128:
                    raise ChatError('invalid_confirmation')
                try:
                    convert=db.convert_primary_test_to_real if slot==1 else db.convert_collection_two_test_to_real
                    users=convert(android_actor=uid,android_round=expected)
                except PermissionError as exc: raise ChatError('forbidden',403) from exc
                except ValueError as exc: raise ChatError(str(exc),409) from exc
                return {'ok':True,'slot':slot,'round':expected,'users':users}
            if action == 'random_draw':
                expected=data.get('round')
                if data.get('confirm') is not True or not isinstance(expected,str) or not 1<=len(expected)<=128:
                    raise ChatError('invalid_confirmation')
                try:
                    winners=db.admin_confirm_guest_tags(slot,[],expected_round_token=expected,android_actor=uid,random_draw=True)
                except PermissionError as exc: raise ChatError('forbidden',403) from exc
                except ValueError as exc: raise ChatError(str(exc),409) from exc
                return {'ok':True,'slot':slot,'round':expected,'winners':[{'uid':i,'nick':n} for i,n in winners]}
            if action in ('cancel_round','finish_round'):
                expected=data.get('round'); reason=data.get('reason')
                if (data.get('confirm') is not True or not isinstance(expected,str) or not 1<=len(expected)<=128
                    or not isinstance(reason,str) or not 1<=len(reason.strip())<=500
                    or (action=='cancel_round' and data.get('manual_refunds_ack') is not True)):
                    raise ChatError('invalid_confirmation')
                try:
                    if slot==1 and action=='finish_round':
                        event=db.finish_primary_after_invite_if_due(android_actor=uid,android_round=expected,android_reason=reason.strip())
                        if event is None: raise ValueError('Нет действующего приглашения, не истекли пять минут или остались необработанные чеки')
                        return {'ok':True,'slot':1,'round':expected,'status':event['status'],'ratings_credited':event['ratings_credited'],'manual_refunds_required':False}
                    refunds=[]
                    if slot==1:
                        db.close_primary_round(refund_cancelled=True,android_actor=uid,android_round=expected,android_reason=reason.strip(),refund_details=refunds)
                    else:
                        db.change_collection_status(2,'closed' if action=='cancel_round' else 'finished',android_actor=uid,android_round=expected,android_reason=reason.strip(),refund_details=refunds)
                except PermissionError as exc: raise ChatError('forbidden',403) from exc
                except ValueError as exc: raise ChatError(str(exc),409) from exc
                return {'ok':True,'slot':slot,'round':expected,'status':'closed' if action=='cancel_round' else 'finished','manual_refunds_required':action=='cancel_round','refunds':refunds}
            if action == 'roster':
                rounds = [db.android_round_token(i) for i in (1, 2)]
                return {'slot': slot, 'open': db.is_collection_roster_open(slot),
                        'rounds': rounds, 'test_mode': (db._primary_live_setting('collection_test_mode','0')=='1' if slot==1 else getattr(db.get_collection_slot(2),'mode',None)=='test'), 'participants': roster_projection(db,get_admin_collection_participants(db,slot),staff=True,include_pending=True)}
            target = data.get('uid'); expected = data.get('round'); amount = data.get('amount')
            expected_role = data.get('role'); status = data.get('status')
            if (data.get('confirm') is not True or type(target) is not int or not 0 < abs(target) < 2**63
                or type(amount) is not int or not 1 <= amount <= 100000
                or expected_role not in ('donat','ruby','guest') or not isinstance(status, str) or len(status)>40
                or not isinstance(expected,str) or not 1 <= len(expected)<=128):
                raise ChatError('invalid_confirmation')
            actual = next((r for r in get_admin_collection_participants(db,slot) if r['user_id']==target), None)
            if not actual or (actual['role'],actual['amount'],actual['raw_status']) != (expected_role,amount,status):
                raise ChatError('stale_selection',409)
            # End the read transaction before the existing BEGIN IMMEDIATE / row locks.
            db.db.rollback()
            try:
                if action == 'remove':
                    method = db.cancel_primary_unconfirmed_application if slot == 1 else db.cancel_collection_two_application
                    extra = {} if slot == 1 else {'allow_confirmed': True}
                    refund = method(target, admin_id=uid, expected_role=expected_role, expected_amount=amount,
                        expected_status=status, return_refund=True, android_round=expected, android_actor=uid, **extra)
                    return {'ok':True, 'uid':target, 'slot':slot, 'role':expected_role, 'refund':refund}
                if action == 'move':
                    other = data.get('target_round')
                    if not isinstance(other,str) or not 1 <= len(other)<=128:
                        raise ChatError('invalid_confirmation')
                    rounds = (expected,other) if slot==1 else (other,expected)
                    moved = db.move_participant_between_collections(slot,target,expected_role=expected_role,
                        expected_amount=amount,android_rounds=rounds,android_actor=uid,android_status=status)
                    return {'ok':True, **moved}
                raise ChatError('unknown_action',404)
            except PermissionError as exc:
                raise ChatError('forbidden',403) from exc
            except ValueError as exc:
                raise ChatError(str(exc),409) from exc

async def notify(result, action):
    # Commit precedes Telegram effects. Never retry a financial mutation when delivery fails.
    from config import config
    from aiogram import Bot
    from handlers import safe_send_message, update_party_slots_message, update_collection_two_slots_message
    if action in ('live_announcement','live_republish'):
        from handlers import publish_current_scm_announcement
        async with Bot(token=config.BOT_TOKEN).context() as bot:
            status=await publish_current_scm_announcement(bot,result['slot'],force=True,expected_round=result['round'])
        return {'publication':status}
    if action == 'test_to_real':
        from handlers import resolve_chat_id
        from database import Database
        sent=0
        async with Bot(token=config.BOT_TOKEN).context() as bot:
            for profile in result.get('users',[]):
                try:
                    with Database() as db:
                        p=db.get_participant(profile) if result['slot']==1 else db.get_collection_entry(2,profile)
                        role=p.pending_role.value if result['slot']==1 else p.role
                        amount=(p.pending_tickets if role=='donat' else p.pending_ruby_amount) if result['slot']==1 else (p.tickets if role=='donat' else p.ruby_amount)
                        if result['slot']==1:
                            from handlers import get_active_payment_info
                            details=get_active_payment_info().get('details','')
                        else:
                            details=json.loads(db.get_collection_slot(2).settings_json or '{}').get('payment_details','')
                    msg=f"Сбор №{result['slot']} переведён в реальный. "
                    msg+=(f"Билетов: {amount}. Реквизиты: {details}. Пришлите чек." if role=='donat' else f"Алмазов: {amount}. Пришлите скриншот алмазов. Денежный перевод не требуется.")
                    msg+=" На отправку — 5 минут. Откройте SCM Android или бота."
                    await bot.send_message(resolve_chat_id(profile),msg,parse_mode=None)
                    sent+=1
                except Exception: log.exception('Test conversion notification failed')
            refreshed=await (update_party_slots_message(bot) if result['slot']==1 else update_collection_two_slots_message(bot))
        return {'notified':sent,'total':len(result.get('users',[])),'board_refresh':bool(refreshed)}
    if action in ('cancel_round','finish_round'):
        from database import Database
        from handlers import get_welcome_chat_id, get_welcome_topic_id
        async with Bot(token=config.BOT_TOKEN).context() as bot:
            notified=0
            if action=='cancel_round':
                for refund in result.get('refunds',[]):
                    text=f"Сбор №{result['slot']} отменён. "
                    if refund['e']: text+=f"Возвращено {refund['e']} Е-баллов. "
                    if refund['pass']: text+='Бесплатный пропуск возвращён. '
                    try:
                        notified+=bool(await safe_send_message(bot,refund['uid'],text.strip(),parse_mode=None))
                    except Exception: log.exception('Cancellation refund notification failed')
            refreshed=delivered=False
            try:
                if result['slot']==1:
                    chat,topic=get_welcome_chat_id(),get_welcome_topic_id()
                    refreshed=await update_party_slots_message(bot)
                else:
                    with Database() as db:
                        slot=db.get_collection_slot(2); chat,topic=slot.chat_id,slot.topic_id
                    refreshed=await update_collection_two_slots_message(bot)
                delivered=False
                if chat and topic:
                    msg=f"Сбор №{result['slot']} " + ('отменён. Приём заявок и чеков остановлен.' if action=='cancel_round' else 'завершён.')
                    delivered=bool(await safe_send_message(bot,chat,msg,message_thread_id=topic,parse_mode=None))
            except Exception: log.exception('Cancellation or completion announcement failed')
            return {'board_refresh':bool(refreshed),'announcement_sent':delivered,'refund_notified':notified,'refund_total':len(result.get('refunds',[]))}
    if action == 'random_draw':
        async with Bot(token=config.BOT_TOKEN).context() as bot:
            fn=update_party_slots_message if result['slot']==1 else update_collection_two_slots_message
            refreshed=await fn(bot)
            count=0
            for winner in result['winners']:
                if abs(winner['uid'])>=1000000:
                    count+=bool(await safe_send_message(bot,abs(winner['uid']),f"Вы получили гостевое место в сборе №{result['slot']} SCM!",parse_mode=None))
            return {'board_refresh':bool(refreshed),'notified':count}
    if action == 'guest_config':
        async with Bot(token=config.BOT_TOKEN).context() as bot:
            fn=update_party_slots_message if result['slot']==1 else update_collection_two_slots_message
            await fn(bot)
        return {'refresh_requested':True}
    if action == 'threshold':
        from handlers import _threshold_after_update
        async with Bot(token=config.BOT_TOKEN).context() as bot:
            await _threshold_after_update(bot,result['code'],result['slot'],result['previous'],result['value'])
        return {'refresh_requested':True}
    if action == 'manual_add':
        msg = f"Администратор добавил вас в сбор №{result['slot']}."
    elif action == 'remove':
        refund = result['refund']
        msg = f"Администратор удалил вашу заявку из сбора №{result['slot']}. Место освобождено."
        if refund['e']: msg += f" Возвращено {refund['e']} Е-баллов."
        if refund['pass']: msg += " Бесплатный пропуск возвращён."
    elif action == 'block':
        msg = 'Ваш доступ к SCM заблокирован администрацией. Заявки в обоих сборах аннулированы. Причина: ' + result.get('reason','')
    elif action == 'unblock':
        msg = 'Доступ к SCM восстановлен. Войдите в Android-приложение заново. Аннулированные заявки и баллы не восстанавливаются.'
    elif action in ('guest_e','guest_pass'):
        msg = f"Вы записаны гостем в сбор №{result['slot']}. " + (f"Списано {result['charged']} Е." if action=='guest_e' else 'Использован пропуск. Е не списаны.')
    else:
        msg = f"Администратор перенёс вашу заявку из сбора №{result['from']} в сбор №{result['to']}."
        if result['role'] != 'guest': msg += " Пришлите чек повторно. Повторно оплачивать автоматически не нужно."
    delivery = {'user_notified':False,'board_refresh':False}
    async with Bot(token=config.BOT_TOKEN).context() as bot:
        try:
            if not result.get('unregistered'):
                delivery['user_notified'] = bool(await safe_send_message(bot,abs(result['user_id'] if action=='move' else result['uid']),msg,parse_mode=None))
        except Exception: log.exception('Native collection notification failed')
        if action in ('block','unblock'):
            from handlers import get_required_chat_id
            from db_offload import run_background_db
            def announcement_target():
                with Database() as db:
                    p=db.get_participant(result['uid'])
                    return f'{p.game_nickname or p.name or result["uid"]} · тег {p.game_tag or "—"}' if p else f'Telegram ID {result["uid"]}'
            delivery['group_notified']=False
            try:
                group=await run_background_db(get_required_chat_id)
                target=await run_background_db(announcement_target)
                status='⛔ Доступ к SCM заблокирован' if action=='block' else '✅ Доступ к SCM восстановлен'
                if group:
                    delivery['group_notified']=bool(await safe_send_message(bot,group,f'{status}.\nПользователь: {target}\nПричина: {result.get("reason", "")}',parse_mode=None))
            except Exception: log.exception('Native security group notification failed')
        try:
            first = await update_party_slots_message(bot)
            second = await update_collection_two_slots_message(bot)
            delivery['board_refresh'] = bool(first and second)
        except Exception: log.exception('Native collection board refresh failed')
    return delivery

def install_routes(app):
    from aiohttp import web
    from models import engine
    from party_android_auth import enabled
    from db_offload import run_background_db
    service = Collections(engine)
    import asyncio
    invite_tasks=set()
    async def deliver_event_finish(result):
        from aiogram import Bot
        from config import config
        from handlers import get_giveaway_topic_id
        try:
            message='🏁 РОЗЫГРЫШ ЗАВЕРШЁН!\n\nСпасибо всем, кто участвовал! 🎉'
            if result['_eligible_names']:
                message+='\n\nУчастники розыгрыша приза:\n'+'\n'.join('⭐ '+name for name in result['_eligible_names'])
            async with Bot(token=config.BOT_TOKEN).context() as bot:
                await bot.send_message(result['_chat_id'],message,message_thread_id=get_giveaway_topic_id(),parse_mode=None)
        except Exception as exc:
            log.warning('Event closed; Telegram announcement failed (%s)',type(exc).__name__)
    async def deliver_event_review(result):
        from aiogram import Bot
        from config import config
        from handlers import update_giveaway_list_message, resolve_chat_id
        try:
            async with Bot(token=config.BOT_TOKEN).context() as bot:
                if result['status']=='paid':
                    await update_giveaway_list_message(bot,result['event_id'])
                    message=f"✅ Оплата подтверждена! Вы участвуете в розыгрыше с {result['tickets']} вечеринками. Удачи! 🎉"
                else:
                    message="❌ Чек по розыгрышу отклонён. Если это ошибка, обратитесь к администратору."
                await bot.send_message(resolve_chat_id(result['user_id']),message,parse_mode=None)
        except Exception as exc:
            log.warning('Event review committed; Telegram notification was not delivered (%s)',type(exc).__name__)
    async def deliver_invite(result):
        from aiogram import Bot
        from config import config
        from handlers import dispatch_android_invite
        try:
            async with Bot(token=config.BOT_TOKEN).context() as bot:
                await dispatch_android_invite(bot,result['actor'],result['slot'],result['round'])
        except Exception:
            log.exception('Native invite claimed; Telegram delivery incomplete, duplicate launch blocked')
    async def drain_invites(_):
        if invite_tasks:
            _,pending=await asyncio.wait(tuple(invite_tasks),timeout=30)
            for task in pending: task.cancel()
            await asyncio.gather(*pending,return_exceptions=True)
    app.on_cleanup.append(drain_invites)
    async def deliver_broadcast(result):
        from aiogram import Bot
        from config import config
        from handlers import send_broadcast_message, get_welcome_chat_id, get_welcome_topic_id, get_nickname_chat_id, get_nickname_topic_id, get_broadcast_pin_chat_id, get_broadcast_pin_topic_id
        from database import Database
        from models import Settings
        def persist_delivery(payload):
            with Database() as db:
                row=db.db.query(Settings).filter_by(key=result['claim']).first()
                if row is None: raise RuntimeError('missing broadcast claim')
                row.value=json.dumps(payload)
                db.db.commit()
        sent=0
        processed=0
        destinations=[]
        failures={}
        try:
            async with Bot(token=config.BOT_TOKEN).context() as bot:
                for index,target in enumerate(result['recipients'],1):
                    sent+=int(await send_broadcast_message(bot,target,result['text'],delivery_failures=failures,**result.get('media',{})))
                    processed=index
                    await run_background_db(persist_delivery,{'status':'running','sent':sent,'failed':processed-sent,'processed':processed,'total':len(result['recipients']),'destinations':destinations},operation_label='android.broadcast.progress')
                    await asyncio.sleep(.05)
                rooms=[(get_welcome_chat_id(),get_welcome_topic_id()),(get_broadcast_pin_chat_id(),get_broadcast_pin_topic_id())] if result['mode']=='normal' else [(get_nickname_chat_id(),get_nickname_topic_id())]
                for chat,topic in dict.fromkeys(rooms):
                    if chat:
                        ok=await send_broadcast_message(bot,chat,result['text'],message_thread_id=topic,**result.get('media',{}))
                        destinations.append({'chat':chat,'topic':topic,'sent':ok})
                        await run_background_db(persist_delivery,{'status':'running','sent':sent,'failed':processed-sent,'processed':processed,'total':len(result['recipients']),'destinations':destinations},operation_label='android.broadcast.progress')
            payload=broadcast_delivery_result(sent,processed,len(result['recipients']),destinations)
            await run_background_db(persist_delivery,payload,operation_label='android.broadcast.result')
            return payload
        except (Exception, asyncio.CancelledError) as exc:
            log.warning('Native broadcast delivery incomplete: %s',type(exc).__name__)
            try:
                await run_background_db(persist_delivery,{'ok':False,'status':'incomplete','sent':sent,'failed':processed-sent,'processed':processed,'total':len(result['recipients']),'destinations':destinations},operation_label='android.broadcast.incomplete')
            except Exception: log.exception('Could not persist broadcast outcome')
            if isinstance(exc,asyncio.CancelledError): raise
            return {'status':'incomplete'}
    async def broadcast_upload(req):
        from aiogram import Bot
        from aiogram.types import BufferedInputFile
        from config import config
        def reply(data,status=200): return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})
        if not enabled(): return reply({'error':'unavailable'},503)
        auth=req.headers.get('Authorization','')
        token=auth[7:] if auth.startswith('Bearer ') else ''
        try: actor=await run_background_db(service.call,token,'broadcast_upload_authorize',{},operation_label='android.broadcast.upload_auth')
        except ChatError as exc: return reply({'error':exc.code},exc.status)
        if req.content_length is None or not 0<req.content_length<=8*1024*1024:
            return reply({'error':'invalid_size'},400)
        kind=req.query.get('kind')
        if kind not in ('photo','video','document'): return reply({'error':'invalid_kind'},400)
        try:
            content=await req.read()
            if not content: return reply({'error':'empty_file'},400)
            name=req.query.get('name','attachment').replace('/','_').replace(chr(92),'_')[:120]
            async with Bot(token=config.BOT_TOKEN).context() as bot:
                file=BufferedInputFile(content,filename=name)
                if kind=='photo':
                    msg=await bot.send_photo(actor['uid'],file,caption='Предпросмотр вложения рассылки')
                    file_id=msg.photo[-1].file_id
                elif kind=='video':
                    msg=await bot.send_video(actor['uid'],file,caption='Предпросмотр вложения рассылки')
                    file_id=msg.video.file_id
                else:
                    msg=await bot.send_document(actor['uid'],file,caption='Предпросмотр вложения рассылки')
                    file_id=msg.document.file_id
            import uuid
            attachment=uuid.uuid4().hex
            def store_attachment():
                with Database() as db:
                    db.set_setting(f"android_broadcast_attachment_{actor['uid']}_{attachment}",json.dumps({'kind':kind,'file_id':file_id}))
            await run_background_db(store_attachment,operation_label='android.broadcast.upload_store')
            return reply({'kind':kind,'attachment':attachment})
        except Exception:
            log.exception('Broadcast attachment upload failed')
            return reply({'error':'upload_failed'},502)
    async def endpoint(req):
        def reply(data,status=200): return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})
        if not enabled(): return reply({'error':'unavailable'},503)
        action=req.match_info['action']
        if action not in ('game_profiles','game_profile_create','game_profile_switch','staff_inbox','overlay_schedule','invite_status','invite_game','invite_by_id','broadcast_preview','broadcast_send','broadcast_status','broadcast_saved_media','wallet','roster','public_roster','round_details','eligibility','audit','remove','move','guest_offer','guest_e','guest_pass','block','unblock','settings','find_participant','manual_add','threshold','guest_config','test_to_real','cancel_round','finish_round','random_draw','open_preview','open_round','wizard_preview','wizard_save','users','staff_list','staff_role','staff_contact_get','staff_contact_set','telegram_bindings','telegram_binding_preview','telegram_binding_save','activity_summary','activity_checkins','activity_gate_set','shortlist','shortlist_history','shortlist_mark','live_settings','live_announcement','live_payment','live_republish','collector_get','collector_set','points_list','scm_stats','event_roster','event_applications','event_review','event_finish'): return reply({'error':'unknown_action'},404)
        if req.content_length is None or req.content_length>8192: return reply({'error':'invalid_request'},400)
        auth=req.headers.get('Authorization',''); token=auth[7:] if auth.startswith('Bearer ') else ''
        try: data=await req.json()
        except (ValueError,UnicodeError): return reply({'error':'invalid_request'},400)
        try: result=await run_background_db(service.call,token,'telegram_binding_preview' if action=='telegram_binding_save' else action,data,operation_label=f"android.collections.{action}")
        except ChatError as exc: return reply({'error':exc.code},exc.status)
        if action == 'broadcast_send':
            task=asyncio.create_task(deliver_broadcast(result))
            invite_tasks.add(task)
            task.add_done_callback(invite_tasks.discard)
            return reply({'ok':True,'status':'claimed'},202)
        if action == 'invite_by_id':
            from aiogram import Bot
            from config import config
            from datetime import datetime, timedelta, timezone
            try:
                async with Bot(token=config.BOT_TOKEN).context() as bot:
                    link=await bot.create_chat_invite_link(result['chat'],member_limit=1,expire_date=datetime.now(timezone.utc)+timedelta(hours=1))
                    try:
                        await bot.send_message(result['uid'],"Вас пригласили в группу SCM Party!\n"+link.invite_link,parse_mode=None)
                    except Exception:
                        return reply({'ok':True,'delivered':False,'link':link.invite_link,'expires_in':3600})
                return reply({'ok':True,'delivered':True})
            except Exception:
                log.exception('Native invite link creation failed')
                return reply({'error':'invite_failed'},502)
        if action in ('telegram_binding_preview','telegram_binding_save'):
            from aiogram import Bot
            from config import config
            try:
                async with Bot(token=config.BOT_TOKEN).context() as bot:
                    chat=await bot.get_chat(result['chat'])
                    me=await bot.get_me()
                    member=await bot.get_chat_member(chat.id,me.id)
                    if chat.type!='supergroup' or not chat.is_forum or member.status not in ('administrator','creator'):
                        return reply({'error':'invalid_forum_or_bot_permissions'},409)
                    result['title']=chat.title
                    result['forum_verified']=True
                    result['topic_verified']=False
            except Exception:
                return reply({'error':'telegram_validation_failed'},502)
            if action=='telegram_binding_save':
                try: result=await run_background_db(service.call,token,action,data,operation_label='android.collections.binding_save')
                except ChatError as exc: return reply({'error':exc.code},exc.status)
            return reply(result)
        if action == 'activity_gate_set':
            from handlers import apply_checkin_gate_state, is_checkin_gate_enabled
            from aiogram import Bot
            from config import config
            try:
                async with Bot(token=config.BOT_TOKEN).context() as bot:
                    await apply_checkin_gate_state(bot,result['enabled'])
            except Exception:
                log.exception('Activity gate transition incomplete')
                return reply({'error':'gate_transition_failed_check_status'},502)
            return reply({'ok':True,'gate_enabled':is_checkin_gate_enabled()})
        if action == 'invite_game':
            task=asyncio.create_task(deliver_invite(dict(result)))
            invite_tasks.add(task);task.add_done_callback(invite_tasks.discard)
            return reply(result)
        if action == 'event_review':
            task=asyncio.create_task(deliver_event_review(dict(result)))
            invite_tasks.add(task);task.add_done_callback(invite_tasks.discard)
            result.pop('user_id',None)
            result['delivery']={'pending':True}
            return reply(result)
        if action == 'event_finish':
            task=asyncio.create_task(deliver_event_finish(dict(result)))
            invite_tasks.add(task);task.add_done_callback(invite_tasks.discard)
            result.pop('_chat_id',None);result.pop('_eligible_names',None)
            result['delivery']={'pending':True}
            return reply(result)
        if action == 'open_round':
            from party_android_launch import publish
            try: result=await publish(result)
            except ChatError as exc: return reply({'error':exc.code},exc.status)
            except Exception:
                log.exception('Native collection launch failed; verify Telegram and collection status')
                return reply({'error':'launch_failed_check_status'},502)
            return reply(result)
        if action in ('block','unblock'):
            from account_sanction import sync_clicker
            try:
                await run_background_db(sync_clicker,result['uid'],result['blocked'])
                result['clicker_sync']=True
            except Exception:
                log.exception('Native block clicker sync failed; durable reconciliation remains pending')
                result['clicker_sync']=False
        if action in ('remove','move','guest_e','guest_pass','block','unblock','manual_add','threshold','guest_config','cancel_round','finish_round','random_draw','live_announcement','live_republish'):
            try: result['delivery']=await notify(result,action)
            except Exception:
                log.exception('Native collection Telegram effects failed after commit')
                result['delivery']={'user_notified':False,'board_refresh':False}
        return reply(result)
    app.router.add_post('/api/party/android/broadcast/upload',broadcast_upload)
    app.router.add_post('/api/party/android/collections/{action}',endpoint)
