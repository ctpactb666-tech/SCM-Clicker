import unittest
from sqlalchemy import create_engine,MetaData,Table,Column,BigInteger,Integer,String,insert
from party_android_recovery_inventory import inspect_identity_bindings,MigrationPreflightError

class IdentityMigrationPreflightTests(unittest.TestCase):
    def setUp(self):
        self.engine=create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        meta=MetaData()
        self.participants=Table('participants',meta,
            Column('id',Integer,primary_key=True),Column('user_id',BigInteger,unique=True),
            Column('game_tag',String(50)))
        self.coins=Table('plus_points',meta,
            Column('id',Integer,primary_key=True),Column('receiver_id',BigInteger),
            Column('giver_id',BigInteger),Column('amount',Integer))
        self.game=Table('scm_poker_operations',meta,
            Column('id',Integer,primary_key=True),Column('user_id',BigInteger))
        meta.create_all(self.engine)
        with self.engine.begin() as conn:
            conn.execute(insert(self.participants).values(id=1,user_id=1234,game_tag='#ORIGINAL'))
            conn.execute(insert(self.coins).values(id=1,receiver_id=1234,giver_id=9911,amount=500))
            conn.execute(insert(self.game).values(id=1,user_id=1234))

    def test_inventory_read_only_and_marks_transfer_unavailable(self):
        with self.engine.begin() as conn:
            result=inspect_identity_bindings(conn,1234,5678)
            self.assertFalse(result['can_transfer'])
            found={(row['table'],row['column']) for row in result['bindings']}
            self.assertIn(('participants','user_id'),found)
            self.assertIn(('plus_points','receiver_id'),found)
            self.assertIn(('scm_poker_operations','user_id'),found)
            self.assertEqual(conn.execute(self.participants.select()).first().game_tag,'#ORIGINAL')
            self.assertEqual(conn.execute(self.coins.select()).first().amount,500)

    def test_detect_conflict_with_target_identity(self):
        with self.engine.begin() as conn:
            conn.execute(insert(self.coins).values(id=2,receiver_id=5678,giver_id=9911,amount=10))
            report=inspect_identity_bindings(conn,1234,5678)
            self.assertTrue(report['target_conflicts'])
            self.assertIn('New Telegram ID already occurs in account-linked data',report['blockers'])

    def test_migration_journal_is_immutable_and_not_a_target_conflict(self):
        meta=MetaData()
        journal=Table('party_android_identity_migration_journal',meta,
            Column('id',Integer,primary_key=True),Column('source_uid',BigInteger),Column('target_uid',BigInteger))
        meta.create_all(self.engine)
        with self.engine.begin() as conn:
            conn.execute(insert(journal).values(id=1,source_uid=1234,target_uid=5678))
            result=inspect_identity_bindings(conn,1234,5678)
            self.assertFalse(result['target_conflicts'])
            self.assertNotIn('party_android_identity_migration_journal', {r['table'] for r in result['bindings']})

    def test_reject_invalid_ids_and_missing_source(self):
        with self.engine.connect() as conn:
            for a,b in [(0,42),(42,42),(1234,-1),(1234,2**63),(True,42)]:
                with self.assertRaises(MigrationPreflightError):
                    inspect_identity_bindings(conn,a,b)
            with self.assertRaises(MigrationPreflightError) as err:
                inspect_identity_bindings(conn,9999,5678)
            self.assertEqual(str(err.exception),'source_profile_missing')
