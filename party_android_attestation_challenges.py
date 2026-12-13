"""One-use server challenges for future Android hardware key attestation.

Internal foundation only: neither creating nor consuming a challenge grants a
session, marks a device trusted, or proves that an APK is genuine. A future
caller must validate the full attestation chain and application identity and
consume the challenge in the same transaction as the authorized action.
"""
import hmac
import re
import secrets

from sqlalchemy import BigInteger, Column, Float, String, Table, delete, func, insert, select
from party_android_store import PENDING, unfrozen

TTL = 120
MAX_PENDING = 1000
MAX_PER_USER = 3
ATTESTATION_CHALLENGES = Table('party_android_attestation_challenges', PENDING.metadata,
    Column('request_id', String(32), primary_key=True),
    Column('user_id', BigInteger, nullable=False, index=True),
    Column('generation', String(64), nullable=False),
    Column('nonce', String(43), nullable=False),
    Column('expires_at', Float, nullable=False, index=True))


class AttestationChallengeError(ValueError):
    pass


class AttestationChallenges:
    def __init__(self, store, account_state=None):
        self.store = store
        if account_state is None:
            from party_android_app_review import AppReviewStore
            account_state = AppReviewStore._account_state
        self.account_state = account_state

    def _live(self, conn, uid, generation):
        if type(uid) is not int or not 0 < uid < 2**63:
            raise AttestationChallengeError('invalid_identity')
        if not isinstance(generation, str) or not re.fullmatch(r'[A-Za-z0-9_-]{0,64}', generation):
            raise AttestationChallengeError('invalid_generation')
        from party_android_recovery_barrier import guard_writes, WriteBarrierError
        try:
            guard_writes(conn, uid)
        except WriteBarrierError as exc:
            raise AttestationChallengeError('account_unavailable') from exc
        reason, current = self.account_state(conn, uid)
        if reason or not isinstance(current, str) or not hmac.compare_digest(current, generation):
            raise AttestationChallengeError('account_unavailable')

    def begin(self, uid, generation):
        """Only a caller with separately verified account ownership may call this."""
        with self.store._write() as conn:
            self._live(conn, uid, generation)
            now = self.store.clock()
            conn.execute(delete(ATTESTATION_CHALLENGES).where(
                ATTESTATION_CHALLENGES.c.expires_at <= now, unfrozen(ATTESTATION_CHALLENGES.c.user_id)))
            active = select(func.count()).select_from(ATTESTATION_CHALLENGES)
            if conn.scalar(active) >= MAX_PENDING or conn.scalar(active.where(ATTESTATION_CHALLENGES.c.user_id == uid)) >= MAX_PER_USER:
                raise AttestationChallengeError('busy')
            request_id, nonce = secrets.token_hex(16), secrets.token_urlsafe(32)
            conn.execute(insert(ATTESTATION_CHALLENGES).values(request_id=request_id, user_id=uid,
                generation=generation, nonce=nonce, expires_at=now + TTL))
            return {'request_id': request_id, 'nonce': nonce, 'expires_in': TTL}

    def consume_in_transaction(self, conn, uid, generation, request_id, attested_nonce):
        """After certificate validation, consume in AuthStore._write transaction.

        The nonce must come from the verified attestation certificate extension,
        never from an unauthenticated client claim. Rollback restores the challenge.
        """
        self._live(conn, uid, generation)
        if not isinstance(request_id, str) or not re.fullmatch(r'[0-9a-f]{32}', request_id):
            raise AttestationChallengeError('invalid_challenge')
        if not isinstance(attested_nonce, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', attested_nonce):
            raise AttestationChallengeError('invalid_challenge')
        row = conn.execute(select(ATTESTATION_CHALLENGES).where(
            ATTESTATION_CHALLENGES.c.request_id == request_id,
            ATTESTATION_CHALLENGES.c.user_id == uid,
            ATTESTATION_CHALLENGES.c.generation == generation,
            ATTESTATION_CHALLENGES.c.expires_at > self.store.clock())).mappings().first()
        if not row or not hmac.compare_digest(row['nonce'], attested_nonce):
            raise AttestationChallengeError('invalid_challenge')
        changed = conn.execute(delete(ATTESTATION_CHALLENGES).where(
            ATTESTATION_CHALLENGES.c.request_id == request_id)).rowcount
        if changed != 1:
            raise AttestationChallengeError('invalid_challenge')
