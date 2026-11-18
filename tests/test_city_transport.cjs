const assert=require('node:assert/strict'),M=require('../assets/city/scene-models.js'),V=require('../assets/city/vehicle-models.js'),G=require('../assets/city/workshop-view.js');
const {createCanvas}=require('@napi-rs/canvas');globalThis.document={createElement:()=>createCanvas(1,1)};
const bounds=faces=>{const p=faces.flatMap(f=>f.points);return ['x','y','z'].map(k=>[Math.min(...p.map(p=>p[k])),Math.max(...p.map(p=>p[k]))]);};
for(const model of Object.keys(M.vehicleSpecs)){
 const o={x:0,y:0,angle:0,model,item:model,owner:7,color:'#5b707b',time:1000,_motion:{roll:0,steering:0}},baseline=M.vehicle({...o,viewYaw:0});
 assert(baseline.length>300);assert(!baseline.some(f=>f.name==='vehicle-reference'));assert(baseline.every(f=>f.points.every(p=>['x','y','z'].every(k=>Number.isFinite(p[k])))));
 for(const yaw of [Math.PI/4,Math.PI/2,Math.PI,Math.PI*1.5])assert.deepEqual(bounds(M.vehicle({...o,viewYaw:yaw})),bounds(baseline),'camera yaw cannot reshape '+model);
 const turned=M.vehicle({...o,_motion:{roll:1,steering:.35}}),rear=f=>f.name==='tire'&&f.points.every(p=>p.x<0),front=f=>f.name==='tire'&&f.points.every(p=>p.x>0);
 assert.deepEqual(baseline.filter(rear),turned.filter(rear));assert.notDeepEqual(baseline.filter(front),turned.filter(front));assert.notDeepEqual(baseline.filter(f=>f.name==='wheel-spoke'),turned.filter(f=>f.name==='wheel-spoke'));
 const open=M.vehicle({...o,door:1});assert.notDeepEqual(open.filter(f=>f.name==='driver-door'),baseline.filter(f=>f.name==='driver-door'));
 const cockpit=M.vehicle({...o,cockpit:true,mirrors:[createCanvas(192,96),createCanvas(192,96),createCanvas(192,96)]});assert(!cockpit.some(f=>['driver-glass','windshield','side-window','vehicle-reference'].includes(f.name)));assert.equal(cockpit.filter(f=>f.name==='side-mirror').length,2);assert(cockpit.some(f=>f.name==='rearview-mirror'&&f.image));assert(cockpit.some(f=>f.name==='instrument-cluster'&&f.image));assert(cockpit.some(f=>f.name==='driver-finger'));assert(cockpit.every(f=>f.vehicleOwner===7));
}
const police=M.vehicle({x:0,y:0,model:'police',time:1000});assert.equal(police.filter(f=>f.name==='police-lettering'&&f.image?.width===1024).length,2);assert.notDeepEqual(police.filter(f=>f.name==='lightbar').map(f=>f.color),M.vehicle({x:0,y:0,model:'police',time:1300}).filter(f=>f.name==='lightbar').map(f=>f.color));
const building={x:100,y:100,w:430,h:300,kind:'repair'},closed=G.exterior(building,0,1),opened=G.exterior(building,1,1);assert(closed.some(f=>f.name==='pitched-roof'));assert(closed.some(f=>f.name==='gate-slat'&&f.points.some(p=>p.z<5)));assert(opened.some(f=>f.name==='raised-slat'));assert(!closed.some(f=>f.name==='building'));
const phase=(name,t)=>G.transition({phase:name,at:0,duration:100},t);
assert(phase('approach',20).opening>0);
assert.equal(phase('approach',20).travel,0);
assert.equal(phase('enter',60).opening,1);
assert.deepEqual(phase('enter',100),{opening:0,travel:1});
assert.deepEqual(phase('leave',30),{opening:1,travel:0});
assert.deepEqual(phase('depart',100),{opening:0,travel:1});
console.log('OK seven physical vehicle profiles, invariant camera dimensions, wheelbase/steering/spin, cockpit windows/mirrors, police lettering/lights and overhead gates');
