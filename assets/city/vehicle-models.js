/* Camera-independent vehicle surfaces. X is forward, Z is up; no exterior billboards. */
(function(root){'use strict';const textures=new Map();
const profiles={
 compact:{axles:[-17.5,19],roofFront:5,roofRear:-15,nose:2.5,tail:1.5,rake:3.2,bumper:2.4,tire:4.7,grille:.24},
 sedan:{axles:[-20,21],roofFront:4,roofRear:-15,nose:2.3,tail:2.3,rake:3.6,bumper:2.7,tire:5.15,grille:.27},
 sport:{axles:[-18,19],roofFront:-1,roofRear:-12,nose:3.3,tail:2.7,rake:4,bumper:2.1,tire:5.05,grille:.33},
 g_class:{axles:[-24,23],roofFront:13,roofRear:-24,nose:.8,tail:.7,rake:1.5,bumper:3,tire:6.2,grille:.24},
 gt_r:{axles:[-21,22],roofFront:1,roofRear:-14,nose:2.7,tail:1.4,rake:3.3,bumper:2.5,tire:5.35,grille:.28},
 hyper:{axles:[-21,21],roofFront:-2,roofRear:-11,nose:4,tail:3.1,rake:4.4,bumper:1.9,tire:5.25,grille:.34},
 police:{axles:[-20,21],roofFront:4,roofRear:-15,nose:2.3,tail:2.3,rake:3.6,bumper:2.7,tire:5.15,grille:.27}
};
function suspension(){
 const springs=Array.from({length:4},()=>({height:0,velocity:0}));
 const result={wheels:[0,0,0,0],body:0,pitch:0,roll:0,ground:0};
 let previous=null;
 return function update({key,model,x,y,angle,time,scale=1,ground,pitch=0,roll=0},M){
  const spec=M.vehicleSpecs[model]||M.vehicleSpecs.sedan;
  const axles=(profiles[model]||profiles.sedan).axles;
  const track=spec.W*.481-1.04;
  const dt=previous?Math.max(0,(time-previous.time)/1000):0;
  const reset=!previous||key!==previous.key||dt>.25||Math.hypot(x-previous.x,y-previous.y)>90;
  previous={key,x,y,time};
  const c=Math.cos(angle),s=Math.sin(angle),center=ground(x,y);
  const steps=Math.max(1,Math.ceil(Math.min(dt,.06)*120));
  const step=Math.min(dt,.06)/steps;
  const frequency=model==='g_class'?9:12;
  const damping=1.56*frequency;
  for(let i=0;i<4;i++){
   const axle=axles[i>>1],side=(i%2?1:-1)*track;
   const contact=ground(x+(axle*c-side*s)*scale,y+(axle*s+side*c)*scale);
   const load=Math.max(-2.4,Math.min(2.4,axle*pitch+side*roll));
   const target=contact/scale+load;
   const spring=springs[i];
   if(reset){spring.height=target;spring.velocity=0;}
   for(let tick=0;tick<steps;tick++){
    spring.velocity+=(frequency**2*(target-spring.height)-damping*spring.velocity)*step;
    spring.height+=spring.velocity*step;
   }
   result.wheels[i]=(contact-center)/scale;
  }
  const [rearLeft,rearRight,frontLeft,frontRight]=springs.map(spring=>spring.height);
  const rear=(rearLeft+rearRight)/2,front=(frontLeft+frontRight)/2;
  result.pitch=(front-rear)/(axles[1]-axles[0]);
  result.roll=(rearRight+frontRight-rearLeft-frontLeft)/(4*track);
  result.body=rear-axles[0]*result.pitch-center/scale;
  result.ground=center;
  return result;
 };
}

function applySuspension(faces,pose){
 if(!pose)return;
 for(const face of faces){
  if(roadParts.has(face.name))continue;
  for(const point of face.points)point.z+=pose.body+point.x*pose.pitch+point.y*pose.roll;
 }
}
const roadParts=new Set(['shadow','tire','tire-sidewall','brake-disc','rim','wheel-spoke','wheel-hub','caliper','tire-groove','rotor-slot']);

function material(kind,model,speed=0,rpm=0,gear='P',redline=6500){if(typeof document==='undefined')return null;const key=kind+':'+model+':'+Math.round(speed)+':'+rpm+':'+gear+':'+redline;if(textures.has(key))return textures.get(key);const c=document.createElement('canvas');c.width=kind==='police'?1024:512;c.height=kind==='police'?128:256;const g=c.getContext('2d');g.fillStyle=(kind==='police'||kind==='police-roof')?'#114c86':kind==='plate'?'#e7e8de':'#101f25';g.fillRect(0,0,c.width,c.height);g.textAlign='center';g.textBaseline='middle';if(kind==='police'||kind==='police-roof'||kind==='plate'){g.font='bold '+(kind==='police'?102:kind==='police-roof'?155:116)+'px sans-serif';g.fillStyle=kind.startsWith('police')?'#fffef3':'#20313c';g.fillText(kind==='police'?'ПОЛИЦИЯ':kind==='police-roof'?'02':'SCM · CITY',c.width/2,c.height/2,c.width-30);}else if(kind==='nav'){g.strokeStyle='#36515a';g.lineWidth=5;for(let x=10;x<512;x+=75){g.beginPath();g.moveTo(x,0);g.lineTo(x,256);g.stroke();}for(let y=0;y<256;y+=60){g.beginPath();g.moveTo(0,y);g.lineTo(512,y);g.stroke();}g.fillStyle='#91c5bb';g.beginPath();g.moveTo(256,112);g.lineTo(242,147);g.lineTo(270,147);g.fill();g.font='bold 25px sans-serif';g.fillText('SCM MOTORS',256,25);}else{for(const x of [120,392]){g.strokeStyle='#9aaeb0';g.lineWidth=5;g.beginPath();g.arc(x,124,96,.7,Math.PI*2+.4);g.stroke();for(let i=0;i<10;i++){const a=2.45+i*.47;g.beginPath();g.moveTo(x+Math.cos(a)*78,124+Math.sin(a)*78);g.lineTo(x+Math.cos(a)*91,124+Math.sin(a)*91);g.stroke();}const a=2.45+Math.min(1,x===120?Math.abs(speed)/110:rpm/redline)*4.2;g.strokeStyle='#d99966';g.lineWidth=6;g.beginPath();g.moveTo(x,124);g.lineTo(x+Math.cos(a)*76,124+Math.sin(a)*76);g.stroke();}g.fillStyle='#e9f2e4';g.font='bold 52px sans-serif';g.fillText(String(Math.round(Math.abs(speed))),256,116);g.font='22px sans-serif';g.fillText('КМ/Ч',256,153);g.fillStyle='#80bb9c';g.fillText(gear+' · '+rpm+' ОБ/МИН',256,205);}textures.set(key,c);while(textures.size>36)textures.delete(textures.keys().next().value);return c;}
function imageFace(b,points,image,name){b.face(points,'#ffffff',name,image);b.faces.at(-1).color=[1,1,1,1];}
// Body sections are measured from the rear bumper: position, width, shoulder, crown.
const shells={
 compact:[[-.5,.83,.85,.94],[-.39,.99,1,1.01],[-.16,.96,1,1.02],[.25,.98,.99,1.04],[.40,1,.91,.96],[.5,.83,.78,.86]],
 sedan:[[-.5,.84,.79,.89],[-.4,.98,.97,1.02],[-.18,1,1.05,1.06],[.20,.95,1,1.04],[.39,1,.97,1.03],[.5,.84,.83,.96]],
 sport:[[-.5,.9,.74,.82],[-.38,1.02,1.03,1.1],[-.22,1.04,1.11,1.12],[.04,.94,.97,1.07],[.31,1.01,1.12,1.02],[.5,.83,.75,.83]],
 g_class:[[-.5,.92,.89,.95],[-.44,.98,1,1.01],[-.25,1,1,1.01],[.13,.93,1,1.02],[.33,1,1,1.09],[.5,.91,.92,1]],
 gt_r:[[-.5,.89,.87,.98],[-.42,1.02,1.04,1.07],[-.22,1.03,1.09,1.09],[.08,.96,1,1.04],[.33,1.01,1.03,1.06],[.5,.86,.82,.94]],
 hyper:[[-.5,.89,.86,.98],[-.39,1.02,1.17,1.18],[-.27,1.05,1.31,1.2],[.07,.95,1.02,1.14],[.29,1,1.21,1.16],[.5,.83,.84,.99]]
};
// Greenhouse sections: position, half-width, roof apex.
const cabins={
 compact:[[-.47,.83,1],[-.36,.76,1.87],[-.27,.80,2.03],[.03,.77,1.97],[.10,.76,1.86],[.26,.88,1.03]],
 sedan:[[-.32,.84,1.04],[-.20,.74,1.57],[-.12,.74,1.91],[.01,.75,1.92],[.09,.75,1.82],[.24,.87,1.05]],
 sport:[[-.40,.86,1.10],[-.27,.76,1.42],[-.14,.72,1.74],[-.04,.72,1.89],[.06,.73,1.77],[.20,.85,1.05]],
 g_class:[[-.47,.92,1],[-.43,.87,1.86],[-.38,.90,1.96],[.08,.89,1.96],[.12,.87,1.91],[.19,.90,1.02]],
 gt_r:[[-.36,.87,1.05],[-.21,.76,1.56],[-.11,.72,1.80],[.01,.74,1.86],[.09,.75,1.72],[.23,.86,1.03]],
 hyper:[[-.34,.85,1.19],[-.22,.76,1.50],[-.115,.70,1.83],[-.014,.67,1.98],[.09,.71,1.82],[.24,.86,1.1]]
};
function section(rows,t){
 const end=rows.findIndex((row,i)=>i>0&&row[0]>=t);
 const b=rows[end<0?rows.length-1:end],a=rows[(end<0?rows.length-1:end)-1];
 const u=Math.max(0,Math.min(1,(t-a[0])/(b[0]-a[0])));
 return a.slice(1).map((v,i)=>v+(b[i+1]-v)*u);
}
// Transverse crown, fender rise, fender spread and roof crown in scene units.
const coachwork = {
 compact: [0.65, 0.85, 0.092, 0.85],
 sedan:   [0.95, 1.05, 0.11, 1.20],
 sport:   [1.12, 2.35, 0.13, 1.65],
 g_class: [0.22, 0.30, 0.085, 0.32],
 gt_r:    [0.62, 1.60, 0.10, 1.05],
 hyper:   [1.05, 2.20, 0.13, 1.50]
};
function bodyTop({L,W,H},model,t,side){
 const [width,shoulder,crown]=section(shells[model],t);
 const [camber, rise, spread] = coachwork[model];
 const flank = Math.abs(side);
 const [rear, front] = profiles[model].axles;
 const distance = Math.min(Math.abs(t-rear/L), Math.abs(t-front/L));
 const fender = Math.exp(-((distance/spread)**2));
 const ridge = Math.sin(Math.PI*flank*.58)**4;
 return {x:t*L,y:side*W*.5*width,
  z:H*(crown+(shoulder-crown)*flank**3)+camber*(1-flank**4)+rise*fender*ridge,
  normal:{x:t,y:side*.65,z:1}};
}
function utilityFenders(b,m,p,paint,detail){
 const steps=detail?16:8;
 for(const axle of p.axles)for(const side of [-1,1]){
  const edge=(angle,t)=>{
   const inner=p.tire+.92, radius=inner+t*1.30;
   return {x:axle+radius*Math.cos(angle),y:side*m.W*.5*(1.052-.035*t),
    z:p.tire+radius*Math.sin(angle)};
  };
  for(let i=0;i<steps;i++){
   const a=i*Math.PI/steps,c=(i+1)*Math.PI/steps;
   const innerA=edge(a,0),innerC=edge(c,0);
   b.face([innerA,innerC,edge(c,1),edge(a,1)],paint,'utility-fender-flare');
   const inset=q=>({...q,y:q.y-side*1.75});
   b.face([innerA,inset(innerA),inset(innerC),innerC],'#263039','utility-wheel-well');
  }
 }
}
// Rear light outlines use each model's own horizontal reach, taper and height.
const rearLightProfiles={
 compact:{inner:.265,outer:.414,height:.92,rise:.31,segments:2},
 sedan:{inner:.204,outer:.421,height:.81,rise:.50,segments:2},
 sport:{inner:.125,outer:.415,height:.46,rise:.17,segments:1},
 police:{inner:.239,outer:.414,height:1.07,rise:.22,segments:2}
};
function shapedRearLight(b,o,m,model,side,z,detail){
 const {L,W}=m,style=rearLightProfiles[model];
 const inner=style.inner*W,outer=style.outer*W,back=-L*.5;
 const lamp=(u,h,depth)=>({x:back-depth,y:side*(inner+u*(outer-inner)),z:z+u*style.rise+h});
 b.face([lamp(0,-.15,.2),lamp(1,-.2,.2),lamp(1,style.height+.1,.2),
  lamp(.10,style.height*.67,.2)],'#30363c','tail-lamp-housing');
 const color=o.braking?'#ff8b76':'#ba3748';
 for(let i=0;i<style.segments;i++){
  const a=(i+.07)/style.segments,c=(i+.92)/style.segments;
  b.face([lamp(a,0,.26),lamp(c,0,.26),lamp(c,style.height*(.63+.37*c),.26),
   lamp(a,style.height*(.63+.37*a),.26)],color,'tail-lamp');
 }
 if(detail)b.tube(lamp(.11,.13,.30),lamp(.91,.13,.30),.08,.08,
  o.braking?'#ffd0b4':'#ec7783',5,'tail-led-strip');
}
function utilityRear(b,o,m,p,paint,detail){
 const {L,W,H}=m,back=-L/2;
 const point=(x,y,z)=>({x,y,z});
 const sill=bodyTop(m,'g_class',-.5,1);
 const [hatch,rearWindow]=cabins.g_class;
 const bottom=p.bumper+2.2;
 // The lower panel joins the rising rear glazing at its base.
 const left=point(back,-sill.y,sill.z),right=point(back,sill.y,sill.z);
 const hatchY=W*.5*hatch[1],hatchZ=H*hatch[2];
 b.face([left,right,point(hatch[0]*L,hatchY,hatchZ),
  point(hatch[0]*L,-hatchY,hatchZ)],paint,'utility-tailgate-panel');
 for(const side of [-1,1]){
  if(detail){
   const y=side*W*.348;
   b.tube(point(back-.09,y,bottom),point(back-.09,y,sill.z),.075,.075,'#3d4a51',5,'utility-tailgate-seam');
  }
  const y=side*W*.405,z=H*.72;
  const lamp=o.braking?'#ff7964':'#ad3444';
  b.box(back-.58,y-1.43,z-.69,.62,2.86,1.39,'#303940','utility-tail-lamp-housing');
  b.box(back-.64,y-1.27,z-.53,.15,2.54,1.06,lamp,'tail-lamp');
  if(detail)b.box(back-.70,y-1.05,z+.17,.08,2.1,.17,o.braking?'#ffd0b5':'#e07879','utility-tail-light-strip');
  b.box(back-.78,y-.7,p.bumper+.62,.19,1.4,.39,o.reversing?'#fff5da':'#647987','reverse-light');
 }
 b.box(back-.77,-W*.445,p.bumper,.95,W*.89,1.19,'#39464e','utility-rear-bumper');
 b.box(back-.83,-W*.29,p.bumper+1.12,.54,W*.58,.36,'#a9b8bf','utility-rear-step');
 const brakeX=rearWindow[0]*L-.24,brakeZ=rearWindow[2]*H-.28;
 b.box(brakeX,-W*.15,brakeZ,.22,W*.30,.24,o.braking?'#ffac91':'#672e3a','utility-center-brake-light');
 const spareZ=H+2.15,segments=detail?24:12;
 b.tube(point(back+1.38,0,spareZ),point(back-1.02,0,spareZ),2.7,2.7,'#38454d',segments,'utility-spare-mount');
 b.tube(point(back-1.02,0,spareZ),point(back-4.25,0,spareZ),5.92,5.88,'#202830',segments,'spare-tire');
 b.tube(point(back-4.25,0,spareZ),point(back-4.51,0,spareZ),5.18,4.94,'#a9b7c0',segments,'utility-spare-rim');
 b.tube(point(back-4.51,0,spareZ),point(back-4.81,0,spareZ),4.94,4.72,paint,segments,'spare-cover');
 if(detail)b.box(back-.33,-W*.31,H*.83,.42,2.35,.35,'#abb9bf','utility-tailgate-handle');
}
function assembleShell(b,o,m,p,model,paint,detail){
 const {L,W,H}=m,half=W/2,shape=shells[model],cab=cabins[model],steps=detail?12:6;
 const point=(x,y,z)=>({x,y,z});
 const glass='#243641',metal='#354651',chrome='#aab8be',suv=model==='g_class';
 const rear=cab[0][0],front=cab.at(-1)[0],split=['sport','gt_r','hyper'].includes(model)?-.14:-.04;
 const door=Math.max(0,Math.min(1,o.door||0))*1.2,cos=Math.cos(door),sin=Math.sin(door);
 const hinge=point(front*L,-half*.90,0);
 const rotate=q=>({...q,x:hinge.x+(q.x-hinge.x)*cos-(q.y-hinge.y)*sin,
  y:hinge.y+(q.x-hinge.x)*sin+(q.y-hinge.y)*cos});
 const top=(t,side)=>bodyTop(m,model,t,side);
 const arch=p.tire+.85;
 const sidePoint=(t,side,v)=>{
  const edge=top(t,side),distance=Math.min(...p.axles.map(a=>Math.abs(a-edge.x)));
  const cut=distance<arch?p.tire+Math.sqrt(Math.max(0,arch*arch-distance*distance)):p.bumper+.55;
  const bottom=Math.min(edge.z-.18,cut);
  return {...point(edge.x,edge.y*(.87+.13*v)+side*.63*Math.sin(v*Math.PI),bottom+(edge.z-bottom)*v),
   normal:{x:t,y:side,z:v*1.4-.45}};
 };
 const slices=[...new Set([...shape.map(a=>a[0]),rear,front,split,
  ...Array.from({length:steps+1},(_,i)=>i/steps-.5),
  ...p.axles.flatMap(axle=>Array.from({length:steps+1},(_,i)=>(axle+arch*Math.cos(i*Math.PI/steps))/L))]
   .filter(t=>Math.abs(t)<=.5))].sort((a,c)=>a-c);
 const isDoor=(a,c,side)=>side<0&&a>=split&&c<=front;
 for(let i=1;i<slices.length;i++){
  const a=slices[i-1],c=slices[i];
  for(const side of [-1,1]){
   const moving=isDoor(a,c,side);
   for(let j=0;j<3;j++){
    const u=j/3,v=(j+1)/3,face=[sidePoint(a,side,u),sidePoint(c,side,u),sidePoint(c,side,v),sidePoint(a,side,v)];
    b.face(moving?face.map(rotate):face,paint,moving?'driver-door':'body');
   }
  }
  for(let j=0;j<steps;j++){
   const u=2*j/steps-1,v=2*(j+1)/steps-1;
   b.face([top(a,u),top(c,u),top(c,v),top(a,v)],paint,a>=front?'hood':c<=rear?'rear-deck':'body');
  }
 }
 const skin=(t,v)=>{
  const [width,linearHeight]=section(cab,t);
  let height=linearHeight;
  if(!suv){
   const index=cab.findIndex((row,i)=>i>0 && row[0]>=t);
   if(index>0){
    const a=cab[index-1],c=cab[index],span=c[0]-a[0];
    const u=Math.max(0,Math.min(1,(t-a[0])/span));
    const prev=cab[Math.max(0,index-2)],next=cab[Math.min(cab.length-1,index+1)];
    const tangentA=(c[2]-prev[2])/(c[0]-prev[0])*span;
    const tangentC=(next[2]-a[2])/(next[0]-a[0])*span;
    height=linearHeight+u*(1-u)*((1-u)*tangentA-u*tangentC+(2*u-1)*(c[2]-a[2]));
   }
  }
  return {...point(t*L,v*half*width,H*height+coachwork[model][3]*(1-v**4)),normal:{x:t,y:v*.55,z:1}};
 };
 const windowPoint=(t,side,v)=>{
  const a=top(t,side),c=skin(t,side);
  return point(a.x,a.y*.96+(c.y-a.y*.96)*v,a.z+(c.z-a.z)*v);
 };
 const stations=cab.map(row=>row[0]);
 const glazing=[...new Set([...stations,split])].sort((a,c)=>a-c);
 // Round the roof into the glass between the measured pillars.
 if(detail && !suv){
  for(let i=1;i<stations.length;i++)glazing.push((stations[i-1]+stations[i])/2);
  glazing.sort((a,c)=>a-c);
 }
 function utilityTrim(side){
  const joints=[...new Set([...glazing,rear+.055])].sort((a,c)=>a-c);
  const trimColor='#303940';
  const place=(q,moving)=>moving?rotate({...q,y:q.y+side*.08}):{...q,y:q.y+side*.08};
  for(let i=1;i<joints.length;i++){
   const a=joints[i-1],c=joints[i],moving=isDoor(a,c,side);
   for(const h of [.16,.88]){
    b.tube(place(windowPoint(a,side,h),moving),place(windowPoint(c,side,h),moving),
     .11,.11,trimColor,5,'utility-window-frame');
   }
   b.tube(place(sidePoint(a,side,.69),moving),place(sidePoint(c,side,.69),moving),
    .16,.16,trimColor,5,'utility-door-moulding');
  }
  for(const t of [rear+.055,split,front]){
   const moving=side<0&&t>=split;
   b.tube(place(windowPoint(t,side,.16),moving),place(windowPoint(t,side,.88),moving),
    .25,.21,trimColor,6,'utility-window-upright');
  }
 }
 for(let i=1;i<glazing.length;i++){
  const a=glazing[i-1],c=glazing[i];
  const name=c<=cab[2][0]?'rear-window':a>=cab.at(-2)[0]?'windshield':'roof';
  for(let j=0;j<steps;j++){
   const u=2*j/steps-1,v=2*(j+1)/steps-1;
   b.face([skin(a,u),skin(c,u),skin(c,v),skin(a,v)],name==='roof'?paint:glass,name);
  }
  for(const side of [-1,1]){
   const moving=isDoor(a,c,side);
   for(const [u,v,finish,tag] of [[0,.16,paint,'body'],[.16,.88,glass,'side-window'],[.88,1,paint,'roof']]){
    const face=[windowPoint(a,side,u),windowPoint(c,side,u),windowPoint(c,side,v),windowPoint(a,side,v)];
    b.face(moving?face.map(rotate):face,finish,moving?(tag==='side-window'?'driver-glass':'driver-door'):tag);
   }
  }
 }
 for(const side of [-1,1]){
  for(const t of [cab[1][0],split,cab.at(-2)[0]])b.tube(windowPoint(t,side,.13),skin(t,side),
   suv?.34:.23,.22,suv?paint:metal,6,'window-pillar');
  if(suv)utilityTrim(side);
  const seams=['compact','sedan','g_class'].includes(model)?[rear+.055,split,front]:[split,front];
  for(const t of seams)b.tube(sidePoint(t,side,.06),sidePoint(t,side,.96),.075,.075,metal,5,'panel-seam');
  for(const t of seams.slice(0,-1)){
   const q=sidePoint(t+.035,side,.80),a=point(q.x,q.y+side*.18,q.z),c=point(q.x+1.65,a.y,a.z);
   const moving=side<0&&t>=split;
   b.tube(moving?rotate(a):a,moving?rotate(c):c,.13,.12,chrome,5,moving?'driver-handle':'door-handle');
  }
  const shoulder=windowPoint(front-.025,side,.14),mirror=point(shoulder.x-.6,side*half*1.08,shoulder.z+.7);
  const mirrorMoves=side<0;
  const mount=mirrorMoves?rotate(shoulder):shoulder;
  const housing=mirrorMoves?rotate(mirror):mirror;
  b.tube(mount,housing,.29,.24,metal,5,'mirror-stem');
  b.sphere(housing.x,housing.y,housing.z,1.45,1.29,.75,paint,8,5,'mirror-housing');
  if(suv)b.tube(point(-L*.32,side*half*1.025,3.9),point(L*.31,side*half*1.025,3.9),.46,.46,chrome,7,'running-board');
 }
 for(let i=0;i<steps;i++){
  const u=2*i/steps-1,v=2*(i+1)/steps-1,x=-L/2;
  b.face([point(x,u*half*.88,p.bumper),point(x,v*half*.88,p.bumper),top(-.5,v),top(-.5,u)],paint,'rear-bumper');
 }
 b.box(-L*.43,-half*.65,2.65,L*.86,half*1.3,.7,metal,'undertray');
 function sideSurface(t,side,z){
  const bottom=sidePoint(t,side,0),edge=sidePoint(t,side,1),upper=skin(t,side);
  const clamp=value=>Math.max(0,Math.min(1,value));
  const q=z<=edge.z?sidePoint(t,side,clamp((z-bottom.z)/(edge.z-bottom.z)))
   :windowPoint(t,side,clamp((z-edge.z)/Math.max(.01,upper.z-edge.z)));
  return point(q.x,q.y+side*.14,q.z);
 }
 return {top,sideSurface};
}
// Each front clip has its own grille outline and lower air intakes.
const frontClips={
 compact:{main:[[-.55,.61],[.55,.61],[.57,.78],[-.57,.78]],duct:.34,bars:2},
 sedan:{main:[[-.43,.39],[.43,.39],[.60,.69],[.53,.90],[-.53,.90],[-.60,.69]],duct:.30,bars:5},
 sport:{main:[[-.63,.18],[.63,.18],[.61,.43],[-.61,.43]],duct:.22,bars:2},
 g_class:{main:[[-.53,.39],[.53,.39],[.53,.89],[-.53,.89]],duct:.24,bars:11,vertical:true},
 gt_r:{main:[[-.51,.12],[.51,.12],[.60,.67],[.44,.86],[-.44,.86],[-.60,.67]],duct:.24,bars:3},
 hyper:{main:[[-.23,.15],[.23,.15],[.29,.33],[.27,.60],[.18,.79],[0,.85],[-.18,.79],[-.27,.60],[-.29,.33]],duct:.35,bars:6,vertical:true}
};
function frontClip(b,model,x,half,low,top,paint,detail){
 const clip=frontClips[model];
 const point=([y,z],offset=0)=>({x:x+offset+.85*(1-y*y),y:y*half,z:low+(top(y)-low)*z});
 // Surface follows the bonnet edge and rounds towards the fenders.
 for(let i=0;i<16;i++){
  const a=i/8-1,c=(i+1)/8-1;
  b.face([point([a*.87,0],-.24),point([c*.87,0],-.24),point([c,1],-.85),point([a,1],-.85)],paint,'front-clip');
 }
 function opening(poly,name,bars,vertical,metal){
  const mid=poly.reduce(([u,v],[y,z])=>[u+y/poly.length,v+z/poly.length],[0,0]);
  const inner=poly.map(([y,z])=>[mid[0]+(y-mid[0])*.90,mid[1]+(z-mid[1])*.83]);
  b.face(inner.map(p=>point(p,.53)),'#131e25',name);
  for(let i=0;i<poly.length;i++){
   const j=(i+1)%poly.length;
   b.face([point(poly[i],.61),point(poly[j],.61),point(inner[j],.55),point(inner[i],.55)],metal,'intake-bezel');
  }
  for(let i=1;i<=bars;i++){
   const axis=vertical?0:1,other=1-axis;
   const values=inner.map(p=>p[axis]),min=Math.min(...values),max=Math.max(...values);
   const cut=min+(max-min)*i/(bars+1);
   const edges=inner.flatMap((p,j)=>{
    const q=inner[(j+1)%inner.length];
    if((p[axis]<cut)===(q[axis]<cut))return [];
    const t=(cut-p[axis])/(q[axis]-p[axis]);
    return [p[other]+(q[other]-p[other])*t];
   });
   if(edges.length<2)continue;
   const endpoints=[Math.min(...edges),Math.max(...edges)].map(v=>point(vertical?[cut,v]:[v,cut],.68));
   b.tube(...endpoints,.095,.095,metal,detail?6:4,'grille-fin');
  }
 }
 opening(clip.main,'model-grille',detail?clip.bars:Math.min(clip.bars,4),clip.vertical,
  ['sedan','g_class','hyper'].includes(model)?'#98a8b0':'#465963');
 for(const side of [-1,1]){
  const inner=1-clip.duct-.19;
  const bottom=model==='g_class'?.09:.13;
  const cap=model==='hyper'?.58:model==='g_class'?.32:.40;
  opening([[side*inner,bottom],[side*.91,bottom+.06],[side*.91,cap],[side*(inner-.07),cap]],'bumper-duct',2,false,'#40525e');
 }
 if(model==='compact'){
  opening([[-.48,.13],[.48,.13],[.56,.43],[-.56,.43]],'lower-grille',3,false,'#42545e');
 }
}
// Rear reference frames look slightly down on the car. Each calibration gives
// the image row at the bumper sill, shoulder and top of the rear windshield.
const rearCalibration = {
 compact: [.94,.72,.39], sedan: [.94,.72,.34], sport: [.94,.67,.25],
 g_class: [.90,.68,.25], gt_r: [.94,.64,.29], hyper: [.94,.65,.24]
};
function finishRearPanels(faces,model,m,paint,bumper){
 const atlas=root.SCMVehicleSprites;
 if(!atlas?.ready || !atlas.supports(model))return;
 const frame=atlas.sprite(model,Math.PI*1.5,paint);
 if(!frame)return;
 const [sill,belt,glassTop]=rearCalibration[model];
 const cabin=cabins[model],glassStart=cabin[0][0],glassEnd=cabin[2][0];
 const edge=bodyTop(m,model,-.5,0).z;
 for(const face of faces){
  if(face.name!=='rear-bumper' && face.name!=='rear-window')continue;
  // The G-Class spare, lights and cover already sit in front of the hatch.
  if(model==='g_class' && face.name!=='rear-window')continue;
  face.image=frame;
  face.color=[1,1,1,1];
  for(const point of face.points){
   point.u=.5+point.y/m.W*.89;
   const t=point.x/m.L;
   if(face.name==='rear-window'){
    const glassBottom=model==='g_class'?.47:belt-.14;
    point.u=.5+point.y/m.W*.70;
    point.v=glassBottom+(glassTop-glassBottom)*(t-glassStart)/(glassEnd-glassStart);

   }else{
    point.v=sill+(belt-sill)*(point.z-bumper)/(edge-bumper);
   }
   point.tint=[1,1,1,1];
  }
 }
}
function create(o,M){
 const model=o.model==='police'?'sedan':Object.hasOwn(shells,o.model)?o.model:'sedan';
 const m=M.vehicleSpecs[o.model]||M.vehicleSpecs.sedan,p=profiles[o.model]||profiles.sedan;
 const {L,W,H}=m,b=M.builder(),detail=o.detail!==false,suv=model==='g_class';
 const paint=o.model==='police'?'#dce3e6':o.color||'#bbc2c7';
 const black='#18252e',chrome='#a9b9c3',r=p.tire,trim={spokes:{compact:5,sedan:10,sport:5,g_class:6,gt_r:6,hyper:8}[model]};
 const motion=o._motion||M.track('car:'+(o.key??o.owner+':'+o.item),o,o.time||0);
 const point=(x,y,z)=>({x,y,z});
 if(o.cockpit)return cockpit(o,M,m,p,motion);
 b.face(Array.from({length:20},(_,i)=>point(Math.cos(i*Math.PI/10)*L*.51,Math.sin(i*Math.PI/10)*W*.55,.18)),[.04,.065,.08,.24],'shadow');
 const {top,sideSurface}=assembleShell(b,o,m,p,model,paint,detail);
 if(suv)utilityFenders(b,m,p,paint,detail);
 const front=L/2,back=-L/2,roof=H*cabins[model][3][2];
 frontClip(b,model,front,top(.5,1).y,p.bumper,t=>top(.5,t).z,paint,detail);
 const head=o.night>.35?'#fff1cf':'#b9d1df',tail=o.braking?'#ff9380':'#a92b40';
 for(const side of [-1,1]){
  const y=side*W*.34,z=top(.5,side*.68).z-1.45;
  if(suv){
   const lampZ=z-.53;
   b.box(front+.35,y-2.6,lampZ-2.25,.48,5.2,4.5,paint,'utility-headlamp-surround');
   b.tube(point(front+.82,y,lampZ),point(front+.94,y,lampZ),2.05,2.04,black,16,'headlamp-housing');
   b.tube(point(front+.95,y,lampZ),point(front+1.05,y,lampZ),1.68,1.64,head,16,'headlamp');
   b.sphere(front+1.06,y,lampZ,.16,1.33,1.32,'#516576',10,5,'lamp-lens');
   const marker=top(.43,side*.83);
   b.box(marker.x-.78,marker.y-.38,marker.z+.13,1.56,.76,.28,'#df9d45','utility-fender-marker');
  }else if(model==='sport'){
   const lens=top(.399,side*.76);
   b.sphere(lens.x,lens.y,lens.z+.10,2.52,1.73,.55,black,14,6,'headlamp-housing');
   b.sphere(lens.x+.13,lens.y,lens.z+.40,1.94,1.28,.36,head,14,6,'headlamp');
   b.sphere(lens.x+.37,lens.y,lens.z+.69,.72,.65,.21,'#7190a2',10,5,'lamp-lens');
  }else{
   const inner=side*W*(model==='hyper'?.23:.24),outer=side*W*.425,sweep=model==='gt_r'?1.75:model==='compact'?.65:1.18;
   b.face([point(front+.94,inner,z-.44),point(front+.28,outer,z+sweep-.62),
    point(front+.31,outer,z+sweep+.62),point(front+.95,inner,z+.56)],black,'headlamp-housing');
   b.tube(point(front+1,inner,z-.39),point(front+.38,outer,z+sweep-.37),.11,.12,head,6,'headlamp');
   const count=model==='hyper'?4:2;
   for(let j=0;j<count;j++){
    const u=(j+.5)/count;
    b.sphere(front+.99-.62*u,inner+(outer-inner)*u,z+sweep*u,.27,.39,.28,head,8,4,'lamp-lens');
   }
  }
  const rearZ=top(-.5,side*.65).z-1.36;
  if(model==='gt_r'){
   for(const u of [.28,.40])b.tube(point(back-.07,side*W*u,rearZ),point(back-.31,side*W*u,rearZ),1.30,1.16,tail,16,'round-tail');
  }else if(!suv&&model!=='hyper'){
   shapedRearLight(b,o,m,o.model==='police'?'police':model,side,rearZ-.25,detail);
  }
  if(!suv)b.box(back-.25,y-.57,p.bumper+.48,.28,1.14,.37,o.reversing?'#fff5da':'#647987','reverse-light');
  if(suv){
   const railY=side*W*.34;
   b.tube(point(-L*.34,railY,roof+.67),point(L*.074,railY,roof+.67),.23,.23,chrome,6,'utility-roof-rail');
  }
  if(model==='hyper'){
   const arc=[[-.19,.98],[-.29,1.14],[-.32,1.44],[-.26,1.70],[-.18,1.77],[-.07,1.69],[.015,1.47],[.045,1.19],[.005,.80],[-.08,.58],[-.19,.54]];
   for(let i=1;i<arc.length;i++){
    const place=([x,z])=>sideSurface(x,side,z*H);
    b.tube(place(arc[i-1]),place(arc[i]),.155,.155,chrome,5,'hyper-side-arc');
   }
  }
 }
 if(suv){
  b.box(front+.27,-W*.42,p.bumper+.18,.94,W*.84,.76,'#aebbc3','utility-bumper-trim');
  utilityRear(b,o,m,p,paint,detail);
 }
 if(model==='gt_r'){
  for(const side of [-1,1])b.tube(point(-L*.43,side*W*.28,H),point(-L*.44,side*W*.28,H+4.3),.28,.23,black,6,'wing-support');
  b.box(-L*.48,-W*.41,H+4.2,4.8,W*.82,.54,paint,'spoiler');
 }
 if(model==='hyper'){
  b.tube(point(back-.2,-W*.39,H*.74),point(back-.2,W*.39,H*.74),.23,.23,tail,6,'full-width-tail-light');
  b.box(back-1,-W*.35,p.bumper,W*.032,W*.7,.62,black,'rear-diffuser');
 }
 for(const end of [-1,1]){
  const x=end*(L/2+1.15),z=p.bumper+(end>0?.45:1.18);
  imageFace(b,[point(x,end*4,z),point(x,-end*4,z),point(x,-end*4,z+1.44),point(x,end*4,z+1.44)],material('plate',model),'license-plate');
 }
 // Four tyre assemblies: the front axles steer, every spoke rotates with travel.
 for(const axle of p.axles)for(const side of [-1,1]){const steer=axle>0?motion.steering:0,y=side*(W*.481-1.04),lift=o.suspension?.wheels[(axle>0?2:0)+(side>0?1:0)]??0,w=(a,l,rad=r)=>({x:axle+Math.cos(a)*rad*Math.cos(steer)-l*Math.sin(steer),y:y+Math.cos(a)*rad*Math.sin(steer)+l*Math.cos(steer),z:r+lift+Math.sin(a)*rad}),segments=detail?28:12;
 for(let i=0;i<segments;i++){const a=i*Math.PI*2/segments,c=(i+1)*Math.PI*2/segments;b.face([w(a,-1.7),w(c,-1.7),w(c,1.7),w(a,1.7)], '#1b2329','tire');}
 if(detail){
  const treadBlocks=o.model==='g_class'?14:10;
  for(let i=0;i<treadBlocks;i++){
   const angle=motion.roll+i*2*Math.PI/treadBlocks;
   const slant=o.model==='g_class'?.16:.10;
   const grooveRadius=r+.012;
   b.face([w(angle,-1.58,grooveRadius),w(angle+.038,-1.58,grooveRadius),
    w(angle+slant+.038,1.58,grooveRadius),w(angle+slant,1.58,grooveRadius)],
    '#11191e','tire-groove');
  }
 }
 for(const face of [side]){const l=face*1.72;b.face(Array.from({length:segments},(_,i)=>w(i*Math.PI*2/segments,l)),black,'tire-sidewall');b.face(Array.from({length:segments},(_,i)=>w(i*Math.PI*2/segments,l+face*.02,r*.72)),'#35434a','brake-disc');for(let i=0;i<segments;i++){const a=i*Math.PI*2/segments,c=(i+1)*Math.PI*2/segments;b.face([w(a,l+face*.08,r*.66),w(c,l+face*.08,r*.66),w(c,l+face*.08,r*.77),w(a,l+face*.08,r*.77)],chrome,'rim');}for(let i=0;i<trim.spokes;i++){const a=motion.roll+i*Math.PI*2/trim.spokes;b.tube(w(a,l+face*.14,r*.13),w(a+.12,l+face*.14,r*.68),.36,.48,chrome,5,'wheel-spoke');}b.tube(w(0,l+face*.15,0),w(0,l+face*.3,0),r*.18,r*.18,chrome,10,'wheel-hub');if(detail){
  const rotorPlane=l+face*.05;
  for(let i=0;i<5;i++){
   const angle=motion.roll+i*Math.PI*2/5;
   b.face([w(angle,rotorPlane,r*.43),w(angle+.065,rotorPlane,r*.43),
    w(angle+.12,rotorPlane,r*.61),w(angle+.055,rotorPlane,r*.61)],
    '#202b31','rotor-slot');
  }
  const caliperColor=['sport','gt_r','hyper'].includes(o.model)?'#ad4b3f':'#65737a';
  const mount=w(-2.47,l-face*.24,r*.50);
  b.box(mount.x-.5,mount.y-.25,mount.z-.65,1,.5,1.3,caliperColor,'caliper');
 }}}
 if(o.model==='police'){
  for(const side of [-1,1])b.box(-L*.32,side*(W*.5+1.13),6.8,L*.58,.12,.65,'#235a8b','police-livery');
  const policeLabel=material('police','police');
  for(const side of [-1,1]){
   // The outward face order makes the decal readable from both sides.
   const y=side*(W*.496+1.15),a=-L*.30,bx=L*.26;
   const left=side>0?bx:a,right=side>0?a:bx;
   imageFace(b,[point(left,y,7.45),point(right,y,7.45),point(right,y,11.15),point(left,y,11.15)],
    policeLabel,'police-lettering');
  }
  imageFace(b,[point(-13,5.8,roof+.48),point(-13,-5.8,roof+.48),
   point(-6,-5.8,roof+.48),point(-6,5.8,roof+.48)],material('police-roof','police'),'police-roof-number');
  const flash=Math.floor((o.time||0)/110)%6;
 b.box(-3.4,-W*.255,roof+1,4.3,W*.51,.61,black,'lightbar-base');
 b.box(-2.7,-.51,roof+1.61,3,1.02,.92,'#929fa6','lightbar-divider');
 for(const side of [-1,1])for(let i=0;i<4;i++){
  const y=side*(1+i*(W*.23-1)/4),bright=side<0?flash===0||flash===2:flash===3||flash===5;
  const color=side<0?(bright?'#ff5366':'#8c2438'):(bright?'#65bbff':'#254b78');
  const start=Math.min(y,y+side*1.32);
  b.box(-3,start,roof+1.61,3.6,1.32,.96,color,'lightbar');
  if(bright)b.box(-2.7,start+.12,roof+2.57,3,.98,.07,side<0?'#ffc5c7':'#c8ecff','lightbar-lens');
 }
 const rear=-L*.510;
 imageFace(b,[point(rear,6.15,6.05),point(rear,-6.15,6.05),point(rear,-6.15,8.1),point(rear,6.15,8.1)],
  material('police','police'),'police-rear-lettering');
 }
 // Coherent highlights and damage stay attached to each physical panel.
 const rgb=/^#[0-9a-f]{6}$/i.test(paint)?[1,3,5].map(i=>parseInt(paint.slice(i,i+2),16)/255):[.3,.4,.45];for(const f of b.faces){if(['body','front-clip','rear-bumper','rear-deck','hood','utility-fender-flare','utility-tailgate-panel','roof','driver-door','spare-cover','arch-lip'].includes(f.name)){for(const q of f.points){const n=q.normal||{x:0,y:0,z:1};const reflection=Math.max(0,n.z*.76-n.y*.34+n.x*.24);const height=Math.min(1,q.z/Math.max(1,H));const glint=reflection**3;const k=.48+.38*height+.2*reflection;q.tint=rgb.map((c,i)=>Math.min(1,c*k+reflection*[.10,.14,.19][i]+glint*.12)).concat(1);}}if(['windshield','rear-window','side-window','driver-glass'].includes(f.name))for(const q of f.points){const k=Math.max(0,Math.min(1,(q.z-H)/(roof-H)));const reflection=Math.exp(-((k-.7)**2)/.044);q.tint=[.08+k*.12+reflection*.07,.15+k*.19+reflection*.10,.20+k*.24+reflection*.12,1];}}
 if(detail && o.model!=='police')finishRearPanels(b.faces,model,m,paint,p.bumper);
 const condition=o.condition??100;if(condition<90){for(const side of [-1,1])for(let i=0;i<Math.min(8,Math.ceil((100-condition)/12));i++){const x=-L*.2+i*2,z=H-2-i*.6;b.tube(point(x,side*W*.493,z),point(x+5,side*W*.493,z-1.5),.09,.06,'#57636b',4,'damage-scratch');}if(condition<40)b.sphere(L*.32,0,H+2,2,2,1,'#363d40',8,4,'bonnet-dent');}
 const pose=o.suspension||((o.bodyPitch||o.bodyRoll)?{body:0,pitch:o.bodyPitch||0,roll:o.bodyRoll||0}:null);
 applySuspension(b.faces,pose);
 return M.transform(b.faces,o).map(f=>({...f,vehicleOwner:o.owner,vehicleItem:o.item||o.model}));}
function cockpit(o,M,m,p,motion){const b=M.builder(),{L,W,H,roof}=m,cf=m.front,cr=m.rear,suv=o.model==='g_class',trim=({g_class:'#30383c',sport:'#393136',gt_r:'#252d35',hyper:'#263e45',compact:'#4c4841',police:'#303b46'})[o.model]||'#3a3835',dash=roof-11,fw=suv?W*.445:W*.36,point=(x,y,z)=>({x,y,z}),wheel={x:cf-7.5,y:-W*.23,z:roof-11},radius=suv?2.85:2.65;
 b.box(cr,-W*.46,4,cf-cr,W*.92,1,'#1b2429','floor');b.box(cr-1,-W*.46,roof-1,cf-cr+2,W*.92,1,'#344048','headlining');
 for(const side of [-1,1]){b.box(cr,side*W*.47,5,cf-cr,.8,H-4,trim,'door-card');b.box(-2,side*W*.45,H-.5,7,1.1,.9,'#59616a','door-armrest');b.box(-.5,side*W*.435,H,2,.2,.35,'#b6bfc0','door-handle');for(const [x,tx]of [[cf,p.roofFront],[cr,p.roofRear],[-8,-8]])b.tube(point(x,side*W*.44,H),point(tx,side*fw,roof),.3,.32,'#485259',8,'pillar');b.tube(point(cr,side*fw,roof),point(cf,side*fw,roof),.3,.3,'#485259',8,'window-top');}
 // Clear side and front apertures: glass is not an opaque coloured quad.
 for(const yy of [-W*.23,W*.23]){b.box(cf-23,yy-3.3,5,11,6.6,2,trim,'seat-base');b.box(cf-23,yy-3.3,7,2,6.6,11,trim,'seat-back');b.sphere(cf-21.8,yy,19.35,1,2.2,1.55,trim,12,6,'headrest');b.sphere(cf-17.5,yy,6.85,5.1,3.07,.63,trim,12,6,'seat-cushion');}
 for(let i=0;i<8;i++){const y=-W*.46+i*W*.92/8,yy=y+W*.92/8,z=yy=>dash-.5*Math.pow(yy/(W*.46),2);b.face([point(cf-7,y,z(y)),point(cf+1,y,z(y)-1),point(cf+1,yy,z(yy)-1),point(cf-7,yy,z(yy))],trim,'dashboard');b.face([point(cf-7,y,H-1),point(cf-7,yy,H-1),point(cf-7,yy,z(yy)),point(cf-7,y,z(y))],trim,'dashboard-front');}
 const cabinSport=['sport','gt_r','hyper'].includes(o.model);
 const stitch=cabinSport?'#99736b':suv?'#8d8064':'#6f787a';
 for(const center of [-W*.23,W*.23]){
  for(const side of [-1,1]){
   const y=center+side*2.65;
   b.tube(point(cf-21,y,7.2),point(cf-14,y,7.2),cabinSport?.48:.32,.32,trim,8,'seat-bolster');
   b.tube(point(cf-21.1,y,7.51),point(cf-14,y,7.48),.045,.045,stitch,5,'seat-stitch');
  }
 }
 if(suv){
  b.tube(point(cf-8,W*.16,dash-1.52),point(cf-8,W*.33,dash-1.52),.25,.25,'#87989e',8,'passenger-grab-handle');
 }else if(cabinSport){
  b.box(cf-15,-1.27,8.2,3.4,2.54,.43,'#17272e','sport-console');
  b.box(cf-13.1,-.39,8.65,1.0,.78,.34,'#aab4b5','console-controller');
 }
 const inlay=({sport:'#79919b',gt_r:'#737f91',hyper:'#74a6af',police:'#8aacc1'})[o.model]||'#b8c1c5';
 for(const side of [-1,1]){
  const y=side*W*.44;
  b.tube(point(cr+1,y,H-1.25),point(cf-4,y,H-1.25),.13,.13,inlay,6,'door-inlay');
  b.box(cf-14,y-.23,H-2.4,2.8,.46,.36,'#1f2a30','window-controls');
  for(let i=0;i<3;i++)b.box(cf-13.75+i*.73,y-.14,H-2.03,.48,.28,.08,'#6e858f','window-switch');
 }
 b.box(cf-11,-1.65,8.25,2.1,3.3,.25,'#4e5b61','console-inlay');
 const accent=suv?'#a6a6a1':o.model==='hyper'?'#617e84':'#626c72';
 b.tube(point(cf-7.23,-W*.44,dash-.73),point(cf-7.23,W*.44,dash-.73),.095,.095,accent,6,'dashboard-trim');
 const clusterW=W*.24,clusterY=-W*.23,screenX=cf-7.18;imageFace(b,[point(screenX,clusterY-clusterW/2,dash-.6),point(screenX,clusterY+clusterW/2,dash-.6),point(screenX,clusterY+clusterW/2,dash+2.8),point(screenX,clusterY-clusterW/2,dash+2.8)],material('cluster',o.model,o.clusterSpeed??(o.speed||0)*.22,o.rpm??0,o.gear??(o.speed<0?'R':o.speed?'D':'P'),o.redline??6500),'instrument-cluster');const navW=W*(suv?.20:.17),navY=-1.4,navBottom=dash-.75,navTop=suv?dash+2.8:dash+1.8;imageFace(b,[point(screenX,navY,navBottom),point(screenX,navY+navW,navBottom),point(screenX,navY+navW,navTop),point(screenX,navY,navTop)],material('nav',o.model),'center-display');
 for(const y of [-W*.37,-.5,W*.31]){b.tube(point(cf-7.2,y,dash-1.65),point(cf-7.6,y,dash-1.65),.8,.8,'#141d24',14,'vent');for(let k=-1;k<2;k++)b.box(cf-7.65,y-.55,dash-1.87+k*.22,.1,1.1,.08,'#88959a','vent-slat');}
 b.box(cr+8,-1.7,5,cf-cr-10,3.4,3,trim,'center-console');b.tube(point(cf-12,0,8),point(cf-12,0,11),.25,.45,'#a6afb0',10,'gear');
 const rimSteps=32,rimSides=8,rim=[];
 for(let i=0;i<rimSteps;i++){
  const angle=i*Math.PI*2/rimSteps,ring=[];
  for(let j=0;j<rimSides;j++){
   const section=j*Math.PI*2/rimSides,r=radius+.32*Math.cos(section);
   ring.push(point(wheel.x+.32*Math.sin(section),wheel.y+r*Math.cos(angle),wheel.z+r*Math.sin(angle)));
  }
  rim.push(ring);
 }
 for(let i=0;i<rimSteps;i++)for(let j=0;j<rimSides;j++){
  const next=rim[(i+1)%rimSteps],k=(j+1)%rimSides;
  b.face([rim[i][j],next[j],next[k],rim[i][k]],'#182128','steering-rim');
 }
 const wheelAngle=motion.steering*1.5;
 for(let i=0;i<3;i++){
  const angle=wheelAngle+i*Math.PI*2/3;
  b.tube(wheel,point(wheel.x,wheel.y+Math.cos(angle)*radius*.88,wheel.z+Math.sin(angle)*radius*.88),
   .19,.23,'#a1abad',8,'steering-spoke');
 }
 b.sphere(wheel.x-.15,wheel.y,wheel.z,.38,.83,.83,'#303c43',14,8,'steering-hub');
 for(const side of [-1,1]){const a=(side<0?Math.PI:0)+wheelAngle,hand=point(wheel.x-.25,wheel.y+Math.cos(a)*radius,wheel.z+Math.sin(a)*radius),elbow=point(cf-18,wheel.y+side*3,H-2);b.tube(elbow,hand,.8,.57,'#c49c7e',16,'driver-arm');b.sphere(hand.x,hand.y,hand.z,.7,.65,.85,'#cba88b',16,10,'driver-hand');for(let i=0;i<4;i++)b.tube(point(hand.x-.15,hand.y+(i-1.5)*.27,hand.z-.3),point(hand.x+.4,hand.y+(i-1.5)*.27,hand.z-.7),.12,.11,'#c7a286',7,'driver-finger');}
 // Physical mirror housings and dynamic world reflections.
 for(const [index,side]of [[0,-1],[1,1]]){const x=cf-2,y=side*W*.59,z=H+4;b.box(x,y-1.8,z-1.2,1.2,3.6,2.4,'#222e36','mirror-housing');imageFace(b,[point(x-.05,y-1.55,z-.95),point(x-.05,y+1.55,z-.95),point(x-.05,y+1.55,z+.95),point(x-.05,y-1.55,z+.95)],o.mirrors?.[index]||null,'side-mirror');}const x=cf-3,z=roof-3;b.box(x,-2.8,z-1,1,5.6,2,'#1f2a31','rearview-frame');imageFace(b,[point(x-.05,-2.5,z-.8),point(x-.05,2.5,z-.8),point(x-.05,2.5,z+.8),point(x-.05,-2.5,z+.8)],o.mirrors?.[2]||null,'rearview-mirror');
 const skin=root.SCMFirstPersonArt?.skinTexture?.();if(skin)for(const f of b.faces)if(['driver-arm','driver-hand','driver-finger'].includes(f.name)){f.image=skin;f.color=[.92,.92,.92,1];for(const p of f.points){const center=wheel.y+(p.y>wheel.y?radius:-radius);p.u=Math.max(0,Math.min(1,.5+(p.y-center)/2));p.v=Math.max(0,Math.min(1,f.name==='driver-arm'?(p.z-H+2)/(roof-H+2):.5+(p.z-wheel.z)/2));if(p.tint){const light=Math.min(1,p.tint[0]/.76);p.tint=[light,light,light,1];}}}
 const model=Object.hasOwn(shells,o.model)?o.model:'sedan';
 const start=cabins[model].at(-1)[0];
 const stations=[start,...shells[model].map(row=>row[0]).filter(t=>t>start)];
 const paint=o.model==='police'?'#dce3e6':o.color||'#bbc2c7';
 for(let i=1;i<stations.length;i++)for(let j=0;j<8;j++){
  const a=stations[i-1],c=stations[i],u=j/4-1,v=(j+1)/4-1;
  b.face([bodyTop(m,model,a,u),bodyTop(m,model,c,u),
   bodyTop(m,model,c,v),bodyTop(m,model,a,v)],paint,'visible-hood');
 }
 applySuspension(b.faces,o.suspension);return M.transform(b.faces,o).map(f=>({...f,vehicleOwner:o.owner,vehicleItem:o.item||o.model}));}
root.SCMVehicleModels={create,profiles,material,suspension};if(typeof module!=='undefined')module.exports=root.SCMVehicleModels;
})(typeof window!=='undefined'?window:globalThis);
