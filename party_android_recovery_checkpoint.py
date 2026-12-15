"""Internal migration checkpoint primitive; not a cutover authorization."""
import json
import hashlib
import re
from sqlalchemy import MetaData as ReflectionMeta, func, or_, BigInteger, Column, MetaData, String, Text, Table, select, insert
from party_android_recovery_barrier import BARRIERS, _lock, WriteBarrierError
from party_android_recovery_transfer import transfer_bound_columns_in_transaction, _unique_json_object

CHECKPOINTS = Table('party_android_migration_checkpoints', MetaData(),
    Column('migration_id', String(32), primary_key=True),
    Column('source_uid', BigInteger, nullable=False),
    Column('target_uid', BigInteger, nullable=False),
    Column('manifest', Text, nullable=False),
    Column('result', Text, nullable=False))

def ownership_digest(conn, coverage, uid, canonical_uid):
    """Fingerprint complete affected rows, normalizing only approved identity columns."""
    grouped = {}
    for table_name, column_name in coverage:
        grouped.setdefault(table_name, []).append(column_name)
    digests = {}
    for name, columns in sorted(grouped.items()):
        table = Table(name, ReflectionMeta(), autoload_with=conn)
        hashes = []
        for row in conn.execute(select(table).where(
                or_(*(table.c[c] == uid for c in columns)))).mappings():
            normalized = dict(row)
            for c in columns:
                if normalized[c] == uid:
                    normalized[c] = canonical_uid
            payload = json.dumps(normalized, sort_keys=True, default=repr,
                                 ensure_ascii=True)
            hashes.append(hashlib.sha256(payload.encode()).hexdigest())
        digests[name] = hashlib.sha256(''.join(sorted(hashes)).encode()).hexdigest()
    return digests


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


def move_once(conn, migration_id, source_uid, target_uid, *, coverage, profile_table='participants', verify_only=False):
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
        try:
            result = json.loads(existing['result'], object_pairs_hook=_unique_json_object)
        except (ValueError, TypeError) as exc:
            raise WriteBarrierError('checkpoint_mismatch') from exc
        if not isinstance(result, dict) or (result.get('source_uid'), result.get('target_uid')) != (source_uid, target_uid):
            raise WriteBarrierError('checkpoint_mismatch')
        moved = result.get('moved')
        expected_keys = {f'{t}.{c}' for t, c in coverage}
        if (not isinstance(moved, dict) or set(moved) != expected_keys or
                any(type(n) is not int or n < 0 for n in moved.values())):
            raise WriteBarrierError('checkpoint_mismatch')
        if type(result.get('rows_updated')) is not int or result['rows_updated'] != sum(moved.values()):
            raise WriteBarrierError('checkpoint_mismatch')
        verify_counts(conn, result, coverage)
        if result.get('ownership_digest') != ownership_digest(conn, coverage, target_uid, source_uid):
            raise WriteBarrierError('ownership_value_mismatch')
        return result
    if verify_only:
        raise WriteBarrierError('checkpoint_missing')
    with conn.begin_nested():
        before = ownership_digest(conn, coverage, source_uid, source_uid)
        result = transfer_bound_columns_in_transaction(conn, source_uid, target_uid,
                                                       coverage=coverage, profile_table=profile_table)
        verify_counts(conn, result, coverage)
        if before != ownership_digest(conn, coverage, target_uid, source_uid):
            raise WriteBarrierError('ownership_value_mismatch')
        result['ownership_digest'] = before
        conn.execute(insert(CHECKPOINTS).values(migration_id=migration_id,
            source_uid=source_uid, target_uid=target_uid, manifest=manifest,
            result=json.dumps(result, sort_keys=True)))
    return result
