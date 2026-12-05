import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine,select
from party_android_store import AuthStore,PENDING,SESSIONS
from party_android_passwords import PasswordService,PasswordError
from party_android_recovery import RecoveryStore,RecoveryError,WAIT_SECONDS,RECOVERY,AUDIT
from party_android_recovery_initiation import RecoveryInitiation

class RecoveryInitiationTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.engine=create_engine('sqlite:///'+temp.name+'/recovery_initiation.db')
        self.addCleanup(self.engine.dispose)
        PENDING.metadata.create_all(self.engine)
        self.now=1000
        self.reason=''
        self.generation='generation'
        self.identities={42:('My name','SCM_TAG')}
        self.store=AuthStore(self.engine,clock=lambda:self.now)
        hasher=patch('party_android_passwords.ITERATIONS',1000)
        hasher.start()
        self.addCleanup(hasher.stop)
        self.passwords=PasswordService(self.store,lambda conn,uid:(self.reason,self.generation))
        self.recovery=RecoveryStore(self.store,is_superadmin=lambda uid:uid==99,
            identity=lambda conn,uid:self.identities.get(uid),
            account_state=lambda conn,uid:(self.reason,self.generation))
        self.service=RecoveryInitiation(self.store,self.passwords,self.recovery)
        challenge,poll,_=self.store.begin()
        self.store.claim(challenge,42,self.generation)
        self.store.approve(challenge,42,self.generation)
        token=self.store.exchange(challenge,poll)[1]
        self.login=self.passwords.configure(token,'correct horse battery')['login']

    def test_password_then_target_telegram_creates_request_not_session(self):
        with self.engine.connect() as conn:
            before=len(conn.execute(select(SESSIONS)).all())
        with self.assertRaises(PasswordError):
            self.service.start(self.login,'wrong')
        challenge=self.service.start(self.login,'correct horse battery')
        self.assertNotIn('access_token',challenge)
        self.assertEqual(self.service.status(challenge['challenge'],challenge['device_secret'])['state'],'new')
        code=self.service.proofs.claim_from_telegram(challenge['challenge'],7777)
        self.assertEqual(code,challenge['verification_code'])
        self.service.proofs.confirm_from_telegram(challenge['challenge'],7777)
        self.assertTrue(self.service.status(challenge['challenge'],challenge['device_secret'])['target_confirmed'])
        submitted=self.service.submit_confirmed(challenge['challenge'],challenge['device_secret'])
        self.assertEqual(submitted['state'],'waiting')
        self.assertEqual(submitted['remaining_seconds'],WAIT_SECONDS)
        with self.engine.connect() as conn:
            self.assertEqual(len(conn.execute(select(SESSIONS)).all()),before)
            row=conn.execute(select(RECOVERY)).mappings().one()
            self.assertEqual(row['target_uid'],7777)
            self.assertEqual(row['original_tag'],'SCM_TAG')
            events=conn.execute(select(AUDIT)).mappings().all()
            self.assertEqual(len(events),1)
        with self.assertRaises(RecoveryError):
            self.service.submit_confirmed(challenge['challenge'],challenge['device_secret'])

    def test_no_registration_required_but_occupied_target_rejected(self):
        proof=self.service.start(self.login,'correct horse battery')
        self.service.proofs.claim_from_telegram(proof['challenge'],7777)
        self.service.proofs.confirm_from_telegram(proof['challenge'],7777)
        self.identities[7777]=('Other','TAG_2')
        with self.assertRaisesRegex(RecoveryError,'target_registered'):
            self.service.submit_confirmed(proof['challenge'],proof['device_secret'])
        del self.identities[7777]
        self.assertEqual(self.service.submit_confirmed(proof['challenge'],proof['device_secret'])['state'],'waiting')

    def test_expired_or_unconfirmed_proof_does_not_create_request(self):
        proof=self.service.start(self.login,'correct horse battery')
        with self.assertRaisesRegex(RecoveryError,'proof_inactive'):
            self.service.submit_confirmed(proof['challenge'],proof['device_secret'])
        self.service.proofs.claim_from_telegram(proof['challenge'],7777)
        with self.assertRaisesRegex(RecoveryError,'proof_inactive'):
            self.service.submit_confirmed(proof['challenge'],proof['device_secret'])
        self.now+=301
        with self.assertRaisesRegex(RecoveryError,'invalid_proof'):
            self.service.submit_confirmed(proof['challenge'],proof['device_secret'])
        self.assertEqual(self.recovery.status(42),{'state':'none'})

    def test_access_denial_after_confirmation_prevents_request(self):
        proof=self.service.start(self.login,'correct horse battery')
        self.service.proofs.claim_from_telegram(proof['challenge'],7777)
        self.service.proofs.confirm_from_telegram(proof['challenge'],7777)
        self.reason='blocked'
        with self.assertRaisesRegex(RecoveryError,'source_unavailable'):
            self.service.submit_confirmed(proof['challenge'],proof['device_secret'])
        self.assertEqual(self.recovery.status(42),{'state':'none'})
