"""Atomic bank mirror of the authoritative E ledger; no duplicate balances.

Installed on the PlusPoint mapper, so bot, Clicker, roulette and casino commit
the customer's change and the bank counter-entry in the very same transaction.
Poker buy-ins/cash-outs and paired user transfers are escrow, not bank revenue.
"""
from datetime import datetime
from uuid import uuid4
from sqlalchemy import Table, Column, Integer, BigInteger, String, DateTime, event, select
from sqlalchemy.orm import Session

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
    # Salary can be issued by the SCM Bot scheduler *without* calling
    # Database.pay_salary. Capture every salary credit centrally instead.
    # Same ORM transaction: gross salary credit, tax debit, bank counter-entries,
    # and immutable tax receipt all commit or roll back together.
    @event.listens_for(Session, 'before_flush')
    def withhold_salary_tax(session, flush_context, instances):
        salary_rows = [obj for obj in list(session.new)
                       if isinstance(obj, model) and obj.reason == 'salary'
                       and int(obj.amount or 0) > 0
                       and not getattr(obj, '_bank_salary_processed', False)]
        if not salary_rows:
            return
        from models import Settings
        stored = session.connection().execute(
            select(Settings.value).where(
                Settings.key == 'scm_bank_salary_tax_bps')).scalar()
        bps = int(stored) if stored and stored.isdigit() else 0
        if not 0 <= bps <= 10000:
            raise ValueError('Недопустимая настройка налога SCM Банка')
        pending = session.info.setdefault('_bank_salary_pending', [])
        for salary in salary_rows:
            salary._bank_salary_processed = True
            withheld = int(salary.amount) * bps // 10000
            tax_point = None
            if withheld:
                tax_point = model(chat_id=salary.chat_id,
                    giver_id=salary.giver_id, receiver_id=salary.receiver_id,
                    amount=-withheld, reason='salary_tax')
                session.add(tax_point)
            pending.append((salary, tax_point, bps))

    @event.listens_for(Session, 'after_flush_postexec')
    def store_salary_tax_receipts(session, flush_context):
        pending = session.info.pop('_bank_salary_pending', [])
        if not pending:
            return
        from models import BankSalaryTaxRecord
        connection = session.connection()
        for salary, tax_point, bps in pending:
            # ORM primary keys exist after the insert; write receipt directly
            # to the connection so another flush is not needed.
            connection.execute(BankSalaryTaxRecord.__table__.insert().values(
                chat_id=salary.chat_id,
                user_id=salary.receiver_id,
                gross=int(salary.amount),
                tax=-int(tax_point.amount) if tax_point else 0,
                net=int(salary.amount) + (int(tax_point.amount) if tax_point else 0),
                tax_bps=bps,
                salary_plus_id=salary.id,
                tax_plus_id=tax_point.id if tax_point else None))

    @event.listens_for(Session, 'after_soft_rollback')
    def discard_salary_pending_after_rollback(session, previous_transaction):
        session.info.pop('_bank_salary_pending', None)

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
