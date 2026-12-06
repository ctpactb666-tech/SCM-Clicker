import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import create_engine,select
from party_android_store import AuthStore,PENDING
from party_android_recovery import RecoveryStore,WAIT_SECONDS
from party_android_recovery_journal import JOURNAL,EVENTS,MigrationJournal,MigrationJournalError

class MigrationJournalTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.engine=create_engine('sqlite:///'+temp.name+'/journal.db')
        self.addCleanup(self.engine.dispose)
        PENDING.metadata.create_all(self.engine)
        self.time=1000
        self.store=AuthStore(self.engine,clock=lambda:self.time)
        identities={42:('Owner','GAME_TAG'),44:('Second','SECOND_TAG')}
        self.recovery=RecoveryStore(self.store,is_superadmin=lambda uid:uid==99,
            identity=lambda conn,uid:identities.get(uid),
            account_state=lambda conn,uid:('', 'generation'))
        self.journal=MigrationJournal(self.store)

    def test_waiting_request_cannot_reserve(self):
        request=self.recovery.begin_verified(42,43,'generation')
        with self.assertRaisesRegex(MigrationJournalError,'request_not_ready'):
            self.journal.reserve_ready_request(request['request_id'])
        with self.engine.connect() as conn:
            self.assertEqual(len(conn.execute(select(JOURNAL)).all()),0)

    def test_ready_reservation_is_durable_and_idempotent(self):
        request=self.recovery.begin_verified(42,43,'generation')
        self.time+=WAIT_SECONDS
        first=self.journal.reserve_ready_request(request['request_id'])
        second=self.journal.reserve_ready_request(request['request_id'])
        self.assertEqual(first,second)
        self.assertFalse(first['transfer_performed'])
        self.assertFalse(first['release_allowed'])
        self.assertEqual(self.journal.status(first['migration_id']),first)
        with self.engine.connect() as conn:
            self.assertEqual(len(conn.execute(select(JOURNAL)).all()),1)
            self.assertEqual(len(conn.execute(select(EVENTS)).all()),1)

    def test_parallel_reservations_cannot_duplicate(self):
        request=self.recovery.begin_verified(42,43,'generation')
        self.recovery.admin_decide(99,request['request_id'],'approve')
        with ThreadPoolExecutor(max_workers=2) as pool:
            rows=list(pool.map(self.journal.reserve_ready_request,[request['request_id']]*2))
        self.assertEqual(rows[0]['migration_id'],rows[1]['migration_id'])
        with self.engine.connect() as conn:
            self.assertEqual(len(conn.execute(select(EVENTS)).all()),1)

    def test_invalid_and_cancelled_requests(self):
        with self.assertRaisesRegex(MigrationJournalError,'invalid_request'):
            self.journal.reserve_ready_request('bad')
        request=self.recovery.begin_verified(42,43,'generation')
        self.recovery.cancel_verified(42)
        with self.assertRaisesRegex(MigrationJournalError,'request_not_ready'):
            self.journal.reserve_ready_request(request['request_id'])

    def test_journal_never_changes_user_or_account_data(self):
        request=self.recovery.begin_verified(42,43,'generation')
        self.time+=WAIT_SECONDS
        result=self.journal.reserve_ready_request(request['request_id'])
        self.assertEqual(result['state'],'reserved')
        self.assertEqual(self.recovery.status(42)['state'],'ready')
        self.assertFalse(result['transfer_performed'])
