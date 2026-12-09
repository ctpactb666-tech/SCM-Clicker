"""Legacy internal SCM custody and manual E<->SCM rate administration.

SCM E Bank owns only the user's E wallet. The separate SCM Bank must own the
live SCM wallet; it has NOT been connected yet. The historic internal SCM
holdings are retained solely so customers can redeem coins bought before the
integration contract changed. New purchases MUST fail closed until a verified
cross-bank settlement service replaces this legacy trade path.
Currency is tracked in micro-SCM to avoid floats.

Financial invariants:
* Each trade is protected by the bank-wide SQL transaction lock and request ID.
* The E debit/credit and SCM balance change commit in ONE DB transaction.
* E liability backing all minted SCM is reserved from bank available capital.
* The coin price is a MANUAL director rate; its chart is historical, not market.
"""
import hashlib
import json
import re
from datetime import datetime
from sqlalchemy import Column, BigInteger, Integer, String, DateTime, UniqueConstraint, func
from sqlalchemy.orm import declarative_base
from models import SessionLocal, Settings

Base = declarative_base()
SETTINGS_KEY = 'scm_bank_fx_v1'
MICRO = 1_000_000
DEFAULT = {
    'enabled': False,
    'rate_e': 10_000,
    'buy_fee_bps': 500,
    'sell_fee_bps': 500,
}
MAX_E = 2_000_000_000
MIN_SCM_MICRO = 1_000  # 0.001 SCM.
SCM_PATTERN = re.compile(r'(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,3})?\Z')
KEY_PATTERN = re.compile(r'[A-Za-z0-9_-]{16,80}\Z')


class SCMBalance(Base):
    __tablename__ = 'scm_bank_scm_balances'
    user_id = Column(BigInteger, primary_key=True)
    micro = Column(BigInteger, nullable=False, default=0)


class SCMTrade(Base):
    __tablename__ = 'scm_bank_fx_trades'
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    request_key = Column(String(80), nullable=False)
    digest = Column(String(64), nullable=False)
    side = Column(String(8), nullable=False)
    scm_micro = Column(BigInteger, nullable=False)
    base_e = Column(BigInteger, nullable=False)
    fee_e = Column(BigInteger, nullable=False)
    signed_e = Column(BigInteger, nullable=False)
    rate_e = Column(BigInteger, nullable=False)
    fee_bps = Column(Integer, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (UniqueConstraint('user_id', 'request_key', name='uq_scm_bank_fx_request'),)


class SCMRateRevision(Base):
    __tablename__ = 'scm_bank_fx_rates'
    id = Column(Integer, primary_key=True)
    rate_e = Column(BigInteger, nullable=False)
    buy_fee_bps = Column(Integer, nullable=False)
    sell_fee_bps = Column(Integer, nullable=False)
    enabled = Column(Integer, nullable=False)
    actor_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


def init_exchange(engine):
    Base.metadata.create_all(engine, checkfirst=True)
    with SessionLocal() as db:
        if not db.query(SCMRateRevision.id).first():
            cfg = config(db)
            db.add(SCMRateRevision(rate_e=cfg['rate_e'],
                buy_fee_bps=cfg['buy_fee_bps'], sell_fee_bps=cfg['sell_fee_bps'],
                enabled=int(cfg['enabled']), actor_id=None))
            db.commit()


def config(db):
    stored = db.query(Settings.value).filter(Settings.key == SETTINGS_KEY).scalar()
    if not stored:
        return dict(DEFAULT)
    try:
        value = json.loads(stored)
    except (ValueError, TypeError):
        raise ValueError('Некорректные настройки обменника SCM')
    return validate_config(value)


def validate_config(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULT):
        raise ValueError('Укажите все параметры обменника SCM')
    if type(value['enabled']) is not bool:
        raise ValueError('Обмен: некорректный переключатель')
    if type(value['rate_e']) is not int or not 1 <= value['rate_e'] <= 1_000_000_000:
        raise ValueError('Курс 1 SCM: от 1 до 1 000 000 000 Е')
    for k in ('buy_fee_bps', 'sell_fee_bps'):
        if type(value[k]) is not int or not 500 <= value[k] <= 9900:
            raise ValueError('Комиссия обмена: от 5 до 99%')
    return dict(value)


def version(cfg):
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def micro_from_text(raw):
    if not isinstance(raw, str) or not SCM_PATTERN.fullmatch(raw):
        raise ValueError('Количество SCM: число с точностью до 0,001, например 1 или 0.250')
    whole, _, fraction = raw.partition('.')
    value = int(whole) * MICRO + int(fraction.ljust(6, '0')) if fraction else int(whole) * MICRO
    if value < MIN_SCM_MICRO:
        raise ValueError('Минимальная сумма обмена: 0,001 SCM')
    return value


def scm_text(micro):
    whole, decimals = divmod(int(micro), MICRO)
    return f'{whole}.{decimals:06d}'.rstrip('0').rstrip('.') if decimals else str(whole)


def reserve_cents(db, price_e=None):
    """100% E reserve for ALL coins, revalued at the CURRENT manual rate."""
    cfg = config(db)
    rate = cfg['rate_e'] if price_e is None else int(price_e)
    total = int(db.query(func.coalesce(func.sum(SCMBalance.micro), 0)).scalar() or 0)
    return ((total * rate + MICRO - 1) // MICRO) * 100


def holdings(db, uid):
    row = db.get(SCMBalance, uid)
    return max(0, int(row.micro or 0)) if row else 0


def has_coins(db, uid):
    return db.query(SCMBalance.user_id).filter(
        SCMBalance.user_id == uid, SCMBalance.micro > 0).first() is not None


def quote(cfg, side, micro):
    """Buy pays base+fee E; sell receives base-fee E, conservative rounding."""
    if side not in ('buy', 'sell'):
        raise ValueError('Неизвестное направление обмена')
    if type(micro) is not int or micro < MIN_SCM_MICRO:
        raise ValueError('Количество SCM меньше минимального')
    rate = cfg['rate_e']
    # Always round buy cost UP and sell consideration DOWN (never free coins).
    base = ((micro * rate + MICRO - 1) // MICRO) if side == 'buy' else (micro * rate // MICRO)
    if not 1 <= base <= MAX_E:
        raise ValueError('Сумма обмена за пределами допустимого диапазона')
    bps = cfg['buy_fee_bps'] if side == 'buy' else cfg['sell_fee_bps']
    fee = (base * bps + 9999) // 10000
    paid = base + fee if side == 'buy' else base - fee
    if not 1 <= paid <= MAX_E:
        raise ValueError('После комиссии сумма Е должна быть положительной и не превышать лимит')
    return {
        'side': side, 'scm': scm_text(micro), 'scm_micro': micro,
        'base_e': base, 'fee_e': fee, 'fee_percent': bps / 100,
        'fee_bps': bps, 'rate_e': rate, 'e_total': paid,
        'e_direction': 'pay' if side == 'buy' else 'receive',
        'rate_version': version(cfg),
    }


def chart(db, limit=45):
    rows = db.query(SCMRateRevision).order_by(SCMRateRevision.id.desc()).limit(limit).all()
    return [{
        'id': row.id,
        'date': row.created_at.isoformat() + 'Z',
        'rate_e': row.rate_e,
        'buy_fee_bps': row.buy_fee_bps,
        'sell_fee_bps': row.sell_fee_bps,
        'enabled': bool(row.enabled),
    } for row in reversed(rows)]


def snapshot(db, uid, director=False):
    cfg = config(db)
    coins = holdings(db, uid)
    recent = db.query(SCMTrade).filter(SCMTrade.user_id == uid).order_by(SCMTrade.id.desc()).limit(25).all()
    result = {
        'rate_e': cfg['rate_e'], 'buy_fee_bps': cfg['buy_fee_bps'], 'sell_fee_bps': cfg['sell_fee_bps'],
        # `enabled` is actual exchange availability; it cannot be switched on
        # by changing the director's rate settings without the second bank.
        'enabled': False, 'configured_enabled': cfg['enabled'],
        'rate_version': version(cfg), 'balance_micro': coins,
        'balance_scm': scm_text(coins), 'legacy_redeemable': coins >= MIN_SCM_MICRO,
        'chart': chart(db), 'external_connected': False, 'trade_enabled': False,
        'trades': [{
            'id': row.id, 'side': row.side, 'scm': scm_text(row.scm_micro),
            'base_e': row.base_e, 'fee_e': row.fee_e, 'e_total': abs(row.signed_e),
            'rate_e': row.rate_e, 'date': row.created_at.isoformat() + 'Z',
        } for row in recent],
    }
    if director:
        result['config'] = cfg
        total = int(db.query(func.coalesce(func.sum(SCMBalance.micro), 0)).scalar() or 0)
        result['outstanding_scm'] = scm_text(total)
        result['reserve_e'] = (total * cfg['rate_e'] + MICRO - 1) // MICRO
    return result


def save_config(db, new_settings, actor):
    new = validate_config(new_settings)
    before = config(db)
    if new == before:
        return before, new
    row = db.query(Settings).filter_by(key=SETTINGS_KEY).first()
    serialized = json.dumps(new, separators=(',', ':'), sort_keys=True)
    if row:
        row.value = serialized
    else:
        db.add(Settings(key=SETTINGS_KEY, value=serialized))
    db.add(SCMRateRevision(rate_e=new['rate_e'], buy_fee_bps=new['buy_fee_bps'],
        sell_fee_bps=new['sell_fee_bps'], enabled=int(new['enabled']), actor_id=actor))
    return before, new


def trade(uid, payload):
    from bank import encode, Conflict, BankAudit, lock, role, allowed, registered_client
    from bank_finance import budget, wallet_balance
    from clicker_api import core_delta
    from account_access import access_reason
    if not isinstance(payload, dict) or set(payload) != {'side', 'scm', 'rate_version', 'request_key'}:
        raise ValueError('Укажите направление, сумму SCM и версию курса')
    side = payload['side']
    micro = micro_from_text(payload['scm'])
    key = payload['request_key']
    if not isinstance(key, str) or not KEY_PATTERN.fullmatch(key):
        raise ValueError('Неверный ключ операции')
    if not isinstance(payload['rate_version'], str):
        raise ValueError('Неверная версия курса')
    digest = hashlib.sha256(encode(payload).encode()).hexdigest()
    with SessionLocal() as db:
        lock(db)
        prev = db.query(SCMTrade).filter_by(user_id=uid, request_key=key).first()
        if prev:
            if prev.digest != digest:
                raise Conflict('Ключ обмена использован с другими условиями')
            return {'ok': True, 'replayed': True, 'trade_id': prev.id,
                    'side': prev.side, 'scm': scm_text(prev.scm_micro),
                    'e_total': abs(prev.signed_e), 'fee_e': prev.fee_e,
                    'balance_scm': scm_text(holdings(db, uid))}
        if access_reason(db, uid):
            raise PermissionError('Аккаунт SCM заблокирован или не зарегистрирован')
        # The authoritative Telegram ID must be fully registered.
        if not registered_client(db, uid) and role(db, uid) == 'customer':
            raise PermissionError('Для обмена зарегистрируйте ник и игровой тег')
        cfg = config(db)
        if side == 'buy':
            # No external SCM wallet and no settlement acknowledgement exist.
            # Reject BEFORE touching E or minting legacy coins, even if an
            # administrator has enabled future buying in the settings.
            raise PermissionError(
                'SCM Банк ещё не подключён. Покупка SCM недоступна, Е не списаны.')
        if payload['rate_version'] != version(cfg):
            raise Conflict('Курс или комиссия изменились. Обновите котировку.')
        q = quote(cfg, side, micro)
        wallet = db.get(SCMBalance, uid)
        if side == 'buy':
            if wallet_balance(db, uid) < q['e_total']:
                raise ValueError('Недостаточно Е для покупки SCM с учётом комиссии')
            # The entire new SCM liability must be backed by E, not by
            # deposits/jackpots. The commission is bank income, not coins.
            current = budget(db)
            outstanding = int(db.query(func.coalesce(func.sum(SCMBalance.micro), 0)).scalar() or 0)
            new_reserve = (((outstanding + micro) * cfg['rate_e'] + MICRO - 1) // MICRO) * 100
            available_after = current['available_cents'] + q['e_total'] * 100 + current['scm_reserve'] - new_reserve
            if available_after < 0:
                raise ValueError('Казна банка не покрывает резерв SCM. Обмен временно ограничен.')
            if wallet is None:
                wallet = SCMBalance(user_id=uid, micro=0)
                db.add(wallet)
            wallet.micro = int(wallet.micro or 0) + micro
            core_delta(None, uid, -q['e_total'], reason='bank_exchange_buy', bot_db=db)
        else:
            if not wallet or int(wallet.micro or 0) < micro:
                raise ValueError('Недостаточно SCM для продажи')
            current = budget(db)
            # Reserve is tied to aggregate supply, not to one wallet.
            outstanding = int(db.query(func.coalesce(func.sum(SCMBalance.micro), 0)).scalar() or 0)
            after_reserve = (((outstanding - micro) * cfg['rate_e'] + MICRO - 1) // MICRO) * 100
            available_after = current['available_cents'] + current['scm_reserve'] - after_reserve - q['e_total'] * 100
            if available_after < 0:
                raise ValueError('Недостаточно свободного резерва банка для продажи SCM')
            wallet.micro -= micro
            core_delta(None, uid, q['e_total'], reason='bank_exchange_sell', bot_db=db)
        record = SCMTrade(user_id=uid, request_key=key, digest=digest, side=side,
            scm_micro=micro, base_e=q['base_e'], fee_e=q['fee_e'],
            signed_e=-q['e_total'] if side == 'buy' else q['e_total'],
            rate_e=cfg['rate_e'], fee_bps=q['fee_bps'])
        db.add(record)
        db.flush()
        db.add(BankAudit(actor_id=uid, target_id=uid,
            action='exchange_' + side, request_key=key,
            digest=digest, details=encode({'side': side, 'scm': q['scm'],
                'base_e': q['base_e'], 'fee_e': q['fee_e'], 'e_total': q['e_total'],
                'rate_e': cfg['rate_e']})))
        db.commit()
        return {'ok': True, 'trade_id': record.id, 'side': side,
                'scm': q['scm'], 'e_total': q['e_total'], 'fee_e': q['fee_e'],
                'balance_scm': scm_text(holdings(db, uid))}
