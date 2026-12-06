import unittest
from sqlalchemy import create_engine, MetaData, Table, Column, BigInteger, String, select, insert
from unittest.mock import patch
from party_android_recovery_barrier import BARRIERS, freeze_writes, WriteBarrierError
from party_android_recovery_checkpoint import CHECKPOINTS, move_once

class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        self.profile = Table('participants', MetaData(),
            Column('user_id', BigInteger, primary_key=True),
            Column('game_tag', String(50)))
        for metadata in (self.profile.metadata, BARRIERS.metadata, CHECKPOINTS.metadata):
            metadata.create_all(self.engine)
        self.mid = 'a'*32
        self.coverage = {('participants','user_id'): 'move'}
        with self.engine.begin() as conn:
            conn.execute(insert(self.profile).values(user_id=42, game_tag='TAG'))
            freeze_writes(conn, self.mid, 42, 99)

    def move(self, conn):
        return move_once(conn, self.mid, 42, 99, coverage=self.coverage)

    def assert_state(self, uid, count):
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(self.profile.c.user_id)).scalar_one(), uid)
            self.assertEqual(len(conn.execute(select(CHECKPOINTS)).all()), count)

    def test_replay(self):
        with self.engine.begin() as conn:
            first = self.move(conn)
        with self.engine.begin() as conn:
            self.assertEqual(first, self.move(conn))
        self.assert_state(99, 1)

    def test_outer_rollback(self):
        with self.assertRaises(RuntimeError):
            with self.engine.begin() as conn:
                self.move(conn)
                raise RuntimeError('interrupted')
        self.assert_state(42, 0)
        with self.engine.begin() as conn:
            self.move(conn)
        self.assert_state(99, 1)

    def test_checkpoint_insert_failure(self):
        with self.engine.begin() as conn:
            execute = conn.execute
            def fail(statement, *args, **kwargs):
                if getattr(statement, 'is_insert', False) and getattr(
                    getattr(statement, 'table', None), 'name', None) == CHECKPOINTS.name:
                    raise RuntimeError('checkpoint failure')
                return execute(statement, *args, **kwargs)
            with patch.object(conn, 'execute', side_effect=fail):
                with self.assertRaisesRegex(RuntimeError, 'checkpoint failure'):
                    self.move(conn)
        self.assert_state(42, 0)

    def test_manifest_mismatch(self):
        with self.engine.begin() as conn:
            self.move(conn)
        with self.engine.begin() as conn:
            with self.assertRaisesRegex(WriteBarrierError, 'checkpoint_mismatch'):
                move_once(conn, self.mid, 42, 99,
                    coverage={**self.coverage, ('other','user_id'): 'move'})
        self.assert_state(99, 1)

    def test_changed_values_block_replay(self):
        with self.engine.begin() as conn:
            self.move(conn)
        with self.engine.begin() as conn:
            conn.execute(self.profile.update().values(game_tag='CHANGED'))
        with self.engine.begin() as conn:
            with self.assertRaisesRegex(WriteBarrierError, 'ownership_value_mismatch'):
                self.move(conn)
