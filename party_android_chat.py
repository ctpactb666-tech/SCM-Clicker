"""Native text chat. No Telegram chat bridge or financial side effects."""
import time
import uuid
import hashlib
import json
import re
import base64
import binascii
from sqlalchemy import (MetaData, Table, Column, String, Text, BigInteger, Integer,
                        Float, Boolean, LargeBinary, ForeignKey, Index, select, insert, update,
                        delete, func, and_, or_, text)
from sqlalchemy.orm import Session
from party_android_profiles import install as install_profiles, upsert, normalize_avatar, PRESENCE_TTL


import party_android_direct as direct


def install(md):
    direct.install(md)
    rooms = Table('party_chat_rooms', md,
        Column('id', String(64), primary_key=True), Column('title', String(100), nullable=False),
        Column('kind', String(12), nullable=False), Column('owner', BigInteger),
        Column('archived', Boolean, nullable=False, default=False), Column('pinned', Integer))
    members = Table('party_chat_members', md,
        Column('room', String(64), ForeignKey(rooms.c.id), primary_key=True),
        Column('uid', BigInteger, primary_key=True))
    messages = Table('party_chat_messages', md,
        Column('id', Integer, primary_key=True, autoincrement=True),
        Column('room', String(64), ForeignKey(rooms.c.id), nullable=False),
        Column('uid', BigInteger, nullable=False), Column('body', Text, nullable=False),
        Column('nickname', String(100), nullable=False), Column('role', String(12), nullable=False),
        Column('created', Float, nullable=False), Column('edited', Float),
        Column('reply_to', Integer), Column('deleted', Boolean, nullable=False, default=False))
    Index('ix_party_chat_message_page', messages.c.room, messages.c.id)
    Index('ix_party_chat_message_rate', messages.c.uid, messages.c.created)
    reactions = Table('party_chat_reactions', md,
        Column('message', Integer, ForeignKey(messages.c.id), primary_key=True),
        Column('uid', BigInteger, primary_key=True), Column('emoji', String(16), primary_key=True))
    mutes = Table('party_chat_mutes', md,
        Column('room', String(64), ForeignKey(rooms.c.id), primary_key=True),
        Column('uid', BigInteger, primary_key=True), Column('until', Float, nullable=False))
    audit = Table('party_chat_audit', md,
        Column('id', Integer, primary_key=True, autoincrement=True),
        Column('room', String(64), nullable=False, index=True), Column('actor', BigInteger, nullable=False),
        Column('action', String(32), nullable=False), Column('target', BigInteger),
        Column('created', Float, nullable=False))
    install_chat_sync(md)
    # Separate table preserves compatibility with existing profile schemas.
    GENDER = Table('party_android_profile_gender', md,
        Column('uid', BigInteger, primary_key=True),
        Column('gender', String(6), nullable=False))
    VOICE = Table('party_chat_voice', md,
        Column('message', Integer, ForeignKey(messages.c.id, ondelete='CASCADE'), primary_key=True),
        Column('audio', LargeBinary, nullable=False),
        Column('duration_ms', Integer, nullable=False))
    return rooms, members, messages, reactions, mutes, audit


def install_chat_sync(md):
    CHAT_COUNTER = Table('party_chat_counters', md,
        Column('key', String(64), primary_key=True), Column('value', BigInteger, nullable=False))
    SEND_KEY = Table('party_chat_send_keys', md,
        Column('uid', BigInteger, primary_key=True), Column('key', String(32), primary_key=True),
        Column('fingerprint', String(64), nullable=False), Column('message_id', Integer, nullable=False),
        Column('expires', Float, nullable=False, index=True))
    CHAT_CHANGE = Table('party_chat_scm_changes', md,
        Column('revision', BigInteger, primary_key=True, autoincrement=False),
        Column('message_id', Integer), Column('created', Float, nullable=False))
    return CHAT_COUNTER, SEND_KEY, CHAT_CHANGE


ROOM, MEMBER, MSG, REACT, MUTE, AUDIT = install(MetaData())
CHAT_COUNTER=ROOM.metadata.tables['party_chat_counters']
SEND_KEY=ROOM.metadata.tables['party_chat_send_keys']
CHAT_CHANGE=ROOM.metadata.tables['party_chat_scm_changes']
PROFILE, DETAILS, READ = install_profiles(ROOM.metadata)
GENDER=ROOM.metadata.tables['party_android_profile_gender']
VOICE=ROOM.metadata.tables['party_chat_voice']
VOICE_MAX_BYTES = 720_000
VOICE_STORAGE_LIMIT = 300 * 1024 * 1024
SCM_CHAT_LIMIT = 100_000
DELETE_WINDOW = 2 * 86400
EDIT_WINDOW = 5 * 60
from party_android_notifications import install as install_notifications
PREF, NOTICE_SEEN = install_notifications(ROOM.metadata)
from party_android_delivery import install as install_delivery
DEVICE, RELEASE = install_delivery(ROOM.metadata)
from party_android_push import install as install_push
PUSH_LOG = install_push(ROOM.metadata)
from party_android_about import install as install_about
install_about(ROOM.metadata)
from party_android_ton import install as install_ton
install_ton(ROOM.metadata)
EMOJI = {'👍', '❤️', '😂', '🔥', '👑', '👎'}


class ChatError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


def number(v, minimum=1, maximum=2**63-1):
    if type(v) is not int or not minimum <= v <= maximum:
        raise ChatError('invalid_number')
    return v


def string(v, limit):
    if not isinstance(v, str) or not 0 < len(v.strip()) <= limit or '\x00' in v:
        raise ChatError('invalid_text')
    return v.strip()


def current_actor(conn, token):
    from party_android_store import digest
    from party_android_auth import TOKEN
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ChatError('unauthorized', 401)
    return actor_by_hash(conn, digest(token))


def actor_by_hash(conn, token_hash):
    from party_android_store import SESSIONS
    from party_android_recovery_barrier import BARRIERS
    from models import Settings, Participant, NicknameRegistry, BotUserBlock
    from account_access import complete_identity
    from config import config
    row = conn.execute(select(SESSIONS).where(SESSIONS.c.token_hash == token_hash,
                                              SESSIONS.c.expires > time.time())).mappings().first()
    if not row:
        raise ChatError('unauthorized', 401)
    uid = row['user_id']
    # One indexed statement for registration, bans, generation and roles.
    # No positive permission cache: each request still checks live sanctions.
    def setting(key):
        return select(Settings.value).where(Settings.key == key).scalar_subquery()
    def participant(column):
        return select(column).where(Participant.user_id == uid).scalar_subquery()
    def registry(column):
        return select(column).where(NicknameRegistry.user_id == uid).scalar_subquery()
    snap = conn.execute(select(
        select(BARRIERS.c.user_id).where(BARRIERS.c.user_id == uid).exists().label('migration_frozen'),
        select(BotUserBlock.id).where(BotUserBlock.user_id == uid).exists().label('blocked'),
        select(Settings.id).where(Settings.key == f'manual_sanction_pending:{uid}').exists().label('pending'),
        setting(f'party_android_generation:{uid}').label('generation'),
        setting('dynamic_admin_ids').label('admins'),
        registry(NicknameRegistry.game_nickname).label('reg_nick'),
        registry(NicknameRegistry.game_tag).label('reg_tag'),
        participant(Participant.game_nickname).label('part_nick'),
        participant(Participant.game_tag).label('part_tag'),
        participant(Participant.external_member).label('external'),
    )).mappings().one()
    registered = uid > 0 and complete_identity(snap['reg_nick'], snap['reg_tag'])
    fallback = complete_identity(snap['part_nick'], snap['part_tag'])
    if (uid <= 0 or snap['migration_frozen'] or snap['blocked'] or snap['pending'] or
            (snap['generation'] or '') != row['generation'] or
            not (registered or fallback) or (snap['external'] is True and not registered)):
        raise ChatError('access_denied', 403)
    nickname = snap['reg_nick'] if registered else snap['part_nick']
    dynamic = snap['admins'] or ''
    role = 'superadmin' if uid in config.ADMIN_IDS else 'admin' if uid in {int(x) for x in dynamic.split(',') if x.strip().isdigit() and int(x)>0} else 'user'
    return uid, role, nickname[:100]


class Chat:
    def __init__(self, engine, actor=current_actor, clock=time.time):
        self.engine, self.actor, self.clock = engine, actor, clock

    def call(self, token, action, data=None):
        result=self._call(token,action,data)
        return result

    def _call(self, token, action, data=None):
        data = {} if data is None else data
        if not isinstance(data, dict):
            raise ChatError('invalid_request')
        with self.engine.begin() as conn:
            # Sync is strictly read-only: do not queue it behind other readers.
            # All mutations retain the existing exclusive transaction lock.
            read_only = action in ('direct_keys','direct_pull','direct_status','direct_blocks') or action in ('sync','chat_live_revision','chat_delta',
                                   'notifications','notification_settings','realtime_state',
                                   'release_latest','update_gate','profile','messages','about_get','voice_get','voice_status')
            if conn.dialect.name == 'sqlite':
                conn.exec_driver_sql('BEGIN' if read_only else 'BEGIN IMMEDIATE')
            elif conn.dialect.name == 'postgresql':
                conn.execute(text('SELECT pg_advisory_xact_lock_shared(1935894637, 35)' if read_only else 'SELECT pg_advisory_xact_lock(1935894637, 35)'))
            else:
                raise RuntimeError('unsupported database')
            uid, role, nickname = self.actor(conn, token)
            staff = role in ('admin', 'superadmin')
            root = role == 'superadmin'
            now = self.clock()
            if action in direct.ACTIONS:
                return direct.handle(conn,ROOM.metadata,uid,token,now,action,data)
            if not read_only and not conn.scalar(select(ROOM.c.id).where(ROOM.c.id == 'scm')):
                conn.execute(insert(ROOM).values(id='scm', title='SCM CHAT', kind='public', archived=False))
            def profile_meta(p):
                last = p['last_seen'] if p else None
                return {'avatar_version':p['avatar_version'] if p else None,
                        'online':last is not None and 0 <= now-last <= PRESENCE_TTL}
            def live_roles():
                if self.actor != current_actor: return None
                from config import config
                from models import Settings
                with Session(bind=conn) as session:
                    dynamic=session.query(Settings.value).filter_by(key='dynamic_admin_ids').scalar() or ''
                admins={int(x) for x in dynamic.split(',') if x.strip().isdigit() and int(x)>0}
                roots=set(config.ADMIN_IDS)
                return lambda target: 'superadmin' if target in roots else 'admin' if target in admins else 'user'
            def get_profile(target):
                return conn.execute(select(PROFILE).where(PROFILE.c.uid==target)).mappings().first()
            def get_details(room):
                return conn.execute(select(DETAILS).where(DETAILS.c.room==room)).mappings().first()
            def revision(room):
                return conn.scalar(select(DETAILS.c.revision).where(DETAILS.c.room==room)) or 0
            def bump(room,mid=None):
                # Increment and return the revision atomically, under the existing chat lock.
                if conn.dialect.name == 'postgresql':
                    from sqlalchemy.dialects.postgresql import insert as native_insert
                else:
                    from sqlalchemy.dialects.sqlite import insert as native_insert
                stmt=native_insert(DETAILS).values(room=room,revision=1)
                rev=conn.scalar(stmt.on_conflict_do_update(index_elements=[DETAILS.c.room],set_={'revision':DETAILS.c.revision+1}).returning(DETAILS.c.revision))
                if room=='scm':
                    conn.execute(insert(CHAT_CHANGE).values(revision=rev,message_id=mid,created=now))
                    # Bounded change journal, with snapshot recovery if a cursor is too old.
                    if rev > 200_000:
                        conn.execute(delete(CHAT_CHANGE).where(CHAT_CHANGE.c.revision<=rev-200_000))
            def change_avatar(table,key,row):
                if row and row['avatar_updated'] is not None and now-row['avatar_updated']<5:
                    raise ChatError('rate_limited',429)
                value=data.get('avatar')
                try:
                    avatar, version=(None,None) if value is None else normalize_avatar(value)
                except ValueError: raise ChatError('invalid_avatar')
                upsert(conn,table,key,{'avatar':avatar,'avatar_version':version,'avatar_updated':now})
                return {'avatar_version':version}
            if action == 'release_latest':
                number(data.get('version_code', 0), 0, 2147483647)
                return {'release':None,'update_available':False}
            if action in ('update_gate','update_publish'):
                from models import Settings
                with Session(bind=conn) as session:
                    row=session.query(Settings).filter_by(key='android_public_version').first()
                    published=int(row.value) if row and str(row.value).isdigit() else 0
                    if action=='update_publish':
                        if not root: raise ChatError('forbidden',403)
                        code=number(data.get('version_code'),1,2147483647)
                        if code<published: raise ChatError('invalid_version')
                        if code==published: return {'published':published,'tester':root}
                        if row: row.value=str(code)
                        else: session.add(Settings(key='android_public_version',value=str(code)))
                        session.flush()
                        published=code
                    return {'published':published,'tester':root}
            if action.startswith('release_'):
                raise ChatError('unknown_action',404)
            if action in ('device_register','device_unregister'):
                from party_android_delivery import handle
                # Production actor always uses a real persistent session.
                return handle(conn,uid,role,token,now,action,data)
            if action in ('about_get','about_save','donation_submit','donation_review','donation_invoice','donation_comment','stars_invoice'):
                from party_android_about import handle
                return handle(conn,uid,role,nickname,now,action,data,production=self.actor==current_actor)
            if action == 'realtime_state':
                from party_android_delivery import realtime_state
                from party_android_notifications import live_events
                return realtime_state(conn,uid,staff,now,live_events if self.actor==current_actor else None)
            if action in ('notification_settings','notification_settings_set','notifications','notification_ack'):
                from party_android_notifications import handle, live_events
                return handle(conn,uid,staff,now,action,data,live=live_events if self.actor==current_actor else None)
            if action == 'chat_live_revision':
                return {'revision':revision('scm')}
            if action == 'heartbeat':
                upsert(conn,PROFILE,{'uid':uid},{'last_seen':now})
                return {'online':True,'ttl':PRESENCE_TTL}
            if action == 'gender_set':
                gender=data.get('gender')
                if gender not in ('male','female'):
                    raise ChatError('invalid_gender')
                upsert(conn,GENDER,{'uid':uid},{'gender':gender})
                return {'gender':gender}
            if action == 'profile':
                # Profile metadata never needs the stored avatar bytes.
                meta=conn.execute(select(PROFILE.c.last_seen,PROFILE.c.avatar_version).where(PROFILE.c.uid==uid)).mappings().first()
                return {'uid':uid,'nickname':nickname,'role':role,**profile_meta(meta),
                        'gender':conn.scalar(select(GENDER.c.gender).where(GENDER.c.uid==uid))}
            if action == 'avatar_set':
                if 'avatar' not in data: raise ChatError('invalid_request')
                return change_avatar(PROFILE,{'uid':uid},get_profile(uid))
            if action == 'avatar_get' and 'room' not in data:
                if data.get('uid',uid)!=uid: raise ChatError('not_found',404)
                p=get_profile(uid)
                return {'avatar':p['avatar'] if p else None,'avatar_version':p['avatar_version'] if p else None,'mime':'image/jpeg'}
            def log(room, verb, target=None):
                conn.execute(insert(AUDIT).values(room=room, actor=uid, action=verb, target=target, created=now))
            def allowed(r):
                return r['kind'] == 'public' or (r['kind'] == 'support' and (staff or r['owner'] == uid)) or (
                    r['kind'] in ('private', 'closed') and bool(conn.scalar(select(MEMBER.c.uid).where(MEMBER.c.room == r['id'], MEMBER.c.uid == uid))))
            if action == 'rooms':
                # Filter before serialising: no private-room titles or support metadata leak.
                visible = or_(ROOM.c.kind == 'public',
                              and_(ROOM.c.kind == 'support', True if staff else ROOM.c.owner == uid),
                              ROOM.c.id.in_(select(MEMBER.c.room).where(MEMBER.c.uid == uid)))
                # Limit visible rooms before counting unread messages. Fetch metadata
                # and counts in the same statement, never load room avatar contents.
                selected=select(ROOM).where(ROOM.c.archived.is_(False),visible).order_by(ROOM.c.id).limit(500).subquery()
                unread=(select(func.count()).select_from(MSG.outerjoin(READ,and_(READ.c.room==MSG.c.room,READ.c.uid==uid)))
                    .where(MSG.c.room==selected.c.id,MSG.c.deleted.is_(False),MSG.c.uid!=uid,
                           MSG.c.id>func.coalesce(READ.c.last_read,0)).correlate(selected).scalar_subquery())
                query=select(selected,DETAILS.c.description,DETAILS.c.avatar_version,
                    func.coalesce(DETAILS.c.revision,0).label('revision'),unread.label('unread')).select_from(
                    selected.outerjoin(DETAILS,DETAILS.c.room==selected.c.id)).order_by(selected.c.id)
                rooms=[dict(r) for r in conn.execute(query).mappings()]
                for r in rooms:
                    if r['description'] is None:
                        r['description']=''
                return {'rooms':rooms,'can_create':root,'can_moderate':staff}
            if action == 'support':
                rid = f'support-{uid}'
                if not conn.scalar(select(ROOM.c.id).where(ROOM.c.id == rid)):
                    conn.execute(insert(ROOM).values(id=rid, title='Поддержка', kind='support', owner=uid, archived=False))
                return {'room':rid}
            if action == 'create':
                if not root:
                    raise ChatError('forbidden',403)
                kind = data.get('kind')
                if kind not in ('public','closed','private'):
                    raise ChatError('invalid_kind')
                title = string(data.get('title'),100)
                ids = data.get('members', [])
                if not isinstance(ids,list) or len(ids)>200:
                    raise ChatError('invalid_members')
                ids = {number(i) for i in ids} | {uid}
                rid = uuid.uuid4().hex
                conn.execute(insert(ROOM).values(id=rid,title=title,kind=kind,owner=uid,archived=False))
                conn.execute(insert(MEMBER), [{'room':rid,'uid':i} for i in ids])
                log(rid,'create')
                return {'room':rid}
            if action == 'archived_rooms':
                if not root: raise ChatError('forbidden',403)
                return {'rooms':[dict(x) for x in conn.execute(select(ROOM.c.id,ROOM.c.title,ROOM.c.kind).where(ROOM.c.archived.is_(True),ROOM.c.id!='scm',ROOM.c.kind!='support').order_by(ROOM.c.id).limit(500)).mappings()]}
            if action == 'delete_room':
                rid=string(data.get('room'),64)
                if not staff or rid=='scm' or rid.startswith('support-'): raise ChatError('forbidden',403)
                if data.get('confirm') is not True: raise ChatError('confirmation_required')
                row=conn.execute(select(ROOM).where(ROOM.c.id==rid)).mappings().first()
                if not row or (not root and (row['archived'] or not allowed(row))): raise ChatError('not_found',404)
                if row['kind']=='support': raise ChatError('forbidden',403)
                ids=select(MSG.c.id).where(MSG.c.room==rid)
                conn.execute(delete(VOICE).where(VOICE.c.message.in_(ids)))
                conn.execute(delete(REACT).where(REACT.c.message.in_(ids)))
                for table in (READ,DETAILS,MUTE,MEMBER,MSG):
                    conn.execute(delete(table).where(table.c.room==rid))
                log(rid,'delete_room')
                conn.execute(delete(ROOM).where(ROOM.c.id==rid))
                return {'ok':True,'room':rid}
            rid = string(data.get('room'),64)
            r = conn.execute(select(ROOM).where(ROOM.c.id == rid, ROOM.c.archived.is_(False))).mappings().first()
            # The built-in public room is logically empty before its first write.
            # Preserve first-sync behaviour without upgrading a read transaction.
            if read_only and rid == 'scm' and not r and not conn.scalar(select(ROOM.c.id).where(ROOM.c.id == rid)):
                known = number(data.get('revision',0),0)
                if action=='chat_delta': return {'reset':True,'revision':0,'epoch':0}
                if action=='messages':
                    # Validate the request even when the public room is still empty.
                    number(data.get('limit',50),1,100)
                    before=data.get('before'); after=data.get('after'); search=data.get('search')
                    if before is not None: number(before)
                    if after is not None:
                        if before is not None or search is not None: raise ChatError('invalid_request')
                        number(after,0)
                    if search is not None: string(search,100)
                    return {'messages':[],'pinned':None,'next_before':None,'more_after':False,'revision':0,'epoch':0,'server_time':now}
                return {'revision':0,'changed':known!=0,'unread':0,'pinned':None}
            management = action in ('members','rename','archive','room_details','room_avatar_set')
            if not r or (not allowed(r) and not (root and management and r['kind'] != 'support')):
                raise ChatError('not_found',404)
            if management:
                if not root or rid == 'scm' or r['kind'] == 'support':
                    raise ChatError('forbidden',403)
                if action == 'room_details':
                    desc=data.get('description')
                    if not isinstance(desc,str) or len(desc)>500 or '\x00' in desc: raise ChatError('invalid_text')
                    upsert(conn,DETAILS,{'room':rid},{'description':desc.strip()})
                    log(rid,'room_details')
                elif action == 'room_avatar_set':
                    if 'avatar' not in data: raise ChatError('invalid_request')
                    change_avatar(DETAILS,{'room':rid},get_details(rid))
                    log(rid,'room_avatar')
                elif action == 'members':
                    target = number(data.get('uid'))
                    add = data.get('add')
                    if type(add) is not bool: raise ChatError('invalid_request')
                    cond = and_(MEMBER.c.room == rid, MEMBER.c.uid == target)
                    if add and not conn.scalar(select(MEMBER.c.uid).where(cond)):
                        conn.execute(insert(MEMBER).values(room=rid,uid=target))
                    elif not add:
                        conn.execute(delete(MEMBER).where(cond))
                    log(rid,'add_member' if add else 'remove_member',target)
                elif action == 'rename':
                    conn.execute(update(ROOM).where(ROOM.c.id == rid).values(title=string(data.get('title'),100)))
                    log(rid,'rename')
                else:
                    conn.execute(update(ROOM).where(ROOM.c.id == rid).values(archived=True))
                    log(rid,'archive')
                bump(rid)
                return {'ok':True}
            if action == 'room_avatar_get':
                d=get_details(rid)
                return {'avatar':d['avatar'] if d else None,'avatar_version':d['avatar_version'] if d else None,'mime':'image/jpeg'}
            if action in ('avatar_get','avatar_remove','user_profile'):
                target=number(data.get('uid',uid))
                known=target==uid or target==r['owner'] or conn.scalar(select(MEMBER.c.uid).where(MEMBER.c.room==rid,MEMBER.c.uid==target)) or conn.scalar(select(MSG.c.id).where(MSG.c.room==rid,MSG.c.uid==target,MSG.c.deleted.is_(False)).limit(1))
                if not known: raise ChatError('not_found',404)
                p=get_profile(target)
                if action=='avatar_remove':
                    if not staff: raise ChatError('forbidden',403)
                    if self.actor==current_actor:
                        from config import config
                        from models import Settings
                        with Session(bind=conn) as session:
                            dynamic=session.query(Settings.value).filter_by(key='dynamic_admin_ids').scalar() or ''
                        if target in config.ADMIN_IDS or (not root and target in {int(x) for x in dynamic.split(',') if x.strip().isdigit()}): raise ChatError('forbidden',403)
                    upsert(conn,PROFILE,{'uid':target},{'avatar':None,'avatar_version':None,'avatar_updated':now})
                    log(rid,'avatar_remove',target); bump(rid)
                    return {'ok':True}
                if action=='user_profile':
                    previous=conn.execute(select(MSG.c.nickname,MSG.c.role).where(MSG.c.room==rid,MSG.c.uid==target,MSG.c.deleted.is_(False)).order_by(MSG.c.id.desc()).limit(1)).first()
                    name=nickname if target==uid else previous[0] if previous else None
                    target_role=role if target==uid else previous[1] if previous else 'user'
                    if self.actor==current_actor:
                        from account_access import registered_identity
                        with Session(bind=conn) as session:
                            identity=registered_identity(session,target)
                        if identity: name=identity[0][:100]
                        target_role=live_roles()(target)
                    return {'uid':target,'nickname':name,'role':target_role,**profile_meta(p),
                            'gender':conn.scalar(select(GENDER.c.gender).where(GENDER.c.uid==target))}
                return {'avatar':p['avatar'] if p else None,'avatar_version':p['avatar_version'] if p else None,'mime':'image/jpeg'}
            if action == 'mark_read':
                mid=number(data.get('id'))
                # Validate the message and read the cursor in one round trip.
                cursor=select(READ.c.last_read).where(READ.c.room==rid,READ.c.uid==uid).scalar_subquery()
                found=conn.execute(select(MSG.c.id,func.coalesce(cursor,0).label('last_read')).where(MSG.c.room==rid,MSG.c.id==mid)).mappings().first()
                if found is None: raise ChatError('not_found',404)
                last=found['last_read']
                if mid>last: upsert(conn,READ,{'room':rid,'uid':uid},{'last_read':mid})
                return {'last_read':max(mid,last)}
            if action == 'sync':
                known=number(data.get('revision',0),0)
                # Fetch revision and unread count in one database round trip.
                rev_query=select(DETAILS.c.revision).where(DETAILS.c.room==rid).scalar_subquery()
                last_query=select(READ.c.last_read).where(READ.c.room==rid,READ.c.uid==uid).scalar_subquery()
                unread_query=select(func.count()).select_from(MSG).where(MSG.c.room==rid,MSG.c.id>func.coalesce(last_query,0),MSG.c.uid!=uid,MSG.c.deleted.is_(False)).scalar_subquery()
                rev,unread=conn.execute(select(func.coalesce(rev_query,0),unread_query)).one()
                return {'revision':rev,'changed':rev!=known,'unread':unread,'pinned':r['pinned']}
            def counter(key, fallback):
                value=conn.scalar(select(CHAT_COUNTER.c.value).where(CHAT_COUNTER.c.key==key))
                return int(value) if value is not None else int(fallback() or 0)
            def set_counter(key,value):
                upsert(conn,CHAT_COUNTER,{'key':key},{'value':value})
            def clear_public():
                high=counter('message_id',lambda:conn.scalar(select(func.max(MSG.c.id))))
                set_counter('message_id',max(high,conn.scalar(select(func.max(MSG.c.id))) or 0))
                ids=select(MSG.c.id).where(MSG.c.room=='scm')
                conn.execute(delete(VOICE).where(VOICE.c.message.in_(ids)))
                conn.execute(delete(REACT).where(REACT.c.message.in_(ids)))
                count=conn.execute(delete(MSG).where(MSG.c.room=='scm')).rowcount
                conn.execute(delete(READ).where(READ.c.room=='scm'))
                conn.execute(delete(CHAT_CHANGE))
                conn.execute(update(ROOM).where(ROOM.c.id=='scm').values(pinned=None))
                set_counter('scm_count',0)
                set_counter('scm_epoch',counter('scm_epoch',lambda:0)+1)
                return count
            def message(mid):
                row = conn.execute(select(MSG).where(MSG.c.id == number(mid), MSG.c.room == rid, MSG.c.deleted.is_(False))).mappings().first()
                if not row: raise ChatError('not_found',404)
                return row
            def can_write():
                if conn.scalar(select(MUTE.c.uid).where(MUTE.c.room == rid,MUTE.c.uid == uid,MUTE.c.until > now)):
                    raise ChatError('muted',403)
            def enrich(rows):
                counts = {}
                if rows:
                    for mid, emoji, count in conn.execute(select(REACT.c.message,REACT.c.emoji,func.count()).where(REACT.c.message.in_([m['id'] for m in rows])).group_by(REACT.c.message,REACT.c.emoji)):
                        counts.setdefault(mid,{})[emoji] = count
                profiles={p['uid']:p for p in conn.execute(select(PROFILE.c.uid,PROFILE.c.avatar_version,PROFILE.c.last_seen).where(PROFILE.c.uid.in_({m['uid'] for m in rows}))).mappings()} if rows else {}
                genders=dict(conn.execute(select(GENDER.c.uid,GENDER.c.gender).where(GENDER.c.uid.in_({m['uid'] for m in rows}))).all()) if rows else {}
                voices=dict(conn.execute(select(VOICE.c.message,VOICE.c.duration_ms).where(VOICE.c.message.in_([m['id'] for m in rows]))).all()) if rows else {}
                roles=live_roles() if rows else None
                for m in rows:
                    m['current_role']=roles(m['uid']) if roles else m['role']
                    m['reactions'] = counts.get(m['id'],{})
                    m.update(profile_meta(profiles.get(m['uid'])))
                    m['gender']=genders.get(m['uid'])
                    if m['id'] in voices:
                        m['voice_duration_ms']=voices[m['id']]
                        m['kind']='voice'
                return rows
            if action == 'chat_delta':
                if rid!='scm': raise ChatError('invalid_request')
                known=number(data.get('revision',0),0)
                # Both cursor values belong to the same locked chat snapshot.
                # A quiet polling cycle needs only one SQL round trip for them.
                epoch_query=select(CHAT_COUNTER.c.value).where(CHAT_COUNTER.c.key=='scm_epoch').scalar_subquery()
                revision_query=select(DETAILS.c.revision).where(DETAILS.c.room==rid).scalar_subquery()
                cursor=conn.execute(select(func.coalesce(epoch_query,0).label('epoch'),
                    func.coalesce(revision_query,0).label('revision'))).mappings().one()
                epoch,rev=int(cursor['epoch']),int(cursor['revision'])
                result={'revision':rev,'epoch':epoch,'pinned':r['pinned'],'server_time':now}
                if number(data.get('epoch',0),0)!=epoch or known>rev:
                    return dict(result,reset=True)
                if known==rev: return dict(result,messages=[],deleted=[],more=False)
                changes=list(conn.execute(select(CHAT_CHANGE.c.revision,CHAT_CHANGE.c.message_id).where(
                    CHAT_CHANGE.c.revision>known).order_by(CHAT_CHANGE.c.revision).limit(100)))
                if not changes or changes[0].revision!=known+1:
                    return dict(result,reset=True)
                ids={c.message_id for c in changes if c.message_id is not None}
                rows=[dict(m) for m in conn.execute(select(MSG).where(MSG.c.room==rid,MSG.c.id.in_(ids),MSG.c.deleted.is_(False)).order_by(MSG.c.id)).mappings()] if ids else []
                return dict(result,revision=changes[-1].revision,messages=enrich(rows),
                    deleted=sorted(ids-{m['id'] for m in rows}),more=changes[-1].revision<rev)
            if action == 'messages':
                limit = number(data.get('limit',50),1,100)
                before = data.get('before')
                q = select(MSG).where(MSG.c.room == rid,MSG.c.deleted.is_(False))
                if before is not None: q = q.where(MSG.c.id < number(before))
                after=data.get('after')
                if after is not None:
                    if before is not None or data.get('search') is not None: raise ChatError('invalid_request')
                    q=q.where(MSG.c.id>number(after,0))
                search = data.get('search')
                if search is not None: q = q.where(MSG.c.body.contains(string(search,100),autoescape=True))
                rows = [dict(m) for m in conn.execute(q.order_by(MSG.c.id.asc() if after is not None else MSG.c.id.desc()).limit(limit)).mappings()]
                enrich(rows)
                return {'messages':rows if after is not None else list(reversed(rows)), 'pinned':r['pinned'], 'next_before':rows[-1]['id'] if after is None and len(rows)==limit else None,'more_after':after is not None and len(rows)==limit,'revision':revision(rid),'epoch':counter('scm_epoch',lambda:0) if rid=='scm' else 0,'server_time':now}
            if action == 'voice_status':
                ids=data.get('ids')
                if not isinstance(ids,list) or len(ids)>200:
                    raise ChatError('invalid_request')
                ids={number(mid,1) for mid in ids}
                existing=set(conn.scalars(select(VOICE.c.message).join(MSG,VOICE.c.message==MSG.c.id).where(MSG.c.room==rid,MSG.c.deleted.is_(False),VOICE.c.message.in_(ids)))) if ids else set()
                return {'deleted':sorted(ids-existing)}
            if action == 'voice_get':
                m=message(data.get('id'))
                voice=conn.execute(select(VOICE).where(VOICE.c.message==m['id'])).mappings().first()
                if not voice: raise ChatError('not_found',404)
                return {'audio':base64.b64encode(voice['audio']).decode('ascii'),'duration_ms':voice['duration_ms'],'mime':'audio/mp4'}
            if action in ('send','voice_send'):
                can_write()
                audio=None
                duration=None
                if action=='voice_send':
                    duration=number(data.get('duration_ms'),250,180000)
                    encoded=data.get('audio')
                    if not isinstance(encoded,str) or len(encoded)>((VOICE_MAX_BYTES+2)//3)*4:
                        raise ChatError('invalid_voice')
                    try: audio=base64.b64decode(encoded,validate=True)
                    except (ValueError,binascii.Error): raise ChatError('invalid_voice')
                    if not 16<=len(audio)<=VOICE_MAX_BYTES or audio[4:8]!=b'ftyp':
                        raise ChatError('invalid_voice')
                    from party_android_voice import validate_voice
                    try: duration=validate_voice(audio,duration)
                    except ValueError: raise ChatError('invalid_voice')
                    body='Голосовое сообщение'
                else:
                    body = string(data.get('body'),2000)
                key=data.get('client_key')
                if audio is not None and key is None: raise ChatError('invalid_key')
                fingerprint=hashlib.sha256(json.dumps([rid,body,data.get('reply_to')],ensure_ascii=False).encode()).hexdigest()
                if audio is not None:
                    fingerprint=hashlib.sha256((fingerprint+hashlib.sha256(audio).hexdigest()+str(duration)).encode()).hexdigest()
                if key is not None:
                    if not isinstance(key,str) or not re.fullmatch(r'[0-9a-f]{32}',key): raise ChatError('invalid_key')
                    saved=conn.execute(select(SEND_KEY).where(SEND_KEY.c.uid==uid,SEND_KEY.c.key==key)).mappings().first()
                    if saved:
                        if saved['fingerprint']!=fingerprint: raise ChatError('key_conflict',409)
                        return {'id':saved['message_id'],'duplicate':True,'cleared':not bool(conn.scalar(select(MSG.c.id).where(MSG.c.id==saved['message_id'],MSG.c.deleted.is_(False))))}
                if conn.scalar(select(func.count()).select_from(MSG).where(MSG.c.uid==uid,MSG.c.created>now-10)) >= 8:
                    raise ChatError('rate_limited',429)
                reply = data.get('reply_to')
                if reply is not None: message(reply)
                # Read counter state and the actual ID high-water mark together.
                # Retain the legacy fallback when a counter has not been seeded.
                high_query=select(CHAT_COUNTER.c.value).where(CHAT_COUNTER.c.key=='message_id').scalar_subquery()
                actual_high=select(func.max(MSG.c.id)).scalar_subquery()
                fields=[func.coalesce(high_query,0).label('high'),func.coalesce(actual_high,0).label('actual_high')]
                if rid=='scm':
                    count_query=select(CHAT_COUNTER.c.value).where(CHAT_COUNTER.c.key=='scm_count').scalar_subquery()
                    actual_count=select(func.count()).select_from(MSG).where(MSG.c.room=='scm').scalar_subquery()
                    fields.append(func.coalesce(count_query,actual_count).label('scm_count'))
                state=conn.execute(select(*fields)).mappings().one()
                high=max(int(state['high']),int(state['actual_high']))
                if rid=='scm':
                    count=int(state['scm_count'])
                    if count>=SCM_CHAT_LIMIT-1:
                        removed=clear_public()
                        conn.execute(insert(AUDIT).values(room='scm',actor=0,action='auto_clear',target=removed,created=now))
                        count=0
                        reply=None
                    set_counter('scm_count',count+1)
                # The same exclusive lock covers clearing and insertion. Clearing
                # preserves this high-water mark, even if the last message is removed.
                if audio is not None:
                    # All chat writes share the transaction lock; evict globally by message ID.
                    used=conn.scalar(select(func.coalesce(func.sum(func.length(VOICE.c.audio)),0))) or 0
                    while used+len(audio)>VOICE_STORAGE_LIMIT:
                        oldest=conn.execute(select(VOICE.c.message,func.length(VOICE.c.audio).label('size'),MSG.c.room).select_from(VOICE.join(MSG,VOICE.c.message==MSG.c.id)).order_by(VOICE.c.message).limit(1)).mappings().first()
                        if oldest is None:
                            raise ChatError('voice_storage_full',507)
                        expired=oldest['message']
                        room=oldest['room']
                        conn.execute(delete(VOICE).where(VOICE.c.message==expired))
                        conn.execute(delete(REACT).where(REACT.c.message==expired))
                        conn.execute(update(MSG).where(MSG.c.id==expired).values(deleted=True,body=''))
                        conn.execute(update(ROOM).where(ROOM.c.id==room,ROOM.c.pinned==expired).values(pinned=None))
                        bump(room,expired)
                        used-=oldest['size']
                        if reply==expired:
                            reply=None
                mid=high+1
                set_counter('message_id',mid)
                conn.execute(insert(MSG).values(id=mid,room=rid,uid=uid,body=body,nickname=nickname,role=role,created=now,reply_to=reply,deleted=False))
                if audio is not None:
                    conn.execute(insert(VOICE).values(message=mid,audio=audio,duration_ms=duration))
                if key is not None:
                    conn.execute(delete(SEND_KEY).where(SEND_KEY.c.expires<now))
                    conn.execute(insert(SEND_KEY).values(uid=uid,key=key,fingerprint=fingerprint,message_id=mid,expires=now+7*86400))
                bump(rid,mid)
                return {'id':mid}
            if action == 'delete_many':
                ids=data.get('ids')
                if not isinstance(ids,list) or not 1<=len(ids)<=100 or any(type(mid) is not int or mid<=0 for mid in ids) or len(set(ids))!=len(ids):
                    raise ChatError('invalid_request')
                # Resolve and authorize in one query, then use batched writes.
                # This avoids hundreds of database round trips on remote PostgreSQL.
                targets=list(conn.execute(select(MSG.c.id,MSG.c.uid,MSG.c.created,MSG.c.deleted).where(MSG.c.room==rid,MSG.c.id.in_(ids))).mappings())
                for m in targets:
                    if m['uid']!=uid and not staff: raise ChatError('forbidden',403)
                    if not staff and now-m['created']>DELETE_WINDOW: raise ChatError('delete_window_expired',403)
                if not staff and len(targets)!=len(ids): raise ChatError('not_found',404)
                mids=[m['id'] for m in targets if not m['deleted']]
                if not mids: return {'ok':True,'deleted':0}
                conn.execute(update(MSG).where(MSG.c.room==rid,MSG.c.id.in_(mids)).values(deleted=True,body=''))
                conn.execute(delete(VOICE).where(VOICE.c.message.in_(mids)))
                conn.execute(delete(REACT).where(REACT.c.message.in_(mids)))
                if r['pinned'] in mids: conn.execute(update(ROOM).where(ROOM.c.id==rid).values(pinned=None))
                conn.execute(insert(AUDIT),[dict(room=rid,actor=uid,action='delete',target=mid,created=now) for mid in mids])
                rev=revision(rid)
                upsert(conn,DETAILS,{'room':rid},{'revision':rev+len(mids)})
                if rid=='scm':
                    conn.execute(insert(CHAT_CHANGE),[dict(revision=rev+i+1,message_id=mid,created=now) for i,mid in enumerate(mids)])
                    if rev+len(mids) > 200_000:
                        conn.execute(delete(CHAT_CHANGE).where(CHAT_CHANGE.c.revision<=rev+len(mids)-200_000))
                return {'ok':True,'deleted':len(mids)}
            if action in ('edit','delete','reaction','pin'):
                m = message(data.get('id'))
                mid = m['id']
                if action == 'edit':
                    can_write()
                    if conn.scalar(select(VOICE.c.message).where(VOICE.c.message==mid)): raise ChatError('invalid_voice')
                    if m['uid'] != uid: raise ChatError('forbidden',403)
                    if now-m['created']>EDIT_WINDOW: raise ChatError('edit_window_expired',403)
                    conn.execute(update(MSG).where(MSG.c.id==mid).values(body=string(data.get('body'),2000),edited=now))
                elif action == 'delete':
                    if m['uid'] != uid and not staff: raise ChatError('forbidden',403)
                    if not staff and now-m['created']>DELETE_WINDOW: raise ChatError('delete_window_expired',403)
                    conn.execute(update(MSG).where(MSG.c.id==mid).values(deleted=True,body=''))
                    conn.execute(delete(VOICE).where(VOICE.c.message==mid))
                    conn.execute(delete(REACT).where(REACT.c.message==mid))
                    if r['pinned']==mid: conn.execute(update(ROOM).where(ROOM.c.id==rid).values(pinned=None))
                    log(rid,'delete',mid)
                elif action == 'reaction':
                    can_write()
                    emoji = data.get('emoji')
                    add = data.get('add')
                    if not isinstance(emoji,str) or emoji not in EMOJI or type(add) is not bool: raise ChatError('invalid_reaction')
                    cond = and_(REACT.c.message==mid,REACT.c.uid==uid,REACT.c.emoji==emoji)
                    if add and not conn.scalar(select(REACT.c.uid).where(cond)):
                        conn.execute(insert(REACT).values(message=mid,uid=uid,emoji=emoji))
                    elif not add: conn.execute(delete(REACT).where(cond))
                else:
                    if not staff: raise ChatError('forbidden',403)
                    conn.execute(update(ROOM).where(ROOM.c.id==rid).values(pinned=mid if r['pinned']!=mid else None))
                    log(rid,'pin',mid)
                bump(rid,mid)
                return {'ok':True}
            if action in ('clear','mute','audit'):
                if not staff: raise ChatError('forbidden',403)
                if action == 'clear':
                    if data.get('confirm') is not True: raise ChatError('confirmation_required')
                    conn.execute(delete(VOICE).where(VOICE.c.message.in_(select(MSG.c.id).where(MSG.c.room==rid))))
                    conn.execute(delete(REACT).where(REACT.c.message.in_(select(MSG.c.id).where(MSG.c.room==rid))))
                    count = clear_public() if rid=='scm' else conn.execute(update(MSG).where(MSG.c.room==rid,MSG.c.deleted.is_(False)).values(deleted=True,body='')).rowcount
                    conn.execute(update(ROOM).where(ROOM.c.id==rid).values(pinned=None))
                    log(rid,'clear',count)
                    bump(rid)
                    return {'deleted':count}
                if action == 'mute':
                    target = number(data.get('uid'))
                    seconds = number(data.get('seconds'),0,604800)
                    # Admins may not silence other staff; root may silence ordinary staff, not other roots.
                    if self.actor == current_actor:
                        from config import config
                        from models import Settings
                        with Session(bind=conn) as s:
                            dynamic = s.query(Settings.value).filter_by(key='dynamic_admin_ids').scalar() or ''
                        if target in config.ADMIN_IDS or (not root and target in {int(x) for x in dynamic.split(',') if x.strip().isdigit() and int(x)>0}):
                            raise ChatError('forbidden',403)
                    cond = and_(MUTE.c.room==rid,MUTE.c.uid==target)
                    conn.execute(delete(MUTE).where(cond))
                    if seconds: conn.execute(insert(MUTE).values(room=rid,uid=target,until=now+seconds))
                    log(rid,'mute' if seconds else 'unmute',target)
                    bump(rid)
                    return {'ok':True}
                return {'audit':[dict(a) for a in conn.execute(select(AUDIT).where(AUDIT.c.room==rid).order_by(AUDIT.c.id.desc()).limit(100)).mappings()]}
            raise ChatError('unknown_action',404)


def install_routes(app):
    from aiohttp import web
    from db_offload import run_background_db
    from models import engine
    from party_android_auth import enabled
    service = Chat(engine)
    actions = {'rooms','support','create','members','rename','archive','delete_room','archived_rooms','messages','send','voice_send','voice_get','voice_status','edit','delete','delete_many','reaction','pin','clear','mute','audit','heartbeat','profile','gender_set','avatar_set','avatar_get','avatar_remove','user_profile','room_details','room_avatar_set','room_avatar_get','mark_read','sync','chat_delta','notification_settings','notification_settings_set','notifications','notification_ack','device_register','device_unregister','release_latest','update_gate','update_publish','about_get','about_save','donation_submit','donation_review','donation_invoice','donation_comment','stars_invoice'}
    actions.update(direct.ACTIONS)
    direct.install_cleanup(app,engine,ROOM.metadata)
    async def endpoint(request):
        def response(data,status=200):
            return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})
        if not enabled(): return response({'error':'unavailable'},503)
        action = request.match_info['action']
        if action not in actions: return response({'error':'unknown_action'},404)
        max_size = 140000 if action=="direct_put" else 1000000 if action=='voice_send' else 360000 if action in ('avatar_set','room_avatar_set') else 16384
        if request.content_length is None or request.content_length>max_size:
            return response({'error':'invalid_request'},400)
        auth = request.headers.get('Authorization','')
        token = auth[7:] if auth.startswith('Bearer ') else ''
        try:
            data = await request.json()
        except (ValueError, UnicodeError):
            return response({'error':'invalid_request'},400)
        try:
            result=await run_background_db(service.call,token,action,data,operation_label=f"android.chat.{action}")
            if action in ('send','voice_send','edit','delete','delete_many','reaction','pin','clear','mute') and data.get('room')=='scm':
                from party_android_delivery import wake_scm_chat
                wake_scm_chat(app)
            return response(result)
        except ChatError as exc:
            return response({'error':exc.code},exc.status)
    app.router.add_post('/api/party/android/chat/{action}',endpoint)

    from party_android_delivery import install_routes as install_delivery_routes
    install_delivery_routes(app,service)
    from party_android_push import install_worker
    install_worker(app,engine)
    from party_android_ton import install_worker as install_ton_worker
    install_ton_worker(app,engine)
