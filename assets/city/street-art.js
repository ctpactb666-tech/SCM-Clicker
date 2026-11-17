/* Shared road/bay geometry. All coordinates come from the server catalog. */
(function(root){
'use strict';
const layouts=new WeakMap();
const rect=(r,p=0)=>({x:Math.min(r.x1,r.x2)-(r.x1===r.x2?r.half+p:p),y:Math.min(r.y1,r.y2)-(r.y1===r.y2?r.half+p:p),w:Math.abs(r.x2-r.x1)+(r.x1===r.x2?2*(r.half+p):2*p),h:Math.abs(r.y2-r.y1)+(r.y1===r.y2?2*(r.half+p):2*p)});
const inside=(b,x,y)=>x>=b.x&&x<=b.x+b.w&&y>=b.y&&y<=b.y+b.h;
const overlaps=(a,b)=>a.x<b.x+b.w&&a.x+a.w>b.x&&a.y<b.y+b.h&&a.y+a.h>b.y;
function subtract(runs,a,b){return runs.flatMap(([lo,hi])=>b<=lo||a>=hi?[[lo,hi]]:[[lo,Math.min(hi,a)],[Math.max(lo,b),hi]].filter(([x,y])=>y-x>.1));}
function edgeRuns(r,sign,roads,offset=1){const horizontal=r.y1===r.y2,edge=(horizontal?r.y1:r.x1)+sign*(r.half+offset);let runs=[[Math.min(horizontal?r.x1:r.y1,horizontal?r.x2:r.y2),Math.max(horizontal?r.x1:r.y1,horizontal?r.x2:r.y2)]];
 for(const other of roads){if(other===r)continue;const b=rect(other,3);if(horizontal?edge>=b.y&&edge<=b.y+b.h:edge>=b.x&&edge<=b.x+b.w)runs=subtract(runs,horizontal?b.x:b.y,horizontal?b.x+b.w:b.y+b.h);}
 return runs.map(([a,b])=>horizontal?{x:a,y:edge,w:b-a,h:2}:{x:edge,y:a,w:2,h:b-a});
}
function layout(map){if(layouts.has(map))return layouts.get(map);const roads=map.roads||[],streets=roads.filter(r=>r.kind==='street'),junctions=[];
 for(const h of streets.filter(r=>r.y1===r.y2))for(const v of streets.filter(r=>r.x1===r.x2))if(v.x1>=h.x1&&v.x1<=h.x2&&h.y1>=v.y1&&h.y1<=v.y2&&!junctions.some(j=>j.x===v.x1&&j.y===h.y1))junctions.push({x:v.x1,y:h.y1,horizontal:h,vertical:v});
 const value={roads,streets,junctions,curbs:streets.flatMap(r=>[-1,1].flatMap(s=>edgeRuns(r,s,roads))),edges:streets.flatMap(r=>[-1,1].flatMap(s=>edgeRuns(r,s,roads,-5)))};layouts.set(map,value);return value;
}
function arrow(ctx,x,y,angle,color='#d6d6bf99',size=1){ctx.save();ctx.translate(x,y);ctx.rotate(angle);ctx.scale(size,size);ctx.strokeStyle=color;ctx.lineWidth=2.2;ctx.beginPath();ctx.moveTo(-12,0);ctx.lineTo(11,0);ctx.moveTo(3,-7);ctx.lineTo(11,0);ctx.lineTo(3,7);ctx.stroke();ctx.restore();}
function paintRoads(ctx,map,bounds,night){const data=layout(map),dark=night>.65,paint=(b,color)=>{if(overlaps(b,bounds)){ctx.fillStyle=color;ctx.fillRect(b.x,b.y,b.w,b.h);}};
 // All sidewalks precede all asphalt, leaving every junction and driveway open.
 for(const r of data.roads)paint(rect(r,16),dark?'#707d7c':'#b8b9aa');
 for(const r of data.roads){const b=rect(r);if(!overlaps(b,bounds))continue;const horizontal=r.y1===r.y2,g=ctx.createLinearGradient(b.x,b.y,horizontal?b.x:b.x+b.w,horizontal?b.y+b.h:b.y);g.addColorStop(0,dark?'#26383f':'#47575d');g.addColorStop(.5,dark?'#30434b':'#56666b');g.addColorStop(1,dark?'#24363e':'#46575d');ctx.fillStyle=g;ctx.fillRect(b.x,b.y,b.w,b.h);}
 for(const b of data.curbs){paint({...b,x:b.x+1,y:b.y+2},'#20363f66');paint(b,dark?'#a0aaa0':'#e4e2ce');}
 for(const b of data.edges)paint(b,dark?'#a8b9b636':'#d2dccd66');
 for(const r of data.streets){const h=r.y1===r.y2,lo=Math.max(h?r.x1:r.y1,h?bounds.x:bounds.y),hi=Math.min(h?r.x2:r.y2,h?bounds.x+bounds.w:bounds.y+bounds.h);
  for(let t=Math.ceil(lo/62)*62;t<hi-26;t+=62){const mid=t+13;if(data.junctions.some(j=>Math.abs((h?j.x:j.y)-mid)<(h?j.vertical.half:j.horizontal.half)+34&&(h?j.y===r.y1:j.x===r.x1)))continue;paint(h?{x:t,y:r.y1-1,w:26,h:2}:{x:r.x1-1,y:t,w:2,h:26},dark?'#e2ddaa77':'#e8e2baaa');}
 }
 for(const j of data.junctions)for(const [r,h]of [[j.horizontal,true],[j.vertical,false]])for(const sign of [-1,1]){const p=h?{x:j.x+sign*175,y:j.y-sign*24}:{x:j.x+sign*24,y:j.y+sign*175};if(inside(bounds,p.x,p.y)&&inside(rect(r),p.x,p.y))arrow(ctx,p.x,p.y,h?(sign<0?0:Math.PI):(sign<0?Math.PI/2:-Math.PI/2),dark?'#d3dfd76b':'#dce3d0a0');}
}
function hasArm(map,j,axis,sign){return(map.roads||[]).some(r=>r.kind==='street'&&(r.y1===r.y2)===(axis==='ew')&&inside(rect(r),j.x+(axis==='ew'?sign*130:0),j.y+(axis==='ns'?sign*130:0)));}
function crosswalks(ctx,map){const data=layout(map);ctx.fillStyle='#e5e8d6b0';for(const j of data.junctions)for(const sign of [-1,1]){
 if(hasArm(map,j,'ns',sign)){for(let x=-j.vertical.half+7;x<j.vertical.half-5;x+=12)ctx.fillRect(j.x+x,j.y+sign*75-7,6,14);ctx.fillRect(j.x-j.vertical.half+5,j.y+sign*120,j.vertical.half*2-10,2);}
 if(hasArm(map,j,'ew',sign)){for(let y=-j.horizontal.half+7;y<j.horizontal.half-5;y+=12)ctx.fillRect(j.x+sign*75-7,j.y+y,14,6);ctx.fillRect(j.x+sign*120,j.y-j.horizontal.half+5,2,j.horizontal.half*2-10);}
 }}
function paintParking(ctx,map,night){const dark=night>.65;for(const area of map.parking_areas||[]){ctx.fillStyle=dark?'#344950':'#69797c';ctx.fillRect(area.x,area.y,area.w,area.h);ctx.strokeStyle=dark?'#99aaa07a':'#e4e0c197';ctx.lineWidth=1;ctx.strokeRect(area.x,area.y,area.w,area.h);}
 for(const bay of map.parking||[]){const{x,y,w,h}=bay;ctx.fillStyle=dark?'#30464e':'#52696e';ctx.fillRect(x,y,w,h);ctx.strokeStyle='#e4e9d2c7';ctx.lineWidth=1.8;ctx.beginPath();ctx.moveTo(x+2,y+2);if(bay.open_side==='east'){ctx.lineTo(x+2,y+h-2);ctx.lineTo(x+w-2,y+h-2);ctx.moveTo(x+2,y+2);ctx.lineTo(x+w-2,y+2);}else if(bay.open_side==='north'){ctx.lineTo(x+2,y+h-2);ctx.lineTo(x+w-2,y+h-2);ctx.lineTo(x+w-2,y+2);}else{ctx.lineTo(x+w-2,y+2);ctx.lineTo(x+w-2,y+h-2);ctx.moveTo(x+2,y+2);ctx.lineTo(x+2,y+h-2);}ctx.stroke();ctx.fillStyle='#1d394440';ctx.fillRect(x+5,bay.open_side==='north'?y+h-10:y+6,w-10,4);ctx.fillStyle='#dce9d1b0';ctx.font='bold 12px system-ui';ctx.textAlign='center';ctx.fillText('P',x+w/2,y+h/2+3);ctx.font='8px system-ui';ctx.fillStyle='#dee6cc88';ctx.fillText(String(bay.number||''),x+w-9,y+h-7);}
 for(const area of map.parking_areas||[])for(const r of area.access||[]){const length=Math.hypot(r.x2-r.x1,r.y2-r.y1);if(length>55)arrow(ctx,(r.x1+r.x2)/2,(r.y1+r.y2)/2,Math.atan2(r.y1-r.y2,r.x1-r.x2),'#dfdeba99',.8);}
 for(const p of map.walkways||[]){ctx.strokeStyle=dark?'#94a393':'#d2cfb6';ctx.lineWidth=p.width+4;ctx.beginPath();ctx.moveTo(...p.from);ctx.lineTo(...p.to);ctx.stroke();ctx.strokeStyle=dark?'#758d85':'#b6bea9';ctx.lineWidth=p.width;ctx.stroke();}
}
function carBox(car){const a=car.angle||0,c=Math.abs(Math.cos(a)),s=Math.abs(Math.sin(a)),w=34*c+18*s,h=34*s+18*c;return{x:car.x-w,y:car.y-h,w:w*2,h:h*2};}
function bayStatus(map,cars,self){return(map.parking||[]).map(b=>({...b,occupied:cars.some(c=>!(self?.driving&&(c.owner??c.uid)===self.uid&&(c.item||c.driving)===self.driving)&&overlaps({x:b.x+4,y:b.y+4,w:b.w-8,h:b.h-8},carBox(c)))}));}
function paintStatus(ctx,map,cars,self,art,visible){const bays=bayStatus(map,cars,self);for(const area of map.parking_areas||[]){const x=area.x+8,y=area.y+8;if(!visible(x,y,100))continue;const own=bays.filter(b=>area.bays.includes(b.id)),available=own.filter(b=>!b.occupied).length;art.billboard(ctx,x,y,()=>{ctx.fillStyle='#233b43';ctx.fillRect(-1,-32,2,32);ctx.fillStyle='#1c536e';ctx.beginPath();ctx.roundRect(-14,-48,68,24,4);ctx.fill();ctx.strokeStyle='#c7dfd3';ctx.lineWidth=1;ctx.stroke();ctx.font='bold 16px system-ui';ctx.textAlign='left';ctx.fillStyle='#f2edce';ctx.fillText('P',-8,-30);ctx.font='bold 10px system-ui';ctx.fillStyle=available?'#b2dfbc':'#eab5a1';ctx.fillText(available+'/'+own.length,15,-32);});}
 if(self?.driving){const near=bays.filter(b=>!b.occupied).map(b=>({b,d:Math.hypot(self.x-b.x-b.w/2,self.y-b.y-b.h/2)})).sort((a,b)=>a.d-b.d)[0];if(near&&near.d<160){const b=near.b,legal=self.x>=b.x+5&&self.x<=b.x+b.w-5&&self.y>=b.y+5&&self.y<=b.y+b.h-5;ctx.strokeStyle=legal?'#a7edb7':'#c9dfac88';ctx.lineWidth=2;ctx.strokeRect(b.x+3,b.y+3,b.w-6,b.h-6);if(legal)art.billboard(ctx,self.x,self.y+35,()=>{ctx.fillStyle='#183c36e8';ctx.beginPath();ctx.roundRect(-82,0,164,20,6);ctx.fill();ctx.font='bold 10px system-ui';ctx.textAlign='center';ctx.fillStyle='#c9efc7';ctx.fillText('МОЖНО ПАРКОВАТЬСЯ',0,14);});}}
}
root.SCMStreetArt={rect,inside,overlaps,edgeRuns,layout,paintRoads,crosswalks,paintParking,bayStatus,paintStatus,carBox};if(typeof module!=='undefined')module.exports=root.SCMStreetArt;
})(typeof window!=='undefined'?window:globalThis);
