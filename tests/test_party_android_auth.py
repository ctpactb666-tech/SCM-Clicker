import unittest
import tempfile
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import create_engine, select
from party_android_store import PENDING, SESSIONS, digest, SESSION_TTL
from unittest.mock import patch
import party_android_auth as auth
from party_android_auth import AuthStore

class AuthTests(unittest.TestCase):
    def setUp(self):
        self.t = 0
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.engine = create_engine("sqlite:///" + directory.name + "/auth.db")
        self.addCleanup(self.engine.dispose)
        PENDING.metadata.create_all(self.engine)
        self.s = AuthStore(self.engine, clock=lambda:self.t)
        self.c,self.p,self.code = self.s.begin()

    def test_two_secrets_and_one_time_exchange(self):
        self.assertNotEqual(self.c,self.p)
        self.assertEqual(self.s.exchange(self.c,self.p)[0],'pending')
        self.assertEqual(self.s.claim(self.c,42),self.code)
        self.assertFalse(self.s.approve(self.c,43))
        self.assertTrue(self.s.approve(self.c,42))
        self.assertEqual(self.s.exchange(self.c,'wrong')[0],'invalid')
        state,token,uid=self.s.exchange(self.c,self.p)
        self.assertEqual((state,uid),('approved',42))
        self.assertEqual(self.s.resolve(token),42)
        self.assertEqual(self.s.exchange(self.c,self.p)[0],'invalid')
        self.s.revoke(token)
        self.assertIsNone(self.s.resolve(token))

    def test_claim_cannot_be_taken_over(self):
        self.assertIsNotNone(self.s.claim(self.c,42))
        self.assertIsNone(self.s.claim(self.c,43))
        self.assertFalse(self.s.approve(self.c,43))

    def test_expiry(self):
        self.t=300
        self.assertIsNone(self.s.claim(self.c,42))
        self.assertEqual(self.s.exchange(self.c,self.p)[0],'invalid')

    def test_revoke_all(self):
        self.s.claim(self.c,42)
        self.s.approve(self.c,42)
        _,token,_=self.s.exchange(self.c,self.p)
        c,_,_=self.s.begin()
        self.s.claim(c,42)
        self.s.revoke_user(42)
        self.assertIsNone(self.s.resolve(token))
        self.assertFalse(self.s.approve(c,42))

    def test_bounded_queue(self):
        s=AuthStore(self.engine, clock=lambda:self.t, max_pending=1)
        with self.assertRaises(OverflowError): s.begin()

    def test_survives_reopen_and_token_is_hashed(self):
        self.s.claim(self.c,42,'epoch')
        other = AuthStore(self.engine, clock=lambda:self.t)
        self.assertTrue(other.approve(self.c,42,'epoch'))
        _, token, _ = other.exchange(self.c,self.p)
        self.assertEqual(self.s.identity(token),(42,'epoch',SESSION_TTL))
        with self.engine.connect() as conn:
            self.assertEqual(conn.scalar(select(SESSIONS.c.token_hash)),digest(token))
        self.t = SESSION_TTL
        self.assertIsNone(other.resolve(token))

    def test_concurrent_exchange_only_one_token(self):
        self.s.claim(self.c,42)
        self.s.approve(self.c,42)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _:AuthStore(self.engine,clock=lambda:self.t).exchange(self.c,self.p)[0],range(8)))
        self.assertEqual(results.count('approved'),1)
        self.assertEqual(results.count('invalid'),7)

    def test_generation_change_prevents_old_approval(self):
        self.s.claim(self.c,42,'old')
        self.assertFalse(self.s.approve(self.c,42,'new'))
        self.assertIsNone(self.s.claim(self.c,42,'new'))

    def test_session_invalid_after_ban_and_release(self):
        self.s.claim(self.c,42,'old')
        self.s.approve(self.c,42,'old')
        _, token, _ = self.s.exchange(self.c,self.p)
        with patch.object(auth,'store',self.s), patch.object(self.s,'identity_with_access',return_value=(42,'old',SESSION_TTL,'','new')):
            self.assertEqual(auth.validate(token),(None,'session_revoked',0))
        self.assertIsNone(self.s.resolve(token))

    def test_blocked_account_denied(self):
        self.s.claim(self.c,42,'old')
        self.s.approve(self.c,42,'old')
        _, token, _ = self.s.exchange(self.c,self.p)
        with patch.object(auth,'store',self.s), patch.object(self.s,'identity_with_access',return_value=(42,'old',SESSION_TTL,'blocked','old')):
            self.assertEqual(auth.validate(token),(None,'blocked',0))
        self.assertIsNone(self.s.resolve(token))
