"""Durable, fail-closed journal for a FUTURE cross-database Telegram ID transfer.

This does not move balances, users or sessions and is not exposed via HTTP.
The recovery request, storage checks, write barrier, reconciliation and
irreversible cutover must be implemented and verified before enabling it.
A journal row reserves identities but never grants login or commits a move.
"""
import secrets
from sqlalchemy import (BigInteger, Column, Float, String, Table, UniqueConstraint,
                        select, insert, update, or_)
from party_android_store import PENDING
from party_android_recovery import RECOVERY, RecoveryError, phase

JOURNAL = Table('party_android_identity_migration_journal', PENDING.metadata,
    Column('migration_id',String(32),primary_key=True),
    Column('request_id',String(32),nullable=False,unique=True),
    Column('source_uid',BigInteger,nullable=False,unique=True),
    Column('target_uid',BigInteger,nullable=False,unique=True),
    Column('generation',String(64),nullable=False),
    Column('original_tag',String(50),nullable=False),
    Column('state',String(20),nullable=False),
    Column('created_at',Float,nullable=False),
    Column('updated_at',Float,nullable=False),
)
EVENTS = Table('party_android_identity_migration_events',PENDING.metadata,
    Column('event_id',String(32),primary_key=True),
    Column('migration_id',String(32),nullable=False,index=True),
    Column('event_type',String(24),nullable=False),
    Column('recorded_at',Float,nullable=False),
)

class MigrationJournalError(RecoveryError):
    pass


class MigrationJournal:
    def __init__(self,store):
        self.store=store

    def reserve_ready_request(self,request_id):
        """Reserve an already-ready recovery; still does not migrate any data.

        No target supplied by a client can override the UID attested by
        the Telegram bot and recorded in the recovery request.
        """
        if not isinstance(request_id,str) or len(request_id)!=32:
            raise MigrationJournalError('invalid_request')
        with self.store._write() as conn:
            return self.reserve_in_transaction(conn,request_id)

    def reserve_in_transaction(self,conn,request_id):
        """Same auth transaction as fresh verified ownership, when supplied.
        Raw reserve_ready_request is for isolated test harnesses only.
        """
        if not isinstance(request_id,str) or len(request_id)!=32:
            raise MigrationJournalError('invalid_request')
        now=self.store.clock()
        recovery=conn.execute(select(RECOVERY).where(
            RECOVERY.c.request_id==request_id)).mappings().first()
        if recovery is None or phase(recovery,now)!='ready':
            raise MigrationJournalError('request_not_ready')
        existing=conn.execute(select(JOURNAL).where(
            JOURNAL.c.request_id==request_id)).mappings().first()
        if existing is not None:
            # Idempotency: a repeated request does not create an
            # additional migration, nor reset its previous state.
            if (existing['source_uid']!=recovery['source_uid'] or
                existing['target_uid']!=recovery['target_uid'] or
                existing['generation']!=recovery['generation'] or
                existing['original_tag']!=recovery['original_tag']):
                raise MigrationJournalError('request_changed')
            return self._public(existing)
        # Both IDs must be exclusive across both roles.  Separate UNIQUE
        # constraints do not prevent an existing target becoming a new
        # source (or vice versa) in a second reservation.
        identities=(recovery['source_uid'],recovery['target_uid'])
        if conn.execute(select(JOURNAL.c.migration_id).where(or_(
                JOURNAL.c.source_uid.in_(identities),
                JOURNAL.c.target_uid.in_(identities)))).first():
            raise MigrationJournalError('identity_reserved')
        migration_id=secrets.token_hex(16)
        values=dict(migration_id=migration_id,request_id=request_id,
            source_uid=recovery['source_uid'],target_uid=recovery['target_uid'],
            generation=recovery['generation'],original_tag=recovery['original_tag'],
            state='reserved',created_at=now,updated_at=now)
        conn.execute(insert(JOURNAL).values(**values))
        conn.execute(insert(EVENTS).values(event_id=secrets.token_hex(16),
            migration_id=migration_id,event_type='reserved',recorded_at=now))
        return self._public(values)

    def status(self,migration_id):
        if not isinstance(migration_id,str) or len(migration_id)!=32:
            raise MigrationJournalError('invalid_migration')
        with self.store.engine.connect() as conn:
            row=conn.execute(select(JOURNAL).where(
                JOURNAL.c.migration_id==migration_id)).mappings().first()
            if row is None:
                raise MigrationJournalError('unknown_migration')
            return self._public(row)

    @staticmethod
    def _public(row):
        return dict(migration_id=row['migration_id'],
            request_id=row['request_id'],source_uid=row['source_uid'],
            target_uid=row['target_uid'],state=row['state'],
            # Always false until an independently reviewed migration
            # coordinator exists and is proven safe on production-like data.
            transfer_performed=False,release_allowed=False)
