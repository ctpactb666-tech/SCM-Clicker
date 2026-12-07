"""Internal diagnostic only; never releases barriers or grants login."""
from sqlalchemy import select
from party_android_recovery_journal import JOURNAL, EVENTS, MigrationJournalError
from party_android_recovery_barrier import BARRIERS, _lock
from party_android_recovery_checkpoint import CHECKPOINTS

def inspect_release(store, clicker_engine, migration_id):
    """Report durable prerequisites without claiming authorization to release."""
    with store.engine.begin() as conn:
        row = conn.execute(select(JOURNAL).where(
            JOURNAL.c.migration_id == migration_id)).mappings().first()
        if row is None:
            raise MigrationJournalError('unknown_migration')
        ids = (row['source_uid'], row['target_uid'])
        _lock(conn, ids, wait=False)
        row = conn.execute(select(JOURNAL).where(JOURNAL.c.migration_id == migration_id)).mappings().one()
        revoked = conn.execute(select(EVENTS.c.event_id).where(
            EVENTS.c.migration_id == migration_id,
            EVENTS.c.event_type == 'credentials_revoked')).first() is not None
        checks = {'moved': row['state'] == 'moved', 'credentials_revoked': revoked}
        from contextlib import nullcontext
        for name, context in (('primary', nullcontext(conn)), ('clicker', clicker_engine.begin())):
            with context as review_conn:
                _lock(review_conn, ids, wait=False)
                barriers = dict(review_conn.execute(select(BARRIERS.c.user_id, BARRIERS.c.migration_id)
                    .where((BARRIERS.c.user_id.in_(ids)) | (BARRIERS.c.migration_id == migration_id))).all())
                checkpoint = review_conn.execute(select(CHECKPOINTS.c.source_uid, CHECKPOINTS.c.target_uid)
                    .where(CHECKPOINTS.c.migration_id == migration_id)).first()
                checks[name + '_frozen'] = barriers == {uid: migration_id for uid in ids}
                checks[name + '_checkpoint'] = checkpoint is not None and tuple(checkpoint) == ids
    return {'checks': checks, 'prerequisites_present': all(checks.values()),
            'release_allowed': False}
