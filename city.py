"""SCM City closed multiplayer alpha. All property and E spending is server-owned."""
import logging
import hashlib
import json
import math
import re
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web
from sqlalchemy import Column, Integer, BigInteger, Float, String, Text, UniqueConstraint, text, case, tuple_
from sqlalchemy.orm import declarative_base
from models import engine, SessionLocal, Settings, NicknameRegistry
from roulette import is_admin, is_super, _wallet_read

log=logging.getLogger('scm.city')
Base = declarative_base()
FLAG = 'scm_city_public_enabled'
VERSION = 'city-alpha-10'
WIDTH, HEIGHT = 3000, 2200
FUEL_CAPACITY = 100.0
FUEL_PER_SECOND = 100.0 / (20 * 60)
EMPTY_CAR_SPEED = 24.0
SPAWN = [900, 1080]
BUILDINGS = [
    {'x': 100, 'y': 100, 'w': 440, 'h': 260, 'name': 'ЖИЛОЙ КВАРТАЛ', 'architecture':'terrace', 'color': '#4a3852'},
    {'x': 680, 'y': 100, 'w': 440, 'h': 260, 'name': 'SCM MOTORS', 'architecture':'showroom', 'color': '#254654'},
    {'x': 1260, 'y': 100, 'w': 430, 'h': 260, 'name': 'ПЕНТХАУСЫ', 'architecture':'glass', 'color': '#51405c'},
    {'x': 100, 'y': 570, 'w': 440, 'h': 300, 'name': 'МЕБЕЛЬ • HOME', 'architecture':'villa', 'color': '#494052'},
    {'x': 680, 'y': 570, 'w': 440, 'h': 300, 'name': 'КИНО • STARLIGHT', 'kind':'cinema', 'architecture':'cinema', 'color': '#4b3150'},
    {'x': 1260, 'y': 570, 'w': 430, 'h': 300, 'name': 'СЕРВИС • SCM MOTORS', 'kind':'repair', 'architecture':'warehouse', 'color': '#344254'},
    {'x': 100, 'y': 1100, 'w': 440, 'h': 210, 'name': 'ПОЧТА • РАБОТА', 'architecture':'heritage', 'color': '#3f4358'},
    {'x': 1260, 'y': 1100, 'w': 1060, 'h': 870, 'name': 'ПАРК', 'color': '#294a45', 'kind':'park'},
]
# Preserve the original district and all existing home entrances.
LANDMARKS = [
    {'x':680,'y':1660,'w':440,'h':270,'name':'ШТРАФСТОЯНКА • SCM','color':'#6b6250','kind':'impound'},
    BUILDINGS[5], BUILDINGS[4],
    {'x':2420,'y':620,'w':400,'h':270,'name':'ОРУЖИЕ • SCM ARMS','color':'#495452','kind':'weapons'},
    {'x':1840,'y':100,'w':430,'h':260,'name':'SCM БАНК','color':'#4a4969','kind':'bank'},
    {'x':2420,'y':100,'w':400,'h':260,'name':'SCM Е-БАНК','color':'#334e62','kind':'bank'},
    {'x':2420,'y':1140,'w':400,'h':270,'name':'АЗС • NEON FUEL','color':'#355c62','kind':'fuel'},
    {'x':1840,'y':620,'w':430,'h':270,'name':'ОДЕЖДА • SCM STYLE','color':'#604463','kind':'clothing'},
    {'x':2420,'y':1660,'w':400,'h':270,'name':'БОКС • SCM ARENA','color':'#655240','kind':'arena'},
    {'x':1400,'y':1270,'w':270,'h':210,'name':'КОЛЕСО ОБОЗРЕНИЯ','color':'#3b5754','kind':'fair'},
    {'x':2020,'y':1200,'w':220,'h':160,'name':'СПОРТ В ПАРКЕ','color':'#385c47','kind':'stadium'},
    {'x':2020,'y':1620,'w':220,'h':170,'name':'ПАРКОВЫЙ ПРУД','color':'#315e69','kind':'waterfront'},
    {'x':100,'y':1660,'w':440,'h':270,'name':'ЦЕРКОВЬ • СВЯТОЙ НИКОЛАЙ','architecture':'church','color':'#b5a583','kind':'church'},
]
BUILDINGS.extend(b for b in LANDMARKS if b not in BUILDINGS)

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
CATALOG.extend([
    {'id':'g_class','kind':'car','name':'SCM G-Class · Гелик','price':45000,'speed':245,'color':'#3b4544'},
    {'id':'pistol','kind':'weapon','name':'Пистолет','price':2500,'damage':10,'range':380,'cooldown':.55,'rounds':30},
    {'id':'rifle','kind':'weapon','name':'Автомат','price':10000,'damage':20,'range':460,'cooldown':.2,'rounds':90},
    {'id':'pistol_ammo','kind':'ammo','name':'Патроны для пистолета · 30','price':100,'weapon':'pistol','rounds':30},
    {'id':'rifle_ammo','kind':'ammo','name':'Патроны для автомата · 90','price':250,'weapon':'rifle','rounds':90},
    {'id': 'gt_r', 'kind': 'car', 'name': 'SCM GT-R', 'price': 60000, 'speed': 370, 'color': '#bb4d46'},
    {'id': 'hyper', 'kind': 'car', 'name': 'SCM Hyperion', 'price': 120000, 'speed': 400, 'color': '#c3c9bd'},
    {'id': 'mens_street', 'kind': 'clothes', 'name': 'Мужской стрит-костюм', 'price': 250, 'gender': 'male', 'color': '#558fcd', 'style': 'pants'},
    {'id': 'mens_sport', 'kind': 'clothes', 'name': 'Мужской спортивный костюм', 'price': 450, 'gender': 'male', 'color': '#df9866', 'style': 'pants'},
    {'id': 'mens_suit', 'kind': 'clothes', 'name': 'Мужской деловой костюм', 'price': 900, 'gender': 'male', 'color': '#525f79', 'style': 'pants'},
    {'id': 'womens_skirt', 'kind': 'clothes', 'name': 'Юбка и блузка', 'price': 250, 'gender': 'female', 'color': '#d285b1', 'style': 'skirt'},
    {'id': 'womens_sport', 'kind': 'clothes', 'name': 'Женский спортивный костюм', 'price': 450, 'gender': 'female', 'color': '#9e8bd2', 'style': 'pants'},
    {'id': 'womens_dress', 'kind': 'clothes', 'name': 'Вечернее платье', 'price': 900, 'gender': 'female', 'color': '#bd698c', 'style': 'skirt'},
])
CATALOG.extend([
    {'id':'mens_red_shorts','kind':'clothes','name':'Красная футболка и шорты','price':300,'gender':'male','color':'#c94843','bottom':'#394b64','style':'shorts'},
    {'id':'mens_green_shorts','kind':'clothes','name':'Зелёная футболка и шорты','price':300,'gender':'male','color':'#4b916e','bottom':'#c5b594','style':'shorts'},
    {'id':'womens_red_shorts','kind':'clothes','name':'Красный топ и шорты','price':300,'gender':'female','color':'#c94843','bottom':'#374e66','style':'shorts'},
])
ITEMS = {item['id']: item for item in CATALOG}
CAR_COLORS = ['#242c30','#e0dfd2','#aa4545','#497f9c','#53745c','#9b9e9c']
SERVICE_PRICES = {'fuel':10, 'decoration':100, 'paint':200, 'repair':10}
PARKING = [{'x':x,'y':y,'w':55,'h':100} for y in [1160,1310] for x in [730,805,880,955,1030]] + [{'x':x,'y':1950,'w':55,'h':65} for x in [730,805,880,955,1030]]

SCENERY_CARS = [
    {'owner':0,'item':'npc_1','model':'sedan','x':755,'y':1210,'angle':-math.pi/2,'color':'#6b7b92'},
    {'owner':0,'item':'npc_2','model':'compact','x':980,'y':1210,'angle':-math.pi/2,'color':'#c1a26a'},
    {'owner':0,'item':'npc_3','model':'sedan','x':1210,'y':720,'angle':math.pi/2,'color':'#8f96b8'},
    {'owner':0,'item':'npc_4','model':'sedan','x':600,'y':220,'angle':-math.pi/2,'color':'#b27584'},
]
BENCHES = [{'id':i,'x':x,'y':y} for i,(x,y) in enumerate([(1315,1176),(1630,1176),(1315,1535),(1630,1535),(1790,1176),(1880,1535),(2240,1450),(1930,1870),(1390,1870),(1640,1870),(2250,1870),(1790,1940)])]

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


class CityVehicle(Base):
    __tablename__ = 'scm_city_vehicles'
    id = Column(Integer, primary_key=True)
    owner_id = Column(BigInteger, nullable=False, index=True)
    item = Column(String(30), nullable=False)
    x = Column(Float, nullable=False)
    y = Column(Float, nullable=False)
    angle = Column(Float, nullable=False, default=0)
    __table_args__ = (UniqueConstraint('owner_id', 'item', name='uq_city_vehicle_owner_item'),)


class CityBoxing(Base):
    __tablename__ = 'scm_city_boxing'
    id = Column(Integer, primary_key=True)
    p1 = Column(BigInteger, nullable=False, index=True)
    p2 = Column(BigInteger, nullable=True, index=True)
    status = Column(String(16), nullable=False, index=True)
    body = Column(Text, nullable=False)
    updated = Column(Float, nullable=False)


def latest_bout(db, uid):
    return db.query(CityBoxing).filter((CityBoxing.p1 == uid) | (CityBoxing.p2 == uid)).order_by(CityBoxing.id.desc()).first()


def bout_view(db, uid, now):
    bout = latest_bout(db, uid)
    if bout is None: return None
    body = json.loads(bout.body)
    if uid in body.get('dismissed', []): return None
    status = bout.status
    winner = body.get('winner')
    if status == 'waiting' and now > body['expires']:
        status = 'finished'
    if status == 'active' and now > body['expires']:
        status = 'finished'
        hp = body['health'];winner = None if hp[0] == hp[1] else (bout.p1 if hp[0] > hp[1] else bout.p2)
    fighters = []
    for index, actor in enumerate([bout.p1, bout.p2]):
        if actor is None: continue
        p = db.get(CityPlayer, actor);state = json.loads(p.state)
        fighters.append({'uid': actor, 'name': p.name, 'health': body['health'][index],
                         'stamina': min(100, body['stamina'][index]+max(0, now-body['stamina_at'])*9),
                         'guard': body['guard'][index] > now, 'dodge': body['dodge'][index] > now,
                         'appearance': {'gender': state.get('gender'), 'outfit': state.get('wearing', '')}})
    return {'id': bout.id, 'status': status, 'fighters': fighters, 'winner': winner,
            'starts_ms': round((body['starts']-now)*1000), 'remaining_ms': max(0, round((body['expires']-now)*1000)),
            'event': body.get('event'), 'server_ms': round(now*1000)}


def boxing_action(db, row, action, data, now):
    bout = latest_bout(db, row.user_id)
    if bout is not None:
        body = json.loads(bout.body)
        if bout.status in ('waiting', 'active') and now > body['expires']:
            bout.status = 'finished'
            hp = body['health'];body['winner'] = None if hp[0] == hp[1] or bout.p2 is None else (bout.p1 if hp[0] > hp[1] else bout.p2)
            bout.body = encode(body)
    if action == 'boxing_join':
        arena = next(b for b in LANDMARKS if b['kind'] == 'arena')
        if not near(row, [arena['x']+arena['w']/2, arena['y']+arena['h']+45], 140):
            raise ValueError('Подойдите ко входу в бокс-арену')
        if row.driving: raise ValueError('Сначала выйдите из машины')
        if bout is not None and bout.status in ('waiting', 'active'): return
        waiting = db.query(CityBoxing).filter(CityBoxing.status == 'waiting', CityBoxing.p1 != row.user_id).order_by(CityBoxing.id).all()
        for candidate in waiting:
            body = json.loads(candidate.body)
            if now > body['expires']:
                candidate.status = 'finished';continue
            host = db.get(CityPlayer, candidate.p1)
            if host is None or host.seen < now-10:
                candidate.status = 'finished';continue
            candidate.p2 = row.user_id;candidate.status = 'active'
            body.update(starts=now+3, expires=now+123, stamina_at=now)
            candidate.body = encode(body);candidate.updated = now
            return
        body = {'health': [100, 100], 'stamina': [100, 100], 'stamina_at': now,
                'last': [0, 0], 'guard': [0, 0], 'dodge': [0, 0], 'starts': now,
                'expires': now+90, 'winner': None, 'dismissed': []}
        db.add(CityBoxing(p1=row.user_id, status='waiting', body=encode(body), updated=now))
        return
    if bout is None: raise ValueError('Сначала войдите на бокс-арену')
    body = json.loads(bout.body)
    index = 0 if bout.p1 == row.user_id else 1
    if action == 'boxing_leave':
        if bout.status == 'active': body['winner'] = bout.p2 if index == 0 else bout.p1
        bout.status = 'finished';body.setdefault('dismissed', []).append(row.user_id)
    else:
        if bout.status != 'active': raise ValueError('Дождитесь соперника или начните новый бой')
        if now < body['starts']: raise ValueError('Бой начнётся после отсчёта')
        costs = {'boxing_jab': (12, .45), 'boxing_heavy': (25, .9), 'boxing_guard': (9, .3), 'boxing_dodge': (18, .6)}
        if action not in costs: raise ValueError('Неизвестное действие на ринге')
        cost, delay = costs[action]
        if now-body['last'][index] < delay: raise ValueError('Дайте бойцу восстановиться')
        body['stamina'] = [min(100, v+max(0, now-body['stamina_at'])*9) for v in body['stamina']]
        body['stamina_at'] = now
        if body['stamina'][index] < cost: raise ValueError('Не хватает выносливости')
        body['stamina'][index] -= cost;body['last'][index] = now
        opponent = 1-index;damage = 0
        if action == 'boxing_guard': body['guard'][index] = now+1.0
        elif action == 'boxing_dodge': body['dodge'][index] = now+.65
        else:
            body['guard'][index] = 0
            if body['dodge'][opponent] <= now:
                damage = (8 if action == 'boxing_jab' else 17)
                if body['guard'][opponent] > now: damage = max(1, damage//4)
                body['health'][opponent] = max(0, body['health'][opponent]-damage)
        body['event'] = {'actor': row.user_id, 'action': action, 'damage': damage, 'at_ms': round(now*1000)}
        if body['health'][opponent] == 0:
            bout.status = 'finished';body['winner'] = row.user_id
    bout.body = encode(body);bout.updated = now


class CityParking(Base):
    __tablename__ = 'scm_city_parking'
    owner_id = Column(BigInteger,primary_key=True,autoincrement=False)
    item = Column(String(30),primary_key=True)
    deadline = Column(Float,nullable=False,index=True)


def parking_record(db,uid,item):
    return db.query(CityParking).filter_by(owner_id=uid,item=item).first()


def not_impounded(db,now):
    return ~db.query(CityParking).filter(CityParking.owner_id==CityVehicle.owner_id,CityParking.item==CityVehicle.item,CityParking.deadline<=now).exists()


class CityCarCondition(Base):
    __tablename__ = 'scm_city_car_condition'
    owner_id = Column(BigInteger, primary_key=True, autoincrement=False)
    item = Column(String(30), primary_key=True)
    health = Column(Integer, nullable=False, default=100)


def condition_for(db, owner, item):
    value=db.query(CityCarCondition.health).filter_by(owner_id=owner,item=item).scalar()
    return 100 if value is None else value


def set_condition(db, owner, item, value):
    if db.get_bind().dialect.name=='postgresql':
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    table=CityCarCondition.__table__
    db.execute(insert(table).values(owner_id=owner,item=item,health=value).on_conflict_do_update(index_elements=['owner_id','item'],set_={'health':value}))


def hurt_car(db, owner, item, damage):
    if db.get_bind().dialect.name=='postgresql':
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    table=CityCarCondition.__table__
    db.execute(insert(table).values(owner_id=owner,item=item,health=100).on_conflict_do_nothing(index_elements=['owner_id','item']))
    db.execute(table.update().where(table.c.owner_id==owner,table.c.item==item).values(health=case((table.c.health<damage,0),else_=table.c.health-damage)))


def legal_parking(x,y):
    return any(r['x']+5<=x<=r['x']+r['w']-5 and r['y']+5<=y<=r['y']+r['h']-5 for r in PARKING)


def vehicle_obstacles(db,row,now):
    result=[dict(v) for v in SCENERY_CARS]
    for v,driving,owner_state in db.query(CityVehicle,CityPlayer.driving,CityPlayer.state).join(CityPlayer,CityPlayer.user_id==CityVehicle.owner_id).filter(not_impounded(db,now),CityVehicle.x.between(row.x-900,row.x+900),CityVehicle.y.between(row.y-900,row.y+900)).limit(80).all():
        if driving==v.item or v.item in json.loads(owner_state).get('garaged',[]): continue
        if v.owner_id==row.user_id and v.item==row.driving:continue
        result.append({'owner':v.owner_id,'item':v.item,'x':v.x,'y':v.y,'angle':v.angle})
    for p in db.query(CityPlayer).filter(CityPlayer.scene=='city',CityPlayer.driving!='',CityPlayer.seen>=now-10,CityPlayer.user_id!=row.user_id).limit(60).all():
        result.append({'owner':p.user_id,'item':p.driving,'x':p.x,'y':p.y,'angle':p.angle})
    return result


def overlaps_vehicle(x,y,v,radius):
    dx,dy=x-v['x'],y-v['y'];c,s=math.cos(v['angle']),math.sin(v['angle'])
    return abs(dx*c+dy*s)<30+radius and abs(-dx*s+dy*c)<17+radius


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
        for b in BUILDINGS if b.get('kind')!='park'))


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
    stream=data.get('stream');seq=data.get('seq')
    if stream is not None:
        if not isinstance(stream,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',stream) or type(seq) is not int or not 1<=seq<=2**53:raise ValueError('Некорректная последовательность движения')
        ack=state.get('_motion_ack',{})
        if ack.get('stream')==stream and seq<=ack.get('seq',0):return
    if state.get('interior'): return
    x, y, angle = data.get('x'), data.get('y'), data.get('angle', 0)
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in (x, y, angle)):
        raise ValueError('Некорректные координаты')
    if stream is not None:state['_motion_ack']={'stream':stream,'seq':seq}
    dt = min(12.0, max(0, now-row.moved))
    available=state.setdefault('fuel',{}).get(row.driving,FUEL_CAPACITY) if row.driving else None
    speed = (EMPTY_CAR_SPEED if available<=0 else ITEMS[row.driving]['speed']*(.2+.8*condition_for(db,row.user_id,row.driving)/100)) if row.driving else 175
    active=data.get('driving_seconds')
    if active is not None and (type(active) not in (int,float) or not math.isfinite(active) or not 0<=active<=12):raise ValueError('Некорректное время движения')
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
    trail = data.get('path', [])
    if not isinstance(trail, list) or len(trail) > 512: raise ValueError('Некорректный маршрут')
    points = []
    for point in trail:
        if not isinstance(point, list) or len(point) != 2 or any(type(v) not in (int,float) or not math.isfinite(v) for v in point):
            raise ValueError('Некорректная точка маршрута')
        points.append(tuple(point))
    if not points or points[-1] != (x,y): points.append((x,y))
    allowance=min(12.0,max(0,state.get('_move_credit',.6))+dt)
    obstacles=vehicle_obstacles(db,row,now) if row.scene=='city' else []
    budget=speed*allowance
    fuel_clock=min(12.0,max(0,state.get('_fuel_time_credit',.6))+dt)
    origin=(row.x,row.y);travelled=0;reason=None;hit=None
    if not trail and math.hypot(x-row.x,y-row.y)>budget+.01:
        state['_move_credit']=allowance;row.moved=now;state['motion']={'reason':'speed','partial':False};return
    for target in points:
        length=math.hypot(target[0]-origin[0],target[1]-origin[1]);steps=max(1,math.ceil(length/(4 if row.scene=='city' else .12)))
        start=origin
        for i in range(1,steps+1):
            point=(start[0]+(target[0]-start[0])*i/steps,start[1]+(target[1]-start[1])*i/steps)
            increment=math.hypot(point[0]-origin[0],point[1]-origin[1])
            if travelled+increment>budget+.01:reason='speed';break
            if not free(*point):reason='wall';break
            hit=next((v for v in obstacles if overlaps_vehicle(*point,v,19 if row.driving else 7)),None)
            if hit:reason='vehicle';break
            origin=point;travelled+=increment
        if reason:break
    if row.driving and reason in ('vehicle','wall') and now-state.get('last_collision',0)>.8:
        velocity=min(ITEMS[row.driving]['speed'],math.hypot(x-row.x,y-row.y)/max(.1,dt))
        if velocity>15:
            damage=max(2,min(25,round(velocity/12)))
            damaged={(row.user_id,row.driving)}
            if hit:damaged.add((hit['owner'],hit['item']))
            for owner,item in sorted(damaged):hurt_car(db,owner,item,damage)
            state['last_collision']=now
    row.x,row.y,row.angle=origin[0],origin[1],angle%(2*math.pi)
    if travelled>.01:state.pop('pose',None)
    state['_move_credit']=max(0,allowance-travelled/max(1,speed))
    if reason and now-state.get('_last_motion_report',0)>15:
        log.warning('CITY_MOVE_CORRECTION uid=%s reason=%s accepted=%.1f remaining=%.1f dt=%.3f points=%s',row.user_id,reason,travelled,math.hypot(x-row.x,y-row.y),dt,len(points));state['_last_motion_report']=now
    state['motion']={'reason':reason,'partial':reason is not None}
    if row.driving:
        minimum=travelled/max(1,speed)
        driving_time=0 if travelled<.001 else max(minimum,min(fuel_clock,dt if active is None else active))
        state['_fuel_time_credit']=max(0,fuel_clock-driving_time)
        state['fuel'][row.driving]=max(0,round(available-driving_time*FUEL_PER_SECOND,6))
    row.moved = now


def price_for(db, item):
    stored = db.query(Settings.value).filter_by(key='city_price_'+item).scalar()
    default = SERVICE_PRICES[item] if item in SERVICE_PRICES else ITEMS[item]['price']
    return int(stored) if stored is not None else default


def public_prices(db):
    stored = {key.removeprefix('city_price_'): int(value) for key,value in db.query(Settings.key, Settings.value).filter(Settings.key.like('city_price_%')).all()}
    return {key: stored.get(key, SERVICE_PRICES[key] if key in SERVICE_PRICES else ITEMS[key]['price']) for key in [*ITEMS, *SERVICE_PRICES]}


def spend(db, uid, price, item):
    if _wallet_read(db, uid) < price:
        raise ValueError('Недостаточно ебалов на общем балансе SCM')
    from clicker_api import core_delta
    core_delta(None, uid, -price, giver=uid, reason='city_buy:'+item, bot_db=db)


class Conflict(ValueError): pass


def combat_attack(db, row, state, data, now):
    target = data.get('target')
    if type(target) is not int or target <= 0 or target >= 2**63 or target == row.user_id:
        raise ValueError('Выберите другого игрока')
    victim = db.get(CityPlayer, target)
    if victim is None or victim.seen < now-10: raise ValueError('Игрок уже не рядом')
    if not allowed(db,target): raise ValueError('Игрок недоступен')
    if row.scene != 'city' or victim.scene != 'city': raise ValueError('Бой доступен только на улице')
    if row.driving or victim.driving: raise ValueError('Для боя выйдите из машины')
    if any((view and view['status'] in ('waiting','active')) for view in (bout_view(db,row.user_id,now),bout_view(db,target,now))):
        raise ValueError('Участники ринга недоступны для уличного боя')
    other = json.loads(victim.state)
    if state.get('interior') or other.get('interior'): raise ValueError('Игрок находится в магазине')
    if max(state.get('protected_until',0),other.get('protected_until',0)) > now:
        raise ValueError('После возрождения действует короткая защита')
    mode = state.get('combat_mode','free')
    if mode == 'fists': damage, reach, delay = 8, 58, .45
    elif mode in ('pistol','rifle') and mode in state.get('weapons',[]):
        item=ITEMS[mode];damage,reach,delay=item['damage'],item['range'],item['cooldown']
        if state.get('ammo',{}).get(mode,0) <= 0: raise ValueError('Патроны закончились')
    else: raise ValueError('Сначала выберите кулаки или своё оружие')
    if now-state.get('last_attack',0) < delay: raise ValueError('Слишком рано для следующей атаки')
    length=math.hypot(victim.x-row.x,victim.y-row.y)
    if length > reach: raise ValueError('Цель слишком далеко')
    steps=max(1,math.ceil(length/6))
    if not all(city_free(row.x+(victim.x-row.x)*i/steps,row.y+(victim.y-row.y)*i/steps) for i in range(1,steps+1)):
        raise ValueError('Между вами препятствие')
    if mode in ('pistol','rifle'): state['ammo'][mode]-=1
    hp=max(0,other.get('health',100)-damage);state['last_attack']=now
    seq=state.get('attack_seq',0)+1;state['attack_seq']=seq
    state['combat_event']={'seq':seq,'weapon':mode,'target':target,'damage':damage,'x':row.x,'y':row.y,'tx':victim.x,'ty':victim.y,'until':now+.7,'defeated':hp==0}
    other['last_hit']={'by':row.user_id,'name':row.name,'until':now+.6}
    if hp==0:
        other.update(health=100,life=other.get('life',0)+1,protected_until=now+3,combat_mode='free')
        victim.x,victim.y=SPAWN;victim.scene='city';victim.driving='';victim.moved=now
    else: other['health']=hp
    victim.state=encode(other)


def operate(uid, data=None, now=None):
    now = time.time() if now is None else now
    with SessionLocal() as db:
        if isinstance(data, dict) and (str(data.get('action', '')).startswith('boxing_') or data.get('action') == 'set_price') and db.get_bind().dialect.name == 'postgresql':
            db.execute(text('SELECT pg_advisory_xact_lock(:arena)'), {'arena': -734903})
        target = data.get('target') if isinstance(data,dict) else None
        if isinstance(data,dict) and data.get('action') == 'attack' and type(target) is int and 0 < target < 2**63 and db.get_bind().dialect.name == 'postgresql':
            for participant in sorted({uid,target}):
                db.execute(text('SELECT pg_advisory_xact_lock(:uid)'),{'uid':participant})
        else: lock_user(db, uid)
        require_access(db, uid)
        row = player(db, uid, now)
        state = json.loads(row.state)
        if row.scene=='city' and not city_free(row.x,row.y):
            row.x,row.y=SPAWN;row.moved=now;state.pop('interior',None)
        garage = {v.item: v for v in db.query(CityVehicle).filter_by(owner_id=uid).all()}
        for car in state['cars']:
            if car not in garage:
                garage[car] = CityVehicle(owner_id=uid, item=car, x=SPAWN[0]+45, y=SPAWN[1], angle=0)
                db.add(garage[car])
        for vehicle in garage.values():
            if not city_free(vehicle.x,vehicle.y):vehicle.x,vehicle.y=SPAWN[0]+45,SPAWN[1]
        if data is not None:
            if not isinstance(data, dict): raise ValueError('Некорректный запрос')
            action = data.get('action')
            if not isinstance(action, str): raise ValueError('Некорректное действие')
            if action == 'move' and state.get('interior'):
                row.moved = now
            elif action == 'move':
                bout = bout_view(db, uid, now)
                if not bout or bout['status'] == 'finished': move(db, row, state, data, now)
            else:
                key = data.get('request_key')
                if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', key):
                    raise ValueError('Некорректный ключ операции')
                digest = hashlib.sha256(encode(data).encode()).hexdigest()
                prior = db.query(CityReceipt).filter_by(user_id=uid, request_key=key).first()
                if prior and prior.digest != digest: raise Conflict('Ключ уже использован')
                if not prior:
                    if action in ('enter','exit','drive','job_start','job_finish','say','wave','boxing_join','refuel','attack','repair','sit','shop_enter','release_car') and 'position' in data:
                        if not isinstance(data['position'],dict): raise ValueError('Некорректная позиция')
                        move(db,row,state,data['position'],now)
                    amount, item_id = 0, data.get('item', '')
                    if not isinstance(item_id, str) or len(item_id) > 40: raise ValueError('Некорректный предмет')
                    if action == 'shop_enter':
                        kind=data.get('kind'); doors={'car':[[900,390]],'furniture':[[320,925]],'home':[[320,390],[900,390],[1470,390]]}
                        doors['clothes']=[[b['x']+b['w']/2,b['y']+b['h']+45] for b in LANDMARKS if b['kind']=='clothing']
                        doors['weapon']=[[b['x']+b['w']/2,b['y']+b['h']+45] for b in LANDMARKS if b['kind']=='weapons']
                        if row.scene!='city' or row.driving or kind not in doors or not any(math.hypot(row.x-x,row.y-y)<145 for x,y in doors[kind]): raise ValueError('Подойдите пешком ко входу в магазин')
                        state['interior']=kind; state.pop('speech',None); state.pop('gesture',None)
                    elif action == 'shop_exit':
                        state.pop('interior',None)
                    elif action == 'buy':
                        item = ITEMS.get(item_id)
                        if item is None: raise ValueError('Предмет не найден')
                        item = {**item, 'price': price_for(db, item_id)}
                        if data.get('expected_price', item['price']) != item['price']: raise Conflict('Цена изменилась. Проверьте новую стоимость и подтвердите покупку ещё раз')
                        if item['kind'] == 'home':
                            if item_id in state['homes']: raise ValueError('Квартира уже куплена')
                            state['homes'][item_id] = {'layout': [], 'open': False, 'wall': 0, 'floor': 0}
                        elif item['kind'] == 'car':
                            if item_id in state['cars']: raise ValueError('Машина уже куплена')
                            slots = max([2]+[ITEMS[h]['slots'] for h in state['homes']])
                            if len(state['cars']) >= slots: raise ValueError('Нужна квартира с большим гаражом')
                            state['cars'].append(item_id)
                            color=data.get('color',item['color'])
                            if color not in CAR_COLORS and color != item['color']: raise ValueError('Выберите доступный цвет')
                            state.setdefault('car_colors',{})[item_id]=color
                            px, py = (row.x, row.y) if row.scene == 'city' else SPAWN
                            garage[item_id] = CityVehicle(owner_id=uid, item=item_id, x=px+40 if city_free(px+40, py) else px, y=py, angle=row.angle)
                            db.add(garage[item_id])
                        elif item['kind'] == 'weapon':
                            if item_id in state.get('weapons',[]): raise ValueError('Оружие уже куплено')
                            state.setdefault('weapons',[]).append(item_id)
                            state.setdefault('ammo',{})[item_id]=item['rounds']
                        elif item['kind'] == 'ammo':
                            weapon=item['weapon']
                            if weapon not in state.get('weapons',[]): raise ValueError('Сначала купите это оружие')
                            previous=state.setdefault('ammo',{}).get(weapon,0)
                            if previous+item['rounds'] > 9999: raise ValueError('Боезапас полон')
                            state['ammo'][weapon]=previous+item['rounds']
                        elif item['kind'] == 'clothes':
                            if not state.get('gender'): raise ValueError('Сначала создайте персонажа')
                            if item['gender'] != state['gender']: raise ValueError('Этот наряд для другого персонажа')
                            if item_id in state.get('clothes', []): raise ValueError('Одежда уже куплена')
                            state.setdefault('clothes', []).append(item_id)
                        else:
                            if len(state['furniture']) >= 300: raise ValueError('Склад заполнен: 300 предметов')
                            state['furniture'].append({'id': state['next_item'], 'item': item_id})
                            state['next_item'] += 1
                        amount = -item['price']
                        spend(db, uid, item['price'], item_id)
                    elif action == 'sit':
                        if row.driving:raise ValueError('Сначала выйдите из машины')
                        bench=next((v for v in BENCHES if v['id']==data.get('bench')),None)
                        if bench is None or not near(row,[bench['x'],bench['y']],65):raise ValueError('Подойдите к лавочке')
                        row.x,row.y=bench['x'],bench['y']+9;state['pose']='sit'
                    elif action == 'release_car':
                        if row.driving:raise ValueError('Сначала выйдите из машины')
                        held=parking_record(db,uid,item_id)
                        if held is None or held.deadline>now:raise ValueError('Этой машины нет на штрафстоянке')
                        depot=next(b for b in LANDMARKS if b['kind']=='impound');point=[depot['x']+depot['w']/2,depot['y']+depot['h']+45]
                        if not near(row,point,145):raise ValueError('Подойдите к штрафстоянке')
                        if data.get('expected_price')!=1500:raise Conflict('Получение машины стоит 1500 Е. Подтвердите оплату')
                        if item_id not in state['cars']:raise PermissionError('Машина не принадлежит вам')
                        spend(db,uid,1500,'impound_release');amount=-1500;db.delete(held)
                        row.x,row.y=point;row.driving=item_id;row.moved=now
                        vehicle=garage[item_id];vehicle.x,vehicle.y,vehicle.angle=row.x,row.y,row.angle
                        if item_id in state.get('garaged',[]):state['garaged'].remove(item_id)
                    elif action == 'store_car':
                        if item_id not in state['cars']:raise PermissionError('Машина вам не принадлежит')
                        held=parking_record(db,uid,item_id)
                        if held and held.deadline<=now:raise ValueError('Заберите машину со штрафстоянки за 1500 Е')
                        if held:db.delete(held)
                        state.setdefault('garaged',[])
                        if item_id not in state['garaged']:state['garaged'].append(item_id)
                        if row.driving==item_id:row.driving=''
                        state.pop('interior',None)
                    elif action == 'repair':
                        if not row.driving:raise ValueError('Подъедьте на своей машине')
                        workshop=next(v for v in LANDMARKS if v['kind']=='repair')
                        if not near(row,[workshop['x']+workshop['w']/2,workshop['y']+workshop['h']+45],180):raise ValueError('Подъедьте к ремонтной мастерской')
                        missing=100-condition_for(db,uid,row.driving);unit=price_for(db,'repair');cost=missing*unit
                        if not missing:raise ValueError('Ремонт не требуется')
                        if data.get('expected_amount',cost)!=cost:raise Conflict('Стоимость ремонта изменилась')
                        spend(db,uid,cost,'repair');amount=-cost;set_condition(db,uid,row.driving,100)
                    elif action == 'combat_mode':
                        if item_id not in ('free','fists') and item_id not in state.get('weapons',[]):
                            raise PermissionError('Это оружие не куплено')
                        state['combat_mode']=item_id
                    elif action == 'attack':
                        combat_attack(db,row,state,data,now)
                    elif action == 'paint':
                        if item_id not in state['cars']: raise PermissionError('Машина вам не принадлежит')
                        color=data.get('color')
                        if color not in CAR_COLORS: raise ValueError('Выберите доступный цвет')
                        cost=price_for(db,'paint')
                        if data.get('expected_price',cost) != cost: raise Conflict('Цена перекраски изменилась')
                        if state.get('car_colors',{}).get(item_id,ITEMS[item_id]['color']) != color:
                            spend(db,uid,cost,'paint');amount=-cost
                            state.setdefault('car_colors',{})[item_id]=color
                    elif action == 'set_price':
                        if not is_super(uid): raise PermissionError('Только для суперадминистраторов')
                        if item_id not in ITEMS and item_id not in SERVICE_PRICES: raise ValueError('Неизвестная цена')
                        value = data.get('price')
                        if type(value) is not int or not (1 if item_id == 'fuel' else 0) <= value <= 1000000000:
                            raise ValueError('Введите целую цену от 0 до 1 000 000 000 Е (топливо — от 1 Е)')
                        setting = db.query(Settings).filter_by(key='city_price_'+item_id).first()
                        if setting is None: db.add(Settings(key='city_price_'+item_id,value=str(value)))
                        else: setting.value = str(value)
                    elif action == 'refuel':
                        if row.scene != 'city' or not row.driving: raise ValueError('Сначала сядьте в свою машину')
                        station = next(b for b in LANDMARKS if b['kind'] == 'fuel')
                        if not near(row,[station['x']+station['w']/2,station['y']+station['h']+45],180):
                            raise ValueError('Подъедьте к заправочным колонкам')
                        current = state.setdefault('fuel', {}).get(row.driving,100.0)
                        if current >= 99.999: raise ValueError('Бак уже полный')
                        unit = price_for(db, 'fuel')
                        if data.get('expected_price', unit) != unit: raise Conflict('Цена топлива изменилась. Подтвердите новую стоимость')
                        litres=data.get('liters',FUEL_CAPACITY-current)
                        if type(litres) not in (int,float) or not math.isfinite(litres) or litres<=0 or litres>FUEL_CAPACITY-current+.000001:raise ValueError('Выберите количество литров в пределах свободного места в баке')
                        amount = -math.ceil(litres*unit-1e-7)
                        if data.get('expected_amount',-amount) != -amount: raise Conflict('Стоимость заправки изменилась. Проверьте сумму и подтвердите снова')
                        spend(db,uid,-amount,'fuel');state['fuel'][row.driving] = min(FUEL_CAPACITY,round(current+litres,6))
                    elif action.startswith('boxing_'):
                        boxing_action(db, row, action, data, now)
                    elif action == 'avatar':
                        gender = data.get('gender')
                        if gender not in ('male', 'female'): raise ValueError('Выберите мужского или женского персонажа')
                        if state.get('gender') and state['gender'] != gender: raise ValueError('Персонаж уже создан')
                        state['gender'] = gender
                    elif action == 'equip':
                        if item_id not in state.get('clothes', []): raise PermissionError('Сначала купите эту одежду')
                        if ITEMS[item_id].get('gender') != state.get('gender'): raise ValueError('Наряд не подходит персонажу')
                        state['wearing'] = item_id
                    elif action == 'drive':
                        state.pop('interior',None)
                        if row.scene != 'city': raise ValueError('Сначала выйдите на улицу')
                        if item_id and item_id not in state['cars']: raise PermissionError('Машина вам не принадлежит')
                        held=parking_record(db,uid,item_id) if item_id else None
                        if held and held.deadline<=now:raise ValueError('Машина на штрафстоянке. Получение — 1500 Е')
                        if row.driving and item_id!=row.driving and not legal_parking(row.x,row.y):
                            if not data.get('confirm_fine'):raise Conflict('Неправильная парковка: штраф 1000 Е. Припаркуйтесь или уберите машину в гараж')
                            spend(db,uid,1000,'parking_fine');amount=-1000
                            parked_record=parking_record(db,uid,row.driving)
                            if parked_record:parked_record.deadline=now+600
                            else:db.add(CityParking(owner_id=uid,item=row.driving,deadline=now+600))
                        if row.driving and row.driving!=item_id and legal_parking(row.x,row.y):
                            if row.driving not in state.setdefault('garaged',[]):state['garaged'].append(row.driving)
                            record=parking_record(db,uid,row.driving)
                            if record:db.delete(record)
                        if row.driving:
                            parked = garage[row.driving]
                            parked.x, parked.y, parked.angle = row.x, row.y, row.angle
                        if item_id:
                            if held:db.delete(held)
                            if item_id in state.get('garaged',[]):state['garaged'].remove(item_id)
                            vehicle = garage[item_id]
                            if data.get('nearby'):
                                if math.hypot(row.x-vehicle.x, row.y-vehicle.y) > 90:
                                    raise ValueError('Подойдите к своей машине')
                                row.x, row.y, row.angle = vehicle.x, vehicle.y, vehicle.angle
                            else:
                                vehicle.x, vehicle.y, vehicle.angle = row.x, row.y, row.angle
                        else:
                            for dx, dy in [(40, 0), (-40, 0), (0, 40), (0, -40)]:
                                if city_free(row.x+dx, row.y+dy):
                                    row.x, row.y = row.x+dx, row.y+dy
                                    break
                        row.driving = item_id
                        row.moved = now
                    elif action == 'enter':
                        state.pop('interior',None)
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
                                cost = price_for(db, 'decoration')
                                if data.get('expected_price',cost) != cost: raise Conflict('Цена отделки изменилась')
                                spend(db, uid, cost, 'decoration'); amount = -cost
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
                    elif action in ('say', 'wave'):
                        # Local speech is visible to nearby players, never sent to Telegram.
                        target = data.get('target')
                        addressed = None
                        if target is not None:
                            if type(target) is not int or target <= 0 or target == uid:
                                raise ValueError('Выберите другого игрока')
                            addressed = db.get(CityPlayer, target)
                            reach = 180 if row.scene == 'city' else 5
                            if (addressed is None or addressed.scene != row.scene or addressed.seen < now-10
                                    or math.hypot(addressed.x-row.x, addressed.y-row.y) > reach):
                                raise ValueError('Подойдите ближе к игроку')
                        if now-state.get('last_social', 0) < 2:
                            raise ValueError('Подождите 2 секунды перед следующим сообщением')
                        if action == 'say':
                            phrase = data.get('text')
                            if not isinstance(phrase, str): raise ValueError('Введите сообщение')
                            phrase = ' '.join(phrase.split())
                            if not phrase or len(phrase) > 140 or any(unicodedata.category(c) in ('Cc', 'Cf') for c in phrase):
                                raise ValueError('Сообщение: от 1 до 140 символов, без скрытых команд')
                        else:
                            phrase = 'Привет!' if addressed is None else 'Привет, '+addressed.name+'!'
                            state['gesture'] = {'kind': 'wave', 'until': now+4}
                        state['speech'] = {'text': phrase, 'to': addressed.name if addressed else '',
                                           'until': now+9}
                        state['last_social'] = now
                    elif action == 'job_cancel': state['job'] = None
                    else: raise ValueError('Неизвестное действие')
                    state['version'] += 1
                    db.add(CityReceipt(user_id=uid, request_key=key, digest=digest, action=action,
                                       item=item_id, amount=amount, created=now))
        row.seen = now
        row.state = encode(state)
        db.flush()
        result = motion_snapshot(db,row,state,now) if data and data.get('action')=='move' and data.get('sync_only') is True else snapshot(db, row, state, now)
        db.commit()
        return result


def motion_snapshot(db,row,state,now):
    # Movement does not need prices, wallet totals, all homes or nearby inventory.
    return {'motion_only':True,'build':VERSION,'server_time':now,
            'self':{'uid':row.user_id,'name':row.name,'x':row.x,'y':row.y,'angle':row.angle,'scene':row.scene,'driving':row.driving,
                    'health':state.get('health',100),'life':state.get('life',0),'pose':state.get('pose'),
                    'condition':condition_for(db,row.user_id,row.driving) if row.driving else None},
            'fuel':state.get('fuel',{}).get(row.driving,100) if row.driving else None,
            'motion':state.get('motion',{}),'ack':state.get('_motion_ack',{})}


def snapshot(db, row, state, now):
    peers = db.query(CityPlayer).filter(CityPlayer.seen >= now-10, CityPlayer.scene == row.scene,
                                        CityPlayer.user_id != row.user_id).limit(30).all()
    # One bulk read for all visible vehicle conditions, rather than one query per car.
    condition_keys={(0,v['item']) for v in SCENERY_CARS}|{(p.user_id,p.driving) for p in [row,*peers] if p.driving}
    parked_rows=[]
    if row.scene=='city':
        parked_rows=db.query(CityVehicle,CityPlayer.driving,CityPlayer.state).join(CityPlayer,CityPlayer.user_id==CityVehicle.owner_id).filter(not_impounded(db,now),CityVehicle.x.between(row.x-650,row.x+650),CityVehicle.y.between(row.y-650,row.y+650)).limit(60).all()
        condition_keys.update((v.owner_id,v.item) for v,_,_ in parked_rows)
    conditions={(owner,item):health for owner,item,health in db.query(CityCarCondition.owner_id,CityCarCondition.item,CityCarCondition.health).filter(tuple_(CityCarCondition.owner_id,CityCarCondition.item).in_(list(condition_keys))).all()}
    def person(p):
        result = {'uid': p.user_id, 'name': p.name, 'x': p.x, 'y': p.y, 'angle': p.angle, 'driving': p.driving}
        outfit_state = state if p.user_id == row.user_id else json.loads(p.state)
        result['pose']=outfit_state.get('pose');result['condition']=conditions.get((p.user_id,p.driving),100) if p.driving else None
        result.update(health=outfit_state.get('health',100),life=outfit_state.get('life',0),combat_mode=outfit_state.get('combat_mode','free'),color=outfit_state.get('car_colors',{}).get(p.driving,ITEMS.get(p.driving,{}).get('color')))
        event=outfit_state.get('combat_event',{})
        if event.get('until',0)>now:
            result['combat_event']={**event,'remaining_ms':round((event['until']-now)*1000)}
        result['appearance'] = {'gender': outfit_state.get('gender'), 'outfit': outfit_state.get('wearing', '')}
        nearby = math.hypot(p.x-row.x, p.y-row.y) <= (300 if row.scene == 'city' else 8)
        if nearby:
            social = state if p.user_id == row.user_id else json.loads(p.state)
            speech = social.get('speech', {})
            if speech.get('until', 0) > now:
                result['speech'] = {'text': speech['text'], 'to': speech.get('to', ''),
                                    'remaining_ms': round((speech['until']-now)*1000)}
            gesture = social.get('gesture', {})
            if gesture.get('until', 0) > now:
                result['gesture'] = {'kind': gesture['kind'], 'remaining_ms': round((gesture['until']-now)*1000)}
        return result
    home_view = None
    if row.scene != 'city':
        owner, home, room, host = scene_home(db, row.scene)
        home_view = {'owner': owner, 'item': home, **room, 'furniture': host['furniture']}
    vehicles = []
    if row.scene == 'city':
        parked = parked_rows
        vehicles = [{'owner': v.owner_id, 'item': v.item, 'x': v.x, 'y': v.y, 'angle': v.angle, 'color':json.loads(owner_state).get('car_colors',{}).get(v.item,ITEMS[v.item]['color'])}
                    for v, driving, owner_state in parked if driving != v.item and v.item not in json.loads(owner_state).get('garaged',[])]
        for v in vehicles:v['condition']=conditions.get((v['owner'],v['item']),100)
    own_parking=db.query(CityParking).filter_by(owner_id=row.user_id).all()
    prices = public_prices(db)
    return {'impounded':[p.item for p in own_parking if p.deadline<=now], 'parking_deadlines':{p.item:p.deadline for p in own_parking if p.deadline>now}, 'server_time':now, 'superadmin': is_super(row.user_id), 'prices': prices, 'fuel': state.get('fuel',{}).get(row.driving,100.0) if row.driving else None, 'boxing': bout_view(db, row.user_id, now), 'scenery_condition':{v['item']:conditions.get((0,v['item']),100) for v in SCENERY_CARS}, 'vehicles': vehicles, 'build': VERSION, 'self': {**person(row), 'scene': row.scene}, 'state': state,
            'balance': _wallet_read(db, row.user_id), 'level': 1+state['xp']//100,
            'peers': [person(p) for p in peers if not state.get('interior') and not json.loads(p.state).get('interior')], 'home': home_view}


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
        prices = public_prices(db)
    return j({'fuel':{'capacity':FUEL_CAPACITY,'per_second':FUEL_PER_SECOND,'empty_speed':EMPTY_CAR_SPEED}, 'items': [{**i,'price':prices[i['id']]} for i in CATALOG], 'prices': prices, 'map': {'w': WIDTH, 'h': HEIGHT, 'buildings': BUILDINGS,
               'depot': DEPOT, 'landmarks': LANDMARKS, 'parking':PARKING, 'scenery_cars':SCENERY_CARS, 'benches':BENCHES}, 'walls': WALLS, 'floors': FLOORS, 'car_colors':CAR_COLORS})


async def directory_api(req):
    from clicker_api import j
    uid = principal(req)
    try: return j({'homes': directory(uid)})
    except PermissionError as exc: return j({'error': str(exc)}, 403)


def install_routes(app):
    from clicker_api import _offload
    init_city()
    from city_radio import radio_api
    app.router.add_get('/api/city/radio',_offload(radio_api))
    for method, path, fn in [('get', 'state', state_api), ('post', 'action', action_api),
                             ('get', 'catalog', catalog_api), ('get', 'directory', directory_api)]:
        getattr(app.router, 'add_'+method)('/api/city/'+path, _offload(fn))
    async def page(req):
        return web.FileResponse(Path(__file__).with_name('city.html'), headers={'Cache-Control': 'no-store'})
    async def script(req):
        return web.FileResponse(Path(__file__).with_name('city.js'), headers={'Cache-Control': 'no-cache'})
    app.router.add_get('/city', page)
    app.router.add_get('/city.js', script)
