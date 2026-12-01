const {chromium}=require('playwright');
const fs=require('fs'),assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.SCM_BROWSER_EXECUTABLE||undefined});
 const page=await browser.newPage({viewport:{width:430,height:932}}),errors=[];page.on('pageerror',e=>errors.push(String(e)));
 let role='director',requests=[],failOnce=false,loanApplication=false,loanRecommended=false,showLateScore=false,employeeGrant=false;
 const terms={loans_enabled:true,loan_days:14,loan_months:12,loan_customer_bps:1000,loan_employee_bps:500,loan_customer_max:10000,loan_employee_max:20000,deposits_enabled:true,deposit_days:30,deposit_bps:300,deposit_max:100000,deposit_products:[{id:'standard',name:'Стандартный вклад',enabled:true,days:30,bps:300,minimum:1,maximum:100000}],games:{roulette:{win:{bps:100,minimum:0}},slots:{win:{bps:100,minimum:1000},jackpot:{bps:100,minimum:0}},poker:{win:{bps:100,minimum:0}}}};
 const state=()=>({role,person:{id:1,name:'Иван Амен'},balance:2156569,terms,terms_version:'terms_1',contracts:[],
 exchange:{rate_e:10000,buy_fee_bps:500,sell_fee_bps:500,enabled:false,configured_enabled:true,
  trade_enabled:false,rate_version:'test-rate-v1',
  balance_micro:1000000,balance_scm:'1',legacy_redeemable:true,external_connected:false,
  chart:[{id:1,date:'2026-11-06T00:00:00Z',rate_e:12000},{id:2,date:'2026-11-07T00:00:00Z',rate_e:10000}],
  trades:[],...(role==='director'?{config:{enabled:true,rate_e:10000,buy_fee_bps:500,sell_fee_bps:500},
  outstanding_scm:'1',reserve_e:10000}:{})},
 credit_rating:{score:showLateScore?95:100,initial_score:100,completed_on_time:0,late_repaid:showLateScore?1:0,active_overdue:0,rule:'Просрочка 1–7 дней: −5%.'},
...(role==='customer'?{}:{payroll:{monthly_salary:24000,last_paid_at:null,tax_bps:1300,estimated_tax:3120,estimated_net:20880},salary_payments:[],applications:loanApplication?[{
 id:77,user_id:3,person:{id:3,name:'Проверочный заёмщик'},
 status:'pending',created_at:new Date().toISOString(),principal:1000,interest:100,terms:{bps:1000,days:14},
 credit_rating:{score:95,initial_score:100,completed_on_time:1,late_repaid:1,active_overdue:0,rule:'Просрочка 1–7 дней: −5%.'},
 has_access:true,can_recommend:role!=='director',
 recommendation:loanRecommended?{recommendation:'approve',employee_id:2,explanation:'Платёжеспособность проверена'}:null
 }]:[]}),...(role==='manager'?{version:'version_1'}:{}),...(role==='director'?{version:'version_1',public_enabled:false,staff:[{id:1,name:'Иван Амен',role:'director',protected:true,monthly_salary:24000,reviewed:3},{id:2,name:'Мария · Длинное имя сотрудника',role:'employee',protected:false,monthly_salary:18000,reviewed:18}],group_linked:true,payroll_summary:{monthly_assigned:42000,paid_this_month:20880,tax_withheld_this_month:3120,payments_this_month:1,tax_bps:1300},budget:{cents:1000000000000,available_cents:999000000000,deposit_reserve:600000000,jackpot_reserve:400000000},loan_total:1240000,ledger:[]}: {})});
 await page.addInitScript(()=>window.Telegram={WebApp:{initData:'signed-bank-test',initDataUnsafe:{user:{id:1}},ready(){},expand(){},setHeaderColor(){},setBackgroundColor(){},BackButton:{show(){},onClick(){}}}});
 await page.route('https://telegram.org/**',r=>r.fulfill({body:''}));
 await page.route('https://bank.test/**',async r=>{const u=new URL(r.request().url());
  if(u.pathname==='/assets/city/portal.js')return r.fulfill({contentType:'application/javascript',body:fs.readFileSync('assets/city/portal.js','utf8')});
  if(u.pathname==='/favicon.ico')return r.fulfill({status:204,body:''});
  if(u.pathname==='/bank')return r.fulfill({contentType:'text/html',body:fs.readFileSync('bank.html','utf8')});if(u.pathname==='/assets/scm-e-bank-logo-v3.webp')return r.fulfill({contentType:'image/webp',body:fs.readFileSync('assets/scm-e-bank-logo-v3.webp')});if(u.pathname.startsWith('/api/avatar/'))return r.fulfill({contentType:'image/png',body:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLr1QAAAABJRU5ErkJggg==','base64')});assert.equal(r.request().headers()['x-telegram-init-data'],'signed-bank-test');if(u.pathname.endsWith('/state'))return r.fulfill({json:state()});if(u.pathname.endsWith('/audit'))return r.fulfill({json:{entries:[],next:null}});
 if(u.pathname.endsWith('/clients'))return r.fulfill({json:{people:[{id:3,name:'Клиент тест',tag:'CTM',registered:true,...(role==='director'?{balance:5000,credit_score:100}:{})}],next:null,auto_registered:true}});
 if(u.pathname.endsWith('/access'))return r.fulfill({json:{requests:[]}});
 if(u.pathname.endsWith('/ledger'))return r.fulfill({json:{entries:[{id:1,user_id:3,payer:{id:3,name:'Клиент тест'},source:'clicker_upgrade',item:'Кликер · Сила клика · уровень 2',cents:200000,date:new Date().toISOString()}],next:null}});
 if(u.pathname.endsWith('/client'))return role==='employee'&&!employeeGrant?r.fulfill({status:403,json:{error:'Нет разрешения на просмотр этого счёта'}}):r.fulfill({json:{person:{id:3,name:'Клиент тест',tag:'CTM',username:'client_ctm'},balance:5000,credit_rating:{score:100,history_count:0,loans:[]},contracts:[],history:[],can_adjust:role==='director'}});if(u.pathname.endsWith('/people'))return r.fulfill({json:{people:[{id:5,name:'Новый сотрудник',is_staff:false}]}});if(r.request().method()==='POST'){requests.push(r.request().postDataJSON());if(failOnce){failOnce=false;return r.abort('failed')}return r.fulfill({json:{ok:true}})}return r.fulfill({status:404})});
 await page.goto('https://bank.test/bank');await page.locator('#content').waitFor({state:'visible',timeout:8500}).catch(async e=>{throw new Error('SCM Bank did not boot: status='+await page.locator('#status').innerText()+'; browser errors='+JSON.stringify(errors)+'; '+e.message)});
 for(const [width,height]of [[320,568],[344,882],[390,844],[430,932],[768,882],[882,768],[932,430],[1672,941]]){await page.setViewportSize({width,height});
 const masthead=await page.locator('#bankHeader').evaluate(el=>{
   const rect=n=>el.querySelector(n).getBoundingClientRect();
   return {height:el.getBoundingClientRect().height,
    title:rect('.brand-title').toJSON(),
    menu:rect('#bankMenuOpen').toJSON(),
    bell:rect('#bankNotificationsOpen').toJSON(),
    avatar:rect('#bankHeaderAvatar').toJSON()};
 });
 assert.ok(masthead.height<=115,`${width} compact header must not exceed 115px: ${masthead.height}`);
 assert.ok(masthead.title.left>=masthead.menu.right-1,`${width} logo must not cover menu: ${JSON.stringify(masthead)}`);
 assert.ok(masthead.title.right<=masthead.bell.left+1,`${width} logo must not cover notifications: ${JSON.stringify(masthead)}`);
 assert.ok(masthead.bell.right<=masthead.avatar.left+1,`${width} notification and avatar must not overlap`);
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true,`${width} overflow`);for(const tab of ['home','staff','products','settings','loanSettings','offers','journal']){if(['home','products'].includes(tab))await page.locator(`nav [data-tab=${tab}]`).click();else{await page.locator('nav [data-tab=workspace]').click();await page.locator(`#workspaceLinks [data-role-target=${tab}]`).click()}assert.equal(await page.locator('#'+tab).isVisible(),true);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true,`${width} ${tab} overflow`)}await page.locator('nav [data-tab=home]').click();await page.screenshot({path:`/tmp/scm-bank-${width}x${height}.png`,fullPage:true})}
 await page.locator('nav [data-tab=home]').click();
 assert.equal(await page.locator('#referenceDirector').isVisible(),true,'Director sees the navy/gold treasury dashboard');
 assert.match((await page.locator('#referenceCapital').innerText()).replace(/\s/g,''),/10000000000Е/,'Treasury uses live signed budget');
 assert.equal(await page.locator('#referenceEmployee').isVisible(),false,'Director does not see staff-only work dashboard');
 assert.equal(await page.locator('#referenceClient').isVisible(),false,'Director has his own director overview');
 assert.equal(await page.locator('#referenceDirector [data-tab=applications]').count(),1,'Credit applications action is wired');
 assert.equal(await page.locator('#referenceDirector [data-tab=staff]').count(),1,'Personnel action is wired');
 assert.equal(await page.locator('#referenceDirector [data-tab=settings]').count()>=1,true,'Director settings action is wired');
 assert.equal(await page.locator('#quickRepay').isVisible(),true,'Repay credit is a real quick action');
 assert.equal(await page.locator('#bankHeader .bank-brand-emblem').isVisible(),true,'Compact transparent SCM emblem is visible');assert.equal(await page.locator('#bankHeader .bank-brand-wordmark').isVisible(),true,'Compact SCM e Bank title is visible');assert.equal(await page.locator('#bankHeader .bank-brand-image').count(),0,'Oversized white logo image removed');assert.equal(await page.locator('#bankHeader .crest').count(),0,'Old crest removed from bank masthead');
 assert.equal(await page.locator('.bank-icon-sprite symbol').count()>=20,true,'Bank has consistent SVG symbol set');
 assert.equal(await page.locator('#quickDeposit svg.bank-icon use').getAttribute('href'),'#bank-i-diamond');
 assert.equal(await page.locator('#quickLoan svg.bank-icon use').getAttribute('href'),'#bank-i-clover');
 assert.equal(await page.locator('#walletQuick svg.bank-icon use').getAttribute('href'),'#bank-i-receipt');
 assert.equal(await page.locator('#bankMenuOpen svg.bank-icon use').getAttribute('href'),'#bank-i-menu');
 assert.equal(await page.locator('#bankHeader .hero-coin-art').count(),0);
 assert.equal(await page.locator('#overviewGrid .hero-coin-art').count(),1);
 await page.locator('nav [data-tab=home]').waitFor({state:'visible'});
 assert.equal(await page.title(),'SCM E Банк');
 assert.match(await page.locator('#bankHeader .brand-title').getAttribute('aria-label'),/SCM e БАНК/);assert.match(await page.locator('#bankHeader .bank-brand-wordmark').innerText(),/SCM.*БАНК/s);
 assert.equal(await page.locator('nav [data-tab=home] svg.bank-icon use').getAttribute('href'),'#bank-i-house');
 assert.equal(await page.locator('nav [data-tab=workspace] svg.bank-icon use').getAttribute('href'),'#bank-i-bank');
 assert.equal(await page.locator('nav [data-tab=help] svg.bank-icon use').getAttribute('href'),'#bank-i-help');
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true,'SVG navigation must not overflow phone screen');
 // The approved two-screen bank mockup is the actual live Mini App.
 assert.equal(await page.locator('#bankNotificationsOpen svg use').getAttribute('href'),'#bank-i-bell');
 assert.equal(await page.locator('#bankHeaderAvatar').isVisible(),true);
 assert.equal(await page.locator('#refresh').isVisible(),false,'Refresh is inside menu instead of the masthead');
 const headerRow=await page.locator('#bankHeader').evaluate(el=>{
  const bell=el.querySelector('#bankNotificationsOpen').getBoundingClientRect(),avatar=el.querySelector('#bankHeaderAvatar').getBoundingClientRect();
  return {bell:bell.toJSON(),avatar:avatar.toJSON()};
 });
 assert.ok(Math.abs((headerRow.bell.top+headerRow.bell.height/2)-(headerRow.avatar.top+headerRow.avatar.height/2))<=1,
  'Notification icon and profile image must align: '+JSON.stringify(headerRow));
 assert.equal(await page.locator('#bankHeaderPhoto').isVisible(),true,'Real Telegram avatar appears in the header');
 assert.equal(await page.locator('#overviewGrid .card.gold').isVisible(),true);
 assert.equal(await page.locator('#myBalance').innerText().then(x=>x.includes('Е')),true);
 assert.equal(await page.locator('#clientProfile .profile-rating-medal svg use').getAttribute('href'),'#bank-i-medal');
 await page.locator('#bankNotificationsOpen').click();
 assert.equal(await page.locator('#bankNotifications').isVisible(),true);
 assert.match(await page.locator('#bankNotificationList').innerText(),/нет событий/);
 await page.locator('#bankNotifications .close').click();
 await page.locator('#bankHeaderAvatar').click();
 assert.equal(await page.locator('#bankSelfProfile').isVisible(),true);
 assert.match(await page.locator('#bankSelfSummary').innerText(),/Кредитный рейтинг/);
 await page.locator('#bankSelfContracts').click();
 assert.equal(await page.locator('#products').isVisible(),true);
 await page.locator('nav [data-tab=home]').click();

 // Closed deposit programs require a real full-width notice, not an
 // accidentally squeezed four-column deposit offer card.
 await page.evaluate(()=>{app.terms.deposits_enabled=false;render()});
 assert.equal(await page.locator('#homeOffers .offer-closed').isVisible(),true);
 assert.match(await page.locator('#homeOffers .offer-closed h3').innerText(),/Программы пока закрыты/);
 for(const width of [320,344,390,430]){
  await page.setViewportSize({width,height:780});
  const box=await page.locator('#homeOffers .offer-closed').evaluate(el=>{
   const outer=el.getBoundingClientRect(),heading=el.querySelector('h3').getBoundingClientRect(),body=el.querySelector('p').getBoundingClientRect();
   return {outside:outer.toJSON(),heading:heading.toJSON(),body:body.toJSON(),scroll:el.scrollWidth,inside:el.clientWidth,viewport:innerWidth};
  });
  assert.ok(box.heading.left>=box.outside.left+13&&box.body.left>=box.outside.left+13,'Offer copy must have at least 13px inside padding');
  assert.ok(box.heading.right<=box.outside.right-12&&box.body.right<=box.outside.right-12,'Offer copy must fit within card');
  assert.ok(box.scroll<=box.inside+1,'Closed offer must not overflow horizontally at '+width);
 }
 await page.evaluate(()=>{app.terms.deposits_enabled=true;render()});
 await page.setViewportSize({width:430,height:932});
 await page.locator('#homeExchange').click();
 await page.locator('#exchange').waitFor({state:'visible'});
 assert.match(await page.locator('#exchangeRate').innerText(),/10.?000 Е/);
 assert.equal(await page.locator('#exchangeCoinBalance').count(),0,'SCM E Bank must never display a local SCM wallet');
 assert.match(await page.locator('#exchangeEBalance').innerText(),/Е/);
 assert.match(await page.locator('#exchange .exchange-destination').innerText(),/SCM Банк/);
 assert.match(await page.locator('#exchangeState').innerText(),/не подключён/);
 assert.equal(await page.locator('#legacyScmNotice').isVisible(),true,'Existing internal SCM is shown solely as a legacy refund notice');
 assert.equal(await page.locator('#exchangeSubmit').isDisabled(),true,'No new SCM purchases before external bank settlement');
 assert.equal(await page.locator('#exchangeChart polyline').count(),1,'Manual exchange course history must have a chart');
 assert.match((await page.locator('#exchangeTotal').innerText()).replace(/\s/g,''),/10500Е/);
 await page.locator('#exchangeSell').click();
 assert.match((await page.locator('#exchangeTotal').innerText()).replace(/\s/g,''),/9500Е/);
 assert.equal(await page.locator('#exchangeSubmit').isEnabled(),true,'Only pre-existing internal SCM can be redeemed before integration');
 await page.locator('#exchangeSubmit').click();
 assert.equal(await page.locator('#confirmPanel').isVisible(),true,'FX trade must require confirmation');
 await page.locator('#confirmPanel .close').click();
 assert.equal(await page.locator('#confirmPanel').isVisible(),false);
 await page.locator('#exchangeBuy').click();
 assert.equal(await page.locator('#exchangeSubmit').isDisabled(),true);
 assert.equal(await page.locator('#exchangeAdmin').isVisible(),true,'Rate editor only visible to director');
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true,'SCM FX mobile layout overflow');
 await page.screenshot({path:'/tmp/scm-bank-exchange-chart.png',fullPage:true});
 await page.locator('nav [data-tab=workspace]').click();
 await page.locator('#managementTabs button[data-target=settings]').click();
 assert.equal(await page.locator('#openFxAdminFromSettings').isVisible(),true,'Exchange settings must be in director settings');
 assert.match(await page.locator('#fxAdminStatus').innerText(),/10.?000 Е/);
 await page.locator('#openFxAdminFromSettings').click();
 assert.equal(await page.locator('#exchangeAdmin').isVisible(),true,'Director shortcut opens actual working FX configuration');
 assert.equal(await page.locator('#exchangeRateInput').inputValue(),'10000');
 assert.equal(await page.locator('#exchangeBuyFeeInput').inputValue(),'5.00');
 assert.equal(await page.locator('#exchangeSellFeeInput').inputValue(),'5.00');
 await page.locator('nav [data-tab=home]').click();
 // A user still refreshes through the menu, although the top icon is hidden.
 await page.locator('#bankMenuOpen').click();
 assert.equal(await page.locator('#bankMenuDialog button').filter({hasText:'Обновить данные'}).count(),1);
 await page.locator('#bankMenuDialog .close').click();
 await page.locator('#bankMenuOpen').click();assert.equal(await page.locator('#bankMenuDialog').isVisible(),true);
 await page.locator('#bankMenuDialog .close').click();assert.equal(await page.locator('#bankMenuDialog').isVisible(),false);
 await page.locator('#quickDeposit').click();assert.equal(await page.locator('#products').isVisible(),true);
 await page.locator('nav [data-tab=home]').click();
 await page.locator('#quickLoan').click();assert.equal(await page.locator('#products').isVisible(),true);
  await page.locator('nav [data-tab=home]').click();
  await page.locator('#quickRepay').click();assert.equal(await page.locator('#products').isVisible(),true,'Repayment button opens contracts');
 await page.locator('nav [data-tab=workspace]').click();
 assert.equal(await page.locator('#workspaceFinanceSlot #treasuryCard').isVisible(),true,'Treasury dashboard is on leadership page');
 assert.equal(await page.locator('#managementTabs button[data-target=offers]').count(),1);
 await page.locator('#workspaceLinks [data-role-target=clients]').click();
 await page.locator('.bank-client-card').first().waitFor({state:'visible'});
 assert.match(await page.locator('.bank-client-card').first().innerText(),/Клиент тест/);
 assert.match(await page.locator('.bank-client-card').first().innerText(),/Баланс/);
 const rosterAvatar=page.locator('.bank-client-card .client-avatar img').first();
 await rosterAvatar.waitFor({state:'visible'});
 assert.equal(await rosterAvatar.getAttribute('src'),'/api/avatar/3');
 assert.equal(await page.locator('.bank-client-card .client-avatar').first().evaluate(el=>el.clientHeight>=39),true);
 assert.equal(await page.locator('#clientDetails').evaluate(el=>el.parentElement.id),'clientProfileBody','Player details must not be inserted below the directory');
 await page.locator('.bank-client-card .client-tag-open.client-tag').first().click();
 await page.locator('#clientProfile').waitFor({state:'visible'});
 assert.equal(await page.locator('#clients').isVisible(),false,'Roster must be hidden while profile is open');
 assert.equal(await page.locator('#navigation').isVisible(),false,'Standalone player screen hides the bottom dock');
 assert.equal(await page.locator('#profileName').innerText(),'Клиент тест');
 assert.match(await page.locator('#profileTag').innerText(),/CTM/);
 assert.match((await page.locator('#profileSummaryBalance').innerText()).replace(/\s/g,''),/5000Е/);
 assert.match(await page.locator('#clientRating').innerText(),/100%/);
 assert.equal(await page.locator('#creditReviewDirector').isVisible(),true,'Director can review rating on profile page');
 assert.equal(await page.locator('#bankHeaderBack').isVisible(),true,'Player screen has the top-left back button');
 assert.equal(await page.locator('#bankMenuOpen').isVisible(),false,'Menu is replaced by back on player screen');
 assert.match(await page.locator('#profileSummaryHistory').innerText(),/Отсутствует/);
 assert.equal(await page.locator('#creditReviewDirector h3 svg use').getAttribute('href'),'#bank-i-gavel');
 await page.locator('#creditReviewScore').fill('90');
 await page.locator('#creditReviewReason').fill('мало');
 await page.locator('#creditReviewSave').click();
 assert.match(await page.locator('#creditReviewInlineError').innerText(),/минимум 12 символов/);
 assert.equal(await page.locator('#confirmPanel').isVisible(),false,'Invalid rating review must not submit');
 await page.locator('#creditReviewReason').fill('Изучена история погашений и соблюдены условия');
 await page.locator('#creditReviewSave').click();
 assert.equal(await page.locator('#confirmPanel').isVisible(),true,'Valid rating decision asks for confirmation');
 await page.locator('#confirmPanel .close').click();
 await page.locator('#profilePhoto').waitFor({state:'visible'});
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true,'Player profile overflows horizontally');
 await page.screenshot({path:'/tmp/scm-bank-dedicated-player-profile.png',fullPage:true});
 await page.locator('#bankHeaderBack').click();
 assert.equal(await page.locator('#clients').isVisible(),true,'Back must restore roster');
 assert.equal(await page.locator('#navigation').isVisible(),true,'Back must restore dock');
 await page.locator('nav [data-tab=workspace]').click();await page.locator('#workspaceLinks [data-role-target=journal]').click();await page.locator('.ledger-person-link').first().click();assert.match(await page.locator('#ledgerCustomerLabel').innerText(),/Клиент тест/);await page.locator('#clearLedgerCustomer').click();assert.equal(await page.locator('#ledgerCustomerFilter').isVisible(),false);
 await page.locator('nav [data-tab=workspace]').click();await page.locator('#workspaceLinks [data-role-target=settings]').click();await page.locator('#salaryTaxPercent').fill('13');assert.match(await page.locator('#salaryTaxExample').innerText(),/21.750|21 750|21,750/);await page.locator('#salaryTaxSave').click();await page.locator('#confirmAction').click();await page.locator('#confirmPanel').waitFor({state:'hidden'});assert.equal(requests.at(-1).action,'salary_tax');assert.equal(requests.at(-1).bps,1300);
  await page.setViewportSize({width:430,height:932});await page.locator('nav [data-tab=workspace]').click();await page.locator('#workspaceLinks [data-role-target=staff]').click();await page.locator('#hireOpen').click();await page.locator('#peopleQuery').fill('Новый');await page.locator('#peopleSearch').click();await page.locator('#peopleList button').click();assert.match(await page.locator('#confirmText').innerText(),/права администратора SCM Bot/);failOnce=true;await page.locator('#confirmAction').click();await page.locator('#retryPending').waitFor({state:'visible'});const first=requests.at(-1);await page.locator('#confirmPanel .close').click();await page.locator('#retryPending').click();await page.locator('#retryPending').waitFor({state:'hidden'});assert.deepEqual(requests.at(-1),first,'retry keeps exact request key and payload');
 await page.locator('nav [data-tab=workspace]').click();await page.locator('#workspaceLinks [data-role-target=loanSettings]').click();
 assert.match(await page.locator('#loanSettings').innerText(),/Условия кредитов/);
 assert.equal(await page.locator('#depositRules').isVisible(),false,'Deposit master must not appear in credit policy');
 await page.locator('#loan_customer_bps').fill('12.5');
 await page.locator('#loanRules button[type=submit]').click();
 await page.locator('#confirmAction').click();await page.locator('#confirmPanel').waitFor({state:'hidden'});
 assert.equal(requests.at(-1).action,'finance_section');assert.equal(requests.at(-1).section,'loans');
 assert.equal(requests.at(-1).changes.loan_customer_bps,1250);assert.equal(requests.at(-1).changes.loan_months,12);
 assert.equal(Object.hasOwn(requests.at(-1).changes,'deposits_enabled'),false,'Credit save must not overwrite deposits');
 await page.locator('nav [data-tab=workspace]').click();await page.locator('#workspaceLinks [data-role-target=offers]').click();
 assert.match(await page.locator('#offers').innerText(),/Условия вкладов/);
 await page.locator('#offerEditor [data-field=bps]').fill('4.25');await page.locator('#offerSave').click();await page.locator('#confirmAction').click();await page.locator('#confirmPanel').waitFor({state:'hidden'});
 assert.equal(requests.at(-1).action,'deposit_products');assert.equal(requests.at(-1).products[0].bps,425);
 await page.locator('#deposits_enabled').uncheck();
 await page.locator('#depositRules button[type=submit]').click();
 await page.locator('#confirmAction').click();await page.locator('#confirmPanel').waitFor({state:'hidden'});
 assert.equal(requests.at(-1).action,'finance_section');assert.equal(requests.at(-1).section,'deposits');
 assert.deepEqual(requests.at(-1).changes,{deposits_enabled:false},'Saving deposit availability does not overwrite products or loans');
 await page.locator('nav [data-tab=workspace]').click();await page.locator('#workspaceLinks [data-role-target=settings]').click();
 assert.equal(await page.locator('#loans_enabled').isVisible(),false,'Loan policy is a separate screen');
 await page.locator('#gameRulesForm button[type=submit]').click();
 await page.locator('#confirmAction').click();await page.locator('#confirmPanel').waitFor({state:'hidden'});
 assert.equal(requests.at(-1).section,'games');assert.ok(requests.at(-1).changes.games.slots);
 await page.locator('nav [data-tab=products]').click();
 assert.equal(await page.locator('#loanContracts').isVisible(),true);
 assert.equal(await page.locator('#depositContracts').isVisible(),true);
 await page.locator('#loanAmount').fill('1000');assert.match(await page.locator('#loanPreview').innerText(),/Каждый месяц/);await page.locator('#depositAmount').fill('1000');assert.match(await page.locator('#depositPreview').innerText(),/30/);
 for(const nextRole of ['manager','employee','customer']){role=nextRole;await page.evaluate(()=>document.getElementById('refresh').click());await page.waitForFunction(r=>document.getElementById('helloRole').textContent.includes(r),role==='manager'?'Руководитель':role==='employee'?'Сотрудник':'Личный');assert.equal(await page.locator('nav [data-tab=staff]').count(),0);assert.equal(await page.locator('nav [data-tab=settings]').count(),0);assert.equal(await page.locator('nav [data-tab=journal]').count(),0);assert.equal(await page.locator('nav [data-tab=applications]').count(),0);assert.equal(await page.locator('nav [data-tab=workspace]').count(),role==='customer'?0:1);if(role!=='customer'){await page.locator('nav [data-tab=workspace]').click();assert.equal(await page.locator('#workspaceLinks [data-role-target=staff]').count(),0);assert.equal(await page.locator('#workspaceLinks [data-role-target=settings]').count(),0);assert.equal(await page.locator('#workspaceLinks [data-role-target=journal]').count(),0);assert.equal(await page.locator('#workspaceLinks [data-role-target=applications]').count(),1);assert.equal(await page.locator('#workspaceLinks [data-role-target=offers]').count(),role==='manager'?1:0);}await page.locator('nav [data-tab=home]').click();assert.equal(await page.locator('#home').getAttribute('data-bank-role'),role,'Bank shows only signed role dashboard');if(role==='customer'){assert.equal(await page.locator('#referenceClient').isVisible(),true);assert.equal(await page.locator('#referenceDirector').isVisible(),false);assert.equal(await page.locator('#referenceEmployee').isVisible(),false);assert.equal(await page.locator('#quickRepay').isVisible(),true)}else{assert.equal(await page.locator('#referenceEmployee').isVisible(),true);assert.equal(await page.locator('#referenceDirector').isVisible(),false);assert.equal(await page.locator('#referenceStaffSalary').innerText().then(x=>x.includes('Е')),true)}await page.screenshot({path:`/tmp/scm-bank-${role}.png`,fullPage:true})}
 assert.equal(await page.locator('#myCreditScore').innerText(),'100%','Every customer starts with 100%');
 // The state read may time out on Bothost's remote PostgreSQL: retain the
 // working interface and show a readable error, never "signal timed out".
 await page.evaluate(async()=>{
  const original=window.fetch;
  window.fetch=async()=>{throw new DOMException('signal timed out','TimeoutError')};
  try{await load()}finally{window.fetch=original}
 });
 assert.equal(await page.locator('#content').isVisible(),true,'Timeout must not blank the bank dashboard');
 assert.match(await page.locator('#status').innerText(),/Банк отвечает слишком долго/);
 await page.evaluate(()=>document.getElementById('refresh').click());await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('SCM E Банк ·'));
 showLateScore=true;await page.evaluate(()=>document.getElementById('refresh').click());await page.waitForFunction(()=>document.getElementById('myCreditScore').textContent==='95%');
 assert.match(await page.locator('#creditExplanation').innerText(),/Просрочка/);
 // The employee recommends, but cannot issue bank money: only directors see
 // the final payout button, and no direct 'loan_approve' is posted from staff.
 showLateScore=false;loanApplication=true;role='employee';
 await page.evaluate(()=>document.getElementById('refresh').click());await page.locator('nav [data-tab=workspace]').click();await page.locator('#workspaceLinks [data-role-target=applications]').click();
 assert.match(await page.locator('#applicationList').innerText(),/Рейтинг 95%/);
 assert.equal(await page.locator('#applicationList button').filter({hasText:'Окончательно одобрить'}).count(),0);
 await page.locator('#applicationList button').filter({hasText:'Рекомендовать одобрение'}).click();
 await page.locator('#creditDecisionReason').fill('Просрочки изучены, условия приемлемы');
 await page.locator('#creditDecisionSend').click();
 assert.match(await page.locator('#confirmText').innerText(),/Кредит не будет выдан/);
 await page.locator('#confirmAction').click();
 await page.locator('#confirmPanel').waitFor({state:'hidden'});
 assert.equal(requests.at(-1).action,'loan_recommend_approve');
 assert.equal(requests.at(-1).contract_id,77);
 loanRecommended=true;role='director';
 await page.evaluate(()=>document.getElementById('refresh').click());await page.locator('nav [data-tab=workspace]').click();await page.locator('#workspaceLinks [data-role-target=applications]').click();
 await page.locator('#applicationList button').filter({hasText:'Окончательно одобрить и выдать Е'}).click();
 assert.match(await page.locator('#confirmText').innerText(),/Зачислить 1/);
 await page.locator('#confirmAction').click();
 await page.locator('#confirmPanel').waitFor({state:'hidden'});
 assert.equal(requests.at(-1).action,'loan_approve');
 assert.deepEqual(errors,[]);await browser.close();console.log('Bank browser: mobile/Fold/desktop layout, role navigation, explicit hiring, unchanged retry key, percentage conversion, loan/deposit previews passed');
})().catch(e=>{console.error(e);process.exit(1)});
