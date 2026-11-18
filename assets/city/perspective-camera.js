(function(root){'use strict';const clamp=(n,a,b)=>Math.max(a,Math.min(b,n));
function safeCameraFraction(player, dx, dy, solids, radius){
 let nearest=1;
 for(const wall of solids){
  let enter=0,exit=nearest;
  for(const [origin,delta,min,max] of [[player.x,dx,wall.x-radius,wall.x+wall.w+radius],[player.y,dy,wall.y-radius,wall.y+wall.h+radius]]){
   if(Math.abs(delta)<1e-8){
    if(origin<min||origin>max){exit=-1;break;}
    continue;
   }
   const first=(min-origin)/delta,last=(max-origin)/delta;
   enter=Math.max(enter,Math.min(first,last));
   exit=Math.min(exit,Math.max(first,last));
  }
  if(enter<=exit)nearest=enter;
 }
 return nearest<1?Math.max(0,nearest-radius/Math.max(radius,Math.hypot(dx,dy))):1;
}

function cameraFor(player,view,mode,solids=[]){
 const yaw=view.yaw??player.angle??0,driving=!!player.driving,unit=player.unitScale||1;
 const eye=(player.cameraEye??(driving?(player.eyeHeight||23):player.pose==='sleep'?2:player.pose==='sit'?21:27))*unit;
 const pitch=mode==='third'?clamp(.28+(view.pitch||0),.08,.9):clamp(view.pitch||0,-.65,.65);
 const desired=mode==='third'?(driving?118:62)*unit/Math.max(.65,view.zoom||1):0;
 const shoulder=mode==='third'&&!driving?9*unit:0,cx=Math.cos(yaw),cy=Math.sin(yaw);
 const dx=-cx*desired-cy*shoulder,dy=-cy*desired+cx*shoulder;
 const safe=desired?safeCameraFraction(player,dx,dy,solids,4*unit):1;
 const boom=view.boom;
 const fraction=boom&&desired?Math.min(safe,safe+(boom.fraction-safe)*Math.exp(-boom.dt/.18)):safe;
 if(boom)boom.fraction=fraction;
 const bob=mode==='first'&&!driving&&player.pose!=='sit'&&player.pose!=='sleep'?(view.bob||0)*unit:0;
 return{x:player.x+dx*fraction,y:player.y+dy*fraction,z:eye+desired*fraction*Math.sin(pitch)+(player.ground||0)+bob,yaw,pitch,near:1,far:1800,fov:clamp(Math.PI*.34/(mode==='first'?Math.sqrt(view.zoom||1):1),Math.PI*.25,Math.PI*.45)};
}

function viewPoint(p,camera){const x=p.x-camera.x,y=p.y-camera.y,z=(p.z||0)-camera.z,c=Math.cos(camera.yaw),s=Math.sin(camera.yaw),forward=x*c+y*s;return{right:-x*s+y*c,up:forward*Math.sin(camera.pitch)+z*Math.cos(camera.pitch),depth:forward*Math.cos(camera.pitch)-z*Math.sin(camera.pitch)};}
function clipPoint(p,camera,w,h){const v=viewPoint(p,camera),f=h/(2*Math.tan(camera.fov/2)),near=camera.near,far=camera.far;return{x:v.right*f/(w/2),y:v.up*f/(h/2),z:(far+near)/(far-near)*v.depth-2*far*near/(far-near),w:v.depth};}
function screenPoint(p,camera,w,h){const v=clipPoint(p,camera,w,h);if(v.w<camera.near)return null;return{x:(v.x/v.w+1)*w/2,y:(1-v.y/v.w)*h/2,depth:v.w};}
function rayAt(x,y,camera,w,h){const f=h/(2*Math.tan(camera.fov/2)),right=(x-w/2)/f,up=-(y-h/2)/f,forward=Math.cos(camera.pitch)+up*Math.sin(camera.pitch),z=-Math.sin(camera.pitch)+up*Math.cos(camera.pitch),c=Math.cos(camera.yaw),s=Math.sin(camera.yaw);return{x:forward*c-right*s,y:forward*s+right*c,z};}
root.SCMPerspectiveCamera={cameraFor,viewPoint,clipPoint,screenPoint,rayAt};if(typeof module!=='undefined')module.exports=root.SCMPerspectiveCamera;
})(typeof window!=='undefined'?window:globalThis);
