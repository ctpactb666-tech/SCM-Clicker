"""SCM interiors, authoritative furniture poses and minute-based recovery."""
import json
import math
import city as c

EMBLEMS={'lion':'🦁','wolf':'🐺','eagle':'🦅','dragon':'🐉','crown':'👑','shield':'🛡'}
COLORS=['#d7ae61','#b45a55','#5e87ac','#658d71','#9a70af']
ROOM={'name':'SCM Центр · первый этаж','w':24,'h':16,
      'solids':[{'x':2,'y':2,'w':2,'h':2},{'x':6,'y':2,'w':2,'h':2},{'x':15,'y':3,'w':6,'h':2},{'x':3,'y':8,'w':4,'h':1},{'x':17,'y':10,'w':4,'h':1}],
      'machines':[{'id':'coffee','x':3,'y':4.7,'name':'Кофейный автомат','price':80,'energy':20},{'id':'snack','x':7,'y':4.7,'name':'Автомат с едой','item':'chocolate_10'}],
      'board':[18,6],'exit':[12,14.5]}

def door():
    b=next(b for b in c.LANDMARKS if b['kind']=='council')
    return [b['x']+b['w']/2,b['y']+b['h']+45]

def free(x,y):
    return .4<=x<=ROOM['w']-.4 and .4<=y<=ROOM['h']-.4 and not any(b['x']-.2<x<b['x']+b['w']+.2 and b['y']-.2<y<b['y']+b['h']+.2 for b in ROOM['solids'])

def leave(row,state,now):
    row.scene='city';row.x,row.y=door();row.moved=now;state.pop('rest',None);state.pop('pose',None)

def set_badge(db,gid,data):
    emblem=data.get('emblem','lion');color=data.get('color',COLORS[0])
    if emblem not in EMBLEMS or color not in COLORS:raise ValueError('Выберите символ и цвет группировки')
    key='city_gang_badge_'+str(gid);row=db.query(c.Settings).filter_by(key=key).first()
    if row is None:row=c.Settings(key=key,value='{}');db.add(row)
    row.value=c.encode({'emblem':emblem,'color':color})

def badges(db):
    return {r.key.removeprefix('city_gang_badge_'):json.loads(r.value) for r in db.query(c.Settings).filter(c.Settings.key.like('city_gang_badge_%')).all()}

def furniture_rest(db,row,state,data,now):
    if not row.scene.startswith('home:'):raise ValueError('Войдите в квартиру')
    owner,home,room,host=c.scene_home(db,row.scene)
    if owner==row.user_id:host=state;room=state['homes'][home]
    placed=next((p for p in room['layout'] if p['id']==data.get('placed')),None)
    if placed is None:raise ValueError('Предмет не найден')
    owned=next((v for v in host['furniture'] if v['id']==placed['id']),None)
    item=c.ITEMS.get(owned['item']) if owned else None
    if not item or item['id'] not in ('bed','chair','sofa','stool'):raise ValueError('На этот предмет нельзя сесть или лечь')
    w,h=c.dimensions(item,placed['rotation']);x,y=placed['x']+w/2,placed['y']+h/2
    if math.hypot(row.x-x,row.y-y)>3:raise ValueError('Подойдите к мебели')
    same=state.get('rest',{}).get('placed')==placed['id'] and state.get('rest',{}).get('scene')==row.scene
    row.x,row.y=x,y;row.angle=placed['rotation']*math.pi/2
    state['pose']='sleep' if item['id']=='bed' else 'sit'
    if not same:state['rest']={'kind':'bed' if item['id']=='bed' else 'seat','scene':row.scene,'placed':placed['id'],'x':x,'y':y,'rotation':placed['rotation'],'at':now,'return':[placed['x']+w/2,min(c.ITEMS[home]['h']-.5,placed['y']+h+.4)]}

def recover(db,row,state,now):
    state.setdefault('energy',100)
    rest=state.get('rest')
    if not rest:return
    valid=row.scene==rest['scene'] and math.hypot(row.x-rest['x'],row.y-rest['y'])<.05
    if valid and rest['kind']!='bench':
        try:
            owner,home,room,host=c.scene_home(db,row.scene)
            if owner==row.user_id:room=state['homes'][home]
            p=next((p for p in room['layout'] if p['id']==rest['placed']),None)
            owned=next((v for v in (state if owner==row.user_id else host)['furniture'] if v['id']==rest['placed']),None)
            item=c.ITEMS[owned['item']] if owned else None
            if p and item:
                w,h=c.dimensions(item,p['rotation']);valid=p['rotation']==rest['rotation'] and math.hypot(p['x']+w/2-rest['x'],p['y']+h/2-rest['y'])<.01
            else:valid=False
        except (ValueError,KeyError):valid=False
    if not valid:state.pop('rest',None);state.pop('pose',None);return
    minutes=max(0,int((now-rest['at'])//60))
    if minutes:
        if rest['kind']=='bench':state['health']=min(100,state.get('health',100)+5*minutes)
        elif rest['kind']=='bed':state['energy']=min(100,state['energy']+10*minutes)
        rest['at']+=minutes*60

def wake(db,row,state):
    rest=state.pop('rest',None);state.pop('pose',None)
    if rest and rest.get('return'):
        x,y=rest['return']
        # Search the nearest empty tile; do not strand a player inside furniture.
        owner,home,room,host=c.scene_home(db,row.scene)
        if owner==row.user_id:room=state['homes'][home];host=state
        def clear(a,b):
            if not .3<a<c.ITEMS[home]['w']-.3 or not .3<b<c.ITEMS[home]['h']-.3:return False
            for p in room['layout']:
                item=c.ITEMS[next(v['item'] for v in host['furniture'] if v['id']==p['id'])]
                if item.get('small') or item.get('rug'):continue
                w,h=c.dimensions(item,p['rotation'])
                if p['x']-.2<a<p['x']+w+.2 and p['y']-.2<b<p['y']+h+.2:return False
            return True
        points=[(x,y)]+[(i+.5,j+.5) for i in range(c.ITEMS[home]['w']) for j in range(c.ITEMS[home]['h'])]
        choices=[p for p in points if clear(*p)]
        if choices:row.x,row.y=min(choices,key=lambda p:math.hypot(p[0]-rest['x'],p[1]-rest['y']))

def action(db,row,state,data,now):
    name=data['action']
    if name=='council_enter':
        if not c.is_admin(db,row.user_id):raise PermissionError('В SCM Центр входят только администраторы и суперадминистраторы')
        if row.driving:raise ValueError('Припаркуйте машину и выйдите')
        if not c.near(row,door(),130):raise ValueError('Подойдите ко входу в SCM Центр')
        state.pop('pose',None);state.pop('rest',None);state['combat_mode']='free';state.pop('_move_credit',None);row.scene='council';row.x,row.y=ROOM['exit'];row.moved=now
    elif name=='vending_buy':
        if row.scene!='council' or not c.is_admin(db,row.user_id):raise PermissionError('Автоматы доступны в SCM Центре')
        machine=next((m for m in ROOM['machines'] if m['id']==data.get('machine')),None)
        if not machine or math.hypot(row.x-machine['x'],row.y-machine['y'])>2:raise ValueError('Подойдите к автомату')
        price=c.price_for(db,'coffee') if machine['id']=='coffee' else c.price_for(db,machine['item'])
        if data.get('expected_price')!=price:raise c.Conflict('Цена изменилась. Подтвердите покупку')
        if machine['id']=='coffee' and state.get('energy',100)>=100:raise ValueError('Энергия уже полная')
        c.spend(db,row.user_id,price,'vending_'+machine['id'])
        if machine['id']=='coffee':state['energy']=min(100,state.get('energy',100)+20)
        else:pack=state.setdefault('consumables',{});pack[machine['item']]=pack.get(machine['item'],0)+1
    elif name=='furniture_rest':furniture_rest(db,row,state,data,now)
    elif name=='stand':wake(db,row,state)
    elif name=='gang_badge':
        if not c.is_super(row.user_id):raise PermissionError('Только для суперадминистраторов')
        if type(data.get('gang')) is not int or not db.get(c.CityGang,data['gang']):raise ValueError('Группировка не найдена')
        set_badge(db,data['gang'],data)
