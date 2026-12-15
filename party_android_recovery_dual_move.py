"""Internal staged movement only. Never releases barriers or authorizes login."""
from sqlalchemy import select, update, insert
import secrets
from party_android_recovery_journal import JOURNAL, EVENTS, MigrationJournalError
from party_android_recovery_checkpoint import move_once
from party_android_recovery_barrier import BARRIERS, _lock

def move_both(store, clicker_engine, migration_id, *, primary_coverage, clicker_coverage):
    """Resume using per-database transactional checkpoints.
    
    Only for isolated validation until complete ownership manifests, writer
    coverage, reconciliation and session revocation have been audited.
    """
    with store._write() as conn:
        row = conn.execute(select(JOURNAL).where(
            JOURNAL.c.migration_id == migration_id)).mappings().first()
        if row is None or row['state'] not in ('frozen','moving','moved'):
            raise MigrationJournalError('invalid_migration_state')
        revoked = conn.execute(select(EVENTS.c.event_id).where(
            EVENTS.c.migration_id == migration_id,
            EVENTS.c.event_type == 'credentials_revoked')).first()
        if revoked is not None:
            raise MigrationJournalError('manual_review_required')
        ids = (row['source_uid'], row['target_uid'])
        if row['state'] == 'frozen':
            now = store.clock()
            changed = conn.execute(update(JOURNAL).where(
                JOURNAL.c.migration_id == migration_id,
                JOURNAL.c.state == 'frozen').values(state='moving',updated_at=now))
            if changed.rowcount == 1:
                conn.execute(insert(EVENTS).values(event_id=secrets.token_hex(16),
                    migration_id=migration_id,event_type='moving',recorded_at=now))
    with store.engine.begin() as conn:
        # Recheck under the same identity locks used by credential revocation.
        # The initial journal transaction has already released its locks.
        _lock(conn, ids)
        barriers = dict(conn.execute(select(BARRIERS.c.user_id, BARRIERS.c.migration_id)
            .where(BARRIERS.c.user_id.in_(ids))).all())
        if barriers != {uid: migration_id for uid in ids}:
            raise MigrationJournalError('barrier_incomplete')
        if conn.execute(select(EVENTS.c.event_id).where(
                EVENTS.c.migration_id == migration_id,
                EVENTS.c.event_type == 'credentials_revoked')).first() is not None:
            raise MigrationJournalError('manual_review_required')
        primary = move_once(conn,migration_id,*ids,coverage=primary_coverage)
    # Keep the primary identity lock until the independent Clicker
    # transaction commits, preventing terminal revocation during this stage.
    with store.engine.begin() as primary_conn:
        _lock(primary_conn, ids)
        barriers = dict(primary_conn.execute(select(BARRIERS.c.user_id, BARRIERS.c.migration_id)
            .where(BARRIERS.c.user_id.in_(ids))).all())
        if barriers != {uid: migration_id for uid in ids}:
            raise MigrationJournalError('barrier_incomplete')
        if primary_conn.execute(select(EVENTS.c.event_id).where(
                EVENTS.c.migration_id == migration_id,
                EVENTS.c.event_type == 'credentials_revoked')).first() is not None:
            raise MigrationJournalError('manual_review_required')
        with clicker_engine.begin() as conn:
            # Do not wait on Clicker while holding the primary identity locks.
            # A busy identity leaves the durable primary checkpoint resumable.
            _lock(conn, ids, wait=False)
            barriers = dict(conn.execute(select(BARRIERS.c.user_id, BARRIERS.c.migration_id)
                .where(BARRIERS.c.user_id.in_(ids))).all())
            if barriers != {uid: migration_id for uid in ids}:
                raise MigrationJournalError('barrier_incomplete')
            clicker = move_once(conn,migration_id,*ids,coverage=clicker_coverage,
                                profile_table='clicker_accounts')
    with store._write() as conn:
        _lock(conn, ids)
        barriers = dict(conn.execute(select(BARRIERS.c.user_id, BARRIERS.c.migration_id)
            .where(BARRIERS.c.user_id.in_(ids))).all())
        if barriers != {uid: migration_id for uid in ids}:
            raise MigrationJournalError('barrier_incomplete')
        if conn.execute(select(EVENTS.c.event_id).where(
                EVENTS.c.migration_id == migration_id,
                EVENTS.c.event_type == 'credentials_revoked')).first() is not None:
            raise MigrationJournalError('manual_review_required')
        # Revalidate both committed checkpoints before publishing moved.
        primary = move_once(conn,migration_id,*ids,coverage=primary_coverage, verify_only=True)
        with clicker_engine.begin() as clicker_conn:
            _lock(clicker_conn, ids, wait=False)
            barriers = dict(clicker_conn.execute(select(BARRIERS.c.user_id, BARRIERS.c.migration_id)
                .where(BARRIERS.c.user_id.in_(ids))).all())
            if barriers != {uid: migration_id for uid in ids}:
                raise MigrationJournalError('barrier_incomplete')
            clicker = move_once(clicker_conn,migration_id,*ids,coverage=clicker_coverage,
                                profile_table='clicker_accounts', verify_only=True)
        now = store.clock()
        changed = conn.execute(update(JOURNAL).where(
            JOURNAL.c.migration_id == migration_id,
            JOURNAL.c.state == 'moving').values(state='moved',updated_at=now))
        if changed.rowcount == 1:
            conn.execute(insert(EVENTS).values(event_id=secrets.token_hex(16),
                migration_id=migration_id,event_type='moved',recorded_at=now))
        if conn.execute(select(JOURNAL.c.state).where(
                JOURNAL.c.migration_id == migration_id)).scalar_one() != 'moved':
            raise MigrationJournalError('invalid_migration_state')
    return {'state':'moved','primary':primary,'clicker':clicker,
            'release_allowed':False}
