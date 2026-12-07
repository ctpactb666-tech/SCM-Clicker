"""Idempotent E awards from Clicker to the authoritative SCM Bot ledger.

Only deliver locally committed outbox events: taps, automatic income,
daily bonuses and task rewards. Never accept keys from Telegram clients.
"""
from __future__ import annotations

import re
from datetime import timezone

from sqlalchemy.exc import IntegrityError
from models import ClickerTapCreditReceipt, PlusPoint


def post_tap_credit_once(session, *, user_id: int, event_key: str,
                         amount: int, chat_id: int,
                         reason: str = "clicker_tap", created_at=None) -> bool:
    """Post one award and receipt; False on retry or a discarded sanctioned award.

    Commits the provided BOT session. The unique index prevents two workers
    from posting the same event concurrently. The caller must not use the
    session for unrelated uncommitted changes.
    """
    if type(user_id) is not int or not 0 < user_id < (1 << 63):
        raise ValueError("Invalid user ID")
    if type(chat_id) is not int:
        raise ValueError("Invalid chat ID")
    if type(amount) is not int or not 0 < amount <= 10**9:
        raise ValueError("Invalid tap credit amount")
    if not isinstance(event_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", event_key):
        raise ValueError("Invalid tap credit event key")

    if reason not in ("clicker_tap", "clicker_auto_credit",
                      "clicker_bonus_credit", "clicker_task_credit"):
        raise ValueError("Invalid Clicker credit reason")

    def prior_receipt():
        return session.query(ClickerTapCreditReceipt).filter_by(
            user_id=user_id, event_key=event_key
        ).first()

    from models import BotUserBlock, Settings
    from sqlalchemy import text
    # Keep the durable outbox pending while the account is frozen. Take this
    # lock before the existing ledger lock and before reading sanctions or a
    # receipt; both the barrier and the posting share this transaction.
    from party_android_recovery_barrier import guard_writes
    # The dispatcher may hold a Clicker identity lock. Never wait for a
    # BOT identity lock while migration can hold BOT and wait for Clicker.
    guard_writes(session.connection(), user_id, wait=False)
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:uid)"), {"uid": user_id})
    elif session.get_bind().dialect.name == "sqlite":
        if not session.connection().connection.driver_connection.in_transaction:
            session.execute(text("BEGIN IMMEDIATE"))
    blocked = session.query(BotUserBlock.admin_id).filter_by(user_id=user_id).first()
    pending = session.query(Settings.value).filter_by(key=f"manual_sanction_pending:{user_id}").first()
    release_pending = bool(pending and (pending[0] or "").startswith("release:"))
    stamp = session.query(Settings.value).filter_by(key=f"manual_sanction_at:{user_id}").scalar()
    # A worker may have read the outbox before a ban and resumed after release.
    # The trusted creation timestamp prevents resurrecting confiscated credits.
    stale = False
    if stamp is not None and created_at is not None:
        event_time = created_at if created_at.tzinfo else created_at.replace(tzinfo=timezone.utc)
        stale = event_time.timestamp() <= float(stamp)
    if (pending and not release_pending) or stale or (blocked and blocked[0] > 0):
        session.rollback()
        return False
    if blocked or release_pending:
        # Quarantine and release synchronization are not confiscation.
        # Keep the award pending until the authoritative state permits it.
        session.rollback()
        raise PermissionError("SCM account is temporarily quarantined")
    existing = prior_receipt()
    if existing is not None:
        if existing.credited_amount != amount:
            raise ValueError("Event key reused for a different tap amount")
        return False

    session.add(ClickerTapCreditReceipt(
        user_id=user_id, event_key=event_key, credited_amount=amount
    ))
    session.add(PlusPoint(
        chat_id=chat_id, giver_id=user_id, receiver_id=user_id,
        amount=amount, reason=reason
    ))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        # Another worker might have committed this same event concurrently.
        existing = prior_receipt()
        if existing is None:
            raise
        if existing.credited_amount != amount:
            raise ValueError("Event key reused for a different tap amount")
        return False
    except Exception:
        session.rollback()
        raise
    return True
