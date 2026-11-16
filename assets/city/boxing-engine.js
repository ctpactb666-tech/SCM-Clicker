/* Network-independent, fixed-step training. No wallet, rewards or PvP authority. */
(function(root){
'use strict';
const moves={boxing_jab:{cost:8,recovery:.28,windup:.10,damage:6,reach:260},boxing_heavy:{cost:20,recovery:.65,windup:.22,damage:15,reach:230},boxing_hook:{cost:16,recovery:.48,windup:.16,damage:11,reach:240},boxing_uppercut:{cost:22,recovery:.60,windup:.20,damage:16,reach:210},boxing_body:{cost:14,recovery:.40,windup:.14,damage:9,reach:235}};
class Training {
 constructor(player,gender='male',random=Math.random){this.random=random;this.time=0;this.accumulator=0;this.nextBot=3.5;this.seq=0;this.pending=[];this.ends=123;this.finishedAt=null;
 this.bout={id:'training-'+Date.now(),local:true,mode:'bot',status:'active',winner:null,starts_ms:3000,remaining_ms:120000,server_ms:0,events:[],fighters:[{uid:player.uid,name:player.name,appearance:player.appearance||{}},{uid:0,name:gender==='female'?'Вега · бот':'Атлас · бот',appearance:{gender},is_bot:true}].map((f,i)=>({...f,health:100,stamina:100,ring_x:i?620:380,guard:false,dodge:false,guardUntil:0,dodgeUntil:0,ready:0,stats:{thrown:0,landed:0,blocked:0,damage:0}}))};
 }
 event(e){this.bout.events.push({...e,seq:++this.seq,at_ms:this.time*1000});this.bout.events=this.bout.events.slice(-32);}
 finish(winner,reason){if(this.bout.status==='finished')return;this.bout.status='finished';this.bout.winner=winner;this.bout.reason=reason;this.finishedAt=this.time;this.pending=[];for(const f of this.bout.fighters)f.guard=f.dodge=false;}
 input(index,action,direction=0,hand='left'){if(hand!=='left'&&hand!=='right')return false;const b=this.bout,f=b.fighters[index],other=b.fighters[1-index],t=this.time;if(b.status!=='active'||t<3)return false;
 if(action==='boxing_guard_release'){f.guardUntil=0;f.guard=false;return true;}
 if(action==='boxing_step'){if(direction!==1&&direction!==-1)return false;f.ring_x=Math.max(100,Math.min(900,f.ring_x+direction*4));f.ring_x=index?Math.max(other.ring_x+150,f.ring_x):Math.min(other.ring_x-150,f.ring_x);return true;}
 if(action==='boxing_guard'){if(this.pending.some(s=>s.index===index)||f.stamina<2)return false;f.guardUntil=t+.16;f.guard=true;return true;}
 if(action==='boxing_dodge'){if(this.pending.some(s=>s.index===index)||f.stamina<14||t<f.dodgeReady)return false;f.stamina-=14;f.dodgeUntil=t+.35;f.dodgeReady=t+.55;f.guardUntil=0;this.event({actor:f.uid,action,stage:'windup'});return true;}
 const move=moves[action];if(!move||t<f.ready||f.stamina<move.cost)return false;
 f.ready=t+move.recovery;f.stamina-=move.cost;f.guardUntil=0;f.dodgeUntil=0;f.stats.thrown++;
 this.pending.push({index,action,hand,at:t+move.windup});this.event({actor:f.uid,action,hand,stage:'windup'});return true;
 }
 tick(dt,controls={}){this.accumulator+=Math.min(.1,Math.max(0,dt));while(this.accumulator>=1/60){this.accumulator-=1/60;this.step(1/60,controls);}return this.bout;}
 step(dt,controls){const b=this.bout;if(b.status==='finished')return;this.time+=dt;const t=this.time;
 for(const f of b.fighters){f.guard=f.guardUntil>t;f.dodge=f.dodgeUntil>t;f.stamina=Math.max(0,Math.min(100,f.stamina+(f.guard?-10:12)*dt));}
 if(t>=3){if(controls.direction)this.input(0,'boxing_step',controls.direction);if(controls.guard)this.input(0,'boxing_guard');
 if(t>=this.nextBot){const bot=b.fighters[1],p=b.fighters[0],gap=bot.ring_x-p.ring_x,r=this.random();if(gap>218)this.input(1,'boxing_step',-1);else if(r<.08&&gap<205)this.input(1,'boxing_step',1);
 if(r<.12){bot.guardUntil=t+.55;}else if(r<.23)this.input(1,'boxing_dodge');else if(gap<265)this.input(1,r>.85?'boxing_uppercut':r>.65?'boxing_heavy':r>.45?'boxing_hook':'boxing_jab');this.nextBot=t+.30+this.random()*.45;}
 for(const strike of [...this.pending]){if(strike.at>t)continue;this.pending.splice(this.pending.indexOf(strike),1);const f=b.fighters[strike.index],victim=b.fighters[1-strike.index],m=moves[strike.action];let result='miss',damage=0;
 if(Math.abs(f.ring_x-victim.ring_x)<=m.reach){if(victim.dodgeUntil>strike.at)result='dodge';else{result=victim.guardUntil>strike.at?'block':'hit';damage=result==='block'?Math.max(1,Math.floor(m.damage/4)):m.damage;victim.health=Math.max(0,victim.health-damage);f.stats.damage+=damage;if(result==='hit')f.stats.landed++;else victim.stats.blocked++;}}
 this.event({actor:f.uid,target:victim.uid,action:strike.action,hand:strike.hand,stage:'impact',result,damage});if(victim.health===0){this.finish(f.uid,'knockout');break;}}
 }
 if(t>=this.ends&&b.status==='active'){const [a,c]=b.fighters;this.finish(a.health===c.health?null:a.health>c.health?a.uid:c.uid,'decision');}
 b.starts_ms=Math.max(0,(3-t)*1000);b.remaining_ms=Math.max(0,(this.ends-Math.max(3,t))*1000);b.server_ms=t*1000;
 }
}
root.SCMBoxingEngine={Training,moves};if(typeof module!=='undefined')module.exports=root.SCMBoxingEngine;
})(typeof window!=='undefined'?window:globalThis);
