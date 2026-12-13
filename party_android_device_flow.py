"""Two-device code approval. Never grants access on password alone.

The requesting installation must first prove its new Android Keystore private
key, and a distinct already-trusted installation must sign the approval. A
correct six-digit code is not enough without a second fresh key signature.
"""
import os
import re
import secrets
import math
from sqlalchemy import select,insert,func
from party_android_store import SESSIONS,SESSION_DEVICES,SESSION_TTL,digest
from party_android_device_login import DeviceLogin
from party_android_device_approval import DeviceApprovals,APPROVALS,DeviceApprovalError
from party_android_trusted_devices import DEVICES,CHALLENGES
from party_android_device_keys import load_public_key,verify_signature,DeviceKeyError
from party_android_passwords import PasswordError

def secret_from_env():
    value=os.getenv('SCM_DEVICE_CODE_SECRET','')
    # A stable high-entropy secret, configured privately on the server.
    if not re.fullmatch(r'[0-9a-f]{64}',value):
        raise DeviceApprovalError('not_configured')
    return bytes.fromhex(value)

class DeviceFlow:
    def __init__(self,store,passwords=None,secret=None):
        self.login=DeviceLogin(store,passwords)
        self.store=store
        self.approvals=DeviceApprovals(store,secret if secret is not None else secret_from_env())

    def request_new(self,request_id,public_key,signature):
        with self.store._write() as conn:
            challenge=conn.execute(select(CHALLENGES).where(
                CHALLENGES.c.request_id==request_id,CHALLENGES.c.purpose=='enroll',
                CHALLENGES.c.expires_at>self.store.clock())).mappings().first()
            if not challenge:
                raise DeviceKeyError('challenge_inactive')
            uid,generation=challenge['user_id'],challenge['generation']
            reason,current=self.login.passwords.state(conn,uid)
            if reason or current!=generation:
                raise PasswordError('access_denied',403)
            trusted_count=conn.scalar(select(func.count()).select_from(DEVICES).where(
                DEVICES.c.user_id==uid,DEVICES.c.generation==generation,DEVICES.c.revoked_at.is_(None)))
            if not trusted_count:
                raise DeviceApprovalError('no_trusted_device')
            fingerprint=self.login.devices.consume_in_transaction(
                conn,uid,generation,'enroll',request_id,public_key,signature)
            result=self.approvals.begin_in_transaction(conn,uid,generation,fingerprint)
            return dict(status='approval_required',request_id=result['request_id'],
                        expires_in=result['expires_in'])

    def pending(self,token):
        with self.store.engine.connect() as conn:
            uid,generation=self.login.passwords._session(conn,token)
            rows=conn.execute(select(APPROVALS).where(APPROVALS.c.user_id==uid,
                APPROVALS.c.generation==generation,APPROVALS.c.expires_at>self.store.clock(),
                APPROVALS.c.state=='waiting').order_by(APPROVALS.c.expires_at.asc())).mappings().all()
            return dict(requests=[dict(request_id=r['request_id'],
                expires_at=r['expires_at'],code_issued=bool(r['code_hash'])) for r in rows])

    def approval_challenge(self,token,public_key):
        with self.store._write() as conn:
            uid,generation=self.login.passwords._session(conn,token)
            return self.login.devices.begin_in_transaction(conn,uid,generation,'approve',public_key)

    def issue_code(self,token,request_id,approval_challenge_id,public_key,signature):
        with self.store._write() as conn:
            uid,generation=self.login.passwords._session(conn,token)
            fingerprint=self.login.devices.consume_in_transaction(
                conn,uid,generation,'approve',approval_challenge_id,public_key,signature)
            code=self.approvals.issue_in_transaction(conn,uid,generation,request_id,fingerprint)
            row=self.approvals._get(conn,request_id,uid,generation)
            return dict(code=code,expires_in=max(0,math.ceil(row['expires_at']-self.store.clock())))

    def new_code_challenge(self,request_id,public_key):
        _,fingerprint=load_public_key(public_key)
        with self.store._write() as conn:
            row=conn.execute(select(APPROVALS).where(APPROVALS.c.request_id==request_id,
                APPROVALS.c.device_key_hash==fingerprint,
                APPROVALS.c.expires_at>self.store.clock(),APPROVALS.c.state=='waiting')).mappings().first()
            if not row:
                raise DeviceApprovalError('request_inactive')
            reason,current=self.login.passwords.state(conn,row['user_id'])
            if reason or current!=row['generation']:
                raise PasswordError('access_denied',403)
            return self.login.devices.begin_in_transaction(
                conn,row['user_id'],row['generation'],'verify_code',public_key)

    def finish_new(self,request_id,code,proof_id,public_key,signature,label):
        _,fingerprint=load_public_key(public_key)
        # Failed attempts are committed even when the code is incorrect.
        with self.store.engine.connect() as conn:
            row=conn.execute(select(APPROVALS).where(APPROVALS.c.request_id==request_id,
                APPROVALS.c.device_key_hash==fingerprint,
                APPROVALS.c.expires_at>self.store.clock())).mappings().first()
            if not row:
                raise DeviceApprovalError('request_inactive')
            uid,generation=row['user_id'],row['generation']
            signed=conn.execute(select(CHALLENGES).where(
                CHALLENGES.c.request_id==proof_id,CHALLENGES.c.user_id==uid,
                CHALLENGES.c.generation==generation,CHALLENGES.c.fingerprint==fingerprint,
                CHALLENGES.c.purpose=='verify_code',
                CHALLENGES.c.expires_at>self.store.clock())).mappings().first()
            if signed is None:
                raise DeviceKeyError('challenge_inactive')
            verify_signature(public_key,signature,uid,generation,'verify_code',
                proof_id,signed['nonce'],fingerprint)
            if not isinstance(label,str) or not label.strip() or len(label)>100:
                raise DeviceKeyError('invalid_label')
        self.approvals.verify_on_new_device(uid,generation,request_id,fingerprint,code)
        with self.store._write() as conn:
            reason,current=self.login.passwords.state(conn,uid)
            if reason or current!=generation:
                raise PasswordError('access_denied',403)
            row=self.approvals._get(conn,request_id,uid,generation)
            issuer=row['issuer_key_hash']
            if not issuer or row['state']!='verified':
                raise DeviceApprovalError('request_inactive')
            self.login.devices.require_trusted(conn,uid,generation,issuer)
            self.login.devices.consume_in_transaction(
                conn,uid,generation,'verify_code',proof_id,public_key,signature)
            self.login.devices.enroll_authorized_in_transaction(conn,uid,generation,public_key,label)
            self.approvals.consume_in_transaction(conn,uid,generation,request_id,fingerprint)
            self.store._prune(conn,self.store.clock())
            if conn.scalar(select(func.count()).select_from(SESSIONS))>=self.store.max_sessions:
                raise PasswordError('busy',429)
            token=secrets.token_urlsafe(32)
            conn.execute(insert(SESSIONS).values(token_hash=digest(token),user_id=uid,
                generation=generation,expires=self.store.clock()+SESSION_TTL))
            conn.execute(insert(SESSION_DEVICES).values(token_hash=digest(token),user_id=uid,fingerprint=fingerprint))
            return dict(status='approved',access_token=token,token_type='Bearer',expires_in=SESSION_TTL)
