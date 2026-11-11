/* Run locally with Node; exercises the actual client against delayed API replies. */
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict'),path=require('path'),cp=require('child_process');
const root=path.resolve(__dirname,'..');
const values=JSON.parse(cp.execFileSync('python',['-c',`import ast,json
from pathlib import Path
out={'math':__import__('math')}
for n in ast.parse(Path('city.py').read_text()).body:
 if isinstance(n,ast.Assign):
  targets=[t.id for t in n.targets if isinstance(t,ast.Name)]
  if any(t in ['CATALOG','BUILDINGS','WALLS','FLOORS','DEPOT','LANDMARKS','PARKING','SCENERY_CARS','BENCHES'] for t in targets) or any(isinstance(t,ast.Tuple) for t in n.targets) and any(getattr(v,'id','')=='WIDTH' for t in n.targets if isinstance(t,ast.Tuple) for v in t.elts):exec(compile(ast.Module(body=[n],type_ignores=[]),'fixture','exec'),out)
 elif isinstance(n,ast.Expr) and isinstance(n.value,ast.Call) and isinstance(n.value.func,ast.Attribute) and getattr(n.value.func.value,'id','')in ('BUILDINGS','CATALOG'):exec(compile(ast.Module(body=[n],type_ignores=[]),'fixture','exec'),out)
 elif isinstance(n,ast.For) and getattr(n.target,'id','')=='district_y':exec(compile(ast.Module(body=[n],type_ignores=[]),'fixture','exec'),out)
out={k:v for k,v in out.items() if not k.startswith('__') and k in ['CATALOG','BUILDINGS','WALLS','FLOORS','DEPOT','LANDMARKS','PARKING','SCENERY_CARS','BENCHES','WIDTH','HEIGHT']}
print(json.dumps(out))`,],{cwd:root}));
let createCanvas;try{({createCanvas}=require('@napi-rs/canvas'));}catch{({createCanvas}=require(require.resolve('@napi-rs/canvas',{paths:[process.env.CODEX_PRIMARY_RUNTIME_NODE_MODULES]})));}
const now={value:1000},elements=new Map(),intervals=[],listeners={};
class Element{
 constructor(tag='div'){this.tagName=tag;this.children=[];this.style={setProperty(){}};this.hidden=false;this.textContent='';this.classList={add(){},remove(){},toggle(){}};this._width=900;this._height=450;this.firstChild={textContent:''};this.handlers={};this.scrollTop=0;this.scrollHeight=1500;this.clientHeight=280;}
 get width(){return this._width;}set width(v){this._width=v;if(this.bitmap)this.bitmap.width=v;}get height(){return this._height;}set height(v){this._height=v;if(this.bitmap)this.bitmap.height=v;}
 addEventListener(name,fn){this.handlers[name]=fn;}
 append(...n){this.children.push(...n);}replaceChildren(...n){this.children=n;}querySelector(){return this.small||(this.small=new Element());}setAttribute(k,v){this[k]=v;}setPointerCapture(){}blur(){}getBoundingClientRect(){return{x:16,y:322,left:16,top:322,width:104,height:104};}
 getContext(){if(!this.bitmap)this.bitmap=createCanvas(this.width,this.height);if(this.bitmap.width!==this.width)this.bitmap.width=this.width;if(this.bitmap.height!==this.height)this.bitmap.height=this.height;return this.bitmap.getContext('2d');}
}
const $=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
$('confirm').style.display='none';$('game').width=900;$('game').height=450;$('mini').width=280;$('mini').height=220;
const doc={getElementById:$,createElement:tag=>tag==='canvas'?createCanvas(300,150):new Element(tag),documentElement:new Element(),hidden:false,addEventListener:(n,f)=>listeners[n]=f};
const catalog={items:values.CATALOG,map:{w:values.WIDTH,h:values.HEIGHT,buildings:values.BUILDINGS,depot:values.DEPOT,landmarks:values.LANDMARKS,parking:values.PARKING,scenery_cars:values.SCENERY_CARS,benches:values.BENCHES},walls:values.WALLS,floors:values.FLOORS};
let server={self:{uid:1,name:'Ivan Amen',x:900,y:1080,angle:0,driving:'',scene:'city'},state:{homes:{},cars:[],furniture:[],next_item:1,xp:0,version:0},balance:100000,level:1,peers:[],home:null};
let requests=[],delay=null,failMoves=false;
const context={document:doc,console,performance:{now:()=>now.value},innerWidth:900,innerHeight:450,devicePixelRatio:1,Uint8Array,Math,Date,JSON,Number,Set,Map,Promise,AbortSignal,setTimeout,clearTimeout,
 requestAnimationFrame(){},setInterval:f=>intervals.push(f),addEventListener:(n,f)=>listeners[n]=f,screen:{orientation:{lock:async()=>{}}},fetch:async(url,options)=>{
  const req=options?.body?JSON.parse(options.body):null;requests.push({url,req});
  if(req?.action==='move'&&failMoves)throw Error('move unavailable');
  if(req?.action==='move')Object.assign(server.self,{x:req.x,y:req.y,angle:req.angle});
  if(req?.action==='buy'){const item=catalog.items.find(x=>x.id===req.item);if(server.balance<item.price)return{ok:false,status:400,json:async()=>({error:'Недостаточно ебалов'})};server.balance-=item.price;if(item.kind==='car'){server.state.cars.push(item.id);(server.state.car_colors||={})[item.id]=req.color||item.color;}if(item.kind==='weapon'){(server.state.weapons||=[]).push(item.id);(server.state.ammo||={})[item.id]=item.rounds;}if(item.kind==='ammo')(server.state.ammo||={})[item.weapon]=(server.state.ammo[item.weapon]||0)+item.rounds;if(item.kind==='home')server.state.homes[item.id]={layout:[],open:false,wall:0,floor:0};if(item.kind==='clothes')(server.state.clothes||=[]).push(item.id);if(item.kind==='furniture')server.state.furniture.push({id:server.state.next_item++,item:item.id});}
  if(req?.action==='drive'){server.self.driving=req.item;server.self.color=server.state.car_colors?.[req.item];}
  if(req?.action==='shop_enter')server.state.interior=req.kind;
  if(req?.action==='shop_exit')delete server.state.interior;
  if(req?.action==='avatar'){server.state.gender=req.gender;server.self.appearance={gender:req.gender,outfit:''};}
  if(req?.action==='paint'){server.state.car_colors[req.item]=req.color;server.self.color=req.color;}
  if(req?.action==='combat_mode'){server.state.combat_mode=req.item;server.self.combat_mode=req.item;}
  if(req?.action==='attack'){const m=server.self.combat_mode,target=server.peers.find(p=>p.uid===req.target);target.health=(target.health??100)-(m==='fists'?8:catalog.items.find(i=>i.id===m).damage);if(m!=='fists')server.state.ammo[m]--;server.state.combat_event={seq:1,weapon:m,damage:target.health,x:server.self.x,y:server.self.y,tx:target.x,ty:target.y,remaining_ms:700};server.self.combat_event=server.state.combat_event;}
  if(req?.action==='set_price'){server.prices||={};server.prices[req.item]=req.price;}
  if(req?.action==='equip'){server.state.wearing=req.item;server.self.appearance.outfit=req.item;}
  if(req?.action==='say')server.self.speech={text:req.text,to:req.target?'SCM Макс':'',remaining_ms:9000};
  const data=JSON.parse(JSON.stringify(url.endsWith('/catalog')?catalog:server));if(delay)await delay;
  return{ok:true,status:200,json:async()=>data};
 }};context.window=context;vm.createContext(context);
let source=fs.readFileSync(path.join(root,'city.js'),'utf8');source=source.replace('requestAnimationFrame(render);connect();',`globalThis.testCity={connect,send,movement,render,shop,interact,resize,inventory,beginEdit,endEdit,accept,worldToScreen,vehicleMenu,compose,characterCreator,showSheet,closeSheet,target,enterShop,clearRoute,settingsMenu,get goal(){return goal},get volumes(){return volumes},get tileCount(){return cityTiles.size},clientPoint,physicalPoint,human,editPrice,combatMenu,combatAttack,wardrobe,unlockAudio,sound,engineSound,get local(){return local},get ready(){return ready},get acting(){return acting},get camera(){return camera},get screen(){return screen},get editing(){return editing},setInput(x,y){input={x,y}},setPending(p){pending=p},get snap(){return snap},get draft(){return draft},setSelected(id){selected=id}};`);
vm.runInContext(source,context,{filename:'city.js'});
const app=context.testCity;
function frame(dt=16){now.value+=dt;app.render(now.value);}
(async()=>{
 await app.connect();assert(app.ready);assert.equal($('creator').hidden,false);await $('maleChoice').onclick();assert.equal($('creator').hidden,true);assert.equal(server.state.gender,'male');assert.equal($('sheet').style.display,undefined,'first entry must not open blocking help');
 let start=app.local.x;app.setInput(1,0);for(let i=0;i<30;i++)frame();assert(app.local.x>start+60,'walk responds immediately');
 // Background request is unresolved while the player keeps moving.
 let release;delay=new Promise(r=>release=r);const pending=app.movement();app.setPending(pending);start=app.local.x;for(let i=0;i<20;i++)frame();assert(app.local.x>start+45,'network must not freeze walking');const predicted=app.local.x;release();await pending;delay=null;assert.equal(app.local.x,predicted,'reply must preserve movement after sampled position');
 // randomUUID is deliberately unavailable in this WebView fixture.
 failMoves=true;app.shop('car');assert.equal($('sheetTitle').textContent,'Автосалон · SCM Motors');assert(!$('sheetBody').children.some(c=>c.className==='tabs'));const findButton=(node,text)=>{if(node.tagName==='button'&&node.textContent===text)return node;for(const child of node.children||[]){const found=findButton(child,text);if(found)return found;}return null;};findButton($('sheetBody'),'Купить').onclick();assert.equal($('confirm').style.display,'flex');await $('confirmBuy').onclick();assert(server.state.cars.includes('compact'),'purchase confirmation button must work without UUID and without movement');assert.equal(server.balance,97000);assert.equal(server.state.cars[0],'compact');assert(!app.acting);
 const purchase=requests.find(x=>x.req?.action==='buy');assert.match(purchase.req.request_key,/^[a-zA-Z0-9_-]{16,80}$/);
 failMoves=false;const driveStart=requests.length;const driveButton=findButton($('sheetBody'),'За руль');assert(driveButton);driveButton.onclick();await new Promise(r=>setImmediate(r));assert.equal(server.self.driving,'compact');assert.equal($('driveControls').hidden,false);const driveRequests=requests.slice(driveStart);assert.equal(driveRequests.length,1,'entering a car should be one request');assert(driveRequests[0].req.position);assert.equal($('actionProgress').hidden,true);
 const before={...app.local};$('gasButton').onpointerdown({preventDefault(){},pointerId:1});for(let i=0;i<35;i++)frame();assert(app.local.x>before.x+20,'gas moves car');
 $('steerRight').onpointerdown({preventDefault(){},pointerId:3});const angle=app.local.angle;for(let i=0;i<20;i++)frame();assert(app.local.angle>angle+.2,'joystick turns moving car');$('steerRight').onpointerup();$('gasButton').onpointerup();$('brakeButton').onpointerdown({preventDefault(){},pointerId:2});for(let i=0;i<30;i++)frame();assert.equal($('speed').textContent,'0 км/ч');$('brakeButton').onpointerup();
 assert(await app.send('drive',{item:'',confirm_fine:true},true));assert($('driveControls').hidden);
 // A failed purchase restores controls and allows subsequent actions.
 server.balance=0;app.snap.balance=0;assert.equal(await app.send('buy',{item:'sport'}),null);assert(!app.acting);server.balance=97000;assert(await app.send('buy',{item:'studio'}));
 for(const [w,h]of [[906,412],[412,906],[850,730],[730,850],[960,650]]){context.innerWidth=w;context.innerHeight=h;app.resize();frame();assert.equal(app.screen.w,Math.max(w,h));assert.equal(app.screen.h,Math.min(w,h));assert.equal($('rotateHint').hidden,true);const physical=app.physicalPoint(50,80),logical=app.clientPoint(physical.x,physical.y);assert.equal(logical.x,50);assert.equal(logical.y,80);}
 // In the rotated fallback, a rightward logical drag still moves right.
 context.innerWidth=412;context.innerHeight=892;app.resize();const jc=app.clientPoint(68,374),jp=app.physicalPoint(jc.x+30,jc.y),jx=app.local.x,jy=app.local.y;$('joystick').onpointerdown({pointerId:21,clientX:jp.x,clientY:jp.y,preventDefault(){}});for(let i=0;i<8;i++)frame();assert(app.local.x>jx,'rotated joystick must preserve direction');assert(Math.abs(app.local.y-jy)<.01);$('joystick').onpointerup({pointerId:21});
 context.innerWidth=960;context.innerHeight=650;app.resize();
 // Superadmin edits a price through the real UI; ordinary users do not see it.
 server.superadmin=true;app.accept(JSON.parse(JSON.stringify(server)),true);app.editPrice('sport');const priceInput=$('sheetBody').children.find(e=>e.tagName==='input');priceInput.value='4321';await findButton($('sheetBody'),'Сохранить цену').onclick();assert.equal(app.snap.prices.sport,4321);$('closeSheet').onclick();server.superadmin=false;app.accept(JSON.parse(JSON.stringify(server)),true);assert($('adminPriceButton').hidden);
 // Every long sheet scrolls in the displayed vertical direction, including rotation.
 for(const [w,h]of [[906,412],[412,906],[850,730]]){context.innerWidth=w;context.innerHeight=h;app.resize();app.showSheet('Длинный каталог');$('sheetBody').scrollTop=0;const down=app.physicalPoint(650,230),up=app.physicalPoint(650,80),target={closest:()=>null};$('sheetBody').handlers.pointerdown({pointerId:55,clientX:down.x,clientY:down.y,target});now.value+=100;$('sheetBody').handlers.pointermove({pointerId:55,clientX:up.x,clientY:up.y,preventDefault(){}});assert.equal($('sheetBody').scrollTop,150);$('sheetBody').handlers.pointerup({pointerId:55});app.closeSheet();}
 context.innerWidth=960;context.innerHeight=650;app.resize();
 // Cache avoids redoing thousands of static drawing operations every frame.
 app.resize();frame();if(process.env.CITY_RENDER_OUTPUT)fs.writeFileSync(process.env.CITY_RENDER_OUTPUT,$('game').bitmap.toBuffer('image/png'));
 // Touch another player, address a speech bubble and wave through real handlers.
 server.peers=[{uid:2,name:'SCM Макс',x:app.local.x+60,y:app.local.y,angle:0,driving:''}];app.accept(JSON.parse(JSON.stringify(server)),true);frame();
 const viewHit=app.worldToScreen(server.peers[0].x,server.peers[0].y),hit=app.physicalPoint(viewHit.x,viewHit.y);$('game').onpointerdown({pointerId:10,clientX:hit.x,clientY:hit.y});$('game').onpointerup({pointerId:10,clientX:hit.x,clientY:hit.y});assert.equal($('sheetTitle').textContent,'SCM Макс');
 findButton($('sheetBody'),'💬 Поговорить').onclick();const editor=$('sheetBody').children.find(e=>e.tagName==='textarea');assert(editor);editor.value='Привет, Макс!';await findButton($('sheetBody'),'Отправить').onclick();assert.equal($('sheet').style.display,'none');assert(requests.some(r=>r.req?.action==='say'&&r.req.target===2&&r.req.text==='Привет, Макс!'));frame();
 // New landmarks and both light phases render at the real expanded-map positions.
 for(const b of catalog.map.landmarks){server.self.x=b.x+b.w/2;server.self.y=b.y+b.h+80;app.accept(JSON.parse(JSON.stringify(server)),true);frame();assert(app.tileCount<=20);}
 if(process.env.CITY_RENDER_OUTPUT){context.innerWidth=892;context.innerHeight=412;app.resize();server.self.x=900;server.self.y=445;app.accept(JSON.parse(JSON.stringify(server)),true);frame();fs.writeFileSync(process.env.CITY_RENDER_OUTPUT,$('game').bitmap.toBuffer('image/png'));}
 // Wardrobe and full-body third-person boxing render through the real client.
 assert(await app.send('buy',{item:'mens_street'}));assert(await app.send('equip',{item:'mens_street'}));assert.equal(app.snap.self.appearance.outfit,'mens_street');
 server.boxing={id:1,status:'active',fighters:[{uid:1,name:'Ivan Amen',health:100,stamina:90,appearance:{gender:'male',outfit:'mens_street'}},{uid:2,name:'SCM Макс',health:83,stamina:80,appearance:{gender:'male',outfit:''}}],starts_ms:0,remaining_ms:90000,winner:null,server_ms:Date.now(),event:{actor:1,action:'boxing_heavy',damage:17,at_ms:Date.now()}};app.accept(JSON.parse(JSON.stringify(server)),true);frame();assert.equal($('boxingUI').hidden,false);assert.equal($('hud').style.display,'none');assert.equal($('hp1').style.width,'83%');await $('jabButton').onclick();assert(requests.some(r=>r.req?.action==='boxing_jab'));
 if(process.env.CITY_BOXING_OUTPUT)fs.writeFileSync(process.env.CITY_BOXING_OUTPUT,$('game').bitmap.toBuffer('image/png'));
 server.boxing=null;app.accept(JSON.parse(JSON.stringify(server)),true);assert.equal($('hud').style.display,'block');assert.equal($('boxingUI').hidden,true);
 // Owned clothing is visible in the actual wardrobe Canvas and can be applied.
 $('profileButton').onclick();assert.equal($('sheetTitle').textContent,'Мой профиль');assert($('sheetBody').children.some(c=>c.children?.some(x=>typeof x.getContext==='function'&&x.width===220)));app.wardrobe('wardrobe');const beforeOutfit=app.snap.state.wearing;const fitting=findButton($('sheetBody'),'Примерить');assert(fitting);fitting.onclick();assert.equal(app.snap.state.wearing,beforeOutfit);app.wardrobe('cars');assert($('sheetBody').children.some(c=>c.children?.some(b=>b.textContent==='Открыть гараж')));$('closeSheet').onclick();
 // Weapon modes and a street attack go through the actual client dispatcher.
 assert(await app.send('buy',{item:'pistol'}));assert(await app.send('buy',{item:'rifle'}));server.peers=[{uid:2,name:'SCM Макс',x:app.local.x+40,y:app.local.y,angle:0,driving:'',health:100}];app.accept(JSON.parse(JSON.stringify(server)),true);assert(await app.send('combat_mode',{item:'pistol'}));await app.combatAttack();assert.equal(app.snap.state.ammo.pistol,29);assert.equal(app.snap.peers[0].health,90);
 assert(await app.send('combat_mode',{item:'rifle'}));now.value+=600;const shootStart=requests.filter(r=>r.req?.action==='attack').length;$('interact').onpointerdown({preventDefault(){},pointerId:71});await new Promise(r=>setImmediate(r));now.value+=250;intervals.find(f=>String(f).includes('combatHeld'))();await new Promise(r=>setImmediate(r));$('interact').onpointerup();assert(requests.filter(r=>r.req?.action==='attack').length>=shootStart+2,'hold fires repeated attacks');assert(await app.send('combat_mode',{item:'free'}));
 // Synthesized audio nodes can be constructed for hits, shots and an engine.
 let audioStarts=0;const parameter=()=>({value:0,setValueAtTime(){},exponentialRampToValueAtTime(){},setTargetAtTime(){}}),node=()=>({frequency:parameter(),gain:parameter(),connect(){},start(){audioStarts++},stop(){}});context.AudioContext=class{constructor(){this.state='running';this.currentTime=0;this.sampleRate=8000;this.destination={};}createGain(){return node()}createOscillator(){return node()}createBiquadFilter(){return node()}createBuffer(ch,len){return{getChannelData:()=>new Float32Array(len)}}createBufferSource(){return node()}};app.unlockAudio();for(const kind of ['fists','pistol','rifle'])app.sound(kind);app.engineSound(true,120);assert(audioStarts>=6);
 // Route can be cancelled manually and disappears upon arrival, in both travel modes.
 server.home=null;server.self.scene='city';server.self.x=900;server.self.y=1080;server.peers=[];app.accept(JSON.parse(JSON.stringify(server)),true);
 app.target([1200,1080],'Пункт');assert(app.goal);assert.equal($('cancelRoute').hidden,false);$('cancelRoute').onclick();assert.equal(app.goal,null);
 app.target([920,1080],'Прибытие');frame();assert.equal(app.goal,null);assert.equal($('cancelRoute').hidden,true);
 // Entering a physical shop opens its interior; exiting restores street presence.
 server.self.x=900;server.self.y=390;app.accept(JSON.parse(JSON.stringify(server)),true);await app.enterShop('car');assert.equal(app.snap.state.interior,'car');assert.equal($('closeSheet').textContent,'← В город');frame();await app.closeSheet();assert.equal(app.snap.state.interior,undefined);assert.equal($('sheet').style.display,'none');
 // Settings have three separate controls, including zero engine volume.
 app.settingsMenu();const sliders=$('sheetBody').children.flatMap(c=>c.children||[]).filter(e=>e.tagName==='input');assert.equal(sliders.length,3);sliders[0].value='0';sliders[0].oninput();assert.equal(app.volumes.engine,0);sliders[2].value='18';sliders[2].oninput();assert.equal(app.volumes.radio,.18);await app.closeSheet();
 // Accepted movement prefix reconciles to contact, rather than retrying blocked trail.
 const contact=JSON.parse(JSON.stringify(server));contact.self.x=940;contact.self.y=1080;contact.state.motion={partial:true,reason:'wall'};app.accept(contact,false,{x:990,y:1080});assert.equal(app.local.x,940);delete server.state.motion;
 // Distinct building silhouettes render using the real Canvas implementation.
 for(const b of catalog.map.buildings.filter(b=>b.architecture)){server.self.x=b.x+b.w/2;server.self.y=b.y+b.h+45;app.accept(JSON.parse(JSON.stringify(server)),true);frame();assert(app.tileCount<=20);}
 if(process.env.CITY_DISTRICT_OUTPUT)fs.writeFileSync(process.env.CITY_DISTRICT_OUTPUT,$('game').bitmap.toBuffer('image/png'));
 // Editor can take an item off the floor and place it again without saving first.
 server.self.scene='home:1:studio';server.self.x=6.5;server.self.y=8;server.state.furniture=[{id:1,item:'sofa'}];server.state.homes.studio.layout=[{id:1,x:1,y:1,rotation:0}];server.home={owner:1,item:'studio',...server.state.homes.studio,furniture:server.state.furniture};await app.movement();app.beginEdit();app.setSelected(1);$('storeButton').onclick();app.inventory();assert($('sheetBody').children.some(c=>c.children?.some(b=>b.textContent==='Разместить')),'removed furniture returns to current inventory');app.endEdit();frame();
 console.log('SCM City client checks passed: arrival/cancel route, shop interior/exit, volume sliders, collision reconciliation, diverse buildings, motion during latency, prediction, legacy WebView purchase, driving/steering/brake, failed purchase recovery, 5 landscape/Fold viewports and rotated joystick, scrolling lists in three orientations, one-request car entry, price editor and category-only shops, nearby-player tap and addressed speech, expanded city landmarks, bounded tile cache, character creation, clothing/equip, full-body boxing and health UI, wardrobe preview, firearm/fist modes and held automatic fire, synthesized sounds/engine, furniture inventory, real Canvas render.');
})().catch(e=>{console.error(e);process.exitCode=1;});
