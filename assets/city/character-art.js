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
 function draw(ctx,options){if(!ready)return false;const art=frame(options),walking=options.walking>.05&&!options.seated,step=walking?Math.sin(options.time/105)*1.65:0,bob=walking?Math.abs(Math.sin(options.time/105))*.35:0;
  ctx.save();ctx.translate(0,options.seated?29:-bob);
  const cut=83,scale=.375,top=-60;
  ctx.save();if(options.hideArms){ctx.beginPath();ctx.rect(-18,top,36,12);ctx.moveTo(-8,top+12);ctx.lineTo(8,top+12);ctx.lineTo(6,top+32);ctx.lineTo(-6,top+32);ctx.closePath();ctx.clip();}
  ctx.drawImage(art,0,0,96,cut, -18,top,36,cut*scale);ctx.restore();
  if(options.seated){ctx.fillStyle=options.style==='shorts'?'#c9a584':options.bottom;for(const x of [-5,2]){ctx.beginPath();ctx.roundRect(x,-1,8,4,1.5);ctx.fill();ctx.beginPath();ctx.roundRect(x+3,1,3,8,1.3);ctx.fill();ctx.fillStyle='#d7d8cf';ctx.beginPath();ctx.roundRect(x+2,8,6,2.5,1);ctx.fill();ctx.fillStyle=options.bottom;}}
  else for(let leg=0;leg<2;leg++)ctx.drawImage(art,leg*48,cut-3,48,160-cut+3,-18+leg*18,top+(cut-3)*scale+(leg?step:-step),18,(160-cut+3)*scale);
  ctx.restore();return true;
 }
 function head(ctx,options,x,y,w,h){if(!ready)return false;const art=frames[(options.female?4:0)+direction(options.angle||Math.PI/2)];ctx.drawImage(art,24,0,48,31,x,y,w,h);return true;}
 window.SCMCharacterArt={load,draw,head,get error(){return lastError},get ready(){return ready},get cached(){return cache.size}};
})();
