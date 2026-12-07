import base64
import tempfile
import unittest
from sqlalchemy import create_engine
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from party_android_store import AuthStore, PENDING
from party_android_device_keys import challenge_payload, DeviceKeyError
from party_android_trusted_devices import TrustedDevices
from party_android_device_approval import DeviceApprovals, DeviceApprovalError
from party_android_recovery_proof import RecoveryProofs
from party_android_recovery import RecoveryError

def enc(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')

def keypair():
    private=ec.generate_private_key(ec.SECP256R1())
    public=enc(private.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo))
    return private,public

class SecurityTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        engine=create_engine('sqlite:///'+tmp.name+'/security.db')
        self.addCleanup(engine.dispose)
        PENDING.metadata.create_all(engine)
        self.now=1000
        self.store=AuthStore(engine,clock=lambda:self.now)
        self.devices=TrustedDevices(self.store)
        self.approvals=DeviceApprovals(self.store,b's'*32)
        self.proofs=RecoveryProofs(self.store)

    def test_key_enrollment_login_replay_and_revocation(self):
        private,public=keypair()
        challenge=self.devices.begin_verified(42,'gen','enroll',public)
        def signature(ch):
            return enc(private.sign(challenge_payload(*(ch[k] for k in ('uid','generation','purpose','request_id','nonce','fingerprint'))),ec.ECDSA(hashes.SHA256())))
        with self.store._write() as conn:
            fingerprint=self.devices.consume_in_transaction(conn,42,'gen','enroll',challenge['request_id'],public,signature(challenge))
            self.assertEqual(self.devices.enroll_authorized_in_transaction(conn,42,'gen',public,'Phone'),fingerprint)
        login=self.devices.begin_verified(42,'gen','login',public)
        with self.store._write() as conn:
            with self.assertRaises(DeviceKeyError):
                self.devices.consume_in_transaction(conn,42,'gen','approve',login['request_id'],public,signature(login))
            self.devices.consume_in_transaction(conn,42,'gen','login',login['request_id'],public,signature(login))
        with self.store._write() as conn:
            with self.assertRaises(DeviceKeyError):
                self.devices.consume_in_transaction(conn,42,'gen','login',login['request_id'],public,signature(login))
            self.devices.revoke_authorized_in_transaction(conn,42,fingerprint)
        with self.assertRaises(DeviceKeyError):
            self.devices.begin_verified(42,'gen','login',public)

    def test_code_limit_and_single_use(self):
        new='a'*64
        old='b'*64
        rid=self.approvals.begin_verified(42,'gen',new)['request_id']
        code=self.approvals.issue_on_trusted_device(42,'gen',rid,old)
        wrong='000000' if code!='000000' else '111111'
        for _ in range(5):
            with self.assertRaises(DeviceApprovalError):
                self.approvals.verify_on_new_device(42,'gen',rid,new,wrong)
        with self.assertRaises(DeviceApprovalError):
            self.approvals.verify_on_new_device(42,'gen',rid,new,code)
        rid=self.approvals.begin_verified(42,'gen',new)['request_id']
        code=self.approvals.issue_on_trusted_device(42,'gen',rid,old)
        with self.assertRaises(DeviceApprovalError):
            self.approvals.verify_on_new_device(42,'gen',rid,'c'*64,code)
        self.assertTrue(self.approvals.verify_on_new_device(42,'gen',rid,new,code))
        with self.store._write() as conn:
            self.assertEqual(self.approvals.consume_in_transaction(conn,42,'gen',rid,new),old)
            with self.assertRaises(DeviceApprovalError):
                self.approvals.consume_in_transaction(conn,42,'gen',rid,new)

    def test_telegram_proof_requires_both_actors(self):
        proof=self.proofs.begin_verified(42,'gen')
        challenge=proof['challenge']
        with self.assertRaises(RecoveryError):
            self.proofs.claim_from_telegram(challenge,42)
        self.assertEqual(self.proofs.claim_from_telegram(challenge,43),proof['verification_code'])
        with self.assertRaises(RecoveryError):
            self.proofs.confirm_from_telegram(challenge,44)
        self.proofs.confirm_from_telegram(challenge,43)
        with self.store._write() as conn:
            with self.assertRaises(RecoveryError):
                self.proofs.consume_in_transaction(conn,42,'gen',challenge,'a'*43)
            self.assertEqual(self.proofs.consume_in_transaction(conn,42,'gen',challenge,proof['device_secret']),43)
            with self.assertRaises(RecoveryError):
                self.proofs.consume_in_transaction(conn,42,'gen',challenge,proof['device_secret'])
