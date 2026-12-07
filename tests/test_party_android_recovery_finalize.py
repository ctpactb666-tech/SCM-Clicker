import unittest
from sqlalchemy import create_engine, insert, select, update
from party_android_store import AuthStore, PENDING, SESSIONS
from party_android_recovery_journal import JOURNAL, EVENTS, MigrationJournalError
from party_android_recovery_barrier import BARRIERS, freeze_writes
from party_android_recovery_finalize import revoke_after_move

class FinalizeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        PENDING.metadata.create_all(self.engine)
        BARRIERS.metadata.create_all(self.engine)
        self.store = AuthStore(self.engine, clock=lambda:1000)
        self.mid = 'a'*32
        with self.engine.begin() as conn:
            conn.execute(insert(JOURNAL).values(migration_id=self.mid,
                request_id='b'*32,source_uid=42,target_uid=99,generation='g',
                original_tag='TAG',state='moved',created_at=1000,updated_at=1000))
            for uid in (42,99,123):
                conn.execute(insert(SESSIONS).values(token_hash=str(uid),
                    user_id=uid,generation='g',expires=2000))

    def test_requires_barriers_and_moved_state(self):
        with self.assertRaisesRegex(MigrationJournalError,'barrier_incomplete'):
            revoke_after_move(self.store,self.mid)
        with self.engine.begin() as conn:
            freeze_writes(conn,self.mid,42,99)
            conn.execute(update(JOURNAL).values(state='moving'))
        with self.assertRaisesRegex(MigrationJournalError,'invalid_migration_state'):
            revoke_after_move(self.store,self.mid)
        with self.engine.connect() as conn:
            self.assertEqual(len(conn.execute(select(SESSIONS)).all()),3)

    def test_revoke_and_replay_preserve_unrelated_account(self):
        with self.engine.begin() as conn:
            freeze_writes(conn,self.mid,42,99)
        result = revoke_after_move(self.store,self.mid,verify_before_revoke=lambda conn, ids: self.assertEqual(ids,(42,99)))
        self.assertEqual(result['counts'][SESSIONS.name],2)
        self.assertFalse(result['release_allowed'])
        self.assertEqual(revoke_after_move(self.store,self.mid)['counts'][SESSIONS.name],0)
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(SESSIONS.c.user_id)).scalars().all(),[123])
            self.assertEqual(conn.execute(select(EVENTS.c.event_type)).scalars().all(),['credentials_revoked'])
            self.assertEqual(set(conn.execute(select(BARRIERS.c.user_id)).scalars()),{42,99})

    def test_terminal_replay_does_not_mutate_later_credentials(self):
        with self.engine.begin() as conn:
            freeze_writes(conn,self.mid,42,99)
        revoke_after_move(self.store,self.mid,verify_before_revoke=lambda conn, ids: None)
        # Simulate a later credential written by an independent lifecycle.
        # This is not authorization to issue credentials while frozen.
        with self.engine.begin() as conn:
            conn.execute(insert(SESSIONS).values(token_hash='later',
                user_id=99,generation='new',expires=3000))
        result = revoke_after_move(self.store,self.mid)
        self.assertTrue(all(count == 0 for count in result['counts'].values()))
        self.assertFalse(result['release_allowed'])
        with self.engine.connect() as conn:
            self.assertCountEqual(conn.execute(select(SESSIONS.c.user_id)).scalars().all(),
                                  [99,123])
            self.assertEqual(conn.execute(select(EVENTS.c.event_type)).scalars().all(),
                             ['credentials_revoked'])

    def test_verification_failure_preserves_credentials_and_barriers(self):
        with self.engine.begin() as conn:
            freeze_writes(conn,self.mid,42,99)
        with self.assertRaisesRegex(MigrationJournalError,'ownership_verification_required'):
            revoke_after_move(self.store,self.mid)
        def reject(conn, ids):
            raise MigrationJournalError('ownership_value_mismatch')
        with self.assertRaisesRegex(MigrationJournalError,'ownership_value_mismatch'):
            revoke_after_move(self.store,self.mid,verify_before_revoke=reject)
        with self.engine.connect() as conn:
            self.assertCountEqual(conn.execute(select(SESSIONS.c.user_id)).scalars().all(),[42,99,123])
            self.assertEqual(conn.execute(select(EVENTS)).all(),[])
            self.assertEqual(set(conn.execute(select(BARRIERS.c.user_id)).scalars()),{42,99})
