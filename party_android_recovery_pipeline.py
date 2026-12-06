"""Internal validation pipeline. Never enables login or releases barriers."""
from sqlalchemy import select
from party_android_recovery_journal import JOURNAL, EVENTS, MigrationJournalError
from party_android_recovery_coordinator import prepare_migration
from party_android_recovery_dual_move import move_both
from party_android_recovery_finalize import revoke_after_move

def run_internal_migration(store, clicker_engine, migration_id, *,
                           primary_coverage, clicker_coverage):
    """For isolated validation only; caller must provision schema and audit proof.

    Credential revocation is terminal for this pipeline: it may change rows
    included in the movement checkpoint. Do not replay movement after revocation.
    """
    with store._write() as conn:
        row = conn.execute(select(JOURNAL).where(
            JOURNAL.c.migration_id == migration_id)).mappings().first()
        if row is None:
            raise MigrationJournalError('unknown_migration')
        state = row['state']
        revoked = conn.execute(select(EVENTS.c.event_id).where(
            EVENTS.c.migration_id == migration_id,
            EVENTS.c.event_type == 'credentials_revoked')).first()
        if revoked is not None:
            raise MigrationJournalError('manual_review_required')
    if state in ('reserved','freezing','frozen'):
        prepare_migration(store, clicker_engine, migration_id)
    elif state not in ('moving','moved'):
        raise MigrationJournalError('manual_review_required')
    result = move_both(store, clicker_engine, migration_id,
        primary_coverage=primary_coverage, clicker_coverage=clicker_coverage)
    revoked = revoke_after_move(store, migration_id)
    return {'state':'credentials_revoked','movement':result,
            'revocation':revoked,'release_allowed':False}
