/* Volumetric 2D people: normalized, recolourable sprites shared by every view. */
(() => {
 const frames=[],cache=new Map(),sprites=new Map(),DENSITY=3;let ready=false,flight=null,lastError='';
 const surface=(w,h)=>{const c=document.createElement('canvas');c.width=w;c.height=h;return c;};
 function prepare(image){const tileW=image.width/4,tileH=image.height/2;
  for(let row=0;row<2;row++)for(let col=0;col<4;col++){
   const source=surface(Math.ceil(tileW),Math.ceil(tileH)),s=source.getContext('2d');s.drawImage(image,col*tileW,row*tileH,tileW,tileH,0,0,source.width,source.height);
   const data=s.getImageData(0,0,source.width,source.height).data;let x0=source.width,y0=source.height,x1=0,y1=0;
   for(let y=0;y<source.height;y++)for(let x=0;x<source.width;x++)if(data[(y*source.width+x)*4+3]>48){x0=Math.min(x0,x);x1=Math.max(x1,x);y0=Math.min(y0,y);y1=Math.max(y1,y);}
   if(x1<=x0||y1<=y0)throw Error('Empty character frame');
   const frame=surface(96*DENSITY,160*DENSITY),g=frame.getContext('2d'),scale=154/(y1-y0+1),width=(x1-x0+1)*scale;g.scale(DENSITY,DENSITY);g.drawImage(source,x0,y0,x1-x0+1,y1-y0+1,(96-width)/2,3,width,154);frames.push(frame);
  }ready=true;cache.clear();
 }
 function load(){if(flight)return flight;if(typeof Image==='undefined')return Promise.resolve(false);flight=new Promise(resolve=>{const img=new Image();img.onload=()=>{try{prepare(img);resolve(true);}catch(e){lastError=String(e);console.warn('Character artwork:',e);resolve(false);}};img.onerror=()=>resolve(false);img.src='/assets/city/characters-v27.webp';});return flight;}
 function direction(angle){return Math.abs(Math.cos(angle))>.72?(Math.cos(angle)>0?2:3):Math.sin(angle)<0?1:0;}
 function frame(options){const index=(options.female?4:0)+direction(options.angle||0),key=[index,options.color,options.bottom,options.style,options.garment].join(':');if(cache.has(key)){const value=cache.get(key);cache.delete(key);cache.set(key,value);return value;}
  const base=frames[index],c=surface(96*DENSITY,160*DENSITY),g=c.getContext('2d');g.scale(DENSITY,DENSITY);g.drawImage(base,0,0,96,160);
  const paint=(color,points)=>{g.save();g.beginPath();points.forEach(([x,y],i)=>i?g.lineTo(x,y):g.moveTo(x,y));g.closePath();g.clip();g.globalCompositeOperation='multiply';g.fillStyle=color;g.fillRect(0,0,96,160);g.restore();};
  const skinFill=points=>{g.save();g.beginPath();points.forEach(([x,y],i)=>i?g.lineTo(x,y):g.moveTo(x,y));g.closePath();g.clip();const shade=g.createLinearGradient(25,0,69,0);shade.addColorStop(0,'#b89174');shade.addColorStop(.45,'#deb995');shade.addColorStop(.7,'#cba384');shade.addColorStop(1,'#ad856b');g.fillStyle=shade;g.fillRect(0,0,96,160);g.restore();};
  const back=direction(options.angle||0)===1,skin='#e7bd99';
  paint(options.color||'#527eaa',back?[[26,28],[70,28],[73,76],[23,76]]:[[24,27],[44,27],[46,75],[25,75]]);
  if(!back)paint(options.color||'#527eaa',[[52,27],[72,27],[74,75],[50,75]]);
  paint(options.bottom||'#354454',[[34,77],[62,77],[64,94],[68,94],[68,146],[28,146],[28,94],[32,94]]);
  if(['tshirt','tank','dress'].includes(options.garment)){
   paint(options.color,[[34,30],[62,30],[62,77],[34,77]]);
   const end=options.garment==='tank'?34:options.garment==='dress'?88:46;
   skinFill([[20,end],[33,end],[33,91],[20,91]]);skinFill([[63,end],[76,end],[76,91],[63,91]]);
  }
  if(['shorts','skirt'].includes(options.style))skinFill([[27,112],[69,112],[69,146],[27,146]]);
  if(['tshirt','tank','dress'].includes(options.garment)){const left=options.garment==='tank'?35:31,right=options.garment==='tank'?61:65,cloth=g.createLinearGradient(left,0,right,0);cloth.addColorStop(0,options.color||'#7898ac');cloth.addColorStop(.45,options.color||'#7898ac');cloth.addColorStop(1,'#24333b');g.fillStyle=cloth;g.save();g.globalAlpha=.25;g.beginPath();g.moveTo(left+4,31);g.lineTo(right-4,31);g.lineTo(right,40);g.lineTo(right-2,77);g.lineTo(left+2,77);g.lineTo(left,40);g.closePath();g.fill();g.restore();g.strokeStyle='#ffffff25';g.lineWidth=1;g.beginPath();g.moveTo(left+7,43);g.quadraticCurveTo(left+5,59,left+8,71);g.moveTo(right-6,53);g.lineTo(right-8,70);g.stroke();if(!back){g.fillStyle='#cfaa88';g.beginPath();g.arc(48,31,5,0,Math.PI);g.fill();}}
  // Trim tinted transparent pixels before adding the wider skirt silhouette.
  g.globalCompositeOperation='destination-in';g.drawImage(base,0,0,96,160);g.globalCompositeOperation='source-over';
  if(options.style==='skirt'){g.fillStyle=options.color;g.beginPath();g.moveTo(35,75);g.lineTo(61,75);g.lineTo(69,114);g.lineTo(27,114);g.closePath();g.fill();g.strokeStyle='#ffffff35';g.lineWidth=1;for(const x of [38,45,52,59]){g.beginPath();g.moveTo(x,80);g.lineTo(x-2,111);g.stroke();}}
  cache.set(key,c);while(cache.size>24)cache.delete(cache.keys().next().value);return c;
 }
 // Advance from distance travelled, not wall time: network pauses and different
 // walking speeds cannot make planted feet shuffle. Teleports reset the pose.
 const strides=new Map();
 function gait(o){if(o.phase!==undefined)return {phase:o.phase,amount:o.walking>.05?1:0};
  if(o.motionKey===undefined)return {phase:0,amount:0};
  const key=o.motionKey,old=strides.get(key),now=o.time||0;let phase=old?.phase||0,amount=old?.amount||0;
  const dt=old?Math.min(.1,Math.max(0,(now-old.time)/1000)):0,d=old?Math.hypot(o.x-old.x,o.y-old.y):0;
  if(d>40){phase=0;amount=0;}else if(o.walking>.05&&d>.001){phase+=d/7;amount=Math.min(1,amount+dt*10);}else amount=Math.max(0,amount-dt*8);
  strides.delete(key);strides.set(key,{x:o.x,y:o.y,time:now,phase,amount});while(strides.size>128)strides.delete(strides.keys().next().value);return {phase,amount};
 }
 // Overlapping textured segments bend at the hip, knee and ankle. They retain
 // the original clothes and shading rather than replacing limbs with flat bars.
 function segment(ctx,art,sx,sy,sw,sh,x,y,angle,fill=null,destWidth=sw){ctx.save();ctx.translate(x,y);ctx.rotate(angle);ctx.beginPath();ctx.roundRect(-destWidth/2,-1,destWidth,sh+2,Math.min(destWidth/2,5));if(fill){const shade=ctx.createLinearGradient(-sw/2,0,sw/2,0);shade.addColorStop(0,fill);shade.addColorStop(1,fill==='#cba788'?'#aa866b':'#273b46');ctx.fillStyle=shade;ctx.fill();}ctx.clip();ctx.drawImage(art,sx*DENSITY,sy*DENSITY,sw*DENSITY,sh*DENSITY,-destWidth/2,-1,destWidth,sh+2);ctx.restore();}
 function draw(ctx,options){if(!ready)return false;const art=frame(options),motion=gait(options),walking=!options.seated&&motion.amount>.001,phase=motion.phase,amount=options.seated?0:motion.amount,side=direction(options.angle||0)>=2,sign=Math.cos(options.angle||0)>0?1:-1,front=side?frame({...options,angle:Math.PI/2}):art;
  const bob=Math.abs(Math.sin(phase))*.65*amount;
  ctx.save();ctx.scale(1.2,1);ctx.translate(0,options.seated?12:0);ctx.scale(.375,.375);ctx.translate(-48,-160-bob);
  if(walking){for(const leg of [0,1]){const wave=Math.sin(phase+leg*Math.PI),lift=Math.max(0,Math.cos(phase+leg*Math.PI))*amount,hip=side?48+(leg?1:-1):(leg?57:39),reachX=wave*(side?11:2)*amount*(side?sign:1),reachY=62.5-lift*4+(side?0:wave*1.2*amount),reach=Math.hypot(reachX,reachY),factor=Math.min(1,62.8/reach),dx=reachX*factor,dy=reachY*factor,d=Math.hypot(dx,dy),a=Math.atan2(dy,dx),bend=side?sign:(leg?1:-1),theta=a-bend*Math.acos(Math.max(-1,Math.min(1,(34*34+d*d-29*29)/(2*34*d)))),kx=side?Math.cos(theta)*34:dx*.45,ky=side?Math.sin(theta)*34:34-lift*3.5,upper=Math.atan2(ky,kx)-Math.PI/2,lower=Math.atan2(dy-ky,dx-kx)-Math.PI/2;
    ctx.save();ctx.translate(hip,86);
    if(options.style!=='skirt')segment(ctx,front,leg?49:32,84,16,35,0,0,upper,options.bottom||'#344451',13);
    segment(ctx,front,leg?49:29,117,20,29,kx,ky,lower,['shorts','skirt'].includes(options.style)?'#cba788':options.bottom||'#344451',10);
    ctx.drawImage(side?art:front,(side?29:leg?48:26)*DENSITY,142*DENSITY,(side?38:25)*DENSITY,17*DENSITY,dx-(side?24:20)/2,dy-3,side?24:20,17);ctx.restore();
   }}else if(!options.seated)ctx.drawImage(art,0,94*DENSITY,96*DENSITY,66*DENSITY,0,94,96,66);
  ctx.save();if(options.hideArms||walking){ctx.beginPath();ctx.rect(0,0,96,30);ctx.moveTo(27,30);ctx.lineTo(69,30);ctx.lineTo(61,94);ctx.lineTo(35,94);ctx.closePath();if(options.style==='skirt')ctx.rect(27,84,42,31);ctx.clip();}const torsoEnd=options.style==='skirt'?114:94;ctx.drawImage(art,0,0,96*DENSITY,torsoEnd*DENSITY,0,0,96,torsoEnd);ctx.restore();
  if(walking&&!options.hideArms){for(const arm of [0,1]){if(side&&arm===0)continue;const swing=-Math.sin(phase+arm*Math.PI)*.19*amount*(side?sign:1),shoulder=side?48:(arm?66:29),sx=arm?60:23;ctx.save();ctx.translate(shoulder,36);ctx.rotate(swing);segment(ctx,front,sx,35,14,29,0,0,0);segment(ctx,front,sx,62,14,31,0,27,-.055);ctx.restore();}}
  ctx.restore();
  // Pelvis is at the seat (y=0). Legs share that origin, rather than receiving
  // the torso's standing-to-sitting offset a second time.
  if(options.seated&&side){ctx.save();ctx.translate(0,-13);ctx.scale(sign,1);for(const offset of [-1,1]){ctx.fillStyle=options.bottom||'#344451';ctx.beginPath();ctx.roundRect(-2,offset,15,4,1.5);ctx.fill();ctx.fillStyle=['shorts','skirt'].includes(options.style)?'#cda98b':options.bottom||'#344451';ctx.beginPath();ctx.roundRect(10,2+offset,4,9,1.5);ctx.fill();ctx.fillStyle='#d9dacf';ctx.beginPath();ctx.roundRect(10,10+offset,8,3,1);ctx.fill();}ctx.restore();}else if(options.seated){ctx.save();ctx.translate(0,-13);ctx.scale(1.2,1);const bare=['shorts','skirt'].includes(options.style),cloth=options.bottom||'#344451';for(const x of [-5.5,2]){const gradient=ctx.createLinearGradient(x,0,x+7,0);gradient.addColorStop(0,cloth);gradient.addColorStop(1,'#243541');ctx.fillStyle=gradient;ctx.beginPath();ctx.roundRect(x,-1,7,5,2);ctx.fill();ctx.fillStyle=bare?'#cda98b':gradient;ctx.beginPath();ctx.roundRect(x+1,2,4.5,9,1.7);ctx.fill();ctx.fillStyle='#d9dacf';ctx.beginPath();ctx.roundRect(x,10,7,3,1.2);ctx.fill();}ctx.restore();}
  return true;
 }
 function head(ctx,options,x,y,w,h){if(!ready)return false;const art=frames[(options.female?4:0)+direction(options.angle??Math.PI/2)];ctx.drawImage(art,24*DENSITY,0,48*DENSITY,31*DENSITY,x,y,w,h);return true;}
 function sprite(options){if(!ready)return null;const motion=gait(options),phase=Math.floor((motion.phase%(Math.PI*2))/(Math.PI/4)),key=[options.female,direction(options.angle||0),options.color,options.bottom,options.style,options.garment,options.seated,options.walking>.05?phase:-1].join(':');if(sprites.has(key)){const value=sprites.get(key);sprites.delete(key);sprites.set(key,value);return value;}const c=surface(144,192),g=c.getContext('2d');g.translate(72,186);g.scale(3,3);draw(g,{...options,phase:phase*Math.PI/4});sprites.set(key,c);while(sprites.size>48)sprites.delete(sprites.keys().next().value);return c;}
 const textures=new Map();
 function texture(o,view){if(!ready)return null;const key=[o.female,view,o.color,o.bottom,o.style,o.garment].join(':');if(textures.has(key))return textures.get(key);const src=frame({...o,angle:[Math.PI/2,-Math.PI/2,0,Math.PI][view]}),c=surface(src.width,src.height),g=c.getContext('2d');g.drawImage(src,0,0);const data=g.getImageData(0,0,c.width,c.height),a=data.data;for(let y=0;y<c.height;y++){const valid=[];for(let x=0;x<c.width;x++)if(a[(y*c.width+x)*4+3]>180)valid.push(x);if(!valid.length)continue;let cursor=0;for(let x=0;x<c.width;x++){const i=(y*c.width+x)*4;if(a[i+3]>=250)continue;while(cursor+1<valid.length&&Math.abs(valid[cursor+1]-x)<Math.abs(valid[cursor]-x))cursor++;const nearest=valid[cursor],j=(y*c.width+nearest)*4;for(let k=0;k<3;k++)a[i+k]=a[j+k];a[i+3]=255;}}g.putImageData(data,0,0);textures.set(key,c);while(textures.size>24)textures.delete(textures.keys().next().value);return c;}
 window.SCMCharacterArt={load,draw,head,sprite,texture,get error(){return lastError},get ready(){return ready},get cached(){return cache.size}};
})();

