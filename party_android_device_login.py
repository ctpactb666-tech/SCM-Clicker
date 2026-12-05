"""Atomic completion of password-verified trusted-device login.

Rollout remains opt-in: existing login is retained until all native clients and
enrollment/recovery workflows are ready. No new device is trusted by password
alone. Every one-time proof is consumed in the same transaction as session issue.
"""
import secrets
from sqlalchemy import select, insert, func
from party_android_store import SESSIONS, SESSION_TTL, digest
from party_android_passwords import PasswordService, PasswordError
from party_android_device_keys import DeviceKeyError
from party_android_trusted_devices import TrustedDevices, DEVICES, CHALLENGES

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
            return dict(status='approved',access_token=token,token_type='Bearer',expires_in=SESSION_TTL,
                        device_fingerprint=fingerprint)
