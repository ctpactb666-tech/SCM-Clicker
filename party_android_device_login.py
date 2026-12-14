"""Atomic completion of password-verified trusted-device login.

Rollout remains opt-in: existing login is retained until all native clients and
enrollment/recovery workflows are ready. No new device is trusted by password
alone. Every one-time proof is consumed in the same transaction as session issue.
"""
import secrets
from sqlalchemy import select, insert, delete, func
from party_android_store import SESSIONS, SESSION_DEVICES, SESSION_TTL, digest
from party_android_passwords import PasswordService, PasswordError
from party_android_device_keys import DeviceKeyError
from party_android_trusted_devices import TrustedDevices, DEVICES, CHALLENGES

# Bound outstanding unauthenticated proofs for one registered key. Otherwise
# someone who knows a public key could fill the shared challenge pool.
MAX_PASSWORDLESS_CHALLENGES_PER_KEY = 5

class DeviceLogin:
    def __init__(self,store,passwords=None):
        self.store=store
        self.passwords=passwords or PasswordService(store)
        self.devices=TrustedDevices(store)

    def start(self,login,password,public_key):
        """Return a signed challenge without a session or authorization."""
        from party_android_device_keys import load_public_key
        _,fingerprint=load_public_key(public_key)
        def after_password(conn,uid,generation,credential,now):
            existing=conn.execute(select(DEVICES.c.fingerprint).where(
                DEVICES.c.user_id==uid,DEVICES.c.generation==generation,
                DEVICES.c.fingerprint==fingerprint,DEVICES.c.revoked_at.is_(None))).first()
            purpose='login' if existing else 'enroll'
            challenge=self.devices.begin_in_transaction(conn,uid,generation,purpose,public_key)
            challenge['status']='challenge'
            challenge['trusted']=bool(existing)
            return challenge
        return self.passwords._login_verified(login,password,after_password)

    def start_trusted_without_password(self,uid,public_key):
        """Internal preparation: an existing trusted key may request a login proof.

        This never enrolls a key or issues a session. No public route should be
        enabled until rate limits, Android handling and app attestation are ready.
        """
        from party_android_device_keys import load_public_key
        if type(uid) is not int or not 0 < uid < 2**63:
            raise DeviceKeyError('untrusted_device')
        _,fingerprint=load_public_key(public_key)
        with self.store._write() as conn:
            reason,generation=self.passwords.state(conn,uid)
            if reason:
                raise DeviceKeyError('untrusted_device')
            self.devices.require_trusted(conn,uid,generation,fingerprint)
            outstanding=conn.scalar(select(func.count()).select_from(CHALLENGES).where(
                CHALLENGES.c.user_id==uid, CHALLENGES.c.generation==generation,
                CHALLENGES.c.fingerprint==fingerprint, CHALLENGES.c.purpose=='login',
                CHALLENGES.c.expires_at>self.store.clock()))
            if outstanding>=MAX_PASSWORDLESS_CHALLENGES_PER_KEY:
                raise DeviceKeyError('busy')
            result=self.devices.begin_in_transaction(conn,uid,generation,'login',public_key)
            result['status']='challenge'
            return result

    def complete_trusted(self,request_id,public_key,signature):
        """Known trusted key + password-verified challenge => bearer session."""
        with self.store._write() as conn:
            row=conn.execute(select(CHALLENGES).where(
                CHALLENGES.c.request_id==request_id,
                CHALLENGES.c.purpose=='login',
                CHALLENGES.c.expires_at>self.store.clock())).mappings().first()
            if not row:
                raise DeviceKeyError('challenge_inactive')
            uid,generation=row['user_id'],row['generation']
            reason,current=self.passwords.state(conn,uid)
            if reason or current!=generation:
                raise PasswordError('access_denied',403)
            fingerprint=self.devices.consume_in_transaction(conn,uid,generation,'login',request_id,public_key,signature)
            self.store._prune(conn,self.store.clock())
            if conn.scalar(select(func.count()).select_from(SESSIONS))>=self.store.max_sessions:
                raise PasswordError('busy',429)
            token=secrets.token_urlsafe(32)
            conn.execute(insert(SESSIONS).values(token_hash=digest(token),user_id=uid,
                generation=generation,expires=self.store.clock()+SESSION_TTL))
            conn.execute(insert(SESSION_DEVICES).values(token_hash=digest(token),user_id=uid,fingerprint=fingerprint))
            return dict(status='approved',access_token=token,token_type='Bearer',expires_in=SESSION_TTL,
                        device_fingerprint=fingerprint)

    def enroll_start(self,token,public_key):
        """Bootstrap key on an existing authenticated session.

        This is a migration-only path and must be disabled when strict device
        enforcement is enabled. It cannot grant an independent login session.
        """
        with self.store._write() as conn:
            uid,generation=self.passwords._session(conn,token)
            return self.devices.begin_in_transaction(conn,uid,generation,'enroll',public_key)

    def enroll_complete(self,token,request_id,public_key,signature,label):
        """Complete bootstrap only from the same existing account session."""
        from party_android_device_keys import load_public_key
        with self.store._write() as conn:
            uid,generation=self.passwords._session(conn,token)
            _,fingerprint=load_public_key(public_key)
            trusted=conn.scalar(select(func.count()).select_from(DEVICES).where(
                DEVICES.c.user_id==uid,DEVICES.c.generation==generation,DEVICES.c.revoked_at.is_(None)))
            if trusted:
                # An existing account may only bind its already trusted key.
                # A different key must complete the old-device approval flow.
                self.devices.require_trusted(conn,uid,generation,fingerprint)
            self.devices.consume_in_transaction(conn,uid,generation,'enroll',request_id,public_key,signature)
            fingerprint=self.devices.enroll_authorized_in_transaction(conn,uid,generation,public_key,label)
            conn.execute(delete(SESSION_DEVICES).where(SESSION_DEVICES.c.token_hash==digest(token)))
            conn.execute(insert(SESSION_DEVICES).values(token_hash=digest(token),user_id=uid,fingerprint=fingerprint))
            return dict(status='trusted',fingerprint=fingerprint)

    def list_devices(self,token):
        with self.store.engine.connect() as conn:
            uid,generation=self.passwords._session(conn,token)
            rows=conn.execute(select(DEVICES).where(
                DEVICES.c.user_id==uid,DEVICES.c.generation==generation,
                DEVICES.c.revoked_at.is_(None)).order_by(DEVICES.c.created_at.desc())).mappings().all()
            return dict(devices=[dict(fingerprint=r['fingerprint'],label=r['label'],
                created_at=r['created_at'],last_seen=r['last_seen']) for r in rows])

    def revoke_device(self,token,fingerprint):
        import re
        from sqlalchemy import or_
        from party_android_device_approval import APPROVALS
        if not isinstance(fingerprint,str) or not re.fullmatch(r'[0-9a-f]{64}',fingerprint):
            raise DeviceKeyError('invalid_device')
        with self.store._write() as conn:
            uid,generation=self.passwords._session(conn,token)
            self.devices.require_trusted(conn,uid,generation,fingerprint)
            hashes=select(SESSION_DEVICES.c.token_hash).where(
                SESSION_DEVICES.c.user_id==uid,SESSION_DEVICES.c.fingerprint==fingerprint)
            # Older versions did not associate sessions with a device. They
            # cannot be distinguished from the removed phone, so revoke them.
            bound=select(SESSION_DEVICES.c.token_hash).where(
                SESSION_DEVICES.c.user_id==uid,SESSION_DEVICES.c.token_hash==SESSIONS.c.token_hash).exists()
            conn.execute(delete(SESSIONS).where(SESSIONS.c.user_id==uid,or_(SESSIONS.c.token_hash.in_(hashes),~bound)))
            conn.execute(delete(SESSION_DEVICES).where(SESSION_DEVICES.c.user_id==uid,SESSION_DEVICES.c.fingerprint==fingerprint))
            conn.execute(delete(CHALLENGES).where(CHALLENGES.c.user_id==uid,CHALLENGES.c.fingerprint==fingerprint))
            conn.execute(delete(APPROVALS).where(APPROVALS.c.user_id==uid,or_(
                APPROVALS.c.device_key_hash==fingerprint,APPROVALS.c.issuer_key_hash==fingerprint)))
            self.devices.revoke_authorized_in_transaction(conn,uid,fingerprint)
            return dict(status='revoked')
