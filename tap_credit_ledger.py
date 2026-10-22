"""Idempotent SCM Clicker tap award posting in the SCM Bot database.

This is a ledger primitive, NOT YET used by the /api/click endpoint. Before
integration, persist a matching local outbox event in the Clicker database.
Never call this with an arbitrary client-supplied event key.
"""
from __future__ import annotations

import re

from sqlalchemy.exc import IntegrityError
from models import ClickerTapCreditReceipt, PlusPoint


def post_tap_credit_once(session, *, user_id: int, event_key: str,
                         amount: int, chat_id: int) -> bool:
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

    def prior_receipt():
        return session.query(ClickerTapCreditReceipt).filter_by(
            user_id=user_id, event_key=event_key
        ).first()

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
        amount=amount, reason="clicker_tap"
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
