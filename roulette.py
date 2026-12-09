"""SCM Party roulette: separate BOT-authoritative E ledger and gated Mini App API.

This module does not alter Clicker taps, upgrades, collection registration,
or either collection's lifecycle. Feature is OFF for ordinary users by default.
"""
import json
from decimal import Decimal, InvalidOperation
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web
from sqlalchemy import BigInteger, Column, DateTime, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.orm import declarative_base

from models import SessionLocal as BotSession, engine as bot_engine, Settings, PlusPoint, Participant, NicknameRegistry, BotUserBlock
from sanction_guard import sanctioned

# Separate metadata: models.init_db() must NOT depend on roulette tables.
RouletteBase = declarative_base()
_RL_LOGGER = logging.getLogger("scm.roulette")
_RL_SLOW_LOG_TS = {}


def _timed_roulette_api(handler):
    """Log only unusually slow roulette HTTP routes, without private data.

    Includes worker queueing, database locks and external verification.
    Throttled per path to avoid overwhelming Bothost logs during bursts.
    """
    async def wrapped(request):
        started = time.monotonic()
        try:
            return await handler(request)
        finally:
            elapsed_ms = (time.monotonic() - started) * 1000
            if elapsed_ms >= 800:
                path = request.path
                now = time.monotonic()
                if now - _RL_SLOW_LOG_TS.get(path, -1e9) >= 60:
                    _RL_SLOW_LOG_TS[path] = now
                    _RL_LOGGER.warning(
                        "SLOW_ROULETTE_API path=%s duration_ms=%.0f",
                        path, elapsed_ms
                    )
    return wrapped


FLAG = "scm_roulette_public_enabled"
CONFIG = "scm_roulette_config_v1"
_PUBLIC_BUTTON_CACHE = {'until': 0, 'value': False}
# Use the exact SCM Bot root role definition, not the union of all admins.
# A dynamic or ordinary ADMIN_IDS user must not gain the public feature toggle.
from config import SCM_ROOT_ADMINS
ROOT_IDS = set(SCM_ROOT_ADMINS)

DEFAULT = {
    "cost_e": 50,
    "min_e": 50,
    "max_e": 500,
    "daily_spin_limit": 20,
    "prizes": [
        {"id": "e50", "title": "50 е-баллов", "kind": "e", "amount": 50, "weight": 12, "active": True},
        {"id": "e75", "title": "75 е-баллов", "kind": "e", "amount": 75, "weight": 16, "active": True},
        {"id": "e100", "title": "100 е-баллов", "kind": "e", "amount": 100, "weight": 16, "active": True},
        {"id": "e150", "title": "150 е-баллов", "kind": "e", "amount": 150, "weight": 14, "active": True},
        {"id": "e200", "title": "200 е-баллов", "kind": "e", "amount": 200, "weight": 12, "active": True},
        {"id": "e250", "title": "250 е-баллов", "kind": "e", "amount": 250, "weight": 10, "active": True},
        {"id": "e350", "title": "350 е-баллов", "kind": "e", "amount": 350, "weight": 6, "active": True},
        {"id": "e500", "title": "500 е-баллов", "kind": "e", "amount": 500, "weight": 4, "active": True},
        {"id": "free", "title": "Бесплатное вращение", "kind": "free", "amount": 1, "weight": 10, "active": True},
        {"id": "boost_60", "title": "×2 к доходу за тап — 1 час", "kind": "boost", "amount": 60, "weight": 4, "active": True},
        {"id": "mystery", "title": "Секретный подарок", "kind": "gift", "amount": 0, "weight": 2, "active": True},
        # One-use guest entry for the currently open E-paid collection.
        # Administrators enable this prize explicitly; its value may be
        # much higher than the ordinary capped monetary awards.
        {"id": "guest_pass", "title": "🎟 Бесплатный пропуск гостя", "kind": "pass",
         "amount": 1, "weight": 1, "active": False},
    ],
}



RARITIES = ("common", "rare", "epic", "legendary")
PROBABILITY_TICKETS = 1_000_000

# Existing administrator weights are left intact on migration.
for _default_prize in DEFAULT["prizes"]:
    _default_prize["rarity"] = ("legendary" if _default_prize["kind"] == "pass"
                                else "rare" if _default_prize["kind"] in ("gift", "boost")
                                else "common")
    _default_prize["chance_percent"] = None
    _default_prize["url"] = ""
    _default_prize["coupon_code"] = ""


def _valid_prize_url(value):
    if not isinstance(value, str) or len(value) > 500 or any(
            ord(ch) <= 32 or ord(ch) == 127 for ch in value):
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == "https" and bool(parsed.hostname)
                and not parsed.username and not parsed.password
                and re.fullmatch(r"[A-Za-z0-9.-]+", parsed.hostname or "") is not None)
    except ValueError:
        return False


def prize_ticket_weights(config):
    """One million tickets; fixed percentages first, remainder by weight."""
    prizes = config["prizes"]
    fixed = sum(Decimal(str(p.get("chance_percent") or 0)) for p in prizes if p["active"])
    flexible = [(i, p["weight"]) for i, p in enumerate(prizes)
                if p["active"] and p.get("chance_percent") is None and p["weight"] > 0]
    if fixed > 100:
        raise ValueError("Сумма точных вероятностей превышает 100%")
    if (flexible and fixed >= 100) or (not flexible and fixed != 100):
        raise ValueError("Для остатка вероятности нужен активный приз с ненулевым весом")
    tickets = [int(Decimal(str(p.get("chance_percent") or 0)) * (PROBABILITY_TICKETS // 100))
               if p["active"] else 0 for p in prizes]
    remainder = PROBABILITY_TICKETS - sum(tickets)
    if remainder and flexible:
        weight_total = sum(weight for _, weight in flexible)
        fractions = []
        for index, weight in flexible:
            base, rest = divmod(remainder * weight, weight_total)
            tickets[index] += base
            fractions.append((rest, index))
        shortfall = PROBABILITY_TICKETS - sum(tickets)
        for _, index in sorted(fractions, key=lambda x: (-x[0], x[1]))[:shortfall]:
            tickets[index] += 1
    return tickets


class RouletteSpin(RouletteBase):
    __tablename__ = "scm_roulette_spins"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, index=True, nullable=False)
    request_key = Column(String(80), nullable=False)
    prize_id = Column(String(40), nullable=False)
    prize_title = Column(String(120), nullable=False)
    prize_kind = Column(String(12), nullable=False)
    amount = Column(Integer, nullable=False, default=0)
    price_e = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (UniqueConstraint("user_id", "request_key", name="uq_scm_roulette_once"),)


class RouletteAllowance(RouletteBase):
    __tablename__ = "scm_roulette_allowances"
    user_id = Column(BigInteger, primary_key=True)
    free_spins = Column(Integer, nullable=False, default=0)


def init_roulette():
    # Only our isolated tables are created; existing bot/clicker tables are untouched.
    RouletteBase.metadata.create_all(bot_engine, checkfirst=True)
    # Existing installations also need the wallet inventory lookup index.
    from sqlalchemy import Index
    spins = RouletteSpin.__table__
    for name, columns in (
        ('ix_scm_roulette_spin_user_created', (spins.c.user_id, spins.c.created_at)),
        ('ix_scm_roulette_spin_kind_created', (spins.c.prize_kind, spins.c.created_at)),
        ('ix_scm_roulette_spin_user_id', (spins.c.user_id, spins.c.id)),
    ):
        index = next((ix for ix in spins.indexes if ix.name == name), None)
        if index is None:
            index = Index(name, *columns)
        index.create(bind=bot_engine, checkfirst=True)
    inventory = RouletteBase.metadata.tables.get('scm_roulette_inventory')
    if inventory is not None:
        name = 'ix_scm_roulette_inventory_wallet'
        index = next((ix for ix in inventory.indexes if ix.name == name), None)
        if index is None:
            index = Index(name, inventory.c.user_id, inventory.c.kind, inventory.c.status, inventory.c.id)
        index.create(bind=bot_engine, checkfirst=True)


def is_super(uid):
    return int(uid) in ROOT_IDS


def is_admin(db, uid):
    if is_super(uid):
        return True
    row = db.query(Settings.value).filter_by(key="dynamic_admin_ids").scalar()
    if not row:
        return False
    return str(uid) in {part.strip() for part in row.split(",")}


def public_enabled(db):
    return db.query(Settings.value).filter_by(key=FLAG).scalar() == "1"


def public_enabled_for_keyboard():
    """Fail closed. Tiny TTL avoids slow SQL reads for every normal menu."""
    now = time.monotonic()
    if now < _PUBLIC_BUTTON_CACHE['until']:
        return _PUBLIC_BUTTON_CACHE['value']
    try:
        with BotSession() as db:
            active = public_enabled(db)
        _PUBLIC_BUTTON_CACHE.update(until=now + 5, value=active)
        return active
    except Exception:
        _PUBLIC_BUTTON_CACHE.update(until=now + 1, value=False)
        return False


def toggle_public():
    with BotSession() as db:
        row = db.query(Settings).filter_by(key=FLAG).first()
        state = not (row and row.value == "1")
        if row is None:
            db.add(Settings(key=FLAG, value="1" if state else "0"))
        else:
            row.value = "1" if state else "0"
        db.commit()
        _PUBLIC_BUTTON_CACHE['until'] = 0
        return state


def allowed(db, uid):
    return is_admin(db, uid) or public_enabled(db)


REGISTRATION_MESSAGE = (
    "Сначала зарегистрируйтесь в SCM Bot: откройте группу SCM Sunday City Mafia, "
    "тему «Ники и теги» и отправьте «+ник ВашНик тег ВашТег». "
    "После сохранения ника и тега вернитесь в рулетку и проверьте регистрацию."
)


def registered_for_roulette(db, uid):
    """True only with an actual game nickname AND tag tied to Telegram user.

    NicknameRegistry is canonical for registrations from the group topic.
    Preserve older valid bot profiles which have both credentials in
    Participant but predate the registry synchronization.
    Do not count a name-only bot account or a pending role as registration.
    """
    record = db.query(NicknameRegistry.game_nickname, NicknameRegistry.game_tag).filter(
        NicknameRegistry.user_id == uid
    ).first()
    if record and str(record[0] or "").strip() and str(record[1] or "").strip():
        return True
    legacy = db.query(Participant.game_nickname, Participant.game_tag).filter(
        Participant.user_id == uid
    ).first()
    return bool(legacy and str(legacy[0] or "").strip() and str(legacy[1] or "").strip())


def current_config(db):
    raw = db.query(Settings.value).filter_by(key=CONFIG).scalar()
    if not raw:
        return json.loads(json.dumps(DEFAULT))
    try:
        parsed = json.loads(raw)
        validated = validate_config(parsed)
        # Preserve every existing administrator-defined probability and prize.
        # Existing deployments saved roulette settings before the pass type
        # existed; expose the new pass in their editor as OFF by default.
        if (len(validated["prizes"]) < 24
                and not any(p["id"] == "guest_pass" or p["kind"] == "pass"
                            for p in validated["prizes"])):
            new_prize = next(p for p in DEFAULT["prizes"] if p["id"] == "guest_pass")
            validated["prizes"].append(dict(new_prize))
        return validated
    except (ValueError, TypeError, json.JSONDecodeError, KeyError):
        return json.loads(json.dumps(DEFAULT))


def validate_config(data):
    if not isinstance(data, dict):
        raise ValueError("Неверный формат настроек")
    mn, mx = data.get("min_e"), data.get("max_e")
    cost, limit = data.get("cost_e"), data.get("daily_spin_limit")
    if any(type(x) is not int for x in (mn, mx, cost, limit)):
        raise ValueError("Параметры должны быть целыми числами")
    if not (1 <= mn <= mx <= 500 and 1 <= cost <= 10000 and 1 <= limit <= 200):
        raise ValueError("Лимиты вне допустимого диапазона (максимальный приз 500 Е)")
    prizes = data.get("prizes")
    if not isinstance(prizes, list) or not 2 <= len(prizes) <= 24:
        raise ValueError("Нужно от 2 до 24 слотов")
    clean, ids = [], set()
    for p in prizes:
        if not isinstance(p, dict):
            raise ValueError("Неверный слот")
        pid, title, kind = p.get("id"), p.get("title"), p.get("kind")
        amount, weight, active = p.get("amount"), p.get("weight"), p.get("active")
        rarity = p.get("rarity", "legendary" if kind == "pass" else
                       "rare" if kind in ("gift", "boost") else "common")
        percent, url, code = p.get("chance_percent"), p.get("url", ""), p.get("coupon_code", "")
        if percent is not None:
            try:
                if isinstance(percent, bool):
                    raise ValueError()
                exact = Decimal(str(percent).replace(",", "."))
                if (not exact.is_finite() or not Decimal("0.1") <= exact <= 50
                        or exact * 10000 != (exact * 10000).to_integral_value()):
                    raise ValueError()
                percent = float(exact)
            except (InvalidOperation, ValueError):
                raise ValueError("Точный шанс приза должен быть от 0,1 до 50%")
        if (not isinstance(pid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", pid)
                or pid in ids or not isinstance(title, str) or not 1 <= len(title.strip()) <= 120
                or kind not in ("e", "free", "gift", "boost", "pass", "coupon")
                or type(amount) is not int or type(weight) is not int
                or not 0 <= weight <= 100000 or type(active) is not bool
                or rarity not in RARITIES
                or not isinstance(url, str) or not isinstance(code, str)
                or len(code.strip()) > 80 or any(ord(ch) < 32 for ch in code)):
            raise ValueError("Некорректные данные, редкость или процент приза (0,1–50%)")
        if ((kind == "e" and not mn <= amount <= mx)
                or (kind == "free" and amount != 1)
                or (kind in ("gift", "coupon") and amount != 0)
                or (kind == "boost" and not 1 <= amount <= 1440)
                or (kind == "pass" and amount != 1)):
            raise ValueError("Размер приза вне диапазона")
        url, code = url.strip(), code.strip()
        if url and (kind not in ("coupon", "gift") or not _valid_prize_url(url)):
            raise ValueError("Для купона и подарка разрешены только HTTPS-ссылки")
        if code and kind != "coupon":
            raise ValueError("Промокод допускается только для купона")
        if kind == "coupon" and not (code or url):
            raise ValueError("Для купона укажите промокод или HTTPS-ссылку")
        ids.add(pid)
        clean.append({"id": pid, "title": title.strip(), "kind": kind, "amount": amount,
                      "weight": weight, "active": active, "rarity": rarity,
                      "chance_percent": percent, "url": url, "coupon_code": code})
    config = {"cost_e": cost, "min_e": mn, "max_e": mx,
              "daily_spin_limit": limit, "prizes": clean}
    prize_ticket_weights(config)
    return config


def wheel_summary(config):
    tickets = prize_ticket_weights(config)
    return [{**{k: v for k, v in prize.items() if k not in ("url", "coupon_code")},
             "chance": round(ticket / 10_000, 4)}
            for prize, ticket in zip(config["prizes"], tickets)]


def choose_prize(config, *, exclude_kinds=()):
    prizes, tickets = config["prizes"], prize_ticket_weights(config)
    # Server-side secure draw; frontend never determines or overrides winners.
    tickets = [0 if p["kind"] in exclude_kinds else weight
               for p, weight in zip(prizes, tickets)]
    total = sum(tickets)
    if not total:
        raise ValueError("Нет доступных призов: пропуск гостя можно выиграть один раз за 7 суток на всех игроков")
    ticket = secrets.randbelow(total)
    for prize, weight in zip(prizes, tickets):
        ticket -= weight
        if ticket < 0:
            return prize
    raise RuntimeError("Wheel selection failed")


GUEST_PASS_COOLDOWN = timedelta(days=7)
GUEST_PASS_DRAW_LOCK = -7340261103  # Separate from positive Telegram wallet locks.


def choose_spin_prize(db, config, now=None):
    """One guest-pass winner globally per rolling seven days, across all slots.

    Lock and history check share the spin's debit/award transaction. SQLite
    spin() already holds BEGIN IMMEDIATE through locked_transfer_balance.
    Only committed spin receipts consume the cooldown; retries and rollbacks
    cannot create a second award or consume a new seven-day period.
    """
    if not any(p["kind"] == "pass" and p["active"] for p in config["prizes"]):
        return choose_prize(config)
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": GUEST_PASS_DRAW_LOCK})
    elif dialect == "sqlite":
        if not db.in_transaction():
            db.execute(text("BEGIN IMMEDIATE"))
    else:
        raise RuntimeError("Неподдерживаемая база данных для лимита пропуска")
    last_win = db.query(func.max(RouletteSpin.created_at)).filter(
        RouletteSpin.prize_kind == "pass").scalar()
    blocked = last_win is not None and last_win + GUEST_PASS_COOLDOWN > (now or datetime.utcnow())
    return choose_prize(config, exclude_kinds=("pass",) if blocked else ())


def _wallet_read(db, uid):
    """Read authoritative SCM Bot E balance in the active transaction.

    A completed spin and the displayed balance must use the same chat_id
    filter as the shared Clicker/SCM balance ledger, without a second session.
    """
    from clicker_api import core_chat_id
    cid = core_chat_id(db)
    query = db.query(func.coalesce(func.sum(PlusPoint.amount), 0)).filter(
        PlusPoint.receiver_id == uid
    )
    if cid:
        query = query.filter(PlusPoint.chat_id == cid)
    return max(0, int(query.scalar() or 0))


def _date_start():
    now = datetime.utcnow()
    return datetime(now.year, now.month, now.day)


def _history(db, uid, limit=20):
    spins = db.query(RouletteSpin.prize_title, RouletteSpin.prize_kind, RouletteSpin.amount,
        RouletteSpin.price_e, RouletteSpin.created_at).filter(
        RouletteSpin.user_id == uid).order_by(RouletteSpin.id.desc()).limit(limit).all()
    return [{"title": x.prize_title, "kind": x.prize_kind, "amount": x.amount,
             "price_e": x.price_e,
             "won_e": x.amount if x.prize_kind == "e" else 0,
             "net_e": (x.amount if x.prize_kind == "e" else 0) - x.price_e,
             "date": x.created_at.isoformat()} for x in spins]


def _principal(req):
    # Require a *fresh signed* Telegram WebApp identity, not just a session
    # cookie. This prevents cross-site requests from spending E or minting
    # prizes with a cookie that the browser attaches automatically.
    from clicker_api import valid_init
    user = valid_init(req.headers.get("X-Telegram-Init-Data", ""))
    if not user:
        raise web.HTTPUnauthorized(text=json.dumps({"error": "Откройте рулетку через SCM Bot в Telegram"}),
                                   content_type="application/json")
    uid = int(user["id"])
    # Recheck the selected SCM profile on every Roulette API operation,
    # including spin and prize claims. Signed Telegram identity alone does
    # not distinguish primary and secondary game nicknames.
    from game_profile_access import require_primary_game_profile
    require_primary_game_profile(uid)
    return uid


def weekly_winners(db, now=None):
    """Three actual players with the most E prizes this UTC calendar week.

    Count only successful, recorded roulette E prizes. Do not include bonus
    tasks, Clicker clicks, deposits, spin costs or non-monetary prizes.
    Publish only registered game nicknames, never Telegram IDs or legal names.
    """
    today=(now or datetime.utcnow()).replace(hour=0,minute=0,second=0,microsecond=0)
    week_start=today-timedelta(days=today.weekday())
    next_week=week_start+timedelta(days=7)
    totals=(
        db.query(
            RouletteSpin.user_id,
            func.sum(RouletteSpin.amount).label("won_e"),
            func.count(RouletteSpin.id).label("wins")
        )
        .filter(
            RouletteSpin.prize_kind=="e",
            RouletteSpin.amount>0,
            RouletteSpin.created_at>=week_start,
            RouletteSpin.created_at<next_week,
        )
        .group_by(RouletteSpin.user_id)
        .order_by(
            func.sum(RouletteSpin.amount).desc(),
            func.count(RouletteSpin.id).desc(),
            RouletteSpin.user_id.asc(),
        )
        .limit(3)
        .all()
    )
    ids=[int(row.user_id) for row in totals]
    nicknames={}
    if ids:
        nicknames={
            int(user_id): str(nick or "").strip()[:32]
            for user_id,nick in db.query(
                NicknameRegistry.user_id,NicknameRegistry.game_nickname,
            ).filter(NicknameRegistry.user_id.in_(ids)).all()
        }
    return {
        "week_start":week_start.strftime("%Y-%m-%d"),
        "week_end":(next_week-timedelta(days=1)).strftime("%Y-%m-%d"),
        "leaders":[
            {"place":index+1,"nickname":nicknames.get(int(row.user_id)) or "Игрок без ника",
             "won_e":int(row.won_e or 0),"wins":int(row.wins or 0)}
            for index,row in enumerate(totals)
        ]
    }


async def hall_of_fame(req):
    from clicker_api import j
    uid=_principal(req)
    with BotSession() as db:
        if not allowed(db,uid):
            return j({"error":"Рулетка пока недоступна"},403)
        return j(weekly_winners(db))


async def get_state(req):
    from clicker_api import j
    uid = _principal(req)
    with BotSession() as db:
        if not allowed(db, uid):
            return j({"error": "Рулетка пока доступна только администрации"}, 403)
        conf = current_config(db)
        from bank_commission import rule
        conf["bank_rule"] = rule(db, "roulette", "win", Settings)
        registered = registered_for_roulette(db, uid)
        allowance = db.get(RouletteAllowance, uid)
        today = db.query(RouletteSpin.id).filter(RouletteSpin.user_id == uid, RouletteSpin.created_at >= _date_start()).count()
        return j({"enabled": public_enabled(db), "is_admin": is_admin(db, uid),
                  "is_super": is_super(uid), "registered": registered,
                  "registration_message": "" if registered else REGISTRATION_MESSAGE,
                  "balance_e": _wallet_read(db, uid),
                  "free_spins": allowance.free_spins if allowance else 0,
                  "spins_today": today, "config": {**conf, "prizes": wheel_summary(conf)},
                  "history": _history(db, uid)})


async def spin(req):
    from clicker_api import j, core_delta, locked_transfer_balance
    uid = _principal(req)
    data = await req.json()
    key = data.get("request_key")
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{16,80}", key):
        return j({"error": "Некорректный ключ вращения"}, 400)
    with BotSession() as db:
        try:
            # Reject frozen accounts before wallet, spin or inventory changes.
            from party_android_recovery_barrier import guard_writes
            guard_writes(db.connection(), uid, wait=False)
            # Same lock as transfers and Clicker purchases, BOT DB is source of truth.
            balance = locked_transfer_balance(db, uid)
            if sanctioned(db, uid, BotUserBlock, Settings):
                db.rollback()
                return j({"error": "Аккаунт SCM заблокирован"}, 403)
            if not allowed(db, uid):
                db.rollback()
                return j({"error": "Рулетка недоступна"}, 403)
            prior = db.query(RouletteSpin).filter_by(user_id=uid, request_key=key).first()
            if prior:
                result = {"id": prior.prize_id, "title": prior.prize_title, "kind": prior.prize_kind,
                          "amount": prior.amount, "price_e": prior.price_e}
                db.rollback()
                # Existing request_key must not charge or award anything again.
                # Return the stored receipt so the UI can show real price/win.
                win_e = prior.amount if prior.prize_kind == "e" else 0
                return j({"ok": True, "replayed": True, "prize": result, "price_e": prior.price_e,
                          "won_e": win_e, "net_e": win_e - prior.price_e,
                          "balance_e": balance, "balance_after": balance,
                          "config": {**(conf := current_config(db)), "prizes": wheel_summary(conf)}})
            # Check the actual saved game nickname + tag, not just the
            # existence of a Telegram account. Also applies to staff spins.
            if not registered_for_roulette(db, uid):
                db.rollback()
                return j({"error": REGISTRATION_MESSAGE, "registration_required": True}, 403)
            conf = current_config(db)
            from bank_commission import rule
            conf["bank_rule"] = rule(db, "roulette", "win", Settings)
            today = db.query(RouletteSpin.id).filter(
                RouletteSpin.user_id == uid, RouletteSpin.created_at >= _date_start()).count()
            if today >= conf["daily_spin_limit"]:
                db.rollback()
                return j({"error": "Достигнут дневной лимит вращений"}, 409)
            allowance = db.get(RouletteAllowance, uid)
            free = bool(allowance and allowance.free_spins > 0)
            price = 0 if free else conf["cost_e"]
            if balance < price:
                db.rollback()
                return j({"error": "Недостаточно е-баллов"}, 409)
            try:
                prize = choose_spin_prize(db, conf)
            except ValueError as exc:
                db.rollback()
                return j({"error": str(exc)}, 409)
            if free:
                allowance.free_spins -= 1
            elif price:
                core_delta(None, uid, -price, giver=uid, reason="roulette_debit", bot_db=db)
            if prize["kind"] == "e":
                from bank_commission import calculate
                gross_amount = prize['amount']
                bank_fee = calculate(conf['bank_rule'], gross_amount)
                core_delta(None, uid, prize["amount"], giver=uid, reason="roulette_win", bot_db=db)
                if bank_fee:
                    core_delta(None, uid, -bank_fee, giver=uid, reason='roulette_bank_fee', bot_db=db)
                prize = {**prize, 'gross_amount': gross_amount, 'bank_fee': bank_fee, 'amount': gross_amount - bank_fee,
                         'title': prize['title'] + (f' · к зачислению {gross_amount-bank_fee} Е, комиссия {bank_fee} Е' if bank_fee else '')}
            if prize["kind"] == "free":
                if allowance is None:
                    allowance = RouletteAllowance(user_id=uid, free_spins=0)
                    db.add(allowance)
                allowance.free_spins += 1
            from roulette_features import record_spin_inventory
            record_spin_inventory(db, uid, prize, key)
            db.add(RouletteSpin(user_id=uid, request_key=key, prize_id=prize["id"],
                                prize_title=prize["title"], prize_kind=prize["kind"],
                                amount=prize["amount"], price_e=price))
            # Verify both the negative debit and positive award in the same
            # authoritative PlusPoint transaction BEFORE committing the spin.
            win_e = prize["amount"] if prize["kind"] == "e" else 0
            expected_after = balance - price + win_e
            db.flush()
            ledger_after = _wallet_read(db, uid)
            if ledger_after != expected_after:
                raise RuntimeError("Roulette E ledger mismatch: aborted spin without charging")
            db.commit()
            return j({"ok": True, "prize": {**prize, "price_e": price},
                      "price_e": price, "won_e": win_e, "net_e": win_e - price,
                      "balance_before": balance, "balance_after": ledger_after,
                      "balance_e": ledger_after, "gift_pending": prize["kind"] == "gift",
                       "config": {**conf, "prizes": wheel_summary(conf)}})
        except __import__('party_android_recovery_barrier').WriteBarrierError as exc:
            db.rollback()
            if str(exc) == 'identity_busy':
                return j({'error':'Аккаунт временно занят, повторите запрос'},409)
            if str(exc) != 'account_frozen': raise
            return j({'error':'Аккаунт временно заморожен для переноса Telegram ID'},409)
        except Exception:
            db.rollback()
            raise


async def admin_get(req):
    from clicker_api import j
    uid = _principal(req)
    with BotSession() as db:
        if not is_super(uid):
            return j({"error": "Только для суперадминистраторов"}, 403)
        spins = db.query(RouletteSpin).order_by(RouletteSpin.id.desc()).limit(50).all()
        conf = current_config(db)
        return j({"enabled": public_enabled(db), "config": conf,
                  "recent_spins": [{"user_id": x.user_id, "prize": x.prize_title,
                                     "kind": x.prize_kind, "date": x.created_at.isoformat()}
                                    for x in spins]})


async def admin_save(req):
    from clicker_api import j
    uid = _principal(req)
    data = await req.json()
    with BotSession() as db:
        if not is_super(uid):
            return j({"error": "Только суперадминистратор может менять призы"}, 403)
        try:
            conf = validate_config(data)
        except ValueError as exc:
            return j({"error": str(exc)}, 400)
        row = db.query(Settings).filter_by(key=CONFIG).first()
        serialized = json.dumps(conf, ensure_ascii=False)
        if row:
            row.value = serialized
        else:
            db.add(Settings(key=CONFIG, value=serialized))
        db.commit()
        return j({"ok": True, "config": conf})


def install_routes(app):
    # Import add-on models before creating isolated roulette tables.
    from roulette_features import extra_routes
    init_roulette()
    from clicker_api import _offload
    for method, path, fn in [
        ("get", "/api/roulette/state", get_state),
        ("get", "/api/roulette/hall-of-fame", hall_of_fame),
        ("post", "/api/roulette/spin", spin),
        ("get", "/api/roulette/admin", admin_get),
        ("post", "/api/roulette/admin/save", admin_save),
    ] + extra_routes():
        getattr(app.router, "add_" + method)(
            path, _timed_roulette_api(_offload(fn))
        )
    async def page(req):
        return web.FileResponse(Path(__file__).with_name("roulette.html"),
                                headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
    app.router.add_get("/roulette", page)
    async def style(req):
        return web.FileResponse(Path(__file__).with_name("roulette.css"),
                                headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
    async def script(req):
        return web.FileResponse(Path(__file__).with_name("roulette.js"),
                                headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
    app.router.add_get("/roulette.css", style)
    app.router.add_get("/roulette.js", script)

    # Only explicitly approved media paths are exposed.
    async def dance_video(req):
        return web.FileResponse(
            Path(__file__).with_name("roulette-dance.mp4"),
            headers={"Cache-Control":"public, max-age=3600", "Content-Type":"video/mp4"},
        )
    async def dance_poster(req):
        return web.FileResponse(
            Path(__file__).with_name("roulette-dance-poster.jpg"),
            headers={"Cache-Control":"public, max-age=3600", "Content-Type":"image/jpeg"},
        )
    app.router.add_get("/roulette-dance.mp4", dance_video)
    app.router.add_get("/roulette-dance-poster.jpg", dance_poster)

    # Local, reviewed vector decoration used only on the roulette home banner.
    # Do not expose the rest of the repository as a public directory.
    async def cyber_speaker(req):
        return web.FileResponse(
            Path(__file__).with_name("roulette-cyber-speaker.svg"),
            headers={"Cache-Control": "public, max-age=86400", "Content-Type": "image/svg+xml"},
        )
    app.router.add_get("/roulette-cyber-speaker.svg", cyber_speaker)

    # The same vetted currency emblem is served to HTML and canvas.
    async def gold_coin(req):
        return web.FileResponse(
            Path(__file__).with_name("roulette-gold-coin.svg"),
            headers={"Cache-Control": "public, max-age=86400", "Content-Type": "image/svg+xml"},
        )
    app.router.add_get("/roulette-gold-coin.svg", gold_coin)

    # Explicit endpoints for the two ORIGINAL user-provided MP3 recordings.
    # Do not mount an entire directory: this limits public files to approved SFX.
    async def sound_spin(req):
        return web.FileResponse(
            Path(__file__).with_name("roulette-spin.mp3"),
            headers={"Cache-Control": "public, max-age=3600", "Content-Type": "audio/mpeg"},
        )
    async def sound_rare(req):
        return web.FileResponse(
            Path(__file__).with_name("roulette-rare.mp3"),
            headers={"Cache-Control": "public, max-age=3600", "Content-Type": "audio/mpeg"},
        )
    app.router.add_get("/roulette-spin.mp3", sound_spin)
    app.router.add_get("/roulette-rare.mp3", sound_rare)


