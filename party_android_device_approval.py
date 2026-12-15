"""Trusted-device approval codes. Internal foundation; not an authentication route.

Callers must authenticate the trusted device using proof of its registered
private key, freshly verify the password on the requesting device, and bind
both to the same account and credential generation. No sessions are issued here.
"""
import hashlib
import hmac
import secrets
from sqlalchemy import BigInteger, Column, Float, String, Table, select, insert, update, delete, func
from party_android_store import PENDING, frozen, unfrozen

TTL = 300
MAX_ATTEMPTS = 5
MAX_PENDING = 1000

def install(metadata):
    return Table('party_android_device_approval', metadata,
        Column('request_id', String(32), primary_key=True),
        Column('user_id', BigInteger, nullable=False, index=True),
        Column('generation', String(64), nullable=False),
        Column('device_key_hash', String(64), nullable=False),
        Column('code_hash', String(64), nullable=True),
        Column('issuer_key_hash', String(64), nullable=True),
        Column('expires_at', Float, nullable=False, index=True),
        Column('attempts', BigInteger, nullable=False),
        Column('state', String(16), nullable=False))

APPROVALS = install(PENDING.metadata)
# Optional display metadata; existing approval rows remain unchanged.
APPROVAL_LABELS = Table('party_android_device_approval_labels', PENDING.metadata,
    Column('request_id', String(32), primary_key=True),
    Column('label', String(100), nullable=False))

class DeviceApprovalError(Exception):
    pass

class DeviceApprovals:
    def __init__(self, store, secret):
        if not isinstance(secret, bytes) or len(secret)<32:
            raise ValueError('server secret must be at least 32 bytes')
        self.store=store
        self.secret=secret

    def _hash(self, request_id, code):
        return hmac.new(self.secret,(request_id+':'+code).encode('ascii'),hashlib.sha256).hexdigest()

    def begin_verified(self, uid, generation, device_key_hash):
        """Only after password verification and new-device key proof."""
        if type(uid) is not int or uid<=0 or not isinstance(generation,str):
            raise DeviceApprovalError('invalid_identity')
        if not isinstance(device_key_hash,str) or len(device_key_hash)!=64 or any(c not in '0123456789abcdef' for c in device_key_hash):
            raise DeviceApprovalError('invalid_device')
        with self.store._write() as conn:
            return self.begin_in_transaction(conn,uid,generation,device_key_hash)

    def begin_in_transaction(self,conn,uid,generation,device_key_hash,label=None):
        if type(uid) is not int or uid<=0 or not isinstance(generation,str):
            raise DeviceApprovalError('invalid_identity')
        if not isinstance(device_key_hash,str) or len(device_key_hash)!=64 or any(c not in '0123456789abcdef' for c in device_key_hash):
            raise DeviceApprovalError('invalid_device')
        if frozen(conn, uid):
            raise DeviceApprovalError('account_frozen')
        now=self.store.clock()
        conn.execute(delete(APPROVALS).where(APPROVALS.c.expires_at<=now, unfrozen(APPROVALS.c.user_id)))
        conn.execute(delete(APPROVALS).where(APPROVALS.c.user_id==uid,APPROVALS.c.device_key_hash==device_key_hash))
        conn.execute(delete(APPROVAL_LABELS).where(~APPROVAL_LABELS.c.request_id.in_(select(APPROVALS.c.request_id))))
        if conn.scalar(select(func.count()).select_from(APPROVALS))>=MAX_PENDING:
            raise DeviceApprovalError('busy')
        request_id=secrets.token_hex(16)
        conn.execute(insert(APPROVALS).values(request_id=request_id,user_id=uid,generation=generation,
            device_key_hash=device_key_hash,expires_at=now+TTL,attempts=0,state='waiting'))
        if isinstance(label,str):
            label=' '.join(''.join(c for c in label[:100] if c.isprintable()).split())
            if label:
                conn.execute(insert(APPROVAL_LABELS).values(request_id=request_id,label=label))
        return dict(request_id=request_id,expires_in=TTL)

    def issue_on_trusted_device(self, uid, generation, request_id, issuer_key_hash):
        """Caller MUST validate a trusted-device signature and fresh user presence."""
        with self.store._write() as conn:
            return self.issue_in_transaction(conn,uid,generation,request_id,issuer_key_hash)

    def issue_in_transaction(self,conn,uid,generation,request_id,issuer_key_hash):
        row=self._get(conn,request_id,uid,generation)
        if row['state']!='waiting' or row['code_hash'] is not None:
            raise DeviceApprovalError('request_inactive')
        if not isinstance(issuer_key_hash,str) or len(issuer_key_hash)!=64 or issuer_key_hash==row['device_key_hash']:
            raise DeviceApprovalError('invalid_issuer')
        code=f'{secrets.randbelow(1000000):06d}'
        conn.execute(update(APPROVALS).where(APPROVALS.c.request_id==request_id).values(
            code_hash=self._hash(request_id,code),issuer_key_hash=issuer_key_hash))
        return code

    def _get(self, conn, request_id, uid, generation):
        if frozen(conn, uid):
            raise DeviceApprovalError('account_frozen')
        row=conn.execute(select(APPROVALS).where(APPROVALS.c.request_id==request_id,
            APPROVALS.c.user_id==uid,APPROVALS.c.generation==generation,
            APPROVALS.c.expires_at>self.store.clock())).mappings().first()
        if row is None:
            raise DeviceApprovalError('request_inactive')
        return row

    def verify_on_new_device(self, uid, generation, request_id, device_key_hash, code):
        """Caller MUST prove possession of requesting device key and recheck access."""
        ok=False
        with self.store._write() as conn:
            row=self._get(conn,request_id,uid,generation)
            if row['state']!='waiting' or not row['code_hash'] or row['device_key_hash']!=device_key_hash:
                raise DeviceApprovalError('request_inactive')
            if row['attempts']>=MAX_ATTEMPTS:
                raise DeviceApprovalError('attempts_exhausted')
            ok=isinstance(code,str) and len(code)==6 and code.isascii() and code.isdigit() and hmac.compare_digest(row['code_hash'],self._hash(request_id,code))
            attempts=row['attempts']+1
            state='verified' if ok else ('blocked' if attempts>=MAX_ATTEMPTS else 'waiting')
            conn.execute(update(APPROVALS).where(APPROVALS.c.request_id==request_id).values(attempts=attempts,state=state))
        if not ok:
            raise DeviceApprovalError('invalid_code')
        return True

    def consume_in_transaction(self, conn, uid, generation, request_id, device_key_hash):
        """Recheck trusted issuer, account access and key proof before consuming.
        Register new device and create bound session atomically in same transaction.
        """
        row=self._get(conn,request_id,uid,generation)
        if row['state']!='verified' or row['device_key_hash']!=device_key_hash:
            raise DeviceApprovalError('request_inactive')
        conn.execute(delete(APPROVALS).where(APPROVALS.c.request_id==request_id))
        conn.execute(delete(APPROVAL_LABELS).where(APPROVAL_LABELS.c.request_id==request_id))
        return row['issuer_key_hash']

    def deny_on_trusted_device(self, uid, generation, request_id):
        """Caller must authenticate an existing trusted device."""
        with self.store._write() as conn:
            row=self._get(conn,request_id,uid,generation)
            if row['state'] not in ('waiting','verified'):
                raise DeviceApprovalError('request_inactive')
            conn.execute(update(APPROVALS).where(APPROVALS.c.request_id==request_id).values(state='denied'))
