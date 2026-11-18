"""Authoritative 3D aim volumes. Clients send a direction, never a hit zone."""
import math
HUMAN_HEIGHT=30.0
EYE_HEIGHT=27.0

def direction(aim):
    if not isinstance(aim,dict):raise ValueError('Некорректный прицел')
    yaw,pitch=aim.get('yaw'),aim.get('pitch')
    if any(type(v) not in (int,float) or not math.isfinite(v) for v in (yaw,pitch)) or abs(pitch)>.9:raise ValueError('Некорректное направление прицела')
    yaw%=math.tau
    return yaw,pitch,(math.cos(yaw)*math.cos(pitch),math.sin(yaw)*math.cos(pitch),-math.sin(pitch))

def cylinder(origin,ray,x,y,radius,z0,z1,reach):
    ox,oy,oz=origin;dx,dy,dz=ray;rx,ry=ox-x,oy-y;a=dx*dx+dy*dy;b=2*(rx*dx+ry*dy);c=rx*rx+ry*ry-radius*radius
    if a<1e-12:
        if c>0:return None
        lo,hi=0.0,reach
    else:
        disc=b*b-4*a*c
        if disc<0:return None
        root=math.sqrt(disc);lo=max(0.0,(-b-root)/(2*a));hi=min(reach,(-b+root)/(2*a))
    if abs(dz)<1e-12:
        if not z0<=oz<=z1:return None
    else:
        p,q=sorted(((z0-oz)/dz,(z1-oz)/dz));lo=max(lo,p);hi=min(hi,q)
    return lo if lo<=hi and hi>=0 and lo<=reach else None

def ground_at(buildings,x,y):
    for b in buildings:
        r=b.get('bridge')
        if r and r['x']<=x<=r['x']+r['w'] and r['y']<=y<=r['y']+r['h']:return 1.9
    return 0.0

def hit(origin,ray,target,reach,vehicle=False):
    ground=target.get('z',0)
    if vehicle:
        t=cylinder(origin,ray,target['x'],target['y'],19,2+ground,(32 if target.get('model',target.get('item'))=='g_class' else 23)+ground,reach)
        return (t,'vehicle',origin[2]+ray[2]*t) if t is not None else None
    seated=target.get('pose')=='sit';shift=6 if seated else 0
    parts=[('head',2.3,25-shift,30-shift),('body',3.8,11-shift,25-shift),('legs',3,0,11-shift)]
    hits=[]
    for zone,radius,z0,z1 in parts:
        t=cylinder(origin,ray,target['x'],target['y'],radius,z0+ground,z1+ground,reach)
        if t is not None:hits.append((t,zone,origin[2]+ray[2]*t))
    return min(hits,key=lambda h:h[0]) if hits else None

def multiplier(zone):return 2.0 if zone=='head' else .75 if zone=='legs' else 1.0
