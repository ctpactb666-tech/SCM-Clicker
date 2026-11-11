'use strict';
(() => {
const $ = id => document.getElementById(id), canvas=$('game'), ctx=canvas.getContext('2d'), mini=$('mini').getContext('2d');
const tg=window.Telegram?.WebApp; tg?.ready(); tg?.expand(); tg?.disableVerticalSwipes?.();
let catalog, items={}, snap=null, local={x:900,y:1080,angle:0}, camera={x:0,y:0,z:1}, screen={w:0,h:0}, editing=false, draft=[], selected=null, editVersion=0;
let ready=false, busy=false, acting=false, pending=Promise.resolve(), last=0, sheetOpen=false, goal=null, shopTab='home', resting='', syncAt=0, input={x:0,y:0}, keys={}, drag=null, lastPoll=0, denied=false;
const fmt=n=>Number(n).toLocaleString('ru-RU'), distance=(a,b)=>Math.hypot(a.x-b[0],a.y-b[1]), icon={home:'🏠',car:'🚘',furniture:'🛋'};
function toast(text){$('toast').textContent=text;$('toast').style.display='block';clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('toast').style.display='none',4000);}
function el(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;}
function button(text,fn,cls=''){const b=el('button',cls,text);b.onclick=fn;return b;}
function showSheet(title){stop();$('sheetTitle').textContent=title;$('sheetBody').replaceChildren();$('sheet').style.display='block';sheetOpen=true;return $('sheetBody');}
function closeSheet(){$('sheet').style.display='none';sheetOpen=false;}
function stop(){input={x:0,y:0};keys={};$('stick').style.transform='';resting='';}
function ask(title,text,fn,label='Купить'){stop();$('confirmTitle').textContent=title;$('confirmText').textContent=text;$('confirmBuy').textContent=label;$('confirm').style.display='flex';$('confirmBuy').onclick=async()=>{$('confirm').style.display='none';await fn();};}
$('confirmCancel').onclick=()=>$('confirm').style.display='none';$('closeSheet').onclick=closeSheet;
async function api(path,data){
 const res=await fetch('/api/city/'+path,{method:data?'POST':'GET',headers:{'X-Telegram-Init-Data':tg?.initData||'','Content-Type':'application/json'},body:data?JSON.stringify(data):undefined,signal:AbortSignal.timeout(12000)});
 let value;try{value=await res.json();}catch{throw Error('Сервер недоступен. Повторите подключение.');}
 if(!res.ok){if(res.status===401||res.status===403){denied=true;ready=false;stop();$('overlay').style.display='grid';$('spinner').hidden=true;$('loadingMessage').textContent=value.error||'Доступ закрыт';$('retry').hidden=false;}const e=Error(value.error||'Ошибка сервера');e.status=res.status;throw e;}return value;
}
function accept(value,force=false){
 const sceneChanged=snap&&value.self.scene!==snap.self.scene;
 const tolerance=value.self.scene==='city'?45:.5;
 if(!snap||sceneChanged||force||Math.hypot(local.x-value.self.x,local.y-value.self.y)>tolerance)local={x:value.self.x,y:value.self.y,angle:value.self.angle};
 snap=value;syncAt=performance.now();$('balance').textContent=fmt(value.balance)+' Е';$('level').textContent='УРОВЕНЬ '+value.level+' · '+value.state.xp+' ОПЫТА';
 $('status').textContent='● Онлайн · рядом '+value.peers.length;$('status').style.color='#73e0c6';
 $('location').textContent=value.home?items[value.home.item].name.toUpperCase():'ЛИПОВЫЙ РАЙОН · SCM CITY';
 $('mini').style.display=value.home?'none':'block';$('interact').firstChild.textContent=value.home?'✋':value.self.driving?'🚘':'✋';
 if(sceneChanged){stop();closeSheet();goal=null;}
}
async function movement(){if(!snap||editing)return;const data={action:'move',x:local.x,y:local.y,angle:local.angle};const value=await api('action',data);accept(value);}
async function send(action,data={},force=false){
 if(acting||!ready)return null;acting=true;stop();await pending.catch(()=>{});busy=true;
 const request={action,...data,request_key:crypto.randomUUID().replaceAll('-','')};
 try{
  if(!editing)await movement();
  let value;try{value=await api('action',request);}catch(e){if(e.status)throw e;value=await api('action',request);}
  accept(value,force);tg?.HapticFeedback?.impactOccurred('light');return value;
 }catch(e){toast(e.message);return null;}finally{busy=false;acting=false;}
}
function card(item,subtitle){const c=el('div','card'),a=el('div','art',icon[item.kind]||'▣');c.append(a,el('h3','',item.name),el('p','',subtitle||''));return c;}
function shop(tab=shopTab){
 shopTab=tab;const root=showSheet('Магазин города'),tabs=el('div','tabs');for(const [kind,label]of [['home','Квартиры'],['car','Машины'],['furniture','Мебель']])tabs.append(button(label,()=>shop(kind),kind===tab?'selected':''));root.append(tabs,el('p','note','Все покупки — за ебалы с общего баланса SCM. Перед списанием появится подтверждение.'));
 for(const item of catalog.items.filter(i=>i.kind===tab)){
  const owned=item.kind==='home'?!!snap.state.homes[item.id]:item.kind==='car'?snap.state.cars.includes(item.id):false;
  const desc=item.kind==='home'?`${item.w} × ${item.h} клеток · гараж на ${item.slots} машины`:item.kind==='car'?`Скорость ${item.speed} · личный транспорт`:`${item.w} × ${item.h} · ${item.small?'для стола или полки':item.rug?'можно под мебель':'поворот и расстановка'}`;
  const c=card(item,desc),r=el('div','row');r.append(el('span','price',fmt(item.price)+' Е'));
  const b=button(owned?'Куплено':'Купить',()=>ask(item.name,`Купить за ${fmt(item.price)} ебалов? Сейчас на балансе ${fmt(snap.balance)} Е.`,async()=>{if(await send('buy',{item:item.id})){toast('Покупка сохранена');shop(tab);}},'Купить за '+fmt(item.price)+' Е'),'primary');b.disabled=owned||snap.balance<item.price;r.append(b);c.append(r);root.append(c);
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
function help(){const root=showSheet('Добро пожаловать в SCM City');for(const [title,text]of [['Город','Передвигайтесь левым джойстиком. На компьютере — WASD или стрелки, E — действие. Стены и дома нельзя проходить насквозь.'],['Своя жизнь','Покупайте квартиры, машины и мебель за ебалы. Баланс общий с SCM Bot. Все покупки подтверждаются и сохраняются на сервере.'],['Обустройство','Войдите в квартиру → Квартиры → Обустройство. Добавляйте предметы со склада, перетаскивайте по клеткам, поворачивайте. Зелёная подсветка — свободное место, красная — препятствие. Книги и вазы ставьте на стол или полку.'],['Гости','Разрешите гостей в настройках квартиры. Другие игроки найдут её в разделе «В гости». Менять чужую обстановку нельзя.'],['Работа и прокачка','На почте берите доставку. За выполнение начисляются ебалы и опыт. Каждые 100 опыта — новый уровень.'],['Тестовая версия','Это закрытая альфа. В ней есть небольшой район, личное имущество и совместное присутствие. Банды, полиция, торговля между игроками и бизнесы ещё не реализованы.']]){const c=el('div','card');c.append(el('h3','',title),el('p','',text));root.append(c);}}
function decorate(id){const room=snap.state.homes[id],root=showSheet('Обои и пол');let wall=room.wall,floor=room.floor;
 const controls=(title,colors,key)=>{root.append(el('p','note',title));const line=el('div','swatches');colors.forEach((color,i)=>{const b=button('',()=>{if(key==='wall')wall=i;else floor=i;for(const n of line.children)n.classList.remove('selected');b.classList.add('selected');},'swatch'+((key==='wall'?wall:floor)===i?' selected':''));b.style.background=color;b.setAttribute('aria-label',title+' '+(i+1));line.append(b);});root.append(line);};controls('Цвет стен',catalog.walls,'wall');controls('Напольное покрытие',catalog.floors,'floor');root.append(el('p','note','Смена отделки — 100 Е.'),button('Применить за 100 Е',()=>ask('Изменить отделку?','С общего баланса спишется 100 ебалов.',async()=>{if(await send('decorate',{item:id,wall,floor},true))closeSheet();},'Применить'),'primary'));
}
function beginEdit(){if(!snap.home||snap.home.owner!==snap.self.uid)return;stop();editing=true;draft=structuredClone(snap.home.layout);editVersion=snap.state.version;selected=null;closeSheet();$('editor').style.display='flex';$('nav').style.display='none';$('joystick').style.display='none';$('interact').style.display='none';$('hint').textContent='Выберите предмет и перетащите его по клеткам';}
function endEdit(){editing=false;selected=null;$('editor').style.display='none';$('nav').style.display='flex';$('joystick').style.display='block';$('interact').style.display='block';closeSheet();}
function inventory(){const root=showSheet('Мебель со склада'),used=new Set(Object.values(snap.state.homes).flatMap(r=>r.layout.map(p=>p.id)));for(const p of draft)used.add(p.id);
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
 if(snap.state.job&&distance(local,snap.state.job.target)<90){send('job_finish').then(v=>{if(v){goal=null;toast('+100 Е · +25 опыта');}});return;}
 if(distance(local,catalog.map.depot)<100){jobs();return;}
 for(const id of Object.keys(snap.state.homes)){if(distance(local,items[id].door)<130){send('enter',{item:id},true);return;}}
 if(snap.self.driving){send('drive',{item:''});return;}garage();
}
$('interact').onclick=interact;
const joy=$('joystick');let joyId=null;
function joystick(e){const r=joy.getBoundingClientRect(),radius=r.width/2,dx=e.clientX-r.left-radius,dy=e.clientY-r.top-radius,d=Math.hypot(dx,dy),factor=Math.min(1,(radius-24)/Math.max(d,1));input={x:dx/Math.max(radius-24,d),y:dy/Math.max(radius-24,d)};$('stick').style.left=(radius-22)+'px';$('stick').style.top=(radius-22)+'px';$('stick').style.transform=`translate(${dx*factor}px,${dy*factor}px)`;}
joy.onpointerdown=e=>{joyId=e.pointerId;joy.setPointerCapture(e.pointerId);joystick(e);};joy.onpointermove=e=>{if(e.pointerId===joyId)joystick(e);};joy.onpointerup=joy.onpointercancel=e=>{if(e.pointerId===joyId){joyId=null;input={x:0,y:0};$('stick').style.transform='';}};
window.addEventListener('keydown',e=>{if(sheetOpen)return;keys[e.key.toLowerCase()]=true;if(['ArrowUp','ArrowDown','ArrowLeft','ArrowRight',' '].includes(e.key))e.preventDefault();if(e.key.toLowerCase()==='e'&&!e.repeat)interact();});window.addEventListener('keyup',e=>{keys[e.key.toLowerCase()]=false;});window.addEventListener('blur',stop);document.addEventListener('visibilitychange',stop);
function resize(){const dpr=Math.min(2,devicePixelRatio||1);screen={w:innerWidth,h:innerHeight};canvas.width=innerWidth*dpr;canvas.height=innerHeight*dpr;ctx.setTransform(dpr,0,0,dpr,0,0);ctx.imageSmoothingEnabled=false;}
window.addEventListener('resize',resize);resize();
function rect(x,y,w,h,color){ctx.fillStyle=color;ctx.fillRect(x,y,w,h);}
function round(x,y,w,h,r,color){ctx.fillStyle=color;ctx.beginPath();ctx.roundRect(x,y,w,h,r);ctx.fill();}
function label(text,x,y,color='#e9e9fa',size=12){ctx.font=`700 ${size}px system-ui`;ctx.textAlign='center';ctx.fillStyle=color;ctx.fillText(text,x,y);}
function glow(x,y,r,color){const g=ctx.createRadialGradient(x,y,0,x,y,r);g.addColorStop(0,color);g.addColorStop(1,'transparent');ctx.fillStyle=g;ctx.fillRect(x-r,y-r,r*2,r*2);}
function worldToScreen(x,y){return{x:(x-camera.x)*camera.z+screen.w/2,y:(y-camera.y)*camera.z+screen.h/2};}
function screenToWorld(x,y){return{x:(x-screen.w/2)/camera.z+camera.x,y:(y-screen.h/2)/camera.z+camera.y};}
function building(b,index){
 rect(b.x+14,b.y+18,b.w,b.h,'#0007');rect(b.x-14,b.y-14,b.w+28,b.h+28,'#47475b');rect(b.x-12,b.y-12,b.w+24,b.h+24,'#777183');rect(b.x-9,b.y-9,b.w+18,b.h+18,'#373b4e');rect(b.x,b.y,b.w,b.h,b.color);
 for(let y=b.y+10;y<b.y+b.h;y+=18){rect(b.x+3,y,b.w-6,1,'#ffffff06');for(let x=b.x+((y%36)?5:20);x<b.x+b.w;x+=36)rect(x,y,1,18,'#0002');}
 for(let x=b.x+28;x<b.x+b.w-20;x+=54){rect(x,b.y+b.h-16,24,12,'#171b2b');rect(x+2,b.y+b.h-14,9,8,index%2?'#f3c57f':'#b69bea');rect(x+13,b.y+b.h-14,9,8,'#d89960');glow(x+12,b.y+b.h+5,35,'#ffa85c18');}
 rect(b.x+25,b.y+25,65,45,'#252b3a');rect(b.x+29,b.y+29,57,37,'#414756');for(let x=0;x<4;x++)rect(b.x+33+x*12,b.y+31,3,32,'#252b3a');
 rect(b.x+b.w-85,b.y+35,52,35,'#272b3b');rect(b.x+b.w-82,b.y+38,46,29,'#555569');
 const mid=b.x+b.w/2;rect(mid-26,b.y+b.h-26,52,26,'#191d29');rect(mid-23,b.y+b.h-23,46,23,'#684e48');rect(mid+15,b.y+b.h-14,3,3,'#f0c48b');
 const textColor=index===1?'#76e4ce':index===4?'#ef83ce':'#f4d5a1';round(mid-104,b.y+b.h-68,208,28,4,'#141827');label(b.name,mid,b.y+b.h-49,textColor,12);
 if(index===1||index===4)glow(mid,b.y+b.h-50,100,index===1?'#33e3c512':'#ea53bb18');
}
function tree(x,y,s=1){ctx.save();ctx.translate(x,y);ctx.scale(s,s);rect(5,6,9,12,'#0005');rect(-3,-2,6,19,'#5a4940');for(const [a,b,r,c]of [[0,-13,20,'#1b4d48'],[-10,-8,15,'#275b4d'],[9,-15,15,'#2d6355'],[0,-22,12,'#42775e']]){ctx.fillStyle=c;ctx.beginPath();ctx.arc(a,b,r,0,Math.PI*2);ctx.fill();}ctx.restore();}
function lamp(x,y){glow(x,y,65,'#efb65c20');rect(x-2,y-24,4,28,'#171e2d');round(x-7,y-29,14,8,2,'#f8cf8a');rect(x-9,y+2,18,5,'#171d29');}
function car(x,y,angle,color,own=false){ctx.save();ctx.translate(x,y);ctx.rotate(angle+Math.PI/2);round(-17,-25,38,58,7,'#0005');for(const side of [-1,1]){rect(side*16-3,-16,6,12,'#10131c');rect(side*16-3,14,6,12,'#10131c');}round(-16,-29,32,58,6,color);round(-12,-10,24,29,5,'#142b3d');rect(-11,-9,22,7,'#81b1c6');rect(-11,14,22,5,'#3e6d82');rect(-13,-27,8,4,'#fff8c8');rect(5,-27,8,4,'#fff8c8');rect(-13,24,7,4,'#ff637f');rect(6,24,7,4,'#ff637f');if(own){rect(-2,-26,4,14,'#ffffff55');glow(0,-35,35,'#ffffcb15');}ctx.restore();}
function human(p,own){if(p.driving){car(p.x,p.y,p.angle,items[p.driving].color,own);}else{
 ctx.save();ctx.translate(p.x,p.y);ctx.fillStyle='#0005';ctx.beginPath();ctx.ellipse(2,8,11,6,0,0,Math.PI*2);ctx.fill();ctx.rotate(p.angle+Math.PI/2);rect(-7,2,5,10,'#182139');rect(2,2,5,10,'#182139');round(-9,-7,18,15,4,own?'#62c8c3':'#b083ca');rect(-12,-4,4,10,'#d1a38e');rect(8,-4,4,10,'#d1a38e');round(-6,-13,12,12,4,'#d9ad93');round(-7,-14,14,6,2,'#222033');ctx.restore();}
 const lift=p.driving?43:29;ctx.font='bold 11px system-ui';const width=ctx.measureText(p.name).width+14;round(p.x-width/2,p.y-lift-15,width,17,4,'#131929df');label(p.name,p.x,p.y-lift-3,own?'#a8ffee':'#eeeeff',11);rect(p.x-14,p.y-lift+4,28,3,own?'#73e0c6':'#ab7dcb');
}
function marker(point,text,color='#74ebd0'){const pulse=1+Math.sin(performance.now()/230)*.12;ctx.strokeStyle=color;ctx.lineWidth=2;ctx.beginPath();ctx.arc(point[0],point[1],20*pulse,0,Math.PI*2);ctx.stroke();glow(point[0],point[1],45,color+'30');label(text,point[0],point[1]-31,color,11);}
function drawCity(){
 rect(0,0,catalog.map.w,catalog.map.h,'#313a4c');
 for(let x=0;x<1800;x+=26)for(let y=0;y<1400;y+=26){rect(x,y,25,25,'#ffffff03');rect(x,y,1,25,'#171e2a33');}
 for(const y of [465,985]){rect(0,y-65,1800,130,'#202737');rect(0,y-68,1800,3,'#82818c');rect(0,y+65,1800,3,'#82818c');for(let x=15;x<1800;x+=60){rect(x,y-2,29,3,'#c4bfa26b');}for(const x of [610,1190])for(let i=0;i<7;i++)rect(x-56+i*17,y-63,10,29,'#adacc078');}
 for(const x of [610,1190]){rect(x-55,0,110,1400,'#202737');rect(x-59,0,4,1400,'#92909c');rect(x+55,0,4,1400,'#92909c');for(let y=10;y<1400;y+=60)if(Math.abs(y-465)>80&&Math.abs(y-985)>80)rect(x-1,y,3,29,'#c4bfa26b');}
 for(const b of catalog.map.buildings)building(b,catalog.map.buildings.indexOf(b));
 for(let x=150;x<1700;x+=170){tree(x,35,.8);if(x<600||x>1200)tree(x,1360,1);}
 for(const x of [72,570,1150,1720])for(const y of [390,905,1070]){tree(x,y,.85);lamp(x+29,y+10);}
 for(const x of [730,805,880,955,1030]){rect(x,1160,55,100,'#40485a');rect(x+1,1160,2,100,'#a7a5b680');rect(x+1,1258,54,2,'#a7a5b680');}
 car(755,1210,-Math.PI/2,'#6b7b92');car(980,1210,-Math.PI/2,'#c1a26a');
 marker(catalog.map.depot,'ПОЧТА · РАБОТА','#f1c784');
 for(const home of Object.keys(snap.state.homes))marker(items[home].door,'⌂ '+items[home].name);
 const job=snap.state.job;if(job)marker(job.target,'ДОСТАВКА','#e78ac7');if(goal)marker(goal.point,goal.label);
 const people=[...snap.peers,{...snap.self,...local}].sort((a,b)=>a.y-b.y);for(const p of people)human(p,p.uid===snap.self.uid);
 if(goal){ctx.setLineDash([7,12]);ctx.strokeStyle='#70dfc86b';ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(local.x,local.y);ctx.lineTo(...goal.point);ctx.stroke();ctx.setLineDash([]);}
}
function furniture(p,item){const [w,h]=dims(item,p.rotation);ctx.save();ctx.translate(p.x,p.y);ctx.scale(w,h);rect(.06,.07,.98,1,'#0004');round(.02,.02,.96,.96,.12,item.color);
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
 }else for(const p of [...snap.peers,{...snap.self,...local}]){ctx.save();ctx.translate(p.x,p.y);ctx.scale(.035,.035);human({...p,x:0,y:0},p.uid===snap.self.uid);ctx.restore();}
}
function free(x,y){if(!snap.home){if(x<20||y<20||x>catalog.map.w-20||y>catalog.map.h-20)return false;return!catalog.map.buildings.some(b=>x>b.x-14&&x<b.x+b.w+14&&y>b.y-14&&y<b.y+b.h+14);}
 const home=items[snap.home.item];if(x<.25||y<.25||x>home.w-.25||y>home.h-.25)return false;for(const p of snap.home.layout){const item=furnitureItem(p.id);if(item.rug||item.small)continue;const [w,h]=dims(item,p.rotation);if(x>p.x-.16&&x<p.x+w+.16&&y>p.y-.16&&y<p.y+h+.16)return false;}return true;}
function drawMini(){mini.clearRect(0,0,280,220);mini.fillStyle='#141c2a';mini.fillRect(0,0,280,220);const sx=280/1800,sy=220/1400;mini.fillStyle='#62657a';for(const b of catalog.map.buildings)mini.fillRect(b.x*sx,b.y*sy,b.w*sx,b.h*sy);for(const p of snap.peers){mini.fillStyle='#bd86d0';mini.fillRect(p.x*sx-2,p.y*sy-2,4,4);}const mark=(point,color)=>{mini.fillStyle=color;mini.beginPath();mini.arc(point[0]*sx,point[1]*sy,4,0,Math.PI*2);mini.fill();};mark([local.x,local.y],'#83f2d6');if(goal)mark(goal.point,'#f0c878');if(snap.state.job)mark(snap.state.job.target,'#ed88bd');}
function render(now){requestAnimationFrame(render);const dt=Math.min(.04,(now-(last||now))/1000);last=now;ctx.setTransform(canvas.width/screen.w,0,0,canvas.height/screen.h,0,0);rect(0,0,screen.w,screen.h,'#141a2a');if(!ready||!snap)return;
 if(!editing&&!sheetOpen&&!busy&&$('confirm').style.display!=='flex'&&!document.hidden){let x=input.x+((keys.d||keys.arrowright)?1:0)-((keys.a||keys.arrowleft)?1:0),y=input.y+((keys.s||keys.arrowdown)?1:0)-((keys.w||keys.arrowup)?1:0),n=Math.hypot(x,y);if(n>.05&&performance.now()-syncAt<4000){n=Math.max(1,n);x/=n;y/=n;const speed=snap.home?3.5:snap.self.driving?items[snap.self.driving].speed:130;const nx=local.x+x*speed*dt,ny=local.y+y*speed*dt;if(free(nx,local.y))local.x=nx;if(free(local.x,ny))local.y=ny;local.angle=Math.atan2(y,x);resting='';$('interactionState').textContent='';}}
 if(snap.home){const room=items[snap.home.item];camera={x:room.w/2,y:room.h/2,z:Math.min((screen.w-70)/(room.w+1),(screen.h-150)/(room.h+1))};}
 else camera={x:local.x,y:local.y,z:screen.w<600?.8:1.05};
 ctx.save();ctx.translate(screen.w/2,screen.h/2);ctx.scale(camera.z,camera.z);ctx.translate(-camera.x,-camera.y);if(snap.home)drawHome();else drawCity();ctx.restore();if(!snap.home)drawMini();
 if(!editing){let hint=snap.home?'✋ — взаимодействие с мебелью · ⌂ — обустройство':'Исследуйте район · ▣ — работа · 🛒 — покупки';if(!snap.home&&snap.state.job)hint='Доставьте посылку к розовому маркеру';if(!snap.home&&distance(local,catalog.map.depot)<100)hint='✋ — получить посылку на почте';if(goal)hint=goal.label+' · '+Math.round(distance(local,goal.point))+' м';$('hint').textContent=hint;}
}
canvas.onpointerdown=e=>{if(!editing||sheetOpen)return;const pos=screenToWorld(e.clientX,e.clientY);const hit=[...draft].reverse().find(p=>{const [w,h]=dims(furnitureItem(p.id),p.rotation);return pos.x>=p.x&&pos.y>=p.y&&pos.x<p.x+w&&pos.y<p.y+h;});if(hit){selected=hit.id;drag={id:hit.id,dx:pos.x-hit.x,dy:pos.y-hit.y};canvas.setPointerCapture(e.pointerId);}else selected=null;};
canvas.onpointermove=e=>{if(!drag||!editing)return;const pos=screenToWorld(e.clientX,e.clientY),p=draft.find(p=>p.id===drag.id);if(p){p.x=Math.round(pos.x-drag.dx);p.y=Math.round(pos.y-drag.dy);}};canvas.onpointerup=canvas.onpointercancel=()=>{drag=null;};
async function connect(){try{denied=false;$('spinner').hidden=false;$('retry').hidden=true;$('loadingMessage').textContent='Подключаемся к городу…';catalog=await api('catalog');items=Object.fromEntries(catalog.items.map(i=>[i.id,i]));accept(await api('state'),true);ready=true;$('overlay').style.display='none';if(!sessionStorage.getItem('cityIntro')){help();sessionStorage.setItem('cityIntro','1');}}catch(e){$('loadingMessage').textContent=e.message;$('spinner').hidden=true;$('retry').hidden=false;}}
$('retry').onclick=connect;
setInterval(()=>{if(!ready||busy||acting||document.hidden||editing)return;if(performance.now()-lastPoll<(snap.peers.length?900:1500))return;lastPoll=performance.now();busy=true;pending=movement().catch(e=>{$('status').textContent='● Связь потеряна';$('status').style.color='#ecb277';if(!denied)toast(e.message);}).finally(()=>busy=false);},250);
requestAnimationFrame(render);connect();
})();
