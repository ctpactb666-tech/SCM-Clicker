"""SCM Bank: separate Mini App, live bot personnel and director-only controls.

No second staff directory or payroll is created. Financial product issuance and
treasury postings are intentionally not enabled by this personnel rollout.
"""
import asyncio
import logging
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from aiohttp import web
from sqlalchemy import Column, Integer, BigInteger, String, Text, DateTime, UniqueConstraint, or_, func, text
from sqlalchemy.orm import declarative_base

from config import config, SCM_ROOT_ADMINS
from models import SessionLocal, engine, Settings, Participant, NicknameRegistry, SalariedAdmin, PlusPoint

Base = declarative_base()
FLAG = 'scm_bank_public_enabled'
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


def init_bank():
    from bank_finance import Base as FinanceBase
    from models import Base as BotBase
    BotBase.metadata.create_all(engine, checkfirst=True)
    Base.metadata.create_all(engine, checkfirst=True)
    FinanceBase.metadata.create_all(engine, checkfirst=True)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def setting(db, key, default=''):
    value = db.query(Settings.value).filter_by(key=key).scalar()
    return default if value is None else value


def public_enabled(db):
    return setting(db, FLAG) == '1'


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
    person = db.query(NicknameRegistry).filter_by(user_id=uid).first()
    if not person:
        person = db.query(Participant).filter_by(user_id=uid).first()
    return {'id': uid, 'name': str(getattr(person, 'game_nickname', None) or getattr(person, 'name', None) or f'ID {uid}'),
            'username': str(getattr(person, 'username', None) or '')}


def roster_version(db):
    salaries = [(r.user_id, r.monthly_salary) for r in db.query(SalariedAdmin).filter_by(chat_id=group_id(db)).order_by(SalariedAdmin.user_id, SalariedAdmin.id)]
    return hashlib.sha256(encode([sorted(staff_ids(db)), sorted(manager_ids(db)), public_enabled(db), group_id(db), salaries, setting(db, 'scm_bank_terms_v1')]).encode()).hexdigest()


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
    if action not in ('hire', 'dismiss', 'salary', 'visibility', 'finance_config', 'capital', 'manager', 'deposit_products') or not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', key):
        raise ValueError('Некорректное действие или ключ запроса')
    digest = hashlib.sha256(encode(data).encode()).hexdigest()
    target = data.get('user_id')
    with SessionLocal() as db:
        lock(db)
        if actor not in ROOT_IDS and not (action == 'deposit_products' and actor in manager_ids(db)):
            raise PermissionError('Это действие доступно только директору банка.')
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
            from bank_finance import validate_config, CONFIG, configuration
            before = configuration(db)
            after = validate_config(data.get('config'))
            row = db.query(Settings).filter_by(key=CONFIG).first()
            if row: row.value = encode(after)
            else: db.add(Settings(key=CONFIG, value=encode(after)))
            target = None
        elif action == 'capital':
            from models import BankTotals, BankLedger
            from bank_ledger import post
            amount = data.get('amount')
            if type(amount) is not int or not 1 <= amount <= 10**13:
                raise ValueError('Сумма капитала: от 1 до 10 000 000 000 000 Е')
            post(db.connection(), BankTotals, BankLedger, amount * 100, 'director_capital', 'capital:' + str(actor) + ':' + key, actor)
            after = {'amount': amount}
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
        raise web.HTTPUnauthorized(text=encode({'error': 'Откройте SCM Банк через SCM Bot в Telegram'}), content_type='application/json')
    uid = int(user['id'])
    with SessionLocal() as db:
        staff = uid in staff_ids(db)
        from bank_finance import has_obligations
        if not allowed(db, uid) and not has_obligations(db, uid):
            raise web.HTTPForbidden(text=encode({'error': 'SCM Банк пока закрыт для пользователей'}), content_type='application/json')
    (require_unblocked_game_account if staff else require_primary_game_profile)(uid)
    return uid


def summary(uid):
    from roulette import _wallet_read
    from clicker_api import core_chat_id
    with SessionLocal() as db:
        own_role = role(db, uid)
        result = {'role': own_role, 'person': label(db, uid), 'balance': _wallet_read(db, uid)}
        from bank_finance import view
        result.update(view(db, uid, own_role))
        if own_role == 'customer':
            return result
        payroll = db.query(SalariedAdmin).filter_by(chat_id=group_id(db), user_id=uid).order_by(SalariedAdmin.id).first()
        result['payroll'] = {'monthly_salary': payroll.monthly_salary if payroll else 0,
                             'last_paid_at': payroll.last_paid_at.isoformat() if payroll and payroll.last_paid_at else None}
        paid = db.query(PlusPoint).filter_by(chat_id=core_chat_id(db), receiver_id=uid, reason='salary').order_by(PlusPoint.id.desc()).limit(12).all()
        result['salary_payments'] = [{'id': row.id, 'amount': row.amount, 'date': row.created_at.isoformat()} for row in paid]
        if own_role in ('director', 'manager'):
            result['version'] = roster_version(db)
        if own_role == 'director':
            result.update({'public_enabled': public_enabled(db), 'version': roster_version(db), 'group_linked': bool(group_id(db))})
            stored = {r.user_id: r for r in db.query(SalariedAdmin).filter_by(chat_id=group_id(db)).order_by(SalariedAdmin.id.desc()).all()}
            result['staff'] = []
            for sid in sorted(staff_ids(db)):
                salary = stored.get(sid)
                result['staff'].append({**label(db, sid), 'role': role(db, sid),
                    'protected': sid in set(config.ADMIN_IDS) | set(ROOT_IDS),
                    'monthly_salary': salary.monthly_salary if salary else 0,
                    'last_paid_at': salary.last_paid_at.isoformat() if salary and salary.last_paid_at else None,
                    'reviewed': db.query(BankAudit.id).filter(BankAudit.actor_id == sid, BankAudit.action.in_(('loan_approve', 'loan_reject'))).count()})
            first = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            from clicker_api import core_chat_id
            paid = db.query(PlusPoint).filter(PlusPoint.chat_id == core_chat_id(db),
                PlusPoint.reason == 'salary', PlusPoint.created_at >= first).all()
            staff = {r['id'] for r in result['staff']}
            result['payroll_summary'] = {
                'monthly_assigned': sum(r['monthly_salary'] for r in result['staff']),
                'paid_this_month': sum(r.amount for r in paid if r.receiver_id in staff),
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
        return web.json_response({'entries': [{'id': row.id, 'actor': label(db, row.actor_id), 'target_id': row.target_id,
            'action': row.action, 'details': json.loads(row.details), 'date': row.created_at.isoformat() + 'Z'} for row in rows[:30]],
            'next': rows[29].id if len(rows) > 30 else None}, headers={'Cache-Control': 'no-store'})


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
    try:
        paid = await asyncio.to_thread(_pay_due_salaries, cid, now_local())
    except Exception:
        logging.getLogger('scm.bank').exception('BANK_MANUAL_PAYROLL_FAILED')
        return web.json_response({'error': 'Не удалось проверить зарплаты. Повторите запрос.'}, status=503)
    details = {'paid': [{'user_id': int(person), 'amount': int(amount)} for person, amount in paid],
               'count': len(paid), 'total': sum(int(amount) for _, amount in paid)}
    with SessionLocal() as db:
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
    with SessionLocal() as db:
        from models import BankLedger
        # BankLedger is an SQLAlchemy Table, so select directly.
        stmt = select(BankLedger)
        if before: stmt = stmt.where(BankLedger.c.id < before)
        if source: stmt = stmt.where(BankLedger.c.source == source)
        rows = db.execute(stmt.order_by(BankLedger.c.id.desc()).limit(31)).all()
        entries = [dict(r._mapping, date=r._mapping['created_at'].isoformat() + 'Z') for r in rows[:30]]
        for entry in entries: entry.pop('created_at', None)
        return web.json_response({'entries': entries,
            'next': rows[29]._mapping['id'] if len(rows) > 30 else None}, headers={'Cache-Control': 'no-store'})


async def wallet(req):
    from clicker_api import core_chat_id
    uid = principal(req)
    raw = req.query.get('before', '')
    before = int(raw) if raw.isdigit() and int(raw) < 2**63 else None
    with SessionLocal() as db:
        query = db.query(PlusPoint).filter_by(receiver_id=uid, chat_id=core_chat_id(db))
        if before: query = query.filter(PlusPoint.id < before)
        rows = query.order_by(PlusPoint.id.desc()).limit(31).all()
        return web.json_response({'entries': [{'id': r.id, 'amount': r.amount, 'source': r.reason,
            'date': r.created_at.isoformat()} for r in rows[:30]], 'next': rows[29].id if len(rows) > 30 else None},
            headers={'Cache-Control': 'no-store'})


async def finance(req):
    from bank_finance import operate
    uid = principal(req)
    try: return web.json_response(operate(uid, await req.json()), headers={'Cache-Control': 'no-store'})
    except PermissionError as exc: return web.json_response({'error': str(exc)}, status=403)
    except Conflict as exc: return web.json_response({'error': str(exc)}, status=409)
    except (ValueError, TypeError) as exc: return web.json_response({'error': str(exc)}, status=400)


def install_routes(app):
    from clicker_api import _offload
    init_bank()
    async def page(req):
        return web.FileResponse(Path(__file__).with_name('bank.html'), headers={'Cache-Control': 'no-store'})
    app.router.add_get('/bank', page)
    async def lifecycle(application):
        async def worker():
            from bank_finance import settle_deposits
            while True:
                try: await asyncio.to_thread(settle_deposits)
                except asyncio.CancelledError: raise
                except Exception: logging.getLogger('scm.bank').exception('BANK_DEPOSIT_SETTLEMENT_FAILED')
                await asyncio.sleep(60)
        task = asyncio.create_task(worker())
        yield
        task.cancel()
        try: await task
        except asyncio.CancelledError: pass
    app.cleanup_ctx.append(lifecycle)
    for method, path, handler in [('get', 'state', state), ('get', 'wallet', wallet), ('get', 'ledger', ledger), ('get', 'people', people), ('get', 'audit', audit), ('post', 'payroll', payroll), ('post', 'admin', admin), ('post', 'finance', finance)]:
        getattr(app.router, 'add_' + method)('/api/bank/' + path, _offload(handler))
