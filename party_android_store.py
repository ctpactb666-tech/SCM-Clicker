"""Persistent native credentials, separate from legacy bot and web credentials."""
import hashlib
import hmac
import secrets
import time
from contextlib import contextmanager

from sqlalchemy import (BigInteger, Boolean, Column, Float, MetaData, String, Table,
                        delete, func, insert, select, text, update)


from party_android_recovery_barrier import BARRIERS

def unfrozen(uid):
    return ~select(BARRIERS.c.user_id).where(BARRIERS.c.user_id == uid).exists()

def frozen(conn, uid):
    return uid is not None and conn.execute(select(BARRIERS.c.user_id).where(
        BARRIERS.c.user_id == uid)).first() is not None


def digest(value):
    return hashlib.sha256(value.encode('ascii')).hexdigest()


def install(metadata):
    pending = Table('party_android_challenges', metadata,
        Column('challenge', String(64), primary_key=True),
        Column('proof_hash', String(64), nullable=False),
        Column('code', String(6), nullable=False),
        Column('expires', Float, nullable=False, index=True),
        Column('user_id', BigInteger, index=True),
        Column('generation', String(64)),
        Column('approved', Boolean, nullable=False))
    sessions = Table('party_android_sessions', metadata,
        Column('token_hash', String(64), primary_key=True),
        Column('user_id', BigInteger, nullable=False, index=True),
        Column('generation', String(64), nullable=False),
        Column('expires', Float, nullable=False, index=True))
    Table('party_android_session_devices', metadata,
        Column('token_hash', String(64), primary_key=True),
        Column('user_id', BigInteger, nullable=False, index=True),
        Column('fingerprint', String(64), nullable=False, index=True))
    Table('party_android_pair_sessions', metadata,
        Column('token_hash', String(64), primary_key=True),
        Column('user_id', BigInteger, nullable=False, index=True),
        Column('generation', String(64), nullable=False),
        Column('fingerprint', String(64), nullable=False),
        Column('expires', Float, nullable=False, index=True))
    Table('party_android_passwords', metadata,
        Column('user_id', BigInteger, primary_key=True, autoincrement=False),
        Column('login', String(40), nullable=False, unique=True),
        Column('password_hash', String(256), nullable=False),
        Column('generation', String(64), nullable=False),
        Column('failures', BigInteger, nullable=False, default=0),
        Column('locked_until', Float, nullable=False, default=0),
        Column('changed_at', Float, nullable=False))
    return pending, sessions


PENDING, SESSIONS = install(MetaData())
BARRIERS.to_metadata(PENDING.metadata)
PASSWORDS = PENDING.metadata.tables['party_android_passwords']
SESSION_DEVICES = PENDING.metadata.tables['party_android_session_devices']
PAIR_SESSIONS = PENDING.metadata.tables['party_android_pair_sessions']
SESSION_TTL = 30 * 86400


class AuthStore:
    def __init__(self, engine=None, clock=time.time, max_pending=1000, max_sessions=5000):
        self._engine = engine
        self.clock = clock
        self.max_pending = max_pending
        self.max_sessions = max_sessions

    @property
    def engine(self):
        if self._engine is None:
            from models import engine
            return engine
        return self._engine

    @contextmanager
    def _write(self):
        with self.engine.begin() as conn:
            if conn.dialect.name == 'sqlite':
                conn.exec_driver_sql('BEGIN IMMEDIATE')
            elif conn.dialect.name == 'postgresql':
                # Two-key namespace, disjoint from the existing one-key SCM locks.
                conn.execute(text('SELECT pg_advisory_xact_lock(1935894637, 34)'))
            else:
                raise RuntimeError('Unsupported native auth database')
            yield conn

    def _prune(self, conn, now):
        for table in (PENDING, SESSIONS):
            conn.execute(delete(table).where(table.c.expires <= now, unfrozen(table.c.user_id)))
        conn.execute(delete(SESSION_DEVICES).where(
            ~select(SESSIONS.c.token_hash).where(SESSIONS.c.token_hash==SESSION_DEVICES.c.token_hash).exists(),
            unfrozen(SESSION_DEVICES.c.user_id)))
        conn.execute(delete(PAIR_SESSIONS).where(PAIR_SESSIONS.c.expires<=now,unfrozen(PAIR_SESSIONS.c.user_id)))

    def begin(self):
        with self._write() as conn:
            now = self.clock()
            self._prune(conn, now)
            if conn.scalar(select(func.count()).select_from(PENDING)) >= self.max_pending:
                raise OverflowError('Too many pending requests')
            challenge, proof = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
            code = f'{secrets.randbelow(1000000):06d}'
            conn.execute(insert(PENDING).values(challenge=challenge, proof_hash=digest(proof),
                code=code, expires=now+300, approved=False))
            return challenge, proof, code

    def claim(self, challenge, uid, generation=''):
        with self._write() as conn:
            row = conn.execute(select(PENDING).where(PENDING.c.challenge == challenge,
                PENDING.c.expires > self.clock())).mappings().first()
            if frozen(conn, uid) or not row or row['approved'] or row['user_id'] not in (None, uid):
                return None
            if row['user_id'] is not None and row['generation'] != generation:
                return None
            conn.execute(update(PENDING).where(PENDING.c.challenge == challenge).values(
                user_id=uid, generation=generation))
            return row['code']

    def approve(self, challenge, uid, generation=''):
        with self._write() as conn:
            if frozen(conn, uid):
                return False
            return conn.execute(update(PENDING).where(PENDING.c.challenge == challenge,
                PENDING.c.user_id == uid, PENDING.c.generation == generation,
                PENDING.c.approved.is_(False), PENDING.c.expires > self.clock()).values(approved=True)).rowcount == 1

    def exchange(self, challenge, proof):
        with self._write() as conn:
            now = self.clock()
            row = conn.execute(select(PENDING).where(PENDING.c.challenge == challenge,
                PENDING.c.expires > now)).mappings().first()
            if not row or not hmac.compare_digest(row['proof_hash'], digest(proof)):
                return 'invalid', None, None
            if frozen(conn, row['user_id']):
                return 'invalid', None, None
            if not row['approved']:
                return 'pending', None, None
            self._prune(conn, now)
            if conn.scalar(select(func.count()).select_from(SESSIONS)) >= self.max_sessions:
                raise OverflowError('Too many sessions')
            token = secrets.token_urlsafe(32)
            conn.execute(insert(SESSIONS).values(token_hash=digest(token), user_id=row['user_id'],
                generation=row['generation'], expires=now+SESSION_TTL))
            conn.execute(delete(PENDING).where(PENDING.c.challenge == challenge))
            return 'approved', token, row['user_id']

    def identity(self, token):
        with self.engine.connect() as conn:
            row = conn.execute(select(SESSIONS.c.user_id, SESSIONS.c.generation, SESSIONS.c.expires)
                .where(SESSIONS.c.token_hash == digest(token), SESSIONS.c.expires > self.clock())).first()
            return tuple(row) if row else None

    def identity_with_access(self, token):
        """One consistent database snapshot for token, registration and sanctions."""
        from account_access import native_state_fields, decode_native_state, REGISTRATION_REQUIRED
        with self.engine.connect() as conn:
            row = conn.execute(select(
                SESSIONS.c.user_id, SESSIONS.c.generation.label('session_generation'),
                SESSIONS.c.expires, *native_state_fields(SESSIONS.c.user_id, SESSIONS)
            ).where(SESSIONS.c.token_hash == digest(token),
                    SESSIONS.c.expires > self.clock())).mappings().first()
            if row is None:
                return None
            reason, current = decode_native_state(row) if row['user_id'] > 0 else (REGISTRATION_REQUIRED, '')
            return row['user_id'], row['session_generation'], row['expires'], reason, current

    def resolve(self, token):
        row = self.identity(token)
        return row[0] if row else None

    def revoke(self, token):
        with self._write() as conn:
            conn.execute(delete(SESSION_DEVICES).where(SESSION_DEVICES.c.token_hash==digest(token), unfrozen(SESSION_DEVICES.c.user_id)))
            conn.execute(delete(SESSIONS).where(SESSIONS.c.token_hash == digest(token), unfrozen(SESSIONS.c.user_id)))

    def revoke_user(self, uid):
        with self._write() as conn:
            for table in (PENDING, SESSION_DEVICES, PAIR_SESSIONS, SESSIONS):
                conn.execute(delete(table).where(table.c.user_id == uid, unfrozen(table.c.user_id)))


def invalidate_generation(session, uid):
    """Called within the existing account sanction/deletion transaction.

    Generation markers survive a ban followed by an unblock. No credentials
    are stored in Settings. Never delete this marker during ordinary release.
    """
    from models import Settings
    key = f'party_android_generation:{uid}'
    row = session.query(Settings).filter_by(key=key).first()
    value = secrets.token_hex(24)
    if row is None:
        session.add(Settings(key=key, value=value))
    else:
        row.value = value


def read_generation(session, uid):
    from models import Settings
    return session.query(Settings.value).filter_by(key=f'party_android_generation:{uid}').scalar() or ''
