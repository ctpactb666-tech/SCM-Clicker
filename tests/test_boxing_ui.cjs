process.chdir(require('path').resolve(__dirname,'../..'));
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');const {createCanvas,Image}=require('@napi-rs/canvas');
(async()=>{
 const canvas=createCanvas(1180,620),ctx=canvas.getContext('2d');let now=0,calls=0;
 const nodes=new Map();function $(id){if(!nodes.has(id))nodes.set(id,{hidden:false,textContent:'',style:{},attrs:{},classList:{toggle(){},add(){},remove(){}},listeners:{},setAttribute(k,v){this.attrs[k]=v},addEventListener(k,fn){this.listeners[k]=fn},setPointerCapture(){}});return nodes.get(id);}
 class LocalImage extends Image{set src(value){super.src=fs.readFileSync('scm'+value);}get src(){return super.src;}}
 const saved=new Map();
 const context={console,Image:LocalImage,Date,Math,Map,Set,Promise,performance:{now:()=>now},screen:{w:1180,h:620},document:{hidden:false,querySelector:()=>$('.boxing-buttons')},window:{},ctx,$,soundOn:false,soundCtx:null,snap:{self:{uid:7,name:'Ivan Amen'},state:{gender:'male'},boxing:null},socialClock:0,keys:{},heldReleases:[],characterArt:null,items:{},tg:null,localStorage:{getItem:k=>saved.get(k)||null,setItem:(k,v)=>saved.set(k,v)},unlockAudio(){},arenaAudio(){},sound(){},toast(){},stop(){},closeSheet(){},ask(a,b,fn){fn()},clientPoint:(x,y)=>({x,y}),send(){throw Error('unexpected send')},requestKey:()=>String(++calls).padStart(20,'0'),api(){calls++;return Promise.reject(Error('offline'));},label(text,x,y,color,size){ctx.fillStyle=color;ctx.font=`bold ${size}px sans-serif`;ctx.textAlign='center';ctx.fillText(text,x,y);},rect(x,y,w,h,c){ctx.fillStyle=c;ctx.fillRect(x,y,w,h);}};
 vm.createContext(context);for(const file of ['boxing-input.js','boxing-engine.js','boxing-art.js'])vm.runInContext(fs.readFileSync('scm/assets/city/'+file,'utf8'),context);
 await context.window.SCMBoxingArt.load();context.boxingArt=context.window.SCMBoxingArt;
 const source=fs.readFileSync('scm/city.js','utf8');const declarations=source.slice(source.indexOf('let boxingTutorial='),source.indexOf('let combatBusy='));
 vm.runInContext(declarations+'\n'+source.slice(source.indexOf('function updateBoxing()'),source.indexOf('function boxingLobby()'))+'\nthis.testState=()=>({localTraining,boxingVisual,boxingQueued,boxingStep,boxingTutorial});',context);
 const advance=n=>{for(let i=0;i<n;i++){now+=16.667;context.renderBoxing(now);}};
 context.startTraining('male');assert.equal(context.testState().boxingTutorial,true);advance(200);assert.equal(context.testState().localTraining.time,0);$('boxingTutorialDone').onclick();assert.equal(saved.get('scmBoxingGesturesV1'),'1');advance(200);assert.equal(context.snap.boxing.starts_ms,0);
 const pointer=(id,x,y)=>({preventDefault(){},pointerId:id,clientX:x,clientY:y,currentTarget:$('boxingTouch')});
 $('boxingTouch').onpointerdown(pointer(1,250,200));$('boxingTouch').onpointerup(pointer(1,250,200));assert.equal(context.snap.boxing.events.at(-1).hand,'left');advance(20);
 $('boxingTouch').onpointerdown(pointer(2,950,200));$('boxingTouch').onpointermove(pointer(2,950,250));assert.equal(context.snap.boxing.events.at(-1).action,'boxing_body');assert.equal(context.snap.boxing.events.at(-1).hand,'right');$('boxingTouch').onpointerup(pointer(2,950,250));advance(30);
 $('guardButton').onpointerdown(pointer(3,50,550));assert.equal(context.testState().localTraining.bout.fighters[0].guard,true);
 $('boxingTouch').onpointerdown(pointer(4,900,250));$('boxingTouch').onpointermove(pointer(4,900,200));assert.equal(context.snap.boxing.events.at(-1).action,'boxing_uppercut');$('boxingTouch').onpointerup(pointer(4,900,200));$('guardButton').listeners.pointerup(pointer(3,50,550));assert.equal(context.testState().localTraining.bout.fighters[0].guard,false);
 advance(45);const initialX=context.snap.boxing.fighters[0].ring_x;$('boxRight').onpointerdown(pointer(5,200,550));advance(10);$('boxRight').listeners.pointerup(pointer(5,200,550));assert(context.snap.boxing.fighters[0].ring_x>initialX);
 // Direction labels remain relative to the opponent when the user occupies corner two.
 context.snap.self.uid=0;assert.equal(context.boxingToward(),-1);context.snap.self.uid=7;
 const count=context.snap.boxing.events.length;$('boxingTouch').onpointerdown(pointer(6,200,200));$('boxingTouch').listeners.pointercancel(pointer(6,200,200));$('boxingTouch').onpointerup(pointer(6,200,200));assert.equal(context.snap.boxing.events.length,count);
 context.testState().localTraining.finish(7,'knockout');context.renderBoxing(now+17);assert.equal($('boxingResult').hidden,false);assert.equal($('.boxing-buttons').hidden,true);assert.equal($('boxingTouch').hidden,true);
 $('boxingRematch').onclick();assert.equal(context.snap.boxing.status,'active');assert.equal(context.testState().boxingTutorial,false);$('boxingReturn').onclick();assert.equal(context.snap.boxing,null);assert.equal(calls,0);
 const html=fs.readFileSync('scm/city.html','utf8');const controls=html.match(/<div class="boxing-buttons">([\s\S]*?)<\/div>/)[1];assert.equal((controls.match(/<button /g)||[]).length,4);assert(!/jabButton|heavyButton|hookButton|uppercutButton/.test(controls));
 // Exercise production inverse viewport transform, rather than assuming portrait gestures.
 const coords={rotatedView:true,physicalWidth:626};vm.createContext(coords);vm.runInContext(source.slice(source.indexOf('function clientPoint('),source.indexOf('function resize(')),coords);const a=coords.clientPoint(400,900),b=coords.clientPoint(460,900);assert.equal(b.y-a.y,-60);assert.equal(b.x-a.x,0);
 console.log('UI: tutorial pause, two hands, body shot, block + swipe, hold movement, both corners, cancel, rotated coordinates, results, rematch and exit passed; zero network calls');
})().catch(e=>{console.error(e);process.exit(1)});
