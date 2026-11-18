const assert=require('node:assert/strict'),art=require('../assets/city/first-person-art.js');
for(const mode of ['pistol','rifle'])for(const screen of [{w:1280,h:720},{w:915,h:412},{w:720,h:1280}]){
 const input={mode,screen,time:1000,motion:0,attack:{weapon:mode,at:1000,seq:1}},idle=art.pose(input);assert.equal(idle.muzzle.x,screen.w/2);assert.equal(idle.muzzle.y,screen.h/2);assert(idle.flash);
 const raised=art.pose({...input,time:1025});assert(raised.rotation<0);assert(raised.kick>0);assert(raised.muzzle.y<idle.muzzle.y,'recoil lifts the barrel');assert.equal(art.pose({...input,time:1100}).flash,false);assert.equal(art.pose({...input,time:1400}).rotation,0);assert.equal(art.pose({...input,time:1400}).slide,0);
 assert.equal(art.pose({...input,time:1400,reloading:true,reloadPhase:0}).dy,0);
 const reload=art.pose({...input,time:1400,reloading:true,reloadPhase:.5});assert(reload.dy>idle.dy+100);assert.equal(art.pose({...input,time:1400,reloading:true,reloadPhase:1}).dy,0);
 const stale=art.pose({...input,attack:{weapon:mode==='pistol'?'rifle':'pistol',at:1000,seq:2}});assert.equal(stale.flash,false);assert.equal(stale.kick,0);
}
assert(art.profiles.pistol.recovery>art.profiles.rifle.recovery);assert(art.pose({mode:'pistol',screen:{w:1280,h:720},time:1045,attack:{weapon:'pistol',at:1000}}).slide>0);assert.equal(art.pose({mode:'rifle',screen:{w:1280,h:720},time:1045,attack:{weapon:'rifle',at:1000}}).slide,0);
console.log('OK barrel/reticle alignment at three screen sizes, distinct recoil/recovery, pistol slide, reload and no stale flashes');
