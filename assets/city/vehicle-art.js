/* Model-specific 2.5D vehicles; gameplay dimensions stay independent of cosmetic trim. */
(function(root){'use strict';
const models={compact:{length:54,width:31,body:11,roof:21,cabin:[12,-18],type:'hatch'},sedan:{length:64,width:32,body:12,roof:22,cabin:[10,-18],type:'sedan'},sport:{length:66,width:34,body:10,roof:18,cabin:[5,-18],type:'coupe'},g_class:{length:66,width:35,body:20,roof:34,cabin:[16,-25],type:'suv'},gt_r:{length:67,width:35,body:12,roof:22,cabin:[7,-17],type:'gtr'},hyper:{length:68,width:35,body:9,roof:17,cabin:[9,-13],type:'hyper'},police:{length:64,width:32,body:12,roof:22,cabin:[10,-18],type:'police'}};
function definition(model){return models[model]||models.sedan;}
function draw(ctx,o,art){const m=definition(o.model),L=m.length,W=m.width,H=m.body,a=o.angle||0,c=Math.cos(a),s=Math.sin(a),point=(f,r,z=0)=>{const p=art.project(c*f-s*r,s*f+c*r);return{x:p.x,y:p.y-z}},body=o.color||'#4f737c';
const poly=(points,color,stroke)=>{ctx.beginPath();points.forEach((p,i)=>i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y));ctx.closePath();ctx.fillStyle=color;ctx.fill();if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=.65;ctx.stroke()}};
const line=(points,color,width=1)=>{ctx.strokeStyle=color;ctx.lineWidth=width;ctx.beginPath();points.forEach((p,i)=>i?ctx.lineTo(p.x,p.y):ctx.moveTo(p.x,p.y));ctx.stroke()};
const circle=(p,r,color)=>{ctx.fillStyle=color;ctx.beginPath();ctx.arc(p.x,p.y,r,0,Math.PI*2);ctx.fill()};
art.billboard(ctx,o.x,o.y,()=>{
const hull=m.type==='suv'?[[.5,-.4],[.45,-.5],[-.44,-.5],[-.5,-.4],[-.5,.4],[-.44,.5],[.45,.5],[.5,.4]]:[[.5,-.27],[.46,-.43],[.29,-.5],[-.32,-.5],[-.48,-.4],[-.5,-.22],[-.5,.22],[-.48,.4],[-.32,.5],[.29,.5],[.46,.43],[.5,.27]];
const lower=hull.map(([f,r])=>point(f*L,r*W,5)),upper=hull.map(([f,r])=>point(f*L,r*W,H));
poly(lower.map(p=>({x:p.x+5,y:p.y+5})),'#10232d55');
function wheel(f,r){const center=point(f,r,6),ring=(radius)=>Array.from({length:16},(_,i)=>{const t=i*Math.PI/8;return point(f+Math.cos(t)*radius,r,6+Math.sin(t)*radius)});poly(ring(7),'#0d1a22','#415058');poly(ring(4.6),'#b2c3c6','#1b303b');poly(ring(2.7),'#3d5361');for(let n=0;n<5;n++){const t=n*Math.PI*.4;line([center,point(f+Math.cos(t)*4,r,6+Math.sin(t)*4)],'#c1cccb',.7)}circle(center,.9,'#d2d9cf');}
const visibleSide=c>=0?1:-1;for(const f of [-L*.3,L*.3])wheel(f,-visibleSide*(W*.5+1));
const faces=upper.map((p,i)=>{const j=(i+1)%upper.length;return{points:[lower[i],lower[j],upper[j],p],y:lower[i].y+lower[j].y}}).sort((a,b)=>a.y-b.y);
for(const face of faces){const grad=ctx.createLinearGradient(0,-H,0,8);grad.addColorStop(0,body);grad.addColorStop(1,'#253b48');poly(face.points,grad,'#182c3777')}
const paint=ctx.createLinearGradient(-25,-30,30,10);paint.addColorStop(0,'#e4edf0');paint.addColorStop(.14,body);paint.addColorStop(.65,body);paint.addColorStop(1,'#314d5a');poly(upper,paint,'#d4dedb77');
// Body crease, sill, wheel arches and separate doors.
for(const side of [-1,1]){line([point(-L*.42,side*W*.47,H*.55),point(L*.36,side*W*.47,H*.55)],'#172e3b99',1);for(const f of [-L*.3,L*.3]){const arch=Array.from({length:9},(_,i)=>point(f+Math.cos(i*Math.PI/8)*9,side*(W*.5+.3),5+Math.sin(i*Math.PI/8)*9));line(arch,m.type==='suv'?'#202f38':body,2.7)}line([point(-L*.2,side*W*.49,5),point(L*.18,side*W*.49,5)],'#b0c3c16b',1);}
const [front,rear]=m.cabin,roofWidth=W*(m.type==='suv'?.43:.34),baseWidth=W*.43;
const cabin=[point(front, -baseWidth,H+1),point(front,baseWidth,H+1),point(rear,baseWidth,H+1),point(rear,-baseWidth,H+1)],roof=[point(front-(m.type==='suv'?2:8),-roofWidth,m.roof),point(front-(m.type==='suv'?2:8),roofWidth,m.roof),point(rear+4,roofWidth,m.roof),point(rear+4,-roofWidth,m.roof)];
const glass=ctx.createLinearGradient(-20,-m.roof-8,30,0);glass.addColorStop(0,'#c9e4ec');glass.addColorStop(.35,'#5b91a6');glass.addColorStop(1,'#173b52');
for(const i of [0,1,2,3]){const j=(i+1)%4;poly([cabin[i],cabin[j],roof[j],roof[i]],glass,'#122f3d');}
poly(roof,body,'#d6e0d680');line([roof[0],roof[3]],'#eff3e175',1.2);
if(m.type==='suv'){for(const side of [-1,1]){line([point(-5,side*baseWidth,H+2),point(-5,side*roofWidth,m.roof)],body,2.6);line([point(-16,side*baseWidth,H+2),point(-16,side*roofWidth,m.roof)],body,2);line([point(6,side*baseWidth,H),point(6,side*baseWidth,6)],'#142e3c88');for(const f of [5,-13])line([point(f,side*(W*.5+.2),H-3),point(f+4,side*(W*.5+.2),H-3)],'#d4ddd4',1.2);line([point(-24,side*W*.57,3),point(16,side*W*.57,3)],'#899a9b',2);}
 if(s<-.08){const ring=radius=>Array.from({length:18},(_,i)=>{const t=i*Math.PI/9;return point(-L*.54,Math.cos(t)*radius,H*.65+Math.sin(t)*radius)});poly(ring(8),'#102736','#566e77');poly(ring(6.5),body,'#b5c7ca');circle(point(-L*.54,0,H*.65),1.3,'#b5c7ca');}
}else{for(const side of [-1,1]){line([point(-6,side*baseWidth,H+1),point(-8,side*roofWidth,m.roof)],body,2);line([point(-2,side*W*.49,6),point(-3,side*baseWidth,H)],'#132c3c77');line([point(-8,side*W*.49,H-2),point(-3,side*W*.49,H-2)],'#c7d1c8',1);}}
// Hood channels and grille. G-Class gets round lamps; GT-R gets four rear lamps.
line([point(L*.16,-W*.29,H+.2),point(L*.42,-W*.25,H)],'#e7e7d277');line([point(L*.16,W*.29,H+.2),point(L*.42,W*.25,H)],'#152c3955');
poly([point(L*.49,-W*.22,7),point(L*.49,W*.22,7),point(L*.49,W*.22,H-2),point(L*.49,-W*.22,H-2)],'#152f40','#8ca9b0');
for(const r of [-W*.35,W*.35]){const p=point(L*.48,r,H-2);if(m.type==='suv'){circle(p,3,'#132e3c');circle(p,2.2,o.night>.25?'#fff0ba':'#e4efdb');circle(p,.9,'#b7d0cd')}else{line([point(L*.475,r-3,H-2),point(L*.49,r+3,H-1)],o.night>.25?'#fff3bb':'#cde4e7',2.2)}}
if(m.type==='gtr'){for(const r of [-W*.35,-W*.19,W*.19,W*.35])circle(point(-L*.48,r,H-2),1.8,o.braking?'#ff6853':'#cf5259');}else if(m.type==='hyper')line([point(-L*.48,-W*.35,H-2),point(-L*.48,W*.35,H-2)],o.braking?'#ff6654':'#cf5359',1.6);else for(const side of [-1,1])line([point(-L*.48,side*W*.32-3,H-3),point(-L*.48,side*W*.32+3,H-3)],o.braking?'#ff6759':'#b74650',2);
if(['gtr','coupe','hyper'].includes(m.type)){const spoiler=[point(-L*.42,-W*.46,H+5),point(-L*.5,-W*.46,H+5),point(-L*.5,W*.46,H+5),point(-L*.42,W*.46,H+5)];poly(spoiler,body,'#192f3c');}
if(m.type==='hyper'){for(const side of [-1,1])line([point(-18,side*W*.43,5),point(-18,side*W*.43,H+4),point(-6,side*W*.45,H+5)],'#d3e1dc',1.4);for(let f=-22;f<-14;f+=3)line([point(f,-7,H+1),point(f,7,H+1)],'#183442',1.4);}
for(const side of [-1,1]){const mirror=point(front-3,side*W*.6,H+3);poly([{x:mirror.x-3,y:mirror.y-1},{x:mirror.x+3,y:mirror.y-2},{x:mirror.x+4,y:mirror.y+1},{x:mirror.x-2,y:mirror.y+2}],body,'#142d3b');}
for(const f of [-L*.3,L*.3])wheel(f,visibleSide*(W*.5+1));
if(m.type==='police'){const p=point(-4,0,m.roof+2);line([{x:p.x-6,y:p.y},{x:p.x,y:p.y}],Math.floor(o.now/230)%2?'#fa796f':'#64a9db',3);line([{x:p.x,y:p.y},{x:p.x+6,y:p.y}],Math.floor(o.now/230)%2?'#64a9db':'#fa796f',3);}
if(o.condition<85)for(let i=0;i<Math.min(6,(100-o.condition)/13);i++){const p=point(-15+i*6,W*.3,H+.5);line([p,{x:p.x+4,y:p.y+2}],'#c9d2cb8a',.7);}
});if(o.night>.25){for(const r of [-W*.3,W*.3]){const f=L*.48,x=o.x+c*f-s*r,y=o.y+s*f+c*r;ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(x+c*85-s*16,y+s*85+c*16);ctx.lineTo(x+c*85+s*16,y+s*85-c*16);ctx.closePath();ctx.fillStyle='#fff0bb18';ctx.fill();}}return true;}
root.SCMVehicleArt={draw,definition,models};if(typeof module!=='undefined')module.exports=root.SCMVehicleArt;
})(typeof window!=='undefined'?window:globalThis);
