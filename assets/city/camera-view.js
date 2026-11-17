(function(root){
'use strict';
function create(){let offset={x:0,y:0},zoom=1;const pointers=new Map(),origins=new Map();let pinch=null,moved=false;
 const center=()=>{const p=[...pointers.values()];return{x:p.reduce((n,a)=>n+a.x,0)/p.length,y:p.reduce((n,a)=>n+a.y,0)/p.length}};
 const span=()=>{const p=[...pointers.values()];return p.length>1?Math.hypot(p[0].x-p[1].x,p[0].y-p[1].y):0};
 function down(id,p){if(!pointers.size)moved=false;pointers.set(id,{...p});origins.set(id,{...p});pinch=pointers.size>1?{center:center(),span:span(),zoom}:null;}
 function move(id,p,scale,unproject){if(!pointers.has(id))return false;const old=pointers.get(id);pointers.set(id,{...p});let dx=p.x-old.x,dy=p.y-old.y;const origin=origins.get(id);if(pointers.size===1&&!moved&&Math.hypot(p.x-origin.x,p.y-origin.y)<6)return false;if(pointers.size>1){const c=center();if(!pinch)pinch={center:c,span:span(),zoom};dx=c.x-pinch.center.x;dy=c.y-pinch.center.y;zoom=Math.max(.65,Math.min(1.8,pinch.zoom*span()/Math.max(1,pinch.span)));pinch.center=c;moved=true;}
  if(Math.hypot(dx,dy)>.1){const v=unproject(-dx/scale,-dy/scale);offset.x=Math.max(-650,Math.min(650,offset.x+v.x));offset.y=Math.max(-650,Math.min(650,offset.y+v.y));moved=true;}return moved;}
 function up(id){pointers.delete(id);origins.delete(id);pinch=null;return moved;}
 return{down,move,up,reset(){offset={x:0,y:0};zoom=1;pointers.clear();origins.clear();pinch=null;moved=false},wheel(delta){zoom=Math.max(.65,Math.min(1.8,zoom*Math.exp(-delta*.001)))},get offset(){return{...offset}},get zoom(){return zoom},get active(){return pointers.size>0},get detached(){return Math.hypot(offset.x,offset.y)>8||Math.abs(zoom-1)>.02}};
}
root.SCMCameraView={create};if(typeof module!=='undefined')module.exports=root.SCMCameraView;
})(typeof window!=='undefined'?window:globalThis);
