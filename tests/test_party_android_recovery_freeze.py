import tempfile
import unittest
from sqlalchemy import create_engine, select
from party_android_recovery_barrier import BARRIERS, WriteBarrierError, freeze_writes, guard_writes
from party_android_recovery_freeze import freeze_both


class TwoStoreFreezeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bot = create_engine('sqlite:///' + self.tmp.name + '/bot.db')
        self.clicker = create_engine('sqlite:///' + self.tmp.name + '/clicker.db')
        self.addCleanup(self.bot.dispose)
        self.addCleanup(self.clicker.dispose)
        BARRIERS.metadata.create_all(self.bot)
        BARRIERS.metadata.create_all(self.clicker)
        self.mid = 'a' * 32

    def test_interruption_preserves_first_barrier_and_retry_finishes(self):
        def crash():
            raise RuntimeError('simulated crash')
        with self.assertRaisesRegex(RuntimeError, 'simulated crash'):
            freeze_both(self.bot, self.clicker, self.mid, 42, 99, after_primary=crash)
        with self.bot.begin() as conn:
            with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
                guard_writes(conn, 42)
        with self.clicker.connect() as conn:
            self.assertEqual(conn.execute(select(BARRIERS)).all(), [])
        result = freeze_both(self.bot, self.clicker, self.mid, 42, 99)
        self.assertEqual(result['state'], 'barriers_installed')
        self.assertFalse(result['release_allowed'])
        self.assertFalse(result['transfer_performed'])
        self.assertEqual(result, freeze_both(self.bot, self.clicker, self.mid, 42, 99))
        for engine in (self.bot, self.clicker):
            with engine.begin() as conn:
                with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
                    guard_writes(conn, 99)

    def test_second_database_conflict_does_not_remove_first_barrier(self):
        with self.clicker.begin() as conn:
            freeze_writes(conn, 'b' * 32, 99, 123)
        with self.assertRaisesRegex(WriteBarrierError, 'identity_reserved'):
            freeze_both(self.bot, self.clicker, self.mid, 42, 99)
        with self.bot.connect() as conn:
            self.assertEqual(set(conn.execute(select(BARRIERS.c.user_id)).scalars()), {42, 99})
        with self.clicker.connect() as conn:
            self.assertEqual(set(conn.execute(select(BARRIERS.c.user_id)).scalars()), {99, 123})
