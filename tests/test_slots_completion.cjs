// Production inline controller: delayed state responses must not block or rewind spins.
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const path=require('node:path');
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return{promise,resolve,reject}};
const tick=()=>new Promise(setImmediate);
async function scenario(animated){
 const nodes=new Map(),storage=new Map(),stateRequests=[],spins=[],motions=[];
 const classes=()=>({add(){},remove(){},toggle(){}});
 function element(){return{style:{setProperty(){}},dataset:{},classList:classes(),clientHeight:180,clientWidth:300,value:100,children:[],textContent:'',setAttribute(){},append(...v){this.children.push(...v)},replaceChildren(...v){this.children=v},addEventListener(){},showModal(){this.open=true},close(){this.open=false},getBoundingClientRect(){return{}},remove(){},set innerHTML(v){this.firstElementChild=element()},animate(frames,options){motions.push({frames,options});return{finished:Promise.resolve(),cancel(){},playbackRate:1}}}}
 const node=id=>{if(!nodes.has(id))nodes.set(id,element());return nodes.get(id)},reels=[element(),element(),element()];
 const document={hidden:false,documentElement:element(),body:element(),getElementById:node,querySelector:()=>null,querySelectorAll:s=>s==='.reel'?reels:[],createElement:element,addEventListener(){}};
 const snapshot=(balance=1000)=>({balance,jackpot:10000,config:{stakes:[100,500]},bank_rules:{},history:[],recent:[],today:0});
 const grid=[['🍋','🍋','🍋'],['🍒','🔔','💎'],['SCM','SCM★','🍒']];
 const receipt=(id,balance=1300)=>({id,date:'2026-11-17T00:00:00Z',balance,jackpot:10004,stake:100,won:400,net:300,title:'Лимоны',grid,symbols:grid[1],lines:1,line_results:[{row_index:0,won:400}],math_version:'scm-reels-64-v2'});
 const context={document,window:{innerHeight:800,addEventListener(){},matchMedia:()=>({matches:!animated})},ResizeObserver:class{observe(){}},localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},performance:{now:()=>1000},crypto:{randomUUID:()=> 'request-key-'+(spins.length+1)},AbortSignal:{timeout:()=>undefined},setTimeout:fn=>setImmediate(fn),clearTimeout:clearImmediate,setInterval:()=>0,clearInterval(){},console,fetch:async(url,options)=>{if(url.endsWith('/state')){const d=deferred();stateRequests.push(d);return{ok:true,json:()=>d.promise}}if(url.endsWith('/spin')){const d=deferred();spins.push({d,ticket:JSON.parse(options.body)});return{ok:true,json:()=>d.promise}}return{ok:false}}};
 vm.createContext(context);
 let source=fs.readFileSync(path.join(__dirname,'../slots.html'),'utf8').match(/<script>\s*('use strict';[\s\S]*?)<\/script>/)[1];
 source=source.replace("refresh().then(()=>{if(pending)","/* test initial refresh */ Promise.resolve().then(()=>{if(pending)");
 source+='\nwindow.test={run,refresh,singleSpin,setLines:n=>{selectedLines=n},get:()=>({busy,pending,state}),setState:v=>{state=v;initialResultShown=true;render()}};';
 vm.runInContext(source,context);const test=context.window.test;test.setState(snapshot());await tick();
 // Exact all-in numbers from the reported Android screen: three integer line bets.
 test.setState(snapshot(17059943));test.setLines(3);node('all').onclick();
 assert.equal(Number(node('bet').value),5686647);assert.match(node('spin').textContent,/17[\s\u00a0]059[\s\u00a0]941/);
 test.singleSpin();assert.equal(node('confirm').open,true);assert.match(node('confirmText').textContent,/Остаток: 2 Е/);node('confirm').close();
 test.setLines(1);test.setState(snapshot());node('bet').value=100;
 // A committed receipt unlocks immediately even if the following history request hangs.
 const first=test.run();await tick();assert.equal(spins.length,1);assert(test.get().busy);spins[0].d.resolve(receipt(1));await first;
 assert.equal(test.get().busy,false);assert.equal(test.get().pending,null);assert.equal(test.get().state.balance,1300);assert.equal(node('spin').disabled,false);assert.match(node('spin').textContent,/КРУТИТЬ/);assert.equal(stateRequests.length,1);
 assert.equal(test.get().state.history[0].id,1);assert.equal(test.get().state.today,1);
 reels.forEach((r,i)=>assert.equal(r.dataset.symbol,grid[1][i]));if(animated)assert.equal(motions.length,6);
 // A duplicate call while the next paid request is in flight does not charge again.
 const second=test.run();await tick();await test.run();assert.equal(spins.length,2);assert(test.get().busy);
 // A state response from the previous spin must not restore the old wallet.
 stateRequests[0].resolve(snapshot(900));await tick();await tick();assert.equal(test.get().state.balance,1300);
 spins[1].d.resolve(receipt(2,1600));await second;assert.equal(test.get().state.balance,1600);assert.equal(test.get().busy,false);
 // Out-of-order history refreshes must not overwrite a newer response either.
 const newer=test.refresh();await tick();stateRequests[2].resolve(snapshot(1700));await newer;stateRequests[1].resolve(snapshot(1200));await tick();await tick();assert.equal(test.get().state.balance,1700);
 // A state failure after payout cannot turn a successful spin into an error.
 const third=test.run();await tick();spins[2].d.resolve(receipt(3,2000));await third;stateRequests[3].reject(Error('history timeout'));await tick();await tick();assert.equal(test.get().state.balance,2000);assert.equal(test.get().busy,false);assert.match(node('spin').textContent,/КРУТИТЬ/);
 // An uncertain paid request retains the original key for safe recovery.
 const fourth=test.run();await tick();spins[3].d.reject(Error('network timeout'));await fourth;const key=test.get().pending.request_key;assert(key);assert.equal(test.get().busy,false);
 const retry=test.run();await tick();assert.equal(spins[4].ticket.request_key,key);spins[4].d.resolve({...receipt(4,2300),replayed:true});await retry;assert.equal(test.get().pending,null);assert.equal(test.get().state.balance,2300);
 console.log('OK slots completion, stale state, duplicates and recovery; animated='+animated);
}
const watchdog=setTimeout(()=>{console.error('Timed out: slot completion is still waiting for history');process.exit(1)},3000);
(async()=>{await scenario(false);await scenario(true)})().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>clearTimeout(watchdog));
