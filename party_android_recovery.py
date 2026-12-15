"""Recovery request state machine; deliberately not wired to public routes yet.

A trusted Telegram challenge verifier must supply the target account proof.
No account data is moved by this module. Final migration must be a separate
audited transaction with a fresh credential check and conflict validation.
"""
import secrets
from sqlalchemy import BigInteger, Column, Float, String, Table, select, insert, update, delete
from party_android_store import PENDING

WAIT_SECONDS = 72 * 3600
FINISH_WINDOW = 7 * 86400

def install(metadata):
    return Table('party_android_recovery', metadata,
        Column('source_uid', BigInteger, primary_key=True, autoincrement=False),
        Column('request_id', String(32), nullable=False, unique=True),
        Column('target_uid', BigInteger, nullable=False, unique=True),
        Column('generation', String(64), nullable=False),
        Column('original_tag', String(50), nullable=False),
        Column('created_at', Float, nullable=False),
        Column('ready_at', Float, nullable=False),
        Column('expires_at', Float, nullable=False),
        Column('state', String(16), nullable=False))

RECOVERY = install(PENDING.metadata)
AUDIT = Table('party_android_recovery_audit', PENDING.metadata,
    Column('event_id', String(32), primary_key=True),
    Column('request_id', String(32), nullable=False, index=True),
    Column('source_uid', BigInteger, nullable=False),
    Column('target_uid', BigInteger, nullable=False),
    Column('actor_uid', BigInteger, nullable=False),
    Column('action', String(16), nullable=False),
    Column('reason', String(500), nullable=False),
    Column('created_at', Float, nullable=False))

class RecoveryError(Exception):
    pass

def phase(row, now):
    if row['state'] != 'pending':
        return row['state']
    if now >= row['expires_at']:
        return 'expired'
    if now >= row['ready_at']:
        return 'ready'
    return 'waiting'

class RecoveryStore:
    def __init__(self, store, is_superadmin=None, identity=None, account_state=None):
        self.store = store
        if is_superadmin is None:
            from utils import is_super_admin
            is_superadmin = is_super_admin
        self.is_superadmin = is_superadmin
        self.identity = identity or self._identity
        self.account_state = account_state or self._account_state

    @staticmethod
    def _identity(conn, uid):
        from sqlalchemy.orm import Session
        from account_access import registered_identity
        with Session(bind=conn) as session:
            return registered_identity(session,uid)

    @staticmethod
    def _account_state(conn, uid):
        from sqlalchemy.orm import Session
        from account_access import native_account_state
        with Session(bind=conn) as session:
            return native_account_state(session,uid)

    def _require_superadmin(self, actor):
        if type(actor) is not int or actor <= 0 or not self.is_superadmin(actor):
            raise RecoveryError('forbidden')

    def _audit(self, conn, row, actor, action, reason=''):
        conn.execute(insert(AUDIT).values(event_id=secrets.token_hex(16), request_id=row['request_id'],
            source_uid=row['source_uid'], target_uid=row['target_uid'], actor_uid=actor,
            action=action, reason=reason, created_at=self.store.clock()))

    def begin_verified(self, source_uid, target_uid, generation):
        """Internal only; caller MUST authenticate source password and target Telegram,
        verify both accounts and sanctions, and arrange old-account notification.
        """
        if (type(source_uid) is not int or type(target_uid) is not int or
                not 0 < source_uid < 2**63 or not 0 < target_uid < 2**63 or source_uid == target_uid):
            raise RecoveryError('invalid_target')
        with self.store._write() as conn:
            return self.begin_in_transaction(conn,source_uid,target_uid,generation)

    def begin_in_transaction(self,conn,source_uid,target_uid,generation):
        # Caller holds the same native-auth write transaction used to consume
        # the verified target Telegram proof.
        if (type(source_uid) is not int or type(target_uid) is not int or
                not 0 < source_uid < 2**63 or not 0 < target_uid < 2**63 or source_uid==target_uid):
            raise RecoveryError('invalid_target')
        now = self.store.clock()
        reason, current_generation = self.account_state(conn,source_uid)
        identity = self.identity(conn,source_uid)
        if reason or current_generation != generation or not identity:
            raise RecoveryError('source_unavailable')
        if self.identity(conn,target_uid):
            raise RecoveryError('target_registered')
        tag = identity[1]
        if not isinstance(tag,str) or not tag.strip() or len(tag)>50:
            raise RecoveryError('invalid_game_tag')
        existing = conn.execute(select(RECOVERY).where(
            RECOVERY.c.source_uid == source_uid)).mappings().first()
        if existing and phase(existing, now) in ('waiting', 'ready'):
            raise RecoveryError('recovery_pending')
        target = conn.execute(select(RECOVERY).where(
            RECOVERY.c.target_uid == target_uid,
            RECOVERY.c.source_uid != source_uid)).mappings().first()
        if target:
            if phase(target, now) in ('waiting','ready'):
                raise RecoveryError('target_reserved')
            conn.execute(delete(RECOVERY).where(RECOVERY.c.source_uid==target['source_uid']))
        values = dict(request_id=secrets.token_hex(16), target_uid=target_uid, generation=generation,
                      original_tag=tag, created_at=now, ready_at=now+WAIT_SECONDS,
                      expires_at=now+WAIT_SECONDS+FINISH_WINDOW, state='pending')
        if existing:
            conn.execute(update(RECOVERY).where(RECOVERY.c.source_uid==source_uid).values(**values))
        else:
            conn.execute(insert(RECOVERY).values(source_uid=source_uid, **values))
        self._audit(conn, dict(values, source_uid=source_uid), source_uid, 'created')
        return self._public(values, now)

    @staticmethod
    def _public(row, now):
        return dict(request_id=row['request_id'], state=phase(row, now), ready_at=row['ready_at'],
                    expires_at=row['expires_at'], server_time=now,
                    remaining_seconds=max(0, int(row['ready_at']-now+0.999999)) if phase(row, now)=='waiting' else 0)

    def status(self, source_uid):
        with self.store.engine.connect() as conn:
            row = conn.execute(select(RECOVERY).where(
                RECOVERY.c.source_uid==source_uid)).mappings().first()
            return self._public(row, self.store.clock()) if row else {'state':'none'}

    def cancel_verified(self, source_uid):
        """Internal only; caller MUST authenticate old account or current credentials."""
        with self.store._write() as conn:
            row = conn.execute(select(RECOVERY).where(RECOVERY.c.source_uid==source_uid)).mappings().first()
            if not row or phase(row,self.store.clock()) not in ('waiting','ready'):
                return False
            conn.execute(update(RECOVERY).where(RECOVERY.c.source_uid==source_uid).values(state='cancelled'))
            self._audit(conn,row,source_uid,'cancelled')
            return True

    def admin_list(self, actor, limit=100):
        self._require_superadmin(actor)
        with self.store.engine.connect() as conn:
            now=self.store.clock()
            rows=conn.execute(select(RECOVERY).order_by(RECOVERY.c.created_at.desc()).limit(max(1,min(100,limit)))).mappings()
            return [dict(self._public(row,now), source_uid=row['source_uid'],
                         target_uid=row['target_uid'], original_tag=row['original_tag'], created_at=row['created_at']) for row in rows]

    def admin_decide(self, actor, request_id, decision, reason=''):
        self._require_superadmin(actor)
        if decision not in ('approve','reject') or not isinstance(reason,str):
            raise RecoveryError('invalid_decision')
        reason=reason.strip()
        if len(reason)>500 or (decision=='reject' and not reason):
            raise RecoveryError('invalid_reason')
        with self.store._write() as conn:
            self._require_superadmin(actor)
            now=self.store.clock()
            row=conn.execute(select(RECOVERY).where(RECOVERY.c.request_id==request_id)).mappings().first()
            if not row or phase(row,now) not in ('waiting','ready'):
                raise RecoveryError('request_inactive')
            if actor in (row['source_uid'],row['target_uid']):
                raise RecoveryError('self_decision')
            if decision=='approve':
                if phase(row,now)!='waiting':
                    raise RecoveryError('already_ready')
                changes=dict(ready_at=now,expires_at=now+FINISH_WINDOW)
            else:
                changes=dict(state='rejected')
            conn.execute(update(RECOVERY).where(RECOVERY.c.request_id==request_id).values(**changes))
            self._audit(conn,row,actor,decision,reason)
            return self._public(dict(row,**changes),now)


    def validate_finish_in_transaction(self, conn, source_uid, request_id, entered_tag, nickname=None):
        """Internal precondition for an audited final migration.

        Caller must hold AuthStore._write(), freshly authenticate the source
        password, verify target ownership and sanctions, and perform migration
        in the same transaction. This function never mutates profile data.
        """
        row=conn.execute(select(RECOVERY).where(
            RECOVERY.c.source_uid==source_uid,
            RECOVERY.c.request_id==request_id)).mappings().first()
        if not row or phase(row,self.store.clock())!='ready':
            raise RecoveryError('request_not_ready')
        reason,generation=self.account_state(conn,source_uid)
        identity=self.identity(conn,source_uid)
        if reason or generation!=row['generation'] or not identity:
            raise RecoveryError('source_unavailable')
        if self.identity(conn,row['target_uid']):
            raise RecoveryError('target_registered')
        if identity[1]!=row['original_tag']:
            raise RecoveryError('game_tag_changed')
        if not isinstance(entered_tag,str) or entered_tag.strip().casefold()!=row['original_tag'].strip().casefold():
            raise RecoveryError('game_tag_mismatch')
        if nickname is None:
            nickname=identity[0]
        if not isinstance(nickname,str) or not nickname.strip() or len(nickname.strip())>100:
            raise RecoveryError('invalid_nickname')
        return dict(source_uid=source_uid,target_uid=row['target_uid'],
                    game_tag=row['original_tag'],game_nickname=nickname.strip(),
                    request_id=request_id)
