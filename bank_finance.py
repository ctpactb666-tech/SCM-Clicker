"""Fixed-term E loans/deposits and explicit game commission policies.

Rates are basis points for the entire agreed term, never compound daily.
Contracts freeze terms. All balances, repayments and bank postings are atomic.
"""
import hashlib
import json
import re
from datetime import datetime, timedelta
from sqlalchemy import text, Column, Integer, BigInteger, String, Text, DateTime, UniqueConstraint, select, func
from sqlalchemy.orm import declarative_base
from models import SessionLocal, Settings, PlusPoint, BankTotals, BankLedger

Base = declarative_base()
CONFIG = 'scm_bank_terms_v1'
GAME_SOURCES = {'roulette': ('win',), 'slots': ('win', 'jackpot'), 'poker': ('win',)}
DEFAULT = {'loans_enabled': False, 'loan_days': 14, 'loan_customer_bps': 0, 'loan_employee_bps': 0,
           'loan_customer_max': 10000, 'loan_employee_max': 20000, 'deposits_enabled': False,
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
    return {'cents': int(cents), 'deposit_reserve': int(liability) * 100,
            'jackpot_reserve': reserve, 'available_cents': int(cents) - int(liability) * 100 - reserve}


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
        func.count(Contract.id), func.coalesce(func.sum(Contract.principal), 0)).group_by(
        Contract.kind, Contract.status).all()
    grouped = {(kind, status): {'count': int(count), 'principal': int(total)}
               for kind, status, count, total in summary}
    pending = grouped.get(('loan', 'pending'), {'count': 0, 'principal': 0})
    active_loans = grouped.get(('loan', 'active'), {'count': 0, 'principal': 0})
    active_deposits = grouped.get(('deposit', 'active'), {'count': 0, 'principal': 0})
    overdue = db.query(func.count(Contract.id)).filter(Contract.kind == 'loan',
                Contract.status == 'active', Contract.due_at < now).scalar() or 0
    return {
        'flow_7d': [{'date': d, 'cents': daily.get(d, 0)} for d in days],
        'deposits': active_deposits, 'loans': active_loans, 'applications': pending,
        'overdue_loans': int(overdue)
    }


def serialize(row):
    return {'id': row.id, 'user_id': row.user_id, 'kind': row.kind, 'status': row.status,
            'principal': row.principal, 'interest': row.interest, 'paid': row.paid,
            'remaining': max(0, row.principal + row.interest - row.paid) if row.status in ('active', 'pending') else 0,
            'terms': json.loads(row.terms), 'reviewer': row.reviewer,
            'created_at': row.created_at.isoformat() + 'Z', 'due_at': row.due_at.isoformat() + 'Z' if row.due_at else None}


def view(db, uid, own_role):
    cfg = configuration(db)
    result = {'terms': cfg, 'terms_version': hashlib.sha256(__import__('bank').encode(cfg).encode()).hexdigest(), 'contracts': [serialize(row) for row in db.query(Contract).filter_by(user_id=uid).order_by(Contract.status.in_(('active', 'pending')).desc(), Contract.id.desc()).limit(50)]}
    if own_role in ('director', 'manager', 'employee'):
        from bank import label, client_permission
        # Staff may only view a customer's banking application after a
        # director-approved, unexpired customer-specific permission.
        queue = db.query(Contract).filter_by(kind='loan', status='pending').order_by(Contract.id).limit(100)
        result['applications'] = [{**serialize(row), 'person': label(db, row.user_id)} for row in queue
            if row.user_id == uid or client_permission(db, uid, row.user_id)]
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
    if action not in ('loan_apply', 'loan_cancel', 'loan_approve', 'loan_reject', 'loan_repay', 'deposit_open', 'deposit_close') or not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', key):
        raise ValueError('Некорректное действие или ключ запроса')
    digest = hashlib.sha256(encode(data).encode()).hexdigest()
    # Reviewer and borrower share the same admission lock, always BEFORE wallet
    # locks. Other games take wallet locks but never this admission lock.
    with SessionLocal() as db:
        lock(db)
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
                bps, days = cfg['loan_' + tier + '_bps'], cfg['loan_days']
                interest = (amount * bps + 9999) // 10000
                row = Contract(user_id=uid, kind='loan', status='pending', principal=amount, interest=interest,
                               paid=0, terms=encode({'bps': bps, 'days': days, 'tier': tier}))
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
            reviewer = action in ('loan_approve', 'loan_reject')
            if reviewer:
                if own_role not in ('director', 'manager', 'employee') or row.user_id == uid:
                    raise PermissionError('Свою заявку одобрять нельзя. Её должен проверить другой сотрудник.')
                from bank import client_permission
                if own_role != 'director' and not client_permission(db, uid, row.user_id, modify=True):
                    raise PermissionError('Требуется одобренный суперадмином доступ к работе с этим клиентом')
                if row.kind != 'loan' or row.status != 'pending': raise Conflict('Заявка уже рассмотрена')
                from account_access import access_reason
                if action == 'loan_approve':
                    reason = access_reason(db, row.user_id)
                    if reason: raise ValueError(reason)
                    if not cfg['loans_enabled']: raise ValueError('Выдача кредитов отключена')
                    wallet_balance(db, row.user_id)
                    if budget(db)['available_cents'] < row.principal * 100: raise ValueError('Недостаточно свободных средств банка')
                    row.status, row.due_at = 'active', now + timedelta(days=json.loads(row.terms)['days'])
                    core_delta(None, row.user_id, row.principal, giver=uid, reason='bank_loan', bot_db=db)
                else: row.status = 'rejected'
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
                    core_delta(None, uid, -amount, reason='bank_repay', bot_db=db)
                    row.paid += amount
                    if row.paid == row.principal + row.interest: row.status = 'closed'
                elif action == 'deposit_close':
                    if row.kind != 'deposit' or row.status != 'active': raise Conflict('Вклад уже закрыт')
                    amount = row.principal + (row.interest if now >= row.due_at else 0)
                    wallet_balance(db, uid)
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
    with SessionLocal() as db:
        rows = [(r.id, r.user_id) for r in db.query(Contract).filter(Contract.kind == 'deposit', Contract.status == 'active', Contract.due_at <= datetime.utcnow()).limit(100)]
    from bank import Conflict
    for cid, uid in rows:
        try: operate(uid, {'action': 'deposit_close', 'contract_id': cid, 'request_key': 'mature_deposit_' + str(cid).zfill(12)})
        except Conflict: pass  # Another worker or the owner already closed it.
