const {chromium}=require('playwright');
const fs=require('fs'),assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.SCM_BROWSER_EXECUTABLE||undefined});
 const page=await browser.newPage({viewport:{width:932,height:430}}),errors=[];page.on('pageerror',e=>errors.push(String(e)));
 let balance=2157569,inDeal=false,remaining=30,own=null,fail=false,actions=[],version=1,pot=75,handId=1,full=false,boardCards=[],lastResult=null,nextDealAt=0;
 function table(){return {id:1,name:'Первый стол',version,small:25,big:50,min_buy:1000,max_buy:5000,own_seat:own,button:0,turn_seconds:30,server_time:Date.now()/1000,next_deal:nextDealAt,
  seats:Array.from({length:9},(_,i)=>i===own?{seat:i,name:'Иван Амен',stack:inDeal?975:1000,self:true,cards:inDeal?['As','Kh']:[],card_count:inDeal?2:0,playing:inDeal,folded:false,bet:25,action:'Малый блайнд'}:(((i===1&&inDeal)||full)?{seat:i,name:i===1?'Мария · длинное игровое имя SCM':'Игрок '+(i+1),stack:950,self:false,cards:[],card_count:2,playing:true,folded:false,bet:50,action:'Большой блайнд'}:null)),
  hand:own!==null&&inDeal?{id:handId,stage:boardCards.length?'flop':'preflop',board:boardCards,pot,turn:own,deadline:Date.now()/1000+remaining,small_seat:0,big_seat:1}:null,
  own_combination:own!==null&&inDeal?{hand_id:handId,rank:boardCards.length?1:0,name:boardCards.length?'Пара':'Старшая карта',score:boardCards.length?[1,13,14,7,2]:[0,14],cards:['As','Kh',...boardCards],available:['As','Kh',...boardCards],complete:boardCards.length>=3}:null,
  legal:own!==null&&inDeal?{call:25,check:false,can_raise:true,min_to:100,max_to:1000,round_bet:25}:null,last_result:lastResult,history:[]}}
 const state=()=>{
  const first=table(),empty=Array(9).fill(null);
  return {balance,own_table:own!==null?1:null,is_super:true,tables:[
    first,{...first,id:2,name:'Классика',small:100,big:200,min_buy:4000,max_buy:20000,own_seat:null,seats:empty,hand:null,legal:null},
    {...first,id:3,name:'Высокий стол',small:500,big:1000,min_buy:20000,max_buy:100000,own_seat:null,seats:empty,hand:null,legal:null}
  ]}
};
 await page.addInitScript(()=>window.Telegram={WebApp:{initData:'signed-poker-test',initDataUnsafe:{user:{id:21}},ready(){},expand(){window.__pokerForcedExpand=true},BackButton:{show(){},onClick(cb){this.handler=cb}},setHeaderColor(){},setBackgroundColor(){}}});
 await page.route('https://telegram.org/**',r=>r.fulfill({body:''}));
 await page.route('https://poker.test/**',async r=>{
  const u=new URL(r.request().url());
  if(u.pathname==='/assets/city/portal.js')return r.fulfill({contentType:'application/javascript',body:fs.readFileSync('assets/city/portal.js','utf8')});
  if(u.pathname==='/favicon.ico')return r.fulfill({status:204,body:''});
  if(u.pathname==='/poker')return r.fulfill({contentType:'text/html',body:fs.readFileSync('poker.html','utf8')});
  if(u.pathname==='/poker-theme/people.webp')return r.fulfill({contentType:'image/webp',body:fs.readFileSync('poker-people-v2.webp')});
  if(u.pathname==='/poker-theme/room.webp')return r.fulfill({contentType:'image/webp',body:fs.readFileSync('poker-room-v2.webp')});
  if(u.pathname==='/casino')return r.fulfill({contentType:'text/html',body:'<h1>SCM Казино</h1>'});
  assert.equal(r.request().headers()['x-telegram-init-data'],'signed-poker-test');
  if(u.pathname==='/api/poker/state')return fail?r.fulfill({status:403,json:{error:'Откройте SCM Bot'}}):r.fulfill({json:state()});
  if(u.pathname==='/api/poker/action'){
   const d=r.request().postDataJSON();actions.push(d);
   if(d.action==='join'){assert.equal(d.amount,1000);own=d.seat;balance-=d.amount;version++}
   if(d.action==='call'){pot=100;version++}
   if(d.action==='raise'||d.action==='allin')version++;
   if(d.action==='leave'){own=null;balance+=975;version++}
   return r.fulfill({json:state()});
  }
  if(u.pathname==='/api/poker/admin')return r.fulfill({json:{ok:true}});
  return r.fulfill({status:404});
 });
 await page.goto('https://poker.test/poker?source=telegram#tgWebAppData=test');
 await page.waitForFunction(()=>document.getElementById('lobby').open);
 assert.match(await page.locator('#lobby').innerText(),/2 до 9/);
 assert.equal(await page.evaluate(()=>window.__pokerForcedExpand===true),false,'Poker must not force-expand the Telegram Mini App');
 assert.equal(await page.locator('link[rel=preload][href*="people.webp"]').count(),0,'No character artwork should be preloaded');
 assert.equal(await page.locator('.table-choice').count(),3,'All live poker tables must be shown');
 for(const size of [{width:320,height:568},{width:360,height:740},{width:390,height:844},{width:430,height:932},{width:932,height:430}]){
  await page.setViewportSize(size);
  await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
  const view=await page.locator('#lobby').evaluate(el=>{
    const rect=el.getBoundingClientRect(),matrix=new DOMMatrix(getComputedStyle(el).transform);
    return {rect:rect.toJSON(),matrix:{a:matrix.a,b:matrix.b,c:matrix.c,d:matrix.d},
      screen:{w:innerWidth,h:innerHeight},scrollable:el.scrollHeight>el.clientHeight}
  });
  assert.ok(view.rect.left>=-1&&view.rect.right<=size.width+1&&view.rect.top>=-1&&view.rect.bottom<=size.height+1,
    'Lobby extends beyond screen: '+JSON.stringify({size,view}));
  assert.ok(Math.abs(view.matrix.a-1)<.01&&Math.abs(view.matrix.d-1)<.01&&Math.abs(view.matrix.b)<.01&&Math.abs(view.matrix.c)<.01,
    'Lobby must remain upright, even while game table rotates: '+JSON.stringify({size,view}));
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true,
    'Lobby causes horizontal overflow at '+size.width+'px');
  const fullScreen=await page.locator('#lobby').evaluate(el=>{
    const r=el.getBoundingClientRect(),choices=[...el.querySelectorAll('.table-choice')],listing=el.querySelector('#tableList'),viewport={width:innerWidth,height:innerHeight};
    return {r:r.toJSON(),viewport,scrollY:el.scrollHeight-el.clientHeight,
      tableScroll:listing.scrollHeight-listing.clientHeight,
      visible:choices.map(c=>{
        const box=c.getBoundingClientRect(),label=c.querySelector('.lobby-table-cta').getBoundingClientRect();
        return {top:box.top,bottom:box.bottom,ctaTop:label.top,ctaBottom:label.bottom,name:c.querySelector('.lobby-table-title strong').textContent}
      })}
  });
  assert.ok(Math.abs(fullScreen.r.left)<1&&Math.abs(fullScreen.r.top)<1&&
    Math.abs(fullScreen.r.width-size.width)<1&&Math.abs(fullScreen.r.height-size.height)<1,
    'Poker lobby must cover the entire Telegram webview: '+JSON.stringify({size,fullScreen}));
  assert.ok(fullScreen.scrollY<=1&&fullScreen.tableScroll<=1,
    'The default three poker tables must fit without scrolling: '+JSON.stringify({size,fullScreen}));
  assert.equal(fullScreen.visible.length,3);
  for(const table of fullScreen.visible)assert.ok(table.top>=0&&table.bottom<=size.height+1&&
    table.ctaTop>=table.top&&table.ctaBottom<=table.bottom+1,
    'Table choice/CTA clipped: '+JSON.stringify({size,table,fullScreen}));
  assert.match(await page.locator('.table-choice').first().innerText(),/Блайнды/);
  assert.match(await page.locator('.table-choice').first().innerText(),/Свободных мест/);
  assert.match(await page.locator('.table-choice').nth(1).innerText(),/Классика/);
  assert.match(await page.locator('.table-choice').nth(2).innerText(),/Высокий стол/);
  if(size.width===390)await page.screenshot({path:'/tmp/scm-poker-upright-lobby-mobile.png',fullPage:true});
 }
 await page.locator('.table-choice').first().click();
 await page.setViewportSize({width:390,height:844});
 await page.locator('.seat[data-seat="0"] button').click();
 assert.equal(await page.locator('#joinPanel').isVisible(),true);
 const joinPlacement=await page.locator('#joinPanel').evaluate(el=>{
  const scene=document.querySelector('#gameScene'),matrix=new DOMMatrix(getComputedStyle(scene).transform);
  return {parent:el.parentElement.id,modal:el.matches(':modal'),rotated:Math.abs(matrix.b)>.9&&Math.abs(matrix.c)>.9};
 });
 assert.equal(joinPlacement.parent,'gameScene','Buy-in must inherit table rotation');
 assert.equal(joinPlacement.modal,false,'Buy-in must not detach from the rotated scene');
 assert.equal(joinPlacement.rotated,true,'Buy-in must be landscape-oriented on a portrait phone');
 for(const size of [{width:320,height:568},{width:360,height:740},{width:390,height:844},{width:430,height:932},{width:932,height:430}]){
  await page.setViewportSize(size);
  await page.evaluate(()=>{fitScene();return new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))});
  const layout=await page.locator('#joinPanel').evaluate(el=>{
   const rect=el.getBoundingClientRect(),field=el.querySelector('#buyin').getBoundingClientRect(),
     confirm=el.querySelector('#joinConfirm').getBoundingClientRect();
   const m=new DOMMatrix(getComputedStyle(el.parentElement).transform);
   return {rect:rect.toJSON(),field:field.toJSON(),confirm:confirm.toJSON(),
     rotated:Math.abs(m.b)>.9,extraScroll:el.scrollHeight-el.clientHeight,
     viewport:{width:innerWidth,height:innerHeight}};
  });
  assert.ok(layout.rect.left>=-1&&layout.rect.right<=size.width+1&&
    layout.rect.top>=-1&&layout.rect.bottom<=size.height+1,
    'Buy-in card extends past screen: '+JSON.stringify({size,layout}));
  assert.ok(layout.field.top>=layout.rect.top&&layout.field.bottom<=layout.rect.bottom&&
    layout.confirm.top>=layout.rect.top&&layout.confirm.bottom<=layout.rect.bottom,
    'Stake input and seat button must be fully visible together: '+JSON.stringify({size,layout}));
  assert.ok(layout.extraScroll<=1,'Buy-in form must fit without scrolling: '+JSON.stringify({size,layout}));
  assert.equal(layout.rotated,size.height>size.width,
    'Buy-in form orientation must match the poker table: '+JSON.stringify({size,layout}));
  assert.equal(await page.locator('#joinConfirm').isVisible(),true);
 }
 await page.setViewportSize({width:390,height:844});
 await page.locator('#joinMax').click();
 assert.equal(await page.locator('#buyin').inputValue(),'5000','Max must respect the table limit');
 await page.locator('#joinMin').click();
 assert.equal(await page.locator('#buyin').inputValue(),'1000','Min must respect the table minimum');
 await page.screenshot({path:'/tmp/scm-poker-landscape-buyin-mobile.png',fullPage:true});
 await page.setViewportSize({width:932,height:430});
 assert.equal(await page.locator('#buyin').inputValue(),'1000');
 await page.locator('#joinConfirm').click();
 await page.waitForFunction(()=>document.body.classList.contains('playing'));
 assert.equal(await page.locator('#fold').isVisible(),false);
 assert.equal(await page.locator('#raiseRange').count(),0,'The redundant inline slider must be removed');
 assert.equal(await page.locator('.seat.mine .name').innerText(),'Иван Амен');
 assert.equal(await page.locator('.seat.mine .avatar').isVisible(),true,'2D chair marks player seat');
 assert.equal(await page.locator('.seat.mine .avatar').evaluate(el=>getComputedStyle(el).backgroundImage.includes('people.webp')),false,'No people/character sprites');
 assert.equal(await page.locator('#gameScene .dealer').isVisible(),false,'No decorative dealer character');
 await page.screenshot({path:'/tmp/scm-poker-waiting.png',fullPage:true});
 // Sound is enabled by default, user-controlled, and never plays while muted.
 await page.locator('#menu').click();
 assert.equal(await page.locator('#menu').getAttribute('aria-expanded'),'true');
 assert.equal(await page.locator('#menuDismiss').isVisible(),true);
 assert.equal(await page.locator('#menuPanel').evaluate(el=>el.matches(':modal')),false,'Menu is a dropdown, not a modal dialog');
 assert.equal(await page.locator('#menuPanel').evaluate(el=>el.parentElement.id),'gameScene','Menu must inherit the table rotation');
 for(const size of [{width:932,height:430},{width:390,height:844},{width:320,height:568},{width:360,height:740}]){
  await page.setViewportSize(size);
  await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
  const m=await page.locator('#menuPanel').evaluate(el=>{
   const r=el.getBoundingClientRect(),btn=document.querySelector('#menu'),scene=document.querySelector('#gameScene');
   const mat=new DOMMatrix(getComputedStyle(scene).transform);
   return {r:r.toJSON(),b:mat.b,c:mat.c,menuY:el.offsetTop,buttonY:btn.offsetTop+btn.offsetHeight,
     viewport:{w:innerWidth,h:innerHeight},scroll:el.scrollHeight-el.clientHeight};
  });
  assert.equal(Math.abs(m.b)>.9,size.height>size.width,'Poker menu must follow the felt rotation: '+JSON.stringify({size,m}));
  assert.ok(m.menuY>=m.buttonY-2,'Menu unfolds below button in landscape scene: '+JSON.stringify({size,m}));
  assert.ok(m.r.left>=-1&&m.r.right<=size.width+1&&m.r.top>=-1&&m.r.bottom<=size.height+1,
    'Menu must fit the complete screen: '+JSON.stringify({size,m}));
  assert.ok(m.scroll<=1,'All menu actions fit without scrolling: '+JSON.stringify({size,m}));
 }
 await page.setViewportSize({width:932,height:430});
 assert.equal(await page.locator('#soundToggle').getAttribute('aria-pressed'),'true');
 await page.locator('#soundToggle').click();
 assert.equal(await page.locator('#soundToggle').getAttribute('aria-pressed'),'false');
 assert.equal(await page.evaluate(()=>localStorage.getItem('scm_poker_sound_21')),'off');
 await page.locator('#soundToggle').click();
 assert.equal(await page.locator('#soundToggle').getAttribute('aria-pressed'),'true');
 await page.locator('#menuPanel .close').click();
 assert.equal(await page.locator('#menu').getAttribute('aria-expanded'),'false');
 await page.locator('#menu').click();
 await page.locator('#menuDismiss').click({position:{x:5,y:5}});
 assert.equal(await page.locator('#menuPanel').isVisible(),false,'Outside tap closes menu');
 await page.evaluate(()=>{
  window.__scmCardSoundStarts=0;
  const original=AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start=function(...args){
   window.__scmCardSoundStarts++;
   return original.apply(this,args);
  };
 });
 inDeal=true;version++;await page.evaluate(()=>refresh());
 await page.waitForFunction(()=>document.body.classList.contains('in-hand'));
 await page.waitForFunction(()=>window.__scmCardSoundStarts>=4);
 assert.equal(await page.locator('.seat.mine .hole .card').count(),2);
 const dealtSounds=await page.evaluate(()=>window.__scmCardSoundStarts);
 await page.evaluate(()=>refresh());
 assert.equal(await page.evaluate(()=>window.__scmCardSoundStarts),dealtSounds,'Polling must not replay dealt-card sound');
 assert.equal(await page.locator('.seat:not(.mine) .hole .card.back').count(),2);
 assert.match(await page.locator('#balance').innerText(),/2.156.569/);
 assert.equal(await page.locator('#call').isEnabled(),true);
 await page.locator('#call').click();await page.waitForFunction(()=>document.getElementById('pot').textContent.includes('100'));
 await page.locator('#allin').click();assert.equal(await page.locator('#betPanel').isVisible(),true);
 await page.locator('#betMaxButton').click();
 assert.equal(await page.locator('#betExact').inputValue(),'1000');
 assert.match(await page.locator('#betValue').innerText(),/ВА-БАНК/);
 assert.equal(actions.filter(a=>a.action==='allin').length,0);
 await page.locator('#betExact').fill('345');
 assert.match(await page.locator('#betConfirm').innerText(),/345/);
 await page.screenshot({path:'/tmp/scm-poker-bet-selector.png',fullPage:true});
 await page.locator('#betValue').click();await page.waitForFunction(()=>!document.getElementById('betPanel').open);
 assert.equal(actions.filter(a=>a.action==='raise').at(-1).amount,345);
 await page.locator('#allin').click();version++;await page.evaluate(()=>refresh());
 await page.waitForFunction(()=>document.getElementById('betConfirm').disabled);
 await page.locator('#betPanel .close').click();
 await page.locator('#allin').click();assert.equal(await page.locator('#betPanel').isVisible(),true);
 assert.equal(actions.filter(a=>a.action==='allin').length,0);
 await page.evaluate(async()=>{for(const url of ['/poker-theme/people.webp','/poker-theme/room.webp']){const image=new Image();image.src=url;await image.decode();if(!image.naturalWidth)throw new Error('Missing poker artwork')}});
 await page.locator('#betPanel .close').click();
 await page.locator('#raise').click();assert.equal(await page.locator('#betPanel').isVisible(),true,'Raise uses the same amount drawer');
 await page.locator('#betExact').fill('1');assert.equal(await page.locator('#betValue').isDisabled(),true,'Below-minimum stakes cannot be sent');
 await page.locator('#betPanel .close').click();
 await page.locator('#allin').click();await page.locator('#betMaxButton').click();await page.locator('#betValue').click();await page.waitForFunction(()=>!document.getElementById('betPanel').open);
 assert.equal(actions.filter(a=>a.action==='allin').length,1,'Only a confirmed maximum stake triggers all-in');
 await page.waitForFunction(()=>!polling&&!busy);
 full=true;boardCards=['7d','Kc','2d'];await page.evaluate(()=>refresh());
 await page.waitForFunction(()=>document.querySelectorAll('.seat:not(.empty)').length===9);
 assert.equal(await page.locator('#board .card.board-new').count(),3,'Flop cards must be shown one after another');
 assert.deepEqual(await page.locator('#board .card.board-new').evaluateAll(nodes=>nodes.map(n=>n.style.getPropertyValue('--deal-delay'))),['0ms','110ms','220ms']);
 assert.equal(await page.evaluate(()=>window.__scmCardSoundStarts),dealtSounds+3,'Flop must make three discrete card sounds');
 await page.evaluate(()=>refresh());
 assert.equal(await page.evaluate(()=>window.__scmCardSoundStarts),dealtSounds+3,'Old cards must not replay during polling');
 await page.locator('#menu').click();
 await page.locator('#soundToggle').click();
 await page.evaluate(()=>playPokerCards(2));
 assert.equal(await page.evaluate(()=>window.__scmCardSoundStarts),dealtSounds+3,'Muted sound effect must not start');
 await page.locator('#soundToggle').click();
 await page.evaluate(()=>playPokerCards(1));
 assert.equal(await page.evaluate(()=>window.__scmCardSoundStarts),dealtSounds+4,'Sound can resume after unmuting');
 await page.locator('#menuPanel .close').click();
 assert.equal(await page.locator('#openCombinations').evaluate(el=>el.classList.contains('combo-alert')),true);
 remaining=4;await page.evaluate(()=>refresh());await page.waitForFunction(()=>!!document.querySelector('.seat.time-critical'));
 remaining=30;await page.evaluate(()=>refresh());
 const timer=page.locator('.seat.mine .turn-seconds');
 await page.waitForFunction(()=>!!document.querySelector('.seat.mine .turn-ring .progress'));
 assert.match(await timer.innerText(),/\d+ с/);
 const ringBefore=await page.locator('.seat.mine .turn-ring .progress').evaluate(el=>Number(el.style.strokeDashoffset));
 await page.waitForTimeout(120);
 const ringAfter=await page.locator('.seat.mine .turn-ring .progress').evaluate(el=>Number(el.style.strokeDashoffset));
 assert.ok(ringAfter>=ringBefore,'Timer ring should decrease smoothly without rewinding');
 await page.evaluate(()=>refresh());
 const ringPolled=await page.locator('.seat.mine .turn-ring .progress').evaluate(el=>Number(el.style.strokeDashoffset));
 assert.ok(ringPolled>=ringAfter-.001,'Polling the same revision must never rewind a turn timer');
 version++;await page.evaluate(()=>refresh());
 const ringNewTurn=await page.locator('.seat.mine .turn-ring .progress').evaluate(el=>Number(el.style.strokeDashoffset));
 assert.ok(ringNewTurn<ringAfter-30,'A new server revision must re-arm the timer for the next turn');
 await page.locator('#raise').click();
 await page.waitForTimeout(260); // The drawer's entrance animation must finish before geometry assertions.
 // The higher end of the vertical control must mean a larger bet.
 const rangeRect=await page.locator('#betRange').boundingBox();
 await page.mouse.click(rangeRect.x+rangeRect.width/2,rangeRect.y+rangeRect.height*.12);
 const topStake=Number(await page.locator('#betExact').inputValue());
 await page.mouse.click(rangeRect.x+rangeRect.width/2,rangeRect.y+rangeRect.height*.88);
 const bottomStake=Number(await page.locator('#betExact').inputValue());
 assert.ok(topStake>bottomStake,JSON.stringify({topStake,bottomStake,rangeRect}));
 await page.locator('#betExact').fill('345');
 for(const size of [{width:320,height:568},{width:390,height:844},{width:430,height:932},{width:844,height:390},{width:932,height:430},{width:1024,height:768},{width:1672,height:941},{width:344,height:882},{width:882,height:344},{width:768,height:882},{width:882,height:768},{width:360,height:880}]){
  await page.setViewportSize(size);
  await page.waitForFunction(expected=>document.body.classList.contains('portrait-rotated')===expected, size.height>size.width);
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  const box=await page.evaluate(()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,rotated:document.body.classList.contains('portrait-rotated'),scene:{width:document.getElementById('gameScene').offsetWidth,height:document.getElementById('gameScene').offsetHeight},buttons:['fold','call','raise','allin','back','menu','openCombinations'].map(id=>document.getElementById(id).getBoundingClientRect().toJSON())}));
  assert.ok(box.scene.width/box.scene.height>=16/9-.01,JSON.stringify({size,box}));
  assert.equal(box.rotated,size.height>size.width);
  assert.ok(box.scroll<=box.width,JSON.stringify({size,box}));
  for(const rect of box.buttons)assert.ok(rect.left>=0&&rect.right<=box.width&&rect.top>=0&&rect.bottom<=size.height,JSON.stringify({size,rect}));
  assert.equal(await page.locator('.seat.mine .hole .card').count(),2);
  assert.equal(actions.filter(a=>a.action==='join').length,1);
  assert.equal(await page.locator('#betExact').inputValue(),'345');
  const panel=await page.locator('#betPanel').boundingBox();
  assert.ok(panel&&panel.x>=-1&&panel.y>=-1&&panel.x+panel.width<=size.width+1&&panel.y+panel.height<=size.height+1,JSON.stringify({size,panel}));
  const namesFit=await page.evaluate(()=>[...document.querySelectorAll('.nameplate')].every(plate=>{const p=plate.getBoundingClientRect();return [...plate.querySelectorAll('.name,.stack')].every(el=>{const r=el.getBoundingClientRect();return r.top>=p.top-1&&r.bottom<=p.bottom+1&&r.left>=p.left-1&&r.right<=p.right+1&&el.scrollWidth<=el.clientWidth+1})}));
  assert.equal(namesFit,true,'Name and balance must remain inside each nameplate');
  await page.screenshot({path:'/tmp/scm-poker-'+size.width+'x'+size.height+'.png',fullPage:true});
 }
 await page.locator('#betPanel .close').click();
 await page.locator('#openCombinations').click();
 assert.equal(await page.locator('.comboRow').count(),10);
 assert.match(await page.locator('#myCombinationTitle').innerText(),/Пара/);
 assert.equal(await page.locator('#myCombinationCards .chosen').count(),5);
 assert.equal(await page.locator('.currentCombo').getAttribute('data-rank'),'1');
 assert.match(await page.locator('#comboTag').innerText(),/Пара/);
 assert.equal(await page.locator('.comboRow[data-royal="1"]').count(),1);
 assert.equal(await page.locator('#openCombinations').evaluate(el=>el.classList.contains('combo-alert')),false);
 await page.screenshot({path:'/tmp/scm-poker-combinations.png',fullPage:true});
 await page.locator('#combinationPanel .close').click();
 inDeal=false;nextDealAt=Date.now()/1000+10;lastResult={id:1,pot:600,board:['7d','Kc','2d'],awards:[{name:'Иван Амен',amount:600,combination:'Пара'}],revealed:{}};version++;
 await page.evaluate(()=>refresh());
 await page.waitForFunction(()=>!document.getElementById('intermission').hidden);
 assert.match(await page.locator('#nextRoundClock').innerText(),/\d+ с/);
 assert.match(await page.locator('#intermission').innerText(),/До следующей раздачи/);
 assert.match(await page.locator('#message').innerText(),/Раздача №1/);
 assert.equal(await page.locator('#board .card:not(.placeholder)').count(),3,'Last deal board stays visible during the pause');
 assert.match(await page.locator('#pot').innerText(),/600/);
 await page.screenshot({path:'/tmp/scm-poker-between-rounds.png',fullPage:true});
 nextDealAt=Date.now()/1000-1;await page.evaluate(()=>refresh());await page.waitForFunction(()=>document.getElementById('intermission').hidden);
 assert.match(await page.locator('#message').innerText(),/Собираем игроков/);
 assert.doesNotMatch(await page.locator('#message').innerText(),/Раздача №1/,'Last result must not remain as stale status after the break');
 await page.locator('#menu').click();await page.locator('[data-open="rules"]').click();assert.match(await page.locator('#rules').innerText(),/Побочные банки/);
 await page.evaluate(()=>Telegram.WebApp.BackButton.handler());assert.equal(await page.locator('#rules').isVisible(),false);
 await page.locator('#back').click();assert.equal(await page.locator('#confirmPanel').isVisible(),true);
 await Promise.all([
  page.waitForURL('**/casino?source=telegram#tgWebAppData=test',{waitUntil:'commit'}),
  page.locator('#confirmAction').click(),
 ]);
 assert.equal(actions.filter(a=>a.action==='leave').length,1);
 fail=true;await page.goto('https://poker.test/poker');await page.waitForFunction(()=>!document.getElementById('retry').hidden);
 assert.equal(await page.locator('#openJoin').isDisabled(),true);
 assert.deepEqual(errors,[]);await browser.close();console.log('Poker: original card audio, mute preference, staggered flop, full-screen no-scroll three-table selector (320-932px), live occupancy, upright buy-in, private cards, betting, ten-second intermission, timer, landscape/portrait, rules, cash-out and auth checks passed');
})().catch(e=>{console.error(e);process.exit(1)});
