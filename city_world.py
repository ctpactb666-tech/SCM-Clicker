"""Server-owned ambient population, traffic signals, ballistics and police for SCM City."""
import bisect
import hashlib
import json
import math
import re
from sqlalchemy import Column, Integer, BigInteger, Float, String, Text, or_, and_
import city as c

SIGNALS=[{'x':x,'y':y} for y in (465,985) for x in (610,1190,1770,2350)]
PEDESTRIANS=[
 {'id':'walker_1','name':'Антон','speed':24,'phase':0,'route':[[535,390],[1265,390],[1265,540],[535,540]],'gender':'male','outfit':'mens_shirt_blue'},
 {'id':'walker_2','name':'Мария','speed':23,'phase':370,'route':[[1695,390],[2425,390],[2425,540],[1695,540]],'gender':'female','outfit':'womens_dress_red'},
 {'id':'walker_3','name':'Денис','speed':25,'phase':750,'route':[[1115,910],[2425,910],[2425,1060],[1115,1060]],'gender':'male','outfit':'mens_street'},
 {'id':'walker_4','name':'Алина','speed':22,'phase':150,'route':[[1290,1176],[2265,1176],[2265,1900],[1290,1900]],'gender':'female','outfit':'womens_shirt_green'},
 {'id':'walker_5','name':'Михаил','speed':23,'phase':1500,'route':[[1290,1900],[2265,1900],[2265,1176],[1290,1176]],'gender':'male','outfit':'mens_red_shorts'},
 {'id':'walker_6','name':'Ольга','speed':24,'phase':1100,'route':[[535,540],[1265,540],[1265,390],[535,390]],'gender':'female','outfit':'womens_tshirt_purple'},
 {'id':'officer_1','name':'Полиция','speed':25,'phase':100,'route':[[1115,910],[2425,910],[2425,1060],[1115,1060]],'gender':'male','outfit':'mens_suit','police':True},
]
NPCS={n['id']:n for n in PEDESTRIANS}

class WorldNpc(c.Base):
    __tablename__='scm_city_world_npcs'
    id=Column(String(40),primary_key=True)
    state=Column(Text,nullable=False,default='{}')

class WorldVehicle(c.Base):
    __tablename__='scm_city_world_vehicle'
    owner=Column(BigInteger,primary_key=True,autoincrement=False)
    item=Column(String(40),primary_key=True)
    hp=Column(Integer,nullable=False,default=300)
    wreck_until=Column(Float,nullable=False,default=0)
    respawn_at=Column(Float,nullable=False,default=0)
    x=Column(Float,nullable=False,default=0)
    y=Column(Float,nullable=False,default=0)
    angle=Column(Float,nullable=False,default=0)

class WorldDrop(c.Base):
    __tablename__='scm_city_world_drops'
    id=Column(Integer,primary_key=True)
    x=Column(Float,nullable=False)
    y=Column(Float,nullable=False)
    amount=Column(Integer,nullable=False)
    expires=Column(Float,nullable=False,index=True)
    claimed_by=Column(BigInteger,nullable=True)


def green(now,axis):
    phase=now%36
    return phase<4 if axis=='ns' else 12<=phase<16 if axis=='ew' else 24<=phase<29


def wait_green(now,axis):
    if green(now,axis):return 0
    start={'ns':0,'ew':12,'ped':24}[axis]
    return (start-now%36)%36


def geometry(entity):
    route=entity['route'];lengths=[math.hypot(route[(i+1)%len(route)][0]-p[0],route[(i+1)%len(route)][1]-p[1]) for i,p in enumerate(route)]
    sums=[0]
    for length in lengths:sums.append(sums[-1]+length)
    return lengths,sums


def stops_for(entity):
    route=entity['route'];lengths,sums=geometry(entity);stops=[];ped='id' in entity
    for i,(a,b) in enumerate(zip(route,route[1:]+route[:1])):
        dx,dy=b[0]-a[0],b[1]-a[1]
        if abs(dx)>150 and abs(dy)<.01:
            direction=1 if dx>0 else -1
            for signal in SIGNALS:
                if (abs(abs(a[1]-signal['y'])-75)<2 if ped else abs(a[1]-signal['y'])<40):
                    line=signal['x']-direction*(70 if ped else 120);t=(line-a[0])/dx
                    if 0<t<1:stops.append({'distance':sums[i]+lengths[i]*t,'axis':'ped' if ped else 'ew'})
        elif abs(dy)>100 and abs(dx)<.01:
            direction=1 if dy>0 else -1
            for signal in SIGNALS:
                if (abs(abs(a[0]-signal['x'])-75)<2 if ped else abs(a[0]-signal['x'])<40):
                    line=signal['y']-direction*(70 if ped else 120);t=(line-a[1])/dy
                    if 0<t<1:stops.append({'distance':sums[i]+lengths[i]*t,'axis':'ped' if ped else 'ns'})
    return sorted(stops,key=lambda s:s['distance'])


TRAFFIC_ACCELERATION = 23.0
TRAFFIC_DECELERATION = 38.0


def traffic_leg(distance, speed, start_at_rest, end_at_rest):
    """Return duration and constant-acceleration segments in map units."""
    if not (start_at_rest or end_at_rest):
        return [(distance / speed, speed, 0.)]
    rate = (TRAFFIC_ACCELERATION if start_at_rest else 0) + (TRAFFIC_DECELERATION if end_at_rest else 0)
    if start_at_rest and end_at_rest:
        rate = 1 / (1 / TRAFFIC_ACCELERATION + 1 / TRAFFIC_DECELERATION)
    peak = min(speed, math.sqrt(2 * distance * rate))
    rise = peak / TRAFFIC_ACCELERATION if start_at_rest else 0.
    fall = peak / TRAFFIC_DECELERATION if end_at_rest else 0.
    coast = max(0., distance - peak * (rise + fall) / 2) / peak
    return [(duration, initial, acceleration) for duration, initial, acceleration in (
        (rise, 0., TRAFFIC_ACCELERATION), (coast, peak, 0.),
        (fall, peak, -TRAFFIC_DECELERATION),
    ) if duration > 1e-9]


def append_motion(schedule, start, duration, progress, speed=0., acceleration=0.):
    schedule['starts'].append(start)
    schedule['events'].append((start, start + duration, progress, speed, acceleration))


def route_pose(route, lengths, sums, progress):
    distance = progress % sums[-1]
    index = min(len(lengths)-1, max(0, bisect.bisect_right(sums, distance)-1))
    start, end = route[index], route[(index+1)%len(route)]
    dx, dy = end[0]-start[0], end[1]-start[1]
    fraction = (distance-sums[index])/max(.000001,lengths[index])
    return {'x':start[0]+dx*fraction,'y':start[1]+dy*fraction,
            'angle':math.atan2(dy,dx),'progress':distance}


_geometry={};_timelines={}
def motion(entity,now,anchor=None):
    """Analytic travel/wait intervals, cached per day; no per-frame global DB writes."""
    if entity.get('service_cycle'):
        cycle=entity['service_cycle'];phase=now%cycle;start=now-phase+4
        if phase<4 or phase>=entity.get('active_until',90):
            return {'x':entity['route'][0][0],'y':entity['route'][0][1],'angle':math.pi/2,'progress':0,'walking':0,'active':False}
        spawn={'x':entity['route'][0][0],'y':entity['route'][0][1],'angle':math.pi/2,'progress':0,'at':start,'until':start}
        pose=motion({k:v for k,v in entity.items() if k!='service_cycle'},now,anchor if anchor and anchor['at']>=start else spawn)
        return {**pose,'active':True}
    key=entity.get('id',entity.get('item'));g=_geometry.get(key)
    if g is None:
        lengths,sums=geometry(entity);g=(lengths,sums,[s['distance'] for s in entity['stops']]);_geometry[key]=g
    if anchor and now<anchor['at']:anchor=None
    if anchor and now<anchor['until'] and 'queue_speed' in anchor:
        speed = anchor['queue_speed']
        duration = anchor['queue_duration']
        delta = min(duration, now-anchor['at'])
        fraction = delta/duration if duration else 1.
        travelled = speed*delta*(1-fraction/2)
        walking = speed*(1-fraction)
        pose = route_pose(entity['route'], *g[:2], anchor['queue_progress']+travelled)
        return {**pose,'stopped':walking<=.001,'walking':walking,'braking':True}
    if anchor and now<anchor['until']:
        return {k:anchor[k] for k in ('x','y','angle','progress')}|{'stopped':True,'walking':0,'braking':True,'crash_until':anchor['until']}
    lengths,sums,stop_distances=g;total=sums[-1];day=math.floor(now/86400);elapsed=now-day*86400;cache_key=(key,day,anchor['until'] if anchor else None)
    schedule=_timelines.get(cache_key)
    if schedule is None:
        schedule={'starts':[],'events':[],'time':anchor['until']-day*86400 if anchor else 0.,'progress':anchor['progress'] if anchor else float(entity['phase'])%total,'from_rest':bool(anchor)};_timelines[cache_key]=schedule
        if anchor:
            current=next((s for s in entity['stops'] if abs(s['distance']-anchor['progress']%total)<.001),None)
            wait=wait_green(anchor['until'],current['axis']) if current else 0
            if wait:
                start=schedule['time'];progress=schedule['progress']
                append_motion(schedule,start,wait,progress);schedule['time']+=wait
            if current:schedule['progress']+=1e-4
        while len(_timelines)>64:_timelines.pop(next(iter(_timelines)))
    while schedule['time']<=elapsed+.01:
        t=schedule['time'];progress=schedule['progress']
        if stop_distances:
            index=bisect.bisect_right(stop_distances,progress%total+1e-5)
            stop=entity['stops'][index%len(stop_distances)];destination=math.floor(progress/total)*total+stop['distance']+(total if index==len(stop_distances) else 0)
        else:stop=None;destination=progress+total
        length=destination-progress
        vehicle='item' in entity
        from_rest=vehicle and schedule['from_rest']
        segments=traffic_leg(length,entity['speed'],from_rest,False)
        arrival=t+sum(duration for duration,_,_ in segments)
        should_brake=bool(vehicle and stop and wait_green(arrival+day*86400,stop['axis']))
        if should_brake:
            segments=traffic_leg(length,entity['speed'],from_rest,True)
        for duration,speed,acceleration in segments:
            append_motion(schedule,t,duration,progress,speed,acceleration)
            progress+=speed*duration+.5*acceleration*duration**2
            t+=duration
        wait=wait_green(t+day*86400,stop['axis']) if stop else 0
        if wait>1e-7:
            append_motion(schedule,t,wait,destination)
        schedule['time']=t+wait
        schedule['progress']=destination+1e-4
        schedule['from_rest']=should_brake or wait>1e-7

    index=max(0,bisect.bisect_right(schedule['starts'],elapsed)-1)
    start,end,origin,speed,acceleration=schedule['events'][index]
    delta=min(end-start,max(0.,elapsed-start))
    progress=origin+speed*delta+.5*acceleration*delta**2
    walking=max(0.,speed+acceleration*delta)
    stopped=speed==0 and acceleration==0
    return {**route_pose(entity['route'],lengths,sums,progress),
            'stopped':stopped,'walking':walking,'braking':acceleration<0 or stopped}


TRAFFIC_PREVIEW_STEP = .25
TRAFFIC_PREVIEW_COUNT = 12


def traffic_preview(entity, now, anchor):
    frames = []
    for index in range(1, TRAFFIC_PREVIEW_COUNT + 1):
        pose = motion(entity, now + index * TRAFFIC_PREVIEW_STEP, anchor)
        if not pose.get('active', True):
            break
        frames.append([round(pose['progress'], 4), round(pose['walking'], 3), int(pose.get('braking', False))])
    return frames


def traffic_anchors(db):
    return {r.id[4:]:json.loads(r.state) for r in db.query(WorldNpc).filter(WorldNpc.id.like('car:%')).all()}


def write_traffic_anchor(db, item, anchor, *, previous=None, preserve_concurrent=False):
    if db.get_bind().dialect.name=='postgresql':
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    value=c.encode(anchor)
    table=WorldNpc.__table__
    statement=insert(table).values(id='car:'+item,state=value)
    if preserve_concurrent and previous is None:
        statement=statement.on_conflict_do_nothing(index_elements=['id'])
    else:
        condition=table.c.state==c.encode(previous) if preserve_concurrent else None
        statement=statement.on_conflict_do_update(index_elements=['id'],set_={'state':value},where=condition)
    return db.execute(statement).rowcount == 1


def pause_car(db,car,now):
    if not car['item'].startswith('traffic_'):return
    write_traffic_anchor(db,car['item'],{**{k:car[k] for k in ('x','y','angle','progress')},'at':now,'until':now+1.2})


def blocking_distance(pose, obstacles, limit, item=None):
    cx, cy = math.cos(pose['angle']), math.sin(pose['angle'])
    nearest = None
    for obstacle in obstacles:
        lead = obstacle.get('traffic_lead')
        if lead and (lead == item or math.cos(obstacle['angle']-pose['angle']) < .8):
            continue
        dx, dy = obstacle['x']-pose['x'], obstacle['y']-pose['y']
        along = dx*cx + dy*cy
        side = abs(dy*cx - dx*cy)
        if 0 < along <= limit and side < 27 and (nearest is None or along < nearest):
            nearest = along
    return nearest


def queue_stop(entity, pose, ahead, now):
    speed=pose['walking']
    lengths,sums=geometry(entity)
    # Keep the vehicle on its route and stop short of the blocker.
    distance=min(speed**2/(2*TRAFFIC_DECELERATION),max(0.,ahead-72.))
    position=route_pose(entity['route'],lengths,sums,pose['progress']+distance)
    dx,dy=position['x']-pose['x'],position['y']-pose['y']
    if distance and dx*math.cos(pose['angle'])+dy*math.sin(pose['angle'])<distance*.8:
        return None
    duration=2*distance/speed if speed else 0.
    return {**position,'queue_progress':pose['progress'],'queue_speed':speed,
            'queue_duration':duration,'at':now,'until':now+duration+2.8}


def update_traffic_queues(db, now, obstacles, hidden_items=()):
    if db.get_bind().dialect.name=='postgresql' and not db.execute(
        c.text('SELECT pg_try_advisory_xact_lock(:traffic)'),
        {'traffic':-734906},
    ).scalar():
        return traffic_anchors(db)

    anchors=traffic_anchors(db)
    blockers=list(obstacles)
    pending=[]
    active_queues=[]
    for entity in c.TRAFFIC:
        item=entity['item']
        if item in hidden_items:
            continue
        anchor=anchors.get(item)
        if anchor and now < anchor['at']:
            continue
        pose=motion(entity,now,anchor)
        if not pose.get('active',True):
            continue
        if anchor and now < anchor['until']:
            if 'queue_speed' in anchor:
                blockers.append({**anchor,'traffic_lead':item})
                active_queues.append((item,anchor))
            elif pose['stopped']:
                blockers.append({**pose,'traffic_lead':item})
            continue
        if pose['stopped']:
            blockers.append({**pose,'traffic_lead':item})
        pending.append((entity,pose,anchor))

    # Propagate a new stop backwards through the line, independent of route order.
    while pending and blockers:
        remaining=[]
        added=False
        for entity,pose,previous in pending:
            item=entity['item']
            speed=pose['walking']
            ahead=blocking_distance(pose,blockers,128+speed*.6,item)
            if ahead is None:
                remaining.append((entity,pose,previous))
                continue
            if speed<=.001 and ahead>100:
                continue
            stop=queue_stop(entity,pose,ahead,now)
            if stop and write_traffic_anchor(db,item,stop,previous=previous,preserve_concurrent=True):
                blockers.append({**stop,'traffic_lead':item})
                anchors[item]=stop
                added=True
        if not added:
            break
        pending=remaining

    for item,anchor in active_queues:
        # A real blocker must still be ahead when the wait is renewed.
        if anchor['until']-now<=2.25 and blocking_distance(anchor,blockers,100,item) is not None:
            hold={**anchor,'until':now+2.8}
            if write_traffic_anchor(db,item,hold,previous=anchor,preserve_concurrent=True):
                anchors[item]=hold
    return anchors


def initialize():
    if not any(b.get('kind')=='police' for b in c.LANDMARKS):
        station={'x':2420,'y':2390,'w':400,'h':100,'name':'ПОЛИЦИЯ • SCM','color':'#597887','kind':'police'}
        cover={'x':100,'y':2390,'w':170,'h':22,'name':'ТИХИЙ ДВОР','kind':'cover','color':'#778376'}
        c.LANDMARKS.extend([station,cover]);c.BUILDINGS.extend([station,cover]);c.ROADS[:]=c.road_map()
        c.PARKING.extend({'x':x,'y':2325,'w':70,'h':40} for x in [2440,2530,2620])
        c.SCENERY_CARS.append({'owner':0,'item':'police_parked','model':'police','x':2475,'y':2345,'angle':0,'color':'#d3d9d3'})
        c.SCENERY_CARS.append({'owner':0,'item':'police_parked_2','model':'police','x':2655,'y':2345,'angle':0,'color':'#c5d2d7'})
        c.TRAFFIC.append({'owner':0,'item':'traffic_police','model':'police','color':'#d3d9d3','speed':40,'phase':700,'route':c.rounded_route([[1166,1009],[2374,1009],[2374,441],[1166,441]])})
    for entity in [*c.TRAFFIC,*PEDESTRIANS]:entity['stops']=stops_for(entity)


def clear_line(a,b):
    length=math.hypot(b[0]-a[0],b[1]-a[1]);steps=max(1,math.ceil(length/8))
    return all(c.city_free(a[0]+(b[0]-a[0])*i/steps,a[1]+(b[1]-a[1])*i/steps) for i in range(1,steps+1))


def npc_view(db,now):
    saved={r.id:json.loads(r.state) for r in db.query(WorldNpc).all()};result=[]
    for entity in PEDESTRIANS:
        state=saved.get(entity['id'],{});pose=motion(entity,now)
        if state.get('respawn_at',0)>now:
            if state.get('dead_until',0)<=now:continue
            pose={**state['death_pose'],'dead':True,'remaining_ms':round((state['dead_until']-now)*1000)}
        result.append({**entity,**pose,'health':(100 if state.get('dead_until') and state.get('respawn_at',0)<=now else state.get('hp',300)/3),'appearance':{'gender':entity['gender'],'outfit':entity['outfit']}})
    return result


def crime(db,row,state,kind,now,exclude=None):
    witnesses=[n for n in npc_view(db,now) if n['id']!=exclude and not n.get('dead') and math.hypot(n['x']-row.x,n['y']-row.y)<420 and clear_line((row.x,row.y),(n['x'],n['y']))]
    if not witnesses:return
    wanted=state.setdefault('wanted',{});level=wanted.get('level',0)
    if kind in ('murder','explosion'):level=min(5,max(1,level+1 if wanted.get('last_major') else level));wanted['last_major']=now
    else:level=max(1,level)
    state['wanted']={**wanted,'level':level,'last_seen':now,'expires':now+[0,30,60,120,210,300][level]}


def charge_fine(db,row,state,amount,reason,now):
    paid=min(amount,max(0,c._wallet_read(db,row.user_id)))
    if paid:c.spend(db,row.user_id,paid,reason)
    state['crime_debt']=state.get('crime_debt',0)+amount-paid
    state['police_notice']={'amount':amount,'paid':paid,'at':now,'reason':reason}


def restore_vehicle(db,row,state,data,now):
    item=data.get('item');record=db.get(WorldVehicle,(row.user_id,item))
    if item not in state['cars'] or record is None or record.hp>0:raise ValueError('Этот автомобиль не требует восстановления')
    price=c.price_for(db,'repair')*100
    if data.get('expected_amount')!=price:raise c.Conflict('Цена восстановления изменилась')
    c.spend(db,row.user_id,price,'wreck_restore');record.hp=300;record.wreck_until=0;record.respawn_at=0;c.set_condition(db,row.user_id,item,100)


def vehicle_target(db,owner,item,now):
    if owner!=0 and item not in c.ITEMS:raise ValueError('Неизвестный автомобиль')
    if owner==0:
        car=next((v for v in [*c.SCENERY_CARS,*c.traffic_at(now,db)] if v['item']==item),None)
    else:
        player=db.get(c.CityPlayer,owner);car=None
        if player:
            state=json.loads(player.state)
            if player.driving==item and player.scene=='city':car={'owner':owner,'item':item,'x':player.x,'y':player.y,'angle':player.angle,'color':state.get('car_colors',{}).get(item,c.ITEMS[item]['color'])}
            elif item in state.get('cars',[]) and item not in state.get('garaged',[]):
                vehicle=db.get(c.CityVehicle,(owner,item));held=c.parking_record(db,owner,item)
                if vehicle and (not held or held.deadline>now):car={'owner':owner,'item':item,'x':vehicle.x,'y':vehicle.y,'angle':vehicle.angle,'color':state.get('car_colors',{}).get(item,c.ITEMS[item]['color'])}
    if car is None:raise ValueError('Машина уже недоступна')
    record=db.get(WorldVehicle,(owner,item))
    if record and record.hp<=0:
        if owner==0 and record.respawn_at<=now:record.hp=300;record.wreck_until=0;c.set_condition(db,owner,item,100)
        else:raise ValueError('Машина уже уничтожена')
    return car


MAGAZINES={'pistol':(7,2.),'rifle':(30,6.)}


def refresh_magazines(state,now):
    loaded=state.setdefault('magazines',{});reloads=state.setdefault('reload_until',{})
    for mode in state.get('weapons',[]):
        if mode not in MAGAZINES:continue
        capacity,delay=MAGAZINES[mode];ammo=state.get('ammo',{}).get(mode,0)
        if mode not in loaded:loaded[mode]=min(capacity,ammo)
        if reloads.get(mode,0) and now>=reloads[mode]:
            state.setdefault('_weapon_ready_at',{})[mode]=reloads[mode];loaded[mode]=min(capacity,ammo);reloads.pop(mode,None)
        loaded[mode]=min(loaded[mode],ammo)
        if loaded[mode]==0 and ammo>0 and not reloads.get(mode):reloads[mode]=now+delay


def weapon_ready(state,mode,now):
    refresh_magazines(state,now)
    if state.get('ammo',{}).get(mode,0)<=0:raise ValueError('Патроны закончились')
    if state.get('reload_until',{}).get(mode,0)>now:raise ValueError('Идёт перезарядка')


def consume_ammo(state,mode,now):
    weapon_ready(state,mode,now);state['ammo'][mode]-=1;state['magazines'][mode]-=1
    if state['magazines'][mode]==0 and state['ammo'][mode]>0:state['reload_until'][mode]=now+MAGAZINES[mode][1]


def fire_batch(db,row,state,data,now):
    """Catch up bounded, already pressed shots without exceeding server fire rate."""
    shots=data.get('shots');mode=data.get('weapon')
    if mode not in MAGAZINES or mode!=state.get('combat_mode'):raise ValueError('Оружие изменено')
    if not isinstance(shots,list) or not 1<=len(shots)<=10 or any(not isinstance(v,dict) for v in shots):raise ValueError('Некорректная очередь выстрелов')
    weapon_ready(state,mode,now);delay=c.ITEMS[mode]['cooldown']
    earliest=max(state.get('last_attack',now-delay)+delay,state.get('_weapon_ready_at',{}).get(mode,0))
    count=min(len(shots),state['magazines'][mode],max(0,math.floor((now-earliest+1e-6)/delay)+1))
    accepted=0;events=[]
    for index in range(count):
        shot=shots[index];at=now-(count-1-index)*delay
        # Position and weapon come from the validated player, never from each shot.
        previous=state.get('attack_seq',0)
        try:
            if shot.get('target_kind') in ('air','npc','vehicle'):attack(db,row,state,shot,at)
            else:c.combat_attack(db,row,state,shot,at)
        except ValueError:
            # A target can leave or die earlier in this same burst. The remaining
            # bullets still fly, with the same ammo/rate/protection checks.
            if 'aim' in shot or state.get('attack_seq',0)!=previous or shot.get('target_kind')=='air':raise
            attack(db,row,state,{'target_kind':'air','angle':shot.get('angle',row.angle)},at)
        accepted+=1
        if state.get('combat_event'):events.append(dict(state['combat_event']))
    state['fire_events']=events
    state['fire_result']={'key':data['request_key'],'accepted':accepted}


def aimed_attack(db,row,state,data,now):
    import city_ballistics as ballistics
    mode=state.get('combat_mode','free')
    if mode not in ('pistol','rifle'):raise ValueError('Прицел доступен для огнестрельного оружия')
    yaw,pitch,ray=ballistics.direction(data['aim']);reach=c.ITEMS[mode]['range'];origin=(row.x,row.y,(21 if state.get('pose')=='sit' else ballistics.EYE_HEIGHT)+ballistics.ground_at(c.BUILDINGS,row.x,row.y))
    candidates=[('npc',n) for n in npc_view(db,now) if not n.get('dead')]
    candidates.extend(('npc',n) for n in snapshot(db,row,state,now).get('police',[]))
    for p in db.query(c.CityPlayer).filter(c.CityPlayer.scene=='city',c.CityPlayer.seen>=now-10).all():
        if p.user_id==row.user_id or p.driving:continue
        other=json.loads(p.state)
        if other.get('interior') or other.get('protected_until',0)>now or not c.allowed(db,p.user_id):continue
        candidates.append(('player',{'uid':p.user_id,'x':p.x,'y':p.y,'pose':other.get('pose')}))
    candidates.extend(('vehicle',v) for v in [*c.SCENERY_CARS,*c.traffic_at(now,db)])
    candidates.extend(('vehicle',{'owner':v.owner_id,'item':v.item,'model':v.item,'x':v.x,'y':v.y,'angle':v.angle}) for v,p in db.query(c.CityVehicle,c.CityPlayer).join(c.CityPlayer,c.CityPlayer.user_id==c.CityVehicle.owner_id).all() if v.item not in json.loads(p.state).get('garaged',[]))
    candidates.extend(('vehicle',{'owner':p.user_id,'item':p.driving,'model':p.driving,'x':p.x,'y':p.y,'angle':p.angle}) for p in db.query(c.CityPlayer).filter(c.CityPlayer.driving!='',c.CityPlayer.scene=='city',c.CityPlayer.seen>=now-10).all() if p.user_id!=row.user_id)
    hits=[]
    for kind,target in candidates:
        result=ballistics.hit(origin,ray,{**target,'z':ballistics.ground_at(c.BUILDINGS,target['x'],target['y'])},reach,kind=='vehicle')
        if result and clear_line((row.x,row.y),(target['x'],target['y'])):hits.append((result[0],kind,target,result))
    clean={k:v for k,v in data.items() if k not in ('aim','target','npc','target_owner','item','_hit_zone','hit_zone')};clean['angle']=yaw
    row.angle=yaw
    if hits:
        _,kind,target,result=min(hits,key=lambda h:h[0]);zone=result[1];height=result[2]
        if kind=='player':
            db.query(c.CityPlayer).filter(c.CityPlayer.user_id==target['uid']).with_for_update().first()
            clean['target']=target['uid'];c.combat_attack(db,row,state,clean,now,hit_zone=zone,hit_height=height)
        else:
            clean['target_kind']=kind
            if kind=='npc':clean['npc']=target['id']
            else:clean.update(target_owner=target['owner'],item=target['item'])
            attack(db,row,state,clean,now,hit_zone=zone,hit_height=height)
    else:
        # An intentional sky/ground miss cannot fall back to the legacy 2D auto-hit.
        clean['target_kind']='air';attack(db,row,state,clean,now,hit_zone='miss',hit_height=max(0,origin[2]+ray[2]*reach),ray_miss=True)
    event=state.get('combat_event')
    if event:
        event.update(aim_yaw=yaw,aim_pitch=pitch,origin_z=origin[2])
        contact=ballistics.surface(origin,ray,c.BUILDINGS,reach) if not hits else None
        distance=min(hits,key=lambda h:h[0])[0] if hits else contact[0] if contact else reach
        event.update(tx=origin[0]+ray[0]*distance,ty=origin[1]+ray[1]*distance,tz=origin[2]+ray[2]*distance)
        if contact:event.update(surface=contact[1],normal=list(contact[2]))


def attack(db,row,state,data,now,hit_zone='body',hit_height=16,ray_miss=False):
    if 'aim' in data:return aimed_attack(db,row,state,data,now)
    kind=data.get('target_kind','air');mode=state.get('combat_mode','free')
    if row.scene!='city' or row.driving or state.get('interior') or state.get('protected_until',0)>now:raise ValueError('Сейчас нельзя атаковать')
    if (bout:=c.bout_view(db,row.user_id,now)) and bout['status']!='finished':raise ValueError('Сначала выйдите с ринга')
    if mode=='fists':reach,delay=58,.45
    elif mode in ('pistol','rifle') and mode in state.get('weapons',[]):
        reach,delay=c.ITEMS[mode]['range'],c.ITEMS[mode]['cooldown']
        weapon_ready(state,mode,now)
    else:raise ValueError('Выберите кулаки или своё оружие')
    if now-state.get('last_attack',0)+1e-6<delay:raise ValueError('Слишком рано для следующего выстрела')
    target=None
    if kind=='npc':
        ident=data.get('npc');target=next((n for n in npc_view(db,now) if n['id']==ident and not n.get('dead')),None)
        if not target and isinstance(ident,str):
            match=re.fullmatch(r'chase_(\d+)_(\d+)',ident)
            if match and 0<int(match[1])<2**63:
                host=db.get(c.CityPlayer,int(match[1]))
                if host and host.seen>=now-10:
                    host_state=state if host.user_id==row.user_id else json.loads(host.state);index=int(match[2]);guards=host_state.get('police',[])
                    if index<len(guards):target={**guards[index],'id':ident,'name':'Полиция','police':True,'chase':index,'host':host.user_id,'appearance':{'gender':'male','outfit':'mens_suit_blue'}}
        if not target:raise ValueError('Пешеход уже недоступен')
    elif kind=='vehicle':
        if mode=='fists':raise ValueError('Кулаками машину повредить нельзя')
        owner=data.get('target_owner');item=data.get('item')
        if type(owner) is not int or owner<0 or owner>=2**63 or not isinstance(item,str):raise ValueError('Выберите машину')
        target=vehicle_target(db,owner,item,now)
    elif kind!='air':raise ValueError('Неизвестная цель')
    if target:
        participant = target.get('owner') if kind == 'vehicle' else target.get('host') if kind == 'npc' else None
        if type(participant) is int and participant > 0:
            c.guard_city_accounts(db, participant)
        point=(target['x'],target['y'])
        if math.hypot(point[0]-row.x,point[1]-row.y)>reach:raise ValueError('Цель слишком далеко')
        if not clear_line((row.x,row.y),point):raise ValueError('Между вами препятствие')
        row.angle=math.atan2(point[1]-row.y,point[0]-row.x)
    else:
        if mode=='fists':raise ValueError('Для удара выберите пешехода рядом')
        angle=data.get('angle',row.angle)
        if type(angle) not in (int,float) or not math.isfinite(angle):raise ValueError('Некорректное направление')
        row.angle=angle%(2*math.pi);point=(row.x+math.cos(row.angle)*reach,row.y+math.sin(row.angle)*reach)
        for step in range(1,math.ceil(reach/8)+1):
            distance=min(reach,step*8);probe=(row.x+math.cos(row.angle)*distance,row.y+math.sin(row.angle)*distance)
            if not c.city_free(*probe):point=(row.x+math.cos(row.angle)*max(0,distance-8),row.y+math.sin(row.angle)*max(0,distance-8));break
        # A free shot hits the first authoritative target along its ray.
        candidates=[]
        for n in npc_view(db,now):
            if not n.get('dead'):candidates.append(('npc',n,11))
        cars=[*c.SCENERY_CARS,*c.traffic_at(now,db)]
        cars.extend({'owner':p.user_id,'item':p.driving,'x':p.x,'y':p.y,'angle':p.angle} for p in db.query(c.CityPlayer).filter(c.CityPlayer.driving!='',c.CityPlayer.scene=='city',c.CityPlayer.seen>=now-10).all())
        cars.extend({'owner':v.owner_id,'item':v.item,'x':v.x,'y':v.y,'angle':v.angle} for v,p in db.query(c.CityVehicle,c.CityPlayer).join(c.CityPlayer,c.CityPlayer.user_id==c.CityVehicle.owner_id).all() if p.driving!=v.item and v.item not in json.loads(p.state).get('garaged',[]))
        candidates.extend(('vehicle',v,25) for v in cars)
        hits=[]
        for typ,obj,radius in candidates:
            dx,dy=obj['x']-row.x,obj['y']-row.y;along=dx*math.cos(row.angle)+dy*math.sin(row.angle);across=abs(-dx*math.sin(row.angle)+dy*math.cos(row.angle))
            if 0<along<=reach and across<radius and clear_line((row.x,row.y),(obj['x'],obj['y'])):hits.append((along,typ,obj))
        if hits and not ray_miss:
            _,typ,obj=min(hits,key=lambda h:h[0]);forward={**data,'target_kind':typ,'angle':row.angle}
            if typ=='npc':forward['npc']=obj['id']
            else:forward.update(target_owner=obj['owner'],item=obj['item'])
            try:return attack(db,row,state,forward,now)
            except ValueError:pass
    if mode!='fists':consume_ammo(state,mode,now)
    state['last_attack']=now;seq=state.get('attack_seq',0)+1;state['attack_seq']=seq;damage=0;dead=False
    if kind=='npc' and 'chase' in target:
        host=db.get(c.CityPlayer,target['host']);host_state=state if host.user_id==row.user_id else json.loads(host.state);guard=host_state['police'][target['chase']];damage=(10 if mode=='fists' else 30 if mode=='pistol' else 60)*(1 if mode=='fists' else __import__('city_ballistics').multiplier(hit_zone));guard['hp']=max(0,guard.get('hp',300)-damage);dead=guard['hp']==0
        if dead:
            db.add(c.CityDeath(x=target['x'],y=target['y'],appearance=c.encode(target['appearance']),expires=now+10));host_state['police'].pop(target['chase']);wanted=state.setdefault('wanted',{});wanted['level']=min(5,max(1,wanted.get('level',0)+1));wanted['expires']=now+[0,30,60,120,210,300][wanted['level']]
            if mode!='fists':charge_fine(db,row,state,500,'murder_fine',now)
        if host.user_id!=row.user_id:host.state=c.encode(host_state)
        damage/=3
    elif kind=='npc':
        saved=db.get(WorldNpc,target['id'])
        if saved is None:saved=WorldNpc(id=target['id'],state='{}');db.add(saved)
        npc=json.loads(saved.state)
        if npc.get('respawn_at',0)<=now and npc.get('dead_until'):npc={'round':npc.get('round',0)}
        damage=(10 if mode=='fists' else 30 if mode=='pistol' else 60)*(1 if mode=='fists' else __import__('city_ballistics').multiplier(hit_zone));npc['hp']=max(0,npc.get('hp',300)-damage);dead=npc['hp']==0
        if dead:
            npc.update(dead_until=now+10,respawn_at=now+60,death_pose={k:target[k] for k in ['x','y','angle']},round=npc.get('round',0)+1)
            seed=int(hashlib.sha256((target['id']+':'+str(npc['round'])).encode()).hexdigest()[:8],16)
            if seed%5<2:db.add(WorldDrop(x=target['x'],y=target['y'],amount=10 if seed%2 else 20,expires=now+180))
            if mode!='fists':charge_fine(db,row,state,500,'murder_fine',now)
            crime(db,row,state,'murder',now,exclude=target['id'])
        saved.state=c.encode(npc);damage/=3
    elif kind=='vehicle':
        owner,item=target['owner'],target['item'];record=db.get(WorldVehicle,(owner,item))
        if record is None:record=WorldVehicle(owner=owner,item=item,hp=300,wreck_until=0,respawn_at=0);db.add(record)
        health=min(record.hp,c.condition_for(db,owner,item)*3);record.hp=max(0,health-(2 if mode=='pistol' else 3));dead=record.hp==0;damage=(2 if mode=='pistol' else 3)/3
        c.set_condition(db,owner,item,math.ceil(record.hp/3))
        if dead:
            record.wreck_until=now+10;record.respawn_at=now+60;record.x,record.y,record.angle=target['x'],target['y'],target['angle'];crime(db,row,state,'explosion',now)
    else:crime(db,row,state,'shot',now)
    if mode!='fists' and not dead:crime(db,row,state,'shot',now)
    state['combat_event']={'seq':seq,'weapon':mode,'x':row.x,'y':row.y,'tx':point[0],'ty':point[1],'target_kind':kind,'hit_zone':hit_zone,'tz':hit_height,'target_id':target.get('id') if target else None,'damage':round(damage,2),'until':now+.7,'defeated':dead,'blood':kind=='npc'}


def store_driver(db,row,state):
    if row.driving:
        vehicle=db.get(c.CityVehicle,(row.user_id,row.driving))
        if vehicle:vehicle.x,vehicle.y,vehicle.angle=row.x,row.y,row.angle
        if row.driving not in state.setdefault('garaged',[]):state['garaged'].append(row.driving)
        row.driving=''


def police_tick(db,row,state,now):
    wanted=state.get('wanted',{});level=wanted.get('level',0)
    if not level:return
    if now>=wanted.get('expires',0):state.pop('wanted',None);state.pop('police',None);return
    if row.scene!='city' or state.get('interior'):return
    dt=min(2,max(0,now-state.get('_police_at',now)));state['_police_at']=now
    guards=state.setdefault('police',[])
    if not guards:
        for dx,dy in [(230,0),(-230,0),(0,230),(0,-230)]:
            if c.city_free(row.x+dx,row.y+dy):guards.append({'x':row.x+dx,'y':row.y+dy,'angle':0,'last_shot':now});break
    if not guards:return
    if level>=4 and len(guards)<2 and any(math.hypot(g['x']-row.x,g['y']-row.y)<310 and clear_line((g['x'],g['y']),(row.x,row.y)) for g in guards):
        for dx,dy in [(-180,100),(180,-100),(0,210)]:
            if c.city_free(row.x+dx,row.y+dy):guards.append({'x':row.x+dx,'y':row.y+dy,'angle':0,'last_shot':now});break
    for index,guard in enumerate(guards):
        guard['walking']=0
        distance=math.hypot(row.x-guard['x'],row.y-guard['y']);visible=distance<310 and clear_line((guard['x'],guard['y']),(row.x,row.y))
        if visible:wanted['last_seen']=now;wanted['expires']=now+[0,30,60,120,210,300][level]
        if visible and distance<35:
            store_driver(db,row,state);charge_fine(db,row,state,1500,'police_arrest',now);state.pop('wanted',None);state.pop('police',None)
            hospital=next(b for b in c.LANDMARKS if b['kind']=='police');row.driving='';row.x,row.y=hospital['x']+hospital['w']/2,hospital['y']+hospital['h']+45;row.moved=now;state['life']=state.get('life',0)+1;return
        if visible:
            angle=math.atan2(row.y-guard['y'],row.x-guard['x']);guard['angle']=angle
            if distance>(20 if level==1 else 80):
                step=min(distance-(20 if level==1 else 80),(70+level*5)*dt);nx=guard['x']+math.cos(angle)*step;ny=guard['y']+math.sin(angle)*step
                if clear_line((guard['x'],guard['y']),(nx,ny)):guard['x'],guard['y']=nx,ny;guard['walking']=70+level*5
            if level>=2 and distance<230 and now-guard.get('last_shot',0)>=.55 and dt>0 and state.get('protected_until',0)<=now:
                guard['last_shot']=now;state['health']=max(0,state.get('health',100)-10);guard['flash_until']=now+.18
                if state['health']==0:
                    state.pop('hospital_notice',None);state.pop('robbed_notice',None)
                    c.death_marker(db,row,state,now);store_driver(db,row,state);state.update(health=100,life=state.get('life',0)+1,protected_until=now+3,combat_mode='free',_fist_remainder=0);state.pop('wanted',None);state.pop('police',None);row.driving='';row.scene='city';row.x,row.y=next(b['door'] for b in c.LANDMARKS if b['kind']=='hospital');row.moved=now;return


_cleanup_after=0

def tick(db,row,state,now):
    global _cleanup_after
    if now>=_cleanup_after:
        # Expired unclaimed drops carry no account identity. Claimed drops
        # are migration data and must not be deleted while their owner is frozen.
        db.query(WorldDrop).filter(WorldDrop.expires<=now, WorldDrop.claimed_by.is_(None)).delete(synchronize_session=False)
        owners = db.query(WorldDrop.claimed_by).filter(WorldDrop.expires<=now, WorldDrop.claimed_by.is_not(None)).distinct().all()
        for owner, in sorted(owners):
            if owner > 0:
                try:
                    c.guard_city_accounts(db, owner)
                except PermissionError:
                    continue
            db.query(WorldDrop).filter(WorldDrop.expires<=now, WorldDrop.claimed_by==owner).delete(synchronize_session=False)
        _cleanup_after=now+60
    if now-state.get('_world_at',0)<.3:return
    state['_world_at']=now
    for v in db.query(WorldVehicle).filter(WorldVehicle.owner==0,WorldVehicle.hp==0,WorldVehicle.respawn_at<=now).all():v.hp=300;v.wreck_until=0;c.set_condition(db,0,v.item,100)
    if row.scene=='city' and not state.get('interior'):
        records=db.query(WorldVehicle).filter_by(owner=row.user_id,hp=0).all()
        for record in records:
            if record.wreck_until<=now:
                if record.item not in state.setdefault('garaged',[]):state['garaged'].append(record.item)
                if row.driving==record.item:row.driving=''
        drops=db.query(WorldDrop).filter(WorldDrop.claimed_by.is_(None),WorldDrop.expires>now,WorldDrop.x.between(row.x-30,row.x+30),WorldDrop.y.between(row.y-30,row.y+30)).with_for_update().all()
        amount=0
        for drop in drops:
            if drop.claimed_by is not None or math.hypot(drop.x-row.x,drop.y-row.y)>30:continue
            drop.claimed_by=row.user_id;amount+=drop.amount
        if amount:
            from models import PlusPoint
            from clicker_api import core_chat_id
            entry=PlusPoint(chat_id=core_chat_id(db),giver_id=row.user_id,receiver_id=row.user_id,amount=amount,reason='city_npc_pickup');entry._bank_skip=True;db.add(entry);state['pickup_notice']={'amount':amount,'at':now}
    police_tick(db,row,state,now)


def snapshot(db,row,state,now):
    records=db.query(WorldVehicle).filter(WorldVehicle.hp==0,or_(WorldVehicle.owner==0,WorldVehicle.owner==row.user_id,and_(WorldVehicle.x.between(row.x-900,row.x+900),WorldVehicle.y.between(row.y-900,row.y+900)))).all();wrecks=[{'owner':v.owner,'item':v.item,'x':v.x,'y':v.y,'angle':v.angle,'remaining_ms':round((v.wreck_until-now)*1000)} for v in records if v.hp==0 and v.wreck_until>now]
    hidden=[{'owner':v.owner,'item':v.item} for v in records if v.hp==0 and (v.owner!=0 or v.respawn_at>now)]
    drops=[{'id':v.id,'x':v.x,'y':v.y,'amount':v.amount} for v in db.query(WorldDrop).filter(WorldDrop.claimed_by.is_(None),WorldDrop.expires>now,WorldDrop.x.between(row.x-650,row.x+650),WorldDrop.y.between(row.y-650,row.y+650)).limit(30).all()]
    officers=[]
    hosts=[(row.user_id,state)]
    hosts.extend((p.user_id,json.loads(p.state)) for p in db.query(c.CityPlayer).filter(c.CityPlayer.user_id!=row.user_id,c.CityPlayer.scene=='city',c.CityPlayer.seen>=now-10,c.CityPlayer.x.between(row.x-650,row.x+650),c.CityPlayer.y.between(row.y-650,row.y+650)).limit(12).all())
    for owner,host_state in hosts:
        for i,p in enumerate(host_state.get('police',[])):
            officers.append({**p,'id':'chase_'+str(owner)+'_'+str(i),'name':'Полиция','police':True,'health':p.get('hp',300)/3,'appearance':{'gender':'male','outfit':'mens_suit_blue'},'walking':p.get('walking',0),'flash_ms':max(0,round((p.get('flash_until',0)-now)*1000))})
    return {'npcs':npc_view(db,now),'police':officers,'wrecks':wrecks,'hidden_cars':hidden,'drops':drops,'wanted':state.get('wanted',{}),'destroyed_cars':[v.item for v in records if v.owner==row.user_id and v.hp==0]}


initialize()
