import tempfile
import os
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine, MetaData, Table, Column, BigInteger, Integer, select, insert
from party_android_store import AuthStore, PENDING
from party_android_recovery_journal import JOURNAL, EVENTS
from party_android_recovery_barrier import BARRIERS
from party_android_recovery_checkpoint import CHECKPOINTS, move_once
from party_android_recovery_coordinator import prepare_migration
from party_android_recovery_dual_move import move_both

from party_android_recovery_pipeline import run_internal_migration
from party_android_recovery_release_review import inspect_release
from party_android_recovery_journal import MigrationJournalError

class PipelineTests(unittest.TestCase):
    def test_pipeline_resume_after_primary_commit(self):
        self._exercise_pipeline()

    @unittest.skipUnless(os.environ.get('SCM_MIGRATION_PG_TEST') == '1',
                         'requires dedicated local PostgreSQL CI fixture')
    def test_postgres_pipeline_resume_after_primary_commit(self):
        # Never read production DATABASE_URL or CLICKER_DATABASE_URL.
        self._exercise_pipeline((
            'postgresql+psycopg2://scm_test:scm_test_only@localhost:5432/scm_identity_primary',
            'postgresql+psycopg2://scm_test:scm_test_only@localhost:5432/scm_identity_clicker'))

    def _exercise_pipeline(self, urls=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        urls = urls or ('sqlite:///'+temp.name+'/primary.db', 'sqlite:///'+temp.name+'/clicker.db')
        primary, clicker = map(create_engine, urls)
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
        def run():
            return run_internal_migration(store,clicker,mid,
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
        if clicker.dialect.name == 'postgresql':
            from party_android_recovery_barrier import _lock, WriteBarrierError
            with clicker.begin() as blocker:
                _lock(blocker, (42,99))
                with self.assertRaisesRegex(WriteBarrierError, 'identity_busy'):
                    run()
                with primary.connect() as conn:
                    self.assertEqual(conn.execute(select(JOURNAL.c.state)).scalar_one(), 'moving')
                    self.assertEqual(len(conn.execute(select(CHECKPOINTS)).all()), 1)
                    self.assertEqual(set(conn.execute(select(BARRIERS.c.user_id)).scalars()), {42,99})
                self.assertEqual(tuple(blocker.execute(select(tables[1])).one()), (42,500))
        before = inspect_release(store, clicker, mid)
        self.assertFalse(before['prerequisites_present'])
        self.assertFalse(before['release_allowed'])
        result = run()
        review = inspect_release(store, clicker, mid)
        self.assertTrue(review['prerequisites_present'])
        self.assertFalse(review['release_allowed'])
        for engine, name in ((primary, 'primary'), (clicker, 'clicker')):
            with engine.begin() as conn:
                conn.execute(insert(BARRIERS).values(user_id=101,migration_id=mid))
            invalid = inspect_release(store, clicker, mid)
            self.assertFalse(invalid['checks'][name + '_frozen'])
            self.assertFalse(invalid['prerequisites_present'])
            self.assertFalse(invalid['release_allowed'])
            with engine.begin() as conn:
                conn.execute(BARRIERS.delete().where(BARRIERS.c.user_id == 101))
        with self.assertRaisesRegex(MigrationJournalError,'manual_review_required'):
            run()
        self.assertEqual(result['state'],'credentials_revoked')
        self.assertFalse(result['release_allowed'])
        for engine,table in zip((primary,clicker),tables):
            with engine.connect() as conn:
                self.assertEqual(tuple(conn.execute(select(table)).one()),(99,500))
                self.assertEqual(len(conn.execute(select(CHECKPOINTS)).all()),1)
                self.assertEqual(set(conn.execute(select(BARRIERS.c.user_id)).scalars()),{42,99})
        with primary.connect() as conn:
            self.assertCountEqual(list(conn.execute(select(EVENTS.c.event_type)).scalars()),
                                  ['freezing','frozen','moving','moved','credentials_revoked'])
