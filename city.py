"""SCM City closed multiplayer alpha. All property and E spending is server-owned."""
import hashlib
import json
import math
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web
from sqlalchemy import Column, Integer, BigInteger, Float, String, Text, UniqueConstraint, text
from sqlalchemy.orm import declarative_base
from models import engine, SessionLocal, Settings, NicknameRegistry
from roulette import is_admin, is_super, _wallet_read

Base = declarative_base()
FLAG = 'scm_city_public_enabled'
VERSION = 'city-alpha-2'
WIDTH, HEIGHT = 1800, 1400
SPAWN = [900, 1080]
BUILDINGS = [
    {'x': 100, 'y': 100, 'w': 440, 'h': 260, 'name': 'ЖИЛОЙ КВАРТАЛ', 'color': '#4a3852'},
    {'x': 680, 'y': 100, 'w': 440, 'h': 260, 'name': 'SCM MOTORS', 'color': '#254654'},
    {'x': 1260, 'y': 100, 'w': 430, 'h': 260, 'name': 'ПЕНТХАУСЫ', 'color': '#51405c'},
    {'x': 100, 'y': 570, 'w': 440, 'h': 300, 'name': 'МЕБЕЛЬ • HOME', 'color': '#494052'},
    {'x': 680, 'y': 570, 'w': 440, 'h': 300, 'name': 'КЛУБ SCM', 'color': '#4b3150'},
    {'x': 1260, 'y': 570, 'w': 430, 'h': 300, 'name': 'ГАРАЖИ', 'color': '#344254'},
    {'x': 100, 'y': 1100, 'w': 440, 'h': 210, 'name': 'ПОЧТА • РАБОТА', 'color': '#3f4358'},
    {'x': 1260, 'y': 1100, 'w': 430, 'h': 210, 'name': 'ПАРК', 'color': '#294a45'},
]
CATALOG = [
    {'id': 'studio', 'kind': 'home', 'name': 'Студия на Липовой', 'price': 8000, 'w': 12, 'h': 9, 'slots': 2, 'door': [320, 390]},
    {'id': 'loft', 'kind': 'home', 'name': 'Лофт в центре', 'price': 25000, 'w': 16, 'h': 11, 'slots': 4, 'door': [900, 390]},
    {'id': 'penthouse', 'kind': 'home', 'name': 'Пентхаус Skyline', 'price': 75000, 'w': 20, 'h': 14, 'slots': 8, 'door': [1470, 390]},
    {'id': 'compact', 'kind': 'car', 'name': 'City Compact', 'price': 3000, 'speed': 230, 'color': '#dfb94d'},
    {'id': 'sedan', 'kind': 'car', 'name': 'SCM Sedan', 'price': 9000, 'speed': 280, 'color': '#55b5c4'},
    {'id': 'sport', 'kind': 'car', 'name': 'Neon GT', 'price': 30000, 'speed': 340, 'color': '#c16cef'},
    {'id': 'sofa', 'kind': 'furniture', 'name': 'Диван', 'price': 450, 'w': 3, 'h': 1, 'color': '#bc597a', 'use': 'Отдыхаете на диване'},
    {'id': 'bed', 'kind': 'furniture', 'name': 'Кровать', 'price': 650, 'w': 2, 'h': 3, 'color': '#7d88bc', 'use': 'Отдыхаете на кровати'},
    {'id': 'table', 'kind': 'furniture', 'name': 'Стол', 'price': 250, 'w': 2, 'h': 2, 'color': '#bb8659'},
    {'id': 'chair', 'kind': 'furniture', 'name': 'Кресло', 'price': 200, 'w': 1, 'h': 1, 'color': '#cf9a67', 'use': 'Сидите в кресле'},
    {'id': 'tv', 'kind': 'furniture', 'name': 'Телевизор с тумбой', 'price': 500, 'w': 2, 'h': 1, 'color': '#59647d', 'use': 'Смотрите SCM TV'},
    {'id': 'plant', 'kind': 'furniture', 'name': 'Растение', 'price': 100, 'w': 1, 'h': 1, 'color': '#51ac7d'},
    {'id': 'lamp', 'kind': 'furniture', 'name': 'Торшер', 'price': 150, 'w': 1, 'h': 1, 'color': '#f1c47c'},
    {'id': 'shelf', 'kind': 'furniture', 'name': 'Полка', 'price': 300, 'w': 2, 'h': 1, 'color': '#a87d59', 'surface': True},
    {'id': 'books', 'kind': 'furniture', 'name': 'Книги', 'price': 60, 'w': 1, 'h': 1, 'color': '#6b91c6', 'small': True},
    {'id': 'vase', 'kind': 'furniture', 'name': 'Ваза', 'price': 80, 'w': 1, 'h': 1, 'color': '#b3bdd9', 'small': True},
    {'id': 'rug', 'kind': 'furniture', 'name': 'Ковёр', 'price': 180, 'w': 3, 'h': 2, 'color': '#855879', 'rug': True},
]
ITEMS = {item['id']: item for item in CATALOG}
DEPOT = [320, 1040]
DESTINATIONS = [[1470, 940], [320, 430], [1480, 430], [900, 520]]
WALLS = ['#54445b', '#38545a', '#625044', '#3c4260']
FLOORS = ['#765b4d', '#52576a', '#817562', '#4d6461']


class CityPlayer(Base):
    __tablename__ = 'scm_city_players'
    user_id = Column(BigInteger, primary_key=True, autoincrement=False)
    name = Column(String(40), nullable=False)
    x = Column(Float, nullable=False, default=900)
    y = Column(Float, nullable=False, default=1080)
    angle = Column(Float, nullable=False, default=0)
    scene = Column(String(80), nullable=False, default='city')
    driving = Column(String(30), nullable=False, default='')
    state = Column(Text, nullable=False)
    seen = Column(Float, nullable=False, default=0, index=True)
    moved = Column(Float, nullable=False, default=0)


class CityReceipt(Base):
    __tablename__ = 'scm_city_receipts'
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    request_key = Column(String(80), nullable=False)
    digest = Column(String(64), nullable=False)
    action = Column(String(30), nullable=False)
    item = Column(String(40), nullable=False, default='')
    amount = Column(BigInteger, nullable=False, default=0)
    created = Column(Float, nullable=False)
    __table_args__ = (UniqueConstraint('user_id', 'request_key', name='uq_city_receipt'),)


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def fresh():
    return {'homes': {}, 'cars': [], 'furniture': [], 'next_item': 1, 'xp': 0,
            'job': None, 'last_job': 0, 'daily': {'day': '', 'earned': 0}, 'version': 0}


def init_city():
    Base.metadata.create_all(engine, checkfirst=True)
    # A missing flag means closed. Never reset an existing setting on restart.


def public_enabled(db):
    return db.query(Settings.value).filter_by(key=FLAG).scalar() == '1'


def allowed(db, uid):
    return is_admin(db, uid) or public_enabled(db)


def set_public(uid, enabled):
    if not is_super(uid):
        raise PermissionError('Только для суперадминистраторов')
    if type(enabled) is not bool:
        raise ValueError('Ожидается переключатель доступа')
    with SessionLocal() as db:
        if db.get_bind().dialect.name == 'postgresql':
            db.execute(text('SELECT pg_advisory_xact_lock(:uid)'), {'uid': -734901})
        elif db.get_bind().dialect.name == 'sqlite':
            db.execute(text('BEGIN IMMEDIATE'))
        row = db.query(Settings).filter_by(key=FLAG).first()
        if row is None:
            db.add(Settings(key=FLAG, value='1' if enabled else '0'))
        else:
            row.value = '1' if enabled else '0'
        db.commit()


def require_access(db, uid):
    if not allowed(db, uid):
        raise PermissionError('SCM City пока доступен только администраторам и суперадминистраторам')


def lock_user(db, uid):
    if db.get_bind().dialect.name == 'sqlite':
        db.execute(text('BEGIN IMMEDIATE'))
    else:
        # Same wallet lock as roulette/slots/poker. Money and property commit together.
        db.execute(text('SELECT pg_advisory_xact_lock(:uid)'), {'uid': uid})


def player(db, uid, now):
    row = db.get(CityPlayer, uid)
    if row is None:
        name = db.query(NicknameRegistry.game_nickname).filter_by(user_id=uid).scalar() or 'Игрок'
        row = CityPlayer(user_id=uid, name=str(name)[:40], x=SPAWN[0], y=SPAWN[1],
                         state=encode(fresh()), scene='city', driving='', angle=0, seen=now, moved=now)
        db.add(row)
        db.flush()
    return row


def near(row, point, radius=100):
    return row.scene == 'city' and math.hypot(row.x-point[0], row.y-point[1]) <= radius


def city_free(x, y):
    return (20 <= x <= WIDTH-20 and 20 <= y <= HEIGHT-20 and not any(
        b['x']-14 < x < b['x']+b['w']+14 and b['y']-14 < y < b['y']+b['h']+14
        for b in BUILDINGS))


def scene_home(db, scene):
    try:
        _, owner, home = scene.split(':')
        owner = int(owner)
    except (ValueError, AttributeError):
        raise ValueError('Квартира не найдена')
    host = db.get(CityPlayer, owner)
    if not host:
        raise ValueError('Квартира не найдена')
    state = json.loads(host.state)
    room = state['homes'].get(home)
    if room is None or home not in ITEMS:
        raise ValueError('Квартира не найдена')
    return owner, home, room, state


def dimensions(item, rotation):
    return (item['h'], item['w']) if rotation % 2 else (item['w'], item['h'])


def validate_layout(layout, state, home):
    if not isinstance(layout, list) or len(layout) > 150:
        raise ValueError('Не более 150 предметов в квартире')
    owned = {p['id']: p for p in state['furniture']}
    used_elsewhere = {p['id'] for key, room in state['homes'].items() if key != home for p in room['layout']}
    seen, occupied, result = set(), set(), []
    room = ITEMS[home]
    surfaces, small_cells = set(), set()
    for p in layout:
        if not isinstance(p, dict):
            raise ValueError('Некорректный предмет')
        pid, x, y, rotation = (p.get(k) for k in ('id', 'x', 'y', 'rotation'))
        if type(pid) is not int or pid not in owned or pid in seen or pid in used_elsewhere:
            raise ValueError('Предмет не принадлежит вам или уже установлен')
        if any(type(v) is not int for v in (x, y, rotation)) or rotation not in range(4):
            raise ValueError('Некорректная позиция')
        item = ITEMS[owned[pid]['item']]
        w, h = dimensions(item, rotation)
        if x < 0 or y < 0 or x+w > room['w'] or y+h > room['h']:
            raise ValueError('Предмет выходит за стены')
        cells = {(a, b) for a in range(x, x+w) for b in range(y, y+h)}
        if not item.get('rug') and not item.get('small'):
            if occupied & cells or (room['w']//2, room['h']-1) in cells or (room['w']//2, room['h']-2) in cells:
                raise ValueError('Предметы пересекаются или перекрывают вход')
            occupied |= cells
            if item.get('surface') or item['id'] == 'table':
                surfaces |= cells
        if item.get('small'):
            if small_cells & cells:
                raise ValueError('Мелкие предметы пересекаются')
            small_cells |= cells
        seen.add(pid)
        result.append({'id': pid, 'x': x, 'y': y, 'rotation': rotation})
    if not small_cells <= surfaces:
        raise ValueError('Книги и вазы нужно поставить на стол или полку')
    # Every free floor tile must remain reachable from the door.
    start = (room['w']//2, room['h']-1)
    reachable, queue = {start}, [start]
    for a, b in queue:
        for cell in ((a+1,b),(a-1,b),(a,b+1),(a,b-1)):
            if 0 <= cell[0] < room['w'] and 0 <= cell[1] < room['h'] and cell not in occupied and cell not in reachable:
                reachable.add(cell); queue.append(cell)
    if len(reachable) != room['w']*room['h']-len(occupied):
        raise ValueError('Оставьте проход ко всем свободным участкам квартиры')
    return result


def move(db, row, state, data, now):
    x, y, angle = data.get('x'), data.get('y'), data.get('angle', 0)
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in (x, y, angle)):
        raise ValueError('Некорректные координаты')
    dt = min(2.0, max(0, now-row.moved))
    speed = ITEMS[row.driving]['speed'] if row.driving else 175
    if row.scene != 'city':
        owner, home, room, host = scene_home(db, row.scene)
        if owner != row.user_id and not room.get('open'):
            row.scene, row.x, row.y, row.driving = 'city', SPAWN[0], SPAWN[1], ''
            row.moved = now
            return
        speed = 3.5
        def free(a, b):
            if not (.25 <= a <= ITEMS[home]['w']-.25 and .25 <= b <= ITEMS[home]['h']-.25):
                return False
            inventory = {p['id']: ITEMS[p['item']] for p in host['furniture']}
            for p in room['layout']:
                item = inventory[p['id']]
                if item.get('rug') or item.get('small'): continue
                w, h = dimensions(item, p['rotation'])
                if p['x']-.16 < a < p['x']+w+.16 and p['y']-.16 < b < p['y']+h+.16: return False
            return True
    else:
        free = city_free
    distance = math.hypot(x-row.x, y-row.y)
    # Reject speed hacks and check the full segment, not just the destination.
    if distance <= speed*dt + .01:
        steps = max(1, math.ceil(distance / (8 if row.scene == 'city' else .15)))
        if all(free(row.x+(x-row.x)*i/steps, row.y+(y-row.y)*i/steps) for i in range(1,steps+1)):
            row.x, row.y, row.angle = x, y, angle % (2*math.pi)
    row.moved = now


def spend(db, uid, price, item):
    if _wallet_read(db, uid) < price:
        raise ValueError('Недостаточно ебалов на общем балансе SCM')
    from clicker_api import core_delta
    core_delta(None, uid, -price, giver=uid, reason='city_buy:'+item, bot_db=db)


class Conflict(ValueError): pass


def operate(uid, data=None, now=None):
    now = time.time() if now is None else now
    with SessionLocal() as db:
        lock_user(db, uid)
        require_access(db, uid)
        row = player(db, uid, now)
        state = json.loads(row.state)
        if data is not None:
            if not isinstance(data, dict): raise ValueError('Некорректный запрос')
            action = data.get('action')
            if action == 'move':
                move(db, row, state, data, now)
            else:
                key = data.get('request_key')
                if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', key):
                    raise ValueError('Некорректный ключ операции')
                digest = hashlib.sha256(encode(data).encode()).hexdigest()
                prior = db.query(CityReceipt).filter_by(user_id=uid, request_key=key).first()
                if prior and prior.digest != digest: raise Conflict('Ключ уже использован')
                if not prior:
                    amount, item_id = 0, data.get('item', '')
                    if not isinstance(item_id, str) or len(item_id) > 40: raise ValueError('Некорректный предмет')
                    if action == 'buy':
                        item = ITEMS.get(item_id)
                        if item is None: raise ValueError('Предмет не найден')
                        if item['kind'] == 'home':
                            if item_id in state['homes']: raise ValueError('Квартира уже куплена')
                            state['homes'][item_id] = {'layout': [], 'open': False, 'wall': 0, 'floor': 0}
                        elif item['kind'] == 'car':
                            if item_id in state['cars']: raise ValueError('Машина уже куплена')
                            slots = max([2]+[ITEMS[h]['slots'] for h in state['homes']])
                            if len(state['cars']) >= slots: raise ValueError('Нужна квартира с большим гаражом')
                            state['cars'].append(item_id)
                        else:
                            if len(state['furniture']) >= 300: raise ValueError('Склад заполнен: 300 предметов')
                            state['furniture'].append({'id': state['next_item'], 'item': item_id})
                            state['next_item'] += 1
                        amount = -item['price']
                        spend(db, uid, item['price'], item_id)
                    elif action == 'drive':
                        if row.scene != 'city': raise ValueError('Сначала выйдите на улицу')
                        if item_id and item_id not in state['cars']: raise PermissionError('Машина вам не принадлежит')
                        row.driving = item_id
                        row.moved = now
                    elif action == 'enter':
                        owner = data.get('owner', uid)
                        if type(owner) is not int or owner <= 0 or item_id not in state['homes'] and owner == uid:
                            raise ValueError('Квартира не найдена')
                        if item_id not in ITEMS or ITEMS[item_id]['kind'] != 'home': raise ValueError('Квартира не найдена')
                        if not near(row, ITEMS[item_id]['door'], 130): raise ValueError('Подойдите ко входу в дом')
                        _, _, room, _ = scene_home(db, f'home:{owner}:{item_id}')
                        if owner != uid and not room.get('open'): raise PermissionError('Хозяин закрыл квартиру')
                        row.scene, row.driving = f'home:{owner}:{item_id}', ''
                        row.x, row.y = ITEMS[item_id]['w']//2+.5, ITEMS[item_id]['h']-1.0
                        row.moved = now
                    elif action == 'exit':
                        if row.scene == 'city': raise ValueError('Вы уже на улице')
                        _, home, _, _ = scene_home(db, row.scene)
                        row.scene = 'city'; row.x, row.y = ITEMS[home]['door']; row.moved = now
                    elif action in ('layout', 'decorate', 'privacy'):
                        if item_id not in state['homes']: raise PermissionError('Квартира вам не принадлежит')
                        room = state['homes'][item_id]
                        if action == 'layout':
                            if data.get('version') != state['version']: raise Conflict('Обстановка изменилась. Обновите квартиру')
                            room['layout'] = validate_layout(data.get('layout'), state, item_id)
                            if row.scene == f'home:{uid}:{item_id}':
                                row.x, row.y = ITEMS[item_id]['w']//2+.5, ITEMS[item_id]['h']-1.0
                        elif action == 'privacy':
                            if type(data.get('open')) is not bool: raise ValueError('Некорректный доступ')
                            room['open'] = data['open']
                        else:
                            wall, floor = data.get('wall'), data.get('floor')
                            if type(wall) is not int or type(floor) is not int or wall not in range(4) or floor not in range(4):
                                raise ValueError('Выберите отделку')
                            if (wall, floor) != (room['wall'], room['floor']):
                                spend(db, uid, 100, 'decoration'); amount = -100
                                room.update(wall=wall, floor=floor)
                    elif action == 'job_start':
                        if not near(row, DEPOT): raise ValueError('Подойдите к почте на юго-западе')
                        if state['job']: raise ValueError('Сначала завершите доставку')
                        if now-state['last_job'] < 30: raise ValueError('Новый заказ будет доступен через 30 секунд')
                        target = DESTINATIONS[(state['xp']//25) % len(DESTINATIONS)]
                        state['job'] = {'target': target, 'started': now, 'reward': 100}
                    elif action == 'job_finish':
                        job = state['job']
                        if not job or not near(row, job['target'], 90): raise ValueError('Доберитесь до точки доставки')
                        if now-job['started'] < 8: raise ValueError('Доставка ещё не завершена')
                        day = datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%d')
                        if state['daily']['day'] != day: state['daily'] = {'day': day, 'earned': 0}
                        if state['daily']['earned'] >= 1000: raise ValueError('Лимит наград за сегодня: 1 000 Е')
                        from clicker_api import core_delta
                        amount = job['reward']
                        core_delta(None, uid, amount, giver=uid, reason='city_delivery', bot_db=db)
                        state['daily']['earned'] += amount
                        state['xp'] += 25; state['job'] = None; state['last_job'] = now
                    elif action == 'job_cancel': state['job'] = None
                    else: raise ValueError('Неизвестное действие')
                    state['version'] += 1
                    db.add(CityReceipt(user_id=uid, request_key=key, digest=digest, action=action,
                                       item=item_id, amount=amount, created=now))
        row.seen = now
        row.state = encode(state)
        db.flush()
        result = snapshot(db, row, state, now)
        db.commit()
        return result


def snapshot(db, row, state, now):
    peers = db.query(CityPlayer).filter(CityPlayer.seen >= now-10, CityPlayer.scene == row.scene,
                                        CityPlayer.user_id != row.user_id).limit(30).all()
    def person(p):
        return {'uid': p.user_id, 'name': p.name, 'x': p.x, 'y': p.y, 'angle': p.angle, 'driving': p.driving}
    home_view = None
    if row.scene != 'city':
        owner, home, room, host = scene_home(db, row.scene)
        home_view = {'owner': owner, 'item': home, **room, 'furniture': host['furniture']}
    return {'build': VERSION, 'self': {**person(row), 'scene': row.scene}, 'state': state,
            'balance': _wallet_read(db, row.user_id), 'level': 1+state['xp']//100,
            'peers': [person(p) for p in peers], 'home': home_view}


def directory(uid):
    with SessionLocal() as db:
        require_access(db, uid)
        # Only online owners explicitly opening their doors appear here.
        rows = db.query(CityPlayer).filter(CityPlayer.seen >= time.time()-60).limit(100).all()
        return [{'owner': r.user_id, 'name': r.name, 'item': home} for r in rows
                for home, room in json.loads(r.state)['homes'].items() if room.get('open')]


def principal(req):
    from clicker_api import valid_init
    user = valid_init(req.headers.get('X-Telegram-Init-Data', ''))
    if not user: raise web.HTTPUnauthorized(text=encode({'error': 'Откройте SCM City через бота в Telegram'}), content_type='application/json')
    from game_profile_access import require_primary_game_profile
    require_primary_game_profile(int(user['id']))
    return int(user['id'])


async def state_api(req):
    from clicker_api import j
    uid = principal(req)
    try: return j(operate(uid))
    except PermissionError as exc: return j({'error': str(exc)}, 403)


async def action_api(req):
    from clicker_api import j
    uid = principal(req)
    try: return j(operate(uid, await req.json()))
    except PermissionError as exc: return j({'error': str(exc)}, 403)
    except Conflict as exc: return j({'error': str(exc)}, 409)
    except (ValueError, TypeError) as exc: return j({'error': str(exc)}, 400)


async def catalog_api(req):
    from clicker_api import j
    uid = principal(req)
    with SessionLocal() as db:
        if not allowed(db, uid): return j({'error': 'SCM City пока закрыт'}, 403)
    return j({'items': CATALOG, 'map': {'w': WIDTH, 'h': HEIGHT, 'buildings': BUILDINGS,
               'depot': DEPOT}, 'walls': WALLS, 'floors': FLOORS})


async def directory_api(req):
    from clicker_api import j
    uid = principal(req)
    try: return j({'homes': directory(uid)})
    except PermissionError as exc: return j({'error': str(exc)}, 403)


def install_routes(app):
    from clicker_api import _offload
    init_city()
    for method, path, fn in [('get', 'state', state_api), ('post', 'action', action_api),
                             ('get', 'catalog', catalog_api), ('get', 'directory', directory_api)]:
        getattr(app.router, 'add_'+method)('/api/city/'+path, _offload(fn))
    async def page(req):
        return web.FileResponse(Path(__file__).with_name('city.html'), headers={'Cache-Control': 'no-store'})
    async def script(req):
        return web.FileResponse(Path(__file__).with_name('city.js'), headers={'Cache-Control': 'no-cache'})
    app.router.add_get('/city', page)
    app.router.add_get('/city.js', script)
