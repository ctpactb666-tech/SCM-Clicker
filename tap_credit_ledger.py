"""Idempotent E awards from Clicker to the authoritative SCM Bot ledger.

Only deliver locally committed outbox events: taps, automatic income,
daily bonuses and task rewards. Never accept keys from Telegram clients.
"""
from __future__ import annotations

import re

from sqlalchemy.exc import IntegrityError
from models import ClickerTapCreditReceipt, PlusPoint


def post_tap_credit_once(session, *, user_id: int, event_key: str,
                         amount: int, chat_id: int,
                         reason: str = "clicker_tap") -> bool:
    """Atomically post one award and receipt; return False on identical retry.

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

    from models import BotUserBlock
    from sqlalchemy import text
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:uid)"), {"uid": user_id})
    elif not session.in_transaction():
        session.execute(text("BEGIN IMMEDIATE"))
    if session.query(BotUserBlock.id).filter_by(user_id=user_id).first():
        session.rollback()
        return False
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
