/* SCM City 2.5D. Projection changes presentation, never authoritative coordinates. */
(function(root){
'use strict';
const SHEAR=-.28,FLAT=.72,frames={buildings:[],nature:[],fronts:[]},tints=new Map(),materials=new Map();let loading=null,revision=0;
const project=(x,y)=>({x:x+SHEAR*y,y:FLAT*y});
const unproject=(x,y)=>({x:x-SHEAR*y/FLAT,y:y/FLAT});
function apply(ctx){ctx.transform(1,0,SHEAR,FLAT,0,0);}
function billboard(ctx,x,y,draw){ctx.save();ctx.translate(x,y);ctx.transform(1,0,-SHEAR/FLAT,1/FLAT,0,0);try{draw();}finally{ctx.restore();}}
function heading(angle){const p=project(Math.cos(angle),Math.sin(angle));return Math.atan2(p.y,p.x);}
function bounds(camera,screen,pad=0){const corners=[[-1,-1],[1,-1],[-1,1],[1,1]].map(([x,y])=>unproject(x*screen.w/(2*camera.z),y*screen.h/(2*camera.z)));return {x:camera.x+Math.min(...corners.map(p=>p.x))-pad,y:camera.y+Math.min(...corners.map(p=>p.y))-pad,w:Math.max(...corners.map(p=>p.x))-Math.min(...corners.map(p=>p.x))+pad*2,h:Math.max(...corners.map(p=>p.y))-Math.min(...corners.map(p=>p.y))+pad*2};}
function surface(w,h){const c=document.createElement('canvas');c.width=w;c.height=h;return c;}
function split(image,cols,rows,maxEdge){const out=[],tw=image.width/cols,th=image.height/rows;for(let r=0;r<rows;r++)for(let c=0;c<cols;c++){const raw=surface(Math.ceil(tw),Math.ceil(th)),g=raw.getContext('2d');g.drawImage(image,c*tw,r*th,tw,th,0,0,raw.width,raw.height);const bytes=g.getImageData(0,0,raw.width,raw.height).data;let x0=raw.width,y0=raw.height,x1=0,y1=0;for(let y=0;y<raw.height;y++)for(let x=0;x<raw.width;x++)if(bytes[(y*raw.width+x)*4+3]>64){x0=Math.min(x0,x);x1=Math.max(x1,x);y0=Math.min(y0,y);y1=Math.max(y1,y);}if(x1<=x0||y1<=y0){out.push(null);continue;}const w=x1-x0+1,h=y1-y0+1,k=Math.min(1,maxEdge/Math.max(w,h)),frame=surface(Math.ceil(w*k),Math.ceil(h*k));frame.getContext('2d').drawImage(raw,x0,y0,w,h,0,0,frame.width,frame.height);out.push(frame);}return out;}
function image(src){return new Promise(resolve=>{const i=new Image();i.onload=()=>resolve(i);i.onerror=()=>resolve(null);i.src=src;});}
function load(){return loading||(loading=Promise.all([image('/assets/city/city-buildings-v24.webp'),image('/assets/city/city-nature-v24.webp'),image('/assets/city/facades-v27.webp')]).then(([b,n,f])=>{if(b)frames.buildings=split(b,3,4,480);if(n)frames.nature=split(n,4,2,384);if(f)frames.fronts=split(f,2,2,1024);revision++;return !!b;}));}
function emission(frame){if(frame._emission)return frame._emission;const c=surface(frame.width,frame.height),g=c.getContext('2d');g.drawImage(frame,0,0);const pixels=g.getImageData(0,0,c.width,c.height);for(let i=0;i<pixels.data.length;i+=4){const d=pixels.data,r=d[i],green=d[i+1],b=d[i+2];if(!(r>165&&green>115&&b<155&&r-b>55))d[i+3]=0;}g.putImageData(pixels,0,0);frame._emission=c;return c;}
function tinted(frame,night){if(!frame)return null;const bucket=night>.65?2:night>.25?1:0;if(!bucket)return frame;const key=frame._key+':'+bucket;if(tints.has(key)){const v=tints.get(key);tints.delete(key);tints.set(key,v);return v;}const c=surface(frame.width,frame.height),g=c.getContext('2d');g.drawImage(frame,0,0);g.globalCompositeOperation='source-atop';g.fillStyle=bucket===2?'#15314d70':'#34475728';g.fillRect(0,0,c.width,c.height);g.globalCompositeOperation='source-over';g.globalAlpha=.75;g.drawImage(emission(frame),0,0);tints.set(key,c);while(tints.size>48)tints.delete(tints.keys().next().value);return c;}
function frame(group,index,night){const f=frames[group][index];if(f)f._key=group+':'+index;return tinted(f,night);}
function polygon(ctx,points,color,stroke){ctx.beginPath();points.forEach((p,i)=>i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y));ctx.closePath();ctx.fillStyle=color;ctx.fill();if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=.8;ctx.stroke();}}
function glow(ctx,x,y,r,color){const g=ctx.createRadialGradient(x,y,0,x,y,r);g.addColorStop(0,color);g.addColorStop(1,'#ffca7d00');ctx.fillStyle=g;ctx.fillRect(x-r,y-r,r*2,r*2);}
function buildingIndex(b,index=0){if(b.kind==='bank')return 3;if(b.architecture==='showroom')return 4;if(b.kind==='arena')return 5;if(b.kind==='clothing')return 6;if(b.name?.includes('МЕБЕЛЬ'))return 7;if(b.kind==='grocery'||b.kind==='cinema')return 8;if(['hospital','pharmacy'].includes(b.kind))return 9;if(b.kind==='council'||b.architecture==='heritage')return 10;if(b.kind==='casino')return 11;if(b.kind==='realty')return 0;if(b.kind==='housing')return b.architecture==='glass'?2:1;if(b.architecture==='villa')return 7;return -1;}
function shadow(ctx,b,night){if(['park','waterfront','fuel','impound','cover','fair','stadium'].includes(b.kind))return;const reach=night>.65?13:60,height=Math.min(100,b.h*.35);polygon(ctx,[{x:b.x,y:b.y},{x:b.x+b.w,y:b.y},{x:b.x+b.w+reach,y:b.y+height},{x:b.x+b.w+reach,y:b.y+b.h+height},{x:b.x+reach,y:b.y+b.h+height},{x:b.x,y:b.y+b.h}],night>.65?'#07151a26':'#26363233');}
// All four walls use the authoritative plot, rather than a free-floating sprite rectangle.
function buildingGeometry(b){
 const residential=['housing','realty'].includes(b.kind),height=b.kind==='repair'?73:residential?Math.min(315,Math.max(235,b.w*.62)):Math.min(215,Math.max(145,b.w*.44));
 const back=project(0,-b.h),base=[{x:0,y:0},{x:b.w,y:0},{x:b.w+back.x,y:back.y},{x:back.x,y:back.y}];
 return {x:b.x,y:b.y+b.h,height,base,roof:base.map(p=>({x:p.x,y:p.y-height}))};
}
const facadeTops=[.25,.29,.25,.35,.35,.34,.34,.32,.32,.34,.39,.36];
const buildingSurfaces=new Map();let buildingPixels=0;
function premiumFront(b,night=0){const index=b.kind==='casino'?0:b.kind==='bank'&&b.name?.includes('Е-БАНК')?1:b.kind==='fuel'?2:b.kind==='clothing'?3:-1;return index<0?null:frame('fronts',index,night);}
function buildingSurface(b,kind,asset,geometry,night){
 const {height,base,roof}=geometry,w=b.w,back=base[3],doorOffset=b.door?b.door[0]-b.x:w/2,key=[b.name,kind,w,b.h,height,doorOffset,night>.65?2:night>.25?1:0].join(':');
 if(buildingSurfaces.has(key)){const cached=buildingSurfaces.get(key);buildingSurfaces.delete(key);buildingSurfaces.set(key,cached);return cached;}
 const top=back.y-height-2,image=surface(Math.ceil(w+back.x+4),Math.ceil(-top+2)),ctx=image.getContext('2d');ctx.translate(2,-top);
  // Right wall and roof meet the same ground corners used for collisions and paving.
  const side=ctx.createLinearGradient(w,0,w+back.x,back.y);side.addColorStop(0,night>.65?'#3b4b50':'#827d70');side.addColorStop(1,night>.65?'#293d45':'#b5ac96');
  polygon(ctx,[base[1],base[2],roof[2],roof[1]],side,'#35484b');
  const floors=Math.max(1,Math.floor(height/65));for(let floor=0;floor<floors;floor++)for(let n=1;n<=Math.max(1,Math.floor(b.h/65));n++){const t=n/(Math.floor(b.h/65)+1),a={x:w+back.x*t,y:back.y*t-height+22+floor*61};polygon(ctx,[a,{x:a.x+back.x*.085,y:a.y+back.y*.085},{x:a.x+back.x*.085,y:a.y+back.y*.085+27},{x:a.x,y:a.y+27}],night>.25?'#d4b779':'#597778','#495958');}
  polygon(ctx,roof,night>.65?'#455357':'#747e7d','#c2c4b4');
  ctx.save();polygon(ctx,roof,'#00000000');ctx.clip();for(let dy=20;dy<b.h;dy+=35){const a=project(0,-dy);ctx.strokeStyle='#cdd0bc24';ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(a.x,a.y-height);ctx.lineTo(a.x+w,a.y-height);ctx.stroke();}ctx.restore();
  // Small rooftop plant, grounded in the roof plane.
  for(const u of [.22,.72]){const q=project(w*u,-b.h*.55),xx=q.x,yy=q.y-height;polygon(ctx,[{x:xx,y:yy},{x:xx+30,y:yy},{x:xx+37,y:yy-18},{x:xx+7,y:yy-18}],'#969e96','#c0c3b1');polygon(ctx,[{x:xx,y:yy},{x:xx+30,y:yy},{x:xx+30,y:yy+10},{x:xx,y:yy+10}],'#525f62');for(let j=4;j<27;j+=5){ctx.fillStyle='#34464b';ctx.fillRect(xx+j,yy+2,2,6);}}
  // Use just the original front artwork. Its baked side and roof must not move the base.
  const premium=premiumFront(b,night);if(premium){ctx.drawImage(premium,0,-height,w,height);}else{
  const facadeTop=facadeTops[kind]||.34;ctx.fillStyle=night>.65?'#5b6260':'#c1b69b';ctx.fillRect(0,-height,w,height);
  if(w<=650){ctx.drawImage(asset,asset.width*.065,asset.height*facadeTop,asset.width*.755,asset.height*(.975-facadeTop),0,-height,w,height);}else{
   const centerWidth=380,left=(w-centerWidth)/2;ctx.drawImage(asset,asset.width*.065,asset.height*facadeTop,asset.width*.755,asset.height*(.975-facadeTop),left,-height,centerWidth,height);
   for(const [start,end]of [[0,left],[left+centerWidth,w]]){ctx.fillStyle=night>.65?'#354a50':'#626a66';ctx.fillRect(start,-height,end-start,height*.24);for(let x=start;x<end-5;x+=105){const ww=Math.min(96,end-x-5);ctx.drawImage(asset,asset.width*.09,asset.height*(facadeTop+.19),asset.width*.22,asset.height*(.96-facadeTop-.19),x+4,-height*.76,ww,height*.73);ctx.fillStyle='#c5bd9c';ctx.fillRect(x,-height*.76,4,height*.76);}}
  }

  }
  if(Math.abs(doorOffset-w/2)>60&&doorOffset>28&&doorOffset<w-28){ctx.fillStyle='#354a4e';ctx.fillRect(doorOffset-20,-65,40,65);ctx.fillStyle=night>.25?'#ba9d65':'#829e99';ctx.fillRect(doorOffset-16,-61,32,57);ctx.fillStyle='#dfce99';ctx.fillRect(doorOffset+9,-30,3,6);}
  ctx.fillStyle=night>.65?'#53605e':'#9c9a88';ctx.fillRect(0,-5,w,5);ctx.strokeStyle='#e4d7b966';ctx.lineWidth=2;ctx.strokeRect(0,-height,w,height);

 const cached={image,x:-2,y:top,pixels:image.width*image.height};buildingSurfaces.set(key,cached);buildingPixels+=cached.pixels;
 while(buildingPixels>6000000||buildingSurfaces.size>20){const first=buildingSurfaces.keys().next().value,old=buildingSurfaces.get(first);buildingSurfaces.delete(first);buildingPixels-=old.pixels;}
 return cached;
}
function drawBuilding(ctx,b,index,night,player){const kind=buildingIndex(b,index),asset=frame('buildings',kind,night);if(!asset)return false;
 const geometry=buildingGeometry(b),{x,y,height,base,roof}=geometry,w=b.w,back=base[3];
 const p=player?project(player.x-x,player.y-y):null,fade=p&&player.y<y&&p.x>-8&&p.x<w+back.x+8&&p.y>back.y-height&&p.y<0;
 const cached=buildingSurface(b,kind,asset,geometry,night);
 billboard(ctx,x,y,()=>{ctx.save();if(fade)ctx.globalAlpha=.3;ctx.drawImage(cached.image,cached.x,cached.y);ctx.restore();});
 if(night>.25){glow(ctx,x+w/2,y+8,40,'#f7c47b20');}return true;}
const facades=new Map();
function facadeTexture(b,night=0){const premium=premiumFront(b,night);if(premium)return premium;const index=buildingIndex(b),asset=frame('buildings',index,night);if(!asset)return null;const key=[index,b.w,b.h,night>.65?2:night>.25?1:0].join(':');if(facades.has(key))return facades.get(key);const geometry=buildingGeometry(b),cached=buildingSurface(b,index,asset,geometry,night),c=surface(Math.min(1024,b.w*2),geometry.height*2),g=c.getContext('2d');g.drawImage(cached.image,2,-cached.y-geometry.height,b.w,geometry.height,0,0,c.width,c.height);if(b.kind==='casino'){g.save();g.scale(c.width/1024,c.height/430);g.fillStyle='#183b3a';g.fillRect(0,0,1024,100);g.strokeStyle='#d4b975';g.lineWidth=4;g.strokeRect(6,6,1012,418);g.font='bold 55px Georgia';g.textAlign='center';g.fillStyle='#f0d590';g.fillText('SCM CASINO',512,69);g.restore();}facades.set(key,c);while(facades.size>24)facades.delete(facades.keys().next().value);return c;}
function natureTexture(index,night=0){return frame('nature',index,night);}
function drawNature(ctx,index,x,y,height,night=0,player=null){const asset=frame('nature',index,night);if(!asset)return false;const width=height*asset.width/asset.height;const p=player?project(player.x-x,player.y-y):null;billboard(ctx,x,y,()=>{if(index<4&&p&&player.y<y&&Math.abs(p.x)<width*.4&&p.y>-height&&p.y<0)ctx.globalAlpha=.45;ctx.drawImage(asset,-width/2,-height,width,height);ctx.globalAlpha=1;if(index===5&&night>.25)glow(ctx,0,-height*.82,12,'#ffe0a080');});return true;}
function treeShadow(ctx,x,y,s,night){ctx.fillStyle=night>.65?'#0b23271c':'#293b3429';ctx.beginPath();ctx.ellipse(x+16*s,y+10*s,25*s,11*s,.45,0,Math.PI*2);ctx.fill();ctx.fillStyle=night>.65?'#263a2d':'#596443';ctx.beginPath();ctx.ellipse(x,y,9*s,5*s,0,0,Math.PI*2);ctx.fill();}
function roadBounds(r,pad=0){return{x:Math.min(r.x1,r.x2)-(r.x1===r.x2?r.half+pad:pad),y:Math.min(r.y1,r.y2)-(r.y1===r.y2?r.half+pad:pad),w:Math.abs(r.x2-r.x1)+(r.x1===r.x2?2*(r.half+pad):2*pad),h:Math.abs(r.y2-r.y1)+(r.y1===r.y2?2*(r.half+pad):2*pad)};}
function decorRadius(type){return type==='tree'?12:type==='lamp'?5:type==='bench'?24:type==='flowers'?18:33;}
function decorationFits(map,type,x,y,s=1){const radius=decorRadius(type)*s;
 const intersects=b=>x+radius>b.x&&x-radius<b.x+b.w&&y+radius>b.y&&y-radius<b.y+b.h;
 if(x-radius<0||y-radius<0||x+radius>map.w||y+radius>map.h)return false;
 if((map.roads||[]).some(r=>intersects(roadBounds(r,5))))return false;
 if((map.parking||[]).some(intersects)||(map.parking_areas||[]).some(intersects))return false;
 if((map.walkways||[]).some(p=>intersects({x:Math.min(p.from[0],p.to[0])-p.width/2,y:Math.min(p.from[1],p.to[1])-p.width/2,w:Math.abs(p.from[0]-p.to[0])+p.width,h:Math.abs(p.from[1]-p.to[1])+p.width})))return false;
 if((map.buildings||[]).some(b=>b.kind!=='park'&&intersects(b)))return false;
 return true;
}
function decorations(map,onRoad){const out=[],seen=new Set(),add=(type,x,y,s=1,variant=0)=>{
 if(!decorationFits(map,type,x,y,s)||onRoad(x,y))return;const key=type+':'+x+':'+y;if(seen.has(key))return;
 const r=decorRadius(type)*s;if(out.some(d=>Math.hypot(d.x-x,d.y-y)<decorRadius(d.type)*d.s+r+6))return;
 seen.add(key);out.push({type,x,y,s,variant});};
 // Reserve functional seats first, so trees never swallow a place where players can sit.
 for(const bench of map.benches||[]){add('bench',bench.x,bench.y);add('lamp',bench.x+48,bench.y+4);}
 for(const r of map.roads||[]){if(r.kind!=='street')continue;const horizontal=r.y1===r.y2,length=Math.hypot(r.x2-r.x1,r.y2-r.y1);for(let d=150;d<length-100;d+=260)for(const sign of [-1,1])add('lamp',horizontal?r.x1+d:r.x1+sign*(r.half+12),horizontal?r.y1+sign*(r.half+12):r.y1+d,.85);}
 for(const b of map.buildings||[])if(b.kind==='park'){
  const pathClear=(x,y)=>Math.abs(x-(b.x+b.w/2))>42&&Math.abs(y-(b.y+b.h/2))>42;
  for(let x=b.x+86;x<b.x+b.w-60;x+=145)for(const y of [b.y+100,b.y+b.h-95])if(pathClear(x,y))add('tree',x,y,1.1,Math.floor(x/145)%4);
  for(const x of [b.x+82,b.x+b.w-82])for(let y=b.y+240;y<b.y+b.h-130;y+=155)if(pathClear(x,y))add('tree',x,y,1,Math.floor(y/155)%3);
  // Keep the central walking cross unobstructed, including its fountain.
  add('fountain',b.x+b.w*.7,b.y+b.h*.32);
 }
 for(let x=150;x<1700;x+=170){add('tree',x,35,.9,Math.floor(x/170)%4);if(x<600||x>1200)add('tree',x,1360,1,Math.floor(x/170)%3);}
 for(const x of [72,570,1150,1720])for(const y of [390,905,1070]){add('tree',x,y,.9,(x+y)%3);add('lamp',x+35,y+10);}
 for(const b of map.buildings||[])if(!['park','waterfront','fuel','impound','fair','stadium','repair'].includes(b.kind)){for(const dx of [30,b.w-30])add('flowers',b.x+dx,b.y+b.h+25,.7);add('lamp',b.x+b.w+26,b.y+b.h+20,.9);}
 return out;
}
function material(kind,night=0){const bucket=night>.65?2:night>.25?1:0,key=kind+bucket;if(materials.has(key))return materials.get(key);const c=surface(128,128),g=c.getContext('2d');g.fillStyle=kind==='asphalt'?(bucket===2?'#29373d':'#4f5b5e'):kind==='grass'?(bucket===2?'#294838':'#849c67'):'#b9b7a1';g.fillRect(0,0,128,128);let seed=3719;for(let i=0;i<2200;i++){seed=(Math.imul(seed,1664525)+1013904223)>>>0;const x=seed%128;seed=(Math.imul(seed,1664525)+1013904223)>>>0;const y=seed%128;g.fillStyle=i%2?'#e4e6ce09':'#152a310b';g.fillRect(x,y,kind==='grass'?2:1,1);}const p=g.createPattern(c,'repeat');materials.set(key,p);return p;}
function park(ctx,b,night){ctx.fillStyle=night>.65?'#263e35':'#7b9566';ctx.beginPath();ctx.roundRect(b.x,b.y,b.w,b.h,22);ctx.fill();const g=ctx.createLinearGradient(b.x,b.y,b.x+b.w,b.y+b.h);g.addColorStop(0,night>.65?'#344d38':'#9aad76');g.addColorStop(1,night>.65?'#1e3c32':'#658653');ctx.fillStyle=g;ctx.fillRect(b.x+14,b.y+14,b.w-28,b.h-28);ctx.save();ctx.globalAlpha=.45;ctx.fillStyle=material('grass',night);ctx.fillRect(b.x+14,b.y+14,b.w-28,b.h-28);ctx.restore();const path=()=>{ctx.beginPath();ctx.roundRect(b.x+40,b.y+40,b.w-80,b.h-80,26);ctx.moveTo(b.x+b.w/2,b.y);ctx.lineTo(b.x+b.w/2,b.y+b.h);ctx.moveTo(b.x,b.y+b.h/2);ctx.lineTo(b.x+b.w,b.y+b.h/2);};path();ctx.lineWidth=36;ctx.strokeStyle='#657456';ctx.stroke();path();ctx.lineWidth=28;ctx.strokeStyle=night>.65?'#78806d':'#c7bea2';ctx.stroke();for(let i=0;i<700;i++){const x=b.x+20+i*137%(b.w-40),y=b.y+20+i*251%(b.h-40);ctx.fillStyle=i%3?'#36583b1c':'#d8dfb42e';ctx.fillRect(x,y,2,1);}}
function pond(ctx,b,time,night){const {x,y,w,h}=b,bridge=b.bridge||{x:x-16,y:y+h/2-24,w:w+32,h:48};ctx.fillStyle='#b6b39a';ctx.beginPath();ctx.roundRect(x-7,y-7,w+14,h+14,32);ctx.fill();const g=ctx.createLinearGradient(x,y,x+w,y+h);g.addColorStop(0,night>.65?'#294e60':'#79b0ac');g.addColorStop(.45,night>.65?'#285568':'#4f959b');g.addColorStop(1,night>.65?'#1c394b':'#2d6a7d');ctx.fillStyle=g;ctx.beginPath();ctx.roundRect(x+5,y+5,w-10,h-10,28);ctx.fill();ctx.save();ctx.clip();for(let i=0;i<14;i++){ctx.strokeStyle=i%2?'#dce7c93a':'#123d591d';ctx.lineWidth=1.2;ctx.beginPath();ctx.ellipse(x+w*(.15+(i*.071)% .7),y+14+(i*27+time*3)% (h-28),15+i%4*7,2,0,0,Math.PI*2);ctx.stroke();}ctx.restore();
 ctx.fillStyle='#6d513a';ctx.fillRect(bridge.x,bridge.y,bridge.w,bridge.h);for(let xx=bridge.x+2;xx<bridge.x+bridge.w;xx+=9){ctx.fillStyle=Math.floor(xx/9)%2?'#c09c6c':'#ae8a5e';ctx.fillRect(xx,bridge.y+2,7,bridge.h-4);}for(const yy of [bridge.y,bridge.y+bridge.h]){ctx.strokeStyle='#6e533b';ctx.lineWidth=3;ctx.beginPath();ctx.moveTo(bridge.x,yy-11);ctx.quadraticCurveTo(bridge.x+bridge.w/2,yy-23,bridge.x+bridge.w,yy-11);ctx.stroke();for(let xx=bridge.x;xx<=bridge.x+bridge.w;xx+=35){ctx.fillStyle='#75593d';ctx.fillRect(xx,yy-14,3,17);}}}
function drawCar(ctx,options){if(root.SCMVehicleSprites?.ready&&root.SCMVehicleSprites.draw(ctx,options,root.SCMCityArt))return true;if(root.SCMVehicleArt)return root.SCMVehicleArt.draw(ctx,options,root.SCMCityArt);return legacyCar(ctx,options);}
function legacyCar(ctx,{x,y,angle,color='#667985',model='sedan',braking=false,night=0,condition=100,now=0}){const suv=model==='g_class',sport=['sport','gt_r','hyper'].includes(model),L=suv?64:sport?68:62,W=suv?35:32,H=suv?15:10,c=Math.cos(angle),s=Math.sin(angle),point=(f,r,z=0)=>{const p=project(c*f-s*r,s*f+c*r);return{x:p.x,y:p.y-z};};
 billboard(ctx,x,y,()=>{const hull=[point(L/2,-W/2),point(L/2,W/2),point(-L/2,W/2),point(-L/2,-W/2)],top=hull.map(p=>({x:p.x,y:p.y-H}));polygon(ctx,hull.map(p=>({x:p.x+6,y:p.y+6})),'#10202b55');
  for(const f of [-L*.3,L*.3])for(const r of [-W*.51,W*.51]){const p=point(f,r,3);ctx.fillStyle='#111e25';ctx.beginPath();ctx.ellipse(p.x,p.y,5,6,0,0,Math.PI*2);ctx.fill();ctx.fillStyle='#9fa6a4';ctx.beginPath();ctx.ellipse(p.x,p.y,2,3,0,0,Math.PI*2);ctx.fill();}
  const shade=ctx.createLinearGradient(-30,-30,35,20);shade.addColorStop(0,color);shade.addColorStop(1,'#263c46');for(let i=0;i<4;i++){const j=(i+1)%4;if(hull[i].y+hull[j].y>0)polygon(ctx,[hull[i],hull[j],top[j],top[i]],shade,'#172b3766');}polygon(ctx,top,color,'#172b3777');
  const hood=[point(L*.22,-W*.43,H+1),point(L*.46,-W*.35,H),point(L*.46,W*.35,H),point(L*.22,W*.43,H+1)];polygon(ctx,hood,'#ffffff1e');
  const cabin=[point(10,-12,H+2),point(10,12,H+2),point(-18,12,H+2),point(-18,-12,H+2)],roof=[point(2,-10,H+10),point(2,10,H+10),point(-14,10,H+10),point(-14,-10,H+10)],glass=ctx.createLinearGradient(-20,-30,20,0);glass.addColorStop(0,'#c7e0df');glass.addColorStop(.45,'#527e91');glass.addColorStop(1,'#223e51');for(let i=0;i<4;i++){const j=(i+1)%4;polygon(ctx,[cabin[i],cabin[j],roof[j],roof[i]],glass,'#b9cccb66');}polygon(ctx,roof,color,'#d4e0d166');polygon(ctx,[point(-12,-7,H+11),point(0,-7,H+11),point(0,-3,H+11),point(-12,-3,H+11)],'#f4e9c132');
  for(const r of [-W*.34,W*.34]){const f=point(L*.48,r,H-1),back=point(-L*.49,r,H-1);ctx.fillStyle=night>.35?'#fff1b2':'#e5e2ca';ctx.beginPath();ctx.ellipse(f.x,f.y,3,1.9,heading(angle),0,Math.PI*2);ctx.fill();ctx.fillStyle=braking?'#ff4c3d':'#b34d45';ctx.beginPath();ctx.ellipse(back.x,back.y,3,1.6,heading(angle),0,Math.PI*2);ctx.fill();if(braking)glow(ctx,back.x,back.y,12,'#ff5b3b40');}
  const bumper=point(L*.5,0,H-2);ctx.strokeStyle='#b8c7c566';ctx.lineWidth=1;ctx.beginPath();const ba=point(L*.5,-W*.35,H-2),bb=point(L*.5,W*.35,H-2);ctx.moveTo(ba.x,ba.y);ctx.lineTo(bb.x,bb.y);ctx.stroke();if(model==='police'){const a=point(-4,-8,H+12),b=point(-4,8,H+12),flash=Math.floor(now/230)%2;polygon(ctx,[{x:a.x-2,y:a.y-2},{x:b.x-2,y:b.y-2},{x:b.x+2,y:b.y+2},{x:a.x+2,y:a.y+2}],flash?'#ed7264':'#6db5ee');}
  if(condition<85){ctx.strokeStyle='#b2b6b080';ctx.lineWidth=1;for(let i=0;i<Math.min(7,Math.ceil((100-condition)/12));i++){const p=point(-20+i*6,8,H+3);ctx.beginPath();ctx.moveTo(p.x,p.y);ctx.lineTo(p.x+4,p.y+3);ctx.stroke();}}
 });if(night>.35){for(const r of [-W*.3,W*.3]){const a={x:x+c*L/2-s*r,y:y+s*L/2+c*r},v={x:x+c*(L/2+100)-s*(r-18),y:y+s*(L/2+100)+c*(r-18)},q={x:x+c*(L/2+100)-s*(r+18),y:y+s*(L/2+100)+c*(r+18)};polygon(ctx,[a,v,q],'#fff2ad17');}}return true;}
function raised(x,y,z){const p=unproject(0,-z);return{x:x+p.x,y:y+p.y};}
function structure(ctx,b,night=0,{height=70,garage=false}={}){const x=b.x,y=b.y,w=b.w,h=b.h,base=y+h,roof=[raised(x,y,height),raised(x+w,y,height),raised(x+w,base,height),raised(x,base,height)];
 polygon(ctx,[{x:x+w,y},{x:x+w,y:base},roof[2],roof[1]],'#4e6263','#bdc6b477');polygon(ctx,[{x,y:base},{x:x+w,y:base},roof[2],roof[3]],night>.65?'#657b79':'#c4c2ad','#687f7b');polygon(ctx,roof,night>.65?'#3b5158':'#6e8387','#d0d0b4');
 for(let i=1;i<5;i++){const yy=y+h*i/5,a=raised(x+5,yy,height+1),z=raised(x+w-5,yy,height+1);ctx.strokeStyle='#b8c7bb3b';ctx.lineWidth=1;ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(z.x,z.y);ctx.stroke();}
 if(garage){for(const [i,cx]of [x+110,x+310].entries())billboard(ctx,cx,base,()=>{ctx.fillStyle='#243d49';ctx.fillRect(-49,-61,98,61);const t=(Date.now()/1000)%300,open=i===0&&t<13?1:0;if(!open){const g=ctx.createLinearGradient(-49,-61,49,0);g.addColorStop(0,'#c0c8bc');g.addColorStop(1,'#627c81');ctx.fillStyle=g;ctx.fillRect(-47,-59,94,59);for(let yy=-55;yy<0;yy+=7){ctx.fillStyle='#405d6780';ctx.fillRect(-47,yy,94,1);}}ctx.font='bold 10px sans-serif';ctx.fillStyle='#f1e6bc';ctx.textAlign='center';ctx.fillText('БОКС '+(i+1),0,-65);});}
 else{const count=Math.max(2,Math.floor(w/65));for(let i=0;i<count;i++)billboard(ctx,x+(i+.5)*w/count,base,()=>{const ww=w/count-12;ctx.fillStyle='#294855';ctx.fillRect(-ww/2,-height+14,ww,height-19);const glass=ctx.createLinearGradient(-ww/2,-height+14,ww/2,-3);glass.addColorStop(0,night>.25?'#edcd8d':'#b4ccc6');glass.addColorStop(1,night>.25?'#94764e':'#466d81');ctx.fillStyle=glass;ctx.fillRect(-ww/2+3,-height+17,ww-6,height-25);ctx.fillStyle='#d4dbca70';ctx.fillRect(-ww/2+6,-height+17,2,height-25);});}
 const premium=premiumFront(b,night);if(premium)billboard(ctx,x,base,()=>ctx.drawImage(premium,0,-height,w,height));
 billboard(ctx,x+w/2,base,()=>{const ww=Math.min(w-20,260);ctx.fillStyle='#19363eea';ctx.fillRect(-ww/2,-height-4,ww,20);ctx.font='bold 11px sans-serif';ctx.textAlign='center';ctx.fillStyle='#efe1bd';ctx.fillText(b.name||'SCM',0,-height+10);});
}
function fence(ctx,x1,y1,x2,y2){const a=raised(x1,y1,28),b=raised(x2,y2,28);polygon(ctx,[{x:x1,y:y1},{x:x2,y:y2},b,a],'#536b6833');ctx.strokeStyle='#839d93';ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.stroke();const len=Math.hypot(x2-x1,y2-y1),n=Math.ceil(len/18);for(let i=0;i<=n;i++){const x=x1+(x2-x1)*i/n,y=y1+(y2-y1)*i/n,p=raised(x,y,30);ctx.beginPath();ctx.moveTo(x,y+2);ctx.lineTo(p.x,p.y);ctx.stroke();}}
function pump(ctx,p,night){billboard(ctx,p.x,p.y,()=>{ctx.fillStyle='#213e4b';ctx.fillRect(-12,-35,24,35);ctx.fillStyle='#d5ddcc';ctx.fillRect(-11,-34,22,32);ctx.fillStyle='#255163';ctx.fillRect(-8,-29,16,13);ctx.fillStyle='#c5efbb';ctx.font='bold 9px sans-serif';ctx.textAlign='center';ctx.fillText(String(p.id),0,-19);ctx.fillStyle='#6ab99d';ctx.fillRect(-8,-10,16,4);ctx.strokeStyle='#203842';ctx.lineWidth=3;ctx.beginPath();ctx.moveTo(12,-22);ctx.bezierCurveTo(29,-25,26,14,15,0);ctx.stroke();});if(night>.25)glow(ctx,p.x,p.y,24,'#edcc8724');}
function lighting(seconds){const a=(seconds%1800)/1800*Math.PI*2,sun=(Math.sin(a)+1)/2,night=Math.max(0,Math.min(1,(.62-sun)/.37));return{night,phase:night>.65?2:night>.25?1:0,warm:Math.max(.12,1-Math.abs(sun-.55)*2)};}
root.SCMCityArt={load,project,unproject,apply,billboard,heading,bounds,buildingIndex,buildingGeometry,roadBounds,decorRadius,decorationFits,shadow,drawBuilding,facadeTexture,natureTexture,drawNature,treeShadow,decorations,material,park,pond,drawCar,structure,fence,pump,lighting,get buildingCachePixels(){return buildingPixels;},get buildingCacheSize(){return buildingSurfaces.size;},get revision(){return revision;},get ready(){return frames.buildings.length===12;}};
if(typeof module!=='undefined')module.exports=root.SCMCityArt;
})(typeof window!=='undefined'?window:globalThis);
