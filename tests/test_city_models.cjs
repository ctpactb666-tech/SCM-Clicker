const assert=require('node:assert/strict'),M=require('../assets/city/scene-models.js'),combat=require('../assets/city/combat-view.js');
function valid(faces){assert(faces.length>100);for(const f of faces){assert(f.points.length>=3);assert(f.color.every(Number.isFinite));for(const p of f.points)for(const k of ['x','y','z'])assert(Number.isFinite(p[k]));}}
for(const model of Object.keys(M.vehicleSpecs))for(const angle of [0,Math.PI/2,Math.PI,Math.PI*1.5])valid(M.vehicle({x:100,y:200,model,key:model+angle,angle,time:1000,color:'#507a7b'}));
const pose={x:0,y:0,model:'g_class',key:'test',time:1000,_motion:{steering:0,roll:0}},straight=M.vehicle(pose),turned=M.vehicle({...pose,_motion:{steering:.4,roll:1}}),tires=mesh=>mesh.filter(f=>f.name==='tire').map(f=>f.points);
assert.deepEqual(tires(straight).slice(0,28),tires(turned).slice(0,28),'rear tires must not steer');assert.notDeepEqual(tires(straight).slice(28),tires(turned).slice(28));assert.notDeepEqual(straight.filter(f=>f.name==='wheel-spoke'),turned.filter(f=>f.name==='wheel-spoke'));
const open=M.vehicle({...pose,door:1});assert.notDeepEqual(open.filter(f=>f.name==='driver-door'),straight.filter(f=>f.name==='driver-door'));assert(open.filter(f=>f.name==='driver-door').some(f=>f.points.some(p=>p.y<-25)));
const g=M.vehicle({...pose,cockpit:true}),sedan=M.vehicle({...pose,model:'sedan',cockpit:true});assert(g.some(f=>f.name==='dual-display'));assert(sedan.some(f=>f.name==='gauge'));assert(g.some(f=>f.name==='driver-arm'));assert(!g.some(f=>f.name==='tire'));
const p={x:0,y:0,angle:0,key:'walker',time:1000,color:'#487768',bottom:'#34505a'},idle=M.human(p),walk=M.human({...p,x:2,time:1040});valid(idle);valid(walk);assert.notDeepEqual(idle.filter(f=>f.name==='shin').map(f=>f.points.map(a=>a.z)),walk.filter(f=>f.name==='shin').map(f=>f.points.map(a=>a.z)));assert(Math.max(...idle.flatMap(f=>f.points.map(a=>a.z)))<=31);assert(M.vehicleSpecs.g_class.L/M.HUMAN_HEIGHT>2.4);
const sit=M.human({...p,key:'seat',pose:'sit'});assert(Math.max(...sit.filter(f=>f.name==='head').flatMap(f=>f.points.map(a=>a.z)))<24);assert(sit.filter(f=>f.name==='shoe').every(f=>f.points.every(a=>a.z>=0)));
for(const angle of [Math.PI/2,Math.PI,Math.PI*1.5])assert.notDeepEqual(M.human({...p,key:'face'+angle,angle}).find(f=>f.name==='eye').points,idle.find(f=>f.name==='eye').points);
const feedback=combat.create();assert.equal(feedback.latest,null);feedback.receive([{seq:1,damage:0,until:101}],1000,100);assert.equal(feedback.latest,null);const hit={seq:2,damage:40,hit_zone:'head',target_id:'p1',tx:10,ty:20,tz:27,until:101};feedback.receive([hit,hit],1100,100);assert.equal(feedback.count,2);assert.equal(feedback.latest.hit_zone,'head');assert.equal(feedback.hitAt({id:'p1'}),1100);feedback.receive([{...hit,seq:3,until:90}],1200,100);assert.equal(feedback.latest.seq,2);
const camera={x:0,y:0,z:27,yaw:0,pitch:0};assert.deepEqual(combat.aim(camera,{x:0,y:0,uid:1},[],200,'first'),{yaw:0,pitch:0});assert(Math.abs(combat.cylinder(camera,{x:1,y:0,z:0},{x:40,y:0},2.3,25,30,200)-37.7)<1e-8);assert.equal(combat.cylinder(camera,{x:1,y:0,z:0},{x:40,y:0},3.8,11,25,200),null);
console.log('OK 28 vehicle poses, steering/spin, hinged doors, distinct cockpits, articulated gait, seated dimensions, 360-degree faces and confirmed-only headshot feedback');

// Directional materials must follow the actual outward side, including behind views.
const images=[{view:0},{view:1},{view:2},{view:3}];globalThis.SCMCharacterArt={ready:true,texture:(_,v)=>images[v]};
const textured=M.human({...p,angle:0,key:'textured',_motion:{phase:0,amount:0}}),heads=textured.filter(f=>f.name==='head'),avg=f=>f.points.reduce((s,p)=>s+p.x,0)/f.points.length;
assert(heads.some(f=>avg(f)>1.7&&f.photoView===0));assert(heads.some(f=>avg(f)<-1.7&&f.photoView===1));
const stride=M.human({...p,angle:0,key:'textured-stride',_motion:{phase:Math.PI/2,amount:1}});assert(stride.filter(f=>f.name==='shin').every(f=>!f.image&&f.points.every(p=>Number.isFinite(p.u)&&Number.isFinite(p.v))));
console.log('OK directional face materials and clean skin/clothing on moving limbs');
const named = (mesh, name) => mesh.filter(face => face.name === name);
const shortSleeves = M.human({...p,garment:'tshirt'});
const longSleeves = M.human({...p,garment:'shirt'});
const lowestSleeve = mesh => Math.min(...named(mesh,'sleeve').flatMap(face => face.points.map(point => point.z)));
assert(lowestSleeve(longSleeves)<lowestSleeve(shortSleeves));
assert(named(textured,'neck').every(face => !face.image),'the character atlas must not spill onto the neck');
assert(named(textured,'shoulder').length>0 && named(textured,'elbow').length>0);
const indoorOverview = M.human({...p,detail:false});
assert(indoorOverview.every(face => !face.image),'room overview should render clean material colours');
