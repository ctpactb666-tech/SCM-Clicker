import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from sqlalchemy import (create_engine, MetaData, Table, Column, Integer,
                        BigInteger, String, Text, insert, select)
from party_android_recovery_transfer import (
    transfer_bound_columns_in_transaction, IdentityTransferBlocked
)

class TransferBindingsTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.engine=create_engine('sqlite:///'+temp.name+'/transfer.db')
        self.addCleanup(self.engine.dispose)
        meta=MetaData()
        self.participants=Table('participants',meta,
            Column('id',Integer,primary_key=True),
            Column('user_id',BigInteger,unique=True),
            Column('game_tag',String(50)))
        self.coins=Table('plus_points',meta,
            Column('id',Integer,primary_key=True),
            Column('receiver_id',BigInteger),
            Column('giver_id',BigInteger),
            Column('amount',Integer))
        self.settings=Table('settings',meta,
            Column('id',Integer,primary_key=True),
            Column('key',String(100)),Column('value',String(100)))
        self.poker=Table('scm_poker_tables',meta,
            Column('id',Integer,primary_key=True),Column('state',Text))
        meta.create_all(self.engine)
        with self.engine.begin() as conn:
            conn.execute(insert(self.participants).values(id=1,user_id=42,game_tag='ORIGINAL_TAG'))
            conn.execute(insert(self.coins),[
                {'id':1,'receiver_id':42,'giver_id':91,'amount':500},
                {'id':2,'receiver_id':91,'giver_id':42,'amount':30},
            ])
            conn.execute(insert(self.poker).values(id=1,state='{"seats":[],"hand":null}'))
        self.coverage={
            ('participants','user_id'):'move',
            ('plus_points','receiver_id'):'move',
            ('plus_points','giver_id'):'move',
        }

    def test_move_all_reviewed_relational_columns_atomically(self):
        with self.engine.begin() as conn:
            summary=transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)
            self.assertEqual(summary['rows_updated'],3)
        with self.engine.connect() as conn:
            row=conn.execute(select(self.participants)).one()
            self.assertEqual(row.user_id,99)
            self.assertEqual(row.game_tag,'ORIGINAL_TAG')
            rows=conn.execute(select(self.coins).order_by(self.coins.c.id)).all()
            self.assertEqual(rows[0].receiver_id,99)
            self.assertEqual(rows[1].giver_id,99)
            self.assertEqual(rows[0].amount,500)

    def test_missing_coverage_rolls_back_without_changes(self):
        with self.engine.begin() as conn:
            with self.assertRaisesRegex(IdentityTransferBlocked,'coverage_mismatch'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage={
                    ('participants','user_id'):'move'})
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(self.participants.c.user_id)).scalar_one(),42)

    def test_partial_updates_rollback_even_if_caller_catches_error(self):
        with self.engine.begin() as conn:
            execute=conn.execute
            def failing_execute(statement,*args,**kwargs):
                if getattr(getattr(statement,'table',None),'name',None)=='plus_points' and getattr(statement,'is_update',False):
                    raise RuntimeError('simulated update failure')
                return execute(statement,*args,**kwargs)
            with patch.object(conn,'execute',side_effect=failing_execute):
                with self.assertRaisesRegex(RuntimeError,'simulated update failure'):
                    transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(self.participants.c.user_id)).scalar_one(),42)
            self.assertEqual(conn.execute(select(self.coins.c.receiver_id).where(self.coins.c.id==1)).scalar_one(),42)

    def test_outer_transaction_rollback_reverts_successful_transfer(self):
        with self.assertRaisesRegex(RuntimeError,'outer failure'):
            with self.engine.begin() as conn:
                transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)
                raise RuntimeError('outer failure')
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(self.participants.c.user_id)).scalar_one(),42)

    def test_parallel_transfers_only_one_succeeds(self):
        from party_android_store import AuthStore
        def move(_):
            try:
                with AuthStore(self.engine)._write() as conn:
                    transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)
                return 'moved'
            except IdentityTransferBlocked:
                return 'blocked'
            except ValueError as exc:
                if str(exc)=='source_profile_missing':
                    return 'blocked'
                raise
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(move,range(2))),['moved','blocked'])
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(self.participants.c.user_id)).scalar_one(),99)

    def test_reject_occupied_target_and_preserve_both(self):
        with self.engine.begin() as conn:
            conn.execute(insert(self.coins).values(id=3,receiver_id=99,giver_id=88,amount=10))
            with self.assertRaisesRegex(IdentityTransferBlocked,'target_occupied'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(self.participants.c.user_id)).scalar_one(),42)

    def test_reject_live_poker_stakes(self):
        with self.engine.begin() as conn:
            conn.execute(self.poker.update().values(state='{"seats":[{"uid":42,"stack":200}]}'))
            with self.assertRaisesRegex(IdentityTransferBlocked,'active_poker_state'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)

    def test_poker_json_spacing_and_string_user_id_blocks_transfer(self):
        with self.engine.begin() as conn:
            conn.execute(self.poker.update().values(state='{"seats":[{"uid" : "42","stack":200}]}'))
            with self.assertRaisesRegex(IdentityTransferBlocked,'active_poker_state'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)

    def test_unknown_poker_json_blocks_transfer(self):
        with self.engine.begin() as conn:
            conn.execute(self.poker.update().values(state='{broken json'))
            with self.assertRaisesRegex(IdentityTransferBlocked,'active_poker_state'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)

    def test_poker_history_json_reference_blocks_transfer(self):
        meta=MetaData()
        hands=Table('scm_poker_hands',meta,Column('id',Integer,primary_key=True),Column('result',Text))
        meta.create_all(self.engine)
        with self.engine.begin() as conn:
            conn.execute(insert(hands).values(id=1,result='{"winners": [{"uid": 42}]}'))
            with self.assertRaisesRegex(IdentityTransferBlocked,'poker_history_state'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)

    def test_reject_unmigrated_settings_keys(self):
        with self.engine.begin() as conn:
            conn.execute(insert(self.settings).values(id=1,key='manual_sanction_at:42',value='1000'))
            with self.assertRaisesRegex(IdentityTransferBlocked,'identity_settings_keys'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)

    def test_reject_settings_keys_with_identity_in_middle(self):
        with self.engine.begin() as conn:
            conn.execute(insert(self.settings).values(id=1,key='guest_limit:42:week',value='1'))
            with self.assertRaisesRegex(IdentityTransferBlocked,'identity_settings_keys'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)

    def test_unknown_numeric_account_reference_blocks_transfer(self):
        meta=MetaData()
        unexpected=Table('new_game_rewards',meta,
            Column('id',Integer,primary_key=True),
            Column('winner_id',BigInteger))
        meta.create_all(self.engine)
        with self.engine.begin() as conn:
            conn.execute(insert(unexpected).values(id=1,winner_id=42))
            with self.assertRaisesRegex(IdentityTransferBlocked,'unreviewed_id_columns'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(self.participants.c.user_id)).scalar_one(),42)

    def test_invalid_manifest_is_rejected(self):
        with self.engine.begin() as conn:
            with self.assertRaisesRegex(IdentityTransferBlocked,'non_move_policy_unsupported'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage={
                    **self.coverage,('some','table'):'skip'})

    def test_nonstandard_city_ownership_is_not_silently_ignored(self):
        for table_name, column in (
                ('scm_city_boxing','p1'), ('scm_city_world_vehicle','owner'),
                ('scm_city_world_drops','claimed_by')):
            with self.subTest(table=table_name):
                table = Table(table_name, MetaData(), Column('id', Integer, primary_key=True),
                              Column(column, BigInteger))
                table.metadata.create_all(self.engine)
                with self.engine.begin() as conn:
                    conn.execute(insert(table).values(id=1, **{column:42}))
                    with self.assertRaisesRegex(IdentityTransferBlocked,'unreviewed_id_columns'):
                        transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)
                table.drop(self.engine)

    def test_city_scene_or_nested_identity_blocks_transfer(self):
        players = Table('scm_city_players', MetaData(),
            Column('user_id',BigInteger,primary_key=True),
            Column('scene',String(80)), Column('state',Text))
        players.metadata.create_all(self.engine)
        with self.engine.begin() as conn:
            conn.execute(insert(players).values(user_id=777,scene='home_42',state='{}'))
            with self.assertRaisesRegex(IdentityTransferBlocked,'city_identity_state'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)
            conn.execute(players.update().values(scene='city',state='{"invite":{"host":99}}'))
            with self.assertRaisesRegex(IdentityTransferBlocked,'city_identity_state'):
                transfer_bound_columns_in_transaction(conn,42,99,coverage=self.coverage)
            self.assertEqual(conn.execute(select(self.participants.c.user_id)).scalar_one(),42)
