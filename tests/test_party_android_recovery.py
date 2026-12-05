import tempfile
import unittest
from sqlalchemy import create_engine
from party_android_store import AuthStore, PENDING
from party_android_recovery import RecoveryStore, RecoveryError, WAIT_SECONDS, FINISH_WINDOW

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/recovery.db')
        self.addCleanup(self.engine.dispose)
        PENDING.metadata.create_all(self.engine)
        self.now=1000
        self.service=RecoveryStore(AuthStore(self.engine,clock=lambda:self.now))

    def test_server_deadline_and_expiry(self):
        self.assertEqual(self.service.status(42),{'state':'none'})
        created=self.service.begin_verified(42,43,'generation')
        self.assertEqual(created['remaining_seconds'],WAIT_SECONDS)
        self.assertEqual(created['state'],'waiting')
        self.now+=WAIT_SECONDS-1
        self.assertEqual(self.service.status(42)['remaining_seconds'],1)
        self.assertEqual(self.service.status(42)['state'],'waiting')
        self.now+=1
        self.assertEqual(self.service.status(42)['state'],'ready')
        self.assertEqual(self.service.status(42)['remaining_seconds'],0)
        self.now+=FINISH_WINDOW
        self.assertEqual(self.service.status(42)['state'],'expired')

    def test_conflicts_and_cancel(self):
        with self.assertRaisesRegex(RecoveryError,'invalid_target'):
            self.service.begin_verified(42,42,'generation')
        self.service.begin_verified(42,43,'generation')
        with self.assertRaisesRegex(RecoveryError,'recovery_pending'):
            self.service.begin_verified(42,44,'generation')
        with self.assertRaisesRegex(RecoveryError,'target_reserved'):
            self.service.begin_verified(44,43,'generation')
        self.assertTrue(self.service.cancel_verified(42))
        self.assertFalse(self.service.cancel_verified(42))
        self.now+=WAIT_SECONDS
        self.assertEqual(self.service.status(42)['state'],'cancelled')
        self.assertEqual(self.service.begin_verified(42,43,'generation')['remaining_seconds'],WAIT_SECONDS)

    def test_ready_request_still_cancellable(self):
        self.service.begin_verified(42,43,'generation')
        self.now+=WAIT_SECONDS
        self.assertTrue(self.service.cancel_verified(42))
        self.assertEqual(self.service.status(42)['state'],'cancelled')
