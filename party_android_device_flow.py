"""Two-device code approval. Never grants access on password alone.

The requesting installation must first prove its new Android Keystore private
key, and a distinct already-trusted installation must sign the approval. A
correct six-digit code is not enough without a second fresh key signature.
"""
import os
import re
import secrets
import math
from sqlalchemy import select,insert,delete,func,update
from party_android_store import SESSIONS,SESSION_DEVICES,PAIR_SESSIONS,SESSION_TTL,digest
from party_android_device_login import DeviceLogin
from party_android_device_approval import DeviceApprovals,APPROVALS,APPROVAL_LABELS,DeviceApprovalError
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

    def limit_telegram_session(self,token,public_key):
        """Convert a Telegram session into a non-authenticating pairing token.

        First-time accounts retain the Telegram session for initial enrollment.
        The pairing token is not accepted by normal account APIs.
        """
        with self.store._write() as conn:
            uid,generation=self.login.passwords._session(conn,token)
            count=conn.scalar(select(func.count()).select_from(DEVICES).where(
                DEVICES.c.user_id==uid,DEVICES.c.generation==generation,DEVICES.c.revoked_at.is_(None)))
            if not count:
                return dict(status='approved',access_token=token,token_type='Bearer',expires_in=SESSION_TTL)
            _,fingerprint=load_public_key(public_key)
            self.store._prune(conn,self.store.clock())
            total=conn.scalar(select(func.count()).select_from(PAIR_SESSIONS))
            account=conn.scalar(select(func.count()).select_from(PAIR_SESSIONS).where(PAIR_SESSIONS.c.user_id==uid))
            if total>=1000 or account>=10:
                raise DeviceApprovalError('busy')
            pair=secrets.token_urlsafe(32)
            conn.execute(insert(PAIR_SESSIONS).values(token_hash=digest(pair),user_id=uid,generation=generation,
                fingerprint=fingerprint,expires=self.store.clock()+300))
            conn.execute(delete(SESSIONS).where(SESSIONS.c.token_hash==digest(token)))
            return dict(status='device_confirmation_required',pair_token=pair,expires_in=300)

    def begin_telegram_pair(self,pair_token,public_key):
        if not isinstance(pair_token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}',pair_token):
            raise DeviceApprovalError('request_inactive')
        _,fingerprint=load_public_key(public_key)
        with self.store._write() as conn:
            row=conn.execute(select(PAIR_SESSIONS).where(PAIR_SESSIONS.c.token_hash==digest(pair_token),
                PAIR_SESSIONS.c.expires>self.store.clock(),PAIR_SESSIONS.c.fingerprint==fingerprint)).mappings().first()
            if not row:
                raise DeviceApprovalError('request_inactive')
            uid,generation=row['user_id'],row['generation']
            reason,current=self.login.passwords.state(conn,uid)
            if reason or current!=generation:
                raise PasswordError('access_denied',403)
            known=conn.execute(select(DEVICES.c.fingerprint).where(DEVICES.c.user_id==uid,
                DEVICES.c.generation==generation,DEVICES.c.fingerprint==fingerprint,
                DEVICES.c.revoked_at.is_(None))).first()
            ch=self.login.devices.begin_in_transaction(conn,uid,generation,'login' if known else 'enroll',public_key)
            conn.execute(delete(PAIR_SESSIONS).where(PAIR_SESSIONS.c.token_hash==digest(pair_token)))
            ch['trusted']=bool(known)
            return ch

    def request_new(self,request_id,public_key,signature,label=None):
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
            result=self.approvals.begin_in_transaction(conn,uid,generation,fingerprint,label)
        # Wake delivery only after the approval transaction has committed.
        from party_android_collection_live import _lock, _subscribers
        with _lock: listeners=tuple(_subscribers)
        for loop,signal in listeners:
            try: loop.call_soon_threadsafe(signal.set)
            except RuntimeError: pass
        return dict(status='approval_required',request_id=result['request_id'],
                    expires_in=result['expires_in'])

    def pending(self,token):
        with self.store.engine.connect() as conn:
            uid,generation=self.login.passwords._session(conn,token)
            rows=conn.execute(select(APPROVALS,APPROVAL_LABELS.c.label).outerjoin(APPROVAL_LABELS,APPROVAL_LABELS.c.request_id==APPROVALS.c.request_id).where(APPROVALS.c.user_id==uid,
                APPROVALS.c.generation==generation,APPROVALS.c.expires_at>self.store.clock(),
                APPROVALS.c.state=='waiting').order_by(APPROVALS.c.expires_at.asc())).mappings().all()
            return dict(requests=[dict(request_id=r['request_id'],
                device_label=r['label'] or '',expires_at=r['expires_at'],expires_in=max(0,math.ceil(r['expires_at']-self.store.clock())),code_issued=bool(r['code_hash'])) for r in rows])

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

    def deny_request(self,token,request_id,approval_challenge_id,public_key,signature):
        with self.store._write() as conn:
            uid,generation=self.login.passwords._session(conn,token)
            fingerprint=self.login.devices.consume_in_transaction(
                conn,uid,generation,'approve',approval_challenge_id,public_key,signature)
            self.login.devices.require_trusted(conn,uid,generation,fingerprint)
            row=self.approvals._get(conn,request_id,uid,generation)
            if row['state'] not in ('waiting','verified') or row['device_key_hash']==fingerprint:
                raise DeviceApprovalError('request_inactive')
            conn.execute(update(APPROVALS).where(APPROVALS.c.request_id==request_id).values(state='denied'))
            return dict(status='denied',request_id=request_id)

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
        # Consume the signed proof even on an incorrect code. Each attempt
        # must demonstrate fresh possession of the requesting private key.
        with self.store._write() as conn:
            self.login.devices.consume_in_transaction(
                conn,uid,generation,'verify_code',proof_id,public_key,signature)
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
