"""Internal migration checkpoint primitive; not a cutover authorization."""
import json
import re
from sqlalchemy import MetaData as ReflectionMeta, func, BigInteger, Column, MetaData, String, Text, Table, select, insert
from party_android_recovery_barrier import BARRIERS, _lock, WriteBarrierError
from party_android_recovery_transfer import transfer_bound_columns_in_transaction

CHECKPOINTS = Table('party_android_migration_checkpoints', MetaData(),
    Column('migration_id', String(32), primary_key=True),
    Column('source_uid', BigInteger, nullable=False),
    Column('target_uid', BigInteger, nullable=False),
    Column('manifest', Text, nullable=False),
    Column('result', Text, nullable=False))

def verify_counts(conn, result, coverage):
    """Check relational ownership counts while barriers are held."""
    for table_name, column_name in coverage:
        table = Table(table_name, ReflectionMeta(), autoload_with=conn)
        column = table.c[column_name]
        old = conn.execute(select(func.count()).select_from(table).where(
            column == result['source_uid'])).scalar_one()
        new = conn.execute(select(func.count()).select_from(table).where(
            column == result['target_uid'])).scalar_one()
        if old or new != result['moved'][f'{table_name}.{column_name}']:
            raise WriteBarrierError('ownership_count_mismatch')


def move_once(conn, migration_id, source_uid, target_uid, *, coverage, profile_table='participants'):
    """Atomically move reviewed columns and record completion in one database.

    Caller provisions CHECKPOINTS before use and owns the outer transaction.
    Both identities must remain frozen. No sessions are granted or released.
    """
    if not isinstance(migration_id, str) or not re.fullmatch(r'[0-9a-f]{32}', migration_id):
        raise WriteBarrierError('invalid_migration')
    ids = _lock(conn, (source_uid, target_uid))
    if len(ids) != 2:
        raise WriteBarrierError('two_identities_required')
    barriers = dict(conn.execute(select(BARRIERS.c.user_id, BARRIERS.c.migration_id)
        .where(BARRIERS.c.user_id.in_(ids))).all())
    if barriers != {uid: migration_id for uid in ids}:
        raise WriteBarrierError('barrier_incomplete')
    if not isinstance(coverage, dict) or not coverage or any(
        not isinstance(k, tuple) or len(k) != 2 or
        not all(isinstance(part, str) for part in k) or v != 'move'
        for k, v in coverage.items()):
        raise WriteBarrierError('invalid_coverage')
    manifest = json.dumps([profile_table, sorted((t, c, v) for (t, c), v in coverage.items())])
    existing = conn.execute(select(CHECKPOINTS).where(
        CHECKPOINTS.c.migration_id == migration_id)).mappings().first()
    if existing is not None:
        if (existing['source_uid'], existing['target_uid'], existing['manifest']) != (
                source_uid, target_uid, manifest):
            raise WriteBarrierError('checkpoint_mismatch')
        result = json.loads(existing['result'])
        verify_counts(conn, result, coverage)
        return result
    with conn.begin_nested():
        result = transfer_bound_columns_in_transaction(conn, source_uid, target_uid,
                                                       coverage=coverage, profile_table=profile_table)
        verify_counts(conn, result, coverage)
        conn.execute(insert(CHECKPOINTS).values(migration_id=migration_id,
            source_uid=source_uid, target_uid=target_uid, manifest=manifest,
            result=json.dumps(result, sort_keys=True)))
    return result
