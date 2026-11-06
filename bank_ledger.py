"""Atomic bank mirror of the authoritative E ledger; no duplicate balances.

Installed on the PlusPoint mapper, so bot, Clicker, roulette and casino commit
the customer's change and the bank counter-entry in the very same transaction.
Poker buy-ins/cash-outs and paired user transfers are escrow, not bank revenue.
"""
from datetime import datetime
from uuid import uuid4
from sqlalchemy import Table, Column, Integer, BigInteger, String, DateTime, event

TRANSFERS = {'poker_buyin', 'poker_cashout', 'admin_direct_send', 'clicker_transfer'}


def install(model, metadata):
    totals = Table('scm_bank_totals', metadata,
        Column('id', Integer, primary_key=True), Column('cents', BigInteger, nullable=False, default=0))
    ledger = Table('scm_bank_ledger', metadata,
        Column('id', Integer, primary_key=True), Column('event_key', String(100), nullable=False, unique=True),
        Column('user_id', BigInteger, nullable=True, index=True), Column('source', String(50), nullable=False, index=True),
        Column('cents', BigInteger, nullable=False), Column('created_at', DateTime, nullable=False, default=datetime.utcnow))

    @event.listens_for(model, 'after_insert')
    def mirror(mapper, connection, row):
        if getattr(row, '_bank_skip', False) or row.reason in TRANSFERS or not row.amount:
            return
        post(connection, totals, ledger, -int(row.amount) * 100, row.reason or 'group_plus',
             'plus:' + str(row.id) + ':' + uuid4().hex, row.receiver_id)
    return totals, ledger


def post(connection, totals, ledger, cents, source, event_key, user_id=None):
    if not cents:
        return
    if connection.dialect.name == 'postgresql':
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    # One immutable posting per source receipt, including process restarts.
    inserted = connection.execute(insert(ledger).values(event_key=event_key, user_id=user_id,
        source=source, cents=cents, created_at=datetime.utcnow()).on_conflict_do_nothing(index_elements=['event_key']))
    if inserted.rowcount:
        connection.execute(insert(totals).values(id=1, cents=cents).on_conflict_do_update(
            index_elements=['id'], set_={'cents': totals.c.cents + cents}))
