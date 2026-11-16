const assert=require('node:assert/strict');
const {Training}=require('../assets/city/boxing-engine.js');
let passed=0;function test(name,fn){fn();passed++;console.log('OK',name);}
function game(){const g=new Training({uid:7,name:'Ivan',appearance:{gender:'male'}},'male',()=>.5);g.time=4;g.nextBot=999;return g;}
function advance(g,seconds,controls){for(let i=0;i<Math.ceil(seconds*60);i++)g.tick(1/60,controls);}
test('countdown refuses early punches',()=>{const g=new Training({uid:7});assert.equal(g.input(0,'boxing_jab'),false);});
test('punch begins synchronously; contact follows in 100ms',()=>{const g=game();assert.equal(g.input(0,'boxing_jab'),true);assert.equal(g.bout.events[0].stage,'windup');assert.equal(g.bout.fighters[1].health,100);advance(g,.12);assert.equal(g.bout.fighters[1].health,94);});
test('recovery does not create an input backlog',()=>{const g=game();g.input(0,'boxing_jab');for(let i=0;i<100;i++)assert.equal(g.input(0,'boxing_jab'),false);assert.equal(g.pending.length,1);advance(g,.3);assert.equal(g.input(0,'boxing_jab'),true);});
test('range checked on contact, retreat evades',()=>{const g=game();g.input(0,'boxing_jab');for(let i=0;i<10;i++)g.input(1,'boxing_step',1);advance(g,.12);assert.equal(g.bout.fighters[1].health,100);assert.equal(g.bout.events.at(-1).result,'miss');});
test('block held with the other finger reduces damage',()=>{const g=game();g.input(1,'boxing_jab');advance(g,.12,{guard:true});assert.equal(g.bout.fighters[0].health,99);assert.equal(g.bout.fighters[0].stats.blocked,1);});
test('release and dodge work independently',()=>{const g=game();g.input(0,'boxing_guard');g.input(0,'boxing_guard_release');assert.equal(g.bout.fighters[0].guard,false);g.input(0,'boxing_dodge');g.input(1,'boxing_jab');advance(g,.12);assert.equal(g.bout.fighters[0].health,100);});
test('all five attacks, energy and damage',()=>{for(const [move,damage]of [['boxing_jab',6],['boxing_hook',11],['boxing_uppercut',16],['boxing_heavy',15],['boxing_body',9]]){const g=game();g.bout.fighters[0].ring_x=420;assert(g.input(0,move));advance(g,.25);assert.equal(g.bout.fighters[1].health,100-damage);assert.equal(g.bout.fighters[0].stats.landed,1);}});
test('fighters cannot overlap or leave the ring',()=>{const g=game();advance(g,10,{direction:1});assert.equal(g.bout.fighters[1].ring_x-g.bout.fighters[0].ring_x,150);advance(g,10,{direction:-1});assert.equal(g.bout.fighters[0].ring_x,100);});
test('knockout ends combat and records winner',()=>{const g=game();g.bout.fighters[1].health=6;g.input(0,'boxing_jab');advance(g,.12);assert.equal(g.bout.status,'finished');assert.equal(g.bout.winner,7);assert.equal(g.bout.reason,'knockout');assert.equal(g.input(1,'boxing_jab'),false);});
test('round ends with decision or draw',()=>{const g=game();g.time=122.98;g.bout.fighters[1].health=80;advance(g,.05);assert.equal(g.bout.winner,7);assert.equal(g.bout.reason,'decision');const d=game();d.time=122.98;advance(d,.05);assert.equal(d.bout.winner,null);});
test('long frame does not fast forward hidden fight',()=>{const g=game();g.tick(30);assert(g.time<4.2);});
test('bot finishes a full round without network',()=>{const g=new Training({uid:7},'female',()=>.5);advance(g,126);assert.equal(g.bout.status,'finished');assert(g.bout.fighters[1].stats.thrown>0);});
console.log(passed+' scenarios passed');
