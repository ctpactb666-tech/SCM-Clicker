import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import create_engine, select
from party_android_attestation_challenges import (
    ATTESTATION_CHALLENGES, AttestationChallenges, AttestationChallengeError, TTL,
)
from party_android_store import AuthStore, PENDING, SESSIONS
from party_android_recovery_barrier import BARRIERS
from sqlalchemy import insert


class AttestationChallengeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = create_engine('sqlite:///' + tmp.name + '/test.db')
        self.addCleanup(self.engine.dispose)
        PENDING.metadata.create_all(self.engine)
        self.now = 1000
        self.states = {42: ('', 'g1'), 43: ('', 'g2')}
        self.store = AuthStore(self.engine, clock=lambda: self.now)
        self.service = AttestationChallenges(self.store, lambda conn, uid: self.states.get(uid, ('blocked', '')))

    def consume(self, uid, generation, request, nonce):
        with self.store._write() as conn:
            self.service.consume_in_transaction(conn, uid, generation, request, nonce)

    def test_one_use_bound_to_account_and_live_status(self):
        c = self.service.begin(42, 'g1')
        for uid, generation, nonce in ((43, 'g2', c['nonce']), (42, 'g1', 'A' * 43)):
            with self.assertRaisesRegex(AttestationChallengeError, 'invalid_challenge'):
                self.consume(uid, generation, c['request_id'], nonce)
        self.states[42] = ('blocked', 'g1')
        with self.assertRaisesRegex(AttestationChallengeError, 'account_unavailable'):
            self.consume(42, 'g1', c['request_id'], c['nonce'])
        del self.states[42]
        with self.assertRaisesRegex(AttestationChallengeError, 'account_unavailable'):
            self.consume(42, 'g1', c['request_id'], c['nonce'])
        self.states[42] = ('', 'new')
        with self.assertRaisesRegex(AttestationChallengeError, 'account_unavailable'):
            self.consume(42, 'g1', c['request_id'], c['nonce'])
        self.states[42] = ('', 'g1')
        self.consume(42, 'g1', c['request_id'], c['nonce'])
        with self.assertRaisesRegex(AttestationChallengeError, 'invalid_challenge'):
            self.consume(42, 'g1', c['request_id'], c['nonce'])
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(select(SESSIONS)).all(), [])

    def test_expiry_limits_and_transaction_rollback(self):
        challenges = [self.service.begin(42, 'g1') for _ in range(3)]
        self.assertEqual(len({c['nonce'] for c in challenges}), 3)
        with self.assertRaisesRegex(AttestationChallengeError, 'busy'):
            self.service.begin(42, 'g1')
        c = challenges[0]
        with self.assertRaises(RuntimeError):
            with self.store._write() as conn:
                self.service.consume_in_transaction(conn, 42, 'g1', c['request_id'], c['nonce'])
                raise RuntimeError('action failed')
        self.consume(42, 'g1', c['request_id'], c['nonce'])
        self.now += TTL
        with self.assertRaisesRegex(AttestationChallengeError, 'invalid_challenge'):
            self.consume(42, 'g1', challenges[1]['request_id'], challenges[1]['nonce'])
        self.service.begin(42, 'g1')
        with self.engine.connect() as conn:
            self.assertEqual(len(conn.execute(select(ATTESTATION_CHALLENGES)).all()), 1)

    def test_simultaneous_consumption_succeeds_once(self):
        c = self.service.begin(42, 'g1')
        def attempt(_):
            try:
                self.consume(42, 'g1', c['request_id'], c['nonce'])
                return True
            except AttestationChallengeError:
                return False
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(4))), 1)

    def test_frozen_account_is_not_consumed_or_pruned(self):
        c = self.service.begin(42, 'g1')
        with self.store._write() as conn:
            conn.execute(insert(BARRIERS).values(user_id=42, migration_id='a' * 32))
        with self.assertRaisesRegex(AttestationChallengeError, 'account_unavailable'):
            self.consume(42, 'g1', c['request_id'], c['nonce'])
        self.now += TTL
        self.service.begin(43, 'g2')
        with self.engine.connect() as conn:
            ids = conn.execute(select(ATTESTATION_CHALLENGES.c.request_id)).scalars().all()
            self.assertIn(c['request_id'], ids)
