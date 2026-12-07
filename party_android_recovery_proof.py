"""Short-lived proof of possession of a NEW Telegram account.

Internal component only: no HTTP endpoint or bot handler is enabled here.
An authenticated source must initiate the challenge, the Telegram bot must
supply the target actor from a genuine private update, and the initiating
device must present its separate secret to consume the proof.
"""
import hmac
import re
import secrets
from sqlalchemy import BigInteger, Column, Float, String, Table, select, insert, update, delete, func
from party_android_store import PENDING, digest, frozen, unfrozen
from party_android_recovery import RecoveryError

TTL = 300
MAX_PENDING = 1000
CHALLENGE = re.compile(r'[A-Za-z0-9_-]{32}\Z')
SECRET = re.compile(r'[A-Za-z0-9_-]{43}\Z')

def install(metadata):
    return Table('party_android_recovery_proofs', metadata,
        Column('challenge', String(32), primary_key=True),
        Column('proof_hash', String(64), nullable=False),
        Column('code', String(6), nullable=False),
        Column('source_uid', BigInteger, nullable=False, unique=True),
        Column('generation', String(64), nullable=False),
        Column('target_uid', BigInteger, nullable=True),
        Column('expires_at', Float, nullable=False, index=True),
        Column('state', String(16), nullable=False))

PROOFS = install(PENDING.metadata)

class RecoveryProofs:
    def __init__(self, store):
        self.store = store

    def begin_verified(self, source_uid, generation):
        """Caller must freshly verify the source password and account access."""
        if type(source_uid) is not int or source_uid <= 0 or not isinstance(generation,str):
            raise RecoveryError('invalid_source')
        with self.store._write() as conn:
            return self.begin_in_transaction(conn,source_uid,generation)

    def begin_in_transaction(self,conn,source_uid,generation):
        if type(source_uid) is not int or source_uid <= 0 or not isinstance(generation,str):
            raise RecoveryError('invalid_source')
        if frozen(conn, source_uid):
            raise RecoveryError('source_unavailable')
        now = self.store.clock()
        conn.execute(delete(PROOFS).where(PROOFS.c.expires_at <= now,
            unfrozen(PROOFS.c.source_uid), unfrozen(PROOFS.c.target_uid)))
        conn.execute(delete(PROOFS).where(PROOFS.c.source_uid == source_uid))
        if conn.scalar(select(func.count()).select_from(PROOFS)) >= MAX_PENDING:
            raise RecoveryError('busy')
        challenge = secrets.token_urlsafe(24)
        proof = secrets.token_urlsafe(32)
        code = f'{secrets.randbelow(1000000):06d}'
        conn.execute(insert(PROOFS).values(challenge=challenge, proof_hash=digest(proof),
            code=code, source_uid=source_uid, generation=generation,
            expires_at=now+TTL, state='new'))
        return dict(challenge=challenge, device_secret=proof, verification_code=code, expires_in=TTL)

    def claim_from_telegram(self, challenge, target_uid):
        """Only for an actor ID from an authenticated private Telegram update."""
        if not isinstance(challenge,str) or not CHALLENGE.fullmatch(challenge) or type(target_uid) is not int or target_uid <= 0:
            raise RecoveryError('invalid_target')
        with self.store._write() as conn:
            row = self._get(conn, challenge)
            if frozen(conn, row['source_uid']) or frozen(conn, target_uid):
                raise RecoveryError('proof_inactive')
            if row['source_uid']==target_uid:
                raise RecoveryError('invalid_target')
            if row['state'] not in ('new','claimed') or row['target_uid'] not in (None,target_uid):
                raise RecoveryError('proof_inactive')
            conn.execute(update(PROOFS).where(PROOFS.c.challenge==challenge).values(target_uid=target_uid,state='claimed'))
            return row['code']

    def confirm_from_telegram(self, challenge, target_uid):
        """Separate explicit confirmation from the same private Telegram actor."""
        with self.store._write() as conn:
            row = self._get(conn, challenge)
            if frozen(conn, row['source_uid']) or frozen(conn, target_uid) or row['state']!='claimed' or row['target_uid']!=target_uid:
                raise RecoveryError('proof_inactive')
            conn.execute(update(PROOFS).where(PROOFS.c.challenge==challenge).values(state='confirmed'))

    def _get(self, conn, challenge):
        if not isinstance(challenge,str) or not CHALLENGE.fullmatch(challenge):
            raise RecoveryError('invalid_proof')
        row=conn.execute(select(PROOFS).where(PROOFS.c.challenge==challenge,
            PROOFS.c.expires_at>self.store.clock())).mappings().first()
        if row is None:
            raise RecoveryError('invalid_proof')
        return row

    def consume_in_transaction(self, conn, source_uid, generation, challenge, device_secret):
        """Caller MUST hold AuthStore._write(), recheck current credentials,
        target eligibility and create recovery in this SAME transaction.
        Rollback restores the proof if recovery creation fails.
        """
        row = self._get(conn, challenge)
        if (row['source_uid']!=source_uid or row['generation']!=generation or
                not isinstance(device_secret,str) or not SECRET.fullmatch(device_secret) or
                not hmac.compare_digest(row['proof_hash'],digest(device_secret))):
            raise RecoveryError('invalid_proof')
        if frozen(conn, source_uid) or frozen(conn, row['target_uid']) or row['state']!='confirmed' or not row['target_uid']:
            raise RecoveryError('proof_inactive')
        conn.execute(delete(PROOFS).where(PROOFS.c.challenge==challenge))
        return row['target_uid']
