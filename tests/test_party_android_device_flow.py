import base64
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine, select, func
from cryptography.hazmat.primitives import serialization,hashes
from cryptography.hazmat.primitives.asymmetric import ec
from party_android_store import AuthStore,PENDING,SESSIONS
from party_android_passwords import PasswordService,PasswordError
from party_android_device_flow import DeviceFlow
from party_android_device_approval import DeviceApprovalError, APPROVALS
from party_android_device_keys import challenge_payload,DeviceKeyError
from party_android_trusted_devices import TrustedDevices

def b64(data):
    return base64.urlsafe_b64encode(data).decode('ascii').rstrip('=')

def make_key():
    private=ec.generate_private_key(ec.SECP256R1())
    public=b64(private.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo))
    return private,public

def sign(ch,private):
    data=challenge_payload(*(ch[k] for k in ('uid','generation','purpose','request_id','nonce','fingerprint')))
    return b64(private.sign(data,ec.ECDSA(hashes.SHA256())))

class DeviceFlowTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        engine=create_engine('sqlite:///'+tmp.name+'/flow.db')
        self.addCleanup(engine.dispose)
        PENDING.metadata.create_all(engine)
        self.now=2000
        self.reason=''
        self.generation='gen'
        self.store=AuthStore(engine,clock=lambda:self.now)
        p=patch('party_android_passwords.ITERATIONS',1000)
        p.start()
        self.addCleanup(p.stop)
        self.passwords=PasswordService(self.store,lambda conn,uid:(self.reason,self.generation))
        self.flow=DeviceFlow(self.store,self.passwords,b'secure-secret'*4)
        c,p,_=self.store.begin()
        self.store.claim(c,42,'gen')
        self.store.approve(c,42,'gen')
        self.old_token=self.store.exchange(c,p)[1]
        self.login=self.passwords.configure(self.old_token,'correct horse battery')['login']
        self.old_private,self.old_public=make_key()
        self.new_private,self.new_public=make_key()
        with self.store._write() as conn:
            TrustedDevices(self.store).enroll_authorized_in_transaction(conn,42,'gen',self.old_public,'Old verified phone')

    def request(self):
        # A Telegram-authenticated session identifies the account; no password is needed.
        ch=self.flow.login.enroll_start(self.old_token,self.new_public)
        self.assertEqual(ch['purpose'],'enroll')
        return self.flow.request_new(ch['request_id'],self.new_public,sign(ch,self.new_private))

    def test_existing_trusted_device_prevents_unapproved_bootstrap(self):
        ch=self.flow.login.enroll_start(self.old_token,self.new_public)
        with self.assertRaisesRegex(DeviceKeyError,'untrusted_device'):
            self.flow.login.enroll_complete(self.old_token,ch['request_id'],self.new_public,sign(ch,self.new_private),'Unapproved phone')

    def test_telegram_new_device_has_no_account_session_before_old_code(self):
        c,p,_=self.store.begin()
        self.store.claim(c,42,'gen');self.store.approve(c,42,'gen')
        temporary=self.store.exchange(c,p)[1]
        limited=self.flow.limit_telegram_session(temporary,self.new_public)
        self.assertEqual(limited['status'],'device_confirmation_required')
        self.assertIsNone(self.store.identity(temporary))
        self.assertIsNone(self.store.identity(limited['pair_token']))
        challenge=self.flow.begin_telegram_pair(limited['pair_token'],self.new_public)
        self.assertFalse(challenge['trusted'])
        with self.assertRaises(DeviceApprovalError):
            self.flow.begin_telegram_pair(limited['pair_token'],self.new_public)
        request=self.flow.request_new(challenge['request_id'],self.new_public,sign(challenge,self.new_private))
        approve=self.flow.approval_challenge(self.old_token,self.old_public)
        code=self.flow.issue_code(self.old_token,request['request_id'],approve['request_id'],self.old_public,sign(approve,self.old_private))['code']
        proof=self.flow.new_code_challenge(request['request_id'],self.new_public)
        result=self.flow.finish_new(request['request_id'],code,proof['request_id'],self.new_public,sign(proof,self.new_private),'Second phone')
        self.assertEqual(self.store.identity(result['access_token'])[0],42)
        next_login=self.flow.login.start_trusted_without_password(42,self.new_public)
        self.assertEqual(next_login['purpose'],'login')

    def test_existing_trusted_phone_can_prove_key_after_telegram(self):
        c,p,_=self.store.begin()
        self.store.claim(c,42,'gen');self.store.approve(c,42,'gen')
        old_session=self.store.exchange(c,p)[1]
        limited=self.flow.limit_telegram_session(old_session,self.old_public)
        challenge=self.flow.begin_telegram_pair(limited['pair_token'],self.old_public)
        self.assertTrue(challenge['trusted'])
        result=self.flow.login.complete_trusted(challenge['request_id'],self.old_public,sign(challenge,self.old_private))
        self.assertEqual(self.store.identity(result['access_token'])[0],42)

    def test_pairing_requests_are_bounded_and_expire(self):
        for _ in range(10):
            c,p,_=self.store.begin();self.store.claim(c,42,'gen');self.store.approve(c,42,'gen')
            self.flow.limit_telegram_session(self.store.exchange(c,p)[1],self.new_public)
        c,p,_=self.store.begin();self.store.claim(c,42,'gen');self.store.approve(c,42,'gen')
        token=self.store.exchange(c,p)[1]
        with self.assertRaisesRegex(DeviceApprovalError,'busy'):
            self.flow.limit_telegram_session(token,self.new_public)
        self.now+=301
        c,p,_=self.store.begin();self.store.claim(c,42,'gen');self.store.approve(c,42,'gen')
        self.assertEqual(self.flow.limit_telegram_session(self.store.exchange(c,p)[1],self.new_public)['status'],'device_confirmation_required')

    def test_end_to_end_new_device_requires_old_key_and_code(self):
        initial=self.request()
        self.assertEqual(initial['status'],'approval_required')
        with self.store.engine.connect() as conn:
            before=conn.scalar(select(func.count()).select_from(SESSIONS))
        self.assertEqual(self.flow.pending(self.old_token)['requests'][0]['request_id'],initial['request_id'])
        challenge=self.flow.approval_challenge(self.old_token,self.old_public)
        with self.assertRaises(DeviceKeyError):
            self.flow.issue_code(self.old_token,initial['request_id'],challenge['request_id'],self.old_public,sign(challenge,self.new_private))
        result=self.flow.issue_code(self.old_token,initial['request_id'],challenge['request_id'],self.old_public,sign(challenge,self.old_private))
        self.assertEqual(len(result['code']),6)
        proof=self.flow.new_code_challenge(initial['request_id'],self.new_public)
        with self.assertRaises(DeviceKeyError):
            self.flow.finish_new(initial['request_id'],result['code'],proof['request_id'],self.new_public,sign(proof,self.old_private),'New phone')
        success=self.flow.finish_new(initial['request_id'],result['code'],proof['request_id'],self.new_public,sign(proof,self.new_private),'New phone')
        self.assertEqual(self.store.identity(success['access_token'])[0],42)
        with self.store.engine.connect() as conn:
            self.assertEqual(conn.scalar(select(func.count()).select_from(SESSIONS)),before+1)
        with self.assertRaises(DeviceApprovalError):
            self.flow.finish_new(initial['request_id'],result['code'],proof['request_id'],self.new_public,sign(proof,self.new_private),'New phone')
        trusted=self.flow.login.start(self.login,'correct horse battery',self.new_public)
        self.assertTrue(trusted['trusted'])
        self.assertEqual(trusted['purpose'],'login')

    def test_bad_code_attempts_are_committed(self):
        initial=self.request()
        challenge=self.flow.approval_challenge(self.old_token,self.old_public)
        correct=self.flow.issue_code(self.old_token,initial['request_id'],challenge['request_id'],self.old_public,sign(challenge,self.old_private))['code']
        wrong='111111' if correct!='111111' else '222222'
        for attempt in range(1,6):
            proof=self.flow.new_code_challenge(initial['request_id'],self.new_public)
            signature=sign(proof,self.new_private)
            with self.assertRaisesRegex(DeviceApprovalError,'invalid_code'):
                self.flow.finish_new(initial['request_id'],wrong,proof['request_id'],self.new_public,signature,'New phone')
            with self.assertRaisesRegex(DeviceKeyError,'challenge_inactive'):
                self.flow.finish_new(initial['request_id'],correct,proof['request_id'],self.new_public,signature,'New phone')
            with self.store.engine.connect() as conn:
                row=conn.execute(select(APPROVALS).where(
                    APPROVALS.c.request_id==initial['request_id'])).mappings().one()
                self.assertEqual(row['attempts'],attempt)
                self.assertEqual(row['state'],'blocked' if attempt==5 else 'waiting')
        with self.assertRaisesRegex(DeviceApprovalError,'request_inactive'):
            self.flow.new_code_challenge(initial['request_id'],self.new_public)

    def test_code_expiry_uses_remaining_request_lifetime(self):
        initial=self.request()
        self.now+=290
        challenge=self.flow.approval_challenge(self.old_token,self.old_public)
        result=self.flow.issue_code(self.old_token,initial['request_id'],challenge['request_id'],self.old_public,sign(challenge,self.old_private))
        self.assertEqual(result['expires_in'],10)
        self.now+=10
        with self.assertRaises(DeviceApprovalError):
            self.flow.new_code_challenge(initial['request_id'],self.new_public)

    def test_no_self_approval_when_only_new_key(self):
        initial=self.request()
        with self.assertRaises(DeviceKeyError):
            self.flow.approval_challenge(self.old_token,self.new_public)
        self.reason='blocked'
        with self.assertRaises(PasswordError):
            self.flow.new_code_challenge(initial['request_id'],self.new_public)

    def test_password_change_revokes_pending_device_request(self):
        initial=self.request()
        ch=self.flow.approval_challenge(self.old_token,self.old_public)
        rotated=self.passwords.configure(self.old_token,'a longer changed password','correct horse battery')
        self.assertTrue(rotated['configured'])
        with self.assertRaises(DeviceKeyError):
            self.flow.issue_code(self.old_token,initial['request_id'],ch['request_id'],self.old_public,sign(ch,self.old_private))
        with self.assertRaises(DeviceApprovalError):
            self.flow.new_code_challenge(initial['request_id'],self.new_public)
