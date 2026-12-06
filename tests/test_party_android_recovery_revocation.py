import unittest
from unittest.mock import patch
from sqlalchemy import create_engine, insert, select
from party_android_store import PENDING, SESSIONS
from party_android_trusted_devices import DEVICES, CHALLENGES
from party_android_device_approval import APPROVALS
from party_android_recovery_proof import PROOFS
from party_android_recovery_revocation import revoke_cutover_credentials


class CutoverRevocationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        PENDING.metadata.create_all(self.engine)
        with self.engine.begin() as conn:
            for uid in (42, 99, 123):
                conn.execute(insert(SESSIONS).values(token_hash=str(uid), user_id=uid, generation='g', expires=900))
                conn.execute(insert(PENDING).values(challenge=str(uid), proof_hash='p', code='123456', expires=900, user_id=uid, generation='g', approved=True))
                conn.execute(insert(DEVICES).values(user_id=uid, fingerprint=str(uid), public_key='p', generation='g', label='phone', created_at=1, last_seen=1))
                conn.execute(insert(CHALLENGES).values(request_id=str(uid), user_id=uid, generation='g', fingerprint=str(uid), purpose='login', nonce='n', expires_at=900))
                conn.execute(insert(APPROVALS).values(request_id=str(uid), user_id=uid, generation='g', device_key_hash='k', expires_at=900, attempts=0, state='pending'))
                conn.execute(insert(PROOFS).values(challenge=str(uid), proof_hash='p', code='123456', source_uid=uid, generation='g', target_uid=None, expires_at=900, state='new'))

    def test_revokes_both_identities_preserves_other_and_is_idempotent(self):
        with self.engine.begin() as conn:
            result = revoke_cutover_credentials(conn, 42, 99, 100)
            self.assertEqual(result[SESSIONS.name], 2)
            self.assertTrue(all(v == 0 for v in revoke_cutover_credentials(conn, 42, 99, 101).values()))
        with self.engine.connect() as conn:
            for table in (SESSIONS, PENDING, CHALLENGES, APPROVALS):
                self.assertEqual(conn.execute(select(table.c.user_id)).scalars().all(), [123])
            self.assertEqual(conn.execute(select(PROOFS.c.source_uid)).scalars().all(), [123])
            devices = {r.user_id: r.revoked_at for r in conn.execute(select(DEVICES))}
            self.assertEqual(devices, {42: 100, 99: 100, 123: None})

    def test_outer_rollback_restores_all_credentials(self):
        with self.assertRaisesRegex(RuntimeError, 'abort'):
            with self.engine.begin() as conn:
                revoke_cutover_credentials(conn, 42, 99, 100)
                raise RuntimeError('abort')
        with self.engine.connect() as conn:
            for table in (SESSIONS, PENDING, CHALLENGES, APPROVALS, PROOFS):
                self.assertEqual(len(conn.execute(select(table)).all()), 3)
            self.assertEqual(conn.execute(select(DEVICES.c.revoked_at)).scalars().all(), [None, None, None])

    def test_rejects_bad_inputs(self):
        with self.engine.begin() as conn:
            for source, target, now in [(42, 42, 100), (True, 99, 100), (42, 99, float('nan'))]:
                with self.assertRaises(ValueError):
                    revoke_cutover_credentials(conn, source, target, now)

    def test_partial_failure_rolls_back_even_when_caught(self):
        with self.engine.begin() as conn:
            execute = conn.execute
            def failing(statement, *args, **kwargs):
                if getattr(getattr(statement, 'table', None), 'name', None) == DEVICES.name:
                    raise RuntimeError('device update failed')
                return execute(statement, *args, **kwargs)
            with patch.object(conn, 'execute', side_effect=failing):
                with self.assertRaisesRegex(RuntimeError, 'device update failed'):
                    revoke_cutover_credentials(conn, 42, 99, 100)
        with self.engine.connect() as conn:
            for table in (SESSIONS, PENDING, CHALLENGES, APPROVALS, PROOFS):
                self.assertEqual(len(conn.execute(select(table)).all()), 3)
