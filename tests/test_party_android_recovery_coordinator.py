import tempfile
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import create_engine, select, insert
from party_android_store import AuthStore, PENDING
from party_android_recovery_journal import JOURNAL, EVENTS
from party_android_recovery_barrier import BARRIERS, freeze_writes
from party_android_recovery_coordinator import prepare_migration

class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.primary = create_engine('sqlite:///' + temp.name + '/primary.db')
        self.clicker = create_engine('sqlite:///' + temp.name + '/clicker.db')
        for engine in (self.primary, self.clicker):
            self.addCleanup(engine.dispose)
            BARRIERS.metadata.create_all(engine)
        PENDING.metadata.create_all(self.primary)
        self.store = AuthStore(self.primary, clock=lambda: 1000)
        self.mid = 'a' * 32
        with self.primary.begin() as conn:
            conn.execute(insert(JOURNAL).values(migration_id=self.mid,
                request_id='b'*32, source_uid=42, target_uid=43,
                generation='generation', original_tag='TAG', state='reserved',
                created_at=1000, updated_at=1000))

    def prepare(self):
        return prepare_migration(self.store, self.clicker, self.mid)

    def state(self):
        with self.primary.connect() as conn:
            return conn.execute(select(JOURNAL.c.state)).scalar_one()

    def assert_frozen(self):
        self.assertEqual(self.state(), 'frozen')
        for engine in (self.primary, self.clicker):
            with engine.connect() as conn:
                self.assertEqual(set(conn.execute(select(BARRIERS.c.user_id)).scalars()), {42,43})
        with self.primary.connect() as conn:
            self.assertCountEqual(list(conn.execute(select(EVENTS.c.event_type)).scalars()),
                                  ['freezing','frozen'])

    def test_interrupted_after_primary_commit(self):
        def interrupted(primary, clicker, mid, *ids):
            with primary.begin() as conn:
                freeze_writes(conn, mid, *ids)
            raise RuntimeError('simulated interruption')
        with patch('party_android_recovery_coordinator.freeze_both', side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError, 'simulated interruption'):
                self.prepare()
        self.assertEqual(self.state(), 'freezing')
        with self.clicker.connect() as conn:
            self.assertEqual(list(conn.execute(select(BARRIERS)).all()), [])
        result = self.prepare()
        self.assertFalse(result['transfer_performed'])
        self.assertFalse(result['release_allowed'])
        self.assert_frozen()

    def test_repeated_and_concurrent_preparation(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.prepare(), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(self.prepare(), results[0])
        self.assert_frozen()
