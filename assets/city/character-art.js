/* Volumetric 2D people: normalized, recolourable sprites shared by every view. */
(() => {
 const frames=[],cache=new Map();let ready=false,flight=null,lastError='';
 const surface=(w,h)=>{const c=document.createElement('canvas');c.width=w;c.height=h;return c;};
 function prepare(image){const tileW=image.width/4,tileH=image.height/2;
  for(let row=0;row<2;row++)for(let col=0;col<4;col++){
   const source=surface(Math.ceil(tileW),Math.ceil(tileH)),s=source.getContext('2d');s.drawImage(image,col*tileW,row*tileH,tileW,tileH,0,0,source.width,source.height);
   const data=s.getImageData(0,0,source.width,source.height).data;let x0=source.width,y0=source.height,x1=0,y1=0;
   for(let y=0;y<source.height;y++)for(let x=0;x<source.width;x++)if(data[(y*source.width+x)*4+3]>48){x0=Math.min(x0,x);x1=Math.max(x1,x);y0=Math.min(y0,y);y1=Math.max(y1,y);}
   if(x1<=x0||y1<=y0)throw Error('Empty character frame');
   const frame=surface(96,160),g=frame.getContext('2d'),scale=154/(y1-y0+1),width=(x1-x0+1)*scale;g.drawImage(source,x0,y0,x1-x0+1,y1-y0+1,(96-width)/2,3,width,154);frames.push(frame);
  }ready=true;cache.clear();
 }
 function load(){if(flight)return flight;if(typeof Image==='undefined')return Promise.resolve(false);flight=new Promise(resolve=>{const img=new Image();img.onload=()=>{try{prepare(img);resolve(true);}catch(e){lastError=String(e);console.warn('Character artwork:',e);resolve(false);}};img.onerror=()=>resolve(false);img.src='/assets/city/characters-v17.png';});return flight;}
 function direction(angle){return Math.abs(Math.cos(angle))>.72?(Math.cos(angle)>0?2:3):Math.sin(angle)<0?1:0;}
 function frame(options){const index=(options.female?4:0)+direction(options.angle||0),key=[index,options.color,options.bottom,options.style,options.garment].join(':');if(cache.has(key)){const value=cache.get(key);cache.delete(key);cache.set(key,value);return value;}
  const base=frames[index],c=surface(96,160),g=c.getContext('2d');g.drawImage(base,0,0);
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
  if(['tshirt','tank','dress'].includes(options.garment)){const left=options.garment==='tank'?35:31,right=options.garment==='tank'?61:65,cloth=g.createLinearGradient(left,0,right,0);cloth.addColorStop(0,options.color||'#7898ac');cloth.addColorStop(.45,options.color||'#7898ac');cloth.addColorStop(1,'#24333b');g.fillStyle=cloth;g.beginPath();g.moveTo(left+4,31);g.lineTo(right-4,31);g.lineTo(right,40);g.lineTo(right-2,77);g.lineTo(left+2,77);g.lineTo(left,40);g.closePath();g.fill();g.strokeStyle='#ffffff25';g.lineWidth=1;g.beginPath();g.moveTo(left+7,43);g.quadraticCurveTo(left+5,59,left+8,71);g.moveTo(right-6,53);g.lineTo(right-8,70);g.stroke();if(!back){g.fillStyle='#cfaa88';g.beginPath();g.arc(48,31,5,0,Math.PI);g.fill();}}
  // Trim tinted transparent pixels before adding the wider skirt silhouette.
  g.globalCompositeOperation='destination-in';g.drawImage(base,0,0);g.globalCompositeOperation='source-over';
  if(options.style==='skirt'){g.fillStyle=options.color;g.beginPath();g.moveTo(35,75);g.lineTo(61,75);g.lineTo(69,114);g.lineTo(27,114);g.closePath();g.fill();g.strokeStyle='#ffffff35';g.lineWidth=1;for(const x of [38,45,52,59]){g.beginPath();g.moveTo(x,80);g.lineTo(x-2,111);g.stroke();}}
  cache.set(key,c);while(cache.size>48)cache.delete(cache.keys().next().value);return c;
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
 function segment(ctx,art,sx,sy,sw,sh,x,y,angle){ctx.save();ctx.translate(x,y);ctx.rotate(angle);ctx.drawImage(art,sx,sy,sw,sh,-sw/2,-1,sw,sh+2);ctx.restore();}
 function draw(ctx,options){if(!ready)return false;const art=frame(options),motion=gait(options),walking=!options.seated&&motion.amount>.001,phase=motion.phase,amount=options.seated?0:motion.amount,side=direction(options.angle||0)>=2,sign=Math.cos(options.angle||0)>0?1:-1;
  const bob=Math.abs(Math.sin(phase))*1.1*amount;
  ctx.save();ctx.scale(1.2,1);ctx.translate(0,options.seated?29:0);ctx.scale(.375,.375);ctx.translate(-48,-160-bob);
  if(walking){for(const leg of [0,1]){const wave=Math.sin(phase+leg*Math.PI),lift=Math.max(0,Math.cos(phase+leg*Math.PI))*amount,hip=side?48:(leg?59.5:36.5),swing=wave*(side?.38:.13)*amount*(side?sign:1),bend=lift*.48*(side?-sign:1),sx=side?29:(leg?48:25),sw=side?38:23;
    ctx.save();ctx.translate(hip,86);ctx.rotate(swing);if(side&&leg===0)ctx.globalAlpha=.72;
    if(options.style==='skirt')segment(ctx,art,sx,114,sw,5,0,30,0);else segment(ctx,art,sx,84,sw,35,0,0,0);ctx.translate(0,33);ctx.rotate(bend);segment(ctx,art,sx,117,sw,27,0,0,0);ctx.translate(0,25);segment(ctx,art,sx,142,sw,16,0,0,-swing*.35-bend*.3);ctx.restore();
   }}else if(!options.seated)ctx.drawImage(art,0,82,96,78,0,82,96,78);
  ctx.save();if(options.hideArms||walking){ctx.beginPath();ctx.rect(0,0,96,32);ctx.moveTo(27,31);ctx.lineTo(69,31);ctx.lineTo(64,87);ctx.lineTo(32,87);ctx.closePath();if(options.style==='skirt')ctx.rect(27,84,42,31);ctx.clip();}const torsoEnd=options.style==='skirt'?114:87;ctx.drawImage(art,0,0,96,torsoEnd,0,0,96,torsoEnd);ctx.restore();
  if(walking&&!options.hideArms){for(const arm of [0,1]){if(side&&arm===0)continue;const swing=-Math.sin(phase+arm*Math.PI)*.25*amount*(side?sign:1),shoulder=side?48:(arm?65:29),short=['tshirt','tank','dress'].includes(options.garment),upper=options.garment==='tank'?'#cda888':options.color;ctx.save();ctx.translate(shoulder,36);ctx.rotate(swing);ctx.lineCap='round';ctx.lineJoin='round';const limb=(x,y,xx,yy,color,width)=>{const shade=ctx.createLinearGradient(x-4,0,x+4,0);shade.addColorStop(0,color);shade.addColorStop(1,short?'#ac866b':'#263b4c');ctx.strokeStyle=shade;ctx.lineWidth=width;ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(xx,yy);ctx.stroke();};limb(0,0,side?1:arm?3:-3,25,upper,8);limb(side?1:arm?3:-3,25,side?3:arm?4:-4,44,short?'#d3ad8b':options.color,6.8);ctx.fillStyle='#d2ad8c';ctx.beginPath();ctx.ellipse(side?3:arm?4:-4,47,3.5,5,0,0,Math.PI*2);ctx.fill();ctx.restore();}}
  ctx.restore();
  if(options.seated){ctx.save();ctx.scale(1.2,1);ctx.translate(0,29);ctx.fillStyle=options.style==='shorts'?'#c9a584':options.bottom;for(const x of [-5,2]){ctx.beginPath();ctx.roundRect(x,-1,8,4,1.5);ctx.fill();ctx.beginPath();ctx.roundRect(x+3,1,3,8,1.3);ctx.fill();ctx.fillStyle='#d7d8cf';ctx.beginPath();ctx.roundRect(x+2,8,6,2.5,1);ctx.fill();ctx.fillStyle=options.bottom;}ctx.restore();}
  return true;
 }
 function head(ctx,options,x,y,w,h){if(!ready)return false;const art=frames[(options.female?4:0)+direction(options.angle||Math.PI/2)];ctx.drawImage(art,24,0,48,31,x,y,w,h);return true;}
 window.SCMCharacterArt={load,draw,head,get error(){return lastError},get ready(){return ready},get cached(){return cache.size}};
})();

