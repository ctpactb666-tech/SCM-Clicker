"""Internal, resumable preparation of cooperative barriers in two stores.

This never starts an account transfer, drains outboxes or enables a feature.
All writers must be integrated with the barrier before any cutover can use it.
Failure intentionally leaves already installed barriers in place. Operators
must not release them without reconciling all stores and in-flight work.
"""
from sqlalchemy import select
from party_android_recovery_barrier import BARRIERS, freeze_writes, WriteBarrierError


def freeze_both(primary_engine, clicker_engine, migration_id, source_uid, target_uid,
                *, after_primary=None):
    """Install persistent barriers sequentially; retry after any interruption.

    The optional callback enables simulated crashes in tests. No transfer or
    acknowledgement can occur between the two independent DB commits.
    """
    ids = (source_uid, target_uid)
    with primary_engine.begin() as conn:
        freeze_writes(conn, migration_id, *ids)
    if after_primary is not None:
        after_primary()
    with clicker_engine.begin() as conn:
        freeze_writes(conn, migration_id, *ids)
    # This is a point-in-time diagnostic only: there is no cross-database
    # lock on release. It must not be used to authorize an actual cutover.
    for engine in (primary_engine, clicker_engine):
        with engine.connect() as conn:
            recorded = set(conn.execute(select(BARRIERS.c.user_id).where(
                BARRIERS.c.migration_id == migration_id)).scalars())
            if recorded != set(ids):
                raise WriteBarrierError('barrier_incomplete')
    return {'state': 'barriers_installed', 'transfer_performed': False,
            'release_allowed': False}
