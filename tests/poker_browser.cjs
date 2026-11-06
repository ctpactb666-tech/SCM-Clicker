const {chromium}=require('playwright');
const fs=require('fs'),assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.SCM_BROWSER_EXECUTABLE||undefined});
 const page=await browser.newPage({viewport:{width:932,height:430}}),errors=[];page.on('pageerror',e=>errors.push(String(e)));
 let balance=12000,own=null,fail=false,actions=[],version=1,pot=75,handId=1,full=false,boardCards=[];
 function table(){return {id:1,name:'Первый стол',version,small:25,big:50,min_buy:1000,max_buy:5000,own_seat:own,button:0,turn_seconds:30,server_time:Date.now()/1000,next_deal:0,
  seats:Array.from({length:9},(_,i)=>i===own?{seat:i,name:'Ivan',stack:975,self:true,cards:['As','Kh'],card_count:2,playing:true,folded:false,bet:25,action:'Малый блайнд'}:((i===1||full)?{seat:i,name:i===1?'Мария':'Игрок '+(i+1),stack:950,self:false,cards:[],card_count:2,playing:true,folded:false,bet:50,action:'Большой блайнд'}:null)),
  hand:own!==null?{id:handId,stage:boardCards.length?'flop':'preflop',board:boardCards,pot,turn:own,deadline:Date.now()/1000+30,small_seat:0,big_seat:1}:null,
  legal:own!==null?{call:25,check:false,can_raise:true,min_to:100,max_to:1000,round_bet:25}:null,last_result:null,history:[]}}
 const state=()=>({balance,own_table:own!==null?1:null,is_super:true,tables:[table()]});
 await page.addInitScript(()=>window.Telegram={WebApp:{initData:'signed-poker-test',initDataUnsafe:{user:{id:21}},ready(){},expand(){},BackButton:{show(){},onClick(cb){this.handler=cb}},setHeaderColor(){},setBackgroundColor(){}}});
 await page.route('https://telegram.org/**',r=>r.fulfill({body:''}));
 await page.route('https://poker.test/**',async r=>{
  const u=new URL(r.request().url());if(u.pathname==='/poker')return r.fulfill({contentType:'text/html',body:fs.readFileSync('poker.html','utf8')});
  if(u.pathname==='/poker-theme/people.webp')return r.fulfill({contentType:'image/webp',body:fs.readFileSync('poker-people-v2.webp')});
  if(u.pathname==='/poker-theme/room.webp')return r.fulfill({contentType:'image/webp',body:fs.readFileSync('poker-room-v2.webp')});
  if(u.pathname==='/casino')return r.fulfill({contentType:'text/html',body:'<h1>SCM Казино</h1>'});
  assert.equal(r.request().headers()['x-telegram-init-data'],'signed-poker-test');
  if(u.pathname==='/api/poker/state')return fail?r.fulfill({status:403,json:{error:'Откройте SCM Bot'}}):r.fulfill({json:state()});
  if(u.pathname==='/api/poker/action'){
   const d=r.request().postDataJSON();actions.push(d);
   if(d.action==='join'){assert.equal(d.amount,1000);own=d.seat;balance-=d.amount;version++}
   if(d.action==='call'){pot=100;version++}
   if(d.action==='leave'){own=null;balance+=975;version++}
   return r.fulfill({json:state()});
  }
  if(u.pathname==='/api/poker/admin')return r.fulfill({json:{ok:true}});
  return r.fulfill({status:404});
 });
 await page.goto('https://poker.test/poker?source=telegram#tgWebAppData=test');
 await page.waitForFunction(()=>document.getElementById('lobby').open);
 assert.match(await page.locator('#lobby').innerText(),/2 до 9/);
 await page.locator('.table-choice').click();
 await page.locator('.seat[data-seat="0"] button').click();
 assert.equal(await page.locator('#buyin').inputValue(),'1000');
 await page.locator('#joinConfirm').click();
 await page.waitForFunction(()=>document.body.classList.contains('playing'));
 assert.equal(await page.locator('.seat.mine .hole .card').count(),2);
 assert.equal(await page.locator('.seat:not(.mine) .hole .card.back').count(),2);
 assert.match(await page.locator('#balance').innerText(),/11.000/);
 assert.equal(await page.locator('#call').isEnabled(),true);
 await page.locator('#call').click();await page.waitForFunction(()=>document.getElementById('pot').textContent.includes('100'));
 await page.locator('#allin').click();assert.equal(await page.locator('#confirmPanel').isVisible(),true);
 assert.equal(actions.filter(a=>a.action==='allin').length,0);
 await page.evaluate(async()=>{for(const url of ['/poker-theme/people.webp','/poker-theme/room.webp']){const image=new Image();image.src=url;await image.decode();if(!image.naturalWidth)throw new Error('Missing poker artwork')}});
 await page.locator('#confirmPanel .close').click();
 full=true;boardCards=['7d','Kc','2d'];await page.evaluate(()=>refresh());
 await page.waitForFunction(()=>document.querySelectorAll('.seat:not(.empty)').length===9);
 await page.locator('#raiseAmount').fill('1');await page.evaluate(()=>refresh());
 assert.equal(await page.locator('#raiseAmount').inputValue(),'1');
 await page.locator('#raiseAmount').fill('345');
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
  assert.equal(await page.locator('#raiseAmount').inputValue(),'345');
  await page.screenshot({path:'/tmp/scm-poker-'+size.width+'x'+size.height+'.png',fullPage:true});
 }
 await page.locator('#openCombinations').click();
 assert.equal(await page.locator('.comboRow').count(),9);
 await page.screenshot({path:'/tmp/scm-poker-combinations.png',fullPage:true});
 await page.locator('#combinationPanel .close').click();
 await page.locator('#menu').click();await page.locator('[data-open="rules"]').click();assert.match(await page.locator('#rules').innerText(),/Побочные банки/);
 await page.evaluate(()=>Telegram.WebApp.BackButton.handler());assert.equal(await page.locator('#rules').isVisible(),false);
 await page.locator('#back').click();assert.equal(await page.locator('#confirmPanel').isVisible(),true);
 await page.locator('#confirmAction').click();await page.waitForURL('**/casino?source=telegram#tgWebAppData=test');
 assert.equal(actions.filter(a=>a.action==='leave').length,1);
 fail=true;await page.goto('https://poker.test/poker');await page.waitForFunction(()=>!document.getElementById('retry').hidden);
 assert.equal(await page.locator('#openJoin').isDisabled(),true);
 assert.deepEqual(errors,[]);await browser.close();console.log('Poker: nine seats, signed requests, buy-in, private cards, betting, all-in confirmation, mobile/landscape layout, rules/back, cash-out and auth rejection passed');
})().catch(e=>{console.error(e);process.exit(1)});
