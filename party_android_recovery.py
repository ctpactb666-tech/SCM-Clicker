"""Recovery request state machine; deliberately not wired to public routes yet.

A trusted Telegram challenge verifier must supply the target account proof.
No account data is moved by this module. Final migration must be a separate
audited transaction with a fresh credential check and conflict validation.
"""
from sqlalchemy import BigInteger, Column, Float, String, Table, select, insert, update
from party_android_store import PENDING

WAIT_SECONDS = 72 * 3600
FINISH_WINDOW = 7 * 86400

def install(metadata):
    return Table('party_android_recovery', metadata,
        Column('source_uid', BigInteger, primary_key=True, autoincrement=False),
        Column('target_uid', BigInteger, nullable=False, unique=True),
        Column('generation', String(64), nullable=False),
        Column('created_at', Float, nullable=False),
        Column('ready_at', Float, nullable=False),
        Column('expires_at', Float, nullable=False),
        Column('state', String(16), nullable=False))

RECOVERY = install(PENDING.metadata)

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
    def __init__(self, store):
        self.store = store

    def begin_verified(self, source_uid, target_uid, generation):
        """Internal only; caller MUST authenticate source password and target Telegram,
        verify both accounts and sanctions, and arrange old-account notification.
        """
        if source_uid <= 0 or target_uid <= 0 or source_uid == target_uid:
            raise RecoveryError('invalid_target')
        with self.store._write() as conn:
            now = self.store.clock()
            existing = conn.execute(select(RECOVERY).where(
                RECOVERY.c.source_uid == source_uid)).mappings().first()
            if existing and phase(existing, now) in ('waiting', 'ready'):
                raise RecoveryError('recovery_pending')
            target = conn.execute(select(RECOVERY).where(
                RECOVERY.c.target_uid == target_uid,
                RECOVERY.c.source_uid != source_uid)).mappings().first()
            if target:
                # A cancelled/expired target can be reclaimed, but preserve audit
                # history until a dedicated cleanup/audit policy is implemented.
                raise RecoveryError('target_reserved')
            values = dict(target_uid=target_uid, generation=generation,
                          created_at=now, ready_at=now+WAIT_SECONDS,
                          expires_at=now+WAIT_SECONDS+FINISH_WINDOW, state='pending')
            if existing:
                conn.execute(update(RECOVERY).where(RECOVERY.c.source_uid==source_uid).values(**values))
            else:
                conn.execute(insert(RECOVERY).values(source_uid=source_uid, **values))
            return self._public(values, now)

    @staticmethod
    def _public(row, now):
        return dict(state=phase(row, now), ready_at=row['ready_at'],
                    expires_at=row['expires_at'], server_time=now,
                    remaining_seconds=max(0, int(row['ready_at']-now+0.999999)))

    def status(self, source_uid):
        with self.store.engine.connect() as conn:
            row = conn.execute(select(RECOVERY).where(
                RECOVERY.c.source_uid==source_uid)).mappings().first()
            return self._public(row, self.store.clock()) if row else {'state':'none'}

    def cancel_verified(self, source_uid):
        """Internal only; caller MUST authenticate old account or current credentials."""
        with self.store._write() as conn:
            result = conn.execute(update(RECOVERY).where(
                RECOVERY.c.source_uid==source_uid,
                RECOVERY.c.state=='pending').values(state='cancelled'))
            return result.rowcount == 1
