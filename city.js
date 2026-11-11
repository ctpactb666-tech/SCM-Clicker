'use strict';
(() => {
const $ = id => document.getElementById(id), canvas=$('game'), mini=$('mini').getContext('2d');
let ctx=canvas.getContext('2d'), cityBackdrop=null, motion=0, driveSpeed=0, pedals={gas:false,reverse:false,brake:false}, exhaust=[], lastSmoke=0, peerViews=new Map();
const tg=window.Telegram?.WebApp; tg?.ready(); tg?.expand(); tg?.disableVerticalSwipes?.();
let catalog, items={}, snap=null, local={x:900,y:1080,angle:0}, camera={x:0,y:0,z:1}, screen={w:0,h:0}, editing=false, draft=[], selected=null, editVersion=0;
let ready=false, busy=false, acting=false, pending=Promise.resolve(), last=0, sheetOpen=false, goal=null, shopTab='home', resting='', syncAt=0, input={x:0,y:0}, keys={}, drag=null, lastPoll=0, denied=false, polling=false;
const fmt=n=>Number(n).toLocaleString('ru-RU'), distance=(a,b)=>Math.hypot(a.x-b[0],a.y-b[1]), icon={home:'🏠',car:'🚘',furniture:'🛋'};
function toast(text){$('toast').textContent=text;$('toast').style.display='block';clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('toast').style.display='none',4000);}
function el(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;}
function button(text,fn,cls=''){const b=el('button',cls,text);b.onclick=fn;return b;}
function showSheet(title){stop();$('sheetTitle').textContent=title;$('sheetBody').replaceChildren();$('sheet').style.display='block';sheetOpen=true;return $('sheetBody');}
function closeSheet(){$('sheet').style.display='none';sheetOpen=false;}
function stop(){input={x:0,y:0};keys={};pedals={gas:false,reverse:false,brake:false};driveSpeed=0;motion=0;joyId=null;for(const id of ['gasButton','reverseButton','brakeButton'])$(id)?.classList.remove('pressed');$('stick').style.transform='';resting='';}
function ask(title,text,fn,label='Купить'){stop();$('confirmTitle').textContent=title;$('confirmText').textContent=text;$('confirmBuy').textContent=label;$('confirm').style.display='flex';$('confirmBuy').onclick=async()=>{$('confirm').style.display='none';await fn();};}
$('confirmCancel').onclick=()=>$('confirm').style.display='none';$('closeSheet').onclick=closeSheet;
async function api(path,data){
 const res=await fetch('/api/city/'+path,{method:data?'POST':'GET',headers:{'X-Telegram-Init-Data':tg?.initData||'','Content-Type':'application/json'},body:data?JSON.stringify(data):undefined,signal:globalThis.AbortSignal?.timeout?.(12000)});
 let value;try{value=await res.json();}catch{throw Error('Сервер недоступен. Повторите подключение.');}
 if(!res.ok){if(res.status===401||res.status===403){denied=true;ready=false;stop();$('overlay').style.display='grid';$('spinner').hidden=true;$('loadingMessage').textContent=value.error||'Доступ закрыт';$('retry').hidden=false;}const e=Error(value.error||'Ошибка сервера');e.status=res.status;throw e;}return value;
}
function accept(value,force=false,sentPose=null){
 const sceneChanged=snap&&value.self.scene!==snap.self.scene;
 const tolerance=value.self.scene==='city'?45:.5;
 if(!snap||sceneChanged||force){camera.x=value.self.x;camera.y=value.self.y;}
 if(!snap||sceneChanged||force)local={x:value.self.x,y:value.self.y,angle:value.self.angle};
 else if(sentPose){const dx=value.self.x-sentPose.x,dy=value.self.y-sentPose.y;if(Math.hypot(dx,dy)>.02){local.x+=dx;local.y+=dy;if(!free(local.x,local.y)){local.x=value.self.x;local.y=value.self.y;driveSpeed=0;}}}
 else if(Math.hypot(local.x-value.self.x,local.y-value.self.y)>tolerance)local={x:value.self.x,y:value.self.y,angle:value.self.angle};
 const tick=performance.now();if(sceneChanged)peerViews.clear();const online=new Set(value.peers.map(p=>p.uid));for(const id of peerViews.keys())if(!online.has(id))peerViews.delete(id);for(const p of value.peers){const old=peerViews.get(p.uid),from=old?peerPosition(old,tick):p,span=old?Math.min(1300,Math.max(250,tick-old.at)):250;peerViews.set(p.uid,{from,to:p,at:tick,duration:span,walking:old?Math.hypot(p.x-from.x,p.y-from.y)/span*1000:0});}
 const wasDriving=snap?.self.driving; snap=value; if(wasDriving!==value.self.driving)driveSpeed=0; $('driveControls').hidden=!value.self.driving||editing; $('joystick').classList.toggle('driving',!!value.self.driving); $('joystick').setAttribute('aria-label',value.self.driving?'Руль: влево и вправо, вверх — газ':'Джойстик движения'); syncAt=performance.now();$('balance').textContent=fmt(value.balance)+' Е';$('level').textContent='УРОВЕНЬ '+value.level+' · '+value.state.xp+' ОПЫТА';
 $('status').textContent='● Онлайн · рядом '+value.peers.length;$('status').style.color='#73e0c6';
 $('location').textContent=value.home?items[value.home.item].name.toUpperCase():'ЛИПОВЫЙ РАЙОН · SCM CITY';
 $('mini').style.display=value.home?'none':'block';$('interact').firstChild.textContent=value.home?'✋':value.self.driving?'⏏':'✋';$('interact').querySelector('small').textContent=value.self.driving?'ВЫЙТИ':'ДЕЙСТВИЕ';
 if(sceneChanged){stop();closeSheet();goal=null;}
}
async function movement(){if(!snap||editing)return;const data={action:'move',x:local.x,y:local.y,angle:local.angle};const value=await api('action',data);accept(value,false,data);}
function requestKey(){
 if(globalThis.crypto?.randomUUID)return crypto.randomUUID().replaceAll('-','');
 const bytes=new Uint8Array(16);if(globalThis.crypto?.getRandomValues)crypto.getRandomValues(bytes);else for(let i=0;i<16;i++)bytes[i]=Math.floor(Math.random()*256);
 return Date.now().toString(36)+Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
}
async function send(action,data={},force=false){
 if(acting||!ready)return null;acting=true;stop();busy=true;
 try{
  await pending.catch(()=>{});
  const request={action,...data,request_key:requestKey()};
  // Purchases and furniture edits do not depend on a position update succeeding.
  if(['enter','exit','drive','job_start','job_finish'].includes(action)&&!editing)await movement();
  let value;try{value=await api('action',request);}catch(e){if(e.status)throw e;value=await api('action',request);}
  accept(value,force);try{tg?.HapticFeedback?.impactOccurred('light');}catch{}return value;
 }catch(e){toast(e.message);return null;}finally{busy=false;acting=false;}
}
function card(item,subtitle){const c=el('div','card'),a=el('div','art',icon[item.kind]||'▣');c.append(a,el('h3','',item.name),el('p','',subtitle||''));return c;}
function shop(tab=shopTab){
 shopTab=tab;const root=showSheet('Магазин города'),tabs=el('div','tabs');for(const [kind,label]of [['home','Квартиры'],['car','Машины'],['furniture','Мебель']])tabs.append(button(label,()=>shop(kind),kind===tab?'selected':''));root.append(tabs,el('p','note','Все покупки — за ебалы с общего баланса SCM. Перед списанием появится подтверждение.'));
 for(const item of catalog.items.filter(i=>i.kind===tab)){
  const owned=item.kind==='home'?!!snap.state.homes[item.id]:item.kind==='car'?snap.state.cars.includes(item.id):false;
  const desc=item.kind==='home'?`${item.w} × ${item.h} клеток · гараж на ${item.slots} машины`:item.kind==='car'?`Скорость ${item.speed} · личный транспорт`:`${item.w} × ${item.h} · ${item.small?'для стола или полки':item.rug?'можно под мебель':'поворот и расстановка'}`;
  const c=card(item,desc),r=el('div','row');r.append(el('span','price',fmt(item.price)+' Е'));
  const b=button(owned?(item.kind==='car'?'За руль':'Куплено'):'Купить',()=>{if(!owned&&snap.balance<item.price){toast('Недостаточно ебалов: нужно '+fmt(item.price)+' Е, на балансе '+fmt(snap.balance)+' Е');return;}if(owned&&item.kind==='car'){send('drive',{item:item.id},true).then(v=>{if(v)closeSheet();});return;}ask(item.name,`Купить за ${fmt(item.price)} ебалов? Сейчас на балансе ${fmt(snap.balance)} Е.`,async()=>{if(await send('buy',{item:item.id})){toast('Покупка сохранена');shop(tab);}},'Купить за '+fmt(item.price)+' Е');},'primary');b.disabled=owned&&(item.kind!=='car'||snap.self.scene!=='city');r.append(b);c.append(r);root.append(c);
 }
}
function target(point,label){goal={point,label};closeSheet();toast(label+' — точка отмечена на карте');}
function homes(){
 const root=showSheet('Мои квартиры'),owned=Object.keys(snap.state.homes);
 if(!owned.length)root.append(el('p','empty','Пока нет своей квартиры. Купите студию, обставьте её и пригласите друзей.'),button('Выбрать квартиру',()=>shop('home'),'primary'));
 for(const id of owned){const item=items[id],room=snap.state.homes[id],c=card(item,`${room.layout.length} предметов · ${room.open?'гости разрешены':'доступ только вам'}`),r=el('div','row');
  if(snap.self.scene===`home:${snap.self.uid}:${id}`){r.append(button('Обустройство',()=>beginEdit(),'primary'),button('Выйти',()=>send('exit',{},true)));c.append(r,button('Обои и пол',()=>decorate(id)));}
  else r.append(button('Ко входу',()=>target(item.door,item.name)),button('Войти',async()=>{if(await send('enter',{item:id},true))closeSheet();},'primary'));c.append(r);
  c.append(button(room.open?'🔒 Закрыть для гостей':'🔓 Разрешить гостей',async()=>{if(await send('privacy',{item:id,open:!room.open}))homes();}));root.append(c);
 }
}
function garage(){const root=showSheet('Личный гараж');root.append(el('p','note','Два места доступны сразу. Большие квартиры расширяют гараж. Машина вызывается к персонажу на улице.'));
 if(!snap.state.cars.length)root.append(el('p','empty','В гараже пока пусто.'),button('В автосалон',()=>shop('car'),'primary'));
 for(const id of snap.state.cars){const item=items[id],active=snap.self.driving===id,c=card(item,active?'Вы за рулём':`Скорость ${item.speed}`);const b=button(active?'Выйти из машины':'Сесть за руль',async()=>{if(await send('drive',{item:active?'':id},true))closeSheet();},'primary');b.disabled=snap.self.scene!=='city';c.append(b);root.append(c);}
}
function jobs(){const root=showSheet('Работа · доставка'),job=snap.state.job;root.append(el('p','note','Получайте ебалы за доставку посылок по городу. Награда — 100 Е и 25 опыта. До 1 000 Е в сутки. Между заказами — 30 секунд.'));
 if(job){root.append(el('div','card','Посылка получена. Доставьте её к отмеченной точке.'),button('Показать маршрут',()=>target(job.target,'Доставка'),'primary'),button('Завершить доставку',async()=>{if(await send('job_finish')){toast('+100 Е · +25 опыта');jobs();}}),button('Отменить заказ',async()=>{if(await send('job_cancel'))jobs();}));}
 else root.append(button('К почте',()=>target(catalog.map.depot,'Почта')),button('Получить посылку',async()=>{if(await send('job_start')){goal={point:snap.state.job.target,label:'Доставка'};closeSheet();toast('Посылка получена. Следуйте к маркеру.');}},'primary'));
}
async function friends(){const root=showSheet('В гости');root.append(el('p','note','Здесь квартиры игроков, которые сейчас онлайн и разрешили гостей. Подойдите ко входу в соответствующий дом.'));
 try{const value=await api('directory');if(!value.homes.length)root.append(el('p','empty','Пока никто не открыл квартиру для гостей.'));
 for(const h of value.homes){const item=items[h.item],c=card(item,'Хозяин: '+h.name);c.append(button('На карте',()=>target(item.door,item.name)),button('В гости',async()=>{if(await send('enter',{owner:h.owner,item:h.item},true))closeSheet();},'primary'));root.append(c);}}catch(e){toast(e.message);}
}
function help(){const root=showSheet('Добро пожаловать в SCM City');for(const [title,text]of [['Город','Передвигайтесь левым джойстиком. На компьютере — WASD или стрелки, E — действие. Подойдите к вывеске автосалона, мебели или почты и нажмите действие. Для широкого обзора поверните телефон; ⛶ включает полный экран.'] ,['За рулём','После покупки нажмите «За руль» в автосалоне или выберите машину в гараже. Джойстик влево/вправо — руль, ГАЗ — разгон, НАЗАД — задний ход, ТОРМОЗ — остановка. На компьютере W/S — газ/назад, A/D — руль, пробел — тормоз. Выйти из машины можно кнопкой действия или через гараж.'],['Своя жизнь','Покупайте квартиры, машины и мебель за ебалы. Баланс общий с SCM Bot. Все покупки подтверждаются и сохраняются на сервере.'],['Обустройство','Войдите в квартиру → Квартиры → Обустройство. Добавляйте предметы со склада, перетаскивайте по клеткам, поворачивайте. Зелёная подсветка — свободное место, красная — препятствие. Книги и вазы ставьте на стол или полку.'],['Гости','Разрешите гостей в настройках квартиры. Другие игроки найдут её в разделе «В гости». Менять чужую обстановку нельзя.'],['Работа и прокачка','На почте берите доставку. За выполнение начисляются ебалы и опыт. Каждые 100 опыта — новый уровень.'],['Тестовая версия','Это закрытая альфа. В ней есть небольшой район, личное имущество и совместное присутствие. Банды, полиция, торговля между игроками и бизнесы ещё не реализованы.']]){const c=el('div','card');c.append(el('h3','',title),el('p','',text));root.append(c);}}
function decorate(id){const room=snap.state.homes[id],root=showSheet('Обои и пол');let wall=room.wall,floor=room.floor;
 const controls=(title,colors,key)=>{root.append(el('p','note',title));const line=el('div','swatches');colors.forEach((color,i)=>{const b=button('',()=>{if(key==='wall')wall=i;else floor=i;for(const n of line.children)n.classList.remove('selected');b.classList.add('selected');},'swatch'+((key==='wall'?wall:floor)===i?' selected':''));b.style.background=color;b.setAttribute('aria-label',title+' '+(i+1));line.append(b);});root.append(line);};controls('Цвет стен',catalog.walls,'wall');controls('Напольное покрытие',catalog.floors,'floor');root.append(el('p','note','Смена отделки — 100 Е.'),button('Применить за 100 Е',()=>ask('Изменить отделку?','С общего баланса спишется 100 ебалов.',async()=>{if(await send('decorate',{item:id,wall,floor},true))closeSheet();},'Применить'),'primary'));
}
function beginEdit(){if(!snap.home||snap.home.owner!==snap.self.uid)return;stop();editing=true;draft=JSON.parse(JSON.stringify(snap.home.layout));editVersion=snap.state.version;selected=null;closeSheet();$('editor').style.display='flex';$('nav').style.display='none';$('joystick').style.display='none';$('driveControls').hidden=true;$('interact').style.display='none';$('hint').textContent='Выберите предмет и перетащите его по клеткам';}
function endEdit(){editing=false;selected=null;$('editor').style.display='none';$('nav').style.display='flex';$('joystick').style.display='block';$('driveControls').hidden=!snap.self.driving;$('interact').style.display='block';closeSheet();}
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
$('homeButton').onclick=homes;$('garageButton').onclick=garage;$('shopButton').onclick=()=>{if(editing){toast('Сначала сохраните обстановку');return;}shop();};$('jobButton').onclick=jobs;$('friendsButton').onclick=friends;$('helpButton').onclick=help;
function interact(){if(!ready||editing||busy)return;
 if(snap.home){const cell={x:local.x,y:local.y};for(const p of snap.home.layout){const item=furnitureItem(p.id),[w,h]=dims(item,p.rotation);if(item.use&&Math.hypot(cell.x-p.x-w/2,cell.y-p.y-h/2)<3){resting=item.use;$('interactionState').textContent=resting;toast(resting);return;}}homes();return;}
 if(snap.self.driving){send('drive',{item:''},true);return;}
 if(snap.state.job&&distance(local,snap.state.job.target)<90){send('job_finish').then(v=>{if(v){goal=null;toast('+100 Е · +25 опыта');}});return;}
 if(distance(local,catalog.map.depot)<100){jobs();return;}
 if(distance(local,[900,390])<125){shop('car');return;}
 if(distance(local,[320,925])<125){shop('furniture');return;}
 if(distance(local,[320,390])<125&&!snap.state.homes.studio){shop('home');return;}
 for(const id of Object.keys(snap.state.homes)){if(distance(local,items[id].door)<130){send('enter',{item:id},true);return;}}
 garage();
}
$('interact').onclick=interact;
const joy=$('joystick');let joyId=null;
for(const [id,key]of [['gasButton','gas'],['reverseButton','reverse'],['brakeButton','brake']]){const b=$(id);b.onpointerdown=e=>{e.preventDefault();b.setPointerCapture(e.pointerId);pedals[key]=true;b.classList.add('pressed');};const release=()=>{pedals[key]=false;b.classList.remove('pressed');};b.onpointerup=b.onpointercancel=b.onlostpointercapture=release;}

function joystick(e){e.preventDefault();const r=joy.getBoundingClientRect(),radius=r.width/2,dx=e.clientX-r.left-radius,dy=e.clientY-r.top-radius,d=Math.hypot(dx,dy),factor=Math.min(1,(radius-24)/Math.max(d,1));input={x:dx/Math.max(radius-24,d),y:dy/Math.max(radius-24,d)};$('stick').style.left=(radius-22)+'px';$('stick').style.top=(radius-22)+'px';$('stick').style.transform=`translate(${dx*factor}px,${dy*factor}px)`;}
joy.onpointerdown=e=>{if(joyId!==null)return;joyId=e.pointerId;joy.setPointerCapture(e.pointerId);joystick(e);};joy.onpointermove=e=>{if(e.pointerId===joyId)joystick(e);};joy.onpointerup=joy.onpointercancel=joy.onlostpointercapture=e=>{if(e.pointerId===joyId){joyId=null;input={x:0,y:0};$('stick').style.transform='';}};
window.addEventListener('keydown',e=>{if(sheetOpen)return;keys[e.key.toLowerCase()]=true;if(['ArrowUp','ArrowDown','ArrowLeft','ArrowRight',' '].includes(e.key))e.preventDefault();if(e.key.toLowerCase()==='e'&&!e.repeat)interact();});window.addEventListener('keyup',e=>{keys[e.key.toLowerCase()]=false;});window.addEventListener('blur',stop);document.addEventListener('visibilitychange',stop);
function resize(){
 stop();const vv=window.visualViewport,w=Math.round(vv?.width||innerWidth),h=Math.round(vv?.height||tg?.viewportHeight||innerHeight),dpr=Math.min(2,devicePixelRatio||1);
 screen={w,h};document.documentElement.style.setProperty('--view-w',w+'px');document.documentElement.style.setProperty('--view-h',h+'px');
 for(const side of ['top','right','bottom','left'])document.documentElement.style.setProperty('--tg-'+side,Math.max(tg?.safeAreaInset?.[side]||0,tg?.contentSafeAreaInset?.[side]||0)+'px');
 canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);ctx.setTransform(dpr,0,0,dpr,0,0);ctx.imageSmoothingEnabled=false;
 $('rotateHint').hidden=w>=h;
}
window.addEventListener('resize',resize);window.visualViewport?.addEventListener('resize',resize);window.addEventListener('orientationchange',resize);
try{tg?.onEvent?.('viewportChanged',resize);tg?.onEvent?.('safeAreaChanged',resize);tg?.onEvent?.('contentSafeAreaChanged',resize);}catch{}
$('screenButton').onclick=async()=>{try{if(tg?.isVersionAtLeast?.('8.0'))tg.requestFullscreen();else await document.documentElement.requestFullscreen?.();}catch{}try{await window.screen.orientation?.lock?.('landscape');}catch{}resize();};
resize();
function rect(x,y,w,h,color){ctx.fillStyle=color;ctx.fillRect(x,y,w,h);}
function round(x,y,w,h,r,color){ctx.fillStyle=color;ctx.beginPath();ctx.roundRect(x,y,w,h,r);ctx.fill();}
function label(text,x,y,color='#e9e9fa',size=12){ctx.font=`700 ${size}px system-ui`;ctx.textAlign='center';ctx.fillStyle=color;ctx.fillText(text,x,y);}
function glow(x,y,r,color){const g=ctx.createRadialGradient(x,y,0,x,y,r);g.addColorStop(0,color);g.addColorStop(1,'transparent');ctx.fillStyle=g;ctx.fillRect(x-r,y-r,r*2,r*2);}
function worldToScreen(x,y){return{x:(x-camera.x)*camera.z+screen.w/2,y:(y-camera.y)*camera.z+screen.h/2};}
function screenToWorld(x,y){return{x:(x-screen.w/2)/camera.z+camera.x,y:(y-screen.h/2)/camera.z+camera.y};}
function building(b,index){
 const x=b.x,y=b.y,w=b.w,h=b.h,neon=['#f1c38c','#71e6df','#bfa9ff','#f4a6cc','#e27fc5','#85b1d8','#eed090','#8cce9f'][index];
 if(index===7){
  round(x,y,w,h,12,'#1e3d37');rect(x+12,y+12,w-24,h-24,'#2f5645');
  for(let yy=y+22;yy<y+h;yy+=14)rect(x+15,yy,w-30,1,'#93ba7520');
  round(x+w/2-20,y+12,40,h-24,6,'#9c947b');round(x+12,y+h/2-15,w-24,30,6,'#9c947b');
  for(const xx of [x+55,x+w-60])for(const yy of [y+48,y+h-50]){tree(xx,yy,1.3);rect(xx-22,yy+24,44,7,'#ac9169');rect(xx-20,yy+31,4,6,'#2a302b');rect(xx+16,yy+31,4,6,'#2a302b');}
  round(x+w/2-44,y+h/2-30,88,60,22,'#718d93');round(x+w/2-35,y+h/2-23,70,46,18,'#3e8797');label('ЛИПОВЫЙ ПАРК',x+w/2,y+h-13,'#c3e3cd',11);return;
 }
 // Pavement, warm facade, shop windows and a clearly separate roof plane.
 round(x-20,y-20,w+40,h+60,6,'#151c2b');rect(x-17,y-17,w+34,h+51,'#686977');
 for(let xx=x-14;xx<x+w+16;xx+=22)for(let yy=y-14;yy<y+h+32;yy+=22){rect(xx,yy,21,21,'#ffffff05');}
 rect(x+16,y+22,w,h,'#060b1688');rect(x,y+14,w,h+5,'#22283b');rect(x,y+h-44,w,63,b.color);rect(x,y+h+12,w,7,'#1a2030');
 const door=x+w/2;
 for(let xx=x+20;xx<x+w-30;xx+=54){
  if(Math.abs(xx-door)<42)continue;
  rect(xx-3,y+h-39,39,47,'#151c2d');const tint=(Math.floor(xx/54)+index)%3?'#ecbd7e':'#628ca4';
  rect(xx,y+h-36,33,40,tint);rect(xx+3,y+h-33,27,18,'#ffffff18');rect(xx+15,y+h-36,3,40,'#313a4b');rect(xx,y+h-17,33,3,'#313a4b');rect(xx-4,y+h+6,41,4,'#a8a3a4');glow(xx+16,y+h+25,37,tint+'23');
 }
 rect(door-19,y+h-40,38,53,'#172338');rect(door-15,y+h-36,30,46,'#638291');rect(door-13,y+h-34,26,23,'#acc8ca55');rect(door+8,y+h-14,3,3,'#ffe1ac');rect(door-26,y+h+14,52,6,'#a19b99');rect(door-30,y+h+20,60,5,'#6a6b78');
 // Roof parapet and raised inner surfaces.
 rect(x-5,y-5,w+10,h-36,'#827f89');rect(x,y,w,h-40,'#353b4d');rect(x+8,y+8,w-16,h-56,b.color);
 for(let yy=y+16;yy<y+h-55;yy+=24){rect(x+10,yy,w-20,1,'#ffffff0a');for(let xx=x+18;xx<x+w-15;xx+=45)rect(xx,yy,1,23,'#00000013');}
 rect(x+7,y+7,w-14,3,'#c8c3ca33');rect(x+7,y+7,3,h-57,'#c8c3ca33');rect(x+w-10,y+9,3,h-57,'#101b2b');
 // Rooftop air conditioning with louvers, skylights, ducts and cables.
 for(const [xx,yy]of [[x+28,y+30],[x+w-101,y+35]]){
  round(xx+5,yy+7,70,47,3,'#0c142a66');round(xx,yy,68,44,3,'#6b7383');rect(xx+4,yy+4,60,36,'#434d61');
  for(let k=0;k<7;k++)rect(xx+8+k*8,yy+8,3,28,'#8993a0');rect(xx+29,yy+44,10,30,'#7c8290');rect(xx+31,yy+47,3,25,'#a4a7b0');
 }
 round(x+w/2-48,y+35,96,56,4,'#18273b');rect(x+w/2-43,y+40,86,46,'#3d677a');
 for(let k=1;k<4;k++)rect(x+w/2-43+k*21,y+40,3,46,'#9babb3');rect(x+w/2-43,y+61,86,3,'#94a4b0');
 rect(x+25,y+h-92,48,22,'#283043');rect(x+29,y+h-90,40,4,'#7f8393');rect(x+33,y+h-82,32,3,'#141e2e');
 ctx.strokeStyle='#111d30';ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(x+65,y+102);ctx.lineTo(x+65,y+123);ctx.lineTo(x+w-65,y+123);ctx.lineTo(x+w-65,y+104);ctx.stroke();
 if(index===1){for(let n=0;n<3;n++)car(x+110+n*104,y+h-103,0,['#edc06c','#65b9c6','#b68ce1'][n]);}
 if(index===5){for(let n=0;n<4;n++){rect(x+20+n*102,y+h-38,78,49,'#727785');for(let k=0;k<6;k++)rect(x+23+n*102,y+h-35+k*7,72,2,'#30394c');}}
 // Illuminated sign and street furniture.
 const signWidth=Math.min(w-50,240);round(door-signWidth/2,y+h-65,signWidth,29,4,'#101b2b');rect(door-signWidth/2+4,y+h-64,signWidth-8,2,neon);label(b.name,door,y+h-45,neon,12);glow(door,y+h-49,100,neon+'14');
 for(const xx of [x+12,x+w-24]){round(xx,y+h+21,20,16,3,'#524e5a');tree(xx+10,y+h+21,.45);}
}
function tree(x,y,s=1){ctx.save();ctx.translate(x,y);ctx.scale(s,s);rect(5,6,9,12,'#0005');rect(-3,-2,6,19,'#5a4940');for(const [a,b,r,c]of [[0,-13,20,'#1b4d48'],[-10,-8,15,'#275b4d'],[9,-15,15,'#2d6355'],[0,-22,12,'#42775e']]){ctx.fillStyle=c;ctx.beginPath();ctx.arc(a,b,r,0,Math.PI*2);ctx.fill();}ctx.restore();}
function lamp(x,y){glow(x,y,65,'#efb65c20');rect(x-2,y-24,4,28,'#171e2d');round(x-7,y-29,14,8,2,'#f8cf8a');rect(x-9,y+2,18,5,'#171d29');}
function car(x,y,angle,color,own=false,braking=false){
 ctx.save();ctx.translate(x,y);ctx.rotate(angle+Math.PI/2);
 round(-17,-24,38,60,8,'#0007');for(const side of [-1,1]){ctx.save();ctx.translate(side*16,-16);if(own)ctx.rotate(Math.max(-1,Math.min(1,input.x))*0.45);round(-3,-6,6,13,2,'#0b1020');ctx.restore();rect(side*16-3,14,6,12,'#0b1020');}
 round(-16,-29,32,58,6,color);rect(-13,-20,26,8,'#ffffff19');round(-12,-10,24,29,5,'#142b3d');rect(-11,-9,22,7,'#81b1c6');rect(-10,-8,14,2,'#d0edf288');rect(-10,1,20,12,color);rect(-9,2,18,2,'#ffffff20');rect(-11,14,22,5,'#3e6d82');rect(-16,-6,2,21,'#0002');rect(14,-6,2,21,'#0003');rect(-20,-9,4,6,color);rect(16,-9,4,6,color);
 rect(-13,-27,8,4,'#fff8c8');rect(5,-27,8,4,'#fff8c8');rect(-13,24,7,4,braking?'#ff305b':'#b94a63');rect(6,24,7,4,braking?'#ff305b':'#b94a63');rect(-5,25,10,3,'#dae3df');rect(8,29,4,3,'#1b2636');
 if(own){glow(-9,-43,50,'#ffffcb18');glow(9,-43,50,'#ffffcb18');if(braking)glow(0,30,28,'#ff2c5044');}
 ctx.restore();
}
function human(p,own){
 if(p.driving){car(p.x,p.y,p.angle,items[p.driving]?.color||'#8c93b1',own,p.braking);}
 else{
  const walk=p.walking>.05?Math.sin(performance.now()/90):0,step=walk*4;
  ctx.save();ctx.translate(p.x,p.y);ctx.fillStyle='#0006';ctx.beginPath();ctx.ellipse(2,8,11,6,0,0,Math.PI*2);ctx.fill();
  if(own){ctx.strokeStyle='#81f8de66';ctx.lineWidth=1.5;ctx.beginPath();ctx.ellipse(0,4,16,10,0,0,Math.PI*2);ctx.stroke();}
  ctx.rotate(p.angle+Math.PI/2);rect(-7,2+step,5,10,'#1b2a42');rect(2,2-step,5,10,'#1b2a42');rect(-7,9+step,5,4,'#c2c8ce');rect(2,9-step,5,4,'#c2c8ce');
  round(-9,-7,18,15,4,own?'#62c8c3':'#b083ca');rect(-8,-6,16,3,'#ffffff21');rect(-12,-4-step,4,10,'#d1a38e');rect(8,-4+step,4,10,'#d1a38e');round(-6,-13,12,12,4,'#d9ad93');round(-7,-14,14,6,2,'#222033');rect(-4,-14,8,2,'#4b4357');ctx.restore();
 }
 const lift=p.driving?43:29;ctx.font='bold 11px system-ui';const width=ctx.measureText(p.name).width+14;round(p.x-width/2,p.y-lift-15,width,17,4,'#131929df');label(p.name,p.x,p.y-lift-3,own?'#a8ffee':'#eeeeff',11);rect(p.x-14,p.y-lift+4,28,3,own?'#73e0c6':'#ab7dcb');
}
function smoke(now){
 if(snap.self.driving&&now-lastSmoke>(motion>2?100:260)){lastSmoke=now;exhaust.push({x:local.x-Math.cos(local.angle)*30,y:local.y-Math.sin(local.angle)*30,t:now,angle:local.angle});}
 exhaust=exhaust.filter(p=>now-p.t<1050);for(const p of exhaust){const age=(now-p.t)/1050,r=2+age*10;ctx.fillStyle=`rgba(186,197,206,${(1-age)*.22})`;ctx.beginPath();ctx.arc(p.x-Math.cos(p.angle)*age*17,p.y-Math.sin(p.angle)*age*17,r,0,Math.PI*2);ctx.fill();}
}
function peerPosition(view,now){const t=Math.max(0,Math.min(1,(now-view.at)/view.duration)),a=view.from,b=view.to;return{...b,x:a.x+(b.x-a.x)*t,y:a.y+(b.y-a.y)*t,angle:a.angle+Math.atan2(Math.sin(b.angle-a.angle),Math.cos(b.angle-a.angle))*t,walking:t<1?view.walking:0};}
function visiblePeers(){const now=performance.now();return Array.from(peerViews.values(),v=>peerPosition(v,now));}
function marker(point,text,color='#74ebd0'){const pulse=1+Math.sin(performance.now()/230)*.12;ctx.strokeStyle=color;ctx.lineWidth=2;ctx.beginPath();ctx.arc(point[0],point[1],20*pulse,0,Math.PI*2);ctx.stroke();glow(point[0],point[1],45,color+'30');label(text,point[0],point[1]-31,color,11);}
function drawCityStatic(){
 rect(0,0,catalog.map.w,catalog.map.h,'#313a4c');
 for(let x=0;x<1800;x+=26)for(let y=0;y<1400;y+=26){rect(x,y,25,25,'#ffffff03');rect(x,y,1,25,'#171e2a33');}
 for(const y of [465,985]){rect(0,y-65,1800,130,'#202737');rect(0,y-68,1800,3,'#82818c');rect(0,y+65,1800,3,'#82818c');for(let x=15;x<1800;x+=60){rect(x,y-2,29,3,'#c4bfa26b');}for(const x of [610,1190])for(let i=0;i<7;i++)rect(x-56+i*17,y-63,10,29,'#adacc078');}
 for(const x of [610,1190]){rect(x-55,0,110,1400,'#202737');rect(x-59,0,4,1400,'#92909c');rect(x+55,0,4,1400,'#92909c');for(let y=10;y<1400;y+=60)if(Math.abs(y-465)>80&&Math.abs(y-985)>80)rect(x-1,y,3,29,'#c4bfa26b');}
 for(const x of [610,1190])for(const y of [465,985]){for(const sign of [-1,1]){rect(x+sign*63,y+68,5,20,'#15202f');round(x+sign*63-3,y+64,11,20,2,'#233247');rect(x+sign*63,y+67,4,4,'#f2b85b');rect(x+sign*63,y+76,4,4,'#6ac59a');}for(let i=0;i<5;i++)rect(x-49+i*21,y+76,12,29,'#c3ccd06b');}
 for(let x=160;x<1700;x+=180){rect(x,550,40,8,'#9b8065');rect(x+4,558,4,7,'#242a37');rect(x+32,558,4,7,'#242a37');round(x+58,548,13,17,2,'#435a63');}
 for(const b of catalog.map.buildings)building(b,catalog.map.buildings.indexOf(b));
 for(let x=150;x<1700;x+=170){tree(x,35,.8);if(x<600||x>1200)tree(x,1360,1);}
 for(const x of [72,570,1150,1720])for(const y of [390,905,1070]){tree(x,y,.85);lamp(x+29,y+10);}
 for(const x of [730,805,880,955,1030]){rect(x,1160,55,100,'#40485a');rect(x+1,1160,2,100,'#a7a5b680');rect(x+1,1258,54,2,'#a7a5b680');}
 car(755,1210,-Math.PI/2,'#6b7b92');car(980,1210,-Math.PI/2,'#c1a26a');car(1210,720,Math.PI/2,'#8f96b8');car(600,220,-Math.PI/2,'#b27584');label('ЛИПОВАЯ УЛИЦА',900,485,'#9da5b740',16);
 }
function drawCity(){
 if(!cityBackdrop){cityBackdrop=document.createElement('canvas');cityBackdrop.width=catalog.map.w;cityBackdrop.height=catalog.map.h;const live=ctx;ctx=cityBackdrop.getContext('2d');try{drawCityStatic();}finally{ctx=live;}}
 ctx.drawImage(cityBackdrop,0,0);smoke(performance.now());
 marker([900,390],'АВТОСАЛОН','#7edfe6');marker([320,925],'МЕБЕЛЬ','#eaa3c6');
 marker(catalog.map.depot,'ПОЧТА · РАБОТА','#f1c784');
 for(const home of Object.keys(snap.state.homes))marker(items[home].door,'⌂ '+items[home].name);
 const job=snap.state.job;if(job)marker(job.target,'ДОСТАВКА','#e78ac7');if(goal)marker(goal.point,goal.label);
 const people=[...visiblePeers(),{...snap.self,...local,walking:motion,braking:pedals.brake}].sort((a,b)=>a.y-b.y);for(const p of people)human(p,p.uid===snap.self.uid);
 if(goal){ctx.setLineDash([7,12]);ctx.strokeStyle='#70dfc86b';ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(local.x,local.y);ctx.lineTo(...goal.point);ctx.stroke();ctx.setLineDash([]);}
}
function furniture(p,item){const [w,h]=dims(item,p.rotation);ctx.save();ctx.translate(p.x+w/2,p.y+h/2);ctx.rotate(p.rotation*Math.PI/2);ctx.scale(item.w,item.h);ctx.translate(-.5,-.5);rect(.06,.07,.98,1,'#0004');round(.02,.02,.96,.96,.12,item.color);
 if(item.id==='sofa'){round(.1,.22,.8,.65,.1,'#d87998');rect(.13,.5,.74,.025,'#93445f');rect(.48,.23,.025,.65,'#93445f');rect(.02,.05,.96,.19,'#974363');}
 else if(item.id==='bed'){round(.08,.1,.84,.8,.07,'#aaa5cf');rect(.08,.1,.84,.18,'#d9d5e8');rect(.08,.36,.84,.55,'#747cb2');rect(.08,.36,.84,.025,'#bfc1df');}
 else if(item.id==='tv'){rect(.05,.06,.9,.64,'#151d30');rect(.1,.1,.8,.52,'#6356a0');rect(.13,.14,.38,.43,'#9875bc');rect(.54,.29,.3,.28,'#61bdb3');rect(.45,.73,.1,.15,'#181b2d');}
 else if(item.id==='plant'){round(.25,.45,.5,.5,.12,'#ae805d');for(const [x,y]of [[.5,.2],[.25,.35],[.65,.37]])round(x-.15,y-.1,.35,.4,.2,'#63b38a');}
 else if(item.id==='lamp'){glow(.5,.5,1,'#ffe29433');round(.12,.12,.76,.76,.4,'#f5d99d');}
 else if(item.id==='table'||item.id==='shelf'){rect(.09,.08,.82,.025,'#ffffff40');rect(.1,.75,.8,.03,'#0003');}
 else if(item.id==='books'){rect(.1,.1,.22,.8,'#e98aa1');rect(.38,.1,.22,.8,'#7bc1b1');rect(.66,.1,.22,.8,'#e1bd74');}
 else if(item.id==='vase'){round(.2,.2,.6,.65,.25,'#d7d5f0');round(.35,.1,.3,.25,.05,'#a6a3cb');}
 else if(item.id==='rug'){ctx.strokeStyle='#d9a8bc';ctx.lineWidth=.035;ctx.strokeRect(.1,.1,.8,.8);}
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
function free(x,y){if(!snap.home){if(x<20||y<20||x>catalog.map.w-20||y>catalog.map.h-20)return false;return!catalog.map.buildings.some(b=>x>b.x-14&&x<b.x+b.w+14&&y>b.y-14&&y<b.y+b.h+14);}
 const home=items[snap.home.item];if(x<.25||y<.25||x>home.w-.25||y>home.h-.25)return false;for(const p of snap.home.layout){const item=furnitureItem(p.id);if(item.rug||item.small)continue;const [w,h]=dims(item,p.rotation);if(x>p.x-.16&&x<p.x+w+.16&&y>p.y-.16&&y<p.y+h+.16)return false;}return true;}
function drawMini(){mini.clearRect(0,0,280,220);mini.fillStyle='#141c2a';mini.fillRect(0,0,280,220);const sx=280/1800,sy=220/1400;mini.fillStyle='#62657a';for(const b of catalog.map.buildings)mini.fillRect(b.x*sx,b.y*sy,b.w*sx,b.h*sy);for(const p of snap.peers){mini.fillStyle='#bd86d0';mini.fillRect(p.x*sx-2,p.y*sy-2,4,4);}const mark=(point,color)=>{mini.fillStyle=color;mini.beginPath();mini.arc(point[0]*sx,point[1]*sy,4,0,Math.PI*2);mini.fill();};mark([local.x,local.y],'#83f2d6');if(goal)mark(goal.point,'#f0c878');if(snap.state.job)mark(snap.state.job.target,'#ed88bd');}
function render(now){requestAnimationFrame(render);const dt=Math.min(.04,(now-(last||now))/1000);last=now;ctx.setTransform(canvas.width/screen.w,0,0,canvas.height/screen.h,0,0);rect(0,0,screen.w,screen.h,'#141a2a');if(!ready||!snap)return;
 motion=0;
 if(!editing&&!sheetOpen&&!busy&&!acting&&$('confirm').style.display!=='flex'&&!document.hidden&&performance.now()-syncAt<4000){
  let x=input.x+((keys.d||keys.arrowright)?1:0)-((keys.a||keys.arrowleft)?1:0),y=input.y+((keys.s||keys.arrowdown)?1:0)-((keys.w||keys.arrowup)?1:0);
  if(snap.self.driving){
   const max=items[snap.self.driving].speed*.94,throttle=pedals.gas||y<-.12?1:pedals.reverse||y>.12?-.45:0,brake=pedals.brake||keys[' '];
   const desired=brake?0:throttle*max,rate=brake?max*4:throttle?max*1.4:max*.65;
   driveSpeed+=Math.sign(desired-driveSpeed)*Math.min(Math.abs(desired-driveSpeed),rate*dt);
   const steering=Math.max(-1,Math.min(1,x));if(Math.abs(driveSpeed)>2)local.angle+=steering*2.3*dt*Math.min(1,Math.abs(driveSpeed)/65)*Math.sign(driveSpeed);
   const nx=local.x+Math.cos(local.angle)*driveSpeed*dt,ny=local.y+Math.sin(local.angle)*driveSpeed*dt;
   if(free(nx,ny)){local.x=nx;local.y=ny;motion=Math.abs(driveSpeed);}else driveSpeed=0;
  }else{
   const n=Math.hypot(x,y);if(n>.1){const strength=Math.min(1,(n-.1)/.65),speed=snap.home?3.3:170;x/=n;y/=n;
    const nx=local.x+x*speed*strength*dt,ny=local.y+y*speed*strength*dt,ox=local.x,oy=local.y;
    if(free(nx,local.y))local.x=nx;if(free(local.x,ny))local.y=ny;
    motion=Math.hypot(local.x-ox,local.y-oy)/Math.max(dt,.001);const target=Math.atan2(y,x);local.angle+=Math.atan2(Math.sin(target-local.angle),Math.cos(target-local.angle))*Math.min(1,dt*18);
   }
  }
  if(motion>.1){resting='';$('interactionState').textContent='';}
 }else driveSpeed=0;
 $('speed').textContent=Math.round(Math.abs(driveSpeed)*.22)+' км/ч';
 if(snap.home){const room=items[snap.home.item];camera={x:room.w/2,y:room.h/2,z:Math.min((screen.w-70)/(room.w+1),Math.max(110,screen.h-125)/(room.h+1))};}
 else {const z=Math.max(.62,Math.min(1.15,screen.h/510));const follow=1-Math.exp(-dt*9);camera.x+=(local.x-camera.x)*follow;camera.y+=(local.y-camera.y)*follow;camera.z=z;}
 ctx.save();ctx.translate(screen.w/2,screen.h/2);ctx.scale(camera.z,camera.z);ctx.translate(-camera.x,-camera.y);if(snap.home)drawHome();else drawCity();ctx.restore();if(!snap.home)drawMini();
 if(!editing){let hint=snap.home?'✋ — взаимодействие с мебелью · ⌂ — обустройство':'Исследуйте район · ▣ — работа · 🛒 — покупки';if(!snap.home&&snap.state.job)hint='Доставьте посылку к розовому маркеру';if(snap.self.driving)hint='Джойстик — руль · ГАЗ / НАЗАД · тормоз';if(!snap.home&&distance(local,[900,390])<125)hint='✋ — войти в автосалон';if(!snap.home&&distance(local,[320,925])<125)hint='✋ — магазин мебели';if(!snap.home&&distance(local,catalog.map.depot)<100)hint='✋ — получить посылку на почте';if(!snap.self.driving&&goal)hint=goal.label+' · '+Math.round(distance(local,goal.point))+' м';$('hint').textContent=hint;}
}
canvas.onpointerdown=e=>{if(!editing||sheetOpen)return;const pos=screenToWorld(e.clientX,e.clientY);const hit=[...draft].reverse().find(p=>{const [w,h]=dims(furnitureItem(p.id),p.rotation);return pos.x>=p.x&&pos.y>=p.y&&pos.x<p.x+w&&pos.y<p.y+h;});if(hit){selected=hit.id;drag={id:hit.id,dx:pos.x-hit.x,dy:pos.y-hit.y};canvas.setPointerCapture(e.pointerId);}else selected=null;};
canvas.onpointermove=e=>{if(!drag||!editing)return;const pos=screenToWorld(e.clientX,e.clientY),p=draft.find(p=>p.id===drag.id);if(p){p.x=Math.round(pos.x-drag.dx);p.y=Math.round(pos.y-drag.dy);}};canvas.onpointerup=canvas.onpointercancel=()=>{drag=null;};
async function connect(){try{denied=false;$('spinner').hidden=false;$('retry').hidden=true;$('loadingMessage').textContent='Подключаемся к городу…';catalog=await api('catalog');items=Object.fromEntries(catalog.items.map(i=>[i.id,i]));accept(await api('state'),true);ready=true;cityBackdrop=null;camera.x=local.x;camera.y=local.y;$('overlay').style.display='none';toast('Джойстик слева — движение · ✋ справа — действие');}catch(e){$('loadingMessage').textContent=e.message;$('spinner').hidden=true;$('retry').hidden=false;}}
$('retry').onclick=connect;
setInterval(()=>{if(!ready||busy||acting||polling||document.hidden||editing)return;const active=motion>.1||Math.hypot(input.x,input.y)>.1;
 if(performance.now()-lastPoll<(active?250:1200))return;lastPoll=performance.now();polling=true;
 pending=movement().catch(e=>{$('status').textContent='● Связь потеряна';$('status').style.color='#ecb277';if(!denied)toast(e.message);}).finally(()=>polling=false);
},100);
requestAnimationFrame(render);connect();
})();
