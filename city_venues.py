"""Walkable bank/casino rooms and validated app launch points."""
import math
ROOMS={
 'ebank':{'venue':'ebank','title':'SCM Е-БАНК','w':24,'h':16,'exit':[12,14.5],
  'machines':[{'id':f'atm-{i}','name':f'Банкомат №{i}','kind':'atm','x':x,'y':5,'path':'/bank'} for i,x in enumerate([5,12,19],1)]},
 'casino':{'venue':'casino','title':'SCM CASINO','w':24,'h':16,'exit':[12,14.5],
  'machines':[{'id':f'slots-{i}','name':f'Игровой аппарат №{i}','kind':'slots','x':x,'y':5,'path':'/slots'} for i,x in enumerate([4,8,12],1)]+[{'id':'poker','name':'Покерный стол','kind':'poker','x':19,'y':9,'path':'/poker'},{'id':'lobby','name':'Выбор игр SCM Casino','kind':'lobby','x':4,'y':10,'path':'/casino'}]}}
for room in ROOMS.values():
 room['solids']=[{'x':m['x']-1.15,'y':m['y']-3,'w':2.3,'h':2} if m['kind']!='poker' else {'x':16,'y':5.5,'w':6,'h':2.5} for m in room['machines']]

ROOMS['ebank']['solids'].extend([{'x':1,'y':8,'w':3,'h':1.2},{'x':17,'y':12,'w':5,'h':1}])

def room(scene):return ROOMS.get(scene.removeprefix('venue:')) if scene.startswith('venue:') else None

def free(scene,x,y):
 r=room(scene)
 return bool(r and .4<=x<=r['w']-.4 and .4<=y<=r['h']-.4 and not any(s['x']-.2<x<s['x']+s['w']+.2 and s['y']-.2<y<s['y']+s['h']+.2 for s in r['solids']))

def building(kind,buildings):
 return next((b for b in buildings if b.get('kind')=='casino'),None) if kind=='casino' else next((b for b in buildings if b.get('kind')=='bank' and 'Е-БАНК' in b['name']),None)

def enter(row,state,kind,buildings,now):
 b=building(kind,buildings) if kind in ROOMS else None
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
 if not m or math.hypot(row.x-m['x'],row.y-m['y'])>2.6:raise ValueError('Подойдите к банкомату, аппарату или покерному столу')
 state['_venue_app']={'path':m['path'],'fixture':m['id'],'until':now+7200}
