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
from models import engine, SessionLocal, Settings, NicknameRegistry, BotUserBlock
from sanction_guard import sanctioned
from party_android_recovery_barrier import BARRIERS, guard_writes, WriteBarrierError
from roulette import is_admin, is_super, _wallet_read

log=logging.getLogger('scm.city')
Base = declarative_base()
FLAG = 'scm_city_public_enabled'
VERSION = 'city-alpha-59'
import city_workshop as workshop
import sys
WIDTH, HEIGHT = 3000, 2700
WALK_SPEED = 58.0
FUEL_CAPACITY = 100.0
FUEL_PER_SECOND = 100.0 / (20 * 60)
EMPTY_CAR_SPEED = 24.0
SPAWN = [1790, 1145]
BUILDINGS = [
    {'x': 100, 'y': 100, 'w': 440, 'h': 260, 'name': 'SCM ESTATE • НЕДВИЖИМОСТЬ', 'kind':'realty', 'door':[500,390], 'architecture':'terrace', 'color': '#4a3852'},
    {'x': 680, 'y': 100, 'w': 440, 'h': 260, 'name': 'SCM MOTORS', 'architecture':'showroom', 'color': '#254654'},
    {'x': 1260, 'y': 100, 'w': 430, 'h': 260, 'name': 'ПЕНТХАУСЫ • SKYLINE', 'kind':'housing', 'home':'penthouse', 'architecture':'glass', 'color': '#51405c'},
    {'x': 100, 'y': 570, 'w': 440, 'h': 300, 'name': 'МЕБЕЛЬ • HOME', 'architecture':'villa', 'color': '#494052'},
    {'x': 680, 'y': 570, 'w': 440, 'h': 300, 'name': 'КИНО • STARLIGHT', 'kind':'cinema', 'architecture':'cinema', 'color': '#4b3150'},
    {'x': 1260, 'y': 570, 'w': 430, 'h': 300, 'name': 'СЕРВИС • SCM MOTORS', 'kind':'repair', 'architecture':'warehouse', 'color': '#344254'},
    {'x': 100, 'y': 1100, 'w': 440, 'h': 210, 'name': 'ПОЧТА • РАБОТА', 'architecture':'heritage', 'color': '#3f4358'},
    {'x': 1260, 'y': 1100, 'w': 1030, 'h': 840, 'name': 'ПАРК', 'color': '#294a45', 'kind':'park'},
]
# Preserve the original district and all existing home entrances.
LANDMARKS = [
    {'x':100,'y':1390,'w':440,'h':160,'name':'ЛОФТЫ • ЛИПОВЫЙ ДВОР','color':'#8f8b7e','architecture':'terrace','kind':'housing','home':'loft'},
    {'x':680,'y':1410,'w':440,'h':120,'name':'БОЛЬНИЦА • SCM','color':'#9aa89f','kind':'hospital','door':[900,1570]},
    {'x':1260,'y':2040,'w':1030,'h':300,'name':'SCM • ДЕПУТАТСКИЙ ЦЕНТР','color':'#a79d83','kind':'council'},
    {'x':100,'y':2040,'w':1020,'h':300,'name':'SCM CASINO','color':'#675369','kind':'casino'},
    {'x':680,'y':1685,'w':440,'h':220,'name':'ШТРАФСТОЯНКА • SCM','color':'#6b6250','kind':'impound'},
    {'x':1840,'y':2390,'w':430,'h':100,'name':'АПТЕКА • SCM HEALTH','color':'#798c79','kind':'pharmacy'},
    {'x':2420,'y':2040,'w':400,'h':260,'name':'ПРОДУКТЫ • SCM MARKET','color':'#8c7965','kind':'grocery'},
    BUILDINGS[5], BUILDINGS[4], BUILDINGS[0], BUILDINGS[2],
    {'x':2420,'y':620,'w':400,'h':270,'name':'ОРУЖИЕ • SCM ARMS','color':'#495452','kind':'weapons'},
    {'x':1840,'y':100,'w':430,'h':260,'name':'SCM БАНК','color':'#4a4969','kind':'bank'},
    {'x':2420,'y':100,'w':400,'h':260,'name':'SCM Е-БАНК','color':'#334e62','kind':'bank'},
    {'x':2420,'y':1140,'w':400,'h':270,'name':'АЗС • NEON FUEL','color':'#355c62','kind':'fuel'},
    {'x':1840,'y':620,'w':430,'h':270,'name':'ОДЕЖДА • SCM STYLE','color':'#604463','kind':'clothing'},
    {'x':2420,'y':1660,'w':400,'h':270,'name':'БОКС • SCM ARENA','color':'#655240','kind':'arena'},
    {'x':1400,'y':1270,'w':270,'h':210,'name':'КОЛЕСО ОБОЗРЕНИЯ','color':'#3b5754','kind':'fair'},
    {'x':2020,'y':1200,'w':220,'h':160,'name':'СПОРТ В ПАРКЕ','color':'#385c47','kind':'stadium'},
    {'x':1925,'y':1600,'w':285,'h':230,'name':'ПАРКОВЫЙ ПРУД','color':'#315e69','kind':'waterfront'},
    {'x':100,'y':1660,'w':440,'h':270,'name':'ЦЕРКОВЬ • СВЯТОЙ НИКОЛАЙ','architecture':'church','color':'#b5a583','kind':'church'},
]
BUILDINGS.extend(b for b in LANDMARKS if b not in BUILDINGS)

POND=next(b for b in LANDMARKS if b['kind']=='waterfront')
POND['bridge']={'x':POND['x']-16,'y':POND['y']+POND['h']/2-24,'w':POND['w']+32,'h':48}

# Forecourt geometry is shared by collision checks and the renderer.
FUEL_PUMPS=[{'id':i+1,'x':2490+i*130,'y':1318,'service':[2490+i*130,1370]} for i in range(3)]
FUEL_STATION=next(b for b in LANDMARKS if b['kind']=='fuel')
FUEL_STATION.update(door=[2620,1380],pumps=FUEL_PUMPS,solids=[{'x':2440,'y':1156,'w':250,'h':54},*[{'x':p['x']-10,'y':1298,'w':20,'h':40} for p in FUEL_PUMPS]])

IMPOUND=next(b for b in LANDMARKS if b['kind']=='impound')
IMPOUND.update(door=[900,1945],solids=[{'x':680,'y':1685,'w':6,'h':220},{'x':1114,'y':1685,'w':6,'h':220},{'x':680,'y':1685,'w':440,'h':6},{'x':680,'y':1899,'w':150,'h':6},{'x':970,'y':1899,'w':150,'h':6},{'x':695,'y':1850,'w':70,'h':45}])


CATALOG = [
    {'id': 'studio', 'kind': 'home', 'name': 'Студия на Липовой', 'price': 8000, 'w': 12, 'h': 9, 'slots': 2, 'door': [320, 390]},
    {'id': 'loft', 'kind': 'home', 'name': 'Лофт в центре', 'price': 25000, 'w': 16, 'h': 11, 'slots': 4, 'door': [320, 1585]},
    {'id': 'penthouse', 'kind': 'home', 'name': 'Пентхаус Skyline', 'price': 75000, 'w': 20, 'h': 14, 'slots': 8, 'door': [1470, 390]},
    {'id': 'compact', 'kind': 'car', 'name': 'City Compact', 'price': 3000, 'speed': 230, 'color': '#dfb94d'},
    {'id': 'sedan', 'kind': 'car', 'name': 'SCM Sedan', 'price': 9000, 'speed': 280, 'color': '#55b5c4'},
    {'id': 'sport', 'kind': 'car', 'name': 'Neon GT', 'price': 30000, 'speed': 340, 'color': '#c16cef'},
    {'id': 'sofa', 'kind': 'furniture', 'name': 'Диван', 'price': 450, 'w': 3, 'h': 1, 'color': '#bc597a', 'use': 'Отдыхаете на диване'},
    {'id': 'bed', 'kind': 'furniture', 'name': 'Кровать', 'price': 650, 'w': 2, 'h': 3, 'color': '#7d88bc', 'use': 'Отдыхаете на кровати'},
    {'id': 'table', 'kind': 'furniture', 'name': 'Стол', 'price': 250, 'w': 2, 'h': 2, 'color': '#bb8659'},
    {'id':'stool','kind':'furniture','name':'Табурет','price':120,'w':1,'h':1,'color':'#b48d62','use':'Сидите на табурете'},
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
CATALOG.extend([
    {'id':'mens_tshirt','kind':'clothes','name':'Мужская футболка','price':200,'gender':'male','color':'#e4e2d7','bottom':'#34485f','style':'pants','garment':'tshirt'},
    {'id':'womens_tshirt','kind':'clothes','name':'Женская футболка','price':200,'gender':'female','color':'#e4e2d7','bottom':'#34485f','style':'pants','garment':'tshirt'},
    {'id':'mens_shirt','kind':'clothes','name':'Мужская рубашка','price':350,'gender':'male','color':'#e4e2d7','bottom':'#34485f','style':'pants','garment':'shirt'},
    {'id':'womens_shirt','kind':'clothes','name':'Женская рубашка','price':350,'gender':'female','color':'#e4e2d7','bottom':'#34485f','style':'pants','garment':'shirt'},
    {'id':'mens_tank','kind':'clothes','name':'Мужская майка','price':180,'gender':'male','color':'#e4e2d7','bottom':'#34485f','style':'shorts','garment':'tank'},
    {'id':'womens_tank','kind':'clothes','name':'Женская майка','price':180,'gender':'female','color':'#e4e2d7','bottom':'#34485f','style':'shorts','garment':'tank'},
    {'id':'mens_trousers','kind':'clothes','name':'Мужские брюки','price':300,'gender':'male','color':'#b7af98','bottom':'#34485f','style':'pants','garment':'trousers'},
    {'id':'womens_trousers','kind':'clothes','name':'Женские брюки','price':300,'gender':'female','color':'#b7af98','bottom':'#34485f','style':'pants','garment':'trousers'},
])
CLOTH_COLORS=[('red','Красный','#c94843'),('blue','Синий','#497eaf'),('green','Зелёный','#4b916e'),('black','Чёрный','#30363c'),('white','Белый','#e4e2d7'),('purple','Фиолетовый','#9667ac'),('beige','Бежевый','#bba17b')]
for base_outfit in list(CATALOG):
    if base_outfit['kind']!='clothes':continue
    if base_outfit['id']=='mens_green_shorts':
        base_outfit.update(variant_of='mens_red_shorts',color_name='Зелёный',garment='shorts');continue
    garment=base_outfit.get('garment') or ('dress' if 'dress' in base_outfit['id'] else 'skirt' if base_outfit['style']=='skirt' else 'shorts' if base_outfit['style']=='shorts' else 'suit')
    base_outfit['garment']=garment
    base_outfit['color_name']=next((name for _,name,color in CLOTH_COLORS if color==base_outfit['color']),'Исходный')
    for hue,color_name,color in CLOTH_COLORS:
        if base_outfit['color']==color or (base_outfit['id']=='mens_red_shorts' and hue=='green'):continue
        name=base_outfit['name'].replace('Красная ','').replace('Красный ','').replace('Зелёная ','')
        variant={**base_outfit,'id':base_outfit['id']+'_'+hue,'variant_of':base_outfit['id'],'name':name+' · '+color_name,'color_name':color_name}
        if garment=='trousers':variant['bottom']=color
        else:variant['color']=color
        CATALOG.append(variant)
CATALOG.extend([
    {'id':'medicine_50','kind':'medicine','name':'Лекарство · 50 здоровья','price':100,'heal':50,'color':'#75ab8e'},
    {'id':'medicine_100','kind':'medicine','name':'Лекарство · 100 здоровья','price':180,'heal':100,'color':'#69a6b7'},
    {'id':'chocolate_10','kind':'food','name':'Шоколад · 10 здоровья','price':20,'heal':10,'color':'#9c6f54'},
    {'id':'chocolate_20','kind':'food','name':'Шоколад · 20 здоровья','price':35,'heal':20,'color':'#b59357'},
    {'id':'chocolate_30','kind':'food','name':'Шоколад · 30 здоровья','price':50,'heal':30,'color':'#9b6d85'},
])
ITEMS = {item['id']: item for item in CATALOG}
CAR_COLORS = ['#242c30','#e0dfd2','#aa4545','#497f9c','#53745c','#9b9e9c']
SERVICE_PRICES = {'fuel':10, 'decoration':100, 'paint':200, 'repair':10,'coffee':80}
PARKING = [{'x':x,'y':y,'w':55,'h':90,'venue':'central'} for y in [1160,1300] for x in [730,805,880,955,1030]] + [{'x':x,'y':1550,'w':88,'h':64,'venue':'hospital'} for x in [700,1010]]

PARKING.extend({'x':x,'y':2418,'w':80,'h':64,'venue':venue} for venue,slots in [('casino',[310,430,750,870,990]),('council',[1310,1430,1550,1670])] for x in slots)
PARKING.extend({'x':x,'y':1838,'w':80,'h':42,'venue':'impound'} for x in [800,1000])
PARKING.extend({'x':x,'y':894,'w':72,'h':38,'venue':venue} for venue,slots in [('furniture',[150,400]),('cinema',[730,1000])] for x in slots)

def road_map():
    """Clip street corridors around plots; render and minimap share this geometry."""
    roads=[]
    axes=[('h',465,65),('h',985,48),('h',1505,48),('h',1990,42),('h',2545,42)] + [('v',x,50) for x in [610,1190,1770,2350,2930]]
    for axis,center,half in axes:
        spans=[(0,WIDTH if axis=='h' else HEIGHT)]
        for b in BUILDINGS:
            cross,extent=(b['y'],b['h']) if axis=='h' else (b['x'],b['w'])
            if center+half+6<cross or center-half-6>cross+extent:continue
            start,end=(b['x']-18,b['x']+b['w']+18) if axis=='h' else (b['y']-18,b['y']+b['h']+18)
            next_spans=[]
            for a,z in spans:
                if end<=a or start>=z:next_spans.append((a,z));continue
                if start>a:next_spans.append((a,start))
                if end<z:next_spans.append((end,z))
            spans=next_spans
        for a,z in spans:
            if z-a<125:continue
            roads.append({'x1':a if axis=='h' else center,'y1':center if axis=='h' else a,'x2':z if axis=='h' else center,'y2':center if axis=='h' else z,'half':half,'kind':'street'})
    roads.append({'x1':680,'y1':1636,'x2':1190,'y2':1636,'half':20,'kind':'driveway'})
    for a,z in [(300,1100),(1310,1790)]:roads.append({'x1':a,'y1':2500,'x2':z,'y2':2500,'half':18,'kind':'driveway'})
    for x in [2490,2620,2750]:roads.append({'x1':x,'y1':1390,'x2':x,'y2':1505,'half':44,'kind':'driveway'})
    for x in [1370,1570]:roads.append({'x1':x,'y1':870,'x2':x,'y2':985,'half':45,'kind':'driveway'})
    return roads


ROADS=road_map()

# Bay outlines, access aisles and legal parking all share these coordinates.
PARKING_AREAS=[]
def rebuild_parking_layout():
    global PARKING_AREAS
    PARKING_AREAS=[];ROADS[:]=road_map()
    for index,bay in enumerate([b for b in PARKING if not b.get('venue')]):
        bay.update(x=2836,y=2110+index*80,w=40,h=70,venue='police')
    for venue,title in [('central','ЦЕНТРАЛЬНЫЙ ПАРКИНГ'),('hospital','БОЛЬНИЦА'),('casino','SCM CASINO'),('council','ДЕПУТАТСКИЙ ЦЕНТР'),('furniture','МЕБЕЛЬ'),('cinema','КИНОТЕАТР'),('impound','ШТРАФСТОЯНКА'),('police','ПОЛИЦИЯ')]:
        bays=[b for b in PARKING if b.get('venue')==venue]
        x=min(b['x'] for b in bays);y=min(b['y'] for b in bays)
        area={'id':venue,'title':title,'x':x-8,'y':y-6,'w':max(b['x']+b['w'] for b in bays)-x+16,'h':max(b['y']+b['h'] for b in bays)-y+12,'bays':[],'access':[]}
        for number,bay in enumerate(bays,1):
            bay.update(id=f'{venue}-{number}',number=number,angle=math.pi/2 if venue in ('central','police') else 0,open_side='south' if venue=='central' and bay['y']==1160 else 'north' if venue=='central' else 'east' if venue=='police' else 'south')
            area['bays'].append(bay['id'])
        def lane(a,b,half=22):
            if a==b:return
            road={'x1':a[0],'y1':a[1],'x2':b[0],'y2':b[1],'half':half,'kind':'driveway','parking':venue}
            area['access'].append(road);ROADS.append(road)
        if venue=='central':
            lane([710,1275],[1190,1275],25)
        elif venue=='impound':
            lane([840,1859],[1040,1859],22);lane([900,1859],[900,1990],25)
        elif venue=='police':
            for bay in bays:lane([bay['x']+bay['w']/2,bay['y']+bay['h']/2],[2930,bay['y']+bay['h']/2],18)
        else:
            axis=1636 if venue=='hospital' else 2500 if venue in ('casino','council') else 985
            for bay in bays:
                cx=bay['x']+bay['w']/2;lane([cx,bay['y']+bay['h']/2],[cx,axis],18)
        PARKING_AREAS.append(area)

def entrance_paths():
    points=[b.get('door',[b['x']+b['w']/2,b['y']+b['h']+30]) for b in BUILDINGS if b.get('kind') not in ('park','waterfront','fair','stadium','fuel','impound')]
    points.extend(i['door'] for i in CATALOG if i['kind']=='home')
    paths=[]
    for x,y in points:
        candidates=[]
        for r in ROADS:
            if r['x1']==r['x2'] and min(r['y1'],r['y2'])<=y<=max(r['y1'],r['y2']):
                target=[r['x1']+math.copysign(r['half']+4,x-r['x1']),y]
            elif r['y1']==r['y2'] and min(r['x1'],r['x2'])<=x<=max(r['x1'],r['x2']):
                target=[x,r['y1']+math.copysign(r['half']+4,y-r['y1'])]
            else:continue
            distance=math.hypot(target[0]-x,target[1]-y)
            if 5<distance<100 and all(city_free(x+(target[0]-x)*t/10,y+(target[1]-y)*t/10) for t in range(11)):
                candidates.append((distance,target))
        if candidates:
            target=min(candidates,key=lambda v:v[0])[1]
            if not any(p['from']==[x,y] for p in paths):paths.append({'from':[x,y],'to':target,'width':22})
    return paths



def rounded_route(points,radius=24):
    result=[]
    for i,(x,y) in enumerate(points):
        previous=points[(i-1)%len(points)];following=points[(i+1)%len(points)]
        a=math.hypot(x-previous[0],y-previous[1]);b=math.hypot(following[0]-x,following[1]-y)
        r=min(radius,a/3,b/3)
        start=(x-(x-previous[0])/a*r,y-(y-previous[1])/a*r)
        end=(x+(following[0]-x)/b*r,y+(following[1]-y)/b*r)
        for step in range(7):
            t=step/6
            result.append([round((1-t)**2*start[0]+2*(1-t)*t*x+t*t*end[0],4),round((1-t)**2*start[1]+2*(1-t)*t*y+t*t*end[1],4)])
    return result

def rounded_open_route(points,radius=24):
    result=[list(points[0])]
    for i in range(1,len(points)-1):
        x,y=points[i];previous=points[i-1];following=points[i+1]
        a=math.hypot(x-previous[0],y-previous[1]);b=math.hypot(following[0]-x,following[1]-y);r=min(radius,a/3,b/3)
        start=(x-(x-previous[0])/a*r,y-(y-previous[1])/a*r);end=(x+(following[0]-x)/b*r,y+(following[1]-y)/b*r)
        for step in range(7):
            t=step/6;result.append([round((1-t)**2*start[0]+2*(1-t)*t*x+t*t*end[0],4),round((1-t)**2*start[1]+2*(1-t)*t*y+t*t*end[1],4)])
    result.append(list(points[-1]));return result


SCENERY_CARS = [
    {'owner':0,'item':'npc_1','model':'sedan','x':755,'y':1210,'angle':-math.pi/2,'color':'#6b7b92'},
    {'owner':0,'item':'npc_2','model':'compact','x':980,'y':1210,'angle':-math.pi/2,'color':'#c1a26a'},

]
TRAFFIC = [
 {'owner':0,'item':'traffic_sport','model':'sport','color':'#9d6356','speed':32,'phase':0,'route':rounded_route([[634,489],[2326,489],[2326,961],[634,961]])},
 {'owner':0,'item':'traffic_suv','model':'g_class','color':'#6e8175','speed':28,'phase':1250,'route':rounded_route([[1166,1009],[2374,1009],[2374,441],[1166,441]])},
 {'owner':0,'item':'traffic_service','model':'sedan','color':'#849799','speed':35,'phase':0,'service_cycle':300,'active_until':90,'route':rounded_open_route([[1370,884],[1370,961],[634,961],[634,489],[2326,489],[2326,961]])},
]


def traffic_at(now,db=None,anchors=None,*,preview=False):
    from city_world import motion,traffic_anchors,traffic_preview
    if anchors is None:anchors=traffic_anchors(db) if db is not None else {}
    result=[{**car,**motion(car,now,anchors.get(car['item']))} for car in TRAFFIC]
    active=[v for v in result if v.get('active',True)]
    if preview:
        for car in active:
            car['preview']=traffic_preview(car,now,anchors.get(car['item']))
    return active


BENCHES = [{'id':i,'x':x,'y':y} for i,(x,y) in enumerate([(1370,1208),(1660,1208),(1370,1570),(1660,1570),(1885,1208),(1880,1570),(2190,1450),(1990,1860),(1410,1840),(1630,1840),(2170,1860),(1850,1840)])]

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
    return db.query(CityBoxing).filter((CityBoxing.p1 == uid) | (CityBoxing.p2 == uid)).order_by(CityBoxing.id.desc()).with_for_update().first()


BOXING_COSTS = {'boxing_jab': (12, .45), 'boxing_heavy': (25, .9),
                'boxing_guard': (9, .3), 'boxing_dodge': (18, .6),
                'boxing_hook': (16, .65), 'boxing_uppercut': (22, .8), 'boxing_body': (16, .55)}


def boxing_event(body, **event):
    body['event_seq'] = body.get('event_seq', 0)+1
    event['seq'] = body['event_seq']
    body['event'] = event
    body.setdefault('events', []).append(event)
    body['events'] = body['events'][-24:]


def boxing_resolve(bout, body, now):
    """Resolve contact at the end of the windup, using actual ring distance."""
    positions = body.setdefault('positions', [380, 620])
    remaining = []
    for strike in sorted(body.get('strikes', []), key=lambda value:value['at']):
        if strike['at'] > now:
            remaining.append(strike);continue
        if bout.status != 'active':continue
        i = strike['index'];other = 1-i;at = strike['at']
        reach = {'boxing_jab':260,'boxing_heavy':225,'boxing_hook':240,'boxing_uppercut':210,'boxing_body':235}[strike['action']]
        damage = 0;result = 'miss'
        if abs(positions[i]-positions[other]) <= reach:
            if body['dodge'][other] > at:result = 'dodge'
            else:
                damage = {'boxing_jab':8,'boxing_heavy':17,'boxing_hook':11,'boxing_uppercut':16,'boxing_body':10}[strike['action']]
                result = 'block' if body['guard'][other] > at else 'hit'
                if result == 'block':damage = max(1, damage//4)
                body['health'][other] = max(0, body['health'][other]-damage)
                stats=body.setdefault('stats',[{'thrown':0,'landed':0,'blocked':0,'damage':0} for _ in range(2)])
                stats[i]['damage']+=damage
                if result=='hit':stats[i]['landed']+=1
                if result=='block':stats[other]['blocked']+=1
        actor = bout.p1 if i == 0 else bout.p2
        boxing_event(body, actor=actor, target=bout.p2 if i == 0 else bout.p1,
                     action=strike['action'], hand=strike.get('hand','left'), damage=damage, result=result,
                     stage='impact', at_ms=round(at*1000))
        if body['health'][other] == 0:
            bout.status = 'finished';body['winner'] = actor;body['reason']='knockout'
    body['strikes'] = remaining


def boxing_move(bout, body, index, action, now, direction=None, hand='left'):
    """Humans and bots share movement, recovery, defence and contact rules."""
    if hand not in ('left','right'):raise ValueError('Выберите левую или правую руку')
    boxing_resolve(bout, body, now)
    if bout.status != 'active':return
    positions = body.setdefault('positions', [380, 620])
    if action == 'boxing_guard_release':
        body['guard'][index] = 0;return
    if action == 'boxing_step':
        if type(direction) is not int or direction not in (-1, 1):
            raise ValueError('Выберите направление шага')
        steps = body.setdefault('step_at', [0, 0])
        if now-steps[index] < .16:raise ValueError('Дождитесь следующего шага')
        # Ring coordinates are independent of phone dimensions; no crossing.
        candidate = max(100, min(900, positions[index]+direction*45))
        candidate = min(candidate, positions[1]-150) if index == 0 else max(candidate, positions[0]+150)
        positions[index] = candidate;steps[index] = now
        return
    if action not in BOXING_COSTS:raise ValueError('Неизвестное действие на ринге')
    cost, delay = BOXING_COSTS[action]
    # Defence can interrupt recovery, but not a committed punch windup.
    if any(v['index'] == index for v in body.get('strikes', [])):
        raise ValueError('Завершите начатый удар')
    if action not in ('boxing_guard', 'boxing_dodge') and now-body['last'][index] < delay:
        raise ValueError('Дайте бойцу восстановиться')
    defence = body.setdefault('defence_at', [0, 0])
    if action in ('boxing_guard', 'boxing_dodge') and now-defence[index] < delay:
        raise ValueError('Дайте бойцу восстановиться')
    body['stamina'] = [min(100, v+max(0, now-body['stamina_at'])*9) for v in body['stamina']]
    body['stamina_at'] = now
    if body['stamina'][index] < cost:raise ValueError('Не хватает выносливости')
    body['stamina'][index] -= cost
    if action == 'boxing_guard':
        body['guard'][index] = now+1.0;defence[index] = now
    elif action == 'boxing_dodge':
        body['guard'][index] = 0;body['dodge'][index] = now+.42;defence[index] = now
    else:
        body['last'][index] = now;body['guard'][index] = 0;body['dodge'][index] = 0
        body.setdefault('stats',[{'thrown':0,'landed':0,'blocked':0,'damage':0} for _ in range(2)])[index]['thrown']+=1
        body.setdefault('strikes', []).append({'index':index, 'action':action,'hand':hand,
                                              'at':now+({'boxing_jab':.16,'boxing_hook':.20,'boxing_uppercut':.24,'boxing_body':.20}.get(action,.28))})
    boxing_event(body, actor=bout.p1 if index == 0 else bout.p2, action=action, hand=hand,
                 damage=0, stage='windup', at_ms=round(now*1000))


def advance_boxing_bot(bout, body, now):
    if not body.get('bot') or bout.status != 'active':return
    # Simulate scheduled decisions, not one attack per HTTP request. Slow clients
    # and rapid polling get the same opponent. A whole round has <240 decisions.
    cursor = body.get('bot_next',body['starts']+.65)
    for _ in range(240):
        if cursor > min(now,body['expires']) or bout.status != 'active':break
        seq = body.get('bot_seq',0)
        energy = min(100,body['stamina'][1]+max(0,cursor-body['stamina_at'])*9)
        choice = (seq*7+bout.p1) % 11
        action = None
        positions=body.setdefault('positions',[380,620])
        gap=positions[1]-positions[0]
        if gap>235:
            boxing_move(bout,body,1,'boxing_step',cursor,-1)
        elif choice==4 and gap<210:
            boxing_move(bout,body,1,'boxing_step',cursor,1)
        if energy >= 30 and gap<=260:
            if body['dodge'][0]>cursor:action='boxing_guard'
            elif body['guard'][0]>cursor:action='boxing_jab' if choice<7 else 'boxing_guard'
            elif choice in (0,1):action='boxing_dodge'
            elif choice in (2,3):action='boxing_guard'
            elif energy>=40 and choice>=7:action='boxing_heavy'
            else:action='boxing_jab'
        elif energy >= 14 and choice<3:action='boxing_guard'
        if action:
            try:boxing_move(bout,body,1,action,cursor)
            except ValueError:pass  # Recovery is a valid tactical choice.
        body['bot_seq']=seq+1
        cursor += .62 + (seq % 4)*.11
    boxing_resolve(bout,body,min(now,body['expires']))
    body['bot_next']=cursor
    bout.body=encode(body);bout.updated=now


def bout_view(db, uid, now):
    bout = latest_bout(db, uid)
    if bout is None: return None
    body = json.loads(bout.body)
    if uid in body.get('dismissed', []): return None
    guard_city_accounts(db, *sorted({actor for actor in (bout.p1, bout.p2) if actor and actor > 0}))
    advance_boxing_bot(bout,body,now)
    boxing_resolve(bout,body,min(now,body['expires']))
    bout.body=encode(body)
    status = bout.status
    winner = body.get('winner')
    if status == 'waiting' and now > body['expires']:
        status = 'finished'
    if status == 'active' and now > body['expires']:
        status = 'finished'
        hp = body['health'];winner = None if hp[0] == hp[1] else (bout.p1 if hp[0] > hp[1] else bout.p2)
    if status=='finished':
        bout.status=status;body['winner']=winner;body.setdefault('reason','decision');bout.body=encode(body)
    fighters = []
    for index, actor in enumerate([bout.p1, bout.p2]):
        if actor is None: continue
        if actor == 0 and body.get('bot'):
            state={'gender':body['bot']['gender']};name=body['bot']['name']
        else:
            p = db.get(CityPlayer, actor)
            if p is None:continue
            state=json.loads(p.state);name=p.name
        fighters.append({'uid': actor, 'name': name, 'is_bot':actor==0,
                         'health': body['health'][index], 'ring_x':body.get('positions',[380,620])[index],
                         'stats':body.get('stats',[{'thrown':0,'landed':0,'blocked':0,'damage':0} for _ in range(2)])[index],
                         'stamina': min(100, body['stamina'][index]+max(0, now-body['stamina_at'])*9),
                         'guard': body['guard'][index] > now, 'dodge': body['dodge'][index] > now,
                         'appearance': {'gender': state.get('gender'), 'outfit': state.get('wearing', '')}})
    return {'id': bout.id, 'status': status, 'fighters': fighters, 'winner': winner,
            'reason':body.get('reason'), 'mode':'bot' if body.get('bot') else 'player',
            'starts_ms': round((body['starts']-now)*1000), 'remaining_ms': max(0, round((body['expires']-now)*1000)),
            'events':body.get('events',[]), 'event': body.get('event'), 'server_ms': round(now*1000)}


def boxing_action(db, row, action, data, now):
    bout = latest_bout(db, row.user_id)
    if bout is not None:
        guard_city_accounts(db, *sorted({uid for uid in (bout.p1,bout.p2) if uid and uid > 0}))
        body = json.loads(bout.body)
        advance_boxing_bot(bout,body,now)
        if bout.status in ('waiting', 'active') and now > body['expires']:
            bout.status = 'finished'
            hp = body['health'];body['winner'] = None if hp[0] == hp[1] or bout.p2 is None else (bout.p1 if hp[0] > hp[1] else bout.p2)
            bout.body = encode(body)
    if action == 'boxing_join':
        mode=data.get('mode','player')
        if mode not in ('player','bot'):raise ValueError('Выберите бой с игроком или ботом')
        arena = next(b for b in LANDMARKS if b['kind'] == 'arena')
        if not near(row, [arena['x']+arena['w']/2, arena['y']+arena['h']+45], 140):
            raise ValueError('Подойдите ко входу в бокс-арену')
        if row.driving: raise ValueError('Сначала выйдите из машины')
        if bout is not None and bout.status=='active':return
        if mode=='bot':
            gender=data.get('bot_gender',json.loads(row.state).get('gender','male'))
            if gender not in ('male','female'):raise ValueError('Выберите персонажа соперника')
            body = {'health':[100,100],'stamina':[100,100],'stamina_at':now,
                    'last':[0,0],'guard':[0,0],'dodge':[0,0],'starts':now+3,
                    'expires':now+123,'winner':None,'dismissed':[],
                    'bot':{'gender':gender,'name':'Вега · бот' if gender=='female' else 'Атлас · бот'},
                    'bot_next':now+3.65,'bot_seq':0}
            if bout is not None and bout.status=='waiting':
                bout.p2=0;bout.status='active';bout.body=encode(body);bout.updated=now
            else:db.add(CityBoxing(p1=row.user_id,p2=0,status='active',body=encode(body),updated=now))
            return
        if bout is not None and bout.status=='waiting':return
        waiting = db.query(CityBoxing).filter(CityBoxing.status == 'waiting', CityBoxing.p1 != row.user_id).order_by(CityBoxing.id).all()
        for candidate in waiting:
            guard_city_accounts(db, candidate.p1)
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
        if bout.status == 'active':
            body['winner'] = bout.p2 if index == 0 else bout.p1;body['reason']='retirement'
        bout.status = 'finished';body.setdefault('dismissed', []).append(row.user_id)
    else:
        if bout.status != 'active': raise ValueError('Дождитесь соперника или начните новый бой')
        if now < body['starts']: raise ValueError('Бой начнётся после отсчёта')
        boxing_move(bout,body,index,action,now,data.get('direction'),data.get('hand','left'))
    bout.body = encode(body);bout.updated = now


class CityGang(Base):
    __tablename__='scm_city_gangs'
    id=Column(Integer,primary_key=True)
    name=Column(String(60),nullable=False,unique=True)
    fee=Column(BigInteger,nullable=False,default=0)


class CityDeath(Base):
    __tablename__='scm_city_deaths'
    id=Column(Integer,primary_key=True)
    x=Column(Float,nullable=False)
    y=Column(Float,nullable=False)
    appearance=Column(Text,nullable=False)
    expires=Column(Float,nullable=False,index=True)


def death_marker(db,victim,state,now):
    db.query(CityDeath).filter(CityDeath.expires<now).delete(synchronize_session=False)
    db.add(CityDeath(x=victim.x,y=victim.y,appearance=encode({'gender':state.get('gender'),'outfit':state.get('wearing','')}),expires=now+10))


class CityGangMember(Base):
    __tablename__='scm_city_gang_members'
    user_id=Column(BigInteger,primary_key=True,autoincrement=False)
    gang_id=Column(Integer,nullable=False,index=True)


def safe_car_spot(db,row,item,now,origin=None):
    x,y=origin or (row.x,row.y);obstacles=[v for v in vehicle_obstacles(db,row,now) if not(v['owner']==row.user_id and v['item']==item)]
    if row.driving and row.driving!=item:obstacles.append({'owner':row.user_id,'item':row.driving,'x':row.x,'y':row.y,'angle':row.angle})
    for radius in [70,100,140,190,250]:
        for dx,dy in [(0,1),(0,-1),(1,0),(-1,0),(1,1),(-1,1),(1,-1),(-1,-1)]:
            a,b=x+dx*radius,y+dy*radius;c,s=math.cos(row.angle),math.sin(row.angle)
            corners=[(a+u*c-v*s,b+u*s+v*c) for u in [-31,31] for v in [-18,18]]
            if not city_free(a,b) or not all(city_free(*p) for p in corners):continue
            if any(overlaps_vehicle(a,b,v,36) for v in obstacles):continue
            return a,b
    raise ValueError('Рядом нет свободного места для машины. Отойдите на свободную площадку')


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
    if owner > 0: guard_city_accounts(db, owner)
    if db.get_bind().dialect.name=='postgresql':
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    table=CityCarCondition.__table__
    db.execute(insert(table).values(owner_id=owner,item=item,health=value).on_conflict_do_update(index_elements=['owner_id','item'],set_={'health':value}))


def hurt_car(db, owner, item, damage):
    if owner > 0: guard_city_accounts(db, owner)
    if db.get_bind().dialect.name=='postgresql':
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    table=CityCarCondition.__table__
    db.execute(insert(table).values(owner_id=owner,item=item,health=100).on_conflict_do_nothing(index_elements=['owner_id','item']))
    db.execute(table.update().where(table.c.owner_id==owner,table.c.item==item).values(health=case((table.c.health<damage,0),else_=table.c.health-damage)))


def legal_parking(x,y):
    return any(r['x']+5<=x<=r['x']+r['w']-5 and r['y']+5<=y<=r['y']+r['h']-5 for r in PARKING)


def vehicle_obstacles(db,row,now,anchors=None):
    result=[dict(v) for v in SCENERY_CARS]+traffic_at(now,db,anchors)
    for v,driving,owner_state in db.query(CityVehicle,CityPlayer.driving,CityPlayer.state).join(CityPlayer,CityPlayer.user_id==CityVehicle.owner_id).filter(not_impounded(db,now),CityVehicle.x.between(row.x-900,row.x+900),CityVehicle.y.between(row.y-900,row.y+900)).limit(80).all():
        if driving==v.item or v.item in json.loads(owner_state).get('garaged',[]): continue
        if v.owner_id==row.user_id and v.item==row.driving:continue
        result.append({'owner':v.owner_id,'item':v.item,'x':v.x,'y':v.y,'angle':v.angle})
    for p in db.query(CityPlayer).filter(CityPlayer.scene=='city',CityPlayer.driving!='',CityPlayer.seen>=now-10,CityPlayer.user_id!=row.user_id).limit(60).all():
        result.append({'owner':p.user_id,'item':p.driving,'x':p.x,'y':p.y,'angle':p.angle})
    destroyed={(v.owner,v.item):v for v in db.query(world.WorldVehicle).filter(world.WorldVehicle.hp==0,((world.WorldVehicle.owner==0)|(world.WorldVehicle.owner==row.user_id)|((world.WorldVehicle.x.between(row.x-900,row.x+900))&(world.WorldVehicle.y.between(row.y-900,row.y+900))))).all()}
    visible=[]
    for car in result:
        wreck=destroyed.get((car['owner'],car['item']))
        if wreck and (wreck.owner or wreck.respawn_at>now):
            if wreck.wreck_until<=now:continue
            car={**car,'x':wreck.x,'y':wreck.y,'angle':wreck.angle,'wreck':True}
        visible.append(car)
    return visible


def collision_damage(speed):
    """Quadratic impact energy: roughly 5/10/20 points at 25/35/50 km/h."""
    if speed<=15:return 0
    return max(1,min(30,round(20*(speed*.22/50)**2)))


# Match the exterior model footprints for the server's movement checks.
VEHICLE_FOOTPRINTS = {
    'compact': (57, 28), 'sedan': (68, 30), 'sport': (68, 32),
    'g_class': (77, 33), 'gt_r': (74, 33), 'hyper': (73, 33), 'police': (68, 30),
}


def overlaps_vehicle(x, y, vehicle, radius):
    dx, dy = x - vehicle['x'], y - vehicle['y']
    cosine, sine = math.cos(vehicle['angle']), math.sin(vehicle['angle'])
    length, width = VEHICLE_FOOTPRINTS.get(vehicle.get('model') or vehicle.get('item'), VEHICLE_FOOTPRINTS['sedan'])
    forward = max(0, abs(dx * cosine + dy * sine) - length / 2)
    lateral = max(0, abs(-dx * sine + dy * cosine) - width / 2)
    return forward ** 2 + lateral ** 2 < radius ** 2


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
            'job': None, 'last_job': 0, 'daily': {'day': '', 'earned': 0}, 'version': 0, 'energy':100}


def init_city():
    BARRIERS.metadata.create_all(engine)
    Base.metadata.create_all(engine, checkfirst=True)
    # A missing flag means closed. Never reset an existing setting on restart.


ACCESS_FLAG = 'scm_city_access_mode'
ACCESS_MODES = frozenset(('off', 'admins', 'all'))


def access_mode(db):
    value = db.query(Settings.value).filter_by(key=ACCESS_FLAG).scalar()
    if value is not None:
        return value if value in ACCESS_MODES else 'off'
    return 'all' if db.query(Settings.value).filter_by(key=FLAG).scalar() == '1' else 'admins'


def public_enabled(db):
    return access_mode(db) == 'all'


TESTER_PREFIX = 'scm_city_tester_'

def is_tester(db, uid):
    return db.query(Settings.value).filter_by(key=TESTER_PREFIX+str(int(uid))).scalar() == '1'

def allowed(db, uid):
    if db.query(Settings.key).filter_by(key='scm_city_block_'+str(uid)).first():
        return False
    if sanctioned(db, uid, BotUserBlock, Settings):
        return False
    mode = access_mode(db)
    return mode == 'all' or (mode == 'admins' and (is_super(uid) or is_admin(db, uid) or is_tester(db, uid)))


def set_access_mode(uid, mode):
    if not is_super(uid):
        raise PermissionError('Только для суперадминистраторов')
    if not isinstance(mode, str) or mode not in ACCESS_MODES:
        raise ValueError('Недопустимый режим доступа SCM City')
    with SessionLocal() as db:
        if db.get_bind().dialect.name == 'postgresql':
            db.execute(text('SELECT pg_advisory_xact_lock(:uid)'), {'uid': -734901})
        elif db.get_bind().dialect.name == 'sqlite':
            db.execute(text('BEGIN IMMEDIATE'))
        for key, value in ((ACCESS_FLAG, mode), (FLAG, '1' if mode == 'all' else '0')):
            row = db.query(Settings).filter_by(key=key).first()
            if row is None:
                db.add(Settings(key=key, value=value))
            else:
                row.value = value
        db.commit()


def set_public(uid, enabled):
    if not is_super(uid):
        raise PermissionError('Только для суперадминистраторов')
    if type(enabled) is not bool:
        raise ValueError('Ожидается переключатель доступа')
    set_access_mode(uid, 'all' if enabled else 'admins')


def require_access(db, uid):
    if sanctioned(db, uid, BotUserBlock, Settings):
        raise PermissionError('Аккаунт SCM заблокирован')
    if not allowed(db, uid):
        raise PermissionError('SCM City недоступен для вашего аккаунта')


def guard_city_accounts(db, *uids):
    try:
        guard_writes(db.connection(), *uids, wait=False)
    except WriteBarrierError as exc:
        raise PermissionError('Операция временно недоступна: перенос аккаунта') from exc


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
        for b in [*[v for v in BUILDINGS if v.get('kind') not in ('park','fuel','impound')],*FUEL_STATION['solids'],*IMPOUND['solids']]
        if not (b.get('kind')=='waterfront' and POND['bridge']['y']+7 <= y <= POND['bridge']['y']+POND['bridge']['h']-7)))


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
    if row.scene.startswith('workshop:'):
        row.moved=now;state['motion']={'reason':'service','partial':True};return
    if state.get('knocked_until',0)>now:
        row.moved=now;state['motion']={'reason':'knockdown','partial':True};return
    x, y, angle = data.get('x'), data.get('y'), data.get('angle', 0)
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in (x, y, angle)):
        raise ValueError('Некорректные координаты')
    if stream is not None:state['_motion_ack']={'stream':stream,'seq':seq}
    if state.get('rest') and math.hypot(x-row.x,y-row.y)>.01:
        was_home=row.scene.startswith('home:');spaces.wake(db,row,state)
        if was_home:
            row.moved=now;state['motion']={'reason':'stand','partial':True};return
    dt = min(12.0, max(0, now-row.moved))
    available=state.setdefault('fuel',{}).get(row.driving,FUEL_CAPACITY) if row.driving else None
    speed = (EMPTY_CAR_SPEED if available<=0 else ITEMS[row.driving]['speed']*(.2+.8*condition_for(db,row.user_id,row.driving)/100)) if row.driving else WALK_SPEED
    active=data.get('driving_seconds')
    if active is not None and (type(active) not in (int,float) or not math.isfinite(active) or not 0<=active<=12):raise ValueError('Некорректное время движения')
    if venues.room(row.scene):
        speed=3.5;free=lambda a,b:venues.free(row.scene,a,b)
    elif row.scene == 'council':
        speed=3.5;free=spaces.free
    elif row.scene != 'city':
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
    planned_length=sum(math.hypot(b[0]-a[0],b[1]-a[1]) for a,b in zip([(row.x,row.y),*points],points))
    traffic_frames={}
    anchors=world.traffic_anchors(db) if row.scene=='city' else {}
    dead_traffic={v.item for v in db.query(world.WorldVehicle).filter(world.WorldVehicle.owner==0,world.WorldVehicle.hp==0,world.WorldVehicle.respawn_at>now).all()} if row.scene=='city' else set()
    allowance=min(12.0,max(0,state.get('_move_credit',.6))+dt)
    obstacles=vehicle_obstacles(db,row,now,anchors) if row.scene=='city' else []
    budget=speed*allowance
    fuel_clock=min(12.0,max(0,state.get('_fuel_time_credit',.6))+dt)
    origin=(row.x,row.y);travelled=0;reason=None;hit=None;accepted=[(origin,0)];direction=(math.cos(angle),math.sin(angle))
    if not trail and math.hypot(x-row.x,y-row.y)>budget+.01:
        state['_move_credit']=allowance;row.moved=now;state['motion']={'reason':'speed','partial':False};return
    for target in points:
        length=math.hypot(target[0]-origin[0],target[1]-origin[1]);steps=max(1,math.ceil(length/(4 if row.scene=='city' else .12)))
        start=origin
        for i in range(1,steps+1):
            point=(start[0]+(target[0]-start[0])*i/steps,start[1]+(target[1]-start[1])*i/steps)
            increment=math.hypot(point[0]-origin[0],point[1]-origin[1])
            if increment>.001:direction=((point[0]-origin[0])/increment,(point[1]-origin[1])/increment)
            if travelled+increment>budget+.01:reason='speed';break
            if not free(*point):reason='wall';break
            hit=next((v for v in obstacles if (not v['item'].startswith('traffic_') or v.get('wreck')) and overlaps_vehicle(*point,v,19 if row.driving else 7)),None)
            if hit:reason='vehicle';break
            if row.scene=='city':
                frame=round((now-dt+dt*min(1,(travelled+increment)/max(1,planned_length)))*10)/10
                if frame not in traffic_frames:traffic_frames[frame]=[v for v in traffic_at(frame,anchors=anchors) if v['item'] not in dead_traffic]
                hit=next((v for v in traffic_frames[frame] if overlaps_vehicle(*point,v,19 if row.driving else 7)),None)
                if hit:reason='vehicle';break
            origin=point;travelled+=increment;accepted.append((origin,travelled))
        if reason:break
    if row.scene=='city':
        moving=[v for v in traffic_at(now,anchors=anchors) if v['item'] not in dead_traffic]
        while len(accepted)>1 and any(overlaps_vehicle(*origin,v,19 if row.driving else 7) for v in moving):
            hit=next(v for v in moving if overlaps_vehicle(*origin,v,19 if row.driving else 7))
            accepted.pop();origin,travelled=accepted[-1];reason='vehicle'
    if row.driving and travelled>.5 and reason in ('vehicle','wall') and now-state.get('last_collision',0)>.8:
        # Distance along the submitted path survives turns and network batching.
        # A short active time is bounded by maximum physical speed and movement budget.
        driving_time=max(.05,dt if active is None else active)
        velocity=min(speed,planned_length/driving_time)
        relative=velocity
        if hit:
            dx,dy=hit['x']-origin[0],hit['y']-origin[1];length=max(1,math.hypot(dx,dy))
            other_speed=hit.get('walking',0) if not hit.get('stopped') else 0
            relative=max(0,((direction[0]*velocity-math.cos(hit['angle'])*other_speed)*dx+(direction[1]*velocity-math.sin(hit['angle'])*other_speed)*dy)/length)
        damage=collision_damage(relative)
        if damage:
            damaged={(row.user_id,row.driving)}
            if hit:damaged.add((hit['owner'],hit['item']))
            for owner,item in sorted(damaged):hurt_car(db,owner,item,damage)
            state['last_collision']=now
            state['collision_event']={'at':now,'damage':damage,'x':origin[0],'y':origin[1],'item':hit['item'] if hit else 'wall'}
            if hit and hit['item'].startswith('traffic_'):
                current=next(v for v in traffic_at(now,anchors=anchors) if v['item']==hit['item'])
                world.pause_car(db,current,now)
    if row.driving and row.scene=='city' and travelled/max(.1,dt)>60:
        run_over(db,row,state,accepted,now)
    row.x,row.y,row.angle=origin[0],origin[1],angle%(2*math.pi)
    if travelled>.01:
        state.pop('pose',None);state.pop('rest',None)
        if not row.driving:state['energy']=max(0,round(state.get('energy',100)-travelled/(600 if row.scene=='city' else 40),6))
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


def run_over(db, driver, state, accepted, now):
    """Sweep only server-accepted car movement. Repeated packets cannot farm hits."""
    if len(accepted)<2:return
    points=[p for p,_ in accepted]
    lowx,highx=min(p[0] for p in points)-45,max(p[0] for p in points)+45
    lowy,highy=min(p[1] for p in points)-45,max(p[1] for p in points)+45
    victims=db.query(CityPlayer).filter(CityPlayer.user_id!=driver.user_id,CityPlayer.scene=='city',CityPlayer.driving=='',CityPlayer.seen>=now-10,CityPlayer.x.between(lowx,highx),CityPlayer.y.between(lowy,highy)).all()
    for victim in victims:
        guard_city_accounts(db, victim.user_id)
        other=json.loads(victim.state)
        if other.get('interior') or max(other.get('protected_until',0),other.get('knocked_until',0),other.get('runover_cooldown',0))>now:continue
        if not allowed(db,victim.user_id):continue
        if (bout:=bout_view(db,victim.user_id,now)) and bout['status']!='finished':continue
        if not any(math.hypot(victim.x-x,victim.y-y)<34 for x,y in points):continue
        other['runover_cooldown']=now+3
        hp=max(0,other.get('health',100)-50)
        fine=1500 if hp==0 else 500
        paid=min(fine,max(0,_wallet_read(db,driver.user_id)))
        if paid:spend(db,driver.user_id,paid,'traffic_fine')
        state['traffic_debt']=state.get('traffic_debt',0)+fine-paid
        previous=state.get('traffic_fine_notice',{})
        state['traffic_fine_notice']={'amount':fine+(previous.get('amount',0) if previous.get('at')==now else 0),'paid':paid+(previous.get('paid',0) if previous.get('at')==now else 0),'debt':state['traffic_debt'],'fatal':hp==0,'at':now}
        if hp==0:
            death_marker(db,victim,other,now)
            fee=min(100,max(0,_wallet_read(db,victim.user_id)))
            if fee:spend(db,victim.user_id,fee,'hospital_recovery')
            other.update(health=100,life=other.get('life',0)+1,protected_until=now+3,combat_mode='free',knocked_until=0)
            other['hospital_notice']={'amount':fee,'at':now,'cause':'runover'}
            hospital=next(b for b in LANDMARKS if b['kind']=='hospital')
            victim.x,victim.y=hospital['door'];victim.scene='city';victim.driving=''
        else:
            dx=points[-1][0]-points[0][0];dy=points[-1][1]-points[0][1];length=max(1,math.hypot(dx,dy))
            for distance in (48,32,16):
                nx=victim.x+dx/length*distance;ny=victim.y+dy/length*distance
                if city_free(nx,ny) and not any(overlaps_vehicle(nx,ny,v,7) for v in vehicle_obstacles(db,victim,now)):
                    victim.x,victim.y=nx,ny;break
            other.update(health=hp,knocked_until=now+1.5)
        other.pop('pose',None);other.pop('rest',None);other.pop('_move_credit',None);victim.moved=now
        other['runover_notice']={'by':driver.name,'at':now,'damage':50}
        victim.state=encode(other)


def price_for(db, item):
    stored = db.query(Settings.value).filter_by(key='city_price_'+item).scalar()
    default = SERVICE_PRICES[item] if item in SERVICE_PRICES else ITEMS[item]['price']
    if stored is None and item in ITEMS and ITEMS[item].get('variant_of'):
        stored=db.query(Settings.value).filter_by(key='city_price_'+ITEMS[item]['variant_of']).scalar()
    return int(stored) if stored is not None else default


def public_prices(db):
    stored = {key.removeprefix('city_price_'): int(value) for key,value in db.query(Settings.key, Settings.value).filter(Settings.key.like('city_price_%')).all()}
    return {key: stored.get(key,stored.get(ITEMS.get(key,{}).get('variant_of'),SERVICE_PRICES[key] if key in SERVICE_PRICES else ITEMS[key]['price'])) for key in [*ITEMS, *SERVICE_PRICES]}


def spend(db, uid, price, item):
    if _wallet_read(db, uid) < price:
        raise ValueError('Недостаточно ебалов на общем балансе SCM')
    from clicker_api import core_delta
    core_delta(None, uid, -price, giver=uid, reason='city_buy:'+item, bot_db=db)


class Conflict(ValueError): pass


def combat_attack(db, row, state, data, now,hit_zone='body',hit_height=16):
    target = data.get('target')
    if type(target) is not int or target <= 0 or target >= 2**63 or target == row.user_id:
        raise ValueError('Выберите другого игрока')
    guard_city_accounts(db, target)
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
    if mode == 'fists': damage, reach, delay = 0, 58, .45
    elif mode in ('pistol','rifle') and mode in state.get('weapons',[]):
        item=ITEMS[mode];damage,reach,delay=item['damage'],item['range'],item['cooldown']
        world.weapon_ready(state,mode,now)
    else: raise ValueError('Сначала выберите кулаки или своё оружие')
    if now-state.get('last_attack',0)+1e-6 < delay: raise ValueError('Слишком рано для следующей атаки')
    length=math.hypot(victim.x-row.x,victim.y-row.y)
    if length > reach: raise ValueError('Цель слишком далеко')
    steps=max(1,math.ceil(length/6))
    if not all(city_free(row.x+(victim.x-row.x)*i/steps,row.y+(victim.y-row.y)*i/steps) for i in range(1,steps+1)):
        raise ValueError('Между вами препятствие')
    if mode in ('pistol','rifle'):world.consume_ammo(state,mode,now)
    if mode=='fists':
        total=other.get('_fist_remainder',0)+100
        damage=total//30;other['_fist_remainder']=total%30
    if mode in ('pistol','rifle'):damage*=__import__('city_ballistics').multiplier(hit_zone)
    hp=max(0,other.get('health',100)-damage);state['last_attack']=now
    seq=state.get('attack_seq',0)+1;state['attack_seq']=seq
    state['combat_event']={'seq':seq,'weapon':mode,'target':target,'hit_zone':hit_zone,'tz':hit_height,'damage':damage,'x':row.x,'y':row.y,'tx':victim.x,'ty':victim.y,'until':now+.7,'defeated':hp==0}
    other['last_hit']={'by':row.user_id,'name':row.name,'until':now+.6}
    if hp==0:
        other.pop('rest',None);other.pop('pose',None);other.pop('hospital_notice',None)
        other.pop('knocked_until',None)
        death_marker(db,victim,other,now)
        other.update(health=100,life=other.get('life',0)+1,protected_until=now+3,combat_mode='free',_fist_remainder=0)
        loot=min(1000,max(0,_wallet_read(db,target)))
        if loot:
            from models import PlusPoint
            from clicker_api import core_chat_id
            for receiver,amount,giver in [(target,-loot,row.user_id),(row.user_id,loot,target)]:
                entry=PlusPoint(chat_id=core_chat_id(db),giver_id=giver,receiver_id=receiver,amount=amount,reason='city_pvp_transfer');entry._bank_skip=True;db.add(entry)
        if mode in ('pistol','rifle'):
            fine=500;paid=min(fine,max(0,_wallet_read(db,row.user_id)))
            if paid:spend(db,row.user_id,paid,'murder_fine')
            state['crime_debt']=state.get('crime_debt',0)+fine-paid
            state['crime_fine_notice']={'amount':fine,'paid':paid,'debt':state['crime_debt'],'at':now}
        state['loot_notice']={'amount':loot,'from':victim.name,'at':now}
        other['robbed_notice']={'amount':loot,'by':row.name,'at':now}
        world.crime(db,row,state,'murder',now)
        hospital=next(b for b in LANDMARKS if b['kind']=='hospital');victim.x,victim.y=hospital['door'];victim.scene='city';victim.driving='';victim.moved=now
    else: other['health']=hp
    victim.state=encode(other)


def operate(uid, data=None, now=None):
    now = time.time() if now is None else now
    with SessionLocal() as db:
        if isinstance(data,dict) and data.get('action') in ('attack','fire_batch','restore_vehicle') and db.get_bind().dialect.name=='postgresql':
            db.execute(text('SELECT pg_advisory_xact_lock(:world)'),{'world':-734905})
        if isinstance(data, dict) and (str(data.get('action', '')).startswith('boxing_') or data.get('action') == 'set_price') and db.get_bind().dialect.name == 'postgresql':
            db.execute(text('SELECT pg_advisory_xact_lock(:arena)'), {'arena': -734903})
        target = (data.get('target_owner') if data.get('target_kind')=='vehicle' else data.get('target')) if isinstance(data,dict) else None
        if isinstance(data,dict) and data.get('target_kind')=='npc' and isinstance(data.get('npc'),str):
            chase=re.fullmatch(r'chase_(\d+)_(\d+)',data['npc'])
            if chase and 0<int(chase[1])<2**63:target=int(chase[1])
        batch_targets=set()
        if isinstance(data,dict) and data.get('action')=='fire_batch':
            shots=data.get('shots')
            if not isinstance(shots,list) or not 1<=len(shots)<=10 or any(not isinstance(v,dict) for v in shots):raise ValueError('Некорректная очередь выстрелов')
            for shot in shots:
                actor=shot.get('target_owner') if shot.get('target_kind')=='vehicle' else shot.get('target')
                if shot.get('target_kind')=='npc' and isinstance(shot.get('npc'),str):
                    match=re.fullmatch(r'chase_(\d+)_(\d+)',shot['npc'])
                    if match:actor=int(match[1])
                if type(actor) is int and 0<actor<2**63:batch_targets.add(actor)
        movement_lock_ids=[]
        if isinstance(data,dict) and (data.get('action')=='move' or isinstance(data.get('position'),dict)) and db.get_bind().dialect.name=='postgresql':
            current=db.query(CityPlayer.x,CityPlayer.y,CityPlayer.driving).filter_by(user_id=uid).first()
            if current and current.driving:
                # The maximum lawful 12-second driving radius bounds potential victims.
                radius=ITEMS[current.driving]['speed']*12+60
                movement_lock_ids=[actor for (actor,) in db.query(CityPlayer.user_id).filter(CityPlayer.scene=='city',CityPlayer.seen>=now-10,CityPlayer.x.between(current.x-radius,current.x+radius),CityPlayer.y.between(current.y-radius,current.y+radius)).all()]
        if (movement_lock_ids or batch_targets) and db.get_bind().dialect.name=='postgresql':
            for participant in sorted({uid,*movement_lock_ids,*batch_targets,*([target] if type(target) is int and 0<target<2**63 else [])}):
                db.execute(text('SELECT pg_advisory_xact_lock(:uid)'),{'uid':participant})

        elif isinstance(data,dict) and data.get('action') in ('attack','invite_home','gang_add','gang_remove') and type(target) is int and 0 < target < 2**63 and db.get_bind().dialect.name == 'postgresql':
            for participant in sorted({uid,target}):
                db.execute(text('SELECT pg_advisory_xact_lock(:uid)'),{'uid':participant})
        else: lock_user(db, uid)
        guard_city_accounts(db, *sorted({uid, *movement_lock_ids, *batch_targets, *([target] if type(target) is int and 0 < target < 2**63 else [])}))
        require_access(db, uid)
        row = player(db, uid, now)
        state = json.loads(row.state)
        if row.scene=='council' and not is_admin(db,uid):spaces.leave(row,state,now)
        spaces.recover(db,row,state,now)
        world.refresh_magazines(state,now)
        workshop.tick(sys.modules[__name__],db,row,state,now)
        if not isinstance(data,dict) or data.get('action')!='move':
            for debt_key,reason in [('traffic_debt','traffic_fine_debt'),('crime_debt','murder_fine_debt')]:
                if state.get(debt_key,0)>0:
                    paid=min(state[debt_key],max(0,_wallet_read(db,uid)))
                    if paid:spend(db,uid,paid,reason);state[debt_key]-=paid
        if row.scene=='city' and not city_free(row.x,row.y):
            row.x,row.y=SPAWN;row.moved=now;state.pop('interior',None)
        garage = {v.item: v for v in db.query(CityVehicle).filter_by(owner_id=uid).all()}
        for car in state['cars']:
            if car not in garage:
                try:px,py=safe_car_spot(db,row,car,now,origin=(row.x,row.y) if row.scene=='city' else SPAWN)
                except ValueError:px,py=SPAWN[0]+45,SPAWN[1]
                garage[car] = CityVehicle(owner_id=uid, item=car, x=px, y=py, angle=row.angle)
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
                    if action in ('enter','exit','drive','job_start','job_finish','say','wave','boxing_join','refuel','attack','fire_batch','repair','sit','council_enter','vending_buy','furniture_rest','shop_enter','release_car','venue_enter','venue_app','venue_shop','workshop_enter','workshop_leave') and 'position' in data:
                        if not isinstance(data['position'],dict): raise ValueError('Некорректная позиция')
                        move(db,row,state,data['position'],now)
                    if row.scene.startswith('workshop:') and action in ('drive','store_car','sell','release_car','boxing_join','shop_enter','enter','council_enter','venue_enter'):raise ValueError('Сначала выезжайте из ремонтного бокса')
                    if action!='arrive' and state.get('knocked_until',0)>now:raise ValueError('Подождите, персонаж встаёт после падения')
                    if action in ('attack','fire_batch','drive','boxing_join','shop_enter','enter','council_enter'):
                        state.pop('rest',None);state.pop('pose',None)
                    amount, item_id = 0, data.get('item', '')
                    if not isinstance(item_id, str) or len(item_id) > 40: raise ValueError('Некорректный предмет')
                    if action in ('council_enter','vending_buy','furniture_rest','stand','gang_badge'):
                        spaces.action(db,row,state,data,now)
                    elif action=='resume':
                        row.moved=now;state.pop('_move_credit',None)
                    elif action=='workshop_enter':workshop.enter(sys.modules[__name__],db,row,state,now)
                    elif action=='workshop_leave':workshop.leave(sys.modules[__name__],db,row,state,now)
                    elif action=='venue_enter':
                        venues.enter(row,state,item_id,BUILDINGS,now)
                    elif action=='venue_shop':venues.shop(row,state,item_id)
                    elif action=='venue_app':
                        venues.launch(row,state,item_id,now)
                    elif action=='arrive' and row.scene.startswith('workshop:'):
                        row.moved=now
                    elif action=='arrive':
                        if row.driving:
                            vehicle=garage[row.driving];vehicle.x,vehicle.y,vehicle.angle=row.x,row.y,row.angle
                            if row.driving not in state.setdefault('garaged',[]):state['garaged'].append(row.driving)
                        state.pop('wanted',None);state.pop('police',None);state.pop('_police_at',None)
                        row.scene='city';row.driving='';row.x,row.y=SPAWN;row.moved=now
                        state.pop('interior',None);state.pop('pose',None);state.pop('rest',None);state.pop('_move_credit',None)
                    elif action == 'shop_enter':
                        kind=data.get('kind'); doors={'car':[[900,390]],'furniture':[[320,925]],'home':[[500,390],[320,390],[900,390],[1470,390]]}
                        doors['medicine']=[b.get('door',[b['x']+b['w']/2,b['y']+b['h']+45]) for b in LANDMARKS if b['kind'] in ('pharmacy','hospital')]
                        doors['food']=[[b['x']+b['w']/2,b['y']+b['h']+45] for b in LANDMARKS if b['kind']=='grocery']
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
                            state.setdefault('garaged',[]).append(item_id)
                            color=data.get('color',item['color'])
                            if color not in CAR_COLORS and color != item['color']: raise ValueError('Выберите доступный цвет')
                            state.setdefault('car_colors',{})[item_id]=color
                            px, py = (row.x, row.y) if row.scene == 'city' else SPAWN
                            garage[item_id] = CityVehicle(owner_id=uid, item=item_id, x=px+40 if city_free(px+40, py) else px, y=py, angle=row.angle)
                            db.add(garage[item_id])
                        elif item['kind'] == 'weapon':
                            if item_id in state.get('weapons',[]): raise ValueError('Оружие уже куплено')
                            state.setdefault('weapons',[]).append(item_id)
                            state.setdefault('ammo',{})[item_id]=item['rounds'];state.setdefault('magazines',{})[item_id]=world.MAGAZINES[item_id][0]
                        elif item['kind'] == 'ammo':
                            weapon=item['weapon']
                            if weapon not in state.get('weapons',[]): raise ValueError('Сначала купите это оружие')
                            previous=state.setdefault('ammo',{}).get(weapon,0)
                            if previous+item['rounds'] > 9999: raise ValueError('Боезапас полон')
                            state['ammo'][weapon]=previous+item['rounds'];world.refresh_magazines(state,now)
                        elif item['kind'] in ('medicine','food'):
                            pack=state.setdefault('consumables',{});previous=pack.get(item_id,0)
                            if previous>=99:raise ValueError('Не больше 99 предметов каждого вида')
                            pack[item_id]=previous+1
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
                    elif action == 'use_health':
                        item=ITEMS.get(item_id)
                        if not item or item['kind'] not in ('medicine','food'):raise ValueError('Выберите лекарство или еду')
                        if state.get('health',100)>=100:raise ValueError('Здоровье уже полное')
                        if action!='arrive' and state.get('knocked_until',0)>now:raise ValueError('Сначала встаньте после падения')
                        pack=state.setdefault('consumables',{})
                        if pack.get(item_id,0)<=0:raise ValueError('Сначала купите этот предмет')
                        pack[item_id]-=1;state['health']=min(100,state.get('health',100)+item['heal']);state['_fist_remainder']=0
                    elif action == 'sit':
                        if row.driving:raise ValueError('Сначала выйдите из машины')
                        bench=next((v for v in BENCHES if v['id']==data.get('bench')),None)
                        if bench is None or not near(row,[bench['x'],bench['y']],65):raise ValueError('Подойдите к лавочке')
                        row.x,row.y=bench['x'],bench['y'];row.angle=math.pi/2;state['pose']='sit'
                        if state.get('rest',{}).get('bench')!=bench['id']:state['rest']={'kind':'bench','bench':bench['id'],'scene':'city','x':row.x,'y':row.y,'at':now}
                    elif action == 'invite_home':
                        if item_id not in state['homes']:raise PermissionError('Квартира вам не принадлежит')
                        if type(data.get('target')) is not int or not 0<data['target']<2**63:raise ValueError('Выберите игрока')
                        guest=db.get(CityPlayer,data['target'])
                        if guest is None or guest.user_id==uid or guest.seen<now-60 or not allowed(db,guest.user_id):raise ValueError('Выберите игрока онлайн')
                        state['homes'][item_id]['open']=True
                        visitor=json.loads(guest.state);invites=[v for v in visitor.get('home_invites',[]) if v['until']>now and v['owner']!=uid]
                        invites.append({'owner':uid,'item':item_id,'name':row.name,'until':now+300});visitor['home_invites']=invites[-5:];guest.state=encode(visitor)
                    elif action in ('gang_create','gang_price','gang_add','gang_remove','gang_join','gang_leave'):
                        admin=action in ('gang_create','gang_price','gang_add','gang_remove')
                        if admin and not is_super(uid):raise PermissionError('Только для суперадминистраторов')
                        if action=='gang_create':
                            name=str(data.get('name','')).strip();fee=data.get('fee',0)
                            if not 3<=len(name)<=40 or type(fee) is not int or not 0<=fee<=1000000000:raise ValueError('Введите название 3–40 знаков и целый взнос')
                            if db.query(CityGang).filter_by(name=name).first():raise ValueError('Группировка уже существует')
                            gang=CityGang(name=name,fee=fee);db.add(gang);db.flush();spaces.set_badge(db,gang.id,data)
                        elif action=='gang_leave':
                            member=db.get(CityGangMember,uid)
                            if member:db.delete(member)
                        elif action=='gang_remove':
                            if type(data.get('target')) is not int or not 0<data['target']<2**63:raise ValueError('Выберите игрока')
                            member=db.get(CityGangMember,data['target'])
                            if member and member.gang_id!=data.get('gang'):raise ValueError('Игрок из другой группировки')
                            if member:db.delete(member)
                        else:
                            if type(data.get('gang')) is not int or data['gang']<=0:raise ValueError('Выберите группировку')
                            gang=db.query(CityGang).filter_by(id=data['gang']).with_for_update().first()
                            if gang is None:raise ValueError('Группировка не найдена')
                            if action=='gang_price':
                                fee=data.get('fee')
                                if type(fee) is not int or not 0<=fee<=1000000000:raise ValueError('Некорректный взнос')
                                gang.fee=fee
                            else:
                                member_id=uid if action=='gang_join' else data.get('target')
                                if type(member_id) is not int or db.get(CityPlayer,member_id) is None:raise ValueError('Игрок не найден')
                                if db.get(CityGangMember,member_id):raise ValueError('Игрок уже в группировке')
                                if action=='gang_join':
                                    if data.get('expected_price')!=gang.fee:raise Conflict('Взнос изменился. Подтвердите новую сумму')
                                    spend(db,uid,gang.fee,'gang_join');amount=-gang.fee
                                db.add(CityGangMember(user_id=member_id,gang_id=gang.id))
                    elif action == 'release_car':
                        if row.driving:raise ValueError('Сначала выйдите из машины')
                        held=parking_record(db,uid,item_id)
                        if held is None or held.deadline>now:raise ValueError('Этой машины нет на штрафстоянке')
                        depot=next(b for b in LANDMARKS if b['kind']=='impound');point=[depot['x']+depot['w']/2,depot['y']+depot['h']+45]
                        if not near(row,point,145):raise ValueError('Подойдите к штрафстоянке')
                        if data.get('expected_price')!=1500:raise Conflict('Получение машины стоит 1500 Е. Подтвердите оплату')
                        if item_id not in state['cars']:raise PermissionError('Машина не принадлежит вам')
                        spend(db,uid,1500,'impound_release');amount=-1500;db.delete(held)
                        state.setdefault('garaged',[])
                        if item_id not in state['garaged']:state['garaged'].append(item_id)
                    elif action == 'store_car':
                        if item_id not in state['cars']:raise PermissionError('Машина вам не принадлежит')
                        held=parking_record(db,uid,item_id)
                        wreck=db.get(world.WorldVehicle,(uid,item_id)) if item_id else None
                        if wreck and wreck.hp==0:raise ValueError('Автомобиль уничтожен. Восстановите его в гараже')
                        if held and held.deadline<=now:raise ValueError('Заберите машину со штрафстоянки за 1500 Е')
                        if held:db.delete(held)
                        state.setdefault('garaged',[])
                        if item_id not in state['garaged']:state['garaged'].append(item_id)
                        if row.driving==item_id:row.driving=''
                        state.pop('interior',None)
                    elif action == 'repair':
                        amount=workshop.repair(sys.modules[__name__],db,row,state,data,now)
                    elif action == 'combat_mode':
                        if item_id not in ('free','fists') and item_id not in state.get('weapons',[]):
                            raise PermissionError('Это оружие не куплено')
                        state['combat_mode']=item_id
                        world.refresh_magazines(state,now)
                    elif action == 'fire_batch':
                        world.fire_batch(db,row,state,data,now)
                    elif action == 'attack':
                        if 'aim' in data or data.get('target_kind') in ('air','npc','vehicle'):world.attack(db,row,state,data,now)
                        else:combat_attack(db,row,state,data,now)
                    elif action=='restore_vehicle':world.restore_vehicle(db,row,state,data,now)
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
                        if not any(near(row,p['service'],58) for p in FUEL_PUMPS):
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
                        wreck=db.get(world.WorldVehicle,(uid,item_id)) if item_id else None
                        if wreck and wreck.hp==0:raise ValueError('Автомобиль уничтожен. Восстановите его в гараже')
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
                                others=[v for v in vehicle_obstacles(db,row,now) if not(v['owner']==uid and v['item']==item_id)]
                                if any(overlaps_vehicle(row.x,row.y,v,36) for v in others):
                                    row.x,row.y=safe_car_spot(db,row,item_id,now,origin=(vehicle.x,vehicle.y));vehicle.x,vehicle.y=row.x,row.y
                            else:
                                row.x,row.y=safe_car_spot(db,row,item_id,now)
                                vehicle.x, vehicle.y, vehicle.angle = row.x, row.y, row.angle
                        else:
                            obstacles=[v for v in vehicle_obstacles(db,row,now) if not(v['owner']==uid and v['item']==row.driving)]
                            exits=[(math.sin(row.angle)*31,-math.cos(row.angle)*31),(40,0),(-40,0),(0,40),(0,-40)]
                            for dx,dy in exits:
                                if city_free(row.x+dx,row.y+dy) and not any(overlaps_vehicle(row.x+dx,row.y+dy,v,7) for v in obstacles):
                                    row.x,row.y=row.x+dx,row.y+dy
                                    break
                            else:raise ValueError('Рядом с машиной нет свободного места для выхода')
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
                        state['combat_mode']='free';state.pop('_move_credit',None)
                        row.scene, row.driving = f'home:{owner}:{item_id}', ''
                        row.x, row.y = ITEMS[item_id]['w']//2+.5, ITEMS[item_id]['h']-1.0
                        row.moved = now
                    elif action == 'exit':
                        if row.scene == 'city': raise ValueError('Вы уже на улице')
                        if row.scene.startswith('workshop:'):raise ValueError('Используйте выезд из ремонтного бокса')
                        if venues.room(row.scene):venues.leave(row,state,now,city_free,SPAWN)
                        elif row.scene=='council':spaces.leave(row,state,now)
                        else:
                            _, home, _, _ = scene_home(db, row.scene)
                            row.scene = 'city'; row.x, row.y = ITEMS[home]['door']; row.moved = now
                        state.pop('rest',None);state.pop('pose',None)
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
        world.tick(db,row,state,now)
        spaces.recover(db,row,state,now)
        row.seen = now
        row.state = encode(state)
        db.flush()
        result = motion_snapshot(db,row,state,now) if data and data.get('action')=='move' and data.get('sync_only') is True and state.get('last_collision')!=now else snapshot(db, row, state, now)
        db.commit()
        return result


def motion_snapshot(db,row,state,now):
    # Movement does not need prices, wallet totals, all homes or nearby inventory.
    return {'motion_only':True,'build':VERSION,'server_time':now,
            'self':{'uid':row.user_id,'name':row.name,'x':row.x,'y':row.y,'angle':row.angle,'scene':row.scene,'driving':row.driving,
                    'health':state.get('health',100),'energy':state.get('energy',100),'life':state.get('life',0),'pose':state.get('pose'),'rest':state.get('rest'),'knocked_ms':max(0,round((state.get('knocked_until',0)-now)*1000)),
                    'condition':condition_for(db,row.user_id,row.driving) if row.driving else None},
            'fuel':state.get('fuel',{}).get(row.driving,100) if row.driving else None,
            'rest':state.get('rest'),'wanted':state.get('wanted',{}),'pickup_notice':state.get('pickup_notice'),'police_notice':state.get('police_notice'),'motion':state.get('motion',{}),'ack':state.get('_motion_ack',{})}


def snapshot(db, row, state, now):
    peers = db.query(CityPlayer).filter(CityPlayer.seen >= now-10, CityPlayer.scene == row.scene,
                                        CityPlayer.user_id != row.user_id).limit(30).all()
    # One bulk read for all visible vehicle conditions, rather than one query per car.
    condition_keys={(0,v['item']) for v in [*SCENERY_CARS,*TRAFFIC]}|{(p.user_id,p.driving) for p in [row,*peers] if p.driving}
    parked_rows=[]
    if row.scene=='city':
        parked_rows=db.query(CityVehicle,CityPlayer.driving,CityPlayer.state).join(CityPlayer,CityPlayer.user_id==CityVehicle.owner_id).filter(not_impounded(db,now),CityVehicle.x.between(row.x-650,row.x+650),CityVehicle.y.between(row.y-650,row.y+650)).limit(60).all()
        condition_keys.update((v.owner_id,v.item) for v,_,_ in parked_rows)
    conditions={(owner,item):health for owner,item,health in db.query(CityCarCondition.owner_id,CityCarCondition.item,CityCarCondition.health).filter(tuple_(CityCarCondition.owner_id,CityCarCondition.item).in_(list(condition_keys))).all()}
    def person(p):
        result = {'uid': p.user_id, 'name': p.name, 'x': p.x, 'y': p.y, 'angle': p.angle, 'driving': p.driving}
        outfit_state = state if p.user_id == row.user_id else json.loads(p.state)
        result['knocked_ms']=max(0,round((outfit_state.get('knocked_until',0)-now)*1000))
        result['pose']=outfit_state.get('pose');result['rest']=outfit_state.get('rest');result['energy']=outfit_state.get('energy',100);result['condition']=conditions.get((p.user_id,p.driving),100) if p.driving else None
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
    if row.scene.startswith('home:'):
        owner, home, room, host = scene_home(db, row.scene)
        home_view = {'owner': owner, 'item': home, **room, 'furniture': host['furniture']}
    vehicles = []
    if row.scene == 'city':
        parked = parked_rows
        vehicles = [{'owner': v.owner_id, 'item': v.item, 'x': v.x, 'y': v.y, 'angle': v.angle, 'color':json.loads(owner_state).get('car_colors',{}).get(v.item,ITEMS[v.item]['color'])}
                    for v, driving, owner_state in parked if driving != v.item and v.item not in json.loads(owner_state).get('garaged',[])]
        for v in vehicles:v['condition']=conditions.get((v['owner'],v['item']),100)
    world_view=world.snapshot(db,row,state,now)
    anchors=None
    if row.scene=='city':
        hidden={(car['owner'],car['item']) for car in world_view['hidden_cars']}
        obstacles=[car for car in vehicles if (car['owner'],car['item']) not in hidden]
        obstacles.extend(world_view['wrecks'])
        anchors=world.update_traffic_queues(db,now,obstacles,{item for owner,item in hidden if owner==0})
    own_parking=db.query(CityParking).filter_by(owner_id=row.user_id).all()
    depot=next(b for b in LANDMARKS if b['kind']=='impound')
    previews=[]
    for i,p in enumerate(sorted((p for p in own_parking if p.deadline<=now),key=lambda p:(p.deadline,p.item))[:5]):
        previews.append({'owner':row.user_id,'item':p.item,'x':depot['x']+45+i*76,'y':depot['y']+105,'angle':-math.pi/2,'color':state.get('car_colors',{}).get(p.item,ITEMS[p.item]['color'])})
    prices = public_prices(db)
    corpses=[{'x':v.x,'y':v.y,'appearance':json.loads(v.appearance),'remaining_ms':round((v.expires-now)*1000)} for v in db.query(CityDeath).filter(CityDeath.expires>now,CityDeath.x.between(row.x-700,row.x+700),CityDeath.y.between(row.y-700,row.y+700)).limit(30).all()] if row.scene=='city' and not state.get('interior') else []
    return {'staff':is_admin(db,row.user_id),'space':venues.room(row.scene) or (spaces.ROOM if row.scene=='council' else None),'world':world_view,'corpses':corpses,'impound_cars':previews,'traffic':traffic_at(now,db,anchors,preview=True),'impounded':[p.item for p in own_parking if p.deadline<=now], 'parking_deadlines':{p.item:p.deadline for p in own_parking if p.deadline>now}, 'server_time':now, 'superadmin': is_super(row.user_id), 'prices': prices, 'fuel': state.get('fuel',{}).get(row.driving,100.0) if row.driving else None, 'boxing': bout_view(db, row.user_id, now), 'scenery_condition':{v['item']:conditions.get((0,v['item']),100) for v in [*SCENERY_CARS,*TRAFFIC]}, 'vehicles': vehicles, 'build': VERSION, 'self': {**person(row), 'scene': row.scene}, 'state': state,
            'balance': _wallet_read(db, row.user_id), 'level': 1+state['xp']//100,
            'peers': [person(p) for p in peers if not state.get('interior') and not json.loads(p.state).get('interior')], 'home': home_view}


def directory(uid):
    with SessionLocal() as db:
        require_access(db, uid)
        # Only online owners explicitly opening their doors appear here.
        rows = db.query(CityPlayer).filter(CityPlayer.seen >= time.time()-60).limit(100).all()
        return [{'owner': r.user_id, 'name': r.name, 'item': home} for r in rows
                for home, room in json.loads(r.state)['homes'].items() if room.get('open')]


def operate_boxing(uid, data=None, now=None):
    now=time.time() if now is None else now
    with SessionLocal() as db:
        if db.get_bind().dialect.name=='postgresql':
            db.execute(text('SELECT pg_advisory_xact_lock(:arena)'),{'arena':-734903})
        lock_user(db,uid)
        guard_city_accounts(db,uid)
        require_access(db,uid)
        row=db.get(CityPlayer,uid)
        if row is None:raise ValueError('Сначала войдите в город')
        bout=latest_bout(db,uid)
        if bout is None:return {'boxing':None}
        guard_city_accounts(db, *sorted({actor for actor in (bout.p1,bout.p2) if actor and actor > 0}))
        rejected=None
        if data is not None:
            if not isinstance(data,dict):raise ValueError('Некорректная команда')
            if type(data.get('bout_id')) is not int or data['bout_id']!=bout.id:raise Conflict('Бой уже сменился')
            action=data.get('action')
            if action not in (*BOXING_COSTS,'boxing_step','boxing_guard_release'):
                raise ValueError('Некорректное действие на ринге')
            key=data.get('request_key')
            if not isinstance(key,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{12,96}',key):raise ValueError('Некорректный номер команды')
            sent=data.get('sent_ms',now*1000)
            if type(sent) not in (int,float) or not math.isfinite(sent) or not -.8 <= sent/1000-now <= 1:
                view=bout_view(db,uid,now);db.commit()
                return {'boxing':view,'rejected':'Команда устарела'}
            body=json.loads(bout.body)
            if key not in body.get('commands',[]):
                # Resolve on the server clock. Client health, damage and timestamps
                # never determine contact or the match result.
                try:boxing_action(db,row,action,data,now)
                except ValueError as exc:rejected=str(exc)
                body=json.loads(bout.body)
                body['commands']=(body.get('commands',[])+[key])[-64:]
                bout.body=encode(body)
        view=bout_view(db,uid,now)
        row.seen=now
        db.commit()
        return {'boxing':view,'rejected':rejected}


async def boxing_api(req):
    from clicker_api import j
    uid=principal(req)
    try:return j(operate_boxing(uid,await req.json() if req.method=='POST' else None))
    except PermissionError as exc:return j({'error':str(exc)},403)
    except Conflict as exc:return j({'error':str(exc)},409)
    except (ValueError,TypeError) as exc:return j({'error':str(exc)},400)


def principal(req):
    from clicker_api import valid_init
    from game_profile_access import require_primary_game_profile
    authorization = req.headers.get('Authorization')
    if authorization is not None:
        from party_android_auth import enabled, validate, TOKEN
        token = authorization[7:] if authorization.startswith('Bearer ') else ''
        if not enabled() or not TOKEN.fullmatch(token):
            raise web.HTTPUnauthorized(text=encode({'error':'unauthorized'}), content_type='application/json')
        uid, reason, expiry = validate(token)
        if uid is None or expiry <= 0:
            raise web.HTTPUnauthorized(text=encode({'error':'unauthorized'}), content_type='application/json')
    else:
        user = valid_init(req.headers.get('X-Telegram-Init-Data', ''))
        if not user:
            raise web.HTTPUnauthorized(text=encode({'error':'unauthorized'}), content_type='application/json')
        uid = int(user['id'])
    require_primary_game_profile(int(uid))
    return int(uid)


async def access_api(req):
    from clicker_api import j
    uid = principal(req)
    if req.method == 'POST':
        if not is_super(uid):
            return j({'error':'forbidden'},403)
        try:
            data = await req.json()
            if not isinstance(data, dict):
                raise ValueError('invalid_request')
            set_access_mode(uid, data.get('mode'))
        except (ValueError, TypeError):
            return j({'error':'invalid_mode'},400)
        except PermissionError:
            return j({'error':'forbidden'},403)
    with SessionLocal() as db:
        return j({'mode':access_mode(db), 'allowed':allowed(db,uid),
                  'can_manage':is_super(uid), 'tester':is_tester(db,uid)})



async def testers_api(req):
    from clicker_api import j
    uid = principal(req)
    if not is_super(uid):
        return j({'error':'forbidden'},403)
    with SessionLocal() as db:
        if req.method == 'POST':
            try:
                data = await req.json()
                target = data['uid']
                enabled = data['enabled']
                if type(target) is not int or not 0 < target < 2**63 or type(enabled) is not bool:
                    raise ValueError()
            except (ValueError, TypeError, KeyError):
                return j({'error':'invalid_request'},400)
            if db.get_bind().dialect.name == 'sqlite':
                db.execute(text('BEGIN IMMEDIATE'))
            else:
                db.execute(text('SELECT pg_advisory_xact_lock(:uid)'), {'uid':-734901})
            if enabled and not db.query(NicknameRegistry.user_id).filter_by(user_id=target).first():
                return j({'error':'unknown_player'},404)
            key = TESTER_PREFIX+str(target)
            row = db.query(Settings).filter_by(key=key).first()
            if enabled:
                if row is None: db.add(Settings(key=key,value='1'))
                else: row.value='1'
            elif row is not None: db.delete(row)
            db.commit()
        query = str(req.query.get('q','')).strip()[:80]
        ids = [int(k[len(TESTER_PREFIX):]) for (k,) in db.query(Settings.key).filter(Settings.key.startswith(TESTER_PREFIX),Settings.value=='1').all() if k[len(TESTER_PREFIX):].isdigit()]
        def serialize(row):
            return {'uid':row.user_id,'nick':row.game_nickname,'tester':row.user_id in ids}
        assigned = db.query(NicknameRegistry).filter(NicknameRegistry.user_id.in_(ids)).all()
        candidates = []
        if query:
            if query.isdigit() and len(query)<19:
                candidates = db.query(NicknameRegistry).filter_by(user_id=int(query)).limit(50).all()
            else:
                candidates = db.query(NicknameRegistry).filter(NicknameRegistry.game_nickname.ilike('%'+query+'%')).limit(50).all()
        return j({'testers':[serialize(row) for row in assigned], 'players':[serialize(row) for row in candidates]})


async def city_blocks_api(req):
    from clicker_api import j
    uid=principal(req)
    if not is_super(uid): return j({'error':'forbidden'},403)
    prefix='scm_city_block_'
    with SessionLocal() as db:
        if req.method=='POST':
            try:
                data=await req.json()
                target=data['uid']; blocked=data['blocked']; reason=data['reason']
                if type(target) is not int or not 0<target<2**63 or type(blocked) is not bool or not isinstance(reason,str) or not 1<=len(reason.strip())<=300 or is_super(target): raise ValueError()
            except (ValueError,TypeError,KeyError): return j({'error':'invalid_request'},400)
            if db.get_bind().dialect.name=='sqlite': db.execute(text('BEGIN IMMEDIATE'))
            else: db.execute(text('SELECT pg_advisory_xact_lock(:uid)'),{'uid':target})
            if not db.query(NicknameRegistry.user_id).filter_by(user_id=target).first(): return j({'error':'unknown_player'},404)
            key=prefix+str(target)
            row=db.query(Settings).filter_by(key=key).first()
            event={'uid':target,'blocked':blocked,'reason':reason.strip(),'actor':uid,'time':time.time()}
            value=json.dumps(event,ensure_ascii=False)
            if blocked:
                if row is None: db.add(Settings(key=key,value=value))
                else: row.value=value
            elif row is not None: db.delete(row)
            import uuid
            db.add(Settings(key='scm_city_block_audit_'+uuid.uuid4().hex,value=value))
            db.commit()
        rows=db.query(Settings).filter(Settings.key.startswith(prefix)).all()
        return j({'blocks':[json.loads(row.value) for row in rows if row.key[len(prefix):].isdigit()]})


async def integrity_api(req):
    from clicker_api import j
    uid = principal(req)
    prefix = 'scm_city_integrity_'
    with SessionLocal() as db:
        if req.method == 'GET':
            if not is_super(uid): return j({'error':'forbidden'},403)
            rows = db.query(Settings).filter(Settings.key.startswith(prefix)).order_by(Settings.key.desc()).limit(200).all()
            return j({'events':[json.loads(row.value) for row in rows]})
        try:
            payload = await req.json()
            events = payload['events']
            if not isinstance(events,list) or len(events)>50: raise ValueError()
            clean = []
            for event in events:
                eid, code = event['id'], event['code']
                if not isinstance(eid,str) or not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',eid): raise ValueError()
                if not isinstance(code,str) or not re.fullmatch(r'[a-z_]{1,64}',code): raise ValueError()
                clean.append((eid,code))
        except (ValueError,TypeError,KeyError):
            return j({'error':'invalid_events'},400)
        if db.get_bind().dialect.name == 'sqlite':
            db.execute(text('BEGIN IMMEDIATE'))
        else:
            db.execute(text('SELECT pg_advisory_xact_lock(:uid)'), {'uid':uid})
        if not allowed(db,uid): return j({'error':'forbidden'},403)
        ack=[]
        for eid,code in clean:
            key=prefix+str(uid)+'_'+eid
            if not db.query(Settings).filter_by(key=key).first():
                db.add(Settings(key=key,value=json.dumps({'uid':uid,'id':eid,'code':code,'received':time.time(),'source':'client_unverified'})))
                db.flush()
            ack.append(eid)
        db.commit()
        return j({'ack':ack})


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
               'depot': DEPOT, 'landmarks': LANDMARKS, 'parking':PARKING, 'parking_areas':PARKING_AREAS,'walkways':entrance_paths(), 'roads':ROADS,'signals':world.SIGNALS,'pedestrians':world.PEDESTRIANS, 'scenery_cars':SCENERY_CARS,'traffic':TRAFFIC,'walk_speed':55, 'benches':BENCHES}, 'walls': WALLS, 'floors': FLOORS, 'car_colors':CAR_COLORS, 'venues': venues.ROOMS})


async def gangs_api(req):
    from clicker_api import j
    uid=principal(req)
    try:
        with SessionLocal() as db:
            require_access(db,uid)
            members=db.query(CityGangMember,CityPlayer.name).join(CityPlayer,CityPlayer.user_id==CityGangMember.user_id).all()
            insignia=spaces.badges(db)
            return j({'gangs':[{'id':g.id,'name':g.name,'fee':g.fee,**insignia.get(str(g.id),{'emblem':'lion','color':spaces.COLORS[0]}),'members':[{'uid':m.user_id,'name':name} for m,name in members if m.gang_id==g.id]} for g in db.query(CityGang).all()]})
    except PermissionError as exc:return j({'error':str(exc)},403)


async def directory_api(req):
    from clicker_api import j
    uid = principal(req)
    try:
        homes=directory(uid)
        with SessionLocal() as db:people=[{'uid':p.user_id,'name':p.name} for p in db.query(CityPlayer).filter(CityPlayer.seen>=time.time()-60,CityPlayer.user_id!=uid).limit(60).all() if allowed(db,p.user_id)]
        return j({'homes':homes,'people':people})
    except PermissionError as exc: return j({'error': str(exc)}, 403)


def install_routes(app):
    from clicker_api import _offload
    init_city()
    from city_radio import radio_api
    app.router.add_get('/api/city/radio',_offload(radio_api))
    app.router.add_get('/api/city/access', _offload(access_api))
    app.router.add_get('/api/city/blocks', _offload(city_blocks_api))
    app.router.add_post('/api/city/blocks', _offload(city_blocks_api))
    app.router.add_get('/api/city/integrity', _offload(integrity_api))
    app.router.add_post('/api/city/integrity', _offload(integrity_api))
    app.router.add_post('/api/city/access', _offload(access_api))
    app.router.add_get('/api/city/testers', _offload(testers_api))
    app.router.add_post('/api/city/testers', _offload(testers_api))
    for method, path, fn in [('get', 'state', state_api), ('post', 'action', action_api),
                             ('get','boxing',boxing_api),('post','boxing',boxing_api),
                             ('get', 'catalog', catalog_api), ('get', 'directory', directory_api),('get','gangs',gangs_api)]:
        getattr(app.router, 'add_'+method)('/api/city/'+path, _offload(fn))
    async def page(req):
        return web.FileResponse(Path(__file__).with_name('city.html'), headers={'Cache-Control': 'no-store'})
    async def script(req):
        return web.FileResponse(Path(__file__).with_name('city.js'), headers={'Cache-Control': 'no-cache'})
    app.router.add_get('/city', page)
    app.router.add_get('/city.js', script)


import city_venues as venues
import city_spaces as spaces
import city_world as world
if hasattr(world,'initialize'):world.initialize()
rebuild_parking_layout()



