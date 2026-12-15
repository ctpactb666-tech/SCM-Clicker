import unittest
import json
from sqlalchemy import create_engine, MetaData, Table, Column, BigInteger, String, select, insert
from unittest.mock import patch
from party_android_recovery_barrier import BARRIERS, freeze_writes, WriteBarrierError
from party_android_recovery_checkpoint import CHECKPOINTS, move_once
from party_android_recovery_transfer import IdentityTransferBlocked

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

    def test_financial_rows_preserved_on_move_and_replay(self):
        ledger = Table('migration_test_ledger', MetaData(),
            Column('id', BigInteger, primary_key=True),
            Column('user_id', BigInteger, nullable=False),
            Column('amount', BigInteger, nullable=False))
        ledger.metadata.create_all(self.engine)
        self.coverage[('migration_test_ledger', 'user_id')] = 'move'
        with self.engine.begin() as conn:
            conn.execute(insert(ledger), [
                {'id': 1, 'user_id': 42, 'amount': 9000},
                {'id': 2, 'user_id': 42, 'amount': -42}])
        with self.assertRaises(RuntimeError):
            with self.engine.begin() as conn:
                self.move(conn)
                raise RuntimeError('interrupted')
        with self.engine.begin() as conn:
            self.assertEqual(conn.execute(select(ledger).order_by(ledger.c.id)).all(),
                             [(1, 42, 9000), (2, 42, -42)])
            first = self.move(conn)
        with self.engine.begin() as conn:
            self.assertEqual(first, self.move(conn))
            self.assertEqual(conn.execute(select(ledger).order_by(ledger.c.id)).all(),
                             [(1, 99, 9000), (2, 99, -42)])
        self.assert_state(99, 1)

    def test_corrupt_checkpoint_total_blocks_replay(self):
        with self.engine.begin() as conn:
            result = self.move(conn)
            result['rows_updated'] += 1
            conn.execute(CHECKPOINTS.update().values(result=json.dumps(result)))
        with self.engine.begin() as conn:
            with self.assertRaisesRegex(WriteBarrierError, 'checkpoint_mismatch'):
                self.move(conn)
        self.assert_state(99, 1)

    def test_identity_settings_block_without_partial_financial_move(self):
        settings = Table('settings', MetaData(),
            Column('key', String(100), primary_key=True),
            Column('value', String(100)))
        settings.metadata.create_all(self.engine)
        with self.engine.begin() as conn:
            conn.execute(insert(settings).values(
                key='primary_receipt_token:42', value='receipt-token'))
        with self.engine.begin() as conn:
            with self.assertRaisesRegex(IdentityTransferBlocked, 'identity_settings_keys'):
                self.move(conn)
            self.assertEqual(conn.execute(select(settings)).all(),
                             [('primary_receipt_token:42', 'receipt-token')])
        self.assert_state(42, 0)
