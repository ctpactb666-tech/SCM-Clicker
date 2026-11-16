process.chdir(require('path').resolve(__dirname,'../..'));
const fs=require('fs'),vm=require('vm'),assert=require('assert/strict');const {createCanvas,Image}=require('@napi-rs/canvas');
(async()=>{
 const canvas=createCanvas(1180,620),ctx=canvas.getContext('2d');let now=0,calls=0;
 const nodes=new Map();function $(id){if(!nodes.has(id))nodes.set(id,{hidden:false,textContent:'',style:{},classList:{toggle(){},add(){},remove(){}},listeners:{},addEventListener(k,fn){this.listeners[k]=fn},setPointerCapture(){}});return nodes.get(id);}
 class LocalImage extends Image{set src(value){super.src=fs.readFileSync('scm'+value);}get src(){return super.src;}}
 const context={console,Image:LocalImage,Date,Math,Map,Set,Promise,performance:{now:()=>now},screen:{w:1180,h:620},document:{hidden:false,querySelector:()=>$('.boxing-buttons')},window:{},ctx,$,soundOn:false,soundCtx:null,snap:{self:{uid:7,name:'Ivan Amen'},state:{gender:'male'},boxing:null},socialClock:0,keys:{},heldReleases:[],characterArt:null,items:{},tg:null,localStorage:{getItem:()=>null,setItem(){}},unlockAudio(){},arenaAudio(){},sound(){},toast(){},stop(){},closeSheet(){},clientPoint:(x,y)=>({x,y}),send(){throw Error('unexpected send')},requestKey:()=>String(++calls).padStart(20,'0'),api(){calls++;return Promise.reject(Error('offline'));},label(text,x,y,color,size){ctx.fillStyle=color;ctx.font=`bold ${size}px sans-serif`;ctx.textAlign='center';ctx.fillText(text,x,y);},rect(x,y,w,h,c){ctx.fillStyle=c;ctx.fillRect(x,y,w,h);}};
 vm.createContext(context);vm.runInContext(fs.readFileSync('scm/assets/city/boxing-engine.js','utf8'),context);vm.runInContext(fs.readFileSync('scm/assets/city/boxing-art.js','utf8'),context);await context.window.SCMBoxingArt.load();context.boxingArt=context.window.SCMBoxingArt;
 const source=fs.readFileSync('scm/city.js','utf8');const declarations=source.slice(source.indexOf('let localTraining='),source.indexOf('let combatBusy='));
 vm.runInContext(declarations+'\n'+source.slice(source.indexOf('function updateBoxing()'),source.indexOf('function boxingLobby()'))+'\nthis.testState=()=>({localTraining,boxingVisual,boxingQueued});',context);
 context.startTraining('male');for(let i=0;i<200;i++){now+=16.667;context.renderBoxing(now);}assert.equal(context.snap.boxing.starts_ms,0);
 const event={preventDefault(){},pointerId:1,currentTarget:$('boxingTouch')};$('jabButton').onpointerdown(event);assert.equal(context.snap.boxing.events.at(-1).stage,'windup');
 for(let i=0;i<10;i++){now+=16.667;context.renderBoxing(now);}assert(context.snap.boxing.fighters[1].health<100);assert.equal(calls,0);
 $('guardButton').onpointerdown(event);assert.equal(context.testState().localTraining.bout.fighters[0].guard,true);$('guardButton').listeners.pointerup(event);assert.equal(context.testState().localTraining.bout.fighters[0].guard,false);
 $('boxingTouch').onpointerdown({...event,clientX:500,clientY:400});$('boxingTouch').onpointerup({...event,clientX:500,clientY:300});
 context.testState().localTraining.finish(7,'knockout');context.renderBoxing(now+17);assert.equal($('boxingResult').hidden,false);assert.equal($('.boxing-buttons').hidden,true);
 $('boxingRematch').onclick();assert.equal(context.snap.boxing.status,'active');$('boxingLeave').onclick();assert.equal(context.snap.boxing,null);assert.equal(calls,0);
 console.log('UI integration: countdown, immediate input, local hit, held block, release, swipe, results, rematch and exit passed with zero network calls');
})().catch(e=>{console.error(e);process.exit(1)});
