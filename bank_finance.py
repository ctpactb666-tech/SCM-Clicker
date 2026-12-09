"""Fixed-term E loans/deposits and explicit game commission policies.

New loans use a fixed annual rate and monthly amortization. Legacy loans retain
original single-maturity terms. Frozen repayment plans and debits are atomic.
"""
import hashlib
import json
import re
import calendar
from decimal import Decimal, ROUND_HALF_UP, localcontext
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from sqlalchemy import text, Column, Integer, BigInteger, String, Text, DateTime, UniqueConstraint, select, func, cast
from sqlalchemy.orm import declarative_base
from models import SessionLocal, Settings, PlusPoint, BankTotals, BankLedger

Base = declarative_base()
CONFIG = 'scm_bank_terms_v1'
GAME_SOURCES = {'roulette': ('win',), 'slots': ('win', 'jackpot'), 'poker': ('win',)}
DEFAULT = {'loans_enabled': False, 'loan_days': 14, 'loan_customer_bps': 0, 'loan_employee_bps': 0,
           'loan_customer_max': 10000, 'loan_employee_max': 20000, 'loan_months': 12, 'deposits_enabled': False,
           'deposit_days': 30, 'deposit_bps': 0, 'deposit_max': 100000,
           'games': {game: {source: {'bps': 0, 'minimum': 0} for source in sources} for game, sources in GAME_SOURCES.items()}}

# Default product keeps legacy installations operable after upgrading.  The
# master deposits_enabled switch remains an emergency director-only gate.
DEFAULT['deposit_products'] = [{
    'id': 'standard', 'name': 'Стандартный вклад', 'enabled': True,
    'days': DEFAULT['deposit_days'], 'bps': DEFAULT['deposit_bps'],
    'minimum': 1, 'maximum': DEFAULT['deposit_max'],
}]


def validate_products(value):
    if not isinstance(value, list) or len(value) > 12:
        raise ValueError('Можно настроить не больше 12 программ вкладов')
    seen = set()
    for product in value:
        if not isinstance(product, dict) or set(product) != {'id', 'name', 'enabled', 'days', 'bps', 'minimum', 'maximum'}:
            raise ValueError('Некорректная программа вклада')
        pid, name = product['id'], product['name']
        if not isinstance(pid, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{2,31}', pid) or pid in seen:
            raise ValueError('ID программ должны быть уникальными')
        seen.add(pid)
        if (not isinstance(name, str) or name != name.strip() or not 1 <= len(name) <= 60
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)):
            raise ValueError('Название вклада: от 1 до 60 символов')
        if type(product['enabled']) is not bool:
            raise ValueError('Неверный статус вклада')
        if type(product['days']) is not int or not 1 <= product['days'] <= 365:
            raise ValueError('Срок вклада: от 1 до 365 дней')
        if type(product['bps']) is not int or not 0 <= product['bps'] <= 10000:
            raise ValueError('Доходность вклада: от 0 до 100% за срок')
        if (type(product['minimum']) is not int or type(product['maximum']) is not int
                or not 1 <= product['minimum'] <= product['maximum'] <= 1_000_000_000):
            raise ValueError('Минимальная и максимальная суммы вклада некорректны')
    return value


class Contract(Base):
    __tablename__ = 'scm_bank_contracts'
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    kind = Column(String(12), nullable=False)
    status = Column(String(16), nullable=False, index=True)
    principal = Column(BigInteger, nullable=False)
    interest = Column(BigInteger, nullable=False)
    paid = Column(BigInteger, nullable=False, default=0)
    terms = Column(Text, nullable=False)
    reviewer = Column(BigInteger, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    due_at = Column(DateTime, nullable=True)


class LoanRecommendation(Base):
    """A bank employee recommends, the superadmin decides and pays."""
    __tablename__ = 'scm_bank_loan_recommendations'
    loan_id = Column(Integer, primary_key=True)
    employee_id = Column(BigInteger, nullable=False)
    recommendation = Column(String(12), nullable=False)
    explanation = Column(String(250), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class CreditScoreReview(Base):
    """Director's documented decision; later delinquency points still apply."""
    __tablename__ = 'scm_bank_credit_reviews'
    user_id = Column(BigInteger, primary_key=True)
    score = Column(Integer, nullable=False)
    penalty_at_review = Column(Integer, nullable=False)
    actor_id = Column(BigInteger, nullable=False)
    reason = Column(String(250), nullable=False)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class CreditDelinquency(Base):
    """Historical overdue repayment, counted only once per credit."""
    __tablename__ = 'scm_bank_credit_delinquency'
    loan_id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    days_late = Column(Integer, nullable=False)
    penalty = Column(Integer, nullable=False)
    recorded_at = Column(DateTime, nullable=False, default=datetime.utcnow)



def advance_months(approved_at, months):
    """Preserve the original approval day (31st -> last day of short months)."""
    year, month = divmod(approved_at.year * 12 + approved_at.month - 1 + months, 12)
    return approved_at.replace(year=year, month=month + 1,
                               day=min(approved_at.day, calendar.monthrange(year, month + 1)[1]))


def bank_timezone():
    from config import config
    try:
        return ZoneInfo(config.BOT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError, AttributeError):
        return timezone.utc


def anchored_monthly_due(approved_utc, months):
    """Preserve the bank's local approval day while storing exact UTC times."""
    local = approved_utc.replace(tzinfo=timezone.utc).astimezone(bank_timezone())
    return advance_months(local, months).astimezone(timezone.utc).replace(tzinfo=None)


def monthly_annuity(principal, annual_bps, months):
    """Whole-E deterministic payment plan. Sum(principal portions) == loan principal.

    Interest is charged on remaining principal, monthly. Only the final
    installment adjusts the fixed payment to clear rounding to whole E.
    """
    if type(principal) is not int or principal < 1 or principal > 1_000_000_000:
        raise ValueError('Сумма кредита должна быть от 1 до 1 000 000 000 Е')
    if type(months) is not int or not 1 <= months <= 60 or principal < months:
        raise ValueError('Для ежемесячного графика сумма кредита не меньше числа платежей')
    if type(annual_bps) is not int or not 0 <= annual_bps <= 10000:
        raise ValueError('Неверная годовая процентная ставка')
    with localcontext() as ctx:
        ctx.prec = 40
        rate = Decimal(annual_bps) / Decimal(120000)
        if rate:
            q = (1 + rate) ** months
            fixed = int((Decimal(principal) * rate * q / (q - 1)).to_integral_value(rounding=ROUND_HALF_UP))
        else:
            fixed = (principal + months - 1) // months
        remaining = principal
        payments = []
        for index in range(1, months + 1):
            interest = int((Decimal(remaining) * rate).to_integral_value(rounding=ROUND_HALF_UP))
            if index == months:
                capital = remaining
                amount = remaining + interest
            else:
                capital = min(remaining - (months - index), max(1, fixed - interest))
                amount = capital + interest
            remaining -= capital
            payments.append({'number': index, 'amount': amount, 'principal': capital, 'interest': interest})
        assert remaining == 0 and sum(p['principal'] for p in payments) == principal
        return payments


def _loan_schedule(row):
    terms = json.loads(row.terms)
    return terms.get('schedule') if isinstance(terms, dict) else None


def next_loan_due(row):
    """Date/amount of the earliest unsettled monthly installment; legacy due otherwise."""
    schedule = _loan_schedule(row) if row.kind == 'loan' else None
    if not schedule:
        return row.due_at, max(0, row.principal + row.interest - row.paid)
    cumulative = 0
    for item in schedule:
        cumulative += item['amount']
        if row.paid < cumulative:
            due = item.get('due_at')
            return (datetime.fromisoformat(due.removesuffix('Z')) if due else None), cumulative - row.paid
    return None, 0


def amount_due_now(row, now):
    schedule = _loan_schedule(row)
    if not schedule or row.status != 'active':
        return 0
    total_due = sum(item['amount'] for item in schedule
                    if datetime.fromisoformat(item['due_at'].removesuffix('Z')) <= now)
    return max(0, min(row.principal + row.interest - row.paid, total_due - row.paid))


def _record_late_payment(db, row, now):
    due, _ = next_loan_due(row)
    days = overdue_days(due, now)
    if days:
        incident = db.get(CreditDelinquency, row.id)
        if incident is None:
            db.add(CreditDelinquency(loan_id=row.id, user_id=row.user_id,
                days_late=days, penalty=overdue_penalty(days)))
        elif days > incident.days_late:
            # Preserve the worst delinquency even after full repayment.
            incident.days_late = days
            incident.penalty = max(incident.penalty, overdue_penalty(days))
    return days


def _apply_repayment(db, row, amount, now, actor, request_key, action):
    from clicker_api import core_delta
    from bank import BankAudit, encode, label
    _record_late_payment(db, row, now)
    core_delta(None, row.user_id, -amount, reason='bank_repay', bot_db=db)
    row.paid += amount
    if row.paid >= row.principal + row.interest:
        row.status = 'closed'
    db.flush()
    result = {'ok': True, 'contract': serialize(row)}
    if request_key:
        payload = {'action': action, 'contract_id': row.id, 'amount': amount, 'request_key': request_key}
        db.add(Request(user_id=actor, request_key=request_key,
            digest=hashlib.sha256(encode(payload).encode()).hexdigest(),
            response=encode(result)))
    db.add(BankAudit(actor_id=actor, target_id=row.user_id, action=action,
        request_key=request_key, digest='', details=encode({'after': {
            'name': label(db, row.user_id)['name'], 'contract_id': row.id,
            'amount': amount, 'remaining': row.principal + row.interest - row.paid,
            'status': row.status}})))
    return result


def overdue_days(due_at, now):
    # The user's displayed SCM Bot calendar decides a missed day, not UTC.
    # A monthly debit processed seconds after its scheduled time is still
    # considered timely until the next local calendar day begins.
    if not due_at:
        return 0
    zone = bank_timezone()
    due_date = due_at.replace(tzinfo=timezone.utc).astimezone(zone).date()
    today = now.replace(tzinfo=timezone.utc).astimezone(zone).date()
    return max(0, (today - due_date).days)


def overdue_penalty(days):
    # Rating starts at 100%; late loans lower it, on-time repayments don't.
    return 0 if days <= 0 else 5 if days <= 7 else 10 if days <= 30 else 20


def _credit_rating_from_rows(uid, loans, incidents, review, now):
    """Pure score calculation shared by personal and bulk application views."""
    late_now = 0
    penalty = sum(r.penalty for r in incidents.values())
    loan_history = []
    for loan in loans:
        days = overdue_days(next_loan_due(loan)[0], now) if loan.status == 'active' else 0
        if days:
            late_now += 1
            incident = incidents.get(loan.id)
            penalty += max(0, overdue_penalty(days) - (incident.penalty if incident else 0))
        else:
            incident = incidents.get(loan.id)
        loan_history.append({
            'contract_id': loan.id, 'status': loan.status, 'principal': loan.principal,
            'remaining': max(0, loan.principal + loan.interest - loan.paid) if loan.status == 'active' else 0,
            'due_at': next_loan_due(loan)[0].isoformat() + 'Z' if next_loan_due(loan)[0] else None,
            'overdue_days': days if days else incident.days_late if incident else 0,
            'penalty': overdue_penalty(days) if days else incident.penalty if incident else 0})
    # A reviewed score supersedes old penalties at the review date. Late
    # payments *after* that review continue decreasing the rating.
    if review:
        score = max(0, min(100, review.score - max(0, penalty - review.penalty_at_review)))
        review_info = {'score_at_review': review.score, 'reason': review.reason,
                       'updated_at': review.updated_at.isoformat() + 'Z'}
    else:
        score = max(0, 100 - penalty)
        review_info = None
    return {'score': score, 'initial_score': 100, 'review': review_info,
            'total_delinquency_penalty': penalty,
            'history_count': len(loans),
            'completed_total': sum(r.status == 'closed' for r in loans),
            'completed_on_time': sum(r.status == 'closed' and r.id not in incidents for r in loans),
            'late_repaid': len(incidents), 'active_overdue': late_now,
            'rule': 'Просрочка 1–7 дней: −5%; 8–30 дней: −10%; 31+ дней: −20%.',
            'loans': loan_history}



def credit_rating(db, uid, now=None):
    """Objective, reproducible score; no private activity tracking."""
    now = now or datetime.utcnow()
    loans = db.query(Contract).filter_by(user_id=uid, kind='loan').order_by(Contract.id.desc()).all()
    incidents = {r.loan_id: r for r in db.query(CreditDelinquency).filter_by(user_id=uid).all()}
    return _credit_rating_from_rows(uid, loans, incidents, db.get(CreditScoreReview, uid), now)


def bulk_credit_ratings(db, user_ids, now=None):
    """Bounded queries for up to 100 simultaneous applicants (not N+1)."""
    user_ids = list(dict.fromkeys(user_ids))
    if not user_ids:
        return {}
    from collections import defaultdict
    loans = defaultdict(list)
    for row in db.query(Contract).filter(Contract.kind == 'loan',
            Contract.user_id.in_(user_ids)).order_by(Contract.id.desc()).all():
        loans[row.user_id].append(row)
    incidents = defaultdict(dict)
    for row in db.query(CreditDelinquency).filter(
            CreditDelinquency.user_id.in_(user_ids)).all():
        incidents[row.user_id][row.loan_id] = row
    reviews = {row.user_id: row for row in db.query(CreditScoreReview).filter(
        CreditScoreReview.user_id.in_(user_ids)).all()}
    timestamp = now or datetime.utcnow()
    return {uid: _credit_rating_from_rows(uid, loans[uid], incidents[uid],
                                         reviews.get(uid), timestamp) for uid in user_ids}

def loan_review_details(db, loan_id):
    r = db.get(LoanRecommendation, loan_id)
    return {'employee_id': r.employee_id, 'recommendation': r.recommendation,
            'explanation': r.explanation, 'created_at': r.created_at.isoformat() + 'Z'} if r else None


class Request(Base):
    __tablename__ = 'scm_bank_finance_requests'
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False)
    request_key = Column(String(80), nullable=False)
    digest = Column(String(64), nullable=False)
    response = Column(Text, nullable=False)
    __table_args__ = (UniqueConstraint('user_id', 'request_key', name='uq_scm_bank_finance_request'),)


def configuration(db):
    value = db.query(Settings.value).filter_by(key=CONFIG).scalar()
    cfg = json.loads(value) if value else json.loads(json.dumps(DEFAULT))
    # Older settings did not have monthly terms; freeze old contracts, but new
    # loans use the monthly schedule after this upgrade.
    cfg.setdefault('loan_months', DEFAULT['loan_months'])
    # A jackpot commission has no minimum, even on legacy stored settings.
    cfg['games']['slots']['jackpot']['minimum'] = 0
    if 'deposit_products' not in cfg:
        # Existing director configuration was a single legacy offer.
        cfg['deposit_products'] = [{
            'id': 'standard', 'name': 'Стандартный вклад', 'enabled': True,
            'days': cfg['deposit_days'], 'bps': cfg['deposit_bps'],
            'minimum': 1, 'maximum': cfg['deposit_max'],
        }]
    return cfg


def validate_config(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULT):
        raise ValueError('Нужны все настройки банка')
    for key in ('loans_enabled', 'deposits_enabled'):
        if type(value[key]) is not bool: raise ValueError('Некорректный переключатель')
    if type(value['loan_months']) is not int or not 0 <= value['loan_months'] <= 60:
        raise ValueError('Число ежемесячных платежей: от 1 до 60 (0 — только старые договоры)')
    for key in ('loan_days', 'deposit_days'):
        if type(value[key]) is not int or not 1 <= value[key] <= 365: raise ValueError('Срок: от 1 до 365 дней')
    for key in ('loan_customer_bps', 'loan_employee_bps', 'deposit_bps'):
        if type(value[key]) is not int or not 0 <= value[key] <= 10000: raise ValueError('Процент за весь срок: от 0 до 100%')
    for key in ('loan_customer_max', 'loan_employee_max', 'deposit_max'):
        if type(value[key]) is not int or not 1 <= value[key] <= 1_000_000_000: raise ValueError('Лимит: от 1 до 1 000 000 000 Е')
    validate_products(value['deposit_products'])
    games = value['games']
    if not isinstance(games, dict) or set(games) != set(GAME_SOURCES): raise ValueError('Неизвестная игра')
    for game, sources in GAME_SOURCES.items():
        if not isinstance(games[game], dict) or set(games[game]) != set(sources): raise ValueError('Неизвестный источник комиссии')
        for rule in games[game].values():
            if not isinstance(rule, dict) or set(rule) != {'bps', 'minimum'} or type(rule['bps']) is not int or not 0 <= rule['bps'] <= 10000 or type(rule['minimum']) is not int or not 0 <= rule['minimum'] <= 10**12:
                raise ValueError('Комиссия: 0–100%, порог — целое число Е')
    # The minimum is irrelevant to jackpots. Normalize legacy values safely.
    value['games']['slots']['jackpot']['minimum'] = 0
    return value


def fee(db, game, source, gross):
    # Unsupported gifts have no E value and are never silently converted.
    rule = configuration(db)['games'][game][source]
    return int(gross) * rule['bps'] // 10000 if gross > 0 and (game, source) == ('slots', 'jackpot') else (int(gross) * rule['bps'] // 10000 if gross >= rule['minimum'] else 0)


def budget(db):
    cents = db.execute(select(BankTotals.c.cents).where(BankTotals.c.id == 1)).scalar() or 0
    liability = db.query(func.coalesce(func.sum(Contract.principal + Contract.interest), 0)).filter_by(kind='deposit', status='active').scalar()
    # The slot jackpot is earmarked inside the bank, never counted twice.
    from slots import SlotsPool
    pool = db.get(SlotsPool, 1)
    reserve = int(pool.cents if pool else 0)
    # SCM coins outstanding are redeemable claims on the E treasury.
    # Without this reserve another credit/deposit could spend their backing.
    from bank_exchange import reserve_cents
    scm_reserve = reserve_cents(db)
    return {'cents': int(cents), 'deposit_reserve': int(liability) * 100,
            'jackpot_reserve': reserve, 'scm_reserve': scm_reserve,
            'available_cents': int(cents) - int(liability) * 100 - reserve - scm_reserve}


def bank_analytics(db, now=None):
    """Seven-day bank cash-flow summary. Only directors receive this data.

    Daily totals are signed ledger movements (not fabricated growth or revenue),
    computed by SQL on both SQLite and PostgreSQL.
    """
    now = now or datetime.utcnow()
    days = [(now.date() - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
    day = func.date(BankLedger.c.created_at)
    rows = db.execute(select(day, func.coalesce(func.sum(BankLedger.c.cents), 0))
        .where(BankLedger.c.created_at >= datetime.combine(now.date() - timedelta(days=6), datetime.min.time()))
        .group_by(day)).all()
    daily = {str(d): int(amount) for d, amount in rows}
    summary = db.query(Contract.kind, Contract.status,
        func.count(Contract.id), func.coalesce(func.sum(Contract.principal), 0),
        func.coalesce(func.sum(Contract.interest), 0)).group_by(
        Contract.kind, Contract.status).all()
    grouped = {(kind, status): {'count': int(count), 'principal': int(total)}
               for kind, status, count, total, interest in summary}
    interest_by_group = {(kind, status): int(interest) for kind, status, count, total, interest in summary}
    pending = grouped.get(('loan', 'pending'), {'count': 0, 'principal': 0})
    active_loans = grouped.get(('loan', 'active'), {'count': 0, 'principal': 0})
    active_deposits = grouped.get(('deposit', 'active'), {'count': 0, 'principal': 0})
    overdue_rows = db.query(Contract).filter(
        Contract.kind == 'loan', Contract.status == 'active').all()
    overdue = sum(overdue_days(next_loan_due(loan)[0], now) > 0 for loan in overdue_rows)
    # Not a profitability guarantee: these are agreed contractual percentages,
    # with defaults/costs/commissions excluded. Director needs visibility into
    # the obligation to pay depositor interest before choosing loan rates.
    loan_interest = sum(int(loan.interest) for loan in overdue_rows)
    deposit_interest = interest_by_group.get(('deposit', 'active'), 0)
    return {
        'flow_7d': [{'date': d, 'cents': daily.get(d, 0)} for d in days],
        'deposits': active_deposits, 'loans': active_loans, 'applications': pending,
        'overdue_loans': int(overdue),
        'interest_projection': {
            'loans_gross': loan_interest, 'deposits_due': deposit_interest,
            'contractual_difference': loan_interest - deposit_interest,
            'note': 'Оценка договорных процентов без расходов, рисков невозврата и игровых комиссий'}
    }


def serialize(row):
    terms = json.loads(row.terms)
    result = {'id': row.id, 'user_id': row.user_id, 'kind': row.kind, 'status': row.status,
              'principal': row.principal, 'interest': row.interest, 'paid': row.paid,
              'remaining': max(0, row.principal + row.interest - row.paid) if row.status in ('active', 'pending') else 0,
              'terms': terms, 'reviewer': row.reviewer,
              'created_at': row.created_at.isoformat() + 'Z',
              'due_at': row.due_at.isoformat() + 'Z' if row.due_at else None}
    if row.kind == 'loan' and terms.get('schedule'):
        next_due, outstanding = next_loan_due(row)
        result['next_payment_at'] = next_due.isoformat() + 'Z' if next_due else None
        result['next_payment_amount'] = outstanding
        paid_remaining = row.paid
        result['repayment_schedule'] = []
        for item in terms['schedule']:
            credited = min(item['amount'], max(0, paid_remaining))
            paid_remaining -= credited
            result['repayment_schedule'].append({**item, 'paid': credited,
                'remaining': item['amount'] - credited})
    return result


def view(db, uid, own_role):
    cfg = configuration(db)
    result = {'terms': cfg, 'terms_version': hashlib.sha256(__import__('bank').encode(cfg).encode()).hexdigest(), 'contracts': [serialize(row) for row in db.query(Contract).filter_by(user_id=uid).order_by(Contract.status.in_(('active', 'pending')).desc(), Contract.id.desc()).limit(50)], 'credit_rating': credit_rating(db, uid)}
    if own_role in ('director', 'manager', 'employee'):
        from bank import BankClientAccess, label_many, staff_ids
        from models import NicknameRegistry, Participant
        # The staff queue shares only applicant-supplied loan facts and the
        # score summary. Full loan histories require a director-approved grant.
        queue = db.query(Contract).filter_by(kind='loan', status='pending').order_by(
            Contract.id).limit(100).all()
        applicant_ids = list(dict.fromkeys(row.user_id for row in queue))
        rating_by_id = bulk_credit_ratings(db, applicant_ids)
        names = label_many(db, applicant_ids)
        recommendations = {r.loan_id: r for r in db.query(LoanRecommendation).filter(
            LoanRecommendation.loan_id.in_([row.id for row in queue])).all()} if queue else {}
        permissions = {}
        if own_role != 'director' and applicant_ids:
            from datetime import datetime as _datetime
            protected = staff_ids(db) | {uid}
            grants = db.query(BankClientAccess).filter(
                BankClientAccess.requester_id == uid,
                BankClientAccess.customer_id.in_(applicant_ids),
                BankClientAccess.status == 'approved',
                BankClientAccess.expires_at > _datetime.utcnow()).all()
            for grant in grants:
                if grant.customer_id not in protected:
                    existing = permissions.get(grant.customer_id, set())
                    existing.add(grant.scope)
                    permissions[grant.customer_id] = existing
        result['applications'] = []
        for row in queue:
            details = rating_by_id[row.user_id]
            scopes = permissions.get(row.user_id, set())
            allowed_full = own_role == 'director' or bool(scopes)
            review = recommendations.get(row.id)
            entry = {**serialize(row), 'person': names[row.user_id],
                     'has_access': allowed_full,
                     'credit_rating': {key: details[key] for key in (
                         'score','initial_score','history_count','completed_total',
                         'completed_on_time','late_repaid','active_overdue','rule')},
                     'recommendation': ({
                         'employee_id': review.employee_id,
                         'recommendation': review.recommendation,
                         'explanation': review.explanation,
                         'created_at': review.created_at.isoformat() + 'Z'
                     } if review else None),
                     'can_recommend': own_role != 'director' and 'manage' in scopes}
            if allowed_full:
                entry['credit_history'] = details['loans']
            result['applications'].append(entry)
    if own_role == 'director':
        result['budget'] = budget(db)
        result['analytics'] = bank_analytics(db)
        result['ledger'] = [dict(row._mapping, date=row.created_at.isoformat() + 'Z') for row in db.execute(select(BankLedger).order_by(BankLedger.c.id.desc()).limit(40))]
        for row in result['ledger']: row.pop('created_at', None)
        result['loan_total'] = int(db.query(func.coalesce(func.sum(Contract.principal + Contract.interest - Contract.paid), 0)).filter_by(kind='loan', status='active').scalar())
    return result


def wallet_balance(db, uid):
    from roulette import _wallet_read
    if db.get_bind().dialect.name == 'postgresql':
        db.execute(text('SELECT pg_advisory_xact_lock(:uid)'), {'uid': uid})
    return _wallet_read(db, uid)


def has_obligations(db, uid):
    return db.query(Contract.id).filter(Contract.user_id == uid, Contract.status.in_(('active', 'pending'))).first() is not None


def operate(uid, data):
    from bank import allowed, role, encode, Conflict, lock, label
    from clicker_api import core_delta
    if not isinstance(data, dict): raise ValueError('Некорректный запрос')
    action, key = data.get('action'), data.get('request_key')
    if action not in ('loan_apply', 'loan_cancel', 'loan_approve', 'loan_reject', 'loan_repay', 'loan_recommend_approve', 'loan_recommend_reject', 'deposit_open', 'deposit_close') or not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', key):
        raise ValueError('Некорректное действие или ключ запроса')
    digest = hashlib.sha256(encode(data).encode()).hexdigest()
    # Reviewer and borrower share the same admission lock, always BEFORE wallet
    # locks. Other games take wallet locks but never this admission lock.
    with SessionLocal() as db:
        lock(db)
        from party_android_recovery_barrier import guard_writes
        guard_writes(db.connection(), uid)
        if not allowed(db, uid) and action not in ('loan_repay', 'loan_cancel', 'deposit_close'):
            raise PermissionError('Банк закрыт для пользователей')
        previous = db.query(Request).filter_by(user_id=uid, request_key=key).first()
        if previous:
            if previous.digest != digest: raise Conflict('Ключ уже использован для другого действия')
            return json.loads(previous.response)
        own_role, cfg, now = role(db, uid), configuration(db), datetime.utcnow()
        row = None
        if action in ('loan_apply', 'deposit_open'):
            amount = data.get('amount')
            if type(amount) is not int or amount <= 0: raise ValueError('Введите целую сумму Е')
            if data.get('terms_version') != hashlib.sha256(encode(cfg).encode()).hexdigest():
                raise Conflict('Условия изменились. Проверьте их и подтвердите заново.')
            if action == 'loan_apply':
                if not cfg['loans_enabled']: raise ValueError('Выдача новых кредитов отключена')
                tier = 'employee' if own_role != 'customer' else 'customer'
                if amount > cfg['loan_' + tier + '_max']: raise ValueError('Сумма превышает лимит кредита')
                if db.query(Contract.id).filter(Contract.user_id == uid, Contract.kind == 'loan', Contract.status.in_(('pending', 'active'))).first():
                    raise ValueError('У вас уже есть заявка или непогашенный кредит')
                bps, days, months = cfg['loan_' + tier + '_bps'], cfg['loan_days'], cfg['loan_months']
                if months:
                    plan = monthly_annuity(amount, bps, months)
                    interest = sum(x['interest'] for x in plan)
                    loan_terms = {'bps': bps, 'days': days, 'tier': tier, 'months': months,
                                  'rate_type': 'annual_fixed', 'repayment_mode': 'monthly_annuity',
                                  'schedule': plan, 'automatic_debit': True}
                else:
                    # Only explicit legacy plans; existing contracts never migrate.
                    interest = (amount * bps + 9999) // 10000
                    loan_terms = {'bps': bps, 'days': days, 'tier': tier}
                row = Contract(user_id=uid, kind='loan', status='pending', principal=amount,
                               interest=interest, paid=0, terms=encode(loan_terms))
                db.add(row)
            else:
                if not cfg['deposits_enabled']: raise ValueError('Новые вклады отключены')
                product_id = data.get('product_id', 'standard')
                product = next((p for p in cfg['deposit_products'] if p['id'] == product_id and p['enabled']), None)
                if not product: raise ValueError('Программа вклада отключена или не существует')
                if not product['minimum'] <= amount <= product['maximum']:
                    raise ValueError('Сумма за пределами лимитов выбранного вклада')
                active_count = db.query(func.count(Contract.id)).filter_by(user_id=uid, kind='deposit', status='active').scalar()
                if active_count >= 5: raise ValueError('Одновременно можно иметь до 5 вкладов')
                balance = wallet_balance(db, uid)
                if balance < amount: raise ValueError('Недостаточно Е для вклада')
                interest = amount * product['bps'] // 10000
                if budget(db)['available_cents'] < interest * 100:
                    raise ValueError('Банку недостаточно свободного резерва для процентов по вкладу')
                row = Contract(user_id=uid, kind='deposit', status='active', principal=amount, interest=interest, paid=0,
                    terms=encode({'bps': product['bps'], 'days': product['days'], 'product_id': product['id'],
                                  'name': product['name']}), due_at=now + timedelta(days=product['days']))
                db.add(row)
                core_delta(None, uid, -amount, reason='bank_deposit', bot_db=db)
        else:
            cid = data.get('contract_id')
            if type(cid) is not int: raise ValueError('Не указан договор')
            row = db.get(Contract, cid)
            if not row: raise ValueError('Договор не найден')
            # Reviews initiated by staff still mutate the borrower's record.
            # Block them for a migrating borrower, not only for the reviewer.
            guard_writes(db.connection(), row.user_id)
            reviewer = action in ('loan_approve', 'loan_reject', 'loan_recommend_approve', 'loan_recommend_reject')
            if reviewer:
                if own_role not in ('director', 'manager', 'employee') or row.user_id == uid:
                    raise PermissionError('Собственную заявку на кредит рассматривать нельзя')
                if row.kind != 'loan' or row.status != 'pending':
                    raise Conflict('Заявка уже рассмотрена')
                if action.startswith('loan_recommend_'):
                    from bank import client_permission
                    if own_role == 'director':
                        raise PermissionError('Суперадминистратор принимает только окончательные решения')
                    if not client_permission(db, uid, row.user_id, modify=True):
                        raise PermissionError('Сначала получите разрешение суперадминистратора на работу с клиентом')
                    explanation = data.get('explanation')
                    if not isinstance(explanation, str) or not 8 <= len(explanation.strip()) <= 250:
                        raise ValueError('Укажите причину рекомендации от 8 до 250 символов')
                    if db.get(LoanRecommendation, row.id):
                        raise Conflict('По кредиту уже отправлена рекомендация суперадминистратору')
                    db.add(LoanRecommendation(loan_id=row.id, employee_id=uid,
                         recommendation='approve' if action == 'loan_recommend_approve' else 'reject',
                         explanation=explanation.strip()))
                    # The contract remains pending and no E are issued.
                else:
                    if own_role != 'director':
                        raise PermissionError('Только суперадмин может выдать или отклонить кредит')
                    if action == 'loan_approve':
                        recommendation = db.get(LoanRecommendation, row.id)
                        if not recommendation or recommendation.recommendation != 'approve':
                            raise ValueError('Необходимо предварительное одобрение сотрудника банка')
                        from account_access import access_reason
                        reason = access_reason(db, row.user_id)
                        if reason: raise ValueError(reason)
                        if not cfg['loans_enabled']: raise ValueError('Выдача кредитов отключена')
                        wallet_balance(db, row.user_id)
                        if budget(db)['available_cents'] < row.principal * 100:
                            raise ValueError('Недостаточно свободных средств банка')
                        terms = json.loads(row.terms)
                        if terms.get('repayment_mode') == 'monthly_annuity':
                            terms['approved_at'] = now.isoformat() + 'Z'
                            for index, payment in enumerate(terms['schedule'], 1):
                                payment['due_at'] = anchored_monthly_due(now, index).isoformat() + 'Z'
                            row.terms = encode(terms)
                            row.due_at = anchored_monthly_due(now, terms['months'])
                        else:
                            row.due_at = now + timedelta(days=terms['days'])
                        row.status = 'active'
                        core_delta(None, row.user_id, row.principal, giver=uid,
                                   reason='bank_loan', bot_db=db)
                    else:
                        row.status = 'rejected'
                    row.reviewer = uid
            else:
                if row.user_id != uid: raise PermissionError('Договор принадлежит другому пользователю')
                if action == 'loan_cancel':
                    if row.kind != 'loan' or row.status != 'pending': raise Conflict('Заявка уже рассмотрена')
                    row.status = 'cancelled'
                elif action == 'loan_repay':
                    if row.kind != 'loan' or row.status != 'active': raise Conflict('Кредит уже закрыт')
                    amount = data.get('amount')
                    if type(amount) is not int or not 0 < amount <= row.principal + row.interest - row.paid:
                        raise ValueError('Сумма больше остатка долга или некорректна')
                    if wallet_balance(db, uid) < amount: raise ValueError('Недостаточно Е для погашения')
                    _record_late_payment(db, row, now)
                    core_delta(None, uid, -amount, reason='bank_repay', bot_db=db)
                    row.paid += amount
                    if row.paid == row.principal + row.interest:
                        row.status = 'closed'
                elif action == 'deposit_close':
                    if row.kind != 'deposit' or row.status != 'active': raise Conflict('Вклад уже закрыт')
                    amount = row.principal + (row.interest if now >= row.due_at else 0)
                    wallet_balance(db, uid)
                    from models import BotUserBlock
                    if (db.query(BotUserBlock.id).filter_by(user_id=uid).first() or
                            db.query(Settings.id).filter_by(key=f"manual_sanction_pending:{uid}").first()):
                        raise Conflict('Вклад заблокирован до решения администрации')
                    core_delta(None, uid, amount, reason='bank_deposit_return', bot_db=db)
                    row.paid, row.status = amount, 'closed'
                else: raise ValueError('Действие не подходит к договору')
        db.flush()
        result = {'ok': True, 'contract': serialize(row)}
        db.add(Request(user_id=uid, request_key=key, digest=digest, response=encode(result)))
        from bank import BankAudit
        db.add(BankAudit(actor_id=uid, target_id=row.user_id, action=action, request_key=key,
            digest=digest, details=encode({'before': {}, 'after': {'name': label(db, row.user_id)['name'], 'contract_id': row.id, 'principal': row.principal, 'interest': row.interest, 'status': row.status}})))
        db.commit()
        return result


def settle_deposits():
    from models import BotUserBlock
    with SessionLocal() as db:
        rows = [(r.id, r.user_id) for r in db.query(Contract).filter(
            Contract.kind == 'deposit', Contract.status == 'active', Contract.due_at <= datetime.utcnow(),
            ~db.query(BotUserBlock.id).filter(BotUserBlock.user_id==Contract.user_id).exists(),
            ~db.query(Settings.id).filter(
                Settings.key == "manual_sanction_pending:" + cast(Contract.user_id, String)).exists()
        ).order_by(Contract.id).limit(100)]
    from bank import Conflict
    from party_android_recovery_barrier import WriteBarrierError
    for cid, uid in rows:
        try:
            operate(uid, {'action': 'deposit_close', 'contract_id': cid,
                          'request_key': 'mature_deposit_' + str(cid).zfill(12)})
        except Conflict:
            pass  # Another worker or the owner already closed it.
        except WriteBarrierError as exc:
            if str(exc) != 'account_frozen':
                raise
            # One frozen depositor must not prevent settlements for others.
            continue


def settle_monthly_loans(now=None):
    """Idempotent background debits on each month anniversary of loan approval.

    Lock order matches all user actions (bank admission -> wallet). A shortage
    leaves debt overdue but never creates negative E or charges a hidden fee.
    Repeated scheduler ticks only collect still-unpaid, already-due amounts.
    """
    from bank import lock
    now = now or datetime.utcnow()
    with SessionLocal() as scan:
        ids = [r[0] for r in scan.query(Contract.id).filter(
            Contract.kind == 'loan', Contract.status == 'active',
            Contract.terms.like('%"schedule"%')).order_by(Contract.id).all()]
    settled = 0
    for cid in ids:
        with SessionLocal() as db:
            lock(db)
            row = db.get(Contract, cid)
            if not row or row.kind != 'loan' or row.status != 'active':
                continue
            # Scheduled debits run without a user request; they must observe
            # the same freeze as interactive operations before reading funds.
            from party_android_recovery_barrier import guard_writes, WriteBarrierError
            try:
                guard_writes(db.connection(), row.user_id, wait=False)
            except WriteBarrierError as exc:
                if str(exc) not in ('account_frozen', 'identity_busy'):
                    raise
                continue
            # Migration may have committed between the initial contract read
            # and acquiring its owner's lock. Refresh before any debit.
            owner = row.user_id
            db.refresh(row)
            if row.user_id != owner or row.kind != 'loan' or row.status != 'active':
                continue
            amount = amount_due_now(row, now)
            if not amount:
                continue
            # Never overdraw the shared wallet. If several months are due,
            # collecting the oldest fully funded installment is still useful
            # when the borrower cannot yet cover the entire overdue total.
            available = wallet_balance(db, row.user_id)
            from models import BotUserBlock
            if (db.query(BotUserBlock.id).filter_by(user_id=row.user_id).first() or
                    db.query(Settings.id).filter_by(key=f"manual_sanction_pending:{row.user_id}").first()):
                continue
            if available < amount:
                oldest_at, oldest_unpaid = next_loan_due(row)
                if not oldest_at or oldest_at > now or available < oldest_unpaid:
                    continue
                amount = oldest_unpaid
            # Use the paid-through total rather than clock seconds for the
            # event identity. Several overdue installments may be collected in
            # the same scheduler second without an audit-key collision.
            payment_key = 'monthly_loan_' + str(cid).zfill(12) + '_paid_' + str(row.paid + amount).zfill(12)
            _apply_repayment(db, row, amount, now, row.user_id,
                payment_key, 'loan_repay_auto')
            db.commit()
            settled += 1
    return settled
