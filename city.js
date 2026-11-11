'use strict';
(() => {
const $ = id => document.getElementById(id), canvas=$('game'), mini=$('mini').getContext('2d');
let ctx=canvas.getContext('2d'), cityTiles=new Map(), phaseKey=-1, night=1, steeringInput=0, socialClock=0, creating=false, rotatedView=false, physicalWidth=0, moveTrail=[], lastTrail=0, motion=0, driveSpeed=0, pedals={gas:false,reverse:false,brake:false}, exhaust=[], lastSmoke=0, peerViews=new Map();
let volumes={engine:.5,effects:.65,radio:.35};try{const saved=JSON.parse(window.localStorage?.getItem('scmCitySettings')||'{}');for(const k of Object.keys(volumes))if(Number.isFinite(saved[k]))volumes[k]=Math.max(0,Math.min(1,saved[k]));}catch{}
const tg=window.Telegram?.WebApp; tg?.ready(); tg?.expand(); tg?.disableVerticalSwipes?.();
let catalog, items={}, snap=null, local={x:900,y:1080,angle:0}, camera={x:0,y:0,z:1}, screen={w:0,h:0}, editing=false, draft=[], selected=null, editVersion=0;
const heldReleases=[];
let attackVisual=null,attackVisualSequence=0,worldSyncAt=0,lastMoveRtt=0;
let portraitKey='',lastMiniAt=0,minimapBase=null,activeDriving=0;const visualSprites=new Map();
let impactPoint=null,menuOpen=false,unackedMove=null,movementFlight=null,movementSequence=0,localFuel=100;const movementStream=requestKey();
let combatBusy=false,combatHeld=false,combatTarget=null,nextAttack=0,lastCombatPointer=-9999,soundCtx=null,engineOsc=null,engineGain=null,soundOn=true;const heardEvents=new Map();
let ready=false, busy=false, acting=false, pending=Promise.resolve(), last=0, sheetOpen=false, goal=null, shopTab='home', resting='', syncAt=0, input={x:0,y:0}, keys={}, drag=null, lastPoll=0, denied=false, polling=false;
const fmt=n=>Number(n).toLocaleString('ru-RU'), distance=(a,b)=>Math.hypot(a.x-b[0],a.y-b[1]), icon={home:'🏠',car:'🚘',furniture:'🛋',clothes:'👕',weapon:'🔫',ammo:'◈'};
function toast(text){$('toast').textContent=text;$('toast').style.display='block';clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('toast').style.display='none',4000);}
function el(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;}
function button(text,fn,cls=''){const b=el('button',cls,text);b.onclick=fn;return b;}
function showSheet(title){closeMenu();stop();listGesture=null;scrollGeneration++;$('sheetBody').scrollTop=0;$('sheetTitle').textContent=title;$('sheetBody').replaceChildren();$('sheet').style.display='flex';$('closeSheet').textContent=snap?.state.interior?'← В город':'✕ Закрыть';sheetOpen=true;return $('sheetBody');}
async function closeSheet(){if(snap?.state.interior){const v=await send('shop_exit');if(!v)return;}$('closeSheet').textContent='✕ Закрыть';listGesture=null;scrollGeneration++;$('sheet').style.display='none';sheetOpen=false;}
function stop(){for(const release of heldReleases)release();combatHeld=false;if(engineGain&&soundCtx)engineGain.gain.setTargetAtTime(0,soundCtx.currentTime,.03);input={x:0,y:0};keys={};pedals={gas:false,reverse:false,brake:false};driveSpeed=0;motion=0;steeringInput=0;joyId=null;joyOrigin=null;for(const id of ['gasButton','reverseButton','brakeButton','steerLeft','steerRight'])$(id)?.classList.remove('pressed');$('stick').style.transform='';resting='';}
function ask(title,text,fn,label='Купить'){stop();$('confirmTitle').textContent=title;$('confirmText').textContent=text;$('confirmBuy').textContent=label;$('confirm').style.display='flex';$('confirmBuy').onclick=async()=>{$('confirm').style.display='none';await fn();};}
$('confirmCancel').onclick=()=>$('confirm').style.display='none';$('closeSheet').onclick=closeSheet;
async function api(path,data){
 const res=await fetch('/api/city/'+path,{method:data?'POST':'GET',headers:{'X-Telegram-Init-Data':tg?.initData||'','Content-Type':'application/json'},body:data?JSON.stringify(data):undefined,signal:globalThis.AbortSignal?.timeout?.(12000)});
 let value;try{value=await res.json();}catch{throw Error('Сервер недоступен. Повторите подключение.');}
 if(!res.ok){if(res.status===401||res.status===403){denied=true;ready=false;stop();$('overlay').style.display='grid';$('spinner').hidden=true;$('loadingMessage').textContent=value.error||'Доступ закрыт';$('retry').hidden=false;}const e=Error(value.error||'Ошибка сервера');e.status=res.status;throw e;}return value;
}
function accept(value,force=false,sentPose=null){
 worldSyncAt=performance.now();
 const revived=snap&&value.self.life!==snap.self.life;const sceneChanged=snap&&value.self.scene!==snap.self.scene;if(revived){force=true;combatTarget=null;combatHeld=false;toast('Вы возродились. Покупки сохранены.');}
 const tolerance=value.self.scene==='city'?45:.5;
 if(!snap||sceneChanged||force){activeDriving=0;moveTrail=[];camera.x=value.self.x;camera.y=value.self.y;}
 if(!snap||sceneChanged||force)local={x:value.self.x,y:value.self.y,angle:value.self.angle};
 else if(sentPose&&value.state.motion?.partial){activeDriving=0;local={x:value.self.x,y:value.self.y,angle:value.self.angle};moveTrail=[];driveSpeed=0;}
 else if(sentPose){const dx=value.self.x-sentPose.x,dy=value.self.y-sentPose.y;if(Math.hypot(dx,dy)>.02){local.x+=dx;local.y+=dy;moveTrail=[];if(!free(local.x,local.y)){local.x=value.self.x;local.y=value.self.y;driveSpeed=0;}}}
 else if(Math.hypot(local.x-value.self.x,local.y-value.self.y)>tolerance)local={x:value.self.x,y:value.self.y,angle:value.self.angle};
 const tick=performance.now();if(sceneChanged)peerViews.clear();const online=new Set(value.peers.map(p=>p.uid));for(const id of peerViews.keys())if(!online.has(id))peerViews.delete(id);for(const p of value.peers){const old=peerViews.get(p.uid),from=old&&old.to.life===p.life?peerPosition(old,tick):p,span=old?Math.min(1300,Math.max(250,tick-old.at)):250;peerViews.set(p.uid,{from,to:p,at:tick,duration:span,walking:old?Math.hypot(p.x-from.x,p.y-from.y)/span*1000:0});}
 const previousBout=snap?.boxing?.id; if(previousBout!==value.boxing?.id)stop();const wasDriving=snap?.self.driving; snap=value;updatePortrait();$('viewport').classList.toggle('in-shop',!!value.state.interior);$('viewport').classList.toggle('driving-view',!!value.self.driving);updateCombat();if(value.prices){catalog.prices=value.prices;for(const item of catalog.items)if(value.prices[item.id]!==undefined)item.price=value.prices[item.id];} $('adminPriceButton').hidden=!value.superadmin;$('exitCarButton').hidden=!value.self.driving; $('fuelLabel').textContent=value.self.driving?'⛽ '+Math.floor(value.fuel??100)+' л · 🔧 '+(value.self.condition??100)+'%':''; if(wasDriving!==value.self.driving)driveSpeed=0; $('driveControls').hidden=!value.self.driving||editing; $('joystick').classList.toggle('driving',!!value.self.driving);$('hud').classList.toggle('driving',!!value.self.driving);$('driveSteering').hidden=!value.self.driving||editing;socialClock=performance.now(); $('joystick').setAttribute('aria-label',value.self.driving?'Руль: влево и вправо, вверх — газ':'Джойстик движения'); syncAt=performance.now();localFuel=Math.max(0,(value.fuel??100)-activeDriving*(catalog.fuel?.per_second||1/12));$('balance').textContent=compactMoney(value.balance)+' Е';$('level').textContent='УР. '+value.level;
 $('status').textContent='● '+value.peers.length+' рядом';$('status').style.color='#d2b779';
 $('location').textContent=value.home?items[value.home.item].name.toUpperCase():'ЛИПОВЫЙ РАЙОН · SCM CITY';
 $('mini').style.display=value.home?'none':'block';paintActionIcon(value.self.driving?'service':value.self.combat_mode==='fists'?'fists':['pistol','rifle'].includes(value.self.combat_mode)?'weapon':'hand');$('interact').querySelector('small').textContent=value.self.driving?'Сервис':value.self.combat_mode==='fists'?'Удар':['pistol','rifle'].includes(value.self.combat_mode)?'Огонь':'Действие';
 if(sceneChanged){stop();closeSheet();clearRoute();}updateBoxing();
}
async function acceptMovement(value,data){
 if(!value.motion_only){accept(value,false,data);return;}
 if(value.self.scene!==snap.self.scene||value.self.life!==snap.self.life||value.self.driving!==snap.self.driving){accept(await api('state'),true);return;}
 if(value.motion?.partial){local={x:value.self.x,y:value.self.y,angle:value.self.angle};moveTrail=[];activeDriving=0;driveSpeed=0;}
 else{const dx=value.self.x-data.x,dy=value.self.y-data.y;if(Math.hypot(dx,dy)>.02){local.x+=dx;local.y+=dy;moveTrail=[];if(!free(local.x,local.y)){local.x=value.self.x;local.y=value.self.y;driveSpeed=0;}}}
 snap={...snap,self:{...snap.self,...value.self},fuel:value.fuel,state:{...snap.state,motion:value.motion,_motion_ack:value.ack}};
 syncAt=performance.now();localFuel=Math.max(0,(value.fuel??100)-activeDriving*(catalog.fuel?.per_second||1/12));
}
let actionIconMode='';
function paintActionIcon(mode){if(mode===actionIconMode)return;actionIconMode=mode;const paths={hand:'<path d="M7 16V8a2 2 0 0 1 4 0v5V5a2 2 0 0 1 4 0v8-7a2 2 0 0 1 4 0v8-4a2 2 0 0 1 4 0v10c0 6-4 10-9 10-3 0-5-2-7-5l-4-6a2 2 0 0 1 3-3l3 3"/>',fists:'<path d="M5 13V8a2 2 0 0 1 4 0V6a2 2 0 0 1 4 0v1a2 2 0 0 1 4 0v1a2 2 0 0 1 4 0v10l-4 7H9l-5-7v-6c2-2 5-1 6 1l2 4h6M9 7v6m4-6v6m4-5v5"/>',weapon:'<path d="M3 9h24v7H16l-3 10H8l2-10H3Zm17 1v5M7 9V6h5"/>',service:'<path d="M20 3a7 7 0 0 0-8 9L3 21a3 3 0 0 0 4 4l9-9a7 7 0 0 0 9-8l-5 5-4-4Z"/>'};$('actionGlyph').innerHTML='<svg viewBox="0 0 30 32" aria-hidden="true">'+(paths[mode]||paths.hand)+'</svg>';}
function compactMoney(n){return Math.abs(n)>=1e6?(n/1e6).toLocaleString('ru-RU',{maximumFractionDigits:1})+' млн':Math.abs(n)>=1e4?(n/1e3).toLocaleString('ru-RU',{maximumFractionDigits:1})+' тыс.':fmt(n);}
function queuedDistance(origin){let total=0,prev=[origin.x,origin.y];for(const p of moveTrail){total+=Math.hypot(p[0]-prev[0],p[1]-prev[1]);prev=p;}return total+Math.hypot(local.x-prev[0],local.y-prev[1]);}
function recordStep(x,y){
 const p=[x,y],last=moveTrail[moveTrail.length-1];if(last&&Math.hypot(last[0]-x,last[1]-y)<.01)return;
 if(moveTrail.length>1){const a=moveTrail[moveTrail.length-2],b=last,dx=x-a[0],dy=y-a[1],length=Math.hypot(dx,dy),deviation=length?Math.abs(dx*(a[1]-b[1])-(a[0]-b[0])*dy)/length:Infinity;
  if(length<40&&deviation<.25&&(b[0]-a[0])*(x-b[0])+(b[1]-a[1])*(y-b[1])>=0){let clear=true;for(let i=1,n=Math.max(1,Math.ceil(length/2));i<=n;i++)if(!free(a[0]+dx*i/n,a[1]+dy*i/n)){clear=false;break;}if(clear){moveTrail[moveTrail.length-1]=p;return;}}
 }
 moveTrail.push(p);
}
async function movement(){
 if(!snap||editing)return;if(movementFlight)return movementFlight;
 if(!unackedMove){unackedMove={action:'move',stream:movementStream,seq:++movementSequence,x:local.x,y:local.y,angle:local.angle,path:moveTrail.splice(0,510),sync_only:(snap.self.combat_mode||'free')==='free'&&!snap.peers.some(p=>(p.combat_mode||'free')!=='free')&&performance.now()-worldSyncAt<Math.max(2000,lastMoveRtt*2),driving_seconds:Math.min(12,activeDriving)};activeDriving=0;if(impactPoint){unackedMove.path.push(impactPoint);impactPoint=null;}}
 const data=unackedMove;movementFlight=(async()=>{const began=performance.now();try{const value=await api('action',data);lastMoveRtt=performance.now()-began;unackedMove=null;await acceptMovement(value,data);}finally{movementFlight=null;}})();return movementFlight;
}
function requestKey(){
 if(globalThis.crypto?.randomUUID)return crypto.randomUUID().replaceAll('-','');
 const bytes=new Uint8Array(16);if(globalThis.crypto?.getRandomValues)crypto.getRandomValues(bytes);else for(let i=0;i<16;i++)bytes[i]=Math.floor(Math.random()*256);
 return Date.now().toString(36)+Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
}
async function send(action,data={},force=false){
 if(acting||!ready)return null;if(action==='drive'&&snap.self.driving&&data.item!==snap.self.driving&&!data.confirm_fine&&catalog.map.parking&&!isParked(local.x,local.y)){ask('Неправильная парковка','Здесь нельзя оставлять машину. Штраф 1 000 Е. Через 10 минут машину эвакуируют; получение на штрафстоянке — ещё 1 500 Е. Можно отменить и припарковаться.',async()=>{if(await send(action,{...data,confirm_fine:true},force))closeSheet();},'Выйти · штраф 1 000 Е');return null;}acting=true;stop();busy=true;$('actionProgress').hidden=false;$('actionProgress').textContent=action==='drive'?(data.item?'Садимся за руль…':'Выходим из машины…'):'Выполняем…';
 try{
  await pending.catch(()=>{});if(unackedMove)await movement();
  const request={action,...data,request_key:requestKey()};
  // Purchases and furniture edits do not depend on a position update succeeding.
  if(['enter','exit','drive','job_start','job_finish','say','wave','boxing_join','refuel','repair','sit','shop_enter','release_car'].includes(action)&&!editing){request.position={x:local.x,y:local.y,angle:local.angle,path:moveTrail.splice(0,510),driving_seconds:Math.min(12,activeDriving)};activeDriving=0;}
  let value;try{value=await api('action',request);}catch(e){if(e.status)throw e;value=await api('action',request);}
  accept(value,force);if(['boxing_jab','boxing_heavy'].includes(action))sound('fists');try{tg?.HapticFeedback?.impactOccurred('light');}catch{}return value;
 }catch(e){if(e.status===409&&['buy','refuel','decorate','paint','repair'].includes(action)){try{catalog=await api('catalog');items=Object.fromEntries(catalog.items.map(i=>[i.id,i]));}catch{}}toast(e.message);return null;}finally{busy=false;acting=false;$('actionProgress').hidden=true;}
}
function closeMenu(){menuOpen=false;$('nav').hidden=true;$('viewport').classList.remove('menu-open');$('menuButton').setAttribute('aria-expanded','false');}
function toggleMenu(){if(editing){toast('Сначала сохраните обстановку');return;}if(menuOpen){closeMenu();return;}stop();menuOpen=true;$('nav').hidden=false;$('viewport').classList.add('menu-open');$('menuButton').setAttribute('aria-expanded','true');}
$('menuButton').onclick=toggleMenu;$('avatarButton').onclick=()=>wardrobe();$('mapQuickButton').onclick=()=>$('mapButton').onclick();
$('nav').addEventListener('click',e=>{if(e.target?.closest?.('button'))closeMenu();});
function characterCreator(){creating=true;stop();$('creator').hidden=false;}
for(const gender of ['male','female'])$(gender+'Choice').onclick=async()=>{const value=await send('avatar',{gender});if(value){creating=false;$('creator').hidden=true;toast('Персонаж создан. Добро пожаловать в SCM City!');}};
function updateBoxing(){const bout=snap.boxing;$('boxingUI').hidden=!bout;$('hud').style.display=bout?'none':'block';if(!bout)return;
 const names=['boxP1','boxP2'];for(let i=0;i<2;i++){const f=bout.fighters[i];$(names[i]).textContent=f?f.name:'Ищем соперника…';$('hp'+i).style.width=(f?.health??100)+'%';$('energy'+i).style.width=(f?.stamina??100)+'%';$('hpText'+i).textContent=f?f.health+' / 100':'—';}
 $('boxingLeave').textContent=bout.status==='finished'?'Вернуться в город':'Выйти с ринга';
 for(const id of ['jabButton','heavyButton','guardButton','dodgeButton'])$(id).disabled=bout.status!=='active'||bout.starts_ms>0;
}
for(const [id,action]of [['jabButton','boxing_jab'],['heavyButton','boxing_heavy'],['guardButton','boxing_guard'],['dodgeButton','boxing_dodge']])$(id).onclick=()=>send(action);
$('boxingLeave').onclick=()=>send('boxing_leave');
function boxer(f,index,bout,now){
 if(!f)return;const x=screen.w*(index===0?.29:.71),base=screen.h*.66,scale=Math.min(screen.w/420,screen.h/780),elapsed=now-socialClock,event=bout.event,eventAge=event?(bout.server_ms+elapsed-event.at_ms):9999,punch=event?.actor===f.uid&&['boxing_jab','boxing_heavy'].includes(event.action)&&eventAge<400?Math.sin(Math.max(0,eventAge)/400*Math.PI):0,hit=event&&event.actor!==f.uid&&event.damage>0&&eventAge<300,lean=f.dodge?20:0;
 const outfit=items[f.appearance?.outfit],color=outfit?.color||(index===0?'#65c8c8':'#b786ce');ctx.save();ctx.translate(x+(hit?(index===0?-5:5):0),base);ctx.scale(scale*(index===0?1:-1),scale);ctx.fillStyle='#0006';ctx.beginPath();ctx.ellipse(0,3,39,12,0,0,Math.PI*2);ctx.fill();
 // Full-body side view with animated gloves and guarded stance.
 round(-28,-76,19,72,9,'#202e47');round(5,-76,20,72,9,'#293a55');round(-34,-9,31,12,5,'#e1e9e7');round(2,-9,31,12,5,'#e1e9e7');
 ctx.translate(-lean,0);round(-32,-151,65,87,20,color);rect(-30,-84,60,15,'#40506b');rect(-29,-82,58,5,'#c8c7cf');round(-24,-205,47,57,19,'#d5aa8a');round(-25,-207,48,16,10,'#332c3b');if(f.appearance?.gender==='female')round(-30,-198,12,64,6,'#332c3b');rect(9,-180,4,5,'#493730');rect(12,-163,10,3,'#a16f61');
 round(-37,-138,20,48,9,'#d5aa8a');round(-43,-109,29,29,12,index===0?'#d75470':'#5b8de3');const armX=22+punch*55,armY=f.guard?-165:-131;round(14,-144,armX-5,19,9,'#d5aa8a');round(armX-2,armY,33,32,13,index===0?'#e7687a':'#6e9eeb');rect(armX+4,armY+5,17,4,'#ffffff55');ctx.restore();
}
function renderBoxing(now){const bout=snap.boxing,elapsed=now-socialClock;rect(0,0,screen.w,screen.h,'#111a2b');const g=ctx.createRadialGradient(screen.w/2,screen.h*.25,10,screen.w/2,screen.h*.4,screen.h*.7);g.addColorStop(0,'#415570');g.addColorStop(1,'#111a2b');ctx.fillStyle=g;ctx.fillRect(0,0,screen.w,screen.h);
 for(let row=0;row<3;row++)for(let x=10;x<screen.w;x+=25){round(x,screen.h*.27+row*17,11,11,5,'#18273c');}
 ctx.fillStyle='#324b64';ctx.beginPath();ctx.moveTo(screen.w*.12,screen.h*.43);ctx.lineTo(screen.w*.88,screen.h*.43);ctx.lineTo(screen.w*.99,screen.h*.74);ctx.lineTo(screen.w*.01,screen.h*.74);ctx.closePath();ctx.fill();label('SCM BOXING',screen.w/2,screen.h*.63,'#a4c6d944',Math.min(34,screen.w/14));
 for(const y of [.44,.48,.52]){ctx.strokeStyle=y===.48?'#d7dfdf':'#b85a75';ctx.lineWidth=3;ctx.beginPath();ctx.moveTo(screen.w*.1,screen.h*y);ctx.lineTo(screen.w*.9,screen.h*y);ctx.stroke();}boxer(bout.fighters[0],0,bout,now);boxer(bout.fighters[1],1,bout,now);
 for(const y of [.66,.7,.74]){ctx.strokeStyle=y===.7?'#d7dfdf99':'#b85a7588';ctx.lineWidth=3;ctx.beginPath();ctx.moveTo(0,screen.h*y);ctx.lineTo(screen.w,screen.h*y);ctx.stroke();}
 let text=bout.status==='waiting'?'Ждём второго игрока':bout.status==='finished'?(bout.winner?(bout.fighters.find(f=>f.uid===bout.winner)?.name||'Игрок')+' — победа!':'Бой завершён'):bout.starts_ms>elapsed?'Бой через '+Math.ceil((bout.starts_ms-elapsed)/1000):'РАУНД · '+Math.max(0,Math.ceil((bout.remaining_ms-elapsed)/1000))+' с';$('boxingStatus').textContent=text;
}
function card(item,subtitle){const c=el('div','card'),art=document.createElement('canvas');art.width=144;art.height=110;art.className='item-art';art.setAttribute?.('aria-label',item.name);const live=ctx;ctx=art.getContext('2d');try{const bg=ctx.createLinearGradient(0,0,144,110);bg.addColorStop(0,'#484638');bg.addColorStop(1,'#26333b');ctx.fillStyle=bg;ctx.fillRect(0,0,144,110);if(item.kind==='car'){ctx.save();ctx.translate(72,54);ctx.scale(1.3,1.3);car(0,0,-.6,snap?.state.car_colors?.[item.id]||item.color,false,false,item.id);ctx.restore();}else if(item.kind==='clothes'){ctx.save();ctx.translate(72,104);ctx.scale(1.8,1.8);human({uid:0,x:0,y:0,angle:Math.PI/2,walking:0,hideLabel:true,appearance:{gender:item.gender,outfit:item.id}},false);ctx.restore();}else if(item.kind==='furniture'){ctx.save();ctx.translate(25,22);ctx.scale(88/item.w,65/item.h);furniture({x:0,y:0,rotation:0},item);ctx.restore();}else if(item.kind==='home'){round(18,31,108,59,4,'#b9a487');ctx.fillStyle='#62716b';ctx.beginPath();ctx.moveTo(11,34);ctx.lineTo(72,9);ctx.lineTo(133,34);ctx.closePath();ctx.fill();for(const xx of [29,91]){rect(xx,48,23,23,'#405f6a');rect(xx+10,48,2,23,'#b2bcad');}round(61,53,22,37,2,'#3c5055');}else{ctx.strokeStyle='#e8d6b0';ctx.lineWidth=4;ctx.beginPath();ctx.moveTo(25,44);ctx.lineTo(115,44);ctx.lineTo(115,58);ctx.lineTo(70,58);ctx.lineTo(62,86);ctx.lineTo(47,86);ctx.lineTo(51,58);ctx.lineTo(25,58);ctx.closePath();ctx.stroke();if(item.kind==='ammo'){for(let k=0;k<5;k++)round(29+k*19,30,10,45,4,'#bea878');}}}finally{ctx=live;}c.append(art,el('h3','',item.name),el('p','',subtitle||''));return c;}
function shop(tab=shopTab){
 shopTab=tab;const root=showSheet({car:'Автосалон · SCM Motors',furniture:'Магазин мебели · Home',clothes:'Магазин одежды · SCM Style',home:'Покупка квартиры',weapon:'Оружие · SCM Arms'}[tab]);root.append(el('p','note','Покупки за ебалы с общего баланса SCM. Перед списанием — подтверждение.'));
 if(tab==='clothes')root.append(el('p','note','Купленная одежда появится в Профиле → Гардероб. Надеть и примерить можно там.'));
 for(const item of catalog.items.filter(i=>(i.kind===tab||(tab==='weapon'&&i.kind==='ammo'))&&(i.kind!=='clothes'||i.gender===snap.state.gender))){
  const owned=item.kind==='home'?!!snap.state.homes[item.id]:item.kind==='car'?snap.state.cars.includes(item.id):item.kind==='clothes'?(snap.state.clothes||[]).includes(item.id):item.kind==='weapon'?(snap.state.weapons||[]).includes(item.id):false;
  let chosenColor=snap.state.car_colors?.[item.id]||item.color;const desc=item.kind==='weapon'?`${item.damage} урона · ${item.rounds} патронов в комплекте`:item.kind==='ammo'?`${item.rounds} патронов`:item.kind==='home'?`${item.w} × ${item.h} клеток · гараж на ${item.slots} машины`:item.kind==='clothes'?(snap.state.wearing===item.id?'Сейчас на персонаже':'Наряд меняет внешний вид персонажа'):item.kind==='car'?`Скорость ${item.speed} · личный транспорт`:`${item.w} × ${item.h} · ${item.small?'для стола или полки':item.rug?'можно под мебель':'поворот и расстановка'}`;
  const c=card(item,desc),r=el('div','row');r.append(el('span','price',fmt(item.price)+' Е'));
  const b=button(owned?(item.kind==='car'?'За руль':item.kind==='clothes'?'Куплено':item.kind==='weapon'?'Выбрать':'Куплено'):'Купить',()=>{if(!owned&&snap.balance<item.price){toast('Недостаточно ебалов: нужно '+fmt(item.price)+' Е, на балансе '+fmt(snap.balance)+' Е');return;}if(owned&&item.kind==='weapon'){send('combat_mode',{item:item.id}).then(v=>{if(v)closeSheet();});return;}if(owned&&item.kind==='car'){send('drive',{item:item.id},true).then(v=>{if(v)closeSheet();});return;}const confirmedPrice=item.price;ask(item.name,`Купить за ${fmt(item.price)} ебалов? Сейчас на балансе ${fmt(snap.balance)} Е.`,async()=>{if(await send('buy',{item:item.id,expected_price:confirmedPrice,...(item.kind==='car'?{color:chosenColor}:{})})){toast('Покупка сохранена');shop(tab);}else shop(tab);},'Купить за '+fmt(item.price)+' Е');},'primary');b.disabled=owned&&((item.kind!=='car'&&item.kind!=='weapon')||(item.kind==='car'&&snap.self.scene!=='city'));r.append(b);c.append(r);if(item.kind==='car'&&!owned){const colors=el('div','swatches');for(const color of catalog.car_colors||['#242c30','#e0dfd2','#aa4545','#497f9c','#53745c','#9b9e9c']){const sw=button('',()=>{chosenColor=color;for(const n of colors.children)n.classList.remove('selected');sw.classList.add('selected');},'swatch');sw.style.background=color;sw.setAttribute('aria-label','Цвет автомобиля '+color);colors.append(sw);}c.append(colors);}if(snap.superadmin)c.append(button('⚙ Изменить цену',()=>editPrice(item.id)));root.append(c);
 }
}
function shopsMenu(){const root=showSheet('Магазины города');root.append(button('👤 Профиль и мои вещи',()=>wardrobe()));root.append(el('p','note','Подойдите к магазину и нажмите действие. Квартиры покупаются в разделе недвижимости.'));for(const [name,point]of [['Автосалон',[900,390]],['Мебель',[320,925]],...((catalog.map.landmarks||[]).filter(b=>['clothing','weapons','repair'].includes(b.kind)).map(b=>[b.name,[b.x+b.w/2,b.y+b.h+45]]))])root.append(button('⌖ '+name,()=>target(point,name)));root.append(button('🏠 Купить квартиру',()=>shop('home')));}
function editPrice(id){if(!snap.superadmin)return;const item=items[id],name=item?.name||(id==='fuel'?'Топливо · цена за литр':id==='paint'?'Перекраска автомобиля':id==='repair'?'Ремонт · цена за 1%':'Отделка квартиры'),root=showSheet('Настроить цену · '+name);const input=el('input','chat-input');input.type='number';input.inputMode='numeric';input.min=id==='fuel'?'1':'0';input.max='1000000000';input.value=String(catalog.prices?.[id]??item?.price??(id==='fuel'?10:100));input.setAttribute('aria-label','Цена в ебалах');root.append(el('p','note','Новая цена применяется для всех игроков. Настройка сохраняется после обновлений.'),input,button('Сохранить цену',async()=>{const price=Number(input.value);if(!Number.isInteger(price)||input.value===''){toast('Введите целое число');return;}if(await send('set_price',{item:id,price})){input.blur();toast('Цена сохранена');adminPrices();}},'primary'));}
function adminPrices(){if(!snap.superadmin)return;const root=showSheet('Суперадмин · цены SCM City');for(const kind of ['car','clothes','home','furniture','weapon','ammo']){root.append(el('h3','',({car:'Машины',clothes:'Одежда',home:'Квартиры',furniture:'Мебель',weapon:'Оружие',ammo:'Патроны'})[kind]));for(const item of catalog.items.filter(i=>i.kind===kind))root.append(button(item.name+' · '+fmt(item.price)+' Е',()=>editPrice(item.id)));}root.append(button('⛽ Топливо · '+fmt(catalog.prices?.fuel??10)+' Е за литр',()=>editPrice('fuel')),button('Отделка квартиры',()=>editPrice('decoration')),button('Перекраска автомобиля',()=>editPrice('paint')),button('Ремонт · за 1%',()=>editPrice('repair')));}
async function repairShop(){stop();busy=true;try{await pending.catch(()=>{});await movement();}catch(e){toast(e.message);return;}finally{busy=false;}const unit=catalog.prices?.repair??10,cost=(100-(snap.self.condition??100))*unit,root=showSheet('Ремонтная мастерская');root.append(el('p','note','Состояние автомобиля: '+(snap.self.condition??100)+'%. Цена за 1% ремонта — '+fmt(unit)+' Е.'),button(cost?'Починить · '+fmt(cost)+' Е':'Ремонт не требуется',()=>{if(!cost)return;ask('Починить автомобиль?',fmt(cost)+' Е поступит в казну SCM Банка.',async()=>{if(await send('repair',{expected_amount:cost})){toast('Автомобиль отремонтирован');closeSheet();}},'Починить');},'primary'));}
async function fuelShop(){stop();busy=true;try{await pending.catch(()=>{});await movement();}catch(e){toast(e.message);return;}finally{busy=false;}
 const unit=catalog.prices?.fuel??10,capacity=catalog.fuel?.capacity||100,current=snap.fuel??100,space=Math.max(0,capacity-current),root=showSheet('АЗС · Neon Fuel');let litres=Math.min(20,space);root.append(el('p','note','В баке '+current.toLocaleString('ru-RU',{maximumFractionDigits:1})+' / '+capacity+' л. Расход: 5 л/мин движения. Цена: '+fmt(unit)+' Е за литр.'));
 const card=el('div','card fuel-order'),output=el('h3',''),sum=el('p','price'),slider=el('input','volume-slider');slider.type='range';slider.min='0';slider.max=String(space);slider.step='.1';slider.value=String(litres);slider.setAttribute('aria-label','Сколько литров бензина залить');slider.disabled=space<.001;
 const buy=button('Заправить',()=>{const selected=litres,cost=Math.ceil(selected*unit-1e-7);ask('Заправить '+selected.toLocaleString('ru-RU',{maximumFractionDigits:2})+' л?','Стоимость '+fmt(cost)+' Е. Деньги поступят в казну SCM Банка.',async()=>{if(await send('refuel',{liters:selected,expected_price:unit,expected_amount:cost})){toast('Заправлено '+selected.toLocaleString('ru-RU',{maximumFractionDigits:1})+' л');await closeSheet();}else fuelShop();},'Оплатить '+fmt(cost)+' Е');},'primary');
 const update=()=>{litres=Math.max(0,Math.min(space,litres));output.textContent='Залить: '+litres.toLocaleString('ru-RU',{maximumFractionDigits:1})+' л';sum.textContent=fmt(Math.ceil(litres*unit-1e-7))+' Е';buy.textContent=space<.001?'Бак полный':'Заправить · '+fmt(Math.ceil(litres*unit-1e-7))+' Е';buy.disabled=litres<=0||space<.001;};slider.oninput=()=>{litres=Number(slider.value);update();};card.append(output,slider,sum,button('Полный бак',()=>{litres=space;slider.value=String(space);update();}),buy);root.append(card);update();if(snap.superadmin)root.append(button('⚙ Цена за литр',()=>editPrice('fuel')));
}
$('adminPriceButton').onclick=adminPrices;$('exitCarButton').onclick=()=>send('drive',{item:''},true).then(v=>{if(v)closeSheet();});
function clearRoute(arrived=false){goal=null;$('cancelRoute').hidden=true;if(arrived)toast('Вы прибыли к месту назначения');}
$('cancelRoute').onclick=()=>clearRoute();
async function enterShop(kind){if(await send('shop_enter',{kind},true)){clearRoute();shop(kind);}}
function target(point,label){goal={point,label};$('cancelRoute').hidden=false;closeSheet();toast(label+' — точка отмечена на карте');}
function homes(){
 const root=showSheet('Мои квартиры'),owned=Object.keys(snap.state.homes);
 if(!owned.length)root.append(el('p','empty','Пока нет своей квартиры. Купите студию, обставьте её и пригласите друзей.'),button('Выбрать квартиру',()=>shop('home'),'primary'));
 for(const id of owned){const item=items[id],room=snap.state.homes[id],c=card(item,`${room.layout.length} предметов · ${room.open?'гости разрешены':'доступ только вам'}`),r=el('div','row');
  if(snap.self.scene===`home:${snap.self.uid}:${id}`){r.append(button('Обустройство',()=>beginEdit(),'primary'),button('Выйти',()=>send('exit',{},true)));c.append(r,button('Обои и пол',()=>decorate(id)),button('🧰 Склад и расстановка',()=>{beginEdit();inventory();}),button('Купить мебель',()=>shop('furniture')));}
  else r.append(button('Ко входу',()=>target(item.door,item.name)),button('Войти',async()=>{if(await send('enter',{item:id},true))closeSheet();},'primary'));c.append(r);
  c.append(button(room.open?'🔒 Закрыть для гостей':'🔓 Разрешить гостей',async()=>{if(await send('privacy',{item:id,open:!room.open}))homes();}));root.append(c);
 }
}
function impoundPoint(){const b=catalog.map.landmarks.find(b=>b.kind==='impound');return b?[b.x+b.w/2,b.y+b.h+45]:[4460,935];}
function impoundMenu(){const root=showSheet('Штрафстоянка · SCM');root.append(el('p','note','После неправильной парковки машина стоит 10 минут, затем эвакуируется. Забрать свою машину здесь — 1 500 Е.'));if(!(snap.impounded||[]).length)root.append(el('p','empty','Ваших машин на штрафстоянке нет.'));for(const id of snap.impounded||[]){const c=card(items[id],'Получение — 1 500 Е');c.append(button('Забрать · 1 500 Е',()=>ask('Забрать '+items[id].name+'?','Будет списано 1 500 Е с общего баланса SCM.',async()=>{if(await send('release_car',{item:id,expected_price:1500},true)){await closeSheet();toast('Машина получена. Вы за рулём.');}},'Оплатить и забрать'),'primary'));root.append(c);}}
function garage(){const root=showSheet('Личный гараж');root.append(el('p','note','На разрешённой парковке машина автоматически убирается в гараж. Вне парковки: 1 000 Е и эвакуация через 10 минут. Со штрафстоянки — 1 500 Е.'));
 if(!snap.state.cars.length)root.append(el('p','empty','В гараже пока пусто.'),button('В автосалон',()=>target([900,390],'SCM Motors'),'primary'));
 for(const id of snap.state.cars){const item=items[id],active=snap.self.driving===id,held=(snap.impounded||[]).includes(id),deadline=snap.parking_deadlines?.[id],c=card(item,held?'На штрафстоянке':active?'Вы за рулём':deadline?'До эвакуации: '+Math.max(0,Math.ceil((deadline-(snap.server_time||Date.now()/1000))/60))+' мин.':(snap.state.garaged||[]).includes(id)?'В гараже':`Скорость ${item.speed}`);
 if(held)c.append(button('К штрафстоянке',()=>target(impoundPoint(),'Штрафстоянка'),'primary'));else{const b=button(active?'Выйти из машины':'Сесть за руль',async()=>{if(await send('drive',{item:active?'':id},true))closeSheet();},'primary');b.disabled=snap.self.scene!=='city';c.append(b,button('▣ Убрать в гараж',async()=>{if(await send('store_car',{item:id},true)){await closeSheet();toast('Машина убрана в гараж');}}));}c.append(button('Цвет автомобиля',()=>paintCar(id)));root.append(c);}}
function jobs(){const root=showSheet('Работа · доставка'),job=snap.state.job;root.append(el('p','note','Получайте ебалы за доставку посылок по городу. Награда — 100 Е и 25 опыта. До 1 000 Е в сутки. Между заказами — 30 секунд.'));
 if(job){root.append(el('div','card','Посылка получена. Доставьте её к отмеченной точке.'),button('Показать маршрут',()=>target(job.target,'Доставка'),'primary'),button('Завершить доставку',async()=>{if(await send('job_finish')){toast('+100 Е · +25 опыта');jobs();}}),button('Отменить заказ',async()=>{if(await send('job_cancel'))jobs();}));}
 else root.append(button('К почте',()=>target(catalog.map.depot,'Почта')),button('Получить посылку',async()=>{if(await send('job_start')){goal={point:snap.state.job.target,label:'Доставка'};closeSheet();toast('Посылка получена. Следуйте к маркеру.');}},'primary'));
}
async function friends(){const root=showSheet('В гости');root.append(el('p','note','Здесь квартиры игроков, которые сейчас онлайн и разрешили гостей. Подойдите ко входу в соответствующий дом.'));
 try{const value=await api('directory');if(!value.homes.length)root.append(el('p','empty','Пока никто не открыл квартиру для гостей.'));
 for(const h of value.homes){const item=items[h.item],c=card(item,'Хозяин: '+h.name);c.append(button('На карте',()=>target(item.door,item.name)),button('В гости',async()=>{if(await send('enter',{owner:h.owner,item:h.item},true))closeSheet();},'primary'));root.append(c);}}catch(e){toast(e.message);}
}
function help(){const root=showSheet('Добро пожаловать в SCM City');for(const [title,text]of [['Город','Передвигайтесь левым джойстиком. На компьютере — WASD или стрелки, E — действие. Подойдите к вывеске автосалона, мебели или почты и нажмите действие. Основной режим — горизонтальный, как на планшете. ⛶ включает полный экран.'] ,['За рулём','После покупки нажмите «За руль» в автосалоне или выберите машину в гараже. Кнопки ◀/▶ — руль, ГАЗ — разгон, НАЗАД — задний ход, ТОРМОЗ — остановка. На компьютере W/S — газ/назад, A/D — руль, пробел — тормоз. Выйти из машины можно кнопкой действия или через гараж.'],['Топливо','Бак 100 л — 20 минут движения, расход 5 л/мин. На стоянке расхода нет. На АЗС выберите литры бегунком и подтвердите сумму. С пустым баком доступен очень медленный ход.'],['Отдых в парке','Подойдите к лавочке и нажмите действие — персонаж сядет. Чтобы встать, начните движение. Радио доступно в игре и настройках звука.'],['Своя жизнь','Покупайте квартиры, машины и мебель за ебалы. Баланс общий с SCM Bot. Все покупки подтверждаются и сохраняются на сервере.'],['Обустройство','Войдите в квартиру → Квартиры → Обустройство. Добавляйте предметы со склада, перетаскивайте по клеткам, поворачивайте. Зелёная подсветка — свободное место, красная — препятствие. Книги и вазы ставьте на стол или полку.'],['Гости','Разрешите гостей в настройках квартиры. Другие игроки найдут её в разделе «В гости». Менять чужую обстановку нельзя.'],['Работа и прокачка','На почте берите доставку. За выполнение начисляются ебалы и опыт. Каждые 100 опыта — новый уровень.'],['Тестовая версия','Это закрытая альфа: компактный город с большим парком, имущество, одежда, местный чат и бокс-арена. Банды, полиция, торговля между игроками и бизнесы ещё не реализованы.']]){const c=el('div','card');c.append(el('h3','',title),el('p','',text));root.append(c);}root.append(button(soundOn?'🔊 Звук включён · выключить':'🔇 Звук выключен · включить',()=>{soundOn=!soundOn;if(!soundOn&&engineGain&&soundCtx)engineGain.gain.setTargetAtTime(0,soundCtx.currentTime,.03);if(soundOn)unlockAudio();help();}));}
function decorate(id){const room=snap.state.homes[id],root=showSheet('Обои и пол');let wall=room.wall,floor=room.floor;const cost=catalog.prices?.decoration??100;
 const controls=(title,colors,key)=>{root.append(el('p','note',title));const line=el('div','swatches');colors.forEach((color,i)=>{const b=button('',()=>{if(key==='wall')wall=i;else floor=i;for(const n of line.children)n.classList.remove('selected');b.classList.add('selected');},'swatch'+((key==='wall'?wall:floor)===i?' selected':''));b.style.background=color;b.setAttribute('aria-label',title+' '+(i+1));line.append(b);});root.append(line);};controls('Цвет стен',catalog.walls,'wall');controls('Напольное покрытие',catalog.floors,'floor');root.append(el('p','note','Смена отделки — '+fmt(cost)+' Е.'),button('Применить за '+fmt(cost)+' Е',()=>ask('Изменить отделку?','С общего баланса спишется '+fmt(cost)+' ебалов.',async()=>{if(await send('decorate',{item:id,wall,floor,expected_price:cost},true))closeSheet();},'Применить'),'primary'));
}
function beginEdit(){if(!snap.home||snap.home.owner!==snap.self.uid)return;stop();editing=true;draft=JSON.parse(JSON.stringify(snap.home.layout));editVersion=snap.state.version;selected=null;closeSheet();$('editor').style.display='flex';$('nav').style.display='none';$('joystick').style.display='none';$('driveControls').hidden=true;$('driveSteering').hidden=true;$('interact').style.display='none';$('hint').textContent='Выберите предмет и перетащите его по клеткам';}
function endEdit(){editing=false;selected=null;$('editor').style.display='none';$('nav').style.display='';closeMenu();$('joystick').style.display='block';$('driveControls').hidden=!snap.self.driving;$('driveSteering').hidden=!snap.self.driving;$('interact').style.display='block';closeSheet();}
function inventory(){const root=showSheet('Мебель со склада'),used=new Set(Object.entries(snap.state.homes).filter(([id])=>id!==snap.home.item).flatMap(([,r])=>r.layout.map(p=>p.id)));for(const p of draft)used.add(p.id);
 const available=snap.state.furniture.filter(p=>!used.has(p.id));if(!available.length)root.append(el('p','empty','На складе нет свободной мебели. Сохраните обстановку и купите предметы в магазине.'));
 for(const p of available){const item=items[p.item],c=card(item,`${item.w} × ${item.h}`);c.append(button('Разместить',()=>{draft.push({id:p.id,x:1,y:1,rotation:0});selected=p.id;closeSheet();},'primary'));root.append(c);}}
function furnitureItem(pid){const record=snap.home.furniture.find(p=>p.id===pid)||snap.state.furniture.find(p=>p.id===pid);return record?items[record.item]:null;}
function dims(item,rotation){return rotation%2?[item.h,item.w]:[item.w,item.h];}
function placementValid(p){const item=furnitureItem(p.id),room=items[snap.home.item],[w,h]=dims(item,p.rotation);if(p.x<0||p.y<0||p.x+w>room.w||p.y+h>room.h)return false;
 if(item.rug)return true;
 const overlaps=(a,aw,ah,b,bw,bh)=>a.x<b.x+bw&&a.x+aw>b.x&&a.y<b.y+bh&&a.y+ah>b.y;
 if(!item.small&&p.x<=Math.floor(room.w/2)&&p.x+w>Math.floor(room.w/2)&&p.y+h>room.h-2)return false;
 let supported=!item.small;
 for(const q of draft){if(q.id===p.id)continue;const other=furnitureItem(q.id),[qw,qh]=dims(other,q.rotation);if(item.small){if((other.surface||other.id==='table')&&p.x>=q.x&&p.y>=q.y&&p.x+w<=q.x+qw&&p.y+h<=q.y+qh)supported=true;if(other.small&&overlaps(p,w,h,q,qw,qh))return false;}
 else if(!other.small&&!other.rug&&overlaps(p,w,h,q,qw,qh))return false;}
 return supported;
}
$('rotateButton').onclick=()=>{const p=draft.find(p=>p.id===selected);if(p)p.rotation=(p.rotation+1)%4;};$('storeButton').onclick=()=>{draft=draft.filter(p=>p.id!==selected);selected=null;};$('inventoryButton').onclick=inventory;
$('cancelEdit').onclick=()=>ask('Отменить расстановку?','Несохранённые изменения будут отменены.',async()=>{endEdit();},'Отменить изменения');
$('saveEdit').onclick=async()=>{if(draft.some(p=>!placementValid(p))){toast('Красные предметы нужно переставить');return;}const value=await send('layout',{item:snap.home.item,layout:draft,version:editVersion},true);if(value){endEdit();toast('Обстановка сохранена');}};
$('homeButton').onclick=homes;$('garageButton').onclick=garage;$('shopButton').onclick=()=>{if(editing){toast('Сначала сохраните обстановку');return;}if(snap.home)shop('furniture');else shopsMenu();};$('jobButton').onclick=jobs;$('helpButton').onclick=help;$('mapButton').onclick=()=>{const root=showSheet('Город · карта районов');root.append(el('p','note','Выберите место — маршрут появится на миникарте.'));if(goal)root.append(button('✕ Отменить маршрут',()=>{clearRoute();closeSheet();}));for(const [point,title]of [[[900,390],'Автосалон SCM Motors'],[catalog.map.depot,'Почта · работа'],[[320,925],'Мебель · Home'],[[1790,1145],'Липовый парк · прогулки'],...(catalog.map.landmarks||[]).map(b=>[[b.x+b.w/2,b.y+b.h+45],b.name+(b.kind==='bank'?' · закрыто':'')])])root.append(button(title,()=>target(point,title)));};
function interact(){if(!ready||editing||busy)return;if(!snap.self.driving&&(snap.self.combat_mode||'free')!=='free'){if(performance.now()-lastCombatPointer>250)combatAttack();return;}
 if(snap.home){const cell={x:local.x,y:local.y};for(const p of snap.home.layout){const item=furnitureItem(p.id),[w,h]=dims(item,p.rotation);if(item.use&&Math.hypot(cell.x-p.x-w/2,cell.y-p.y-h/2)<3){resting=item.use;$('interactionState').textContent=resting;toast(resting);return;}}homes();return;}
 if(snap.self.driving){const workshop=(catalog.map.landmarks||[]).find(b=>b.kind==='repair'&&distance(local,[b.x+b.w/2,b.y+b.h+45])<180);if(workshop){repairShop();return;}const station=(catalog.map.landmarks||[]).find(b=>b.kind==='fuel'&&distance(local,[b.x+b.w/2,b.y+b.h+45])<180);if(station)fuelShop();else send('drive',{item:''},true);return;}
 if(snap.state.job&&distance(local,snap.state.job.target)<90){send('job_finish').then(v=>{if(v){goal=null;toast('+100 Е · +25 опыта');}});return;}
 if(distance(local,catalog.map.depot)<100){jobs();return;}const bench=(catalog.map.benches||[]).find(b=>distance(local,[b.x,b.y])<65);if(bench){send('sit',{bench:bench.id},true);return;}
 const ownCar=(snap.vehicles||[]).find(v=>v.owner===snap.self.uid&&Math.hypot(v.x-local.x,v.y-local.y)<90);if(ownCar){vehicleMenu(ownCar);return;}
 const peer=snap.peers.find(nearPlayer);if(peer){playerMenu(peer.uid);return;}
 const special=(catalog.map.landmarks||[]).find(b=>['clothing','arena','weapons','repair'].includes(b.kind)&&distance(local,[b.x+b.w/2,b.y+b.h+45])<140);if(special){if(special.kind==='clothing')enterShop('clothes');else if(special.kind==='weapons')enterShop('weapon');else if(special.kind==='repair')repairShop();else{const root=showSheet('Бокс-арена SCM');root.append(el('p','note','Бесплатный бой с другим игроком. Здоровье, выносливость, удары, блок и уклонение. Без ставок и потери ебалов.'),button('Войти на ринг',async()=>{if(await send('boxing_join'))closeSheet();},'primary'));}return;}
 const impound=(catalog.map.landmarks||[]).find(b=>b.kind==='impound'&&distance(local,[b.x+b.w/2,b.y+b.h+45])<145);if(impound){impoundMenu();return;}
 const bank=(catalog.map.landmarks||[]).find(b=>b.kind==='bank'&&distance(local,[b.x+b.w/2,b.y+b.h+45])<130);if(bank){const root=showSheet(bank.name);root.append(el('p','empty','Банк закрыт. Банковское приложение внутри SCM City находится в разработке. Обмен валют здесь пока недоступен.'));return;}
 if(distance(local,[900,390])<125){enterShop('car');return;}
 if(distance(local,[320,925])<125){enterShop('furniture');return;}
 if(distance(local,[320,390])<125&&!snap.state.homes.studio){enterShop('home');return;}
 for(const id of Object.keys(snap.state.homes)){if(distance(local,items[id].door)<130){send('enter',{item:id},true);return;}}
 garage();
}
$('interact').onclick=interact;
const joy=$('joystick');let joyId=null,joyOrigin=null;
function holdButton(id,press,release){const b=$(id);let pointer=null;b.onpointerdown=e=>{if(pointer!==null)return;e.preventDefault();pointer=e.pointerId;try{b.setPointerCapture(pointer);}catch{}press();b.classList.add('pressed');};const up=e=>{if(pointer===null||(e&&e.pointerId!==undefined&&pointer!==e.pointerId))return;pointer=null;release();b.classList.remove('pressed');};b.onpointerup=b.onpointercancel=b.onlostpointercapture=up;heldReleases.push(up);return up;}
for(const [id,key]of [['gasButton','gas'],['reverseButton','reverse'],['brakeButton','brake']])holdButton(id,()=>{pedals[key]=true;},()=>{pedals[key]=false;});

function joystick(e){e.preventDefault();const r=joy.getBoundingClientRect(),point=clientPoint(e.clientX,e.clientY),center=joyOrigin?.center||clientPoint(r.left+r.width/2,r.top+r.height/2),radius=joyOrigin?.radius||((rotatedView?r.height:r.width)/2),dx=point.x-center.x,dy=point.y-center.y,d=Math.hypot(dx,dy),travel=Math.max(10,radius-24),factor=Math.min(1,travel/Math.max(d,1));input={x:dx/Math.max(travel,d),y:dy/Math.max(travel,d)};$('stick').style.left=(radius-22)+'px';$('stick').style.top=(radius-22)+'px';$('stick').style.transform=`translate(${dx*factor}px,${dy*factor}px)`;}
joy.onpointerdown=e=>{if(joyId!==null)return;joyId=e.pointerId;const r=joy.getBoundingClientRect();joyOrigin={center:clientPoint(r.left+r.width/2,r.top+r.height/2),radius:(rotatedView?r.height:r.width)/2};try{joy.setPointerCapture(e.pointerId);}catch{}joystick(e);};joy.onpointermove=e=>{if(e.pointerId===joyId)joystick(e);};joy.onpointerup=joy.onpointercancel=joy.onlostpointercapture=e=>{if(e.pointerId===joyId){joyId=null;joyOrigin=null;input={x:0,y:0};$('stick').style.transform='';}};
for(const [id,dir]of [['steerLeft',-1],['steerRight',1]])holdButton(id,()=>{steeringInput=dir;},()=>{if(steeringInput===dir)steeringInput=0;});
window.addEventListener('keydown',e=>{unlockAudio();if(e.key==='Escape'){if(sheetOpen)closeSheet();else closeMenu();return;}if(sheetOpen||menuOpen||creating)return;if(e.key===' '&&!snap?.boxing&&!snap?.self.driving&&(snap?.self.combat_mode||'free')!=='free'){e.preventDefault();combatHeld=true;combatAttack();return;}if(snap?.boxing){const action={j:'boxing_jab',k:'boxing_heavy',l:'boxing_guard',' ':'boxing_dodge'}[e.key.toLowerCase()];if(action&&!e.repeat){e.preventDefault();send(action);}return;}keys[e.key.toLowerCase()]=true;if(['ArrowUp','ArrowDown','ArrowLeft','ArrowRight',' '].includes(e.key))e.preventDefault();if(e.key.toLowerCase()==='e'&&!e.repeat)interact();});window.addEventListener('keyup',e=>{if(e.key===' ')combatHeld=false;keys[e.key.toLowerCase()]=false;});window.addEventListener('blur',stop);document.addEventListener('visibilitychange',stop);
let listGesture=null,scrollGeneration=0,suppressListClickUntil=0;
function installScrolling(list,active){
function setListScroll(top){const max=Math.max(0,list.scrollHeight-list.clientHeight);list.scrollTop=Math.max(0,Math.min(max,top));}
list.addEventListener('pointerdown',e=>{if(e.target?.closest?.('input,textarea,select'))return;scrollGeneration++;const p=clientPoint(e.clientX,e.clientY);listGesture={id:e.pointerId,y:p.y,initialY:p.y,top:list.scrollTop,last:performance.now(),velocity:0,moved:false};});
list.addEventListener('pointermove',e=>{const g=listGesture;if(!g||g.id!==e.pointerId)return;const p=clientPoint(e.clientX,e.clientY),now=performance.now();if(!g.moved&&Math.abs(p.y-g.initialY)<6)return;g.moved=true;try{list.setPointerCapture(e.pointerId);}catch{}e.preventDefault();const delta=g.y-p.y;g.velocity=delta/Math.max(8,now-g.last);setListScroll(list.scrollTop+delta);g.y=p.y;g.last=now;});
function finishList(e){const g=listGesture;if(!g||g.id!==e.pointerId)return;listGesture=null;if(!g.moved)return;suppressListClickUntil=performance.now()+250;const generation=++scrollGeneration;let velocity=Math.max(-2.5,Math.min(2.5,g.velocity));let last=performance.now();function coast(now){if(generation!==scrollGeneration||!active())return;const dt=Math.min(32,Math.max(1,now-last));last=now;const before=list.scrollTop;setListScroll(before+velocity*dt);velocity*=Math.pow(.91,dt/16);if(Math.abs(velocity)>.025&&list.scrollTop!==before)requestAnimationFrame(coast);}requestAnimationFrame(coast);}
list.addEventListener('pointerup',finishList);list.addEventListener('pointercancel',()=>{listGesture=null;scrollGeneration++;});
list.addEventListener('click',e=>{if(performance.now()<suppressListClickUntil){e.preventDefault();e.stopImmediatePropagation();}},true);
}
installScrolling($('sheetBody'),()=>sheetOpen);installScrolling($('nav'),()=>menuOpen);
// Render in landscape even when Android keeps the physical WebView in portrait.
// Pointer coordinates use the inverse of exactly this viewport transform.
function clientPoint(x,y){return rotatedView?{x:y,y:physicalWidth-x}:{x,y};}
function physicalPoint(x,y){return rotatedView?{x:physicalWidth-y,y:x}:{x,y};}
function resize(){
 const priorRotation=rotatedView;const vv=window.visualViewport,pw=Math.round(vv?.width||innerWidth),ph=Math.round(vv?.height||tg?.viewportHeight||innerHeight),dpr=Math.min(2,devicePixelRatio||1);
 const typing=['TEXTAREA','INPUT'].includes(document.activeElement?.tagName);
 if(!typing||!physicalWidth)rotatedView=pw<ph;physicalWidth=pw;
 const w=rotatedView?ph:pw,h=rotatedView?pw:ph;if(screen.w&&priorRotation!==rotatedView)stop();screen={w,h};
 document.documentElement.style.setProperty('--game-w',w+'px');document.documentElement.style.setProperty('--view-w',pw+'px');document.documentElement.style.setProperty('--view-h',ph+'px');
 document.documentElement.classList.toggle('is-wide',true);document.documentElement.classList.toggle('virtual-landscape',rotatedView);
 const view=$('viewport');view.style.width=w+'px';view.style.height=h+'px';view.style.transform=rotatedView?'translateX('+pw+'px) rotate(90deg)':'none';
 const edges={};for(const side of ['top','right','bottom','left'])edges[side]=Math.max(tg?.safeAreaInset?.[side]||0,tg?.contentSafeAreaInset?.[side]||0);
 const mapping=rotatedView?{top:'right',right:'bottom',bottom:'left',left:'top'}:{top:'top',right:'right',bottom:'bottom',left:'left'};
 const resolved={};for(const side of Object.keys(mapping)){let inset=edges[mapping[side]];if(tg?.initData){if(rotatedView&&side==='left')inset=Math.max(inset,132);else if(!rotatedView&&side==='top')inset=Math.max(inset,92);}resolved[side]=inset;document.documentElement.style.setProperty('--tg-'+side,inset+'px');}
 const available=h-Math.max(10,resolved.top)-Math.max(12,resolved.bottom);document.documentElement.classList.toggle('compact-hud',available<330);document.documentElement.classList.toggle('shallow-hud',available<285);document.documentElement.classList.toggle('tight-hud',available<215);
 if(canvas.width!==Math.round(w*dpr))canvas.width=Math.round(w*dpr);if(canvas.height!==Math.round(h*dpr))canvas.height=Math.round(h*dpr);ctx.setTransform(dpr,0,0,dpr,0,0);ctx.imageSmoothingEnabled=true;
 $('rotateHint').hidden=true;
}
window.addEventListener('resize',resize);window.visualViewport?.addEventListener('resize',resize);window.addEventListener('orientationchange',resize);
try{tg?.onEvent?.('viewportChanged',resize);tg?.onEvent?.('safeAreaChanged',resize);tg?.onEvent?.('contentSafeAreaChanged',resize);}catch{}
async function fullLandscape(){try{if(tg?.isVersionAtLeast?.('8.0'))tg.requestFullscreen();else await document.documentElement.requestFullscreen?.();}catch{}try{await window.screen.orientation?.lock?.('landscape');}catch{}resize();}
$('screenButton').onclick=fullLandscape;
resize();
function rect(x,y,w,h,color){ctx.fillStyle=color;ctx.fillRect(x,y,w,h);}
function round(x,y,w,h,r,color){ctx.fillStyle=color;ctx.beginPath();ctx.roundRect(x,y,w,h,r);ctx.fill();}
function label(text,x,y,color='#e9e9fa',size=12){ctx.font=`700 ${size}px system-ui`;ctx.textAlign='center';ctx.fillStyle=color;ctx.fillText(text,x,y);}
function glow(x,y,r,color){const g=ctx.createRadialGradient(x,y,0,x,y,r);g.addColorStop(0,color);g.addColorStop(1,'transparent');ctx.fillStyle=g;ctx.fillRect(x-r,y-r,r*2,r*2);}
function worldToScreen(x,y){return{x:(x-camera.x)*camera.z+screen.w/2,y:(y-camera.y)*camera.z+screen.h/2};}
function screenToWorld(x,y){return{x:(x-screen.w/2)/camera.z+camera.x,y:(y-screen.h/2)/camera.z+camera.y};}
function landmark(b){
 const x=b.x,y=b.y,w=b.w,h=b.h;round(x-12,y-12,w+24,h+32,9,'#6b727c');round(x,y,w,h,8,b.color);
 if(b.kind==='fuel'){
  round(x+30,y+20,w-60,90,6,'#283b50');rect(x+30,y+20,w-60,9,'#70d5cf');label('NEON FUEL',x+w/2,y+65,'#b7f4e7',22);
  for(let k=0;k<4;k++){const xx=x+60+k*80;round(xx,y+135,30,60,4,'#c5d2d5');rect(xx+4,y+141,22,17,'#284d56');rect(xx+5,y+166,20,6,'#57bdad');ctx.strokeStyle='#1b2534';ctx.lineWidth=4;ctx.beginPath();ctx.moveTo(xx+30,y+150);ctx.bezierCurveTo(xx+56,y+150,xx+48,y+196,xx+33,y+185);ctx.stroke();}rect(x+30,y+h-20,w-60,2,'#c2d3d566');
 }else if(b.kind==='stadium'){
  round(x+18,y+18,w-36,h-36,25,'#90a2a4');round(x+32,y+32,w-64,h-64,18,'#376f50');ctx.strokeStyle='#e3efcaaa';ctx.lineWidth=3;ctx.strokeRect(x+53,y+48,w-106,h-96);ctx.beginPath();ctx.moveTo(x+w/2,y+48);ctx.lineTo(x+w/2,y+h-48);ctx.stroke();ctx.beginPath();ctx.arc(x+w/2,y+h/2,38,0,Math.PI*2);ctx.stroke();rect(x+38,y+h/2-30,15,60,'#e8e6ce');rect(x+w-53,y+h/2-30,15,60,'#e8e6ce');
 }else if(b.kind==='waterfront'){
  rect(x+16,y+16,w-32,h-32,'#367b97');for(let yy=y+20;yy<y+h-15;yy+=18){rect(x+25,yy,w-50,2,'#a6e4eb33');}rect(x+15,y+h-68,w-30,48,'#a18d76');for(let xx=x+28;xx<x+w-20;xx+=25)rect(xx,y+h-67,2,45,'#655e5b66');for(let xx=x+70;xx<x+w;xx+=120){tree(xx,y+h-60,.9);lamp(xx+35,y+h-40);}
 }else if(b.kind==='fair'){
  rect(x+14,y+14,w-28,h-28,'#576c65');for(let k=0;k<5;k++){const xx=x+30+k*78;round(xx,y+h-65,60,40,4,['#ba6a84','#6e9cbb','#b5a05c'][k%3]);rect(xx,y+h-65,60,10,'#eee0b5');}round(x+30,y+40,100,80,30,'#bf879c');for(let k=0;k<8;k++){const a=k*Math.PI/4;round(x+77+Math.cos(a)*29,y+75+Math.sin(a)*22,14,14,6,'#f1d6a1');}
 }
 round(x+w/2-140,y+h+3,280,24,4,'#142237');label(b.name,x+w/2,y+h+20,'#bfe7e6',11);
}
function ferris(x,y){
 const radius=83,angle=performance.now()/15000;ctx.strokeStyle='#c0b1c4';ctx.lineWidth=5;ctx.beginPath();ctx.arc(x,y,radius,0,Math.PI*2);ctx.stroke();ctx.lineWidth=2;for(let k=0;k<10;k++){const a=angle+k*Math.PI/5,xx=x+Math.cos(a)*radius,yy=y+Math.sin(a)*radius;ctx.strokeStyle='#b2b1c6';ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(xx,yy);ctx.stroke();round(xx-9,yy-5,18,13,4,['#e194b9','#84d8cf','#e8c984'][k%3]);if(night>.3)glow(xx,yy,14,'#ffc3ea35');}round(x-11,y-11,22,22,11,'#e8d2a2');
}
function streetFront(b,index){
 const x=b.x,y=b.y+b.h,w=b.w,cx=x+w/2,shop=['showroom','villa'].includes(b.architecture)||['clothing','weapons','repair'].includes(b.kind),warm=night>.3;
 if(shop){for(const side of [-1,1]){const xx=cx+side*Math.min(105,w*.28)-32;round(xx-3,y-72,70,58,3,'#263b42');const glass=ctx.createLinearGradient(xx,y-70,xx+64,y-15);glass.addColorStop(0,warm?'#e9bb78':'#8caaa8');glass.addColorStop(1,warm?'#967247':'#3d5f6c');ctx.fillStyle=glass;ctx.fillRect(xx,y-69,64,51);rect(xx+30,y-69,2,51,'#acb8ad');rect(xx+2,y-66,9,45,'#f8edc927');for(let k=0;k<3;k++){rect(xx+5+k*18,y-34,13,15,['#927b6a','#a3996a','#786c6e'][k]);rect(xx+5+k*18,y-35,13,2,'#e5cf9b');}rect(xx-2,y-17,68,5,'#c9be9f');if(warm)glow(xx+32,y-16,43,'#efb8621b');}
  const aw=Math.min(w-30,260);ctx.fillStyle='#2a333c40';ctx.beginPath();ctx.moveTo(cx-aw/2,y-88);ctx.lineTo(cx+aw/2,y-88);ctx.lineTo(cx+aw/2+8,y-71);ctx.lineTo(cx-aw/2-8,y-71);ctx.closePath();ctx.fill();for(let k=0;k<12;k++){const xx=cx-aw/2+k*aw/12;rect(xx,y-90,aw/12+1,12,k%2?'#c6b995':'#86735e');round(xx,y-81,aw/12+1,8,3,k%2?'#ded2b4':'#a48c6b');}
 }else if(['terrace','glass','courtyard'].includes(b.architecture)){
  for(let xx=x+24;xx<x+w-30;xx+=64){round(xx-3,y-85,35,33,2,'#3e4e50');rect(xx,y-83,29,27,warm&&(Math.floor(xx/64)+index)%3!==0?'#d6b678':'#6e9098');rect(xx+13,y-83,2,27,'#b1b5a6');rect(xx-7,y-54,43,6,'#b6aa93');rect(xx-7,y-48,43,13,'#36494b77');for(let k=0;k<7;k++)rect(xx-5+k*6,y-48,1,13,'#45575b');rect(xx-7,y-35,43,2,'#8d9990');round(xx+3,y-38,22,5,1,'#8e7959');for(let k=0;k<5;k++)round(xx+4+k*4,y-42-(k%2)*2,6,6,2,'#5c7b52');}
 }
 for(const xx of [x+10,x+w-28]){round(xx,y-12,19,13,2,'#787966');for(let k=0;k<6;k++){ctx.fillStyle=k%2?'#7e9661':'#55764f';ctx.beginPath();ctx.ellipse(xx+4+(k%3)*5,y-15-Math.floor(k/3)*4,5,4,0,0,Math.PI*2);ctx.fill();}}
}
function distinctBuilding(b,index){
 const {x,y,w,h}=b,cx=x+w/2,base=y+h,palette=['#a57d66','#d4c7aa','#72949e','#88776c','#c9bfa7','#a38c88'],color=palette[index%6];
 rect(x-12,y-10,w+24,h+26,night>.3?'#48565b':'#a6a695');round(x+15,y+20,w,h,12,'#09142150');
 const window=(xx,yy,ww=24,hh=30)=>{rect(xx-3,yy-3,ww+6,hh+6,'#3b4c52');rect(xx,yy,ww,hh,night>.3?'#d8b478':'#628d9e');rect(xx+ww*.48,yy,2,hh,'#a8b6af');rect(xx,yy+hh*.5,ww,2,'#a8b6af');rect(xx-4,yy+hh+1,ww+8,3,'#c9c3b0');};
 const door=(xx,yy)=>{round(xx-14,yy-40,28,40,3,'#34444b');rect(xx-10,yy-35,20,20,'#8ba8ad');rect(xx+7,yy-13,2,3,'#e4c275');rect(xx-22,yy,44,5,'#d1cab5');};
 if(b.architecture==='church'){
  // Cruciform nave and separate bell tower, with an illuminated dome and cross.
  rect(cx-52,y+48,104,h-48,'#d1c6af');rect(x+25,y+h*.48,w-50,75,'#c8bba4');rect(cx-47,y+44,94,h-65,'#6e867f');rect(x+21,y+h*.48-4,w-42,67,'#7a8f85');
  round(cx-39,y+24,78,90,35,'#b8a066');ctx.fillStyle='#d6be77';ctx.beginPath();ctx.ellipse(cx,y+43,31,28,0,0,Math.PI*2);ctx.fill();rect(cx-2,y-14,4,37,'#e2d09a');rect(cx-12,y-4,24,4,'#e2d09a');
  round(cx-30,base-58,60,58,25,'#857058');round(cx-19,base-45,38,45,16,'#3b4647');for(const xx of [x+49,x+w-72])window(xx,y+h*.48+11,24,33);
  round(x+w-61,y+8,49,72,12,'#d0c5af');round(x+w-57,y+2,41,25,18,'#bca164');rect(x+w-38,y-14,3,25,'#e2d09a');rect(x+w-45,y-7,17,3,'#e2d09a');round(x+w-49,y+31,24,30,10,'#34474b');
 }else if(b.architecture==='showroom'){
  round(x+5,y+10,w-10,h-10,20,'#d0c8b5');round(x+17,y+20,w-34,h-75,16,'#376275');for(let xx=x+27;xx<x+w-20;xx+=45){rect(xx,y+25,35,h-91,'#74a3ad');rect(xx+2,y+27,9,h-95,'#d9ece733');}
  for(let k=0;k<3;k++){ctx.save();ctx.translate(x+w*(k+1)/4,y+h*.43);ctx.scale(.95,.95);car(0,0,-Math.PI/3,['#ba5551','#d9ca92','#4b7b92'][k],false,false,k===2?'g_class':'sport');ctx.restore();}rect(x+12,base-46,w-24,46,'#3b555f');door(cx,base);rect(x+12,base-49,w-24,5,'#9be4d2');
 }else if(b.architecture==='heritage'){
  rect(x+10,y+15,w-20,h-15,'#c6b89a');rect(x+20,y+22,w-40,h-86,'#777e76');ctx.fillStyle='#867c6a';ctx.beginPath();ctx.moveTo(x+12,y+26);ctx.lineTo(cx,y);ctx.lineTo(x+w-12,y+26);ctx.lineTo(x+w-12,base-71);ctx.lineTo(x+12,base-71);ctx.closePath();ctx.fill();
  round(cx-26,y+8,52,65,8,'#c9bea1');ctx.fillStyle='#e3ddbf';ctx.beginPath();ctx.arc(cx,y+33,18,0,Math.PI*2);ctx.fill();ctx.strokeStyle='#4e5e60';ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(cx,y+20);ctx.lineTo(cx,y+33);ctx.lineTo(cx+9,y+39);ctx.stroke();for(let xx=x+38;xx<x+w-20;xx+=55)window(xx,base-62,25,29);door(cx,base);
 }else if(b.architecture==='cinema'){
  round(x+5,y+5,w-10,h-5,35,'#655167');round(x+18,y+18,w-36,h-76,28,'#35465c');for(let yy=y+24;yy<base-72;yy+=13)rect(x+30,yy,w-60,2,'#73809144');rect(x+15,base-57,w-30,57,'#ad977d');for(let xx=x+28;xx<x+w-20;xx+=42){round(xx,base-57,10,57,3,'#cfbea1');if(night>.3)glow(xx,base-35,31,'#e6b57c23');}round(cx-90,base-80,180,28,7,'#b86b79');label('SCM • НОЧЬ И МУЗЫКА',cx,base-61,'#fff0c7',10);door(cx,base);
 }else if(b.architecture==='villa'){
  round(x+12,y+18,w-24,h-18,10,'#d6c6a9');round(x+27,y+30,w-54,h-95,8,'#8d6554');ctx.fillStyle='#aa7b5f';ctx.beginPath();ctx.moveTo(x+22,y+31);ctx.lineTo(cx,y+5);ctx.lineTo(x+w-22,y+31);ctx.lineTo(x+w-22,y+h-79);ctx.lineTo(cx,y+h-57);ctx.lineTo(x+22,y+h-79);ctx.closePath();ctx.fill();
  for(let yy=y+32;yy<base-85;yy+=10)rect(x+29,yy,w-58,1,'#e3ad7a40');for(const xx of [x+43,x+w-67])window(xx,base-65);door(cx,base);round(cx+40,y+45,62,39,17,'#5d9ca8');round(cx+46,y+51,50,27,13,'#7fb9be');
 }else if(b.architecture==='glass'){
  round(x+18,y,w-36,h,25,'#364e60');round(x+28,y+8,w-56,h-56,20,'#668997');for(let xx=x+36;xx<x+w-30;xx+=30)for(let yy=y+16;yy<base-52;yy+=27){rect(xx,yy,24,22,(Math.floor(xx/30)+Math.floor(yy/27))%3===0?'#8cacb1':'#4c7182');rect(xx+2,yy+1,9,19,'#d8e8df18');}rect(x+20,base-45,w-40,45,'#435b64');door(cx,base);round(x+w-95,y+22,46,35,8,'#aac2c0');
 }else if(b.architecture==='terrace'){
  const unit=w/3;for(let k=0;k<3;k++){const xx=x+k*unit;rect(xx+3,y+20,unit-6,h-20,['#aa8b76','#b5ad94','#9d9290','#9bada7'][k]);ctx.fillStyle=['#796256','#6e7876','#756574','#6b767c'][k];ctx.beginPath();ctx.moveTo(xx,y+45);ctx.lineTo(xx+unit/2,y);ctx.lineTo(xx+unit,y+45);ctx.lineTo(xx+unit,base-83);ctx.lineTo(xx,base-83);ctx.closePath();ctx.fill();window(xx+unit/2-12,base-69,24,23);door(xx+unit/2,base);rect(xx+10,y+30,14,24,'#635854');}
 }else if(b.architecture==='courtyard'){
  rect(x,y,w,62,color);rect(x,y+50,75,h-50,color);rect(x+w-75,y+50,75,h-50,color);round(x+83,y+71,w-166,h-105,12,'#426653');round(cx-26,y+h*.55,52,46,20,'#70a3ac');for(let xx=x+18;xx<x+w-20;xx+=43)window(xx,y+19,23,26);for(const xx of [x+24,x+w-49]){window(xx,base-66);door(xx+12,base);}tree(cx,y+h*.76,.7);
 }else{
  round(x,y+10,w,h-10,8,'#8d8b7c');round(x+4,y+4,w-8,h-62,12,'#687b7b');for(let xx=x+22;xx<x+w-15;xx+=43){rect(xx,y+15,22,h-86,'#a8bbbb');rect(xx+3,y+19,16,h-94,'#5a7a84');}for(const xx of [x+28,x+w/2+8]){rect(xx,base-47,w/2-45,47,'#4d5b60');for(let yy=base-43;yy<base;yy+=8)rect(xx+3,yy,w/2-51,2,'#899694');}rect(x+4,base-56,w-8,5,'#c5b58d');
 }
 streetFront(b,index);
 round(cx-Math.min(w-22,255)/2,base+10,Math.min(w-22,255),20,4,'#263c43');label(b.name,cx,base+24,night>.3?'#f1d5a7':'#e2e8d9',9);
}
function building(b,index){
 if(b.architecture){distinctBuilding(b,index);return;}
 if(b.kind&&['fair','stadium','waterfront','fuel'].includes(b.kind)){landmark(b);return;}
 const x=b.x,y=b.y,w=b.w,h=b.h,neon=['#f1c38c','#71e6df','#bfa9ff','#f4a6cc','#e27fc5','#85b1d8','#eed090','#8cce9f'][index%8];
 if(b.kind==='park'){
  round(x,y,w,h,18,night>.3?'#29463b':'#68845b');round(x+15,y+15,w-30,h-30,12,night>.3?'#385b45':'#7f985f');
  ctx.strokeStyle=night>.3?'#7e8067':'#c1b696';ctx.lineWidth=25;ctx.beginPath();ctx.roundRect(x+40,y+40,w-80,h-80,20);ctx.stroke();ctx.lineWidth=31;ctx.beginPath();ctx.moveTo(x+w/2,y+4);ctx.lineTo(x+w/2,y+h-4);ctx.moveTo(x+4,y+h/2);ctx.lineTo(x+w-4,y+h/2);ctx.stroke();
  const fx=x+w/2,fy=y+h/2;round(fx-50,fy-36,100,72,29,'#a6ac97');round(fx-42,fy-29,84,58,24,'#4f8891');ctx.strokeStyle='#b8d3c388';ctx.lineWidth=2;ctx.beginPath();ctx.ellipse(fx,fy,29,17,0,0,Math.PI*2);ctx.stroke();
  for(let xx=x+65;xx<x+w-35;xx+=145)for(const yy of [y+80,y+h-75]){tree(xx,yy,1.05);lamp(xx+32,yy+8);}for(const xx of [x+65,x+w-65])for(let yy=y+220;yy<y+h-100;yy+=150)tree(xx,yy,.9);
  for(const bench of catalog.map.benches||[])if(bench.x>x&&bench.x<x+w&&bench.y>y&&bench.y<y+h){round(bench.x-26,bench.y-2,52,12,3,'#6f5039');for(let k=0;k<3;k++)rect(bench.x-24,bench.y+k*3,48,1,'#c09d6e');rect(bench.x-23,bench.y+10,4,9,'#35443c');rect(bench.x+19,bench.y+10,4,9,'#35443c');round(bench.x-26,bench.y-12,52,8,2,'#a17b50');lamp(bench.x+38,bench.y+7);}
  label('ЛИПОВЫЙ ПАРК · ПРОГУЛКИ И ОТДЫХ',x+w/2,y+h-16,'#e0ddbc',13);return;
 }
 // Stone pavement, cast shadow, textured facade and a lower roof plane.
 const facadeY=y+h-100,roofH=h-100,door=x+w/2,brick=index%3===0,facade=brick?'#8a6c5b':index%3===1?'#c1b7a2':'#8b9393';
 rect(x-19,y-15,w+38,h+49,night>.3?'#525961':'#a2a29a');
 for(let xx=x-18;xx<x+w+18;xx+=20)for(let yy=y-14;yy<y+h+33;yy+=20){rect(xx,yy,19,19,'#ffffff08');rect(xx,yy,19,1,'#111a2920');}
 ctx.fillStyle='#0c142b40';ctx.beginPath();ctx.moveTo(x+w,y+5);ctx.lineTo(x+w+34,y+31);ctx.lineTo(x+w+34,y+h+35);ctx.lineTo(x+28,y+h+35);ctx.lineTo(x,y+h);ctx.closePath();ctx.fill();
 const wall=ctx.createLinearGradient(x,facadeY,x,y+h);wall.addColorStop(0,facade);wall.addColorStop(1,brick?'#68564c':'#92968b');ctx.fillStyle=wall;ctx.fillRect(x,facadeY,w,100);
 // Mortar or plaster seams are intentionally fine, rather than large flat squares.
 for(let yy=facadeY+5;yy<y+h;yy+=brick?9:23){rect(x,yy,w,1,'#24283229');if(brick)for(let xx=x+((Math.floor(yy/9)%2)*13);xx<x+w;xx+=26)rect(xx,yy,1,9,'#2528322a');}
 rect(x-4,facadeY-4,w+8,6,'#d1cbb7');rect(x,y+h-8,w,8,'#4a514f');rect(x+w-8,facadeY+3,7,92,'#3e494e');rect(x+3,facadeY+3,3,92,'#d0c4a45a');
 for(const row of [0,1])for(let xx=x+24;xx<x+w-24;xx+=54){if(row===1&&Math.abs(xx-door)<38)continue;const yy=facadeY+12+row*46,lit=night>.3&&(Math.floor(xx/54)+index+row)%3!==0;
 rect(xx-3,yy-3,32,34,'#434c50');rect(xx,yy,26,27,lit?'#e2c38b':'#3f6675');const glass=ctx.createLinearGradient(xx,yy,xx+26,yy+27);glass.addColorStop(0,lit?'#f3d9a8':'#87acb0');glass.addColorStop(1,lit?'#c49d63':'#344e59');ctx.fillStyle=glass;ctx.fillRect(xx+1,yy+1,24,25);
 ctx.fillStyle='#d8e6df30';ctx.beginPath();ctx.moveTo(xx+1,yy+1);ctx.lineTo(xx+17,yy+1);ctx.lineTo(xx+1,yy+21);ctx.fill();rect(xx+12,yy,2,27,'#707c79');rect(xx,yy+13,26,2,'#7d8781');rect(xx-4,yy+28,34,3,'#c9c8b4');if(lit)glow(xx+13,yy+25,36,'#e9c27e18');
 }
 rect(door-17,y+h-41,34,41,'#323f44');rect(door-13,y+h-37,26,35,'#657e7d');rect(door-11,y+h-35,22,21,'#91b0aa55');rect(door+8,y+h-17,2,3,'#e6c58d');rect(door-26,y+h+1,52,5,'#cbc5b3');rect(door-30,y+h+6,60,4,'#8b8e87');
 // Roof materials vary: standing-seam metal, weathered concrete or terracotta.
 const roofColor=['#635f55','#686f6c','#806856','#626b73'][index%4];rect(x-5,y-5,w+10,roofH+6,'#b1b3a5');const roof=ctx.createLinearGradient(x,y,x+w,y+roofH);roof.addColorStop(0,roofColor);roof.addColorStop(1,'#454d50');ctx.fillStyle=roof;ctx.fillRect(x+3,y+3,w-6,roofH-5);
 const pitch=index%3===0;for(let yy=y+8;yy<y+roofH-3;yy+=pitch?9:22){rect(x+6,yy,w-12,1,pitch?'#d7b99029':'#141f2926');for(let xx=x+(pitch?(Math.floor(yy/9)%2)*12:0);xx<x+w-6;xx+=pitch?25:65)rect(xx+6,yy,1,pitch?9:22,'#111d2420');}
 rect(x,y,w,3,'#e0d6bd70');rect(x,y,3,roofH,'#c4c9b16b');rect(x+w-5,y+3,5,roofH-3,'#24343c');rect(x-3,y+roofH-2,w+6,6,'#303e45');rect(x-3,y+roofH-3,w+6,2,'#a4ada5');
 // Smaller service equipment and glass skylights keep the roof in scale.
 for(const xx of [x+35,x+w-80]){round(xx+4,y+25,47,31,2,'#17212c40');round(xx,y+21,46,28,2,'#8c9898');rect(xx+3,y+24,40,22,'#4c5c62');for(let k=0;k<6;k++)rect(xx+6+k*6,y+26,2,18,'#9ca7a2');rect(xx+18,y+49,9,22,'#7b8785');}
 round(door-41,y+25,82,43,3,'#283d46');rect(door-37,y+29,74,35,'#6e959d');for(let k=1;k<4;k++)rect(door-37+k*18,y+29,2,35,'#aeb9b2');rect(door-37,y+45,74,2,'#aeb9b2');rect(door-35,y+30,24,7,'#d3e5db35');
 rect(x+21,y+roofH-37,25,26,'#827466');rect(x+18,y+roofH-39,31,5,'#b4aaa0');for(let yy=y+roofH-33;yy<y+roofH-12;yy+=7)rect(x+22,yy,23,1,'#534b43');
 // Shop canopy, modest sign, street number and planters.
 const signWidth=Math.min(w-60,230),signY=y+h-50;round(door-signWidth/2,signY-16,signWidth,20,3,'#263c43');label(b.name,door,signY-2,night>.3?neon:'#e0dfcb',10);if(night>.3)glow(door,signY,75,neon+'19');rect(x+w-28,y+h-34,16,12,'#d0c7b3');label(String(10+index*2),x+w-20,y+h-25,'#3a4749',7);
 for(const xx of [x+7,x+w-23]){round(xx,y+h+15,19,13,2,'#727b6e');tree(xx+9,y+h+15,.42);}
 streetFront(b,index);
 if(b.kind==='bank'){round(door-47,y+h+15,94,16,3,'#393d40');label('ЗАКРЫТО',door,y+h+26,'#dbc4a2',9);}

}
function onRoad(x,y){if(catalog?.map.buildings.some(b=>b.kind==='park'&&x>b.x&&x<b.x+b.w&&y>b.y&&y<b.y+b.h))return false;return(x>=555&&Math.abs(((x-610+290)%580+580)%580-290)<55)||(y>=400&&Math.abs(((y-465+260)%520+520)%520-260)<65);}
function sprite(key,w,h,draw){
 let result=visualSprites.get(key);if(result){visualSprites.delete(key);visualSprites.set(key,result);return result;}
 result=document.createElement('canvas');result.width=w*2;result.height=h*2;const live=ctx;ctx=result.getContext('2d');try{ctx.scale(2,2);ctx.translate(w/2,h/2);draw();}finally{ctx=live;}visualSprites.set(key,result);while(visualSprites.size>72)visualSprites.delete(visualSprites.keys().next().value);return result;
}
function tree(x,y,s=1){if(onRoad(x,y))return;const variant=Math.abs(Math.floor(x*7+y*3))%3,art=sprite('tree:'+variant+':'+(night>.3?1:0),84,100,()=>{
 ctx.fillStyle='#071b2350';ctx.beginPath();ctx.ellipse(10,16,25,10,-.35,0,Math.PI*2);ctx.fill();round(-3,-7,7,34,3,'#6c5743');rect(-1,0,2,23,'#ad8a5a');
 const greens=night>.3?['#263e39','#355044','#405d42','#53684b']:['#355b46','#4c744b','#668952','#8f9e61'];
 for(let i=0;i<18;i++){const a=i*2.399,r=6+Math.sqrt(i)*4.4,xx=Math.cos(a)*r,yy=-15+Math.sin(a)*r*.77,rr=9+(i%4)*1.1;ctx.fillStyle=greens[i%4];ctx.beginPath();ctx.ellipse(xx,yy,rr,rr*.83,a*.15,0,Math.PI*2);ctx.fill();}
 for(let i=0;i<32;i++){const a=i*2.399,r=Math.sqrt(i)*3.8;ctx.fillStyle=i%3===0?'#d7d39b55':'#182f332e';ctx.beginPath();ctx.ellipse(Math.cos(a)*r-3,-20+Math.sin(a)*r*.7,2.2,1.2,a,0,Math.PI*2);ctx.fill();}
 });ctx.save();ctx.translate(x,y);ctx.scale(s,s);ctx.drawImage(art,-42,-50,84,100);ctx.restore();}
function lamp(x,y){if(onRoad(x,y))return;if(night>.3){glow(x,y+13,78,'#e7ad5330');ctx.fillStyle='#f2c06b13';ctx.beginPath();ctx.ellipse(x,y+10,46,19,-.3,0,Math.PI*2);ctx.fill();}ctx.strokeStyle='#232d30';ctx.lineWidth=3;ctx.beginPath();ctx.moveTo(x,y+6);ctx.lineTo(x,y-26);ctx.quadraticCurveTo(x,y-33,x+10,y-33);ctx.stroke();rect(x+1,y-26,1,27,'#82908777');round(x+6,y-36,13,7,3,'#263437');round(x+8,y-34,9,3,1,night>.3?'#ffe5a3':'#b6b9a7');round(x-5,y+4,10,5,2,'#303a3c');}
function car(x,y,angle,color,own=false,braking=false,model='sedan'){
 const art=sprite('car:'+model+':'+color,90,100,()=>{
 const suv=model==='g_class',sport=['sport','gt_r','hyper'].includes(model),wide=suv?17:16;ctx.fillStyle='#08132165';ctx.beginPath();ctx.ellipse(4,5,23,35,-.1,0,Math.PI*2);ctx.fill();
 for(const xx of [-19,14])for(const yy of [-20,13]){round(xx,yy,5,13,2,'#11191d');rect(xx+1,yy+3,3,7,'#788386');}
 ctx.beginPath();ctx.moveTo(-wide+5,-31);ctx.quadraticCurveTo(-wide,-30,-wide,-23);ctx.lineTo(-wide,24);ctx.quadraticCurveTo(-wide,31,-wide+7,32);ctx.lineTo(wide-7,32);ctx.quadraticCurveTo(wide,31,wide,24);ctx.lineTo(wide,-23);ctx.quadraticCurveTo(wide,-30,wide-5,-31);ctx.closePath();ctx.fillStyle=color;ctx.fill();
 const paint=ctx.createLinearGradient(-wide,0,wide,0);paint.addColorStop(0,'#ffffff32');paint.addColorStop(.28,'#ffffff0a');paint.addColorStop(.58,'#ffffff17');paint.addColorStop(1,'#08182177');ctx.fillStyle=paint;ctx.fill();
 round(-13,-10,26,30,suv?3:8,'#182d36');const glass=ctx.createLinearGradient(-12,-10,10,20);glass.addColorStop(0,'#9ab8bf');glass.addColorStop(.36,'#4a6b7b');glass.addColorStop(1,'#243f4e');ctx.fillStyle=glass;ctx.beginPath();ctx.moveTo(-10,-10);ctx.lineTo(10,-10);ctx.lineTo(13,-2);ctx.lineTo(-13,-2);ctx.closePath();ctx.fill();
 round(-11,1,22,12,suv?2:5,color);const roof=ctx.createLinearGradient(-10,1,10,13);roof.addColorStop(0,'#ffffff30');roof.addColorStop(1,'#08172244');ctx.fillStyle=roof;ctx.fillRect(-9,2,18,10);round(-10,15,20,5,2,'#587e8d');rect(-9,15,5,4,'#a4c0bf55');
 ctx.strokeStyle='#13283188';ctx.lineWidth=.7;for(const xx of [-14,14]){ctx.beginPath();ctx.moveTo(xx,-17);ctx.lineTo(xx,22);ctx.stroke();rect(xx-1,4,2,3,'#d2d7cc');}round(-12,-24,24,12,3,'#ffffff0e');rect(-10,-25,20,1,'#ffffff4f');round(-9,-30,18,3,1,'#182b30');for(let i=0;i<6;i++)rect(-7+i*2.7,-30,1,3,'#9baca9');rect(-13,-29,8,3,'#f4efd1');rect(5,-29,8,3,'#f4efd1');round(-19,-7,4,6,2,color);round(15,-7,4,6,2,color);
 rect(-13,27,7,3,'#d66962');rect(6,27,7,3,'#d66962');rect(-5,29,10,3,'#d9d8c6');rect(-4,29,8,.7,'#ffffff88');rect(9,32,4,2,'#26333c');
 if(suv){rect(-14,-22,28,2,'#d2d4c877');rect(-14,0,2,17,'#161f24');rect(12,0,2,17,'#161f24');round(-7,25,14,13,5,'#17242a');round(-4,28,8,7,3,color);rect(-12,-25,24,2,'#e1e4d855');}
 if(sport){round(-8,-22,16,7,2,'#182a3477');rect(-5,-28,2,16,'#d7d2b7bb');rect(3,-28,2,16,'#d7d2b7bb');round(-19,24,38,3,1,'#25333d');rect(-14,20,2,7,'#232b31');rect(12,20,2,7,'#232b31');}
 if(model==='hyper'){rect(-12,-20,4,7,'#20323b');rect(8,-20,4,7,'#20323b');rect(-12,24,24,3,'#d2cab566');}
 });ctx.save();ctx.translate(x,y);ctx.rotate(angle+Math.PI/2);ctx.drawImage(art,-45,-50,90,100);if(own&&night>.3){const beam=ctx.createLinearGradient(0,-28,0,-158);beam.addColorStop(0,'#fff2bf30');beam.addColorStop(1,'#fff2bf00');ctx.fillStyle=beam;ctx.beginPath();ctx.moveTo(-12,-29);ctx.lineTo(-56,-157);ctx.lineTo(56,-157);ctx.lineTo(12,-29);ctx.fill();}if(braking){rect(-13,27,7,3,'#ff6f64');rect(6,27,7,3,'#ff6f64');glow(0,30,28,'#ff483d3b');}ctx.restore();
}
function updatePortrait(){if(!snap)return;const key=(snap.state.gender||'male')+':'+(snap.state.wearing||'');if(portraitKey===key)return;portraitKey=key;const preview=$('avatarPortrait'),live=ctx;ctx=preview.getContext('2d');try{ctx.clearRect(0,0,96,96);const bg=ctx.createLinearGradient(0,0,96,96);bg.addColorStop(0,'#6c614c');bg.addColorStop(1,'#26343b');ctx.fillStyle=bg;ctx.fillRect(0,0,96,96);ctx.save();ctx.translate(48,165);ctx.scale(3.05,3.05);human({...snap.self,x:0,y:0,angle:Math.PI/2,driving:'',walking:0,pose:null,hideLabel:true},false);ctx.restore();}finally{ctx=live;}}
function human(p,own){
 if(p.driving){car(p.x,p.y,p.angle,p.color||items[p.driving]?.color||'#8c93b1',own,p.braking,p.driving);}
 else{
  // Three-quarter directional poses. Feet stay on the ground; the body never
  // rotates upside down when the player walks north or south.
  const side=Math.abs(Math.cos(p.angle))>.72,back=!side&&Math.sin(p.angle)<0,left=Math.cos(p.angle)<0,walking=p.walking>.05;
  const step=walking?Math.sin(performance.now()/105)*3:0,bob=walking?Math.abs(Math.sin(performance.now()/105))*.7:0;
  const female=p.appearance?.gender==='female',outfit=items[p.appearance?.outfit],coat=outfit?.color||(own?'#5aa49e':['#9679b5','#ba8b60','#6486af','#b7788c'][p.uid%4]),skirt=outfit?.style==='skirt'||female&&!outfit;
  const waving=p.gesture?.kind==='wave'&&p.gesture.remaining_ms>performance.now()-socialClock;
  ctx.save();ctx.translate(p.x,p.y);ctx.fillStyle='#0a142959';ctx.beginPath();ctx.ellipse(4,2,12,5,0,0,Math.PI*2);ctx.fill();
  if(own){ctx.strokeStyle='#9ac9bb66';ctx.lineWidth=1;ctx.beginPath();ctx.ellipse(0,1,13,5,0,0,Math.PI*2);ctx.stroke();}
  ctx.translate(0,-bob);
  // Shoes and alternating knees, with a narrower profile for side-on poses.
  const leg=side?3.8:5,shorts=outfit?.style==='shorts',seated=p.pose==='sit';for(const [x,phase]of [[-leg,step],[leg,-step]]){round(x-2.7,seated?-10:-17+phase*.55,5.4,seated?9:17-phase*.4,2,shorts?'#c6a181':(outfit?.bottom||'#28394a'));if(shorts)round(x-3,-17+phase*.55,6,9,2,outfit?.bottom||'#344858');round(x-3.2,-2+phase*.3,6.8,3.5,1.5,'#b8c3be');rect(x-2,-2+phase*.3,4,1,'#e3e9dd');}
  if(female)round(side?-7:-8,-47,side?13:16,29,7,'#3b302f');
  const width=side?13:(female?16:19);round(-width/2,-35,width,23,5,coat);const cloth=ctx.createLinearGradient(-width/2,-34,width/2,-12);cloth.addColorStop(0,'#ffffff2a');cloth.addColorStop(.45,'#ffffff00');cloth.addColorStop(1,'#0c192e55');ctx.fillStyle=cloth;ctx.beginPath();ctx.roundRect(-width/2,-35,width,23,5);ctx.fill();rect(-2,-37,4,5,'#c99f7b');ctx.strokeStyle='#132b3038';ctx.lineWidth=.7;ctx.beginPath();ctx.moveTo(-width/2+4,-25);ctx.lineTo(-width/2+5,-15);ctx.stroke();rect(-width/2+2,-33,2,14,'#ffffff1a');rect(width/2-3,-32,2,17,'#0000001d');
  if(skirt){ctx.fillStyle=coat;ctx.beginPath();ctx.moveTo(-width/2+1,-14);ctx.lineTo(width/2-1,-14);ctx.lineTo(width/2+3,-6);ctx.lineTo(-width/2-3,-6);ctx.fill();rect(-width/2+2,-10,1,3,'#ffffff22');}
  else rect(-width/2,-12,width,3,'#233744');
  // Guarded fists and an actual articulated forearm extension, facing the target.
  const predicted=own&&attackVisual&&attackVisual.weapon==='fists'&&performance.now()-attackVisual.at<330?attackVisual:null,remote=!own&&p.combat_event?.weapon==='fists'&&p.combat_event.remaining_ms-(performance.now()-socialClock)>370?p.combat_event:null;
  const age=predicted?performance.now()-predicted.at:remote?700-(remote.remaining_ms-(performance.now()-socialClock)):999,punch=Math.sin(Math.min(1,Math.max(0,age/330))*Math.PI),guarded=p.combat_mode==='fists',punchArm=(predicted?.seq||remote?.seq||1)%2===0?-1:1;
  for(const [dir,phase]of [[-1,-step],[1,step]]){const armX=dir*(width/2+1);if((predicted||remote)&&dir===punchArm){const a=predicted?.angle??p.angle,reach=9+22*punch,handX=armX+Math.cos(a)*reach,handY=-27+Math.sin(a)*reach*.65;ctx.lineCap='round';ctx.strokeStyle=coat;ctx.lineWidth=5;ctx.beginPath();ctx.moveTo(armX,-31);ctx.lineTo((armX+handX)/2,-25);ctx.stroke();ctx.strokeStyle='#cda580';ctx.lineWidth=4;ctx.beginPath();ctx.moveTo((armX+handX)/2,-25);ctx.lineTo(handX,handY);ctx.stroke();round(handX-3,handY-3,6,6,2,'#dfb68e');rect(handX-2,handY-2,4,1,'#f2d6ae');}
   else if(guarded){round(armX-2,-32,4.5,9,2,coat);round(armX-2+dir*2,-31,5,5,2,'#d8ae86');}
   else if(waving&&dir===1){ctx.save();ctx.translate(armX,-31);ctx.rotate(-.8+Math.sin(performance.now()/110)*.2);round(0,-13,4.5,17,2,'#c6a181');ctx.restore();}
   else{round(armX-2,-32+phase*.6,4.2,12,2,coat);round(armX-1.8,-22+phase*.6,3.7,6,1.8,'#c6a181');}}
  // Heads face front, back or sideways while always remaining above the torso.
  round(-6.5,-47,13,13,5,back?'#514034':'#d2af8d');if(!back){const face=ctx.createLinearGradient(-6,-45,6,-35);face.addColorStop(0,'#f3d5b33b');face.addColorStop(1,'#8b63413b');ctx.fillStyle=face;ctx.beginPath();ctx.roundRect(-6.5,-47,13,13,5);ctx.fill();}round(-7,-49,14,7,4,'#3a302c');round(-5.5,-48.5,8.5,2.5,2,'#725948');
  if(back){round(-6.5,-46,13,7,3,'#3a302c');rect(-2,-36,4,2,'#c1a184');}
  else if(side){const dir=left?-1:1;rect(dir>0?5:-7,-42,3,4,'#d2af8d');rect(dir>0?3:-5,-43,1.6,1.6,'#483c33');rect(dir>0?3:-5,-38,2,1,'#9a7862');}
  else{rect(-3.8,-42,1.8,1.7,'#483c33');rect(2,-42,1.8,1.7,'#483c33');rect(-2,-38,4,1,'#a67b65');}
  ctx.restore();
 }
 if(p.hideLabel)return;
 const lift=p.driving?43:59;ctx.font='600 10px system-ui';const width=ctx.measureText(p.name).width+12;round(p.x-width/2,p.y-lift-13,width,15,4,'#15212bcd');label(p.name,p.x,p.y-lift-2,own?'#ead5a8':'#e2e8df',10);rect(p.x-11,p.y-lift+4,22,3,'#263540');rect(p.x-11,p.y-lift+4,22*(p.health??100)/100,3,(p.health??100)<40?'#d68587':own?'#dbb56a':'#9caba4');if(!p.driving&&['pistol','rifle'].includes(p.combat_mode)){ctx.save();ctx.translate(p.x+7,p.y-19);ctx.rotate(p.angle);round(0,-2,p.combat_mode==='rifle'?17:9,4,1,'#28343a');rect(2,0,3,6,'#3d4645');ctx.restore();}
}
function wrapSpeech(text,maxWidth){const words=text.split(/\s+/),lines=[];let line='';for(const word of words){if(ctx.measureText(word).width>maxWidth){if(line){lines.push(line);line='';}let part='';for(const c of word){if(ctx.measureText(part+c).width>maxWidth){lines.push(part);part=c;}else part+=c;}line=part;continue;}const next=line?line+' '+word:word;if(ctx.measureText(next).width>maxWidth){lines.push(line);line=word;}else line=next;}if(line)lines.push(line);return lines.slice(0,8);}
function drawSpeech(){for(const p of [...visiblePeers(),{...snap.self,...local}]){const speech=p.speech;if(!speech||speech.remaining_ms<=performance.now()-socialClock)continue;const point=worldToScreen(p.x,p.y),width=Math.min(220,screen.w-34);ctx.font='600 12px system-ui';const lines=wrapSpeech((speech.to?speech.to+': ':'')+speech.text,width-24),h=lines.length*17+18;let x=Math.max(10,Math.min(screen.w-width-10,point.x-width/2)),y=Math.max(85,point.y-(snap.home?58:62)-h);round(x+2,y+4,width,h,12,'#0005');round(x,y,width,h,12,'#effaf6');ctx.fillStyle='#effaf6';ctx.beginPath();ctx.moveTo(point.x-5,y+h);ctx.lineTo(point.x+5,y+h);ctx.lineTo(point.x,y+h+8);ctx.fill();lines.forEach((line,i)=>label(line,x+width/2,y+19+i*17,'#243c48',12));}}
function nearPlayer(p){return Math.hypot(local.x-p.x,local.y-p.y)<(snap.home?5:180);}
function compose(uid=null){const peer=uid===null?null:snap.peers.find(p=>p.uid===uid);if(uid!==null&&(!peer||!nearPlayer(peer))){toast('Подойдите ближе к игроку');return;}const root=showSheet(peer?'Поговорить · '+peer.name:'Сказать рядом');const text=el('textarea','chat-input');text.maxLength=140;text.rows=3;text.placeholder=peer?'Сообщение для '+peer.name:'Что скажем?';text.setAttribute('aria-label','Сообщение над головой');root.append(el('p','note','Реплику увидят игроки рядом. Она появится над головой на 9 секунд. Это местный чат, не личное сообщение.'),text);const count=el('p','note','0 / 140');text.oninput=()=>{count.textContent=text.value.length+' / 140';};root.append(count,button('Отправить',async()=>{const phrase=text.value.trim();if(!phrase){toast('Введите сообщение');return;}const value=await send('say',{text:phrase,...(peer?{target:peer.uid}:{})});if(value){text.blur();closeSheet();}},'primary'));}
function playerMenu(uid){const p=snap.peers.find(p=>p.uid===uid);if(!p)return;if(!nearPlayer(p)&&(snap.self.combat_mode||'free')==='free'){toast('Подойдите ближе к '+p.name);return;}const root=showSheet(p.name);root.append(el('p','note','Игрок рядом · выберите действие'),button('💬 Поговорить',()=>compose(uid),'primary'),button('👋 Помахать',async()=>{if(await send('wave',{target:uid}))closeSheet();}));if((snap.self.combat_mode||'free')!=='free')root.append(button('◎ Выбрать целью',()=>{combatTarget=uid;closeSheet();toast('Цель: '+p.name);}));}
function nearbyMenu(){const list=snap.peers.filter(nearPlayer),root=showSheet('Рядом с вами');root.append(button('💬 Сказать рядом',()=>compose(),'primary'),button('⌂ Открытые квартиры друзей',friends));if(!list.length)root.append(el('p','note','Пока рядом никого нет. Можно нажать на игрока прямо в городе, когда он подойдёт.'));for(const p of list)root.append(button(p.name,()=>playerMenu(p.uid)));}
$('chatButton').onclick=nearbyMenu;
function smoke(now){
 if(snap.self.driving&&now-lastSmoke>(motion>2?100:260)){lastSmoke=now;exhaust.push({x:local.x-Math.cos(local.angle)*30,y:local.y-Math.sin(local.angle)*30,t:now,angle:local.angle});}
 exhaust=exhaust.filter(p=>now-p.t<1050);for(const p of exhaust){const age=(now-p.t)/1050,r=2+age*10;ctx.fillStyle=`rgba(186,197,206,${(1-age)*.22})`;ctx.beginPath();ctx.arc(p.x-Math.cos(p.angle)*age*17,p.y-Math.sin(p.angle)*age*17,r,0,Math.PI*2);ctx.fill();}
}
function peerPosition(view,now){const t=Math.max(0,Math.min(1,(now-view.at)/view.duration)),a=view.from,b=view.to;return{...b,x:a.x+(b.x-a.x)*t,y:a.y+(b.y-a.y)*t,angle:a.angle+Math.atan2(Math.sin(b.angle-a.angle),Math.cos(b.angle-a.angle))*t,walking:t<1?view.walking:0};}
function visiblePeers(){const now=performance.now();return Array.from(peerViews.values(),v=>peerPosition(v,now));}
function marker(point,text,color='#74ebd0'){const pulse=1+Math.sin(performance.now()/230)*.12;ctx.strokeStyle=color;ctx.lineWidth=2;ctx.beginPath();ctx.arc(point[0],point[1],20*pulse,0,Math.PI*2);ctx.stroke();glow(point[0],point[1],45,color+'30');label(text,point[0],point[1]-31,color,11);}
function drawCityStatic(bounds){
 rect(bounds.x,bounds.y,bounds.w,bounds.h,night>.3?'#343c40':'#94948a');
 ctx.strokeStyle=night>.3?'#263138':'#566266';ctx.lineWidth=36;ctx.beginPath();ctx.moveTo(0,48);for(let x=0;x<=catalog.map.w;x+=60)ctx.lineTo(x,44+Math.sin(x/220)*13);ctx.stroke();ctx.lineWidth=1;
 for(let i=0;i<180;i++){const px=bounds.x+(i*173%512),py=bounds.y+(i*277%512);rect(px,py,1,1,'#c1bca217');}
 for(let x=Math.floor(bounds.x/26)*26;x<bounds.x+bounds.w;x+=26)for(let y=Math.floor(bounds.y/26)*26;y<bounds.y+bounds.h;y+=26){rect(x,y,25,25,'#ffffff03');rect(x,y,1,25,'#171e2a33');}
 for(let y=465;y<catalog.map.h;y+=520){const n=Math.round((y-465)/520),half=n%3===0?65:n%3===1?48:58;rect(0,y-half,catalog.map.w,half*2,night>.3?(n%3===2?'#343c40':'#202a31'):(n%3===2?'#727270':'#4c5559'));if(n%3===2)for(let xx=Math.floor(bounds.x/20)*20;xx<bounds.x+bounds.w;xx+=20)for(let yy=y-half;yy<y+half;yy+=12)rect(xx+((yy%24)?8:0),yy,17,10,'#a5a59416');rect(0,y-68,catalog.map.w,3,'#82818c');rect(0,y+65,catalog.map.w,3,'#82818c');for(let x=Math.floor(bounds.x/60)*60+15;x<bounds.x+bounds.w;x+=60){rect(x,y-2,29,3,'#c4bfa26b');}for(const x of [610,1190])for(let i=0;i<7;i++)rect(x-56+i*17,y-63,10,29,'#adacc078');}
 for(let x=610;x<catalog.map.w;x+=580){const avenue=Math.round((x-610)/580)%3===0,half=avenue?55:43;rect(x-half,0,half*2,catalog.map.h,night>.3?'#202a31':avenue?'#414f54':'#5b6264');if(avenue){rect(x+34,0,11,catalog.map.h,'#3d6e6766');for(let yy=Math.floor(bounds.y/110)*110;yy<bounds.y+bounds.h;yy+=110){rect(x+38,yy,2,17,'#a5d0ad66');}}rect(x-59,0,4,catalog.map.h,'#92909c');rect(x+55,0,4,catalog.map.h,'#92909c');for(let y=Math.floor(bounds.y/60)*60+10;y<bounds.y+bounds.h;y+=60)if(Math.abs(y-465)>80&&Math.abs(y-985)>80)rect(x-1,y,3,29,'#c4bfa26b');}
 for(const x of [610,1190])for(const y of [465,985]){for(const sign of [-1,1]){rect(x+sign*63,y+68,5,20,'#15202f');round(x+sign*63-3,y+64,11,20,2,'#233247');rect(x+sign*63,y+67,4,4,'#f2b85b');rect(x+sign*63,y+76,4,4,'#6ac59a');}for(let i=0;i<5;i++)rect(x-49+i*21,y+76,12,29,'#c3ccd06b');}
 for(let x=160;x<1700;x+=180){rect(x,550,40,8,'#9b8065');rect(x+4,558,4,7,'#242a37');rect(x+32,558,4,7,'#242a37');round(x+58,548,13,17,2,'#435a63');}
 for(const [i,b]of catalog.map.buildings.entries())if(b.x+b.w+120>bounds.x&&b.x-120<bounds.x+bounds.w&&b.y+b.h+140>bounds.y&&b.y-120<bounds.y+bounds.h)building(b,i);
 for(let xx=Math.floor(bounds.x/580)*580+320;xx<bounds.x+bounds.w+320;xx+=580)for(let yy=Math.floor(bounds.y/520)*520+380;yy<bounds.y+bounds.h+40;yy+=520){tree(xx,yy,.85);lamp(xx+30,yy);}
 for(let x=150;x<1700;x+=170){tree(x,35,.8);if(x<600||x>1200)tree(x,1360,1);}
 for(const x of [72,570,1150,1720])for(const y of [390,905,1070]){tree(x,y,.85);lamp(x+29,y+10);}
 for(const r of catalog.map.parking||[]){rect(r.x,r.y,r.w,r.h,'#3d4850');rect(r.x+1,r.y,2,r.h,'#d8d4b997');rect(r.x+1,r.y+r.h-2,r.w-1,2,'#d8d4b997');label('P',r.x+r.w/2,r.y+26,'#d7e0ceaa',17);}
 label('ЛИПОВАЯ УЛИЦА',900,485,'#9da5b740',16);
 }
function drawCity(){
 const cycle=(Date.now()/1000%1200)/1200,daylight=(Math.sin(cycle*Math.PI*2)+1)/2;night=daylight<.4?1:daylight>.65?0:(.65-daylight)/.25;const phase=night>.3?1:0;
 if(phase!==phaseKey){cityTiles.clear();phaseKey=phase;}
 $('timeOfDay').textContent=phase?'☾ Ночь':'☀ День';
 const tile=512,left=Math.max(0,Math.floor((camera.x-screen.w/2/camera.z)/tile)),right=Math.min(Math.ceil(catalog.map.w/tile)-1,Math.floor((camera.x+screen.w/2/camera.z)/tile)),top=Math.max(0,Math.floor((camera.y-screen.h/2/camera.z)/tile)),bottom=Math.min(Math.ceil(catalog.map.h/tile)-1,Math.floor((camera.y+screen.h/2/camera.z)/tile));
 for(let ty=top;ty<=bottom;ty++)for(let tx=left;tx<=right;tx++){const key=tx+':'+ty;let cached=cityTiles.get(key);if(!cached){cached=document.createElement('canvas');cached.width=tile;cached.height=tile;const live=ctx;ctx=cached.getContext('2d');ctx.translate(-tx*tile,-ty*tile);try{drawCityStatic({x:tx*tile,y:ty*tile,w:tile,h:tile});}finally{ctx=live;}cityTiles.set(key,cached);}else{cityTiles.delete(key);cityTiles.set(key,cached);}ctx.drawImage(cached,tx*tile,ty*tile);}
 while(cityTiles.size>20)cityTiles.delete(cityTiles.keys().next().value);
 for(const v of [...(catalog.map.scenery_cars||[]),...(snap.vehicles||[])]){car(v.x,v.y,v.angle,v.color||items[v.item]?.color||'#999',false,false,v.model||v.item);if((v.owner===0?snap.scenery_condition?.[v.item]??100:v.condition??100)<40)glow(v.x,v.y,23,'#7b8b8d44');if(v.owner===snap.self.uid)label('МОЯ МАШИНА',v.x,v.y-42,'#a0f3dc',10);}
 for(const b of catalog.map.landmarks||[])if(b.kind==='fair'&&Math.hypot(b.x-camera.x,b.y-camera.y)<900)ferris(b.x+b.w/2,b.y+b.h/2);
 smoke(performance.now());
 marker([900,390],'АВТОСАЛОН','#7edfe6');marker([320,925],'МЕБЕЛЬ','#eaa3c6');
 for(const b of catalog.map.landmarks||[])if(b.kind==='bank'&&Math.hypot(b.x-camera.x,b.y-camera.y)<900)marker([b.x+b.w/2,b.y+b.h+45],'БАНК · ЗАКРЫТО','#d8c3a0');
 marker(catalog.map.depot,'ПОЧТА · РАБОТА','#f1c784');
 for(const home of Object.keys(snap.state.homes))marker(items[home].door,'⌂ '+items[home].name);
 const job=snap.state.job;if(job)marker(job.target,'ДОСТАВКА','#e78ac7');if(goal)marker(goal.point,goal.label);
 const people=[...visiblePeers(),{...snap.self,...local,walking:motion,braking:pedals.brake}].sort((a,b)=>a.y-b.y);for(const p of people)human(p,p.uid===snap.self.uid);drawCombat(people);
 if(combatTarget){const target=snap.peers.find(p=>p.uid===combatTarget);if(target){ctx.strokeStyle='#eb9a8e';ctx.lineWidth=2;ctx.beginPath();ctx.ellipse(target.x,target.y,20,10,0,0,Math.PI*2);ctx.stroke();}}
 if(goal){ctx.setLineDash([7,12]);ctx.strokeStyle='#70dfc86b';ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(local.x,local.y);ctx.lineTo(...goal.point);ctx.stroke();ctx.setLineDash([]);}
}
function drawShopInterior(){
 const w=screen.w,h=screen.h;rect(0,0,w,h,'#172b37');const g=ctx.createLinearGradient(0,h*.2,0,h);g.addColorStop(0,'#34515c');g.addColorStop(1,'#172530');ctx.fillStyle=g;ctx.fillRect(0,h*.2,w,h*.8);
 for(let y=h*.3;y<h;y+=42){ctx.strokeStyle='#b7d8d117';ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(w,y);ctx.stroke();}for(let x=0;x<w;x+=70){ctx.strokeStyle='#d6f4f013';ctx.beginPath();ctx.moveTo(w*.28+(x-w*.28)*.3,h*.2);ctx.lineTo(x,h);ctx.stroke();}
 const cx=w*.23,cy=h*.64;glow(cx,cy,140,'#8af5d32a');label(({car:'SCM MOTORS',clothes:'SCM STYLE',furniture:'HOME',weapon:'SCM ARMS',home:'SCM НЕДВИЖИМОСТЬ'})[snap.state.interior]||'SCM',cx,h*.24,'#bcf1df',20);
 if(snap.state.interior==='car'){ctx.save();ctx.translate(cx,cy);ctx.scale(2,2);car(0,0,-Math.PI/4,'#b55252',false,false,'sport');ctx.restore();}else{round(cx-90,cy-70,180,80,12,'#4a6973');label(snap.state.interior==='clothes'?'Коллекции и одежда':snap.state.interior==='weapon'?'Оружие и патроны':'Выставочный зал',cx,cy-20,'#d8e9e5',14);}label('В магазине · выход через «В город»',cx,h*.85,'#a6cbc4',11);
}
function furniture(p,item){const [w,h]=dims(item,p.rotation);ctx.save();ctx.translate(p.x+w/2,p.y+h/2);ctx.rotate(p.rotation*Math.PI/2);ctx.scale(item.w,item.h);ctx.translate(-.5,-.5);rect(.06,.07,.98,1,'#0004');round(.02,.02,.96,.96,.12,item.color);
 if(item.id==='sofa'){round(.1,.22,.8,.65,.1,'#d87998');rect(.13,.5,.74,.025,'#93445f');rect(.48,.23,.025,.65,'#93445f');round(.14,.25,.19,.34,.05,'#f0adbb');round(.67,.25,.19,.34,.05,'#a54c72');rect(.02,.05,.96,.19,'#974363');}
 else if(item.id==='chair'){round(.15,.12,.7,.75,.17,'#ab775b');round(.23,.25,.54,.5,.12,'#f0bd86');rect(.07,.15,.17,.7,'#795646');rect(.76,.15,.17,.7,'#795646');rect(.2,.08,.6,.17,'#a97458');}
 else if(item.id==='bed'){round(.08,.1,.84,.8,.07,'#aaa5cf');rect(.08,.1,.84,.18,'#d9d5e8');round(.13,.13,.32,.13,.03,'#f4f0f6');round(.55,.13,.32,.13,.03,'#f4f0f6');rect(.08,.36,.84,.55,'#747cb2');rect(.08,.36,.84,.025,'#bfc1df');}
 else if(item.id==='tv'){rect(.05,.06,.9,.64,'#151d30');rect(.1,.1,.8,.52,'#6356a0');rect(.13,.14,.38,.43,'#9875bc');rect(.54,.29,.3,.28,'#61bdb3');rect(.45,.73,.1,.15,'#181b2d');}
 else if(item.id==='plant'){round(.25,.45,.5,.5,.12,'#ae805d');for(const [x,y]of [[.5,.2],[.25,.35],[.65,.37]])round(x-.15,y-.1,.35,.4,.2,'#63b38a');}
 else if(item.id==='lamp'){glow(.5,.5,1,'#ffe29433');round(.12,.12,.76,.76,.4,'#f5d99d');}
 else if(item.id==='table'||item.id==='shelf'){rect(.09,.08,.82,.025,'#ffffff40');rect(.1,.75,.8,.03,'#0003');}
 else if(item.id==='books'){rect(.1,.1,.22,.8,'#e98aa1');rect(.38,.1,.22,.8,'#7bc1b1');rect(.66,.1,.22,.8,'#e1bd74');}
 else if(item.id==='vase'){round(.2,.2,.6,.65,.25,'#d7d5f0');round(.35,.1,.3,.25,.05,'#a6a3cb');}
 else if(item.id==='rug'){ctx.strokeStyle='#d9a8bc';ctx.lineWidth=.035;ctx.strokeRect(.1,.1,.8,.8);ctx.strokeStyle='#d4a3be66';ctx.strokeRect(.2,.2,.6,.6);for(let x=.12;x<.9;x+=.15){rect(x,.02,.04,.06,'#cba6b5');rect(x,.92,.04,.06,'#cba6b5');}}
 ctx.restore();
}
function drawHome(){const home=items[snap.home.item],wall=catalog.walls[snap.home.wall],floor=catalog.floors[snap.home.floor];rect(-.25,-.25,home.w+.5,home.h+.5,'#090e19');rect(-.18,-.18,home.w+.36,home.h+.36,wall);rect(0,0,home.w,home.h,floor);
 for(let y=0;y<home.h;y+=.5){rect(0,y,home.w,.018,'#0002');for(let x=(y%1?1:0);x<home.w;x+=2)rect(x,y,.015,.5,'#0002');}
 for(let x=2;x<home.w-1;x+=4){rect(x,-.2,2,.2,'#94d4e4');glow(x+1,.2,2,'#90c0f022');}
 rect(Math.floor(home.w/2),home.h-.06,1,.16,'#f0ca8e');label('ВХОД',Math.floor(home.w/2)+.5,home.h+.45,'#cdb8a4',.22);
 const layout=editing?draft:snap.home.layout;
 for(const p of [...layout].sort((a,b)=>{const ai=furnitureItem(a.id),bi=furnitureItem(b.id);return (ai.rug?-1:ai.small?1:0)-(bi.rug?-1:bi.small?1:0)||a.y-b.y;})){const item=furnitureItem(p.id);if(item)furniture(p,item);}
 if(editing){ctx.strokeStyle='#ffffff18';ctx.lineWidth=.015;for(let x=0;x<=home.w;x++){ctx.beginPath();ctx.moveTo(x,0);ctx.lineTo(x,home.h);ctx.stroke();}for(let y=0;y<=home.h;y++){ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(home.w,y);ctx.stroke();}
 for(const p of draft){const [w,h]=dims(furnitureItem(p.id),p.rotation),valid=placementValid(p);if(!valid||p.id===selected){rect(p.x,p.y,w,h,valid?'#6bffb435':'#ff507f55');ctx.strokeStyle=valid?'#85ffbf':'#ff658d';ctx.lineWidth=.06;ctx.strokeRect(p.x+.02,p.y+.02,w-.04,h-.04);}}
 }else for(const p of [...visiblePeers(),{...snap.self,...local,walking:motion}]){ctx.save();ctx.translate(p.x,p.y);ctx.scale(.035,.035);human({...p,x:0,y:0},p.uid===snap.self.uid);ctx.restore();}
}
function carHit(x,y,v,radius){const dx=x-v.x,dy=y-v.y,c=Math.cos(v.angle),si=Math.sin(v.angle);return Math.abs(dx*c+dy*si)<30+radius&&Math.abs(-dx*si+dy*c)<17+radius;}
function reportImpact(x,y){if(Math.abs(driveSpeed)>15&&!impactPoint)impactPoint=[x,y];}
function isParked(x,y){return(catalog.map.parking||[]).some(r=>x>=r.x+5&&x<=r.x+r.w-5&&y>=r.y+5&&y<=r.y+r.h-5);}
function free(x,y){if(!snap.home){if(x<20||y<20||x>catalog.map.w-20||y>catalog.map.h-20)return false;if(catalog.map.buildings.some(b=>b.kind!=='park'&&x>b.x-14&&x<b.x+b.w+14&&y>b.y-14&&y<b.y+b.h+14))return false;const radius=snap.self.driving?19:7;return ![...(catalog.map.scenery_cars||[]),...(snap.vehicles||[]),...snap.peers.filter(p=>p.driving).map(p=>({...p,owner:p.uid,item:p.driving}))].some(v=>!(v.owner===snap.self.uid&&v.item===snap.self.driving)&&carHit(x,y,v,radius));}
 const home=items[snap.home.item];if(x<.25||y<.25||x>home.w-.25||y>home.h-.25)return false;for(const p of snap.home.layout){const item=furnitureItem(p.id);if(item.rug||item.small)continue;const [w,h]=dims(item,p.rotation);if(x>p.x-.16&&x<p.x+w+.16&&y>p.y-.16&&y<p.y+h+.16)return false;}return true;}
function drawMini(){if(performance.now()-lastMiniAt<100)return;lastMiniAt=performance.now();const sx=280/catalog.map.w,sy=220/catalog.map.h;if(!minimapBase){minimapBase=document.createElement('canvas');minimapBase.width=280;minimapBase.height=220;const m=minimapBase.getContext('2d');m.fillStyle='#343e40';m.fillRect(0,0,280,220);m.fillStyle='#74796f';for(let x=610;x<catalog.map.w;x+=580)m.fillRect((x-52)*sx,0,104*sx,220);for(let y=465;y<catalog.map.h;y+=520)m.fillRect(0,(y-60)*sy,280,120*sy);for(const b of catalog.map.buildings){m.fillStyle=b.kind==='park'?'#5c7f55':b.kind==='waterfront'?'#4f7887':'#99978a';m.fillRect(b.x*sx,b.y*sy,b.w*sx,b.h*sy);}m.fillStyle='#e3bd69';for(const p of catalog.map.parking||[])m.fillRect(p.x*sx,p.y*sy,2.5,2.5);}
 mini.clearRect(0,0,280,220);mini.drawImage(minimapBase,0,0);if(goal){mini.strokeStyle='#f0c66d';mini.lineWidth=2;mini.setLineDash([4,4]);mini.beginPath();mini.moveTo(local.x*sx,local.y*sy);mini.lineTo(goal.point[0]*sx,goal.point[1]*sy);mini.stroke();mini.setLineDash([]);mini.fillStyle='#f4ce81';mini.beginPath();mini.arc(goal.point[0]*sx,goal.point[1]*sy,5,0,Math.PI*2);mini.fill();}mini.save();mini.translate(local.x*sx,local.y*sy);mini.rotate(local.angle);mini.fillStyle='#ffdc82';mini.strokeStyle='#323e3b';mini.lineWidth=1.5;mini.beginPath();mini.moveTo(8,0);mini.lineTo(-5,-5);mini.lineTo(-2,0);mini.lineTo(-5,5);mini.closePath();mini.fill();mini.stroke();mini.restore();mini.font='700 12px system-ui';mini.textAlign='right';mini.fillStyle='#eee3cb';mini.fillText('N',272,16);}
function render(now){requestAnimationFrame(render);const dt=Math.min(.04,(now-(last||now))/1000);last=now;ctx.setTransform(canvas.width/screen.w,0,0,canvas.height/screen.h,0,0);rect(0,0,screen.w,screen.h,'#141a2a');if(!ready||!snap)return;engineSound(snap.self.driving&&!sheetOpen&&!document.hidden&&!snap.boxing,Math.abs(driveSpeed));if(snap.boxing){renderBoxing(now);return;}if(snap.state.interior){drawShopInterior();return;}
 if(goal&&distance(local,goal.point)<70)clearRoute(true);
 motion=0;
 if(!creating&&!editing&&!sheetOpen&&!menuOpen&&moveTrail.length<500&&!busy&&!acting&&$('confirm').style.display!=='flex'&&!document.hidden&&performance.now()-syncAt<12000){
  let x=input.x+((keys.d||keys.arrowright)?1:0)-((keys.a||keys.arrowleft)?1:0),y=input.y+((keys.s||keys.arrowdown)?1:0)-((keys.w||keys.arrowup)?1:0);
  if(snap.self.driving){
   const max=(localFuel<=0?(catalog.fuel?.empty_speed||24)*.94:items[snap.self.driving].speed*.94*(.2+.8*(snap.self.condition??100)/100)),throttle=pedals.gas||y<-.12?1:pedals.reverse||y>.12?-.45:0,brake=pedals.brake||keys[' '];
   const desired=brake?0:throttle*max,rate=brake?max*4:throttle?max*1.4:max*.65;
   driveSpeed+=Math.sign(desired-driveSpeed)*Math.min(Math.abs(desired-driveSpeed),rate*dt);
   const steering=Math.max(-1,Math.min(1,x+steeringInput));$('wheelIcon').style.transform='rotate('+(steering*45)+'deg)';if(Math.abs(driveSpeed)>2)local.angle+=steering*2.3*dt*Math.min(1,Math.abs(driveSpeed)/65)*Math.sign(driveSpeed);
   const nx=local.x+Math.cos(local.angle)*driveSpeed*dt,ny=local.y+Math.sin(local.angle)*driveSpeed*dt;
   let clear=true;const ox=local.x,oy=local.y,steps=Math.max(1,Math.ceil(Math.hypot(nx-ox,ny-oy)/4));for(let i=1;i<=steps;i++){const px=ox+(nx-ox)*i/steps,py=oy+(ny-oy)*i/steps;if(!free(px,py)){clear=false;reportImpact(px,py);break;}local.x=px;local.y=py;recordStep(px,py);}if(clear)motion=Math.abs(driveSpeed);else driveSpeed=0;
  }else{
   const n=Math.hypot(x,y);if(n>.1){const strength=Math.min(1,(n-.1)/.65),speed=snap.home?3.3:170;x/=n;y/=n;
    const nx=local.x+x*speed*strength*dt,ny=local.y+y*speed*strength*dt,ox=local.x,oy=local.y;
    if(free(nx,local.y)){local.x=nx;recordStep(local.x,local.y);}if(free(local.x,ny)){local.y=ny;recordStep(local.x,local.y);}
    motion=Math.hypot(local.x-ox,local.y-oy)/Math.max(dt,.001);const target=Math.atan2(y,x);local.angle+=Math.atan2(Math.sin(target-local.angle),Math.cos(target-local.angle))*Math.min(1,dt*18);
   }
  }
  if(motion>.1){resting='';$('interactionState').textContent='';}
 }else driveSpeed=0;
 if(snap.self.driving&&motion>0){activeDriving+=dt;localFuel=Math.max(0,localFuel-dt*(catalog.fuel?.per_second||1/12));}
 if(snap.self.driving){const service=(catalog.map.landmarks||[]).some(b=>['fuel','repair'].includes(b.kind)&&distance(local,[b.x+b.w/2,b.y+b.h+45])<180);$('interact').hidden=!service;paintActionIcon('service');$('interact').querySelector('small').textContent='Сервис';}else $('interact').hidden=false;
 $('speed').textContent=Math.round(Math.abs(driveSpeed)*.22)+' км/ч';$('dashSpeed').textContent=String(Math.round(Math.abs(driveSpeed)*.22));$('dashFuel').textContent=localFuel.toLocaleString('ru-RU',{maximumFractionDigits:1})+' л';$('fuelMeter').value=localFuel;$('dashCondition').textContent=(snap.self.condition??100)+'%';$('conditionMeter').value=snap.self.condition??100;
 if(snap.home){const room=items[snap.home.item];camera={x:room.w/2,y:room.h/2,z:Math.min((screen.w-70)/(room.w+1),Math.max(110,screen.h-125)/(room.h+1))};}
 else {const z=Math.max(.62,Math.min(1.15,screen.h/510));const follow=1-Math.exp(-dt*9);camera.x+=(local.x-camera.x)*follow;camera.y+=(local.y-camera.y)*follow;camera.z=z;const hx=screen.w/(2*z),hy=screen.h/(2*z);camera.x=Math.max(hx,Math.min(catalog.map.w-hx,camera.x));camera.y=Math.max(hy,Math.min(catalog.map.h-hy,camera.y));}
 ctx.save();ctx.translate(screen.w/2,screen.h/2);ctx.scale(camera.z,camera.z);ctx.translate(-camera.x,-camera.y);if(snap.home)drawHome();else drawCity();ctx.restore();drawSpeech();if(!snap.home)drawMini();
 if(!editing){let hint=snap.home?'✋ — взаимодействие с мебелью · ⌂ — обустройство':'Исследуйте район · ▣ — работа · 🛒 — покупки';if(!snap.home&&snap.state.job)hint='Доставьте посылку к розовому маркеру';if(snap.self.driving)hint=isParked(local.x,local.y)?'P · Разрешена парковка':'Вне парковки: оставление — штраф 1 000 Е';if(!snap.home&&distance(local,[900,390])<125)hint='✋ — войти в автосалон';if(!snap.home&&distance(local,[320,925])<125)hint='✋ — магазин мебели';if(!snap.home&&distance(local,catalog.map.depot)<100)hint='✋ — получить посылку на почте';if(!snap.self.driving&&goal)hint=goal.label+' · '+Math.round(distance(local,goal.point))+' м';$('hint').textContent=hint;if(!resting){const bench=!snap.home&&!snap.self.driving&&(catalog.map.benches||[]).some(b=>distance(local,[b.x,b.y])<65);$('interactionState').textContent=snap.self.pose==='sit'?'На лавочке · начните движение, чтобы встать':bench?'Сесть на лавочку · Действие':hint.includes('✋ —')?hint.replace('✋ — ',''):'';}}
}
let tapStart=null;
function vehicleMenu(v){if(Math.hypot(v.x-local.x,v.y-local.y)>90){toast('Подойдите ближе к машине');return;}if(v.owner!==snap.self.uid){toast('Это машина другого игрока');return;}const root=showSheet(items[v.item].name);root.append(el('p','note','Ваш автомобиль · припаркован рядом'),button('Сесть за руль',async()=>{if(await send('drive',{item:v.item,nearby:true},true))closeSheet();},'primary'));}
canvas.onpointerdown=e=>{if(menuOpen){closeMenu();return;}if(sheetOpen)return;if(!editing){tapStart={x:e.clientX,y:e.clientY,id:e.pointerId};return;}const pt=clientPoint(e.clientX,e.clientY),pos=screenToWorld(pt.x,pt.y);const hit=[...draft].reverse().find(p=>{const [w,h]=dims(furnitureItem(p.id),p.rotation);return pos.x>=p.x&&pos.y>=p.y&&pos.x<p.x+w&&pos.y<p.y+h;});if(hit){selected=hit.id;drag={id:hit.id,dx:pos.x-hit.x,dy:pos.y-hit.y};canvas.setPointerCapture(e.pointerId);}else selected=null;};
canvas.onpointermove=e=>{if(!drag||!editing)return;const pt=clientPoint(e.clientX,e.clientY),pos=screenToWorld(pt.x,pt.y),p=draft.find(p=>p.id===drag.id);if(p){p.x=Math.round(pos.x-drag.dx);p.y=Math.round(pos.y-drag.dy);}};canvas.onpointerup=e=>{drag=null;if(!editing&&tapStart&&tapStart.id===e.pointerId&&Math.hypot(e.clientX-tapStart.x,e.clientY-tapStart.y)<15){const pt=clientPoint(e.clientX,e.clientY),hit=snap.peers.map(p=>({p,s:worldToScreen(p.x,p.y)})).find(({s})=>Math.abs(s.x-pt.x)<32&&pt.y>s.y-72&&pt.y<s.y+15);if(hit)playerMenu(hit.p.uid);else if(!snap.home){const v=(snap.vehicles||[]).find(v=>{const s=worldToScreen(v.x,v.y);return Math.hypot(s.x-pt.x,s.y-pt.y)<35;});if(v)vehicleMenu(v);}}tapStart=null;};canvas.onpointercancel=()=>{drag=null;tapStart=null;};
async function connect(){try{denied=false;unackedMove=null;moveTrail=[];$('spinner').hidden=false;$('retry').hidden=true;$('loadingMessage').textContent='Подключаемся к городу…';catalog=await api('catalog');items=Object.fromEntries(catalog.items.map(i=>[i.id,i]));accept(await api('state'),true);ready=true;cityTiles.clear();minimapBase=null;portraitKey='';updatePortrait();camera.x=local.x;camera.y=local.y;$('overlay').style.display='none';try{if(tg?.isVersionAtLeast?.('8.0'))tg.requestFullscreen();}catch{}if(snap.state.interior)shop(snap.state.interior);else if(!snap.state.gender)characterCreator();else toast('Джойстик слева — движение · ✋ справа — действие');}catch(e){$('loadingMessage').textContent=e.message;$('spinner').hidden=true;$('retry').hidden=false;}}
function unlockAudio(){if(!soundOn)return;try{if(!soundCtx){const Audio=window.AudioContext||window.webkitAudioContext;if(Audio)soundCtx=new Audio();}if(soundCtx?.state==='suspended')soundCtx.resume().catch(()=>{});}catch{}}
document.addEventListener('pointerdown',unlockAudio,{passive:true});
function sound(kind){if(!soundOn||!soundCtx||soundCtx.state!=='running')return;try{const t=soundCtx.currentTime,g=soundCtx.createGain(),o=soundCtx.createOscillator();o.type=kind==='fists'?'sine':'triangle';o.frequency.setValueAtTime(kind==='fists'?125:kind==='pistol'?190:150,t);o.frequency.exponentialRampToValueAtTime(40,t+.11);g.gain.setValueAtTime(Math.max(.0001,.15*volumes.effects),t);g.gain.exponentialRampToValueAtTime(.001,t+.13);o.connect(g);g.connect(soundCtx.destination);o.start(t);o.stop(t+.14);if(kind!=='fists'){const buffer=soundCtx.createBuffer(1,Math.floor(soundCtx.sampleRate*.1),soundCtx.sampleRate),samples=buffer.getChannelData(0);for(let i=0;i<samples.length;i++)samples[i]=(Math.random()*2-1)*(1-i/samples.length);const src=soundCtx.createBufferSource(),ng=soundCtx.createGain();src.buffer=buffer;ng.gain.setValueAtTime(Math.max(.0001,.12*volumes.effects),t);ng.gain.exponentialRampToValueAtTime(.001,t+.09);src.connect(ng);ng.connect(soundCtx.destination);src.start(t);}}catch{}}
function engineSound(active,speed){if(!soundCtx||!soundOn)return;try{if(!engineOsc){engineOsc=soundCtx.createOscillator();engineGain=soundCtx.createGain();engineOsc.type='sawtooth';engineGain.gain.value=0;const filter=soundCtx.createBiquadFilter();filter.type='lowpass';filter.frequency.value=650;engineOsc.connect(filter);filter.connect(engineGain);engineGain.connect(soundCtx.destination);engineOsc.start();}engineOsc.frequency.setTargetAtTime(55+speed*.3,soundCtx.currentTime,.09);engineGain.gain.setTargetAtTime(active?.028*volumes.engine:0,soundCtx.currentTime,.07);}catch{}}
function updateCombat(){if(!snap)return;const mode=snap.self.combat_mode||'free';$('combatButton').setAttribute('data-mode',mode);$('combatButton').querySelector('small').textContent=mode==='free'?'Руки':mode==='fists'?'Кулаки':items[mode]?.name||'Оружие';$('vitals').textContent='♥ '+(snap.self.health??100)+(mode==='pistol'||mode==='rifle'?' · '+(snap.state.ammo?.[mode]??0)+' пат.':'');if(!snap.peers.some(p=>p.uid===combatTarget))combatTarget=null;for(const p of snap.peers){const e=p.combat_event;if(e&&heardEvents.get(p.uid)!==e.seq){heardEvents.set(p.uid,e.seq);sound(e.weapon);}}}
function combatMenu(){const root=showSheet('Руки и оружие');root.append(el('p','note','Свободные руки — обычные действия. Кулаки или оружие — атака. Нажмите игрока, выберите цель и удерживайте кнопку атаки.'));root.append(button('👤 Профиль и гардероб',()=>wardrobe()));for(const [id,title]of [['free','✋ Свободные руки · действие'],['fists','👊 Кулаки'],...(snap.state.weapons||[]).map(id=>[id,items[id].name+' · '+(snap.state.ammo?.[id]??0)+' пат.'])])root.append(button(title,async()=>{if(await send('combat_mode',{item:id})){combatTarget=null;closeSheet();}},(snap.self.combat_mode||'free')===id?'primary':''));root.append(button('⌖ Оружейный магазин',()=>{const b=catalog.map.landmarks.find(b=>b.kind==='weapons');if(b)target([b.x+b.w/2,b.y+b.h+45],b.name);}));}
$('combatButton').onclick=combatMenu;
async function combatAttack(){if(combatBusy||acting||!ready||sheetOpen||editing||snap.boxing||snap.self.driving||performance.now()<nextAttack)return;const mode=snap.self.combat_mode||'free';if(mode==='free')return;const reach=mode==='fists'?58:items[mode]?.range||0;let target=snap.peers.find(p=>p.uid===combatTarget);if(!target)target=snap.peers.filter(p=>!p.driving&&Math.hypot(p.x-local.x,p.y-local.y)<=reach).sort((a,b)=>Math.hypot(a.x-local.x,a.y-local.y)-Math.hypot(b.x-local.x,b.y-local.y))[0];if(!target){combatHeld=false;toast('Выберите игрока рядом');return;}if(mode!=='fists'&&!(snap.state.ammo?.[mode]>0)){combatHeld=false;toast('Патроны закончились');return;}combatTarget=target.uid;local.angle=Math.atan2(target.y-local.y,target.x-local.x);nextAttack=performance.now()+(mode==='fists'?450:items[mode].cooldown*1000);combatBusy=true;attackVisual={weapon:mode,at:performance.now(),seq:++attackVisualSequence,angle:local.angle};sound(mode);try{await pending.catch(()=>{});if(unackedMove)await movement();const position={x:local.x,y:local.y,angle:local.angle,path:moveTrail.splice(0,510),driving_seconds:Math.min(12,activeDriving)},request={action:'attack',target:target.uid,position,request_key:requestKey()};activeDriving=0;let value;try{value=await api('action',request);}catch(e){if(e.status)throw e;value=await api('action',request);}accept(value,false,position);if(value.state.combat_event?.defeated){combatHeld=false;toast('Соперник повержен');}}catch(e){combatHeld=false;toast(e.message);}finally{combatBusy=false;}}
$('interact').onpointerdown=e=>{if(snap&&!snap.self.driving&&(snap.self.combat_mode||'free')!=='free'){e.preventDefault();$('interact').setPointerCapture(e.pointerId);combatHeld=true;lastCombatPointer=performance.now();combatAttack();}};
$('interact').onpointerup=$('interact').onpointercancel=$('interact').onlostpointercapture=()=>{combatHeld=false;lastCombatPointer=performance.now();};
setInterval(()=>{if(combatHeld)combatAttack();},70);
function drawCombat(people){for(const p of people){const e=p.combat_event;if(!e||e.remaining_ms<=performance.now()-socialClock)continue;if(e.weapon==='fists'){ctx.strokeStyle='#e9c49b88';ctx.lineWidth=3;ctx.beginPath();ctx.arc(p.x,p.y-16,17,Math.atan2(e.ty-e.y,e.tx-e.x)-.7,Math.atan2(e.ty-e.y,e.tx-e.x)+.7);ctx.stroke();}else{ctx.strokeStyle='#f5da9488';ctx.lineWidth=1.5;ctx.beginPath();ctx.moveTo(e.x,e.y-18);ctx.lineTo(e.tx,e.ty-18);ctx.stroke();glow(e.x,e.y-18,18,'#ffe49a55');}label('-'+e.damage,e.tx,e.ty-58,'#efac9a',12);}}
function wardrobe(tab='profile'){
 const root=showSheet('Мой профиль'),tabs=el('div','tabs');for(const [id,title]of [['profile','Обзор'],['wardrobe','Гардероб'],['cars','Машины']])tabs.append(button(title,()=>wardrobe(id),tab===id?'selected':''));root.append(tabs);
 const panel=el('div','card profile-card'),preview=document.createElement('canvas');preview.width=220;preview.height=250;preview.className='profile-preview';preview.setAttribute?.('aria-label','Ваш персонаж: нажмите направление или проведите для поворота');panel.append(el('h3','',snap.self.name),el('p','',`Уровень ${snap.level} · ${snap.state.xp} опыта · здоровье ${snap.self.health??100}/100`),preview);let angle=Math.PI/2,previewOutfit=snap.state.wearing||'',turn=null;
 const outfitLabel=el('p','note'),apply=button('Надеть примеренное',async()=>{if(previewOutfit&&await send('equip',{item:previewOutfit})){toast('Наряд надет');wardrobe('wardrobe');}},'primary');
 const draw=()=>{const live=ctx;ctx=preview.getContext('2d');try{ctx.clearRect(0,0,220,250);const bg=ctx.createLinearGradient(0,0,220,250);bg.addColorStop(0,'#595142');bg.addColorStop(1,'#25323a');ctx.fillStyle=bg;ctx.fillRect(0,0,220,250);ctx.save();ctx.translate(110,230);ctx.scale(4,4);human({...snap.self,appearance:{...snap.self.appearance,outfit:previewOutfit},x:0,y:0,angle,driving:'',walking:0,hideLabel:true},true);ctx.restore();}finally{ctx=live;}outfitLabel.textContent=(previewOutfit===(snap.state.wearing||'')?'Надето: ':'Примерка: ')+(items[previewOutfit]?.name||'Базовый образ');apply.disabled=!previewOutfit||previewOutfit===(snap.state.wearing||'');};
 const directions=el('div','tabs');for(const [title,value]of [['Спереди',Math.PI/2],['Сзади',-Math.PI/2],['Слева',Math.PI],['Справа',0]])directions.append(button(title,()=>{angle=value;draw();}));panel.append(directions,outfitLabel,apply);root.append(panel);draw();
 preview.addEventListener?.('pointerdown',e=>{e.stopPropagation();const p=clientPoint(e.clientX,e.clientY);turn={id:e.pointerId,x:p.x,angle};preview.setPointerCapture(e.pointerId);});preview.addEventListener?.('pointermove',e=>{if(!turn||turn.id!==e.pointerId)return;e.stopPropagation();e.preventDefault();angle=turn.angle+(clientPoint(e.clientX,e.clientY).x-turn.x)*.035;draw();});preview.addEventListener?.('pointerup',e=>{e.stopPropagation();turn=null;});preview.addEventListener?.('pointercancel',()=>{turn=null;});
 if(tab==='wardrobe'){
  const owned=snap.state.clothes||[];root.append(el('p','note','Примерка меняет только предпросмотр. Нажмите «Надеть», чтобы сохранить образ в игре.'));if(!owned.length)root.append(el('p','empty','Гардероб пока пуст. Купленная одежда появится здесь.'));
  for(const id of owned){const item=items[id],c=card(item,snap.state.wearing===id?'Сейчас надето':'В вашем гардеробе');c.append(button('Примерить',()=>{previewOutfit=id;draw();}),button('Надеть',async()=>{if(await send('equip',{item:id})){toast('Наряд надет');wardrobe('wardrobe');}},'primary'));root.append(c);}
  root.append(button('В магазин одежды',()=>shop('clothes')));
 }else if(tab==='cars'){
  if(!snap.state.cars.length)root.append(el('p','empty','Своих машин пока нет.'));
  for(const id of snap.state.cars){const item=items[id],c=card(item,'Топливо: '+Math.floor(snap.state.fuel?.[id]??100)+' л · ваш автомобиль'),color=el('span','swatch');color.style.background=snap.state.car_colors?.[id]||item.color;color.style.display='inline-block';color.setAttribute('aria-label','Цвет автомобиля');c.append(color,button('Открыть гараж',garage),button('Изменить цвет',()=>paintCar(id)));root.append(c);}
 }else{
  root.append(el('div','card',fmt(snap.balance)+' Е · общий баланс'),button('👕 Гардероб · '+(snap.state.clothes||[]).length,()=>wardrobe('wardrobe')),button('🚘 Мои машины · '+snap.state.cars.length,()=>wardrobe('cars')));
  const houses=Object.keys(snap.state.homes);root.append(button('⌂ Мои квартиры · '+houses.length,homes));for(const id of houses)root.append(el('p','note',items[id].name));root.append(button('Руки и оружие · '+(snap.state.weapons||[]).length,combatMenu));
 }
}
$('profileButton').onclick=()=>wardrobe();
function paintCar(id){const root=showSheet('Цвет · '+items[id].name),cost=catalog.prices?.paint??200;root.append(el('p','note','Перекраска — '+fmt(cost)+' Е. Цвет виден всем игрокам.'));const line=el('div','swatches');for(const color of catalog.car_colors||['#242c30','#e0dfd2','#aa4545','#497f9c','#53745c','#9b9e9c']){const b=button('',()=>ask('Перекрасить автомобиль?','Стоимость '+fmt(cost)+' Е.',async()=>{if(await send('paint',{item:id,color,expected_price:cost})){toast('Цвет сохранён');closeSheet();}else paintCar(id);},'Перекрасить'),'swatch');b.style.background=color;b.setAttribute('aria-label','Перекрасить в '+color);line.append(b);}root.append(line);}
function saveVolumes(){try{window.localStorage?.setItem('scmCitySettings',JSON.stringify(volumes));}catch{}}
const radioAudio=document.createElement('audio');radioAudio.preload='none';radioAudio.volume=volumes.radio;
let radioStations=[{id:'15016',name:'Record',url:'https://radiorecord.hostingradio.ru/rr_main64.aacp'},{id:'537',name:'Russian Mix',url:'https://radiorecord.hostingradio.ru/rus96.aacp'}],radioIndex=0,radioPlaying=false,radioLoaded=false,radioLoading=null;
function radioDisplay(){const st=radioStations[radioIndex];$('radioStation').textContent='♫ '+(st?.name||'Record')+'⌄';$('radioPlay').textContent=radioPlaying?'Ⅱ':'▶';$('radioPlay').setAttribute('aria-label',radioPlaying?'Остановить радио':'Включить радио');}
async function loadRadio(){if(radioLoaded)return;if(radioLoading)return radioLoading;radioLoading=(async()=>{try{const response=await api('radio');if(response.stations?.length){const selected=radioStations[radioIndex]?.id;radioStations=response.stations;radioIndex=Math.max(0,radioStations.findIndex(s=>s.id===selected));radioLoaded=true;radioDisplay();}}catch{toast('Каталог радио временно недоступен. Доступны основные станции.');}finally{radioLoading=null;}})();return radioLoading;}
async function radioStart(){const st=radioStations[radioIndex];if(!st)return;try{radioAudio.src=st.url;radioAudio.volume=volumes.radio;await radioAudio.play?.();radioPlaying=true;radioDisplay();}catch{radioPlaying=false;radioDisplay();toast('Радио не запустилось. Нажмите ▶ ещё раз или выберите другую станцию.');}}
function radioStop(){radioAudio.pause?.();radioPlaying=false;radioDisplay();}
radioAudio.onerror=()=>{radioPlaying=false;radioDisplay();toast('Поток станции недоступен. Можно переключить волну.');};
$('radioPlay').onclick=()=>{if(radioPlaying)radioStop();else radioStart();};
async function radioStep(delta){await loadRadio();const was=radioPlaying;radioIndex=(radioIndex+delta+radioStations.length)%radioStations.length;radioDisplay();if(was)await radioStart();}
$('radioPrev').onclick=()=>radioStep(-1);$('radioNext').onclick=()=>radioStep(1);
$('radioStation').onclick=async()=>{const root=showSheet('Радио Рекорд · станции');root.append(el('p','note','Загружаем официальный список…'));await loadRadio();if(!sheetOpen)return;root.replaceChildren(el('p','note','Прямой эфир Радио Рекорд. Для воспроизведения требуется интернет.'),button(radioPlaying?'Ⅱ Остановить эфир':'▶ Включить эфир',async()=>{if(radioPlaying)radioStop();else await radioStart();$('radioStation').onclick();},'primary'),button('‹ Предыдущая станция',()=>radioStep(-1)),button('Следующая станция ›',()=>radioStep(1)));for(const [i,station]of radioStations.entries())root.append(button((i===radioIndex?'● ':'')+station.name,async()=>{radioIndex=i;radioDisplay();await radioStart();closeSheet();}));};
function settingsMenu(){const root=showSheet('Настройки · звук');for(const [key,title]of [['engine','Двигатель автомобилей'],['effects','Удары, выстрелы и эффекты'],['radio','Радио Рекорд']]){const c=el('div','card'),value=el('span','',Math.round(volumes[key]*100)+'%'),input=el('input','volume-slider');input.type='range';input.min='0';input.max='100';input.value=String(Math.round(volumes[key]*100));input.setAttribute('aria-label',title);input.oninput=()=>{volumes[key]=Number(input.value)/100;value.textContent=input.value+'%';radioAudio.volume=volumes.radio;saveVolumes();};c.append(el('h3','',title),value,input);root.append(c);}root.append(button('Рядом · общение',nearbyMenu),button('Магазины города',shopsMenu),button('Полный экран',fullLandscape),button('Помощь',help));if(snap.superadmin)root.append(button('Цены суперадминистратора',adminPrices));root.append(button('Проверить звук эффектов',()=>{unlockAudio();sound('fists');}),button('Выбрать радиостанцию',()=>$('radioStation').onclick()),button('Выключить радио',radioStop));}
$('settingsButton').onclick=settingsMenu;radioDisplay();
$('retry').onclick=connect;
setInterval(()=>{if(!ready||busy||acting||polling||document.hidden||editing||creating||sheetOpen||combatBusy)return;const active=!!snap.boxing||(snap.self.combat_mode||'free')!=='free'||snap.peers.some(p=>(p.combat_mode||'free')!=='free')||motion>.1||Math.hypot(input.x,input.y)>.1;
 if(performance.now()-lastPoll<(active?250:1200))return;lastPoll=performance.now();polling=true;
 pending=movement().catch(e=>{$('status').textContent='● Связь потеряна';$('status').style.color='#ecb277';if(!denied)toast(e.message);}).finally(()=>polling=false);
},100);
requestAnimationFrame(render);connect();
})();
