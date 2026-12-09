"""SCM Bank: separate Mini App, live bot personnel and director-only controls.

No second staff directory or payroll is created. Loans, deposits, treasury, and payroll use the authoritative SCM wallet.
"""
import asyncio
import logging
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

from aiohttp import web
from sqlalchemy import Column, Integer, BigInteger, String, Text, DateTime, UniqueConstraint, or_, func, text, select, union
from sqlalchemy.orm import declarative_base

from config import config, SCM_ROOT_ADMINS
from models import SessionLocal, engine, Settings, Participant, NicknameRegistry, SalariedAdmin, PlusPoint

Base = declarative_base()
BANK_UI_REVISION = 'scm-e-bank-20261108-r12-monthly-loans'
FLAG = 'scm_bank_public_enabled'
SALARY_TAX = 'scm_bank_salary_tax_bps'
ROOT_IDS = frozenset(SCM_ROOT_ADMINS)


class BankAudit(Base):
    __tablename__ = 'scm_bank_audit'
    id = Column(Integer, primary_key=True)
    actor_id = Column(BigInteger, nullable=False, index=True)
    target_id = Column(BigInteger, nullable=True, index=True)
    action = Column(String(24), nullable=False)
    request_key = Column(String(80), nullable=False)
    digest = Column(String(64), nullable=False)
    details = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (UniqueConstraint('actor_id', 'request_key', name='uq_scm_bank_audit_request'),)


class BankClientAccess(Base):
    """Director-approved, time-limited access to an individual customer."""
    __tablename__ = 'scm_bank_client_access'
    id = Column(Integer, primary_key=True)
    requester_id = Column(BigInteger, nullable=False, index=True)
    customer_id = Column(BigInteger, nullable=False, index=True)
    scope = Column(String(10), nullable=False)
    status = Column(String(12), nullable=False, index=True)
    reason = Column(String(250), nullable=False)
    reviewer_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    reviewed_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)


def init_bank():
    from bank_finance import Base as FinanceBase
    from models import Base as BotBase
    BotBase.metadata.create_all(engine, checkfirst=True)
    Base.metadata.create_all(engine, checkfirst=True)
    FinanceBase.metadata.create_all(engine, checkfirst=True)
    from bank_exchange import init_exchange
    init_exchange(engine)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def setting(db, key, default=''):
    value = db.query(Settings.value).filter_by(key=key).scalar()
    return default if value is None else value


def public_enabled(db):
    return setting(db, FLAG) == '1'


def salary_tax_bps(db):
    """Percentage in basis points; persisted globally across deployments."""
    raw = setting(db, SALARY_TAX, '0')
    if not raw.isdigit() or not 0 <= int(raw) <= 10000:
        raise ValueError('Сохранена недопустимая ставка налога')
    return int(raw)


def dynamic_ids(db):
    return {int(x) for x in setting(db, 'dynamic_admin_ids').split(',') if x.strip().isdigit() and int(x) > 0}


def staff_ids(db):
    return set(config.ADMIN_IDS) | set(ROOT_IDS) | dynamic_ids(db)


def manager_ids(db):
    # Managers are promoted from existing SCM Bot staff, never a second staff directory.
    return {int(x) for x in setting(db, 'scm_bank_manager_ids').split(',')
            if x.strip().isdigit() and int(x) > 0} & staff_ids(db) - set(ROOT_IDS)


def role(db, uid):
    return ('director' if uid in ROOT_IDS else 'manager' if uid in manager_ids(db)
            else 'employee' if uid in staff_ids(db) else 'customer')


def allowed(db, uid):
    return uid in staff_ids(db) or public_enabled(db)


def group_id(db):
    value = setting(db, 'welcome_chat_id')
    return int(value) if value.lstrip('-').isdigit() and int(value) else None


def label(db, uid):
    from account_access import complete_identity
    person = db.query(NicknameRegistry).filter_by(user_id=uid).first()
    # An incomplete nickname entry must not mask a complete Party profile.
    if not person or not complete_identity(person.game_nickname, person.game_tag):
        participant = db.query(Participant).filter_by(
            user_id=uid, external_member=False).first()
        if participant and complete_identity(participant.game_nickname, participant.game_tag):
            person = participant
    return {'id': uid,
            'name': str(getattr(person, 'game_nickname', None) or getattr(person, 'name', None) or f'ID {uid}'),
            'tag': str(getattr(person, 'game_tag', None) or ''),
            'username': str(getattr(person, 'username', None) or '')}


def label_many(db, user_ids):
    """Fetch a page of public SCM nick/tag labels without N database trips."""
    user_ids = list(dict.fromkeys(user_ids))
    if not user_ids:
        return {}
    from account_access import complete_identity
    nicknames = {r.user_id: r for r in db.query(NicknameRegistry).filter(
        NicknameRegistry.user_id.in_(user_ids)).all()}
    participants = {r.user_id: r for r in db.query(Participant).filter(
        Participant.user_id.in_(user_ids),
        Participant.external_member.is_(False)).all()}
    result = {}
    for user_id in user_ids:
        person = nicknames.get(user_id)
        alternate = participants.get(user_id)
        if (not person or not complete_identity(person.game_nickname, person.game_tag)) and alternate and complete_identity(alternate.game_nickname, alternate.game_tag):
            person = alternate
        result[user_id] = {
            'id': user_id,
            'name': str(getattr(person, 'game_nickname', None) or getattr(person, 'name', None) or f'ID {user_id}'),
            'tag': str(getattr(person, 'game_tag', None) or ''),
            'username': str(getattr(person, 'username', None) or '')
        }
    return result

def registered_client(db, uid):
    """Only a complete SCM nick and game tag qualify for a virtual bank card."""
    from account_access import complete_identity
    nick = db.query(NicknameRegistry.game_nickname, NicknameRegistry.game_tag).filter(
        NicknameRegistry.user_id == uid).first()
    if nick and complete_identity(*nick):
        return True
    participant = db.query(Participant.game_nickname, Participant.game_tag).filter(
        Participant.user_id == uid, Participant.external_member.is_(False)).first()
    return bool(participant and complete_identity(*participant))


def customer_target(db, uid):
    """Staff can never inspect another staff member or a superadmin."""
    if type(uid) is not int or not 0 < uid < 2**63: raise ValueError('Укажите Telegram ID игрока')
    if uid in ROOT_IDS or uid in staff_ids(db):
        raise PermissionError('Служебные счета закрыты для сотрудников. Запросить их нельзя.')
    if not registered_client(db, uid):
        raise ValueError('Игрок не найден. Нужны игровой ник и тег SCM.')
    return uid


def client_permission(db, actor, target, modify=False):
    if actor in ROOT_IDS: return True
    if actor not in staff_ids(db) or target == actor: return False
    if target in ROOT_IDS or target in staff_ids(db): return False
    query = db.query(BankClientAccess.id).filter(
        BankClientAccess.requester_id == actor,
        BankClientAccess.customer_id == target,
        BankClientAccess.status == 'approved',
        BankClientAccess.expires_at > datetime.utcnow())
    if modify: query = query.filter(BankClientAccess.scope == 'manage')
    return query.first() is not None


def roster_version(db):
    salaries = [(r.user_id, r.monthly_salary) for r in db.query(SalariedAdmin).filter_by(chat_id=group_id(db)).order_by(SalariedAdmin.user_id, SalariedAdmin.id)]
    return hashlib.sha256(encode([sorted(staff_ids(db)), sorted(manager_ids(db)), public_enabled(db), group_id(db), salaries, setting(db, 'scm_bank_terms_v1'), setting(db, 'scm_bank_fx_v1'), salary_tax_bps(db)]).encode()).hexdigest()


def invalidate_roles():
    from database import Database
    from utils import invalidate_dynamic_admin_cache
    Database._settings_cache.pop('dynamic_admin_ids', None)
    Database._settings_cache.pop(FLAG, None)
    invalidate_dynamic_admin_cache()
    api = sys.modules.get('clicker_api')
    if api and hasattr(api, '_bot_admin_ids_cache'):
        api._bot_admin_ids_cache['fetched_at'] = 0.0


def lock(db):
    # Shared with both existing bot personnel handlers, including revocations.
    if db.get_bind().dialect.name == 'sqlite':
        db.execute(text('BEGIN IMMEDIATE'))
    else:
        db.execute(text('SELECT pg_advisory_xact_lock(1396919601)'))


class Conflict(ValueError):
    pass


def mutate(actor, data):
    if actor not in ROOT_IDS and (not isinstance(data, dict) or data.get('action') != 'deposit_products'):
        raise PermissionError('Это действие доступно только директору банка.')
    if not isinstance(data, dict):
        raise ValueError('Некорректное действие')
    action, key = data.get('action'), data.get('request_key')
    if action not in ('hire', 'dismiss', 'salary', 'visibility', 'finance_config', 'finance_section', 'capital', 'manager', 'deposit_products', 'salary_tax', 'exchange_config') or not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', key):
        raise ValueError('Некорректное действие или ключ запроса')
    digest = hashlib.sha256(encode(data).encode()).hexdigest()
    target = data.get('user_id')
    with SessionLocal() as db:
        lock(db)
        if actor not in ROOT_IDS and not (action == 'deposit_products' and actor in manager_ids(db)):
            raise PermissionError('Это действие доступно только директору банка.')
        from party_android_recovery_barrier import guard_writes
        guard_writes(db.connection(), actor)
        # Some bank administration actions mutate a second person's salary,
        # role or manager list without posting an E ledger entry.
        if action in ('hire', 'dismiss', 'salary', 'manager') and type(target) is int and 0 < target < 2**63:
            guard_writes(db.connection(), target)
        previous = db.query(BankAudit).filter_by(actor_id=actor, request_key=key).first()
        if previous:
            if previous.digest != digest:
                raise Conflict('Этот запрос уже использован для другого действия')
            return {'ok': True, 'replayed': True}
        if data.get('version') != roster_version(db):
            raise Conflict('Состав персонала или настройки изменились. Обновите страницу и повторите действие.')
        before, after = {}, {}
        if action == 'deposit_products':
            from bank_finance import validate_products, CONFIG, configuration
            cfg = configuration(db)
            before = {'products': cfg['deposit_products']}
            after = {'products': validate_products(data.get('products'))}
            cfg['deposit_products'] = after['products']
            row = db.query(Settings).filter_by(key=CONFIG).first()
            if row: row.value = encode(cfg)
            else: db.add(Settings(key=CONFIG, value=encode(cfg)))
            target = None
        elif action == 'finance_config':
            # Compatibility for existing SCM Bank builds. New interfaces use
            # finance_section so saving loans cannot overwrite deposits/games.
            from bank_finance import validate_config, CONFIG, configuration
            before = configuration(db)
            after = validate_config(data.get('config'))
            row = db.query(Settings).filter_by(key=CONFIG).first()
            if row: row.value = encode(after)
            else: db.add(Settings(key=CONFIG, value=encode(after)))
            target = None
        elif action == 'finance_section':
            from bank_finance import validate_config, CONFIG, configuration
            section, changes = data.get('section'), data.get('changes')
            fields = {
                'loans': {'loans_enabled', 'loan_days', 'loan_months', 'loan_customer_bps',
                          'loan_employee_bps', 'loan_customer_max', 'loan_employee_max'},
                'deposits': {'deposits_enabled'},
                'games': {'games'},
            }
            if section not in fields or not isinstance(changes, dict) or set(changes) != fields[section]:
                raise ValueError('Укажите все настройки выбранного раздела')
            current = configuration(db)
            before = {'section': section, 'values': {k: current[k] for k in fields[section]}}
            candidate = {**current, **changes}
            validate_config(candidate)
            after = {'section': section, 'values': {k: candidate[k] for k in fields[section]}}
            row = db.query(Settings).filter_by(key=CONFIG).first()
            if row: row.value = encode(candidate)
            else: db.add(Settings(key=CONFIG, value=encode(candidate)))
            target = None
        elif action == 'exchange_config':
            from bank_exchange import save_config as save_exchange
            before, after = save_exchange(db, data.get('config'), actor)
            target = None
        elif action == 'salary_tax':
            bps = data.get('bps')
            if type(bps) is not int or not 0 <= bps <= 10000:
                raise ValueError('Подоходный налог должен быть от 0 до 100%')
            before, after = {'bps': salary_tax_bps(db)}, {'bps': bps}
            row = db.query(Settings).filter_by(key=SALARY_TAX).first()
            if row: row.value = str(bps)
            else: db.add(Settings(key=SALARY_TAX, value=str(bps)))
            target = None
        elif action == 'capital':
            from models import BankTotals, BankLedger
            from bank_ledger import post
            from bank_finance import budget
            amount = data.get('amount')
            direction = data.get('direction', 'deposit')  # Backward-compatible.
            if type(amount) is not int or not 1 <= amount <= 10**13:
                raise ValueError('Сумма капитала: от 1 до 10 000 000 000 000 Е')
            if direction not in ('deposit', 'withdraw'):
                raise ValueError('Неизвестное направление изменения казны')
            # Serialize against other bank postings to avoid overspending reserve.
            if db.get_bind().dialect.name == 'postgresql':
                db.execute(select(BankTotals.c.id).where(BankTotals.c.id == 1).with_for_update()).first()
            current = budget(db)
            cents = amount * 100
            if direction == 'withdraw' and current['available_cents'] < cents:
                raise ValueError('Недостаточно свободных Е: резерв вкладов и джекпот защищены')
            signed = cents if direction == 'deposit' else -cents
            source = 'director_capital' if direction == 'deposit' else 'director_capital_withdraw'
            post(db.connection(), BankTotals, BankLedger, signed, source,
                 'capital:' + str(actor) + ':' + key, actor)
            before = {'balance_cents': current['cents'],
                      'available_cents': current['available_cents']}
            after = {'amount': amount, 'direction': direction, 'signed_amount': signed // 100,
                     'balance_after_cents': current['cents'] + signed,
                     'available_after_cents': current['available_cents'] + signed}
            target = None
        elif action == 'visibility':
            enabled = data.get('enabled')
            if type(enabled) is not bool:
                raise ValueError('Укажите включение или выключение')
            before, after = {'enabled': public_enabled(db)}, {'enabled': enabled}
            row = db.query(Settings).filter_by(key=FLAG).first()
            if row: row.value = '1' if enabled else '0'
            else: db.add(Settings(key=FLAG, value='1' if enabled else '0'))
            target = None
        else:
            if type(target) is not int or target <= 0 or target > 2**63 - 1:
                raise ValueError('Нужен положительный Telegram ID')
            ids = dynamic_ids(db)
            details = label(db, target)
            before = {**details, 'role': role(db, target)}
            if action == 'manager':
                enabled = data.get('enabled')
                if type(enabled) is not bool or target not in staff_ids(db) or target in ROOT_IDS:
                    raise ValueError('Руководителя можно назначить только из действующих сотрудников')
                managers = manager_ids(db)
                if (target in managers) == enabled:
                    raise Conflict('Роль руководителя уже имеет указанное значение')
                if enabled: managers.add(target)
                else: managers.discard(target)
                manager_row = db.query(Settings).filter_by(key='scm_bank_manager_ids').first()
                value = ','.join(str(mid) for mid in sorted(managers))
                if manager_row: manager_row.value = value
                else: db.add(Settings(key='scm_bank_manager_ids', value=value))
                after = {**details, 'role': 'manager' if enabled else 'employee'}
            elif action == 'hire':
                if target in staff_ids(db):
                    raise Conflict('Этот пользователь уже работает в банке и администрации бота')
                from account_access import access_reason
                reason = access_reason(db, target)
                if reason: raise ValueError(reason)
                ids.add(target)
            elif action == 'dismiss':
                if target in set(config.ADMIN_IDS) | set(ROOT_IDS):
                    raise ValueError('Права директора или сотрудника, заданного в конфигурации сервера, отсюда не снимаются')
                if target not in ids:
                    raise Conflict('Этот пользователь уже не является сотрудником')
                ids.remove(target)
                db.query(SalariedAdmin).filter_by(user_id=target).delete(synchronize_session=False)
            else:
                amount = data.get('amount')
                if type(amount) is not int or not 0 <= amount <= 2_000_000_000:
                    raise ValueError('Оклад должен быть целым числом от 0 до 2 000 000 000 Е')
                if target not in staff_ids(db):
                    raise Conflict('Оклад можно назначить только действующему сотруднику')
                cid = group_id(db)
                if not cid:
                    raise ValueError('Сначала привяжите основную группу в SCM Bot')
                rows = db.query(SalariedAdmin).filter_by(chat_id=cid, user_id=target).order_by(SalariedAdmin.id).all()
                before['monthly_salary'] = rows[0].monthly_salary if rows else 0
                if rows:
                    for row in rows: row.monthly_salary = amount
                else:
                    db.add(SalariedAdmin(chat_id=cid, user_id=target, monthly_salary=amount))
                after = {**details, 'monthly_salary': amount}
            if action == 'dismiss':
                managers = manager_ids(db) - {target}
                manager_row = db.query(Settings).filter_by(key='scm_bank_manager_ids').first()
                if manager_row: manager_row.value = ','.join(str(mid) for mid in sorted(managers))
            if action in ('hire', 'dismiss'):
                row = db.query(Settings).filter_by(key='dynamic_admin_ids').first()
                value = ','.join(str(uid) for uid in sorted(ids))
                if row: row.value = value
                else: db.add(Settings(key='dynamic_admin_ids', value=value))
                after = {**details, 'role': 'employee' if action == 'hire' else 'customer'}
        db.add(BankAudit(actor_id=actor, target_id=target, action=action, request_key=key,
                         digest=digest, details=encode({'before': before, 'after': after})))
        db.commit()
    invalidate_roles()
    return {'ok': True, 'action': action, 'target_id': target, 'details': after}


def principal(req):
    from clicker_api import valid_init
    from game_profile_access import require_unblocked_game_account, require_primary_game_profile
    user = valid_init(req.headers.get('X-Telegram-Init-Data', ''))
    if not user:
        raise web.HTTPUnauthorized(text=encode({'error': 'Откройте SCM E Банк через SCM Bot в Telegram'}), content_type='application/json')
    uid = int(user['id'])
    with SessionLocal() as db:
        staff = uid in staff_ids(db)
        from bank_finance import has_obligations
        # The staff set was already loaded above. Avoid a redundant DB read
        # on every request, especially on network PostgreSQL.
        from bank_exchange import has_coins
        if not staff and not public_enabled(db) and not has_obligations(db, uid) and not has_coins(db, uid):
            raise web.HTTPForbidden(text=encode({'error': 'SCM E Банк пока закрыт для пользователей'}), content_type='application/json')
    (require_unblocked_game_account if staff else require_primary_game_profile)(uid)
    return uid


def summary(uid):
    from roulette import _wallet_read
    from clicker_api import core_chat_id
    with SessionLocal() as db:
        own_role = role(db, uid)
        result = {'role': own_role, 'person': label(db, uid), 'balance': _wallet_read(db, uid),
                  'ui_revision': BANK_UI_REVISION}
        from bank_finance import view
        result.update(view(db, uid, own_role))
        from bank_exchange import snapshot as exchange_snapshot
        result['exchange'] = exchange_snapshot(db, uid, director=(own_role == 'director'))
        if own_role == 'customer':
            return result
        main_chat = group_id(db)
        payroll = db.query(SalariedAdmin).filter_by(chat_id=main_chat, user_id=uid).order_by(SalariedAdmin.id).first()
        result['payroll'] = {'monthly_salary': payroll.monthly_salary if payroll else 0,
                             'last_paid_at': payroll.last_paid_at.isoformat() if payroll and payroll.last_paid_at else None}
        from models import BankSalaryTaxRecord
        tax_bps = salary_tax_bps(db)
        result['payroll']['tax_bps'] = tax_bps
        result['payroll']['estimated_tax'] = result['payroll']['monthly_salary'] * tax_bps // 10000
        result['payroll']['estimated_net'] = result['payroll']['monthly_salary'] - result['payroll']['estimated_tax']
        paid = db.query(PlusPoint).filter_by(chat_id=core_chat_id(db), receiver_id=uid,
             reason='salary').order_by(PlusPoint.id.desc()).limit(12).all()
        receipts = db.query(BankSalaryTaxRecord).filter(
            BankSalaryTaxRecord.salary_plus_id.in_([r.id for r in paid])).all() if paid else []
        payment_by_id = {r.salary_plus_id: r for r in receipts}
        result['salary_payments'] = [{'id': row.id,
            'amount': payment_by_id[row.id].net if row.id in payment_by_id else row.amount,
            'gross': row.amount,
            'tax': payment_by_id[row.id].tax if row.id in payment_by_id else 0,
            'tax_bps': payment_by_id[row.id].tax_bps if row.id in payment_by_id else 0,
            'date': row.created_at.isoformat()} for row in paid]
        if own_role in ('director', 'manager'):
            result['version'] = roster_version(db)
        if own_role == 'director':
            result.update({'public_enabled': public_enabled(db), 'group_linked': bool(main_chat)})
            stored = {r.user_id: r for r in db.query(SalariedAdmin).filter_by(chat_id=main_chat).order_by(SalariedAdmin.id.desc()).all()}
            people = sorted(staff_ids(db))
            names = label_many(db, people)
            managers = manager_ids(db)
            reviews = dict(db.query(BankAudit.actor_id, func.count(BankAudit.id)).filter(
                BankAudit.actor_id.in_(people),
                BankAudit.action.in_(('loan_approve', 'loan_reject'))).group_by(
                BankAudit.actor_id).all()) if people else {}
            result['staff'] = []
            for sid in people:
                salary = stored.get(sid)
                result['staff'].append({**names[sid],
                    'role': 'director' if sid in ROOT_IDS else 'manager' if sid in managers else 'employee',
                    'protected': sid in set(config.ADMIN_IDS) | set(ROOT_IDS),
                    'monthly_salary': salary.monthly_salary if salary else 0,
                    'last_paid_at': salary.last_paid_at.isoformat() if salary and salary.last_paid_at else None,
                    'reviewed': reviews.get(sid, 0)})
            first = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            from clicker_api import core_chat_id
            staff = {r['id'] for r in result['staff']}
            paid = db.query(PlusPoint.id, PlusPoint.amount, PlusPoint.receiver_id).filter(
                PlusPoint.chat_id == core_chat_id(db), PlusPoint.reason == 'salary',
                PlusPoint.created_at >= first, PlusPoint.receiver_id.in_(staff)).all()
            monthly = db.query(BankSalaryTaxRecord.salary_plus_id, BankSalaryTaxRecord.user_id,
                BankSalaryTaxRecord.net, BankSalaryTaxRecord.tax).filter(
                BankSalaryTaxRecord.created_at >= first).all()
            receipt_ids = {rec.salary_plus_id for rec in monthly}
            result['payroll_summary'] = {
                'monthly_assigned': sum(r['monthly_salary'] for r in result['staff']),
                'estimated_tax_monthly': sum(r['monthly_salary'] * tax_bps // 10000
                                             for r in result['staff']),
                'tax_bps': tax_bps,
                'paid_this_month': sum(r.net for r in monthly if r.user_id in staff)
                   + sum(r.amount for r in paid if r.receiver_id in staff
                      and r.id not in receipt_ids),
                'tax_withheld_this_month': sum(r.tax for r in monthly if r.user_id in staff),
                'payments_this_month': sum(1 for r in paid if r.receiver_id in staff),
            }
        return result


async def state(req):
    return web.json_response(summary(principal(req)), headers={'Cache-Control': 'no-store'})


async def admin(req):
    uid = principal(req)
    try:
        result = mutate(uid, await req.json())
        return web.json_response(result, headers={'Cache-Control': 'no-store'})
    except PermissionError as exc:
        return web.json_response({'error': str(exc)}, status=403)
    except Conflict as exc:
        return web.json_response({'error': str(exc)}, status=409)
    except (ValueError, TypeError) as exc:
        return web.json_response({'error': str(exc)}, status=400)


async def people(req):
    uid = principal(req)
    if uid not in ROOT_IDS: raise web.HTTPForbidden()
    query = req.query.get('q', '').strip()[:100]
    if len(query) < 2:
        return web.json_response({'people': []})
    found = {}
    with SessionLocal() as db:
        ids = staff_ids(db)
        from account_access import access_reason
        for model in (NicknameRegistry, Participant):
            clause = model.user_id == int(query) if query.isdigit() and int(query) <= 2**63-1 else or_(model.game_nickname.icontains(query, autoescape=True), model.name.icontains(query, autoescape=True))
            if model is Participant and query.startswith('@'):
                clause = func.lower(Participant.username) == query[1:].lower()
            for row in db.query(model).filter(model.user_id > 0, clause).limit(30):
                if row.user_id not in found and not access_reason(db, row.user_id):
                    found[row.user_id] = {**label(db, row.user_id), 'is_staff': row.user_id in ids}
    return web.json_response({'people': list(found.values())[:30]}, headers={'Cache-Control': 'no-store'})


async def audit(req):
    uid = principal(req)
    if uid not in ROOT_IDS: raise web.HTTPForbidden()
    raw = req.query.get('before', '')
    before = int(raw) if raw.isdigit() and int(raw) < 2**63 else None
    with SessionLocal() as db:
        query = db.query(BankAudit)
        if before: query = query.filter(BankAudit.id < before)
        rows = query.order_by(BankAudit.id.desc()).limit(31).all()
        # A statement can contain 30 actors; load their public labels in
        # one batch rather than making 60 remote nickname/profile queries.
        actors = label_many(db, [row.actor_id for row in rows[:30]])
        return web.json_response({'entries': [{'id': row.id, 'actor': actors[row.actor_id], 'target_id': row.target_id,
            'action': row.action, 'details': json.loads(row.details), 'date': row.created_at.isoformat() + 'Z'} for row in rows[:30]],
            'next': rows[29].id if len(rows) > 30 else None}, headers={'Cache-Control': 'no-store'})


def access_view(uid):
    """Only aggregate approved own requests for staff, pending queue for roots."""
    with SessionLocal() as db:
        if uid not in staff_ids(db): raise PermissionError('Доступно только персоналу банка')
        query = db.query(BankClientAccess)
        if uid not in ROOT_IDS: query = query.filter(BankClientAccess.requester_id == uid)
        rows = query.order_by(BankClientAccess.id.desc()).limit(120).all()
        # A full approvals queue contains up to 120 rows; avoid 240
        # round-trips by loading requesters and customers together.
        names = label_many(db, [r.requester_id for r in rows] +
                              [r.customer_id for r in rows])
        return {'requests': [{'id': r.id, 'requester_id': r.requester_id,
             'requester': names[r.requester_id],
             'customer_id': r.customer_id, 'customer': names[r.customer_id],
             'scope': r.scope, 'reason': r.reason, 'status': r.status,
             'expires_at': r.expires_at.isoformat()+'Z' if r.expires_at else None,
             'created_at': r.created_at.isoformat()+'Z',
             'reviewer_id': r.reviewer_id} for r in rows]}


def access_mutate(uid, data):
    from clicker_api import core_chat_id, core_delta
    from bank_finance import wallet_balance
    if not isinstance(data, dict): raise ValueError('Некорректный запрос')
    action, key = data.get('action'), data.get('request_key')
    if action not in ('request', 'approve', 'reject', 'revoke', 'adjust', 'credit_score') or not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', key):
        raise ValueError('Неизвестное действие или ключ')
    digest = hashlib.sha256(encode(data).encode()).hexdigest()
    with SessionLocal() as db:
        lock(db)
        if uid not in staff_ids(db): raise PermissionError('Доступно только сотрудникам банка')
        previous = db.query(BankAudit).filter_by(actor_id=uid, request_key=key).first()
        if previous:
            if previous.digest != digest: raise Conflict('Ключ использован для другого действия')
            return {'ok': True, 'replayed': True, **json.loads(previous.details)['after']}
        # A migration freezes both admin-originated account changes and
        # target account records; requester and target must share the lock.
        from party_android_recovery_barrier import guard_writes
        guard_writes(db.connection(), uid)
        now = datetime.utcnow()
        before, after, target = {}, {}, None
        if action == 'request':
            if uid in ROOT_IDS: raise ValueError('Суперадминистратор имеет доступ без заявки')
            target = customer_target(db, data.get('user_id'))
            guard_writes(db.connection(), target)
            if target == uid: raise ValueError('Собственный счёт уже доступен в кабинете')
            scope, reason = data.get('scope'), data.get('reason')
            if scope not in ('view', 'manage'): raise ValueError('Укажите тип доступа')
            if not isinstance(reason, str) or not 8 <= len(reason.strip()) <= 250:
                raise ValueError('Укажите причину запроса от 8 до 250 символов')
            if db.query(BankClientAccess.id).filter(
                BankClientAccess.requester_id == uid, BankClientAccess.customer_id == target,
                BankClientAccess.status == 'pending').first():
                raise Conflict('Запрос к этому игроку уже ожидает решения')
            if client_permission(db, uid, target, modify=scope=='manage'):
                raise Conflict('У вас уже есть действующее разрешение')
            grant = BankClientAccess(requester_id=uid, customer_id=target, scope=scope,
                     status='pending', reason=reason.strip())
            db.add(grant); db.flush()
            after = {'access_id': grant.id, 'customer_id': target, 'scope': scope, 'status': 'pending'}
        elif action in ('approve', 'reject', 'revoke'):
            if uid not in ROOT_IDS: raise PermissionError('Разрешения выдаёт только суперадминистратор')
            access_id = data.get('access_id')
            if type(access_id) is not int: raise ValueError('Не указан запрос')
            grant = db.get(BankClientAccess, access_id)
            if not grant: raise ValueError('Запрос не найден')
            # Never permit accidental privilege escalation to another staff/root account.
            if grant.customer_id in staff_ids(db):
                raise PermissionError('Счёт персонала нельзя открыть по запросу')
            if action in ('approve', 'reject') and grant.status != 'pending':
                raise Conflict('Запрос уже рассмотрен')
            if action == 'revoke' and grant.status != 'approved':
                raise Conflict('Разрешение уже отозвано')
            target = grant.customer_id
            guard_writes(db.connection(), target)
            before = {'access_id': grant.id, 'status': grant.status}
            grant.status = {'approve':'approved','reject':'rejected','revoke':'revoked'}[action]
            grant.reviewer_id, grant.reviewed_at = uid, now
            if action == 'approve':
                minutes = data.get('minutes', 60)
                if type(minutes) is not int or not 5 <= minutes <= 1440:
                    raise ValueError('Доступ выдаётся на срок от 5 минут до 24 часов')
                grant.expires_at = now + timedelta(minutes=minutes)
            after = {'access_id': grant.id, 'customer_id': target, 'scope': grant.scope,
                     'status': grant.status, 'expires_at': grant.expires_at.isoformat()+'Z' if grant.expires_at else None}
        elif action == 'credit_score':
            if uid not in ROOT_IDS:
                raise PermissionError('Кредитный рейтинг может изменять только суперадмин')
            from bank_finance import CreditScoreReview, credit_rating
            target = customer_target(db, data.get('user_id'))
            guard_writes(db.connection(), target)
            score = data.get('score')
            reason = data.get('reason')
            if type(score) is not int or not 0 <= score <= 100:
                raise ValueError('Рейтинг: целое число от 0 до 100%')
            if not isinstance(reason, str) or not 12 <= len(reason.strip()) <= 250:
                raise ValueError('Обязательна причина изменения рейтинга от 12 до 250 символов')
            rating = credit_rating(db, target)
            before = {'score': rating['score'], 'penalty': rating['total_delinquency_penalty']}
            review = db.get(CreditScoreReview, target)
            if review is None:
                review = CreditScoreReview(user_id=target)
                db.add(review)
            review.score, review.penalty_at_review = score, rating['total_delinquency_penalty']
            review.actor_id, review.reason, review.updated_at = uid, reason.strip(), now
            after = {'customer_id': target, 'score': score, 'previous_score': before['score'],
                     'reason': reason.strip(), 'new_penalties_remain_active': True}
        else:
            target = data.get('user_id')
            target = customer_target(db, target) if uid not in ROOT_IDS else target
            if type(target) is not int or not 0 < target < 2**63:
                raise ValueError('Некорректный получатель')
            guard_writes(db.connection(), target)
            # Staff corrections must not mint wallets for nonexistent players.
            if target not in staff_ids(db) and not registered_client(db, target):
                raise ValueError('Банковская карточка не найдена: нужен игровой ник и тег SCM.')
            if uid not in ROOT_IDS and not client_permission(db, uid, target, modify=True):
                raise PermissionError('Нужен действующий доступ с правом исправления')
            if target in ROOT_IDS and uid not in ROOT_IDS:
                raise PermissionError('Счёт суперадминистратора защищён')
            amount, reason = data.get('amount'), data.get('reason')
            if type(amount) is not int or amount == 0 or abs(amount) > 10_000:
                raise ValueError('Корректировка: от −10 000 до +10 000 Е, кроме нуля')
            if not isinstance(reason, str) or not 12 <= len(reason.strip()) <= 250:
                raise ValueError('Укажите причину исправления от 12 до 250 символов')
            old = wallet_balance(db, target)
            if old + amount < 0: raise ValueError('Нельзя списать больше имеющегося баланса')
            core_delta(None, target, amount, giver=uid, reason='bank_adjustment', bot_db=db)
            before = {'balance': old}
            after = {'customer_id': target, 'amount': amount, 'balance_before': old,
                     'balance_after': old + amount, 'reason': reason.strip()}
        db.add(BankAudit(actor_id=uid, target_id=target,
           action={'request':'access_request','approve':'access_approve',
                   'reject':'access_reject','revoke':'access_revoke','adjust':'client_adjust',
                    'credit_score':'credit_review'}[action],
           request_key=key, digest=digest, details=encode({'before':before,'after':after})))
        db.commit()
        return {'ok': True, **after}


async def access(req):
    uid = principal(req)
    if req.method == 'GET':
        try: return web.json_response(access_view(uid), headers={'Cache-Control':'no-store'})
        except PermissionError as exc: return web.json_response({'error':str(exc)}, status=403)
    try: return web.json_response(access_mutate(uid, await req.json()), headers={'Cache-Control':'no-store'})
    except PermissionError as exc: return web.json_response({'error':str(exc)}, status=403)
    except Conflict as exc: return web.json_response({'error':str(exc)}, status=409)
    except __import__('party_android_recovery_barrier').WriteBarrierError as exc:
        if str(exc) != 'account_frozen': raise
        return web.json_response({'error':'Аккаунт временно заморожен для переноса Telegram ID'}, status=409)
    except (ValueError, TypeError) as exc: return web.json_response({'error':str(exc)}, status=400)


async def client_profile(req):
    uid = principal(req)
    raw = req.query.get('user_id', '')
    if not raw.isdigit() or not 0 < int(raw) < 2**63:
        raise web.HTTPBadRequest(text='Укажите ID игрока')
    target = int(raw)
    with SessionLocal() as db:
        if uid not in staff_ids(db) or not client_permission(db, uid, target):
            raise web.HTTPForbidden(text='Нет разрешения на просмотр этого счёта')
        from bank_finance import Contract, serialize, wallet_balance, credit_rating
        from clicker_api import core_chat_id
        items = db.query(Contract).filter_by(user_id=target).order_by(Contract.id.desc()).limit(100).all()
        history = db.query(PlusPoint).filter_by(chat_id=core_chat_id(db), receiver_id=target).filter(
            PlusPoint.reason.notin_(('clicker_tap', 'clicker_auto_credit'))).order_by(
            PlusPoint.id.desc()).limit(25).all()
        return web.json_response({'person':label(db, target), 'balance':wallet_balance(db,target),
             'credit_rating':credit_rating(db, target),
             'contracts':[serialize(c) for c in items],
             'history':[{'id':h.id,'source':h.reason,'amount':h.amount,
                         'date':h.created_at.isoformat()+'Z'} for h in history],
             'can_adjust': uid in ROOT_IDS or client_permission(db, uid, target, modify=True)},
             headers={'Cache-Control':'no-store'})


async def clients(req):
    """Live virtual bank cards for all users registered with a game nick+tag.

    No separate account balance is created: balances come from the same
    authoritative E wallet used by SCM Bot, Clicker and the games.
    Customer names/IDs are visible to staff, but balances and bank contracts
    are returned ONLY to superadmins. Everyone else must request permission
    to inspect a specific customer account.
    """
    uid = principal(req)
    with SessionLocal() as db:
        if uid not in staff_ids(db):
            raise web.HTTPForbidden()
        query = req.query.get('q', '').strip()[:80]
        raw_after = req.query.get('after', '').strip()
        if raw_after and (not raw_after.isdigit() or int(raw_after) <= 0
                          or int(raw_after) >= 2**63):
            raise web.HTTPBadRequest(text='Некорректный курсор')
        after = int(raw_after) if raw_after else None
        # The nickname registration topic is authoritative, but registered
        # participant profiles also qualify if nickname and tag are recorded.
        # UNION removes duplicate profiles without duplicating wallets.
        nicknames = select(NicknameRegistry.user_id).where(
            NicknameRegistry.game_nickname.isnot(None),
            func.length(func.trim(NicknameRegistry.game_nickname)) > 0,
            NicknameRegistry.game_tag.isnot(None),
            func.length(func.trim(NicknameRegistry.game_tag)) > 0)
        participants = select(Participant.user_id).where(
            Participant.game_nickname.isnot(None),
            func.length(func.trim(Participant.game_nickname)) > 0,
            Participant.game_tag.isnot(None),
            func.length(func.trim(Participant.game_tag)) > 0,
            Participant.external_member.is_(False))
        registered = union(nicknames, participants).subquery('registered_bank_users')
        condition = [registered.c.user_id > 0]
        if query:
            if query.isdigit() and int(query) < 2**63:
                condition.append(registered.c.user_id == int(query))
            else:
                term = query.lstrip('@').strip()
                if len(term) < 2: return web.json_response({'people': [], 'next': None})
                needle = '%' + term.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
                nickmatch = select(NicknameRegistry.user_id).where(or_(
                    NicknameRegistry.game_nickname.ilike(needle, escape='\\'),
                    NicknameRegistry.game_tag.ilike(needle, escape='\\')))
                participantmatch = select(Participant.user_id).where(or_(
                    Participant.game_nickname.ilike(needle, escape='\\'),
                    Participant.game_tag.ilike(needle, escape='\\'),
                    Participant.username.ilike(needle, escape='\\')))
                matching = union(nickmatch, participantmatch).subquery('matching_bank_users')
                condition.append(registered.c.user_id.in_(select(matching.c.user_id)))
        authorized = uid in ROOT_IDS
        people = []
        offset = after
        hidden_staff = staff_ids(db) if not authorized else set()
        # Paginated, batched labels, wallet sums and credit scores: a large
        # roster must not perform 100+ remote PostgreSQL round-trips.
        from account_access import complete_identity
        for _ in range(8):
            rows = db.execute(select(registered.c.user_id).where(*condition,
                  registered.c.user_id > (offset or 0))
                .order_by(registered.c.user_id).limit(32)).scalars().all()
            if not rows:
                break
            nickname_rows = db.query(NicknameRegistry).filter(
                NicknameRegistry.user_id.in_(rows)).all()
            participant_rows = db.query(Participant).filter(
                Participant.user_id.in_(rows),
                Participant.external_member.is_(False)).all()
            qualified = {p.user_id for p in nickname_rows if complete_identity(p.game_nickname, p.game_tag)}
            qualified.update(p.user_id for p in participant_rows if complete_identity(p.game_nickname, p.game_tag))
            visible = [int(candidate) for candidate in rows
                       if candidate in qualified and candidate not in hidden_staff]
            labels = label_many(db, visible)
            balances = {}
            ratings = {}
            if authorized and visible:
                from clicker_api import core_chat_id
                from bank_finance import bulk_credit_ratings
                from models import PlusPoint
                statement = select(PlusPoint.receiver_id, func.sum(PlusPoint.amount)).where(
                    PlusPoint.receiver_id.in_(visible)).group_by(PlusPoint.receiver_id)
                cid = core_chat_id(db)
                if cid:
                    statement = statement.where(PlusPoint.chat_id == cid)
                balances = {int(uid): max(0, int(total or 0))
                            for uid, total in db.execute(statement).all()}
                ratings = bulk_credit_ratings(db, visible)
            for candidate in rows:
                offset = int(candidate)
                if candidate not in labels:
                    continue
                card = {**labels[candidate], 'registered': True}
                if authorized:
                    card['balance'] = balances.get(candidate, 0)
                    card['credit_score'] = ratings[candidate]['score']
                people.append(card)
                if len(people) >= 30:
                    break
            if len(people) >= 30 or len(rows) < 32:
                break

        next_cursor = offset if len(people) >= 30 else None
        return web.json_response({'people': people, 'next': next_cursor,
                                  'auto_registered': True},
                                 headers={'Cache-Control': 'no-store'})

async def payroll(req):
    """Let a director explicitly run the *existing* SCM Bot payroll scheduler.

    Both interfaces use SalariedAdmin and PlusPoint(reason='salary'), so the
    normal once-per-month guard and shared E wallet are not duplicated here.
    """
    uid = principal(req)
    if uid not in ROOT_IDS: raise web.HTTPForbidden()
    data = await req.json()
    key = data.get('request_key') if isinstance(data, dict) else None
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', key):
        return web.json_response({'error': 'Некорректный ключ операции'}, status=400)
    with SessionLocal() as db:
        if not group_id(db):
            return web.json_response({'error': 'Сначала привяжите основную группу SCM Bot'}, status=400)
        previous = db.query(BankAudit).filter_by(actor_id=uid, request_key=key).first()
        if previous:
            if previous.digest != hashlib.sha256(encode(data).encode()).hexdigest():
                return web.json_response({'error': 'Ключ уже использован'}, status=409)
            return web.json_response({'ok': True, 'replayed': True, **json.loads(previous.details)['after']})
        cid = group_id(db)
    from handlers import _pay_due_salaries, now_local
    started = datetime.utcnow()
    try:
        paid = await asyncio.to_thread(_pay_due_salaries, cid, now_local())
    except Exception:
        logging.getLogger('scm.bank').exception('BANK_MANUAL_PAYROLL_FAILED')
        return web.json_response({'error': 'Не удалось проверить зарплаты. Повторите запрос.'}, status=503)
    with SessionLocal() as db:
        from models import BankSalaryTaxRecord
        ids = [int(person) for person, _ in paid]
        recent = db.query(BankSalaryTaxRecord).filter(
            BankSalaryTaxRecord.user_id.in_(ids),
            BankSalaryTaxRecord.created_at >= started - timedelta(seconds=2)).all() if ids else []
        by_user = {r.user_id: r for r in recent}
        payments = [
            {'user_id': int(person), 'gross': int(amount),
             'tax': by_user[person].tax if person in by_user else 0,
             'net': by_user[person].net if person in by_user else int(amount)}
            for person, amount in paid
        ]
        details = {'paid': payments,
                   'count': len(payments),
                   'gross': sum(r['gross'] for r in payments),
                   'tax': sum(r['tax'] for r in payments),
                   'total': sum(r['net'] for r in payments)}
        try:
            db.add(BankAudit(actor_id=uid, target_id=None, action='payroll_run', request_key=key,
                digest=hashlib.sha256(encode(data).encode()).hexdigest(),
                details=encode({'before': {}, 'after': details})))
            db.commit()
        except Exception:
            db.rollback()
            previous = db.query(BankAudit).filter_by(actor_id=uid, request_key=key).first()
            if previous:
                details = json.loads(previous.details)['after']
            else:
                logging.getLogger('scm.bank').exception('BANK_PAYROLL_AUDIT_FAILED')
                return web.json_response({'error': 'Выплаты проверены, но журнал не записан. Проверьте историю и не повторяйте без сверки.'}, status=503)
    return web.json_response({'ok': True, **details}, headers={'Cache-Control': 'no-store'})


async def ledger(req):
    """Director-only paginated statement; private per-user history stays /wallet."""
    uid = principal(req)
    if uid not in ROOT_IDS: raise web.HTTPForbidden()
    raw = req.query.get('before', '')
    if raw and (not raw.isdigit() or not 0 < int(raw) < 2**63):
        raise web.HTTPBadRequest(text='Неверный идентификатор')
    before = int(raw) if raw else None
    source = req.query.get('source', '').strip()[:40]
    if source and not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', source):
        raise web.HTTPBadRequest(text='Неверный источник')
    raw_user_id = req.query.get('user_id', '').strip()
    if raw_user_id and (not raw_user_id.isdigit() or not 0 < int(raw_user_id) < 2**63):
        raise web.HTTPBadRequest(text='Неверный игрок')
    selected_user = int(raw_user_id) if raw_user_id else None
    if source in ('clicker_tap', 'clicker_auto_credit'):
        raise web.HTTPBadRequest(text='Доход от кликов не относится к операциям банка')
    with SessionLocal() as db:
        from models import BankLedger
        # BankLedger is an SQLAlchemy Table, so select directly.
        stmt = select(BankLedger).where(BankLedger.c.source.notin_(
            ('clicker_tap','clicker_auto_credit')))
        if before: stmt = stmt.where(BankLedger.c.id < before)
        if source: stmt = stmt.where(BankLedger.c.source == source)
        if selected_user: stmt = stmt.where(BankLedger.c.user_id == selected_user)
        rows = db.execute(stmt.order_by(BankLedger.c.id.desc()).limit(31)).all()
        entries = [dict(r._mapping, date=r._mapping['created_at'].isoformat() + 'Z') for r in rows[:30]]
        # Ledger reads are frequent in the director panel: replace N+1
        # nickname/profile lookups with two bounded queries per page.
        payers = label_many(db, [entry['user_id'] for entry in entries
                                 if entry.get('user_id')])
        from models import BankPurchaseDetail
        receipt_ids = {}
        for entry in entries:
            entry.pop('created_at', None)
            entry['payer'] = payers.get(entry['user_id']) if entry.get('user_id') else None
            match = re.fullmatch(r'plus:([0-9]+):[a-z0-9]+', entry['event_key'])
            if match: receipt_ids[int(match.group(1))] = entry
        if receipt_ids:
            details = db.query(BankPurchaseDetail).filter(
                BankPurchaseDetail.plus_point_id.in_(list(receipt_ids))).all()
            for item in details:
                receipt_ids[item.plus_point_id]['item'] = item.item
        return web.json_response({'entries': entries,
            'next': rows[29]._mapping['id'] if len(rows) > 30 else None,
            'user_id': selected_user,
            'person': label(db, selected_user) if selected_user else None,
            'excluded_auto_income': True}, headers={'Cache-Control': 'no-store'})


async def wallet(req):
    from clicker_api import core_chat_id
    uid = principal(req)
    raw = req.query.get('before', '')
    before = int(raw) if raw.isdigit() and int(raw) < 2**63 else None
    with SessionLocal() as db:
        query = db.query(PlusPoint).filter_by(receiver_id=uid, chat_id=core_chat_id(db)).filter(
            PlusPoint.reason.notin_(('clicker_tap', 'clicker_auto_credit')))
        if before: query = query.filter(PlusPoint.id < before)
        rows = query.order_by(PlusPoint.id.desc()).limit(31).all()
        return web.json_response({'entries': [{'id': r.id, 'amount': r.amount, 'source': r.reason,
            'date': r.created_at.isoformat()} for r in rows[:30]], 'next': rows[29].id if len(rows) > 30 else None},
            headers={'Cache-Control': 'no-store'})


async def exchange(req):
    from bank_exchange import trade
    uid = principal(req)
    try:
        return web.json_response(trade(uid, await req.json()),
            headers={'Cache-Control': 'no-store'})
    except PermissionError as exc:
        return web.json_response({'error': str(exc)}, status=403)
    except Conflict as exc:
        return web.json_response({'error': str(exc)}, status=409)
    except (ValueError, TypeError) as exc:
        return web.json_response({'error': str(exc)}, status=400)


async def finance(req):
    from bank_finance import operate
    uid = principal(req)
    try: return web.json_response(operate(uid, await req.json()), headers={'Cache-Control': 'no-store'})
    except PermissionError as exc: return web.json_response({'error': str(exc)}, status=403)
    except Conflict as exc: return web.json_response({'error': str(exc)}, status=409)
    except __import__('party_android_recovery_barrier').WriteBarrierError as exc:
        if str(exc) != 'account_frozen': raise
        return web.json_response({'error':'Аккаунт временно заморожен для переноса Telegram ID'}, status=409)
    except (ValueError, TypeError) as exc: return web.json_response({'error': str(exc)}, status=400)


def install_routes(app):
    from clicker_api import _offload
    init_bank()
    async def page(req):
        return web.FileResponse(Path(__file__).with_name('bank.html'),
            headers={'Cache-Control': 'no-store, max-age=0',
                     'X-SCM-Bank-UI': BANK_UI_REVISION})
    app.router.add_get('/bank', page)
    async def lifecycle(application):
        async def worker():
            from bank_finance import settle_deposits, settle_monthly_loans
            while True:
                try: await asyncio.to_thread(settle_deposits)
                except asyncio.CancelledError: raise
                except Exception: logging.getLogger('scm.bank').exception('BANK_DEPOSIT_SETTLEMENT_FAILED')
                try: await asyncio.to_thread(settle_monthly_loans)
                except asyncio.CancelledError: raise
                except Exception: logging.getLogger('scm.bank').exception('BANK_LOAN_INSTALLMENT_FAILED')
                await asyncio.sleep(60)
        task = asyncio.create_task(worker())
        yield
        task.cancel()
        try: await task
        except asyncio.CancelledError: pass
    app.cleanup_ctx.append(lifecycle)
    for method, path, handler in [('get', 'state', state), ('get', 'wallet', wallet), ('get', 'ledger', ledger), ('get', 'people', people), ('get', 'clients', clients), ('get', 'client', client_profile), ('get', 'access', access), ('post', 'access', access), ('get', 'audit', audit), ('post', 'payroll', payroll), ('post', 'admin', admin), ('post', 'finance', finance), ('post', 'exchange', exchange)]:
        getattr(app.router, 'add_' + method)('/api/bank/' + path, _offload(handler))
