"""Internal cutover primitive. This module does not enable account transfer.

The caller must validate recovery, hold AuthStore._write(), and invoke this in
the SAME transaction as the identity cutover. It does not guard other services
or unassigned challenges, and is not sufficient to authorize a migration.
"""
import math
from sqlalchemy import delete, or_, update
from party_android_store import PENDING, SESSIONS, SESSION_DEVICES, PAIR_SESSIONS
from party_android_trusted_devices import DEVICES, CHALLENGES
from party_android_device_approval import APPROVALS
from party_android_recovery_proof import PROOFS


def revoke_cutover_credentials(conn, source_uid, target_uid, now):
    """Revoke both identities' native credentials; caller owns the transaction."""
    if (type(source_uid) is not int or type(target_uid) is not int or
            source_uid <= 0 or target_uid <= 0 or source_uid == target_uid or
            source_uid >= 2**63 or target_uid >= 2**63):
        raise ValueError('invalid_identity')
    if type(now) not in (int, float) or not math.isfinite(now) or now <= 0:
        raise ValueError('invalid_time')
    if not conn.in_transaction():
        raise ValueError('transaction_required')
    if conn.dialect.name == 'sqlite' and not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
    ids = (source_uid, target_uid)
    with conn.begin_nested():
        counts = {}
        for table in (SESSIONS, SESSION_DEVICES, PAIR_SESSIONS, PENDING, CHALLENGES, APPROVALS):
            counts[table.name] = conn.execute(delete(table).where(table.c.user_id.in_(ids))).rowcount
        counts[PROOFS.name] = conn.execute(delete(PROOFS).where(or_(
            PROOFS.c.source_uid.in_(ids), PROOFS.c.target_uid.in_(ids)))).rowcount
        counts[DEVICES.name] = conn.execute(update(DEVICES).where(
            DEVICES.c.user_id.in_(ids), DEVICES.c.revoked_at.is_(None)
        ).values(revoked_at=now)).rowcount
    return counts
