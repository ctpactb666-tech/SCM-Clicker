"""Internal credential revocation stage; not a public cutover or login grant."""
import secrets
from sqlalchemy import select, insert
from party_android_recovery_journal import JOURNAL, EVENTS, MigrationJournalError
from party_android_recovery_barrier import BARRIERS, _lock
from party_android_recovery_revocation import revoke_cutover_credentials, PENDING, SESSIONS, CHALLENGES, APPROVALS, PROOFS, DEVICES

def revoke_after_move(store, migration_id, *, verify_before_revoke=None):
    """Revoke native credentials and record the event atomically.

    Caller must independently verify both databases and ownership proof.
    Barriers remain installed; this is not release authorization.
    """
    with store._write() as conn:
        row = conn.execute(select(JOURNAL).where(
            JOURNAL.c.migration_id == migration_id)).mappings().first()
        if row is None or row['state'] != 'moved':
            raise MigrationJournalError('invalid_migration_state')
        ids = (row['source_uid'], row['target_uid'])
        _lock(conn, ids)
        barriers = dict(conn.execute(select(BARRIERS.c.user_id, BARRIERS.c.migration_id)
            .where(BARRIERS.c.user_id.in_(ids))).all())
        if barriers != {uid:migration_id for uid in ids}:
            raise MigrationJournalError('barrier_incomplete')
        now = store.clock()
        existing = conn.execute(select(EVENTS.c.event_id).where(
            EVENTS.c.migration_id == migration_id,
            EVENTS.c.event_type == 'credentials_revoked')).first()
        if existing is not None:
            counts = {table.name: 0 for table in
                      (PENDING, SESSIONS, CHALLENGES, APPROVALS, PROOFS, DEVICES)}
        else:
            if not callable(verify_before_revoke):
                raise MigrationJournalError('ownership_verification_required')
            verify_before_revoke(conn, ids)
            counts = revoke_cutover_credentials(conn, *ids, now)
            conn.execute(insert(EVENTS).values(event_id=secrets.token_hex(16),
                migration_id=migration_id,event_type='credentials_revoked',recorded_at=now))
        return {'state':'credentials_revoked','counts':counts,'release_allowed':False}
