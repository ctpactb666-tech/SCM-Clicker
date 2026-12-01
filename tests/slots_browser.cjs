const {chromium}=require('playwright');
const fs=require('fs'),assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.SCM_BROWSER_EXECUTABLE||undefined});
 const page=await browser.newPage({viewport:{width:390,height:844},deviceScaleFactor:1});
 const errors=[];page.on('pageerror',e=>errors.push(String(e)));
 let balance=24500,spins=0,isSuper=true,isAdmin=true,forceKind=null,recentCleared=false,clearCalls=0;const receipts=new Map(),history=[];
 const payout_table=[
  {id:'cherry_one',symbols:['🍒','не 🍒','любой'],multiplier:1},
  {id:'cherry_two',symbols:['🍒','🍒','не 🍒'],multiplier:5},
  {id:'cherry_three',symbols:['🍒','🍒','🍒'],multiplier:20},
  {id:'lemon',symbols:['🍋','🍋','🍋'],multiplier:4},
  {id:'bell',symbols:['🔔','🔔','🔔'],multiplier:10},
  {id:'diamond',symbols:['💎','💎','💎'],multiplier:40},
  {id:'exclusive',symbols:['SCM★','SCM★','SCM★'],multiplier:150},
  {id:'jackpot',symbols:['SCM','SCM','SCM'],multiplier:0}];
 const state=()=>({balance,jackpot:128750,enabled:false,is_super:isSuper,can_clear_recent:isAdmin,config:{stakes:[100,500,1000],daily_limit:0},today:spins,history,recent:recentCleared?[]:[{won:2000,stake:500,title:'Три лимона ×4',name:'AnnFilis'}],math_version:'scm-reels-64-v2',jackpot_contribution_percent:4,rtp:isSuper?95.998291015625:null,payout_table,paytable:[]});
 await page.addInitScript(()=>window.Telegram={WebApp:{initData:'signed-test',initDataUnsafe:{user:{id:1}},ready(){},expand(){}}});
 await page.route('https://telegram.org/**',r=>r.fulfill({body:''}));
 await page.route('https://slots.test/**',async r=>{
  const url=new URL(r.request().url());
  if(url.pathname==='/assets/city/portal.js')return r.fulfill({contentType:'application/javascript',body:fs.readFileSync('assets/city/portal.js','utf8')});
  if(url.pathname==='/favicon.ico')return r.fulfill({status:204,body:''});
  
  if(url.pathname==='/slots')return r.fulfill({contentType:'text/html',body:fs.readFileSync('slots.html','utf8')});
  if(url.pathname==='/slots-jackpot.mp3')return r.fulfill({contentType:'audio/mpeg',body:fs.readFileSync('slots-jackpot.mp3')});
  if(url.pathname==='/slots-reel.mp3')return r.fulfill({contentType:'audio/mpeg',body:fs.readFileSync('slots-reel.mp3')});
  if(url.pathname==='/slots-cabinet.png')return r.fulfill({contentType:'image/png',body:fs.readFileSync('slots-cabinet.png')});
  if(url.pathname==='/api/slots/recent/clear'){if(!isAdmin)return r.fulfill({status:403,json:{error:'Только для администраторов'}});recentCleared=true;clearCalls++;return r.fulfill({json:{ok:true}})}
  if(url.pathname==='/api/slots/state')return r.fulfill({json:state()});
  if(url.pathname==='/api/slots/spin'){
   const d=r.request().postDataJSON();if(receipts.has(d.request_key))return r.fulfill({json:receipts.get(d.request_key)});
   if(spins===0)await new Promise(resolve=>setTimeout(resolve,900));
   const count=d.lines||1,charged=d.stake*count;
   const kind=forceKind||['lemon','cherry_one','cherry_two','loss','loss','jackpot'][Math.min(spins,5)];
   const factor={lemon:4,cherry_one:1,cherry_two:5,cherry_three:20,loss:0,jackpot:0}[kind],won=kind==='jackpot'?9900:Math.floor(charged*factor);
   spins++;balance=balance-charged+won;if(won>charged)recentCleared=false;
   const result={math_version:'scm-reels-64-v2',id:spins,date:new Date().toISOString(),stake:charged,line_stake:d.stake,lines:count,won,net:won-charged,outcome:kind,title:kind,symbols:({jackpot:['SCM','SCM','SCM'],lemon:['🍋','🍋','🍋'],cherry_one:['🍒','🍋','🍒'],cherry_two:['🍒','🍒','🍋'],cherry_three:['🍒','🍒','🍒'],loss:['🍋','🍒','🔔']})[kind],balance,jackpot:128800,jackpot_gross:kind==='jackpot'?10000:0,jackpot_retained:kind==='jackpot'?100:0};
   const active=[1,0,2].slice(0,count);result.grid=[['🍋','🍒','🔔'],['🍋','🍒','🔔'],['🔔','🍋','🍒']];result.line_results=active.map(row_index=>{result.grid[row_index]=result.symbols;return {row_index,stake:d.stake,won:Math.floor(won/count),symbols:result.symbols}});
   receipts.set(d.request_key,result);history.unshift(result);return r.fulfill({json:result});
  }
  return r.fulfill({json:{ok:true}});
 });
 await page.goto('https://slots.test/slots?source=telegram#tgWebAppData=test');
 await page.waitForFunction(()=>document.querySelector('#balance').textContent.includes('24'));
 assert.equal(await page.locator('nav').count(),0);
 assert.doesNotMatch(await page.locator('.pool').innerText(),/SCM|20|шанс/);
 assert.equal(await page.locator('.reel .symbol svg').count(),9);
 assert.equal(await page.locator('#half').count(),0);
 assert.equal(await page.locator('#sym-seven').count(),0);
 assert.equal(await page.locator('#sym-exclusive').count(),1);
 assert.equal(await page.locator('[data-lines]').count(),3);
 assert.equal(await page.locator('#clearRecent').isVisible(),true);
 await page.locator('#all').click();
 assert.equal(await page.locator('#bet').inputValue(),'24500');
 await page.locator('#spin').click();
 assert.equal(await page.locator('#confirm').isVisible(),true);assert.equal(spins,0);
 await page.locator('#cancel').click();
 await page.locator('#stakes button').nth(1).click();
 await page.evaluate(()=>{window.reelSoundEvents=[];window.reelStopEvents=[];const original=playReelSegment;playReelSegment=(offset,duration,isLever)=>{window.reelSoundEvents.push({offset,t:performance.now()});return original(offset,duration,isLever)};document.querySelectorAll('.reel').forEach((el,index)=>new MutationObserver(()=>{if(el.classList.contains('stopped')&&!window.reelStopEvents.some(e=>e.index===index))window.reelStopEvents.push({index,t:performance.now()})}).observe(el,{attributes:true,attributeFilter:['class']}))});
 await page.locator('#spin').click();
 await page.waitForFunction(()=>document.querySelector('#lever').classList.contains('pulling'));
 assert.equal(await page.locator('.reel.spinning').count(),3);
 assert.equal(await page.locator('#casinoBack').isDisabled(),true);
 assert.equal(await page.evaluate(()=>audio.state),'running');
 await page.waitForFunction(()=>!!spinSound);
 assert.ok(await page.evaluate(()=>spinSound.buffer.duration)>3.3);
 await page.waitForTimeout(200);
 await page.screenshot({path:'/tmp/scm-slots-lever-motion.png'});
 assert.ok(await page.locator('.track').first().evaluate(e=>e.getAnimations().length)>0);
 await page.waitForFunction(()=>document.querySelector('.result-amount')?.textContent.includes('2'));
 assert.match(await page.locator('.result-amount').innerText(),/2.000 Е/);
 assert.equal(await page.locator('.result-label').innerText(),'ВЫИГРЫШ');
 assert.equal(await page.locator('#result').locator('.result-net,.result-meta').count(),0);
 assert.equal(await page.locator('#result').locator(':scope > *').count(),2);
 assert.equal(balance,26000);
 const sync=await page.evaluate(()=>({sounds:reelSoundEvents.filter(e=>e.offset>1),stops:reelStopEvents}));
 assert.deepEqual(sync.sounds.map(e=>e.offset),[1.66,2.22,2.83]);assert.equal(sync.stops.length,3);
 sync.stops.forEach((e,i)=>assert.ok(Math.abs(e.t-sync.sounds[i].t)<80,JSON.stringify(sync)));
 await page.waitForFunction(()=>!document.querySelector('#spin').disabled);
 await page.screenshot({path:'/tmp/scm-slots-mobile.png',fullPage:true});
 for(const size of [{width:320,height:568},{width:360,height:640},{width:390,height:700},{width:430,height:932},{width:768,height:1024}]){
  await page.setViewportSize(size);await page.waitForTimeout(100);
  const geometry=await page.evaluate(()=>({
   scrollHeight:document.documentElement.scrollHeight,height:window.innerHeight,
   scrollWidth:document.documentElement.scrollWidth,width:window.innerWidth,
   buttons:['spin','all','bet'].map(id=>{const r=document.getElementById(id).getBoundingClientRect();return {id,top:r.top,bottom:r.bottom,left:r.left,right:r.right}}),
   machine:document.getElementById('cabinet').getBoundingClientRect().toJSON()
  }));
  assert.ok(geometry.scrollHeight<=geometry.height+1,JSON.stringify(geometry));
  assert.ok(geometry.scrollWidth<=geometry.width+1,JSON.stringify(geometry));
  for(const b of geometry.buttons){assert.ok(b.top>=0&&b.bottom<=geometry.height&&b.left>=0&&b.right<=geometry.width,JSON.stringify({size,b}));}
  assert.ok(geometry.machine.height>90,JSON.stringify({size,geometry}));
  await page.screenshot({path:'/tmp/scm-slots-fit-'+size.width+'x'+size.height+'.png'});
 }
 await page.setViewportSize({width:390,height:844});

 await page.locator('#spin').click();
 await page.waitForFunction(()=>document.querySelector('.result-amount')?.textContent==='500 Е');
 assert.match(await page.locator('.result-amount').innerText(),/500/);
 assert.equal(await page.locator('.result-label').innerText(),'ВЫИГРЫШ');
 assert.equal(balance,26000);
 assert.equal(await page.locator('#cabinet').evaluate(e=>e.classList.contains('win')),false);
 await page.waitForFunction(()=>!document.querySelector('#spin').disabled);
 await page.locator('#spin').click();
 await page.waitForFunction(()=>document.querySelector('.result-amount')?.textContent.includes('2'));
 assert.match(await page.locator('.result-amount').innerText(),/2.500/);assert.equal(balance,28000);
 await page.waitForFunction(()=>!document.querySelector('#spin').disabled);
 // A long press latches auto mode; releasing must not stop it. A new tap does.
 await page.locator('#spin').scrollIntoViewIfNeeded();await page.locator('#spin').hover();
 await page.mouse.down();
 for(let n=0;n<100&&spins<4;n++)await page.waitForTimeout(100);
 assert.equal(spins,4);
 await page.mouse.up();
 await page.locator('#pool').click();await page.locator('#result').click();
 await page.evaluate(()=>{window.dispatchEvent(new PointerEvent('pointercancel',{pointerId:999}));window.dispatchEvent(new Event('blur'))});
 assert.equal(await page.evaluate(()=>held),true);
 assert.equal(await page.locator('#spin').innerText(),'ОСТАНОВИТЬ АВТО');
 assert.equal(await page.locator('#spin').isEnabled(),true);
 for(let n=0;n<100&&spins<5;n++)await page.waitForTimeout(100);
 assert.equal(spins,5);
 await page.locator('#spin').click();
 await page.waitForTimeout(3500);
 assert.equal(spins,5);
 assert.equal(await page.evaluate(()=>held),false);
 assert.equal(await page.locator('.result-amount').innerText(),'0 Е');
 await page.locator('[data-panel="info"]').click();
 await page.locator('[data-panel="history"]').click();
 assert.equal(await page.locator('#history').isVisible(),true);
 assert.match(await page.locator('#historybody').innerText(),/500/);
 await page.locator('[data-close="history"]').click();
 assert.equal(await page.locator('#adminTab').count(),0);
 await page.locator('#spin').click();
 await page.waitForFunction(()=>document.querySelector('.result-amount')?.textContent.includes('9'));
 assert.match(await page.locator('.result-amount').innerText(),/9.900 Е/);
 await page.waitForFunction(()=>!!jackpotSound);
 assert.ok(await page.evaluate(()=>jackpotSound.buffer.duration)>4);
 assert.equal(await page.locator('.reel').evaluateAll(rows=>rows.every(r=>r.dataset.symbol==='SCM')),true);
 assert.equal(await page.locator('.reel .symbol:nth-child(2) use').evaluateAll(rows=>rows.every(r=>r.getAttribute('href')==='#sym-scm')),true);
 await page.screenshot({path:'/tmp/scm-slots-jackpot.png',fullPage:true});
 await page.locator('#sound').click();assert.equal(await page.locator('#sound').innerText(),'🔇');
 assert.equal(await page.evaluate(()=>jackpotSound),null);
 assert.equal(await page.evaluate(()=>reelSounds.size),0);
 await page.locator('#bet').fill('1');assert.equal(await page.locator('#spin').isDisabled(),true);
 await page.setViewportSize({width:320,height:740});
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth),true);
 const keepBalance=balance,keepSpins=spins,keepHistory=history.length;
 page.once('dialog',d=>d.accept());await page.locator('#clearRecent').click();
 await page.waitForFunction(()=>state.recent.length===0);
 assert.equal(clearCalls,1);assert.equal(await page.locator('#wins .recent-row').count(),0);
 assert.equal(balance,keepBalance);assert.equal(spins,keepSpins);assert.equal(history.length,keepHistory);
 isSuper=false;isAdmin=false;await page.reload();await page.waitForFunction(()=>document.querySelector('#balance').textContent.includes('Е'));
 await page.locator('[data-panel="info"]').click();
 assert.equal(await page.locator('#adminTab').count(),0);
 assert.equal(await page.locator('#clearRecent').isVisible(),false);
 assert.equal(await page.locator('#info [data-panel="payouts"]').count(),0);
 assert.match(await page.locator('#payoutTable').innerText(),/×20/);
 assert.match(await page.locator('#info').innerText(),/4% каждой ставки/);
 assert.equal(await page.locator('#payouts').count(),0);
 spins=100001;forceKind='cherry_three';await page.reload();await page.waitForFunction(()=>!document.querySelector('#spin').disabled);
 assert.equal(await page.locator('#spin').isEnabled(),true);
 await page.locator('[data-lines="3"]').click();
 await page.locator('#stakes button').first().click();
 assert.match(await page.locator('#spin').innerText(),/300/);
 const before=balance;
 await page.locator('#spin').click();
 await page.waitForFunction(()=>!document.querySelector('#spin').disabled);
 assert.equal(history[0].stake,300);assert.equal(history[0].lines,3);
 assert.equal(balance,before-300+6000);
 assert.match(await page.locator('.result-amount').innerText(),/6.000/);
 assert.equal(await page.locator('#result').locator('.result-net,.result-meta').count(),0);
 assert.equal(await page.locator('.result-label').innerText(),'ВЫИГРЫШ');
 assert.equal(await page.locator('.payline:not(.inactive)').count(),3);
 await page.screenshot({path:'/tmp/scm-slots-three-lines.png',fullPage:true});
 await page.locator('#all').click();
 assert.equal(Number(await page.locator('#bet').inputValue()),Math.floor(balance/3));
 await page.locator('#spin').click();
 assert.equal(await page.locator('#confirm').isVisible(),true);
 assert.match(await page.locator('#confirmText').innerText(),/3/);
 const spinsBeforeBack=spins;
 await page.evaluate(()=>returnToCasino());
 assert.equal(await page.locator('#confirm').isVisible(),false);
 assert.equal(spins,spinsBeforeBack);
 assert.match(page.url(),/slots\?/);
 await page.locator('[data-panel="info"]').click();
 await page.locator('[data-panel="history"]').click();
 await page.evaluate(()=>returnToCasino());
 assert.equal(await page.locator('#history').isVisible(),false);
 assert.match(page.url(),/slots\?/);
 await page.locator('#casinoBack').click();
 await page.waitForURL('**/casino?source=telegram#tgWebAppData=test');
 assert.deepEqual(errors,[]);
 await browser.close();
 console.log('Mobile visual/interaction checks passed: gold artwork, no bottom nav, concealed top odds, positive/partial/even payouts, wallet amounts, hold/release, all-in, history, mute, minimum stake, 320px layout.');
})().catch(e=>{console.error(e);process.exit(1)});



