"""Regression: a frozen identity's credentials cannot be mutated by auth."""
import tempfile
import unittest
from sqlalchemy import create_engine, select
from unittest.mock import patch
from party_android_store import AuthStore, PENDING, PASSWORDS, SESSIONS
from party_android_passwords import PasswordService, PasswordError
from party_android_recovery_barrier import freeze_writes
from party_android_recovery_proof import RecoveryProofs, PROOFS
from party_android_recovery import RecoveryError
from party_android_device_approval import DeviceApprovals, APPROVALS, DeviceApprovalError

class FrozenAuthTests(unittest.TestCase):
    def test_frozen_sessions_proofs_and_passwords_survive_background_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine=create_engine('sqlite:///'+tmp+'/auth.db')
            self.addCleanup(engine.dispose)
            PENDING.metadata.create_all(engine)
            now=[1000]
            store=AuthStore(engine,clock=lambda:now[0])
            service=PasswordService(store,lambda conn,uid:('', 'generation'))
            c,p,_=store.begin()
            store.claim(c,42,'generation')
            store.approve(c,42,'generation')
            token=store.exchange(c,p)[1]
            with patch('party_android_passwords.ITERATIONS',1000):
                login=service.configure(token,'correct horse battery')['login']
                c,p,_=store.begin()
                store.claim(c,42,'generation')
                store.approve(c,42,'generation')
                proofs=RecoveryProofs(store)
                proof=proofs.begin_verified(42,'generation')
                approvals=DeviceApprovals(store,b'x'*32)
                approvals.begin_verified(42,'generation','a'*64)
                with engine.begin() as conn:
                    freeze_writes(conn,'a'*32,42,99)
                self.assertEqual(store.exchange(c,p),('invalid',None,None))
                new,_,_=store.begin()
                self.assertIsNone(store.claim(new,42,'generation'))
                self.assertFalse(store.approve(c,42,'generation'))
                with self.assertRaises(PasswordError):
                    service.login(login,'correct horse battery')
                with self.assertRaises(PasswordError):
                    service.login(login,'wrong')
                with self.assertRaises(RecoveryError):
                    proofs.claim_from_telegram(proof['challenge'],777)
                with self.assertRaises(DeviceApprovalError):
                    approvals.begin_verified(42,'generation','b'*64)
                store.revoke(token)
                store.revoke_user(42)
                now[0]+=31*86400
                store.begin()
                proofs.begin_verified(777,'other')
                approvals.begin_verified(777,'other','b'*64)
                with engine.connect() as conn:
                    self.assertEqual(len(conn.execute(select(SESSIONS).where(SESSIONS.c.user_id==42)).all()),1)
                    self.assertEqual(len(conn.execute(select(PENDING).where(PENDING.c.user_id==42)).all()),1)
                    self.assertEqual(len(conn.execute(select(PROOFS).where(PROOFS.c.source_uid==42)).all()),1)
                    self.assertEqual(len(conn.execute(select(APPROVALS).where(APPROVALS.c.user_id==42)).all()),1)
                    self.assertEqual(conn.execute(select(PASSWORDS.c.failures).where(PASSWORDS.c.user_id==42)).scalar_one(),0)
