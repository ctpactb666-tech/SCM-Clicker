/* Local driving prediction. Speeds are SCM map units per second. */
(function(root){
'use strict';
const ratios=[3.60,2.15,1.50,1.14,.89,.72];
const profiles={
 compact:{idle:850,redline:6200,radius:.30,finalDrive:8.1,response:.92},
 sedan:{idle:850,redline:6500,radius:.32,finalDrive:8.0,response:1.00},
 sport:{idle:950,redline:7400,radius:.34,finalDrive:8.3,response:1.14},
 g_class:{idle:750,redline:5600,radius:.39,finalDrive:9.5,response:1.02},
 gt_r:{idle:950,redline:7300,radius:.35,finalDrive:8.2,response:1.23},
 hyper:{idle:1050,redline:8000,radius:.36,finalDrive:8.8,response:1.32},
 police:{idle:800,redline:6400,radius:.32,finalDrive:8.1,response:1.08}
};
const shiftDuration=.20;
const clamp=(n,min,max)=>Math.max(min,Math.min(max,n));

function create(){
 let model=null,gear=1,rpm=0,shift=0,cooldown=0,range='P';

 function update({vehicle,speed,cap,throttle,brake,hasFuel,dt}){
  const profile=profiles[vehicle]||profiles.sedan;
  if(model!==vehicle){
   model=vehicle;gear=1;rpm=profile.idle;shift=0;cooldown=0;range='P';
  }
  const pedal=clamp(Math.abs(throttle),0,1);
  const kmh=Math.abs(speed)*.22;
  const counterBraking=throttle*speed<0;
  const powered=hasFuel&&pedal>0&&!brake&&!counterBraking;
  const direction=Math.abs(speed)>.15?Math.sign(speed):Math.sign(throttle);
  const wheelRpm=kmh/3.6/profile.radius*60/(2*Math.PI);
  range=direction<0?'R':direction>0?'D':'N';
  shift=Math.max(0,shift-dt);
  cooldown=Math.max(0,cooldown-dt);
  if(range!=='D'||kmh<2){
   gear=1;shift=0;cooldown=0;
  }else if(!cooldown&&hasFuel){
   const engineRpm=wheelRpm*profile.finalDrive*ratios[gear-1];
   const up=profile.redline*(.66+.21*pedal);
   const down=profile.redline*(.27+.07*pedal);
   const nextRpm=gear>1?wheelRpm*profile.finalDrive*ratios[gear-2]:Infinity;
   const next=rpm>up&&gear<ratios.length?gear+1:engineRpm<down&&nextRpm<up*.92?gear-1:gear;
   if(next!==gear){
    gear=next;shift=shiftDuration;cooldown=.48;
   }
  }
  const ratio=range==='R'?2.9:ratios[gear-1];
  const coupledRpm=wheelRpm*profile.finalDrive*ratio;
  const launchRpm=profile.idle+(powered?pedal*1050:0);
  const rpmTarget=hasFuel?clamp(Math.max(coupledRpm,launchRpm),profile.idle,profile.redline):0;
  rpm+=(rpmTarget-rpm)*(1-Math.exp(-dt/(shift>0?.065:.13)));

  const stop=brake||counterBraking;
  const reverseCap=Math.min(cap*.45,18/.22);
  const target=stop?0:throttle<0?-pedal*reverseCap:pedal*cap;
  const revBand=clamp((rpm-profile.idle)/(profile.redline-profile.idle),0,1);
  const torque=.62+.38*Math.sin(Math.PI*revBand);
  const mechanicalAdvantage=.60+.40*ratio/ratios[0];
  const engagement=shift>0?.36+.64*(1-shift/shiftDuration):1;
  const rate=stop?cap*4:!pedal?cap*.65:hasFuel
   ?cap*.78*profile.response*torque*mechanicalAdvantage*engagement
   :cap*.95;
  return speed+Math.sign(target-speed)*Math.min(Math.abs(target-speed),rate*dt);
 }
 return {
  update,
  reset(){model=null;gear=1;rpm=0;shift=0;cooldown=0;range='P';},
  get rpm(){return rpm;},
  get redline(){return profiles[model]?.redline||profiles.sedan.redline;},
  get gear(){return range==='D'?String(gear):range;}
 };
}
root.SCMVehicleDrive={create};
if(typeof module!=='undefined')module.exports=root.SCMVehicleDrive;
})(typeof window!=='undefined'?window:globalThis);
