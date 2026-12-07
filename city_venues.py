"""Walkable bank/casino rooms and validated app launch points."""
import math
ROOMS={
 'ebank':{'venue':'ebank','title':'SCM Е-БАНК','w':24,'h':16,'exit':[12,14.5],
  'machines':[{'id':f'atm-{i}','name':f'Банкомат №{i}','kind':'atm','x':x,'y':5,'path':'/bank'} for i,x in enumerate([5,12,19],1)]},
 'casino':{'venue':'casino','title':'SCM CASINO','w':24,'h':16,'exit':[12,14.5],
  'machines':[{'id':f'slots-{i}','name':f'Игровой аппарат №{i}','kind':'slots','x':x,'y':5,'path':'/slots'} for i,x in enumerate([4,8,12],1)]+[{'id':'poker','name':'Покерный стол','kind':'poker','x':19,'y':9,'path':'/poker'},{'id':'roulette-1','name':'Стол рулетки №1','kind':'roulette','x':9,'y':10,'path':'/casino'},{'id':'roulette-2','name':'Стол рулетки №2','kind':'roulette','x':14,'y':10,'path':'/casino'},{'id':'lobby','name':'Выбор игр SCM Casino','kind':'lobby','x':4,'y':10,'path':'/casino'}]}}
SHOP_TITLES={'clothes':'SCM STYLE','weapon':'SCM ARMS','medicine':'SCM АПТЕКА','food':'SCM MARKET','furniture':'SCM HOME','car':'SCM MOTORS','home':'SCM ESTATE'}
for tab,title in SHOP_TITLES.items():
    ROOMS[tab]={'venue':tab,'title':title,'shop':tab,'w':24,'h':16,'exit':[12,14.5],
        'machines':[{'id':'counter','name':'Стойка · '+title,'kind':'shop','tab':tab,'x':12,'y':5}],
        'display':tab}
VISIT_TITLES={'church':'SCM · ЦЕРКОВЬ','cinema':'SCM CINEMA','police':'SCM · ПОЛИЦИЯ','repair':'SCM MOTORS · СЕРВИС'}
for kind,title in VISIT_TITLES.items():
    ROOMS[kind]={'venue':kind,'title':title,'display':kind,'w':24,'h':16,'exit':[12,14.5], 'ceiling':220 if kind=='cinema' else 180 if kind=='church' else 110,
        'machines':[{'id':'reception','name':'Информация · '+title,'kind':'info','x':12,'y':5}]}
for room in ROOMS.values():
 room['solids']=[{'x':m['x']-1.15,'y':m['y']-3,'w':2.3,'h':2} if m['kind']!='poker' else {'x':16,'y':5.5,'w':6,'h':2.5} for m in room['machines']]

for r in ROOMS.values():
 if r.get('shop') and r['shop']!='car':r['solids'].extend([{'x':x,'y':y,'w':3,'h':2} for x in [1.5,19.5] for y in [6,10]])

for k in ['church','cinema']:
 ROOMS[k]['solids'].extend([{'x':x,'y':y,'w':7,'h':1.3} for x in [2,15] for y in [7,10,13]])

ROOMS['car']['solids'].extend([{'x':x-1.15,'y':6.5,'w':2.3,'h':5} for x in [6,18]])

ROOMS['ebank']['solids'].extend([{'x':1,'y':8,'w':3,'h':1.2},{'x':17,'y':12,'w':5,'h':1}])

def room(scene):
 if scene.startswith('workshop:'):
  import city_workshop
  return city_workshop.ROOM
 return ROOMS.get(scene.removeprefix('venue:')) if scene.startswith('venue:') else None

def free(scene,x,y):
 r=room(scene)
 return bool(r and .4<=x<=r['w']-.4 and .4<=y<=r['h']-.4 and not any(s['x']-.2<x<s['x']+s['w']+.2 and s['y']-.2<y<s['y']+s['h']+.2 for s in r['solids']))

def building(kind,buildings,position=None):
    def matches(b):
        if kind=='casino':return b.get('kind')=='casino'
        if kind=='ebank':return b.get('kind')=='bank' and 'Е-БАНК' in b['name']
        if kind in VISIT_TITLES:return b.get('kind')==kind
        if kind=='medicine':return b.get('kind') in ('pharmacy','hospital')
        if kind=='car':return b.get('architecture')=='showroom'
        if kind=='furniture':return 'МЕБЕЛЬ' in b.get('name','')
        return b.get('kind')=={'clothes':'clothing','weapon':'weapons','food':'grocery','home':'realty'}.get(kind,'unavailable')
    values=[b for b in buildings if matches(b)]
    if position:values.sort(key=lambda b:math.hypot(position[0]-b.get('door',[b['x']+b['w']/2,b['y']+b['h']+45])[0],position[1]-b.get('door',[b['x']+b['w']/2,b['y']+b['h']+45])[1]))
    return values[0] if values else None

def enter(row,state,kind,buildings,now):
 b=building(kind,buildings,(row.x,row.y)) if kind in ROOMS else None
 if not b or row.scene!='city' or row.driving:raise ValueError('Подойдите пешком ко входу в здание')
 door=b.get('door',[b['x']+b['w']/2,b['y']+b['h']+45])
 if math.hypot(row.x-door[0],row.y-door[1])>=145:raise ValueError('Подойдите ближе ко входу')
 state['venue_return']=[row.x,row.y,row.angle];state.pop('_move_credit',None);state.pop('rest',None);state.pop('pose',None);state['combat_mode']='free'
 row.angle=-math.pi/2;row.scene=f'venue:{kind}';row.x,row.y=ROOMS[kind]['exit'];row.y-=1;row.moved=now

def leave(row,state,now,is_free,spawn):
 r=room(row.scene)
 if not r or math.hypot(row.x-r['exit'][0],row.y-r['exit'][1])>2.4:raise ValueError('Подойдите к выходу из здания')
 pose=state.pop('venue_return',[*spawn,0]);row.scene='city';row.x,row.y=pose[:2] if is_free(*pose[:2]) else spawn;row.angle=pose[2];row.moved=now;state.pop('_move_credit',None);state.pop('_venue_app',None)

def launch(row,state,fixture,now):
 r=room(row.scene);m=next((m for m in r['machines'] if m['id']==fixture),None) if r else None
 if not m or m.get('path') not in ('/bank','/slots','/poker','/casino') or math.hypot(row.x-m['x'],row.y-m['y'])>2.6:raise ValueError('Подойдите к банкомату, аппарату или покерному столу')
 state['_venue_app']={'path':m['path'],'fixture':m['id'],'until':now+7200}


def shop(row,state,fixture):
    r=room(row.scene);m=next((m for m in r['machines'] if m['id']==fixture and m['kind']=='shop'),None) if r else None
    if not m or math.hypot(row.x-m['x'],row.y-m['y'])>2.6:raise ValueError('Подойдите к стойке магазина')
    state['interior']=r['shop']
