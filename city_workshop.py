"""Owned-car workshop visits, quotes and recoverable repair jobs."""
import math

ROOM={'venue':'repair','workshop':True,'title':'SCM MOTORS · РЕМОНТНЫЕ БОКСЫ','w':24,'h':20,'exit':[12,18.5],
      'ceiling':115,'machines':[],'solids':[{'x':0,'y':0,'w':24,'h':2},{'x':0,'y':2,'w':1,'h':16},{'x':23,'y':2,'w':1,'h':16}],
      'bays':[4.5,12,19.5],'floorColor':'#5d6665','wallColor':'#718086'}

def gates(building):return [(building['x']+building['w']*f,building['y']+building['h']) for f in (.2,.5,.8)]

def enter(c,db,row,state,now):
    if row.scene!='city' or not row.driving or row.driving not in state.get('cars',[]):raise ValueError('Подъедьте на своей машине к воротам SCM Motors')
    b=next(b for b in c.LANDMARKS if b['kind']=='repair');ports=gates(b)
    candidates=sorted(range(3),key=lambda i:math.hypot(row.x-ports[i][0],row.y-ports[i][1]-55))
    bay=candidates[0];x,y=ports[bay]
    if not y+20<=row.y<=y+115 or abs(row.x-x)>48:raise ValueError('Остановитесь перед свободным ремонтным боксом')
    if abs(math.atan2(math.sin(row.angle+math.pi/2),math.cos(row.angle+math.pi/2)))>math.pi/3:raise ValueError('Разверните машину передом к воротам')
    # One transaction lock serializes occupancy selection across all three bays.
    if db.get_bind().dialect.name=='postgresql':c.lock_user(db,9223372036854775000)
    for p in db.query(c.CityPlayer).filter(c.CityPlayer.scene.like('workshop:%'),c.CityPlayer.user_id!=row.user_id,c.CityPlayer.seen>=now-120).all():
        import json
        other=json.loads(p.state).get('workshop',{})
        if other.get('bay')==bay:raise ValueError('Этот бокс занят. Подъедьте к соседним воротам')
    state['workshop']={'bay':bay,'item':row.driving,'entered':now,'return':[x,y+70,-math.pi/2]}
    state.pop('_move_credit',None);state.pop('rest',None);state.pop('pose',None);state['combat_mode']='free'
    row.scene='workshop:'+str(row.user_id);row.x,row.y=ROOM['bays'][bay],8;row.angle=-math.pi/2;row.moved=now

def tick(c,db,row,state,now):
    visit=state.get('workshop',{});job=visit.get('job')
    if job and now>=job['until']:
        item=visit['item']
        if item in state.get('cars',[]):
            c.set_condition(db,row.user_id,item,100)
            ballistic=db.get(c.world.WorldVehicle,(row.user_id,item))
            if ballistic:ballistic.hp=300
        visit.pop('job',None);visit['completed']=now

def repair(c,db,row,state,data,now):
    visit=state.get('workshop',{})
    if row.scene!='workshop:'+str(row.user_id) or not row.driving or visit.get('item')!=row.driving:raise ValueError('Для ремонта заезжайте в бокс SCM Motors')
    if visit.get('job'):raise ValueError('Ремонт уже выполняется')
    if math.hypot(row.x-ROOM['bays'][visit['bay']],row.y-8)>1:raise ValueError('Машина должна стоять на ремонтной площадке')
    missing=100-c.condition_for(db,row.user_id,row.driving);cost=missing*c.price_for(db,'repair')
    if not missing:raise ValueError('Ремонт не требуется')
    if data.get('expected_amount')!=cost:raise c.Conflict('Стоимость ремонта изменилась. Подтвердите новую сумму')
    c.spend(db,row.user_id,cost,'repair');visit['job']={'until':now+4,'cost':cost,'from':100-missing}
    return -cost

def leave(c,db,row,state,now):
    visit=state.get('workshop',{})
    if row.scene!='workshop:'+str(row.user_id) or not row.driving or visit.get('item')!=row.driving:raise ValueError('Вы не в своём ремонтном боксе')
    if visit.get('job'):raise ValueError('Дождитесь окончания ремонта')
    point=visit['return'];x,y,angle=point
    # Stay outside the workshop footprint and avoid materializing in street traffic.
    from types import SimpleNamespace
    obstacles=c.vehicle_obstacles(db,SimpleNamespace(x=x,y=y,user_id=row.user_id,driving=row.driving),now)
    chosen=next(((x+dx,y+dy) for dx,dy in [(0,0),(0,65),(-55,35),(55,35),(0,90)] if c.city_free(x+dx,y+dy) and not any(c.overlaps_vehicle(x+dx,y+dy,v,19) for v in obstacles if not(v['owner']==row.user_id and v['item']==row.driving))),None)
    if not chosen:raise ValueError('Выезд занят машиной. Подождите немного')
    row.scene='city';row.x,row.y=chosen;row.angle=angle;row.moved=now
    vehicle=db.query(c.CityVehicle).filter_by(owner_id=row.user_id,item=row.driving).first()
    if vehicle:vehicle.x,vehicle.y,vehicle.angle=row.x,row.y,row.angle
    state.pop('workshop',None);state.pop('_move_credit',None)
