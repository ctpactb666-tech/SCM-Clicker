/* Run locally with Node; exercises the actual client against delayed API replies. */
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict'),path=require('path'),cp=require('child_process');
const root=path.resolve(__dirname,'..');
const values=JSON.parse(cp.execFileSync('python',['-c',`import ast,json
from pathlib import Path
out={}
for n in ast.parse(Path('city.py').read_text()).body:
 if isinstance(n,ast.Assign):
  for t in n.targets:
   if isinstance(t,ast.Name) and t.id in ['CATALOG','BUILDINGS','WALLS','FLOORS','DEPOT']:out[t.id]=ast.literal_eval(n.value)
print(json.dumps(out))`,],{cwd:root}));
let createCanvas;try{({createCanvas}=require('@napi-rs/canvas'));}catch{({createCanvas}=require(require.resolve('@napi-rs/canvas',{paths:[process.env.CODEX_PRIMARY_RUNTIME_NODE_MODULES]})));}
const now={value:1000},elements=new Map(),intervals=[],listeners={};
class Element{
 constructor(tag='div'){this.tagName=tag;this.children=[];this.style={setProperty(){}};this.hidden=false;this.textContent='';this.classList={add(){},remove(){},toggle(){}};this.width=900;this.height=450;this.firstChild={textContent:''};}
 append(...n){this.children.push(...n);}replaceChildren(...n){this.children=n;}querySelector(){return this.small||(this.small=new Element());}setAttribute(k,v){this[k]=v;}setPointerCapture(){}getBoundingClientRect(){return{x:16,y:322,left:16,top:322,width:104,height:104};}
 getContext(){if(!this.bitmap)this.bitmap=createCanvas(this.width,this.height);if(this.bitmap.width!==this.width)this.bitmap.width=this.width;if(this.bitmap.height!==this.height)this.bitmap.height=this.height;return this.bitmap.getContext('2d');}
}
const $=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
$('confirm').style.display='none';$('game').width=900;$('game').height=450;$('mini').width=280;$('mini').height=220;
const doc={getElementById:$,createElement:tag=>tag==='canvas'?createCanvas(300,150):new Element(tag),documentElement:new Element(),hidden:false,addEventListener:(n,f)=>listeners[n]=f};
const catalog={items:values.CATALOG,map:{w:1800,h:1400,buildings:values.BUILDINGS,depot:values.DEPOT},walls:values.WALLS,floors:values.FLOORS};
let server={self:{uid:1,name:'Ivan Amen',x:900,y:1080,angle:0,driving:'',scene:'city'},state:{homes:{},cars:[],furniture:[],next_item:1,xp:0,version:0},balance:100000,level:1,peers:[],home:null};
let requests=[],delay=null,failMoves=false;
const context={document:doc,console,performance:{now:()=>now.value},innerWidth:900,innerHeight:450,devicePixelRatio:1,Uint8Array,Math,Date,JSON,Number,Set,Map,Promise,AbortSignal,setTimeout,clearTimeout,
 requestAnimationFrame(){},setInterval:f=>intervals.push(f),addEventListener:(n,f)=>listeners[n]=f,screen:{orientation:{lock:async()=>{}}},fetch:async(url,options)=>{
  const req=options?.body?JSON.parse(options.body):null;requests.push({url,req});
  if(req?.action==='move'&&failMoves)throw Error('move unavailable');
  if(req?.action==='move')Object.assign(server.self,{x:req.x,y:req.y,angle:req.angle});
  if(req?.action==='buy'){const item=catalog.items.find(x=>x.id===req.item);if(server.balance<item.price)return{ok:false,status:400,json:async()=>({error:'Недостаточно ебалов'})};server.balance-=item.price;if(item.kind==='car')server.state.cars.push(item.id);if(item.kind==='home')server.state.homes[item.id]={layout:[],open:false,wall:0,floor:0};if(item.kind==='furniture')server.state.furniture.push({id:server.state.next_item++,item:item.id});}
  if(req?.action==='drive')server.self.driving=req.item;
  const data=JSON.parse(JSON.stringify(url.endsWith('/catalog')?catalog:server));if(delay)await delay;
  return{ok:true,status:200,json:async()=>data};
 }};context.window=context;vm.createContext(context);
let source=fs.readFileSync(path.join(root,'city.js'),'utf8');source=source.replace('requestAnimationFrame(render);connect();',`globalThis.testCity={connect,send,movement,render,shop,interact,resize,inventory,beginEdit,endEdit,get local(){return local},get ready(){return ready},get acting(){return acting},get camera(){return camera},get screen(){return screen},get editing(){return editing},setInput(x,y){input={x,y}},setPending(p){pending=p},get snap(){return snap},get draft(){return draft},setSelected(id){selected=id}};`);
vm.runInContext(source,context,{filename:'city.js'});
const app=context.testCity;
function frame(dt=16){now.value+=dt;app.render(now.value);}
(async()=>{
 await app.connect();assert(app.ready);assert.equal($('sheet').style.display,undefined,'first entry must not open blocking help');
 let start=app.local.x;app.setInput(1,0);for(let i=0;i<30;i++)frame();assert(app.local.x>start+60,'walk responds immediately');
 // Background request is unresolved while the player keeps moving.
 let release;delay=new Promise(r=>release=r);const pending=app.movement();app.setPending(pending);start=app.local.x;for(let i=0;i<20;i++)frame();assert(app.local.x>start+45,'network must not freeze walking');const predicted=app.local.x;release();await pending;delay=null;assert.equal(app.local.x,predicted,'reply must preserve movement after sampled position');
 // randomUUID is deliberately unavailable in this WebView fixture.
 failMoves=true;app.shop('car');const findButton=(node,text)=>{if(node.tagName==='button'&&node.textContent===text)return node;for(const child of node.children||[]){const found=findButton(child,text);if(found)return found;}return null;};findButton($('sheetBody'),'Купить').onclick();assert.equal($('confirm').style.display,'flex');await $('confirmBuy').onclick();assert(server.state.cars.includes('compact'),'purchase confirmation button must work without UUID and without movement');assert.equal(server.balance,97000);assert.equal(server.state.cars[0],'compact');assert(!app.acting);
 const purchase=requests.find(x=>x.req?.action==='buy');assert.match(purchase.req.request_key,/^[a-zA-Z0-9_-]{16,80}$/);
 failMoves=false;const driveButton=findButton($('sheetBody'),'За руль');assert(driveButton);driveButton.onclick();await new Promise(r=>setImmediate(r));assert.equal(server.self.driving,'compact');assert.equal($('driveControls').hidden,false);
 const before={...app.local};$('gasButton').onpointerdown({preventDefault(){},pointerId:1});for(let i=0;i<35;i++)frame();assert(app.local.x>before.x+20,'gas moves car');
 app.setInput(.9,0);const angle=app.local.angle;for(let i=0;i<20;i++)frame();assert(app.local.angle>angle+.2,'joystick turns moving car');$('gasButton').onpointerup();$('brakeButton').onpointerdown({preventDefault(){},pointerId:2});for(let i=0;i<30;i++)frame();assert.equal($('speed').textContent,'0 км/ч');$('brakeButton').onpointerup();
 assert(await app.send('drive',{item:''},true));assert($('driveControls').hidden);
 // A failed purchase restores controls and allows subsequent actions.
 server.balance=0;app.snap.balance=0;assert.equal(await app.send('buy',{item:'sport'}),null);assert(!app.acting);server.balance=97000;assert(await app.send('buy',{item:'studio'}));
 for(const [w,h]of [[906,412],[412,906],[850,730],[730,850],[960,650]]){context.innerWidth=w;context.innerHeight=h;app.resize();frame();assert.equal(app.screen.w,w);assert.equal(app.screen.h,h);assert.equal($('rotateHint').hidden,w>=h);}
 // Cache avoids redoing thousands of static drawing operations every frame.
 app.resize();frame();if(process.env.CITY_RENDER_OUTPUT)fs.writeFileSync(process.env.CITY_RENDER_OUTPUT,$('game').bitmap.toBuffer('image/png'));
 // Editor can take an item off the floor and place it again without saving first.
 server.self.scene='home:1:studio';server.self.x=6.5;server.self.y=8;server.state.furniture=[{id:1,item:'sofa'}];server.state.homes.studio.layout=[{id:1,x:1,y:1,rotation:0}];server.home={owner:1,item:'studio',...server.state.homes.studio,furniture:server.state.furniture};await app.movement();app.beginEdit();app.setSelected(1);$('storeButton').onclick();app.inventory();assert($('sheetBody').children.some(c=>c.children?.some(b=>b.textContent==='Разместить')),'removed furniture returns to current inventory');app.endEdit();frame();
 console.log('SCM City client checks passed: motion during latency, prediction, legacy WebView purchase, driving/steering/brake, failed purchase recovery, 5 Fold layouts, furniture inventory, real Canvas render.');
})().catch(e=>{console.error(e);process.exitCode=1;});
