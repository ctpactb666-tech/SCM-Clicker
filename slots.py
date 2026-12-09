"""SCM Slots: atomic shared-wallet debit, payout, pool and durable receipt."""
import json
import re
import secrets
from datetime import datetime
from pathlib import Path
from aiohttp import web
from sqlalchemy import Column, Integer, BigInteger, String, Text, DateTime, UniqueConstraint, func
from sqlalchemy.orm import declarative_base
from sqlalchemy.exc import IntegrityError
from models import SessionLocal, engine, Settings, BotUserBlock
from sanction_guard import sanctioned
from roulette import is_super, is_admin, _principal, _wallet_read, registered_for_roulette
from slots_math import (PAYTABLE, TICKETS, REEL_SIZE, MATH_VERSION,
                        JACKPOT_CONTRIBUTION_PERCENT, draw_spin, evaluate_line,
                        payout, nominal_rtp, base_rtp)

Base = declarative_base()
FLAG = "scm_slots_public_enabled"
CONFIG = "scm_slots_config_v1"
RECENT_CUTOFF = "scm_slots_recent_after_id"
DEFAULT = {"stakes": [100, 500, 1000], "daily_limit": 0}


class SlotsPool(Base):
    __tablename__ = "scm_slots_pool"
    id = Column(Integer, primary_key=True)
    cents = Column(BigInteger, nullable=False, default=0)
    spins = Column(BigInteger, nullable=False, default=0)


class SlotsSpin(Base):
    __tablename__ = "scm_slots_spins"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    request_key = Column(String(80), nullable=False)
    stake = Column(BigInteger, nullable=False)
    won = Column(BigInteger, nullable=False)
    result = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    __table_args__ = (UniqueConstraint("user_id", "request_key", name="uq_scm_slots_once"),)


def init_slots():
    Base.metadata.create_all(engine, checkfirst=True)
    from sqlalchemy import Index
    spins = SlotsSpin.__table__
    for name, columns in (
        ('ix_scm_slots_spin_user_created', (spins.c.user_id, spins.c.created_at)),
        ('ix_scm_slots_spin_user_id', (spins.c.user_id, spins.c.id)),
    ):
        index = next((ix for ix in spins.indexes if ix.name == name), None)
        if index is None:
            index = Index(name, *columns)
        index.create(bind=engine, checkfirst=True)
    with SessionLocal() as db:
        if db.get(SlotsPool, 1) is None:
            db.add(SlotsPool(id=1, cents=0, spins=0))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()


def public_enabled(db):
    return db.query(Settings.value).filter_by(key=FLAG).scalar() == "1"


def allowed(db, uid):
    return is_admin(db, uid) or public_enabled(db)


def config(db):
    raw = db.query(Settings.value).filter_by(key=CONFIG).scalar()
    return {**DEFAULT, **(json.loads(raw) if raw else {}), "daily_limit": 0}


def lock_pool(db):
    # All mutations, including the feature gate, share this row lock.
    if db.get_bind().dialect.name == "sqlite":
        db.execute(__import__("sqlalchemy").text("BEGIN IMMEDIATE"))
    return db.query(SlotsPool).filter_by(id=1).with_for_update().one()


def set_public(enabled):
    if type(enabled) is not bool:
        raise ValueError("Expected boolean")
    with SessionLocal() as db:
        lock_pool(db)
        row = db.query(Settings).filter_by(key=FLAG).first()
        if row is None:
            db.add(Settings(key=FLAG, value="1" if enabled else "0"))
        else:
            row.value = "1" if enabled else "0"
        db.commit()


def table():
    return [{"id": r[0], "chance": r[1] / TICKETS * 100, "multiplier": r[2] / 10000,
             "title": r[3], "symbols": list(r[4])} for r in PAYTABLE]


def recent_cutoff(db):
    raw=db.query(Settings.value).filter_by(key=RECENT_CUTOFF).scalar()
    try:return max(0,int(raw or 0))
    except (ValueError,TypeError):return 0


def clear_recent_for(uid):
    """Hide the shared recent feed without deleting audit/deduplication receipts."""
    with SessionLocal() as db:
        lock_pool(db)  # Serializes the cutoff with new committed spins.
        if not (is_super(uid) or is_admin(db,uid)):
            raise PermissionError("Только для администраторов")
        cutoff=max(recent_cutoff(db),db.query(func.max(SlotsSpin.id)).scalar() or 0)
        setting=db.query(Settings).filter_by(key=RECENT_CUTOFF).first()
        if setting is None:db.add(Settings(key=RECENT_CUTOFF,value=str(cutoff)))
        else:setting.value=str(cutoff)
        db.commit()
        return cutoff


async def clear_recent(req):
    from clicker_api import j
    uid=_principal(req)
    try:
        clear_recent_for(uid)
        return j({"ok":True})
    except PermissionError as exc:
        return j({"error":str(exc)},403)


def receipt(row):
    return {**json.loads(row.result), "id": row.id, "date": row.created_at.isoformat() + "Z"}


def history(db, uid):
    rows = db.query(SlotsSpin.id, SlotsSpin.result, SlotsSpin.created_at).filter(
        SlotsSpin.user_id == uid).order_by(SlotsSpin.id.desc()).limit(30).all()
    return [receipt(r) for r in rows]


async def state(req):
    from clicker_api import j
    uid = _principal(req)
    with SessionLocal() as db:
        if not allowed(db, uid):
            return j({"error": "SCM Slots пока доступен только администрации"}, 403)
        pool = db.get(SlotsPool, 1)
        cfg = config(db)
        today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        count = db.query(SlotsSpin.id).filter(SlotsSpin.user_id == uid, SlotsSpin.created_at >= today).count()
        recent = db.query(SlotsSpin.user_id, SlotsSpin.won, SlotsSpin.stake, SlotsSpin.result).filter(SlotsSpin.won > SlotsSpin.stake, SlotsSpin.id > recent_cutoff(db)).order_by(SlotsSpin.id.desc()).limit(8).all()
        from models import NicknameRegistry
        ids = {r.user_id for r in recent}
        names = dict(db.query(NicknameRegistry.user_id, NicknameRegistry.game_nickname).filter(
            NicknameRegistry.user_id.in_(ids)).all()) if ids else {}
        # Only game nicknames are shown; Telegram IDs and private wallet values stay private.
        cfg = {k: cfg[k] for k in ("stakes", "daily_limit")}
        from bank_commission import rules
        return j({"bank_rules": rules(db, "slots", ("win", "jackpot"), Settings), "balance": _wallet_read(db, uid), "jackpot": pool.cents // 100,
                  "enabled": public_enabled(db), "is_super": is_super(uid),
                  "can_clear_recent": is_super(uid) or is_admin(db,uid),
                  "config": cfg, "math_version": MATH_VERSION, "jackpot_contribution_percent": JACKPOT_CONTRIBUTION_PERCENT, "payout_table": [{k: r[k] for k in ("id", "multiplier", "symbols")} for r in table()], "paytable": table() if is_super(uid) else [], "rtp": nominal_rtp() if is_super(uid) else None, "jackpot_payout_percent": 99,
                  "today": count, "history": history(db, uid),
                  "recent": [{"won": r.won, "stake": r.stake, "name": str(names.get(r.user_id) or "Игрок"), "title": json.loads(r.result)["title"]} for r in recent]})


def play(uid, data):
    """One transaction owns the wallet, shared jackpot and deduplication receipt."""
    from clicker_api import core_delta, locked_transfer_balance
    if not isinstance(data, dict):
        raise ValueError("Некорректный запрос")
    key, stake = data.get("request_key"), data.get("stake")
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key):
        raise ValueError("Некорректный ключ вращения")
    if type(stake) is not int or not 1 <= stake <= 10**12:
        raise ValueError("Укажите целую ставку от 1 до 1 000 000 000 000 Е")
    lines = data.get("lines", 1)
    if type(lines) is not int or lines not in (1, 2, 3):
        raise ValueError("Выберите 1, 2 или 3 линии")
    total_stake = stake * lines
    if total_stake > 10**12:
        raise ValueError("Общая ставка не должна превышать 1 000 000 000 000 Е")
    with SessionLocal() as db:
        # Freeze gate must run before wallet or game state is read.
        from party_android_recovery_barrier import guard_writes
        guard_writes(db.connection(), uid, wait=False)
        # SQLite wallet helper must begin the writer transaction before any reads.
        balance = locked_transfer_balance(db, uid)
        if sanctioned(db, uid, BotUserBlock, Settings):
            raise PermissionError("Аккаунт SCM заблокирован")
        pool = db.query(SlotsPool).filter_by(id=1).with_for_update().one()
        prior = db.query(SlotsSpin).filter_by(user_id=uid, request_key=key).first()
        if prior:
            return {**receipt(prior), "balance": balance, "replayed": True}
        if not allowed(db, uid):
            raise PermissionError("SCM Slots пока доступен только администрации")
        if not registered_for_roulette(db, uid):
            raise PermissionError("Сначала зарегистрируйте игровой ник и тег в SCM Bot")
        cfg = config(db)
        if stake < min(cfg["stakes"]):
            raise ValueError("Минимальная ставка: " + str(min(cfg["stakes"])) + " Е")
        if balance < total_stake:
            raise ValueError("Недостаточно ебалов для выбранного числа линий")
        active_rows = (1, 0, 2)[:lines]  # centre, then top, then bottom
        stops = [secrets.randbelow(REEL_SIZE) for _ in range(3)]
        grid = draw_spin(stops)
        drawn = [evaluate_line(grid[index]) for index in active_rows]
        # Four percent of every paid line, including winners, funds the pool.
        # cents = whole E * percent, so sub-E contributions are retained exactly.
        contribution_cents = total_stake * JACKPOT_CONTRIBUTION_PERCENT
        pool.cents += contribution_cents
        won = jackpot_gross = bank_fee = gross_won = 0
        line_results = []
        from bank_commission import rules, calculate
        policies = rules(db, "slots", ("win", "jackpot"), Settings)
        for row_index, row in zip(active_rows, drawn):
            gross = pool.cents // 100 if row[0] == "jackpot" else 0
            line_won = payout(stake, row, pool.cents)
            if row[0] == "jackpot":
                if not jackpot_gross:
                    jackpot_gross = gross
                pool.cents -= line_won * 100
            grid[row_index] = list(row[4])
            commission = calculate(policies['jackpot' if row[0] == 'jackpot' else 'win'], line_won)
            gross_won += line_won
            bank_fee += commission
            line_won -= commission
            won += line_won
            line_results.append({"row_index": row_index, "outcome": row[0],
                                 "symbols": list(row[4]), "stake": stake,
                                 "gross_won": line_won + commission, "bank_fee": commission, "won": line_won, "net": line_won - stake})
        row = next((r for r in drawn if r[0] == "jackpot"), drawn[0])
        pool.spins += 1
        core_delta(None, uid, -total_stake, giver=uid, reason="slots_debit", bot_db=db)
        if gross_won:
            core_delta(None, uid, gross_won, giver=uid, reason="slots_win", bot_db=db)
        if bank_fee:
            core_delta(None, uid, -bank_fee, giver=uid, reason="slots_bank_fee", bot_db=db)
        result = {"math_version": MATH_VERSION, "reel_stops": stops,
                  "jackpot_contribution_cents": contribution_cents, "stake": total_stake, "line_stake": stake, "lines": lines,
                  "line_results": line_results, "grid": grid,
                  "gross_won": gross_won, "bank_fee": bank_fee, "won": won, "net": won - total_stake, "outcome": row[0],
                  "title": row[3] if lines == 1 else "Результат по линиям",
                  "symbols": grid[1], "jackpot": pool.cents // 100,
                  "balance": balance - total_stake + won,
                  "jackpot_gross": jackpot_gross,
                  "jackpot_retained": pool.cents // 100 if row[0] == "jackpot" else 0}
        spin = SlotsSpin(user_id=uid, request_key=key, stake=total_stake, won=won,
                         result=json.dumps(result, ensure_ascii=False))
        db.add(spin)
        db.flush()
        if _wallet_read(db, uid) != result["balance"]:
            raise RuntimeError("Slots ledger mismatch; transaction rolled back")
        # Copy values before commit; connection failure can safely retry same key.
        answer = receipt(spin)
        db.commit()
        return answer


async def spin(req):
    from clicker_api import j
    uid = _principal(req)
    try:
        return j(play(uid, await req.json()))
    except PermissionError as exc:
        return j({"error": str(exc)}, 403)
    except __import__('party_android_recovery_barrier').WriteBarrierError as exc:
        if str(exc) == 'identity_busy':
            return j({'error':'Аккаунт временно занят, повторите запрос'},409)
        if str(exc) != 'account_frozen': raise
        return j({"error":"Аккаунт временно заморожен для переноса Telegram ID"}, 409)
    except (ValueError, TypeError) as exc:
        return j({"error": str(exc)}, 400)


async def admin_save(req):
    from clicker_api import j
    uid = _principal(req)
    if not is_super(uid):
        return j({"error": "Только для суперадминистраторов"}, 403)
    d = await req.json()
    if not isinstance(d, dict):
        return j({"error": "Некорректные настройки"}, 400)
    cfg = d.get("config")
    if not isinstance(cfg, dict):
        return j({"error": "Некорректные настройки"}, 400)
    stakes = cfg.get("stakes")
    if (not isinstance(stakes, list) or not 1 <= len(stakes) <= 6
            or any(type(x) is not int or not 1 <= x <= 10**12 for x in stakes)
):
        return j({"error": "Ставки: 1–10¹² Е"}, 400)
    clean = {"stakes": stakes, "daily_limit": 0}
    with SessionLocal() as db:
        lock_pool(db)
        # Public access is controlled exclusively through the SCM Bot panel.
        for key, value in ((CONFIG, json.dumps(clean)),):
            row = db.query(Settings).filter_by(key=key).first()
            if row is None:
                db.add(Settings(key=key, value=value))
            else:
                row.value = value
        db.commit()
    return j({"ok": True})


def install_routes(app):
    from clicker_api import _offload
    init_slots()
    for method, path, handler in (
        ("get", "/api/slots/state", state), ("post", "/api/slots/spin", spin),
        ("post", "/api/slots/admin", admin_save),
        ("post", "/api/slots/recent/clear", clear_recent),
    ):
        getattr(app.router, "add_" + method)(path, _offload(handler))
    async def page(req):
        return web.FileResponse(Path(__file__).with_name("slots.html"),
                                headers={"Cache-Control": "no-store"})
    app.router.add_get("/slots", page)

    async def casino(req):
        return web.FileResponse(Path(__file__).with_name("casino.html"),
                                headers={"Cache-Control": "no-store"})
    app.router.add_get("/casino", casino)

    async def casino_art(req):
        return web.FileResponse(Path(__file__).with_name("casino-catalog.png"),
                                headers={"Cache-Control": "public, max-age=86400"})
    app.router.add_get("/casino-catalog.png", casino_art)

    async def frame(req):
        return web.FileResponse(Path(__file__).with_name("slots-cabinet.png"),
                                headers={"Cache-Control": "public, max-age=86400"})
    app.router.add_get("/slots-cabinet.png", frame)

    async def reel_audio(req):
        return web.FileResponse(Path(__file__).with_name("slots-reel.mp3"),
                                headers={"Cache-Control": "public, max-age=86400"})
    app.router.add_get("/slots-reel.mp3", reel_audio)

    async def jackpot_audio(req):
        return web.FileResponse(Path(__file__).with_name("slots-jackpot.mp3"),
                                headers={"Cache-Control": "public, max-age=86400"})
    app.router.add_get("/slots-jackpot.mp3", jackpot_audio)





