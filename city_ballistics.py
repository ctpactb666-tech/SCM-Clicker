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


def surface(origin,ray,buildings,reach):
    """First solid facade/roof or ground; no decorative or imaginary air impact."""
    hits=[]
    if ray[2]<-1e-9:
        t=-origin[2]/ray[2]
        if 0<t<=reach:hits.append((t,'ground',(0,0,1)))
    for b in buildings:
        if b.get('kind') in ('park','waterfront','cover','fair','stadium'):continue
        residential=b.get('kind') in ('housing','realty')
        height=73 if b.get('kind')=='repair' else min(315,max(235,b['w']*.62)) if residential else min(215,max(145,b['w']*.44))
        solids=b.get('solids',[]) if b.get('kind') in ('fuel','impound') else [b]
        for box in solids:
            top=(55 if box['w']>100 else 28) if b.get('kind')=='fuel' else height
            lower=(box['x'],box['y'],0);upper=(box['x']+box['w'],box['y']+box['h'],top)
            enter,leave=0.0,reach;normal=(0,0,1)
            for axis in range(3):
                if abs(ray[axis])<1e-9:
                    if not lower[axis]<=origin[axis]<=upper[axis]:break
                    continue
                a=(lower[axis]-origin[axis])/ray[axis];z=(upper[axis]-origin[axis])/ray[axis]
                near,far=sorted((a,z))
                if near>enter:
                    enter=near;normal=tuple((-1 if ray[axis]>0 else 1) if j==axis else 0 for j in range(3))
                leave=min(leave,far)
                if enter>leave:break
            else:
                if 0<enter<=leave and enter<=reach:hits.append((enter,'wall',normal))
    return min(hits,key=lambda h:h[0]) if hits else None
