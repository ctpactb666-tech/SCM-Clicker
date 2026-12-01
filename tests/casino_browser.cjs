const {chromium}=require('playwright');
const fs=require('fs'),assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.SCM_BROWSER_EXECUTABLE||undefined});
 const page=await browser.newPage({viewport:{width:390,height:844}}),errors=[];
 page.on('pageerror',error=>errors.push(String(error)));
 let fail=false,balance=8219,stateCalls=0;
 await page.addInitScript(()=>window.Telegram={WebApp:{initData:'signed-casino-test',ready(){},expand(){},BackButton:{visible:false,hide(){this.visible=false},show(){this.visible=true},onClick(handler){this.handler=handler}}}});
 await page.route('https://telegram.org/**',r=>r.fulfill({body:''}));
 await page.route('https://casino.test/**',async route=>{
  const url=new URL(route.request().url());
  if(url.pathname==='/assets/city/portal.js')return route.fulfill({contentType:'application/javascript',body:fs.readFileSync('assets/city/portal.js','utf8')});
  if(url.pathname==='/favicon.ico')return route.fulfill({status:204,body:''});
  
  if(url.pathname==='/casino')return route.fulfill({contentType:'text/html',body:fs.readFileSync('casino.html','utf8')});
  if(url.pathname==='/casino-catalog.png')return route.fulfill({contentType:'image/png',body:fs.readFileSync('casino-catalog.png')});
  if(url.pathname==='/api/slots/state'){
   stateCalls++;assert.equal(route.request().headers()['x-telegram-init-data'],'signed-casino-test');
   if(fail)return route.fulfill({status:403,json:{error:'Игра доступна только с основного профиля'}});
   return route.fulfill({json:{balance,history:[{date:'2026-11-06T08:00:00Z',stake:100,won:400,net:300}]}});
  }
  if(url.pathname==='/poker')return route.fulfill({contentType:'text/html',body:'<h1>SCM Poker</h1>'});
  if(url.pathname==='/poker-card.svg')return route.fulfill({contentType:'image/svg+xml',body:fs.readFileSync('poker-card.svg','utf8')});
  if(url.pathname==='/slots')return route.fulfill({contentType:'text/html',body:'<h1>SCM Slots</h1>'});
  return route.fulfill({status:404,body:''});
 });
 await page.goto('https://casino.test/casino?source=telegram#tgWebAppData=test');
 await page.waitForFunction(()=>!document.getElementById('play').disabled);
 assert.match(await page.locator('#balance').innerText(),/8.219 Е/);
 assert.equal(await page.locator('.machine').count(),4);
 assert.equal(await page.locator('.soon button:disabled').count(),2);
 for(const size of [{width:320,height:568},{width:390,height:844},{width:430,height:932},{width:768,height:1024},{width:1024,height:1460}]){
  await page.setViewportSize(size);
  const layout=await page.evaluate(()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,buttons:[...document.querySelectorAll('.machine button,footer button')].map(b=>b.getBoundingClientRect().toJSON())}));
  assert.ok(layout.scroll<=layout.width,JSON.stringify(layout));
  for(const rect of layout.buttons){assert.ok(rect.left>=0&&rect.right<=layout.width&&rect.height>=38,JSON.stringify(rect))}
  await page.screenshot({path:'/tmp/scm-casino-'+size.width+'.png',fullPage:true});
 }
 await page.setViewportSize({width:390,height:844});
 await page.locator('#rules').click();assert.equal(await page.locator('#rulesPanel').isVisible(),true);
 assert.match(await page.locator('#rulesPanel').innerText(),/99%/);
 assert.equal(await page.evaluate(()=>Telegram.WebApp.BackButton.visible),true);
 await page.evaluate(()=>Telegram.WebApp.BackButton.handler());
 assert.equal(await page.locator('#rulesPanel').isVisible(),false);
 assert.equal(await page.evaluate(()=>Telegram.WebApp.BackButton.visible),false);
 balance=8619;await page.locator('#history').click();
 await page.waitForFunction(()=>document.getElementById('balance').textContent.includes('619'));
 assert.match(await page.locator('#historyBody').innerText(),/выплата 400 Е/);
 assert.ok(stateCalls>=2);
 await page.keyboard.press('Escape');
 await page.waitForFunction(()=>!Telegram.WebApp.BackButton.visible);
 assert.equal(await page.locator('#historyPanel').isVisible(),false);
 await page.locator('#play').click();await page.waitForURL('**/slots?source=telegram#tgWebAppData=test');
 await page.goto('https://casino.test/casino?source=telegram#tgWebAppData=test');
 await page.waitForFunction(()=>!document.getElementById('pokerPlay').disabled);
 await page.locator('#pokerPlay').click();await page.waitForURL('**/poker?source=telegram#tgWebAppData=test');
 fail=true;await page.goto('https://casino.test/casino');
 await page.waitForFunction(()=>!document.getElementById('retry').hidden);
 assert.equal(await page.locator('#play').isDisabled(),true);
 assert.match(await page.locator('#status').innerText(),/основного профиля/);
 fail=false;await page.locator('#retry').click();await page.waitForFunction(()=>!document.getElementById('play').disabled);
 balance=999999999999999;await page.locator('#history').click();
 await page.waitForFunction(()=>document.querySelector('.wallet').classList.contains('large'));
 await page.keyboard.press('Escape');
 for(const width of [320,390]){
  await page.setViewportSize({width,height:844});
  const fits=await page.locator('#balance').evaluate(el=>{const r=el.getBoundingClientRect(),w=el.closest('.wallet').getBoundingClientRect();return r.left>=w.left&&r.right<=w.right&&document.documentElement.scrollWidth<=innerWidth});
  assert.equal(fits,true);
 }
 assert.deepEqual(errors,[]);await browser.close();
 console.log('Casino: signed API, shared balance, history refresh, rules, locked machines, auth failure/retry, launch context and mobile layouts passed');
})().catch(error=>{console.error(error);process.exit(1)});


