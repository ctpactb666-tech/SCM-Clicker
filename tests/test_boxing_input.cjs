const assert=require('node:assert/strict');
const {Gestures}=require('../assets/city/boxing-input.js');
let passed=0;function test(name,fn){fn();passed++;console.log('OK',name)}
function fixture(){const events=[],g=new Gestures((action,data)=>events.push({action,...data}));return{g,events}}
test('tap chooses left or right hand',()=>{const{g,events}=fixture();g.down(1,100,200,1000);g.up(1,102,203);g.down(2,900,200,1000);g.up(2,900,200);assert.deepEqual(events,[{action:'boxing_jab',hand:'left'},{action:'boxing_jab',hand:'right'}]);});
test('swipes fire at threshold without waiting for release',()=>{for(const [dx,dy,action]of [[50,0,'boxing_hook'],[-50,0,'boxing_hook'],[0,-50,'boxing_uppercut'],[0,50,'boxing_body']]){const{g,events}=fixture();g.down(1,100,200,1000);g.move(1,100+dx,200+dy);assert.equal(events[0].action,action);g.move(1,200,350);g.up(1,200,350);assert.equal(events.length,1);}});
test('small finger jitter is a tap',()=>{const{g,events}=fixture();g.down(1,100,200,1000);g.move(1,110,205);assert.equal(events.length,0);g.up(1,110,205);assert.equal(events[0].action,'boxing_jab');});
test('two fingers retain their own hand and start points',()=>{const{g,events}=fixture();g.down(1,100,200,1000);g.down(2,900,200,1000);g.move(2,900,150);g.up(1,100,200);g.up(2,900,150);assert.deepEqual(events,[{action:'boxing_uppercut',hand:'right'},{action:'boxing_jab',hand:'left'}]);});
test('hand remains chosen when finger crosses center',()=>{const{g,events}=fixture();g.down(1,490,200,1000);g.move(1,550,200);assert.equal(events[0].hand,'left');});
test('cancelled tap and unknown releases never punch',()=>{const{g,events}=fixture();g.down(1,100,200,1000);g.cancel(1);g.up(1,100,200);g.up(99,0,0);assert.equal(events.length,0);});
test('clearing on blur prevents delayed taps',()=>{const{g,events}=fixture();g.down(1,100,200,1000);g.down(2,900,200,1000);g.clear();g.up(1,100,200);g.up(2,900,200);assert.equal(events.length,0);});
test('holding a stationary finger does not release a late punch',()=>{let now=0;const events=[],g=new Gestures((a)=>events.push(a),24,()=>now);g.down(1,100,200,1000);now=1000;g.up(1,100,200);assert.equal(events.length,0);});
console.log(passed+' gesture scenarios passed');
