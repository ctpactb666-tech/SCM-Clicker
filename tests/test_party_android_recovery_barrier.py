import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from sqlalchemy import create_engine, select
from party_android_recovery_barrier import BARRIERS, WriteBarrierError, freeze_writes, guard_writes, release_writes


class WriteBarrierTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = create_engine('sqlite:///' + tmp.name + '/db.sqlite')
        self.addCleanup(self.engine.dispose)
        BARRIERS.metadata.create_all(self.engine)
        self.mid = 'a' * 32

    def test_freeze_is_durable_idempotent_and_blocks_both_accounts(self):
        with self.engine.begin() as conn:
            freeze_writes(conn, self.mid, 42, 99)
            freeze_writes(conn, self.mid, 99, 42)
        with self.engine.begin() as conn:
            for uid in (42, 99):
                with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
                    guard_writes(conn, uid)
            guard_writes(conn, 123)
        with self.engine.begin() as conn:
            with self.assertRaisesRegex(WriteBarrierError, 'identity_reserved'):
                release_writes(conn, 'b' * 32, 42, 99)
            with self.assertRaisesRegex(WriteBarrierError, 'migration_pair_mismatch'):
                release_writes(conn, self.mid, 42, 123)
            with self.assertRaisesRegex(WriteBarrierError, 'migration_pair_mismatch'):
                freeze_writes(conn, self.mid, 123, 124)
        with self.engine.begin() as conn:
            release_writes(conn, self.mid, 42, 99)
            release_writes(conn, self.mid, 42, 99)
            guard_writes(conn, 42, 99)

    def test_rollback_does_not_leave_partial_freeze(self):
        with self.assertRaisesRegex(RuntimeError, 'abort'):
            with self.engine.begin() as conn:
                freeze_writes(conn, self.mid, 42, 99)
                raise RuntimeError('abort')
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(BARRIERS)).all(), [])

    def test_competing_freezes_have_one_winner(self):
        def reserve(mid):
            try:
                with self.engine.begin() as conn:
                    freeze_writes(conn, mid, 42, 99)
                return 'ok'
            except WriteBarrierError as exc:
                return str(exc)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, [self.mid, 'b' * 32]))
        self.assertCountEqual(results, ['ok', 'identity_reserved'])

    def test_two_independent_databases_require_independent_freezes(self):
        other = create_engine('sqlite://')
        self.addCleanup(other.dispose)
        BARRIERS.metadata.create_all(other)
        with self.engine.begin() as conn:
            freeze_writes(conn, self.mid, 42, 99)
        with other.begin() as conn:
            guard_writes(conn, 42)
            freeze_writes(conn, self.mid, 42, 99)
        with other.begin() as conn:
            with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
                guard_writes(conn, 42)

    def test_freeze_waits_for_an_inflight_guarded_writer(self):
        entered, finish = Event(), Event()
        def writer():
            with self.engine.begin() as conn:
                guard_writes(conn, 42, 123)
                entered.set()
                if not finish.wait(5):
                    raise RuntimeError('writer timed out')
        def freezer():
            with self.engine.begin() as conn:
                freeze_writes(conn, self.mid, 42, 99)
        with ThreadPoolExecutor(max_workers=2) as pool:
            writing = pool.submit(writer)
            self.assertTrue(entered.wait(5))
            freezing = pool.submit(freezer)
            self.assertFalse(freezing.done())
            finish.set()
            writing.result(timeout=5)
            freezing.result(timeout=5)
        with self.engine.begin() as conn:
            with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
                guard_writes(conn, 42, 123)

    def test_nonblocking_guard_still_rejects_frozen_accounts(self):
        with self.engine.begin() as conn:
            freeze_writes(conn, self.mid, 42, 99)
        with self.engine.begin() as conn:
            with self.assertRaisesRegex(WriteBarrierError, 'account_frozen'):
                guard_writes(conn, 42, wait=False)
            guard_writes(conn, 123, wait=False)

    def test_postgresql_nonblocking_guard_rejects_busy_lock(self):
        from unittest.mock import Mock
        conn = Mock()
        conn.in_transaction.return_value = True
        conn.dialect.name = 'postgresql'
        conn.execute.return_value.scalar.return_value = False
        with self.assertRaisesRegex(WriteBarrierError, 'identity_busy'):
            guard_writes(conn, 42, wait=False)
        self.assertEqual(conn.execute.call_count, 1)
        self.assertIn('pg_try_advisory_xact_lock', str(conn.execute.call_args.args[0]))
