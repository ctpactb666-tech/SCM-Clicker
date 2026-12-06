"""Internal cooperative write barrier for one database, not a release gate.

Every relevant writer must call guard_writes in its own transaction before it
reads or modifies account data. Non-cooperating writers bypass this module.
The caller must provision BARRIERS independently in each database. Never
enable a transfer until coverage, outboxes and both databases are verified.
"""
import hashlib
import re
from sqlalchemy import BigInteger, Column, MetaData, String, Table, delete, insert, select, text

BARRIERS = Table('party_android_migration_write_barriers', MetaData(),
    Column('user_id', BigInteger, primary_key=True, autoincrement=False),
    Column('migration_id', String(32), nullable=False, index=True))

class WriteBarrierError(RuntimeError):
    pass


def _lock(conn, user_ids, *, wait=True):
    if not conn.in_transaction():
        raise WriteBarrierError('transaction_required')
    ids = tuple(sorted(set(user_ids)))
    if not ids or any(type(uid) is not int or uid <= 0 or uid >= 2**63 for uid in ids):
        raise WriteBarrierError('invalid_identity')
    if conn.dialect.name == 'sqlite':
        # Obtain the write lock BEFORE reading the barrier; a deferred read
        # can otherwise race a newly committed freeze.
        if not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql('BEGIN IMMEDIATE')
        else:
            # A pre-existing read transaction cannot safely be upgraded here.
            # Callers must acquire the barrier at transaction entry.
            conn.execute(text('UPDATE party_android_migration_write_barriers SET user_id=user_id WHERE 0'))
    elif conn.dialect.name == 'postgresql':
        for uid in ids:
            raw = hashlib.sha256(('scm-migration-barrier:' + str(uid)).encode()).digest()[:8]
            key = int.from_bytes(raw, 'big', signed=True)
            if wait:
                conn.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': key})
            elif not conn.execute(text('SELECT pg_try_advisory_xact_lock(:key)'), {'key': key}).scalar():
                raise WriteBarrierError('identity_busy')
    else:
        raise WriteBarrierError('unsupported_database')
    return ids


def guard_writes(conn, *user_ids, wait=True):
    ids = _lock(conn, user_ids, wait=wait)
    if conn.execute(select(BARRIERS.c.user_id).where(BARRIERS.c.user_id.in_(ids))).first():
        raise WriteBarrierError('account_frozen')


def _migration_pair(conn, migration_id, ids):
    if conn.dialect.name == 'postgresql':
        raw = hashlib.sha256(('scm-migration-pair:' + migration_id).encode()).digest()[:8]
        conn.execute(text('SELECT pg_advisory_xact_lock(:key)'),
                     {'key': int.from_bytes(raw, 'big', signed=True)})
    recorded = set(conn.execute(select(BARRIERS.c.user_id).where(
        BARRIERS.c.migration_id == migration_id)).scalars())
    if recorded and recorded != set(ids):
        raise WriteBarrierError('migration_pair_mismatch')


def freeze_writes(conn, migration_id, *user_ids):
    if not isinstance(migration_id, str) or not re.fullmatch(r'[0-9a-f]{32}', migration_id):
        raise WriteBarrierError('invalid_migration')
    # Freeze and native-auth mutations must share the same global transaction
    # lock; otherwise a login or scheduled credential prune can race the freeze.
    # The namespace is harmless on the separate Clicker database.
    if conn.dialect.name == 'postgresql':
        conn.execute(text('SELECT pg_advisory_xact_lock(1935894637, 34)'))
    ids = _lock(conn, user_ids)
    if len(ids) != 2:
        raise WriteBarrierError('two_identities_required')
    _migration_pair(conn, migration_id, ids)
    existing = dict(conn.execute(select(BARRIERS.c.user_id, BARRIERS.c.migration_id)
                                 .where(BARRIERS.c.user_id.in_(ids))).all())
    if any(value != migration_id for value in existing.values()):
        raise WriteBarrierError('identity_reserved')
    for uid in ids:
        if uid not in existing:
            conn.execute(insert(BARRIERS).values(user_id=uid, migration_id=migration_id))


def release_writes(conn, migration_id, *user_ids):
    if not isinstance(migration_id, str) or not re.fullmatch(r'[0-9a-f]{32}', migration_id):
        raise WriteBarrierError('invalid_migration')
    ids = _lock(conn, user_ids)
    if len(ids) != 2:
        raise WriteBarrierError('two_identities_required')
    _migration_pair(conn, migration_id, ids)
    existing = dict(conn.execute(select(BARRIERS.c.user_id, BARRIERS.c.migration_id)
                                 .where(BARRIERS.c.user_id.in_(ids))).all())
    if any(value != migration_id for value in existing.values()):
        raise WriteBarrierError('identity_reserved')
    conn.execute(delete(BARRIERS).where(BARRIERS.c.user_id.in_(ids),
                                        BARRIERS.c.migration_id == migration_id))
