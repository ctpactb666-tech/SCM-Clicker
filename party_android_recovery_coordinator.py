"""Internal preparation only; never authorizes identity cutover."""
from sqlalchemy import select, update, insert
import secrets
from party_android_recovery_journal import JOURNAL, EVENTS, MigrationJournalError
from party_android_recovery_freeze import freeze_both

def prepare_migration(store, clicker_engine, migration_id):
    """Persist intent before installing barriers; retry safely after interruption.

    Requires provisioned barrier tables and an isolated test environment.
    No public endpoint, account movement, or barrier release is provided.
    """
    with store._write() as conn:
        row = conn.execute(select(JOURNAL).where(
            JOURNAL.c.migration_id == migration_id)).mappings().first()
        if row is None:
            raise MigrationJournalError('unknown_migration')
        if row['state'] not in ('reserved', 'freezing', 'frozen'):
            raise MigrationJournalError('invalid_migration_state')
        ids = (row['source_uid'], row['target_uid'])
        if row['state'] == 'reserved':
            now = store.clock()
            conn.execute(update(JOURNAL).where(
                JOURNAL.c.migration_id == migration_id).values(
                state='freezing', updated_at=now))
            conn.execute(insert(EVENTS).values(event_id=secrets.token_hex(16),
                migration_id=migration_id, event_type='freezing', recorded_at=now))
    freeze_both(store.engine, clicker_engine, migration_id, *ids)
    with store._write() as conn:
        now = store.clock()
        changed = conn.execute(update(JOURNAL).where(
            JOURNAL.c.migration_id == migration_id,
            JOURNAL.c.state == 'freezing').values(state='frozen', updated_at=now))
        if changed.rowcount == 1:
            conn.execute(insert(EVENTS).values(event_id=secrets.token_hex(16),
                migration_id=migration_id, event_type='frozen', recorded_at=now))
        state = conn.execute(select(JOURNAL.c.state).where(
            JOURNAL.c.migration_id == migration_id)).scalar_one()
        if state != 'frozen':
            raise MigrationJournalError('invalid_migration_state')
    return {'state': 'frozen', 'transfer_performed': False, 'release_allowed': False}
