"""Persistent multiplayer SCM Poker, using the SCM Bot wallet as buy-in escrow."""
import asyncio
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from aiohttp import web
from sqlalchemy import Column, Integer, BigInteger, String, Text, Float, UniqueConstraint, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import declarative_base
from models import SessionLocal, engine, NicknameRegistry, Settings, BotUserBlock
from sanction_guard import sanctioned
from roulette import _principal, _wallet_read, is_super, registered_for_roulette
from slots import allowed, public_enabled
import poker_engine as game

Base = declarative_base()
log = logging.getLogger('scm.poker')


class PokerLock(Base):
    __tablename__ = 'scm_poker_lock'
    id = Column(Integer, primary_key=True)


class PokerPresence(Base):
    __tablename__ = 'scm_poker_presence'
    user_id = Column(BigInteger, primary_key=True, autoincrement=False)
    seen = Column(Float, nullable=False, index=True)


class PokerTable(Base):
    __tablename__ = 'scm_poker_tables'
    id = Column(Integer, primary_key=True)
    name = Column(String(80), nullable=False)
    min_buy = Column(BigInteger, nullable=False)
    max_buy = Column(BigInteger, nullable=False)
    state = Column(Text, nullable=False)


class PokerOperation(Base):
    __tablename__ = 'scm_poker_operations'
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    request_key = Column(String(80), nullable=False)
    digest = Column(String(64), nullable=False)
    __table_args__ = (UniqueConstraint('user_id', 'request_key', name='uq_scm_poker_operation'),)


class PokerHand(Base):
    __tablename__ = 'scm_poker_hands'
    id = Column(Integer, primary_key=True)
    table_id = Column(Integer, nullable=False, index=True)
    hand_id = Column(Integer, nullable=False)
    result = Column(Text, nullable=False)
    __table_args__ = (UniqueConstraint('table_id', 'hand_id', name='uq_scm_poker_hand'),)


def encode(value): return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def init_poker():
    Base.metadata.create_all(engine, checkfirst=True)
    with SessionLocal() as db:
        if not db.get(PokerLock, 1):
            db.add(PokerLock(id=1))
            try: db.commit()
            except IntegrityError: db.rollback()
        lock(db)
        if not db.query(PokerTable.id).first():
            for name, small, big in [('Первый стол', 25, 50), ('Классика', 100, 200), ('Высокий стол', 500, 1000)]:
                db.add(PokerTable(name=name, min_buy=big * 20, max_buy=big * 100,
                                  state=encode(game.fresh_room(small, big))))
        db.commit()


def lock(db):
    # One short global poker transaction avoids table/wallet lock inversions.
    if db.get_bind().dialect.name == 'sqlite': db.execute(text('BEGIN IMMEDIATE'))
    db.query(PokerLock).filter_by(id=1).with_for_update().one()


def wallet_lock(db, uid, *, read_balance=True):
    if db.get_bind().dialect.name == 'postgresql':
        db.execute(text('SELECT pg_advisory_xact_lock(:uid)'), {'uid': uid})
    # SQLite is already inside BEGIN IMMEDIATE; do not start a nested transaction.
    if read_balance:
        return _wallet_read(db, uid)


def credit(db, uid, amount, reason):
    from clicker_api import core_delta
    wallet_lock(db, uid, read_balance=False)
    # Existing PlusPoint.amount is a PostgreSQL INTEGER, not BIGINT.
    # A long-running winning stack can exceed one signed 32-bit ledger entry.
    while amount:
        chunk = min(amount, 2_000_000_000) if amount > 0 else max(amount, -2_000_000_000)
        core_delta(None, uid, chunk, giver=uid, reason=reason, bot_db=db)
        amount -= chunk


def archive(db, row, state):
    archived = state.get('archived_seq', 0)
    for result in state['log']:
        if result['id'] > archived:
            from bank_commission import calculate, poker_post
            total_fee = 0
            for award in result['awards']:
                seat, gross = award['seat'], award['amount']
                profit = max(0, gross - result.get('contributions', [0] * 9)[seat])
                commission = calculate(result.get('bank_rule', {'bps': 0, 'minimum': 0}), profit)
                if commission:
                    player = state['seats'][seat]
                    if player is None: raise RuntimeError('Poker winner identity lost before bank settlement')
                    player['stack'] -= commission
                    award.update({'gross_amount': gross, 'bank_fee': commission, 'amount': gross - commission})
                    poker_post(db, commission, row.id, result['id'], seat, player['uid'])
                    total_fee += commission
            result['bank_fee'] = total_fee
            if state.get('last_result', {}).get('id') == result['id']: state['last_result'] = result
            db.add(PokerHand(table_id=row.id, hand_id=result['id'], result=encode(result)))
            archived = result['id']
    state['archived_seq'] = archived


def cleanup(db, state, now):
    for i, player in enumerate(state['seats']):
        if not player: continue
        if now - player['seen'] >= 90:
            player['leaving'] = True
        if not player.get('leaving') and player['stack'] > 0: continue
        h = state['hand']
        if h and i in h['players']: continue  # keep the seat identity until settlement
        if player['stack'] and not player.get('forfeited'):
            wallet_lock(db, player['uid'], read_balance=False)
            marker = db.query(Settings.value).filter_by(key=f"manual_sanction_at:{player['uid']}").scalar()
            if not marker or float(marker) < player.get('joined_at', 0):
                credit(db, player['uid'], player['stack'], 'poker_cashout')
        state['seats'][i] = None; state['version'] += 1


def deal(db, state, now):
    # The tick worker visits every table once per second. Looking up the bank
    # commission on every idle tick needlessly hits remote PostgreSQL. Fetch
    # the rule once per actual hand, then freeze it for settlement.
    if not game.deal(state, now):
        return False
    from bank_commission import rule
    state['bank_rule'] = rule(db, 'poker', 'win', Settings)
    if state['hand']:
        state['hand']['bank_rule'] = state['bank_rule']
    return True


def advance_all(db, rows, now):
    states = {}
    public = public_enabled(db)
    presence = dict(db.query(PokerPresence.user_id, PokerPresence.seen).filter(PokerPresence.seen >= now - 100).all())
    for row in rows:
        original_state = row.state
        state = json.loads(original_state)
        # Background ticks, refunds and automatic hand settlement can change
        # balances for players other than the caller. Guard every occupied
        # identity before advancing a table, in the same SQL transaction.
        from party_android_recovery_barrier import guard_writes, WriteBarrierError
        seated_ids = [player['uid'] for player in state['seats'] if player]
        if seated_ids:
            try:
                guard_writes(db.connection(), *seated_ids, wait=False)
            except WriteBarrierError as exc:
                if str(exc) not in ('account_frozen', 'identity_busy'): raise
                # Preserve this table's escrow and advance unrelated tables.
                states[row.id] = state
                continue
        db.refresh(row)
        if row.state != original_state:
            raise WriteBarrierError('table_changed_during_migration')
        for player in state['seats']:
            if player: player['seen'] = max(player['seen'], presence.get(player['uid'], 0))
        if not public:
            for player in state['seats']:
                if player and not allowed(db, player['uid']): player['leaving'] = True
        blocked = {uid for uid, in db.query(BotUserBlock.user_id).filter(
            BotUserBlock.user_id.in_(seated_ids)).all()} if seated_ids else set()
        keys = [f"manual_sanction_at:{uid}" for uid in seated_ids]
        sanctions = dict(db.query(Settings.key, Settings.value).filter(Settings.key.in_(keys)).all()) if keys else {}
        for i, player in enumerate(state['seats']):
            if not player:
                continue
            stamp = sanctions.get(f"manual_sanction_at:{player['uid']}")
            if stamp and float(stamp) >= player.get('joined_at', 0):
                player['forfeited'] = True
            if player['uid'] in blocked or player.get('forfeited'):
                player['leaving'] = True
                game.fold_leaver(state, i, now)
        game.tick(state, now)
        archive(db, row, state)
        cleanup(db, state, now)
        deal(db, state, now)
        archive(db, row, state)
        encoded = encode(state)
        if encoded != original_state:
            row.state = encoded
        states[row.id] = state
    return states


def user_seat(states, uid):
    for table_id, state in states.items():
        i = game.seated(state, uid)
        if i is not None: return table_id, i
    return None, None


def public_result(result):
    return {k: v for k, v in result.items() if k != 'participants'} if result else None


def snapshot(row, state, uid, now):
    h = state['hand']; own = game.seated(state, uid)
    seats = []
    for i, p in enumerate(state['seats']):
        if not p: seats.append(None); continue
        playing = bool(h and i in h['players'])
        cards = h['hole'].get(str(i), []) if h and own == i else []
        if not h and state['last_result']:
            cards = state['last_result']['revealed'].get(str(i), [])
        seats.append({'seat': i, 'name': p['name'], 'stack': p['stack'], 'self': i == own,
            'cards': cards, 'card_count': 2 if playing else len(cards),
            'bet': h['bets'][i] if h else 0,
            'folded': bool(playing and i in h['folded']), 'playing': playing,
            'leaving': p.get('leaving', False), 'action': p.get('action', ''),
            'allin': bool(playing and p['stack'] == 0 and i not in h['folded'])})
    own_combination = None
    if own is not None and h and str(own) in h['hole']:
        own_combination = {**game.current_combination(h['hole'][str(own)] + h['board']), 'hand_id': h['id']}
    elif own is not None and state['last_result']:
        result = state['last_result']
        owners = dict(zip(result.get('player_seats', []), result.get('participants', [])))
        shown = result.get('revealed', {}).get(str(own))
        if owners.get(own) == uid and shown:
            own_combination = {**game.current_combination(shown + result['board']), 'hand_id': result['id']}
    return {'id': row.id, 'name': row.name, 'version': state['version'], 'small': state['small'],
        'big': state['big'], 'min_buy': row.min_buy, 'max_buy': row.max_buy, 'seats': seats,
        'own_seat': own, 'button': state['button'], 'turn_seconds': state['turn_seconds'],
        'server_time': now, 'next_deal': state['next_deal'],
        'hand': {'id': h['id'], 'stage': h['stage'], 'board': h['board'],
                 'pot': sum(h['total']), 'turn': h['turn'], 'deadline': h['deadline'],
                 'small_seat': h['small_seat'], 'big_seat': h['big_seat']} if h else None,
        'legal': game.legal(state, own) if own is not None else None,
        'own_combination': own_combination,
        'bank_rule': h.get('bank_rule', {}) if h else state.get('bank_rule', {'bps': 0, 'minimum': 0}),
        'last_result': public_result(state['last_result']),
        'history': [public_result(x) for x in state['log'][-5:][::-1]]}


class Conflict(ValueError): pass


def operate(uid, data=None, now=None):
    now = time.time() if now is None else now
    if data is not None and not isinstance(data, dict): raise ValueError('Некорректный запрос')
    with SessionLocal() as db:
        lock(db)
        from party_android_recovery_barrier import guard_writes
        guard_writes(db.connection(), uid)
        rows = db.query(PokerTable).order_by(PokerTable.id).all()
        states = advance_all(db, rows, now)
        wallet_lock(db, uid, read_balance=False)
        if sanctioned(db, uid, BotUserBlock, Settings):
            raise PermissionError('Аккаунт SCM заблокирован')
        own_table, own_seat = user_seat(states, uid)
        if not allowed(db, uid) and own_table is None:
            raise PermissionError('SCM Казино пока доступно только администрации')
        if data is not None:
            key = data.get('request_key')
            if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', key):
                raise ValueError('Некорректный ключ операции')
            digest = hashlib.sha256(encode(data).encode()).hexdigest()
            prior = db.query(PokerOperation).filter_by(user_id=uid, request_key=key).first()
            if prior and prior.digest != digest: raise Conflict('Ключ уже использован для другого действия')
            if not prior:
                action = data.get('action')
                table_id = data.get('table_id')
                if type(table_id) is not int: raise ValueError('Выберите стол')
                row = next((r for r in rows if r.id == table_id), None)
                if row is None: raise ValueError('Стол не найден')
                state = states[table_id]
                seated_ids = [player['uid'] for player in state['seats'] if player]
                if seated_ids:
                    guard_writes(db.connection(), *seated_ids)
                if action == 'join':
                    if not allowed(db, uid): raise PermissionError('Доступ к казино выключен')
                    if own_table is not None: raise ValueError('Сначала выйдите из текущего стола')
                    if not registered_for_roulette(db, uid): raise PermissionError('Сначала зарегистрируйте ник и тег в SCM Bot')
                    amount, seat = data.get('amount'), data.get('seat')
                    if type(amount) is not int or not row.min_buy <= amount <= row.max_buy:
                        raise ValueError(f'Вход за стол: от {row.min_buy} до {row.max_buy} Е')
                    if type(seat) is not int or not 0 <= seat < 9 or state['seats'][seat]:
                        raise Conflict('Место уже занято. Выберите другое')
                    if wallet_lock(db, uid) < amount: raise ValueError('Недостаточно Е на общем балансе')
                    credit(db, uid, -amount, 'poker_buyin')
                    name = db.query(NicknameRegistry.game_nickname).filter_by(user_id=uid).scalar() or 'Игрок'
                    state['seats'][seat] = {'uid': uid, 'name': str(name)[:40], 'stack': amount,
                                            'seen': now, 'joined_at': now, 'action': '', 'leaving': False}
                    own_table, own_seat = table_id, seat
                    state['version'] += 1
                    deal(db, state, now)
                elif action == 'leave':
                    if own_table != table_id: raise ValueError('Вы не сидите за этим столом')
                    state['seats'][own_seat]['leaving'] = True
                    game.fold_leaver(state, own_seat, now)
                    archive(db, row, state)
                    cleanup(db, state, now)
                elif action in ('fold', 'check', 'call', 'raise', 'allin'):
                    if own_table != table_id: raise ValueError('Вы не сидите за этим столом')
                    h = state['hand']
                    if not h or data.get('hand_id') != h['id'] or data.get('version') != state['version']:
                        raise Conflict('Стол обновился. Проверьте текущий ход')
                    state['seats'][own_seat]['seen'] = now
                    game.act(state, own_seat, action, data.get('amount'), now)
                    archive(db, row, state)
                    cleanup(db, state, now)
                else: raise ValueError('Неизвестное действие')
                archive(db, row, state)
                row.state = encode(state)
                db.add(PokerOperation(user_id=uid, request_key=key, digest=digest))
        own_table, own_seat = user_seat(states, uid)
        if own_table is not None:
            seated_ids = [player['uid'] for player in states[own_table]['seats'] if player]
            if seated_ids:
                guard_writes(db.connection(), *seated_ids)
            states[own_table]['seats'][own_seat]['seen'] = now
            next(r for r in rows if r.id == own_table).state = encode(states[own_table])
        answer = {'balance': _wallet_read(db, uid), 'own_table': own_table, 'is_super': is_super(uid),
            'tables': [snapshot(r, states[r.id], uid, now) for r in rows]}
        db.commit()
        return answer


_last_tick_slow_warning = 0.0


def tick_tables():
    """Only enter the expensive hand/wallet lock when a seat is occupied.

    With zero poker players, the Bothost worker must not write three table
    rows every second. A joining player is handled immediately by operate()
    and the next background pass will pick up the active hand.
    """
    global _last_tick_slow_warning
    started = time.perf_counter()
    with SessionLocal() as scan:
        occupied = any(
            any(json.loads(raw).get('seats', []))
            for (raw,) in scan.query(PokerTable.state).all()
        )
    if not occupied:
        return False
    with SessionLocal() as db:
        lock(db)
        try:
            advance_all(db, db.query(PokerTable).all(), time.time())
        except __import__('party_android_recovery_barrier').WriteBarrierError as exc:
            db.rollback()
            if str(exc) not in ('account_frozen', 'identity_busy', 'table_changed_during_migration'):
                raise
            # Keep escrow and table JSON unchanged until migration resolves.
            return False
        db.commit()
    elapsed_ms = (time.perf_counter() - started) * 1000
    if elapsed_ms >= 750 and time.monotonic() - _last_tick_slow_warning >= 30:
        _last_tick_slow_warning = time.monotonic()
        log.warning('SLOW_POKER_TICK duration_ms=%.0f', elapsed_ms)
    return True


def read_state(uid, now=None):
    """Polling never takes the global money/hand lock or writes table JSON.

    Presence has its own per-user row, avoiding lost updates against a hand
    transaction and preventing nine polling clients from serializing play.
    """
    now = time.time() if now is None else now
    with SessionLocal() as db:
        if sanctioned(db, uid, BotUserBlock, Settings):
            raise PermissionError('Аккаунт SCM заблокирован')
        rows = db.query(PokerTable).order_by(PokerTable.id).all()
        states = {row.id: json.loads(row.state) for row in rows}
        own_table, _ = user_seat(states, uid)
        if not allowed(db, uid) and own_table is None:
            raise PermissionError('SCM Казино пока доступно только администрации')
        if own_table is not None:
            # Polling updates presence; do not mutate a frozen account.
            from party_android_recovery_barrier import guard_writes
            guard_writes(db.connection(), uid)
            if db.get_bind().dialect.name == 'postgresql':
                from sqlalchemy.dialects.postgresql import insert
            else:
                from sqlalchemy.dialects.sqlite import insert
            # The Mini App polls every two seconds. Persist presence at
            # most once per five seconds, reducing remote PostgreSQL writes
            # without delaying any player past the 60-second deal TTL.
            stmt = insert(PokerPresence).values(user_id=uid, seen=now)
            db.execute(stmt.on_conflict_do_update(index_elements=[PokerPresence.user_id],
                set_={'seen': now}, where=PokerPresence.seen < now - 5))
        result = {'balance': _wallet_read(db, uid), 'own_table': own_table, 'is_super': is_super(uid),
                  'tables': [snapshot(row, states[row.id], uid, now) for row in rows]}
        db.commit()
        return result


async def state(req):
    from clicker_api import j
    uid = _principal(req)
    try: return j(read_state(uid))
    except PermissionError as exc: return j({'error': str(exc)}, 403)
    except __import__('party_android_recovery_barrier').WriteBarrierError as exc:
        if str(exc) != 'account_frozen': raise
        return j({'error':'Аккаунт временно заморожен для переноса Telegram ID'}, 409)


async def action(req):
    from clicker_api import j
    uid = _principal(req)
    try: return j(operate(uid, await req.json()))
    except __import__('party_android_recovery_barrier').WriteBarrierError as exc:
        if str(exc) != 'account_frozen': raise
        return j({'error':'Аккаунт временно заморожен для переноса Telegram ID'}, 409)
    except PermissionError as exc: return j({'error': str(exc)}, 403)
    except Conflict as exc: return j({'error': str(exc)}, 409)
    except (ValueError, TypeError) as exc: return j({'error': str(exc)}, 400)


async def admin(req):
    from clicker_api import j
    uid = _principal(req)
    if not is_super(uid): return j({'error': 'Только для суперадминистратора'}, 403)
    data = await req.json()
    if not isinstance(data, dict): return j({'error': 'Некорректные настройки'}, 400)
    small, big, seconds = data.get('small'), data.get('big'), data.get('turn_seconds', 30)
    if (type(small) is not int or type(big) is not int or not 1 <= small <= big <= 1000000
            or big != small * 2 or type(seconds) is not int or not 15 <= seconds <= 60):
        return j({'error': 'Блайнды: 1–1 000 000 Е, большой = 2 × малый. Ход: 15–60 сек.'}, 400)
    name = str(data.get('name') or 'SCM Poker').strip()[:40]
    with SessionLocal() as db:
        lock(db)
        if db.query(PokerTable.id).count() >= 12: return j({'error': 'Доступно не более 12 столов'}, 400)
        db.add(PokerTable(name=name, min_buy=big * 20, max_buy=big * 100,
                          state=encode(game.fresh_room(small, big, seconds))))
        db.commit()
    return j({'ok': True})


def install_routes(app):
    from clicker_api import _offload
    init_poker()
    for method, path, handler in [('get', '/api/poker/state', state),
                                  ('post', '/api/poker/action', action), ('post', '/api/poker/admin', admin)]:
        getattr(app.router, 'add_' + method)(path, _offload(handler))
    async def page(req):
        return web.FileResponse(Path(__file__).with_name('poker.html'), headers={'Cache-Control': 'no-store'})
    app.router.add_get('/poker', page)
    async def artwork(req):
        return web.FileResponse(Path(__file__).with_name('poker-card.svg'), headers={'Cache-Control': 'public, max-age=86400'})
    app.router.add_get('/poker-card.svg', artwork)
    async def people(req):
        return web.FileResponse(Path(__file__).with_name('poker-people-v2.webp'), headers={'Cache-Control': 'public, max-age=86400'})
    async def room_art(req):
        return web.FileResponse(Path(__file__).with_name('poker-room-v2.webp'), headers={'Cache-Control': 'public, max-age=86400'})
    app.router.add_get('/poker-theme/people.webp', people)
    app.router.add_get('/poker-theme/room.webp', room_art)
    async def worker():
        active = True
        while True:
            try: active = await asyncio.to_thread(tick_tables)
            except asyncio.CancelledError: raise
            except Exception:
                active = True
                log.exception('POKER_TICK_FAILED')
            await asyncio.sleep(1 if active else 5)
    async def lifecycle(application):
        task = asyncio.create_task(worker())
        yield
        task.cancel()
        try: await task
        except asyncio.CancelledError: pass
    app.cleanup_ctx.append(lifecycle)
