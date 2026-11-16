/* Illustrated arena and full-body boxing animation atlas. Shared male/female rules. */
(() => {
 'use strict';
 let arena=null,atlas=null,flight=null;
 function loadImage(src){return new Promise(resolve=>{const image=new Image();image.onload=()=>resolve(image);image.onerror=()=>resolve(null);image.src=src;});}
 function load(){return flight||(flight=Promise.all([
  loadImage('/assets/city/boxing-arena-v20.webp'),
  loadImage('/assets/city/boxing-fighters-v20.webp')
 ]).then(([background,fighters])=>{arena=background;atlas=fighters;return !!(arena&&atlas);}));}
 function drawArena(ctx,w,h){if(!arena)return false;ctx.drawImage(arena,0,0,w,h);return true;}
 function drawFighter(ctx,{female=false,corner=0,pose='idle',x,base,height,time=0,hit=false,progress=0,heavy=false}){
  if(!atlas)return false;
  const row=(corner?2:0)+(female?1:0),column={idle:0,jab:1,guard:2,dodge:3}[pose]??0;
  const cellW=atlas.width/4,cellH=atlas.height/4,size=height/.92;
  const lunge=pose==='jab'?Math.sin(progress*Math.PI)*(heavy?height*.035:height*.015):0;
  const bob=pose==='idle'?Math.sin(time/210)*height*.006:0;
  ctx.save();ctx.translate(x+(corner?-lunge:lunge)+(hit?Math.sin(time/24)*3:0),base+bob);
  ctx.fillStyle='#02081366';ctx.beginPath();ctx.ellipse(0,0,height*.27,height*.035,0,0,Math.PI*2);ctx.fill();
  if(corner)ctx.scale(-1,1);
  ctx.drawImage(atlas,column*cellW,row*cellH,cellW,cellH,-size*.5,-size*.97,size,size);
  ctx.restore();return true;
 }
 window.SCMBoxingArt={load,drawArena,drawFighter,get ready(){return !!atlas;}};
})();

