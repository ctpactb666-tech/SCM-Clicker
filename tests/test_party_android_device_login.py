import base64
import tempfile
import unittest
from unittest.mock import patch
from sqlalchemy import create_engine, select, func
from cryptography.hazmat.primitives import serialization,hashes
from cryptography.hazmat.primitives.asymmetric import ec
from party_android_store import AuthStore, PENDING, SESSIONS
from party_android_passwords import PasswordService, PasswordError
from party_android_device_login import DeviceLogin, MAX_PASSWORDLESS_CHALLENGES_PER_KEY
from party_android_trusted_devices import TrustedDevices
from party_android_device_keys import DeviceKeyError, challenge_payload

def b64(data):
    return base64.urlsafe_b64encode(data).decode('ascii').rstrip('=')

class DeviceLoginTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine=create_engine('sqlite:///'+tmp.name+'/device_login.db')
        self.addCleanup(self.engine.dispose)
        PENDING.metadata.create_all(self.engine)
        self.now=1000
        self.reason=''
        self.generation='generation'
        self.store=AuthStore(self.engine,clock=lambda:self.now)
        self.service=PasswordService(self.store,lambda conn,uid:(self.reason,self.generation))
        self.bridge=DeviceLogin(self.store,self.service)
        patcher=patch('party_android_passwords.ITERATIONS',1000)
        patcher.start()
        self.addCleanup(patcher.stop)
        c,p,_=self.store.begin()
        self.store.claim(c,42,self.generation)
        self.store.approve(c,42,self.generation)
        token=self.store.exchange(c,p)[1]
        self.owner_token=token
        self.login=self.service.configure(token,'correct horse battery')['login']
        self.private=ec.generate_private_key(ec.SECP256R1())
        self.public=b64(self.private.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo))

    def sign(self,challenge,private=None):
        data=challenge_payload(*(challenge[x] for x in ('uid','generation','purpose','request_id','nonce','fingerprint')))
        return b64((private or self.private).sign(data,ec.ECDSA(hashes.SHA256())))

    def test_password_alone_does_not_create_new_session(self):
        with self.engine.connect() as conn:
            before=conn.scalar(select(func.count()).select_from(SESSIONS))
        result=self.bridge.start(self.login,'correct horse battery',self.public)
        self.assertFalse(result['trusted'])
        self.assertEqual(result['purpose'],'enroll')
        with self.assertRaises(DeviceKeyError):
            self.bridge.complete_trusted(result['request_id'],self.public,self.sign(result))
        with self.engine.connect() as conn:
            self.assertEqual(conn.scalar(select(func.count()).select_from(SESSIONS)),before)

    def test_passwordless_challenge_requires_existing_live_trusted_key(self):
        with self.assertRaisesRegex(DeviceKeyError,'untrusted_device'):
            self.bridge.start_trusted_without_password(42,self.public)
        with self.store._write() as conn:
            TrustedDevices(self.store).enroll_authorized_in_transaction(conn,42,self.generation,self.public,'Verified phone')
        challenge=self.bridge.start_trusted_without_password(42,self.public)
        with self.assertRaises(DeviceKeyError):
            self.bridge.complete_trusted(challenge['request_id'],self.public,self.sign(challenge,ec.generate_private_key(ec.SECP256R1())))
        self.reason='blocked'
        with self.assertRaises(PasswordError):
            self.bridge.complete_trusted(challenge['request_id'],self.public,self.sign(challenge))
        self.reason=''
        result=self.bridge.complete_trusted(challenge['request_id'],self.public,self.sign(challenge))
        self.assertEqual(self.store.identity(result['access_token'])[0],42)
        with self.assertRaises(DeviceKeyError):
            self.bridge.complete_trusted(challenge['request_id'],self.public,self.sign(challenge))

    def test_passwordless_challenges_are_bounded_and_expire(self):
        with self.store._write() as conn:
            TrustedDevices(self.store).enroll_authorized_in_transaction(conn,42,self.generation,self.public,'Verified phone')
        for _ in range(MAX_PASSWORDLESS_CHALLENGES_PER_KEY):
            self.bridge.start_trusted_without_password(42,self.public)
        with self.assertRaisesRegex(DeviceKeyError,'busy'):
            self.bridge.start_trusted_without_password(42,self.public)
        self.now+=121
        challenge=self.bridge.start_trusted_without_password(42,self.public)
        result=self.bridge.complete_trusted(challenge['request_id'],self.public,self.sign(challenge))
        self.assertEqual(self.store.identity(result['access_token'])[0],42)

    def test_revoking_device_closes_only_its_bound_sessions(self):
        with self.store._write() as conn:
            fingerprint=TrustedDevices(self.store).enroll_authorized_in_transaction(conn,42,self.generation,self.public,'Verified phone')
        challenge=self.bridge.start_trusted_without_password(42,self.public)
        session=self.bridge.complete_trusted(challenge['request_id'],self.public,self.sign(challenge))['access_token']
        other_private=ec.generate_private_key(ec.SECP256R1())
        other_public=b64(other_private.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo))
        with self.store._write() as conn:
            TrustedDevices(self.store).enroll_authorized_in_transaction(conn,42,self.generation,other_public,'Other phone')
        other_challenge=self.bridge.start_trusted_without_password(42,other_public)
        other_session=self.bridge.complete_trusted(other_challenge['request_id'],other_public,self.sign(other_challenge,other_private))['access_token']
        self.assertEqual(self.bridge.revoke_device(self.owner_token,fingerprint)['status'],'revoked')
        self.assertIsNone(self.store.identity(session))
        self.assertEqual(self.store.identity(other_session)[0],42)
        # Legacy unbound sessions cannot be attributed and are signed out too.
        self.assertIsNone(self.store.identity(self.owner_token))
        with self.assertRaisesRegex(DeviceKeyError,'untrusted_device'):
            self.bridge.start_trusted_without_password(42,self.public)

    def test_trusted_key_proof_binds_one_time_session(self):
        with self.store._write() as conn:
            TrustedDevices(self.store).enroll_authorized_in_transaction(conn,42,self.generation,self.public,'Verified phone')
        result=self.bridge.start(self.login,'correct horse battery',self.public)
        self.assertTrue(result['trusted'])
        self.assertEqual(result['purpose'],'login')
        wrong=ec.generate_private_key(ec.SECP256R1())
        with self.assertRaises(DeviceKeyError):
            self.bridge.complete_trusted(result['request_id'],self.public,self.sign(result,wrong))
        session=self.bridge.complete_trusted(result['request_id'],self.public,self.sign(result))
        self.assertEqual(self.store.identity(session['access_token'])[0],42)
        with self.assertRaises(DeviceKeyError):
            self.bridge.complete_trusted(result['request_id'],self.public,self.sign(result))
        next_challenge=self.bridge.start(self.login,'correct horse battery',self.public)
        self.reason='blocked'
        with self.assertRaises(PasswordError):
            self.bridge.complete_trusted(next_challenge['request_id'],self.public,self.sign(next_challenge))
        self.reason=''
        next_challenge=self.bridge.start(self.login,'correct horse battery',self.public)
        self.generation='changed'
        with self.assertRaises(PasswordError):
            self.bridge.complete_trusted(next_challenge['request_id'],self.public,self.sign(next_challenge))
