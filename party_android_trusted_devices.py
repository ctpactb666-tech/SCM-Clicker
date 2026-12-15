"""Persistent trusted-device registry and single-use signed challenges.

Internal only. Enrollment requires independent authorization (existing trusted
device approval or verified recovery), not merely password possession.
"""
import secrets
from sqlalchemy import BigInteger, Column, Float, String, Table, select, insert, update, delete, func
from party_android_store import PENDING, frozen, unfrozen
from party_android_device_keys import load_public_key, verify_signature, challenge_payload, DeviceKeyError

TTL=120
MAX_DEVICES=20
MAX_CHALLENGES=1000

def install(metadata):
    devices=Table('party_android_trusted_devices',metadata,
        Column('user_id',BigInteger,primary_key=True,autoincrement=False),
        Column('fingerprint',String(64),primary_key=True),
        Column('public_key',String(256),nullable=False),
        Column('generation',String(64),nullable=False),
        Column('label',String(100),nullable=False),
        Column('created_at',Float,nullable=False),
        Column('last_seen',Float,nullable=False),
        Column('revoked_at',Float,nullable=True))
    challenges=Table('party_android_device_challenges',metadata,
        Column('request_id',String(32),primary_key=True),
        Column('user_id',BigInteger,nullable=False,index=True),
        Column('generation',String(64),nullable=False),
        Column('fingerprint',String(64),nullable=False),
        Column('purpose',String(16),nullable=False),
        Column('nonce',String(43),nullable=False),
        Column('expires_at',Float,nullable=False,index=True))
    return devices,challenges

DEVICES,CHALLENGES=install(PENDING.metadata)

class TrustedDevices:
    def __init__(self,store):
        self.store=store

    def begin_verified(self,uid,generation,purpose,encoded_key):
        """Caller verifies account/password or authenticated session first.
        Enroll and verify_code can challenge an unregistered key; other
        purposes require a current trusted key.
        """
        with self.store._write() as conn:
            return self.begin_in_transaction(conn,uid,generation,purpose,encoded_key)

    def begin_in_transaction(self,conn,uid,generation,purpose,encoded_key):
        """Use the caller's existing authentication transaction."""
        if frozen(conn, uid):
            raise DeviceKeyError('account_frozen')
        _,fingerprint=load_public_key(encoded_key)
        request_id=secrets.token_hex(16)
        nonce=secrets.token_urlsafe(32)
        challenge_payload(uid,generation,purpose,request_id,nonce,fingerprint)
        now=self.store.clock()
        conn.execute(delete(CHALLENGES).where(CHALLENGES.c.expires_at<=now, unfrozen(CHALLENGES.c.user_id)))
        if purpose not in ('enroll','verify_code'):
            self.require_trusted(conn,uid,generation,fingerprint)
        if conn.scalar(select(func.count()).select_from(CHALLENGES))>=MAX_CHALLENGES:
            raise DeviceKeyError('busy')
        conn.execute(insert(CHALLENGES).values(request_id=request_id,user_id=uid,
            generation=generation,fingerprint=fingerprint,purpose=purpose,nonce=nonce,expires_at=now+TTL))
        return dict(request_id=request_id,uid=uid,generation=generation,purpose=purpose,nonce=nonce,
                    fingerprint=fingerprint,expires_in=TTL)

    def require_trusted(self,conn,uid,generation,fingerprint):
        if frozen(conn, uid):
            raise DeviceKeyError('account_frozen')
        row=conn.execute(select(DEVICES).where(DEVICES.c.user_id==uid,
            DEVICES.c.fingerprint==fingerprint,DEVICES.c.generation==generation,
            DEVICES.c.revoked_at.is_(None))).mappings().first()
        if not row:
            raise DeviceKeyError('untrusted_device')
        return row

    def consume_in_transaction(self,conn,uid,generation,purpose,request_id,encoded_key,signature):
        """Hold AuthStore._write and recheck live account access before use.
        Perform the specific authorized action in the same transaction.
        """
        if frozen(conn, uid):
            raise DeviceKeyError('account_frozen')
        row=conn.execute(select(CHALLENGES).where(CHALLENGES.c.request_id==request_id,
            CHALLENGES.c.user_id==uid,CHALLENGES.c.generation==generation,
            CHALLENGES.c.purpose==purpose,CHALLENGES.c.expires_at>self.store.clock())).mappings().first()
        if not row:
            raise DeviceKeyError('challenge_inactive')
        fingerprint=row['fingerprint']
        if purpose not in ('enroll','verify_code'):
            trusted=self.require_trusted(conn,uid,generation,fingerprint)
            if trusted['public_key']!=encoded_key:
                raise DeviceKeyError('device_mismatch')
        verify_signature(encoded_key,signature,uid,generation,purpose,request_id,row['nonce'],fingerprint)
        consumed=conn.execute(delete(CHALLENGES).where(CHALLENGES.c.request_id==request_id)).rowcount
        if consumed != 1:
            raise DeviceKeyError('challenge_inactive')
        return fingerprint

    def enroll_authorized_in_transaction(self,conn,uid,generation,encoded_key,label):
        """Only after key proof and independent trusted enrollment approval."""
        if frozen(conn, uid):
            raise DeviceKeyError('account_frozen')
        _,fingerprint=load_public_key(encoded_key)
        if not isinstance(label,str) or not label.strip() or len(label)>100:
            raise DeviceKeyError('invalid_label')
        now=self.store.clock()
        existing=conn.execute(select(DEVICES).where(DEVICES.c.user_id==uid,
            DEVICES.c.fingerprint==fingerprint)).mappings().first()
        if existing and existing['revoked_at'] is None and existing['generation']==generation:
            return fingerprint
        count=conn.scalar(select(func.count()).select_from(DEVICES).where(
            DEVICES.c.user_id==uid,DEVICES.c.generation==generation,DEVICES.c.revoked_at.is_(None)))
        if count>=MAX_DEVICES:
            raise DeviceKeyError('device_limit')
        values=dict(public_key=encoded_key,generation=generation,label=label.strip(),
                    created_at=now,last_seen=now,revoked_at=None)
        if existing:
            conn.execute(update(DEVICES).where(DEVICES.c.user_id==uid,DEVICES.c.fingerprint==fingerprint).values(**values))
        else:
            conn.execute(insert(DEVICES).values(user_id=uid,fingerprint=fingerprint,**values))
        return fingerprint

    def revoke_authorized_in_transaction(self,conn,uid,fingerprint):
        """Caller authenticates the owner or authorized security administrator.
        Bound sessions and pending approvals must also be revoked by caller.
        """
        if frozen(conn, uid):
            raise DeviceKeyError('account_frozen')
        changed=conn.execute(update(DEVICES).where(DEVICES.c.user_id==uid,
            DEVICES.c.fingerprint==fingerprint,DEVICES.c.revoked_at.is_(None)).values(revoked_at=self.store.clock())).rowcount
        conn.execute(delete(CHALLENGES).where(CHALLENGES.c.user_id==uid,CHALLENGES.c.fingerprint==fingerprint))
        return changed==1
