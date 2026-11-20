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
const trims={
 compact:{spokes:4,blade:1.8,tail:3.9,vent:.19,wing:0,accent:'#b8c1c5'},
 sedan:{spokes:7,blade:2.6,tail:6.4,vent:.24,wing:0,accent:'#c0c3bd'},
 sport:{spokes:5,blade:.9,tail:7.2,vent:.37,wing:0,accent:'#79919b'},
 g_class:{spokes:6,blade:0,tail:3.1,vent:.17,wing:0,accent:'#afbdbd'},
 gt_r:{spokes:6,blade:1.3,tail:0,vent:.28,wing:3.7,accent:'#737f91'},
 hyper:{spokes:8,blade:.7,tail:8.2,vent:.42,wing:0,accent:'#74a6af'},
 police:{spokes:5,blade:2.1,tail:6.4,vent:.26,wing:0,accent:'#8aacc1'}
};
const exhaustLayouts={
 compact:[[-.28],.54],sedan:[[-.3,.3],.63],sport:[[-.31,.31],.8],
 gt_r:[[-.34,-.25,.25,.34],.66],hyper:[[-.11,0,.11],.69],
 police:[[-.28,.28],.57],g_class:[[-.35,.35],.76]
};
const frontTrim={
 compact:{grille:.59,slats:3,projectors:2,finish:'#a5b3ba'},
 sedan:{grille:.56,slats:5,projectors:2,finish:'#aab9c1'},
 sport:{grille:.40,slats:3,projectors:3,finish:'#54656e'},
 g_class:{grille:.54,slats:10,finish:'#a8bac5'},
 gt_r:{grille:.51,slats:4,projectors:4,finish:'#546873'},
 hyper:{grille:.30,slats:6,projectors:4,finish:'#52636c'},
 police:{grille:.56,slats:4,projectors:2,finish:'#66808f'}
};
function bodyTrim(b,o,m,trim,belt,point){
 const {L,W,H}=m,front=L*.501,rear=-L*.503,suv=o.model==='g_class';
 const frontHeight=belt(L*.49),rearHeight=belt(-L*.49);
 const tail=o.braking?'#ff8c73':'#bb3744';
 const head=o.night>.35?'#fff5d8':'#d3ebf5';
 for(const side of [-1,1]){
  const y=side*W*.33;
  if(suv){
   b.tube(point(-L*.28,side*W*.34,m.roof+.25),point(L*.12,side*W*.34,m.roof+.25),.24,.24,trim.accent,6,'utility-roof-rail');
  }
  if(o.model==='police'){
   const yy=side*(W*.496+.73);
   b.face([point(-L*.36,yy,6.9),point(L*.32,yy,6.9),point(L*.32,yy,7.55),point(-L*.36,yy,7.55)],'#245e97','police-livery');
  }
  if(!suv){
   const edge=y-side*trim.blade;
   b.tube(point(front,y+side*2.4,frontHeight-.45),point(front+.35,edge,frontHeight-1.1),.21,.16,head,6,'daylight-strip');
  }
  if(trim.tail){
   const edge=side*(W*.43-trim.tail);
   b.tube(point(rear,side*W*.43,rearHeight-1.1),point(rear-.3,edge,rearHeight-1.45),.31,.26,tail,6,'rear-led-strip');
  }
  if(trim.vent>=.28){
   const start=-L*.21,width=L*.14,yy=side*W*.51;
   b.face([point(start,yy,H*.56),point(start+width,yy,H*.67),point(start+width,yy,H*.35),point(start,yy,H*.27)],'#1b282e','side-intake');
   b.tube(point(start,yy,H*.56),point(start+width,yy,H*.67),.10,.10,trim.accent,5,'intake-edge');
  }
 }
 if(o.detail!==false){
  const [outlets,radius]=exhaustLayouts[o.model]||exhaustLayouts.sedan;
  const z=suv?3.55:3.05;
  for(const offset of outlets){
   const y=W*offset;
   b.tube(point(rear+.2,y,z),point(rear-1.35,y,z),radius*.86,radius,trim.accent,10,'exhaust-tip');
   b.tube(point(rear-1.35,y,z),point(rear-1.42,y,z),radius*.72,radius*.72,'#10181d',10,'exhaust-opening');
  }
  for(const side of [-1,1]){
   const y=side*W*.36;
   b.box(rear-.8,y-1.25,4.5,.2,2.5,.48,'#6e2632','rear-reflector-housing');
   b.box(rear-.86,y-1.06,4.57,.09,2.12,.32,'#c45758','rear-reflector-lens');
  }
  const hatchWidth=suv?W*.26:W*.19;
  const hatchZ=rearHeight-.67;
  b.tube(point(rear-.07,-hatchWidth,hatchZ),point(rear-.07,hatchWidth,hatchZ),.12,.12,
   trim.accent,6,suv?'tailgate-trim':'trunk-trim');
 }
 if(trim.vent>=.28){
  b.box(rear-.18,-W*.31,2.55,1.65,W*.62,.46,'#202c34','rear-diffuser');
  for(const offset of [-.22,-.11,.11,.22])b.box(rear-1,W*offset,2.52,1.7,.23,.94,'#293841','diffuser-fin');
 }
 if(trim.wing){
  const height=H+trim.wing;
  for(const side of [-1,1])b.tube(point(-L*.40,side*W*.29,H-.8),point(-L*.44,side*W*.29,height),.30,.22,'#1f2b33',6,'wing-support');
  b.box(-L*.47,-W*.43,height,trim.wing+2,W*.86,.53,trim.accent,'spoiler');
 }
}
const bodyShapes={
 compact:{crown:1.26,hips:.38,glass:1.1,roof:.8,lamp:2.6,sweep:.68},
 sedan:{crown:1.12,hips:.44,glass:1.3,roof:.65,lamp:3.1,sweep:.46},
 sport:{crown:1.38,hips:1.35,glass:1.7,roof:.92,lamp:3.1,sweep:1.08},
 g_class:{crown:1.65,hips:.85,glass:.7,roof:.75,lamp:0,sweep:0},
 gt_r:{crown:1.14,hips:1.24,glass:.93,roof:.65,lamp:2.7,sweep:.85},
 hyper:{crown:.94,hips:1.65,glass:2.15,roof:1.12,lamp:3.4,sweep:1.3},
 police:{crown:1.12,hips:.44,glass:1.3,roof:.65,lamp:3.1,sweep:.46}
};
// Silhouette dimensions are model-specific. The chassis retains its original axle positions.
const coachwork={
 compact:{roof:20.8,front:13,rear:-22,roofFront:3,roofRear:-17,shoulder:.65},
 sedan:{roof:20.2,front:13,rear:-19,roofFront:3,roofRear:-10,shoulder:.9},
 sport:{roof:18.8,front:10,rear:-29,roofFront:1,roofRear:-12,shoulder:1.5},
 g_class:{roof:27.9,front:11.1,rear:-32,roofFront:8.9,roofRear:-29,shoulder:.75},
 gt_r:{roof:19.5,front:11,rear:-25,roofFront:2,roofRear:-12,shoulder:1.5},
 hyper:{roof:16.6,front:13,rear:-26,roofFront:3,roofRear:-12,shoulder:1.8},
 police:{roof:19.7,front:16,rear:-21,roofFront:4,roofRear:-12,shoulder:1.05}
};
function create(o,M){const m=M.vehicleSpecs[o.model]||M.vehicleSpecs.sedan,p=profiles[o.model]||profiles.sedan,b=M.builder(),{L,W,H}=m,body=coachwork[o.model]||coachwork.sedan,roof=body.roof,trim=trims[o.model]||trims.sedan,shape=bodyShapes[o.model]||bodyShapes.sedan,paint=o.model==='police'?'#e0e5e2':o.color||'#49606a',black='#17232a',chrome='#a5b4b8',glass='#253d48',suv=o.model==='g_class',motion=o._motion||M.track('car:'+(o.key??o.owner+':'+o.item),o,o.time||0),detail=o.detail!==false,r=p.tire,cf=body.front,cr=body.rear,door=Math.max(0,Math.min(1,o.door||0))*1.2;
 if(o.cockpit)return cockpit(o,M,m,p,motion);
 b.face(Array.from({length:20},(_,i)=>({x:Math.cos(i*Math.PI/10)*L*.51,y:Math.sin(i*Math.PI/10)*W*.55,z:.18})),[.04,.065,.08,.24],'shadow');
 // Rounded body cross-sections with actual wheel-arch openings.
 const samples=detail?14:8,archRadius=r+.65;
 const coupe=['sport','gt_r','hyper'].includes(o.model);
 const doorRear=coupe?Math.max(cr+2,-L*.205):-5;
 const xs=[-L*.49,-L*.46,-L*.41,cr,doorRear,cf,L*.41,L*.46,L*.49,
  ...p.axles.flatMap(axle=>Array.from({length:samples+1},(_,i)=>axle+archRadius*Math.cos(Math.PI*i/samples)))
 ].filter(x=>Math.abs(x)<=L*.49).sort((a,b)=>a-b);
 const point=(x,y,z)=>({x,y,z});
 const width=x=>W*.496-p.rake*Math.pow(Math.abs(x)/(L*.49),suv?5:5.5);
 const belt=x=>{
  const baseline=H-(x>0?p.nose:p.tail)*Math.pow(Math.abs(x)/(L*.49),3);
  if(suv)return baseline;
  const distance=Math.min(...p.axles.map(axle=>Math.abs(x-axle)));
  const shoulder=Math.max(0,1-(distance/(r+3))**2)**2;
  return baseline+shoulder*Math.max(0,2*r+1.15-baseline);
 };
 const bonnetHeight=(x,t)=>{
  const u=Math.abs(t);
  const crown=suv?(1-u**4)*(x>cf?1-.28*((x-cf)/(L*.49-cf))**2:1):1-u*u;
  return belt(x)+crown*shape.crown;
 };
 const arch=x=>Math.max(3.7,...p.axles.map(axle=>{
  const d=Math.abs(x-axle);
  return d<=archRadius+.001?r+Math.sqrt(Math.max(0,archRadius**2-d*d)):3.7;
 }));
 const panel=(x,side,t)=>{
  const top=belt(x),bottom=Math.min(top-.12,arch(x));
  const z=bottom+(top-bottom)*t;
  const shoulder=Math.sin(Math.PI*t);
  const y=side*(width(x)-1.05*(1-t)**4+body.shoulder*shoulder+shape.hips*Math.exp(-((x-p.axles[0])**2)/95)*shoulder-.58*t**9);
  return {x,y,z,normal:{x:x/L,y:side,z:1.4*t-.45}};
 };
 const leaf=M.builder();
 for(const side of [-1,1])for(let i=0;i<xs.length-1;i++){
  const x=xs[i],next=xs[i+1];
  const target=side<0&&x>=doorRear&&next<=cf?leaf:b;
  const name=target===leaf?'driver-door':'body';
  const rows=detail?[0,.26,.56,.79,1]:[0,.53,1];
  for(let row=0;row<rows.length-1;row++){
   const t=rows[row],u=rows[row+1];
   target.face([panel(x,side,t),panel(next,side,t),panel(next,side,u),panel(x,side,u)],paint,name);
  }
  const low=panel(x,side,0),high=panel(next,side,0);
  if(low.z>4||high.z>4){
   const lip=q=>({...q,y:q.y-side*.62,z:q.z-.12});
   b.face([low,high,lip(high),lip(low)],paint,'arch-lip');
   b.face([lip(low),lip(high),{...high,y:high.y-side*3.9},{...low,y:low.y-side*3.9}],black,'wheel-well');
  }
 }
 b.box(-L*.445,-W*.32,2.65,L*.89,W*.64,1.13,black,'undertray');
 const frontX=L*.49;
 const frontHalf=width(frontX)-.58;
 const sports=['sport','gt_r','hyper'].includes(o.model);
 const fascia=frontTrim[o.model]||frontTrim.sedan;
 const openings=[
  {left:-frontHalf*fascia.grille,right:frontHalf*fascia.grille,
   bottom:suv?5.1:sports?p.bumper+.5:4.5,top:Math.min(belt(frontX)-.45,suv?12.7:sports?5.65:7.45),
   grille:true}
 ];
 if(!suv)for(const side of [-1,1]){
  const bounds=[side*frontHalf*.58,side*frontHalf*.88].sort((a,b)=>a-b);
  openings.push({left:bounds[0],right:bounds[1],bottom:p.bumper+.4,top:p.bumper+(sports?2.55:1.2)});
 }
 for(const end of [-1,1]){
  const x=end*frontX,half=width(x)-.58;
  const cuts=Array.from({length:11},(_,i)=>half*(i/5-1));
  if(end>0)for(const cavity of openings)cuts.push(cavity.left,cavity.right);
  cuts.sort((a,b)=>a-b);
  for(let i=1;i<cuts.length;i++){
   const left=cuts[i-1],right=cuts[i];
   if(right-left<.0001)continue;
   const cavity=end>0?openings.find(o=>left>=o.left-.0001&&right<=o.right+.0001):null;
   const strip=(lowA,lowB,highA,highB)=>b.face(
    [point(x,left,lowA),point(x,right,lowB),point(x,right,highB),point(x,left,highA)],paint,'body');
   const upA=bonnetHeight(x,left/half),upB=bonnetHeight(x,right/half);
   if(!cavity){strip(p.bumper,p.bumper,upA,upB);continue;}
   strip(p.bumper,p.bumper,cavity.bottom,cavity.bottom);
   strip(cavity.top,cavity.top,upA,upB);
  }
 }
 for(const {left,right,bottom,top,grille} of openings){
  const recess=grille?1.1:1.5;
  const corners=[[left,bottom],[right,bottom],[right,top],[left,top]];
  const face=(x,i)=>point(x,...corners[i%4]);
  b.face(corners.map(([y,z])=>point(frontX-recess,y,z)),'#111b22','intake-recess');
  for(let i=0;i<4;i++)b.face([face(frontX,i),face(frontX,i+1),face(frontX-recess,i+1),face(frontX-recess,i)],
   i===2?'#26333b':'#374754','intake-wall');
  if(grille){
   const count=detail?fascia.slats:Math.min(4,fascia.slats);
   const upright=suv||o.model==='hyper';
   for(let i=1;i<=count;i++){
    const t=i/(count+1);
    if(upright){
     const y=left+(right-left)*t;
     b.box(frontX-.51,y-.09,bottom+.15,.24,.18,top-bottom-.3,fascia.finish,'grille-fin');
    }else{
     const z=bottom+(top-bottom)*t;
     b.box(frontX-.56,left+.14,z,.16,right-left-.28,.1,fascia.finish,'grille-fin');
    }
   }
   if(detail){
    const badgeZ=bottom+(top-bottom)*.54;
    b.box(frontX-.14,-.8,badgeZ-.55,.29,1.6,1.1,'#293a43','grille-badge-mount');
    b.box(frontX+.16,-.54,badgeZ-.30,.07,1.08,.60,fascia.finish,'grille-badge');
   }
  }else{
   b.tube(point(frontX-.35,left+.12,bottom+.33),point(frontX-.35,right-.12,bottom+.33),.095,.095,'#667b87',5,'intake-blade');
  }
 }
 for(const [start,end]of [[cf,L*.49],[-L*.49,cr]]){
  const steps=detail?6:3,rows=detail?8:4;
  const surface=(x,t)=>{
   return {x,y:t*(width(x)-.58),z:bonnetHeight(x,t),normal:{x:x/L,y:t*.4,z:1}};
  };
  for(let i=0;i<steps;i++)for(let j=0;j<rows;j++){
   const x=start+(end-start)*i/steps,next=start+(end-start)*(i+1)/steps,t=j*2/rows-1,u=(j+1)*2/rows-1;
   b.face([surface(x,t),surface(next,t),surface(next,u),surface(x,u)],paint,'hood');
  }
 }
 const fw=suv?W*.42:W*(o.model==='hyper'?.325:o.model==='compact'?.365:.345),rf=body.roofFront,rr=body.roofRear;
 // Bridge the sculpted upper shoulder to the glass line, including on the moving door.
 for(const side of [-1,1])for(let i=0;i<xs.length-1;i++){
  const x=xs[i],next=xs[i+1];
  if(x<cr||next>cf)continue;
  const onDoor=side<0&&x>=doorRear;
  const target=onDoor?leaf:b;
  target.face([panel(x,side,1),panel(next,side,1),point(next,side*W*.43,H+.51),point(x,side*W*.43,H+.51)],paint,onDoor?'driver-door':'body');
 }
 for(const x of [cr,cf]){
  const left=panel(x,-1,1),right=panel(x,1,1);
  b.face([left,right,point(x,W*.43,H+.51),point(x,-W*.43,H+.51)],paint,'hood');
 }
 const roofHeight=t=>roof+shape.roof*(1-t*t);
 const roofEdge=x=>fw*(1-(suv?.02:.12)*(x<-5?(-5-x)/(-5-rr):(x+5)/(rf+5)));
 const cornerWidth=roofEdge(rf);
 for(const [base,top,direction,name] of [[cf,rf,1,'windshield'],[cr,rr,-1,'rear-window']]){
  const glassPoint=(t,v)=>{
   const curve=(1-t*t)*shape.glass;
   return point(base+(top-base)*v+direction*curve*(1-v),t*(W*.43+(cornerWidth-W*.43)*v),
    H+.5+(roofHeight(t)-H-.62)*v+curve*.25*(1-v));
  };
  if(detail&&direction===1){
   for(const [from,to] of [[-.74,-.12],[.04,.66]]){
    const pivot=glassPoint(from,.06),arm=glassPoint(from+.16,.18);
    const bladeStart=glassPoint(from+.08,.16),bladeEnd=glassPoint(to,.26);
    for(const p of [pivot,arm,bladeStart,bladeEnd]){p.x+=.18;p.z+=.15;}
    b.tube(pivot,arm,.10,.07,'#20292e',5,'wiper-arm');
    b.tube(bladeStart,bladeEnd,.13,.11,'#1b2428',5,'wiper-blade');
   }
  }
  const strips=detail?8:4;
  for(let i=0;i<strips;i++){
   const a=-1+2*i/strips,c=a+2/strips;
   const rows=detail?[0,.32,.58,.78,1]:[0,.56,1];
   for(let row=1;row<rows.length;row++){
    const lo=rows[row-1],hi=rows[row];
    b.face([glassPoint(a,lo),glassPoint(c,lo),glassPoint(c,hi),glassPoint(a,hi)],glass,name);
   }
  }
 }
 for(const side of [-1,1]){const bottom=[cr,doorRear,cf],upper=[rr,doorRear,rf];for(let i=0;i<2;i++){if(side<0&&i===1)continue;b.face([point(bottom[i],side*W*.43,H+.5),point(bottom[i+1],side*W*.43,H+.5),point(upper[i+1],side*roofEdge(upper[i+1]),roof-.12),point(upper[i],side*roofEdge(upper[i]),roof-.12)],glass,'side-window');}for(const [x,tx]of [[cr,rr],[doorRear,doorRear],[cf,rf]])b.tube(point(x,side*W*.435,H),point(tx,side*roofEdge(tx),roof),.34,.28,suv?paint:'#22313a',8,'window-pillar');b.tube(point(-L*.4,side*W*.485,4),point(L*.4,side*W*.485,4),.45,.45,suv?chrome:black,6,'sill');}
 const roofRows=detail?8:4,roofColumns=detail?6:3;
 const roofPoint=(x,t)=>({...point(x,t*roofEdge(x),roofHeight(t)),normal:{x:0,y:t*.5,z:1}});
 for(const [start,end] of [[rr,-5],[-5,rf]])for(let column=0;column<roofColumns/2;column++){
  const count=Math.ceil(roofColumns/2);
  const x=start+(end-start)*column/count,next=start+(end-start)*(column+1)/count;
  for(let row=0;row<roofRows;row++){
   const t=2*row/roofRows-1,u=2*(row+1)/roofRows-1;
   b.face([roofPoint(x,t),roofPoint(next,t),roofPoint(next,u),roofPoint(x,u)],paint,'roof');
  }
 }
 // Independently hinged driver's front door.
 leaf.face([point(doorRear,-W*.43,H+.5),point(cf,-W*.43,H+.5),point(rf,-roofEdge(rf),roof-.12),point(doorRear,-roofEdge(doorRear),roof-.12)],glass,'driver-glass');
 // The belt mouldings follow the side of the body and the opening driver's door.
 for(const side of [-1,1]){
  for(const [start,end] of [[cr,doorRear],[doorRear,cf]]){
   const target=side<0&&start===doorRear?leaf:b;
   target.tube(point(start,side*W*.434,H+.42),point(end,side*W*.434,H+.42),
    .13,.13,suv?'#667178':trim.accent,6,'window-belt');
  }
  const yy=side*(W*.496+.17);
  b.tube(point(-L*.34,yy,5.25),point(L*.30,yy,5.5),.11,.11,'#303c46',6,'rocker-trim');
 }
 if(suv)leaf.tube(point(-5,-W*.515,H-4.7),point(cf,-W*.515,H-4.7),.21,.21,'#213139',6,'suv-body-moulding');
 const hinge={x:cf,y:-W*.49};
 for(const side of [-1,1]){
  const frontDoor=side<0?leaf:b;
  const handleX=doorRear+(coupe?2.6:1.8),handleY=side*(W*.498+.27);
  const handlePaint=coupe?paint:chrome;
  frontDoor.box(handleX,handleY-.31,H-1.15,coupe?3.2:2.7,.62,.47,handlePaint,
   side<0?'driver-handle':'door-handle');
  if(!coupe)b.box(cr+2.1,handleY-.31,H-1.15,2.7,.62,.47,handlePaint,'door-handle');
 }
 for(const face of leaf.faces)b.faces.push({...face,points:face.points.map(q=>({
  ...q,
  x:hinge.x+Math.cos(door)*(q.x-hinge.x)-Math.sin(door)*(q.y-hinge.y),
  y:hinge.y+Math.sin(door)*(q.x-hinge.x)+Math.cos(door)*(q.y-hinge.y)
 }))});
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
 for(const side of [-1,1]){b.box(cf-3,side*W*.51,H+3,2,1.4,.6,black,'mirror-stem');b.sphere(cf-2,side*W*.58,H+3.5,2,1.3,1.5,paint,10,6,'mirror-housing');if(o.model!=='gt_r'){
  const z=belt(-L*.49)-1.5;
  const span=({compact:3.5,sedan:5.1,sport:4.2,g_class:2.25,hyper:5.8,police:4.8})[o.model]||4.8;
  const height=suv?1.75:.92;
  const y=side*W*.34-span/2;
  const x=-L*.495;
  b.box(x,y,z-height,.48,span,height+.12,'#2b282e','tail-lamp-housing');
  b.box(x-.1,y+.14,z-height+.13,.15,span-.28,height-.17,
   o.braking?'#ff826c':o.night>.35?'#cc4249':'#923541','tail-lamp');
  if(detail&&suv)b.box(x-.19,y+.22,z-.86,.11,span-.44,.11,'#e39187','tail-lamp-divider');
 }
 if(suv){
  const x=L*.489,z=belt(L*.49)-2.9,yy=side*W*.33,lit=o.night>.35?'#fff5d4':'#d7e7e7';
  b.sphere(x-.5,yy,z,1.23,3.24,2.88,paint,12,7,'headlamp-surround');
  b.tube(point(x+.43,yy,z),point(x+.72,yy,z),2.29,2.21,'#65767d',20,'headlamp-bezel');
  b.tube(point(x+.73,yy,z),point(x+.82,yy,z),1.98,1.98,'#25343d',20,'headlamp-housing');
  b.sphere(x+.81,yy,z,.27,1.21,.97,o.night>.35?'#bda87c':'#566d7b',12,5,'headlamp-projector');
  for(let i=0;i<20;i++){
   const a=i*Math.PI/10,c=(i+1)*Math.PI/10;
   b.tube(point(x+.88,yy+Math.cos(a)*1.8,z+Math.sin(a)*1.8),point(x+.88,yy+Math.cos(c)*1.8,z+Math.sin(c)*1.8),.13,.13,lit,5,'led-ring');
  }
  b.box(x+.08,yy-2.45,4.25,.45,4.9,1.5,'#17242b','suv-bumper-insert');
  b.tube(point(x+.57,yy-1.82,5.0),point(x+.57,yy+1.82,5.0),.13,.13,lit,6,'suv-fog-strip');
 }else if(o.model==='sport'){
  const x=L*.424,y=side*W*.37,z=bonnetHeight(x,.84)+.27;
  b.sphere(x,y,z,2.7,1.9,.53,'#354650',16,5,'headlamp-housing');
  b.sphere(x+.21,y,z+.3,2.15,1.47,.30,o.night>.35?'#fff4d0':'#a9c9d9',16,5,'headlamp');
  b.sphere(x+.35,y,z+.53,.69,.65,.20,'#eff3eb',12,4,'lamp-lens');
 }else{
  const nose=L*.501,z=belt(L*.49)-1.75,lit=o.night>.35?'#fff2c7':'#d7eaf1';
  const inner=side*(W*.34-shape.lamp),outer=side*(W*.34+shape.lamp);
  const glassFace=[point(nose,inner,z-.35),point(nose-1.02,outer,z+shape.sweep-.38),
   point(nose-.98,outer,z+shape.sweep+.62),point(nose,inner,z+.64)];
  b.face(glassFace,'#172831','headlamp-housing');
  b.tube(point(nose+.16,inner,z+.11),point(nose-.83,outer,z+shape.sweep+.18),.20,.24,lit,7,'headlamp');
  if(sports){
   const start=L*.405,end=L*.482;
   const lens=(u,v,lift)=>{
    const x=start+(end-start)*u;
    const inner=.79-.26*u,outer=.93-.10*u;
    const t=inner+(outer-inner)*v;
    return point(x,side*t*(width(x)-.58),bonnetHeight(x,t)+lift);
   };
   for(let i=0;i<6;i++){
    const a=i/6,c=(i+1)/6;
    b.face([lens(a,0,.23),lens(c,0,.23),lens(c,1,.23),lens(a,1,.23)],'#172933','headlamp-fender');
    b.tube(lens(a,.47,.32),lens(c,.47,.32),.10,.12,lit,5,'headlamp');
   }

  }
  if(detail)for(let n=0;n<fascia.projectors;n++){
   const t=(n+1)/(fascia.projectors+1);
   b.sphere(nose+.22-t,inner+(outer-inner)*t,z-.15+shape.sweep*t,.24,.37,.25,lit,6,4,'lamp-lens');
  }
 }}

 if(suv&&detail){
  for(const axle of p.axles)for(const side of [-1,1]){
   for(let i=0;i<12;i++){
    const a=i*Math.PI/12,c=(i+1)*Math.PI/12;
    const lip=(angle,radius)=>point(axle+Math.cos(angle)*radius,side*(W*.50+.15),r+Math.sin(angle)*radius);
    b.face([lip(a,r+.75),lip(c,r+.75),lip(c,r+1.32),lip(a,r+1.32)],'#303a40','fender-flare');
   }
  }
 }
 const bumperDepth=suv?1.15:.76;
 for(const end of [-1,1]){
  for(let i=0;i<8;i++){
   const t=i/4-1,u=t+.25;
   const lipWidth=W*.46-p.rake*.52;
   const edge=(v,upper)=>point(end*(L*.497+bumperDepth*(1-v*v)),v*lipWidth,p.bumper+(upper?.55:-.13));
   const join=v=>point(end*L*.489,v*lipWidth,p.bumper+.48);
   const lowA=edge(t,false),lowB=edge(u,false),highA=edge(t,true),highB=edge(u,true);
   b.face([lowA,lowB,highB,highA],suv?'#788487':'#28343c','bumper-lip');
   b.face([highA,highB,join(u),join(t)],'#28343c','bumper-return');

  }
 }
 if(suv){
  const x=L*.502,y=W*.24;
  b.face([point(x-.1,-y,3.6),point(x-.1,y,3.6),point(x+.86,y*.72,2.5),point(x+.86,-y*.72,2.5)],'#8b999e','suv-skid-plate');
  for(const side of [-1,1]){
   const t=side*.77;
   for(let i=0;i<5;i++){
    const start=cf+2+(L*.42-cf-2)*i/5,end=cf+2+(L*.42-cf-2)*(i+1)/5;
    const mark=x=>point(x,t*(width(x)-.58),bonnetHeight(x,t)+.10);
    b.tube(mark(start),mark(end),.075,.075,'#26343a',5,'hood-shutline');
   }
   for(const [start,end] of [[-L*.43,doorRear],[doorRear,cf]]){
    const target=side<0&&start===doorRear?leaf:b;
    // The door moulding on the opening side is emitted below with its hinge transform.
    if(target===leaf)continue;
    b.tube(point(start,side*W*.515,H-4.7),point(end,side*W*.515,H-4.7),.21,.21,'#213139',6,'suv-body-moulding');
   }

  }
 }
 if(o.model==='hyper'){
  // Trace the curved side signature against the actual side panel.
  const outline=[[-23,.34],[-25,.62],[-23,.88],[-18,.97],[-12,.91],
   [-7,.78],[-4,.61],[-5,.44],[-10,.32],[-16,.27],[-23,.34]];
  for(const side of [-1,1])for(let i=1;i<outline.length;i++){
   const [x0,h0]=outline[i-1],[x1,h1]=outline[i];
   const a=panel(x0,side,h0),c=panel(x1,side,h1);
   a.y+=side*.19;c.y+=side*.19;
   b.tube(a,c,.19,.19,'#b8c8cd',6,'hyper-side-arc');
  }
  const nose=L*.502,grilleZ=p.bumper+1.84;
  for(let i=0;i<16;i++){
   const a=i*Math.PI/8,c=(i+1)*Math.PI/8;
   b.tube(point(nose,Math.cos(a)*2.75,grilleZ+Math.sin(a)*1.66),
    point(nose,Math.cos(c)*2.75,grilleZ+Math.sin(c)*1.66),.15,.15,
    '#a6b7bf',5,'hyper-grille-surround');
  }
 }
 if(suv){
  for(const side of [-1,1]){
   b.box(-23.0,side*W*.418-.20,H+.1,1.28,.4,roof-H-.32,paint,'utility-quarter-pillar');
   b.box(L*.345,side*W*.33-.55,belt(L*.345)+.9,2.2,1.1,.42,
    o.night>.35?'#f5b762':'#b57636','utility-fender-marker');
  }
 }
 const back=-L*.492;
 for(const side of [-1,1]){
  const seamY=side*(W*.501+.47);
  for(const x of (coupe?[doorRear,cf]:[cr,doorRear,cf]))b.tube(point(x,seamY,Math.max(5,arch(x))),point(x,seamY,H-.4),.075,.075,'#34464d',5,'panel-seam');
  if(suv)b.box(-L*.23,side*W*.50-(side<0?1.3:0),3.4,L*.46,1.3,.52,black,'running-board');
  if(o.model==='gt_r')for(const offset of [.23,.36]){
   const y=side*W*offset,z=belt(back)-1.45;
   b.tube(point(back,y,z),point(back-.55,y,z),1.12,1.12,o.braking?'#ff8976':'#c34350',16,'round-tail');
  }
 }
 for(const side of [-1,1]){
  const y=side*W*(o.model==='gt_r'?.18:.28);
  const z=p.bumper+1.12;
  b.box(-L*.518,y-.64,z,.16,1.28,.37,o.reversing?'#fff5d9':'#677880','reverse-light');
 }
 if(o.model==='hyper'){
  b.box(-L*.513,-W*.27,belt(-L*.49)-1.65,.16,W*.54,.29,o.braking?'#ff8d73':'#c6424b','full-width-tail-light');
 }else if(o.model!=='g_class'){
  const width=o.model==='gt_r'?5.2:4.1;
  b.box(-L*.508,-width/2,belt(-L*.49)-.74,.16,width,.24,o.braking?'#ff947c':'#672a34','center-stop-light');
 }
 b.box(back-.6,-W*.41,p.bumper,.86,W*.82,1.23,'#344049','rear-bumper');
 for(const end of [-1,1]){
  const x=end*(L*.502+bumperDepth),y=end*3.9;
  const bottom=sports?p.bumper+.78:3.95,top=bottom+1.48;
  b.box(x-.13,-4.04,bottom-.09,.26,8.08,1.66,'#253039','plate-holder');
  const plate=x+end*.143;
  imageFace(b,[point(plate,y,bottom),point(plate,-y,bottom),point(plate,-y,top),point(plate,y,top)],material('plate',o.model),'license-plate');
 }
 if(suv){b.tube(point(-L*.51,0,17),point(-L*.57,0,17),6,6,black,24,'spare-tire');b.tube(point(-L*.57,0,17),point(-L*.59,0,17),4.7,4.7,paint,24,'spare-cover');}bodyTrim(b,o,{...m,roof},trim,belt,point);
 if(o.model==='police'){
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
 const rgb=/^#[0-9a-f]{6}$/i.test(paint)?[1,3,5].map(i=>parseInt(paint.slice(i,i+2),16)/255):[.3,.4,.45];for(const f of b.faces){if(['body','hood','roof','driver-door','spare-cover','arch-lip'].includes(f.name)){for(const q of f.points){const n=q.normal||{x:0,y:0,z:1};const reflection=Math.max(0,n.z*.76-n.y*.34+n.x*.24);const height=Math.min(1,q.z/Math.max(1,H));const glint=reflection**3;const k=.48+.38*height+.2*reflection;q.tint=rgb.map((c,i)=>Math.min(1,c*k+reflection*[.10,.14,.19][i]+glint*.12)).concat(1);}}if(['windshield','rear-window','side-window','driver-glass'].includes(f.name))for(const q of f.points){const k=Math.max(0,Math.min(1,(q.z-H)/(roof-H)));const reflection=Math.exp(-((k-.7)**2)/.044);q.tint=[.08+k*.12+reflection*.07,.15+k*.19+reflection*.10,.20+k*.24+reflection*.12,1];}}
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
 const cabinTrim=trims[o.model]||trims.sedan;
 for(const side of [-1,1]){
  const y=side*W*.44;
  b.tube(point(cr+1,y,H-1.25),point(cf-4,y,H-1.25),.13,.13,cabinTrim.accent,6,'door-inlay');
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
 const skin=root.SCMFirstPersonArt?.skinTexture?.();if(skin)for(const f of b.faces)if(['driver-arm','driver-hand','driver-finger'].includes(f.name)){f.image=skin;f.color=[.92,.92,.92,1];for(const p of f.points){const center=wheel.y+(p.y>wheel.y?radius:-radius);p.u=Math.max(0,Math.min(1,.5+(p.y-center)/2));p.v=Math.max(0,Math.min(1,f.name==='driver-arm'?(p.z-H+2)/(roof-H+2):.5+(p.z-wheel.z)/2));if(p.tint){const light=Math.min(1,p.tint[0]/.76);p.tint=[light,light,light,1];}}} b.box(cf,-W*.43,H,L*.48-cf,W*.86,.5,o.color||'#4c636d','visible-hood');applySuspension(b.faces,o.suspension);return M.transform(b.faces,o).map(f=>({...f,vehicleOwner:o.owner,vehicleItem:o.item||o.model}));}
root.SCMVehicleModels={create,profiles,material,suspension};if(typeof module!=='undefined')module.exports=root.SCMVehicleModels;
})(typeof window!=='undefined'?window:globalThis);
