import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine, MetaData, Table, Column, BigInteger, Integer, select, insert
from party_android_store import AuthStore, PENDING
from party_android_recovery_journal import JOURNAL, EVENTS, MigrationJournalError
from party_android_recovery_barrier import BARRIERS, _lock
from party_android_recovery_checkpoint import CHECKPOINTS, move_once
from party_android_recovery_coordinator import prepare_migration
from party_android_recovery_dual_move import move_both

class DualMoveTests(unittest.TestCase):
    def test_resume_after_primary_commit(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        primary = create_engine('sqlite:///'+temp.name+'/primary.db')
        clicker = create_engine('sqlite:///'+temp.name+'/clicker.db')
        tables = []
        for engine, name in ((primary,'participants'),(clicker,'clicker_accounts')):
            self.addCleanup(engine.dispose)
            table = Table(name,MetaData(),Column('user_id',BigInteger,primary_key=True),
                          Column('balance',Integer))
            tables.append(table)
            for meta in (table.metadata,BARRIERS.metadata,CHECKPOINTS.metadata):
                meta.create_all(engine)
            with engine.begin() as conn:
                conn.execute(insert(table).values(user_id=42,balance=500))
        PENDING.metadata.create_all(primary)
        store = AuthStore(primary,clock=lambda:1000)
        mid = 'a'*32
        with primary.begin() as conn:
            conn.execute(insert(JOURNAL).values(migration_id=mid,request_id='b'*32,
                source_uid=42,target_uid=99,generation='generation',original_tag='TAG',
                state='reserved',created_at=1000,updated_at=1000))
        prepare_migration(store,clicker,mid)
        def run():
            return move_both(store,clicker,mid,
                primary_coverage={('participants','user_id'):'move'},
                clicker_coverage={('clicker_accounts','user_id'):'move'})
        def interrupted(conn,*args,**kwargs):
            if kwargs.get('profile_table') == 'clicker_accounts':
                raise RuntimeError('interrupted')
            return move_once(conn,*args,**kwargs)
        with patch('party_android_recovery_dual_move.move_once',side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):
                run()
        with primary.connect() as conn:
            self.assertEqual(conn.execute(select(JOURNAL.c.state)).scalar_one(),'moving')
            self.assertEqual(tuple(conn.execute(select(tables[0])).one()),(99,500))
        with clicker.connect() as conn:
            self.assertEqual(tuple(conn.execute(select(tables[1])).one()),(42,500))
        # Simulate a busy Clicker identity after the primary commit.
        from party_android_recovery_barrier import WriteBarrierError
        def busy_clicker(conn, ids, *, wait=True):
            if conn.engine is clicker:
                self.assertFalse(wait)
                raise WriteBarrierError('identity_busy')
            return _lock(conn, ids, wait=wait)
        with patch('party_android_recovery_dual_move._lock', side_effect=busy_clicker):
            with self.assertRaisesRegex(WriteBarrierError, 'identity_busy'):
                run()
        with primary.connect() as conn:
            self.assertEqual(conn.execute(select(JOURNAL.c.state)).scalar_one(), 'moving')
            self.assertEqual(len(conn.execute(select(CHECKPOINTS)).all()), 1)
            self.assertEqual(set(conn.execute(select(BARRIERS.c.user_id)).scalars()), {42,99})
        with clicker.connect() as conn:
            self.assertEqual(tuple(conn.execute(select(tables[1])).one()), (42,500))
            self.assertEqual(len(conn.execute(select(CHECKPOINTS)).all()), 0)
        # Corrupt the already committed primary balance without changing ownership.
        with primary.begin() as conn:
            conn.execute(tables[0].update().values(balance=501))
        with self.assertRaisesRegex(WriteBarrierError, 'ownership_value_mismatch'):
            run()
        with primary.connect() as conn:
            self.assertEqual(conn.execute(select(JOURNAL.c.state)).scalar_one(), 'moving')
            self.assertEqual(set(conn.execute(select(BARRIERS.c.user_id)).scalars()), {42,99})
        with primary.begin() as conn:
            conn.execute(tables[0].update().values(balance=500))
        result = run()
        self.assertEqual(result,run())
        self.assertEqual(result['state'],'moved')
        self.assertFalse(result['release_allowed'])
        for engine,table in zip((primary,clicker),tables):
            with engine.connect() as conn:
                self.assertEqual(tuple(conn.execute(select(table)).one()),(99,500))
                self.assertEqual(len(conn.execute(select(CHECKPOINTS)).all()),1)
                self.assertEqual(set(conn.execute(select(BARRIERS.c.user_id)).scalars()),{42,99})
        with primary.connect() as conn:
            self.assertCountEqual(list(conn.execute(select(EVENTS.c.event_type)).scalars()),
                                  ['freezing','frozen','moving','moved'])
        def concurrent_terminal_event(conn, ids):
            _lock(conn, ids)
            conn.execute(insert(EVENTS).values(event_id='d'*32,
                migration_id=mid,event_type='credentials_revoked',recorded_at=1000))
        with patch('party_android_recovery_dual_move._lock',
                   side_effect=concurrent_terminal_event):
            with patch('party_android_recovery_dual_move.move_once') as mover:
                with self.assertRaisesRegex(MigrationJournalError,'manual_review_required'):
                    run()
                mover.assert_not_called()
        for terminal_stage in (2, 3):
            calls = []
            def terminal_at_stage(conn, ids, *, wait=True):
                _lock(conn, ids, wait=wait)
                if conn.engine is clicker:
                    self.assertFalse(wait)
                    return
                calls.append(1)
                if len(calls) == terminal_stage:
                    conn.execute(insert(EVENTS).values(event_id='e'*32,
                        migration_id=mid,event_type='credentials_revoked',recorded_at=1000))
            with patch('party_android_recovery_dual_move._lock',
                       side_effect=terminal_at_stage):
                with patch('party_android_recovery_dual_move.move_once',
                           wraps=move_once) as mover:
                    with self.assertRaisesRegex(MigrationJournalError,'manual_review_required'):
                        run()
                    self.assertEqual(mover.call_count, terminal_stage - 1)
        with primary.begin() as conn:
            conn.execute(insert(EVENTS).values(event_id='c'*32,
                migration_id=mid,event_type='credentials_revoked',recorded_at=1000))
        with patch('party_android_recovery_dual_move.move_once') as mover:
            with self.assertRaisesRegex(MigrationJournalError,'manual_review_required'):
                run()
            mover.assert_not_called()
