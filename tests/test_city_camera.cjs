const assert=require('node:assert/strict'),view=require('../assets/city/camera-view.js').create(),art=require('../assets/city/city-art.js');
view.down(1,{x:100,y:100});assert.equal(view.move(1,{x:102,y:101},1,art.unproject),false);assert(!view.detached);assert(!view.up(1));
view.down(1,{x:100,y:100});assert(view.move(1,{x:220,y:140},1,art.unproject));const offset=art.project(view.offset.x,view.offset.y);assert(Math.abs(offset.x+120)<1e-9);assert(Math.abs(offset.y+40)<1e-9);assert(view.up(1));view.reset();assert(!view.detached);
view.down(1,{x:100,y:100});view.down(2,{x:200,y:100});view.move(2,{x:300,y:100},1,art.unproject);assert(view.zoom>1);assert(view.up(2));view.up(1);for(let i=0;i<100;i++)view.wheel(-100);assert.equal(view.zoom,1.8);for(let i=0;i<100;i++)view.wheel(100);assert.equal(view.zoom,.65);view.reset();assert.equal(view.zoom,1);assert.equal(view.offset.x,0);assert.equal(view.offset.y,0);console.log('OK camera pan, tap slop, pinch, wheel, bounds and reset');
// View changes reset the visual camera without mutating a player position.
view.setMode('overview',.7);assert.equal(view.cycle(.7),'first');assert.equal(view.yaw,.7);
view.down(1,{x:10,y:10});view.move(1,{x:110,y:40},1,art.unproject);view.up(1);
assert(Math.abs(view.yaw-1.3)<1e-9);assert(Math.abs(view.pitch-.12)<1e-9);assert.deepEqual(view.offset,{x:0,y:0});
const forward=view.inputVector(0,-1);assert(Math.abs(forward.x-Math.cos(1.3))<1e-9);assert(Math.abs(forward.y-Math.sin(1.3))<1e-9);
view.setMode('third',0);view.followCar(Math.PI-.01);view.followCar(-Math.PI+.01);assert(Math.abs(view.yaw-.02)<1e-9);view.followCar(null);view.followCar(1);assert(Math.abs(view.yaw-.02)<1e-9);
view.reset(-.2);assert.equal(view.mode,'third');assert.equal(view.yaw,-.2);assert.equal(view.pitch,0);assert.equal(view.cycle(),'overview');
const math=require('../assets/city/perspective-camera.js');globalThis.SCMPerspectiveCamera=math;const renderer=require('../assets/city/perspective-renderer.js');
for(const yaw of [0,Math.PI/2,Math.PI,-1.4])for(const pitch of [-.4,0,.4]){
 const c=math.cameraFor({x:100,y:200,angle:yaw},{yaw,pitch,zoom:1},'first');
 for(const [sx,sy]of [[640,360],[200,200],[1000,600]]){const r=math.rayAt(sx,sy,c,1280,720),p=math.screenPoint({x:c.x+r.x*300,y:c.y+r.y*300,z:c.z+r.z*300},c,1280,720);assert(Math.abs(p.x-sx)<1e-8);assert(Math.abs(p.y-sy)<1e-8);}
 const near=math.clipPoint({x:c.x+Math.cos(yaw)*c.near,y:c.y+Math.sin(yaw)*c.near,z:c.z}, {...c,pitch:0},1280,720);assert(Math.abs(near.z+near.w)<1e-8);
}
const self={x:100,y:100,angle:0},settings={yaw:0,pitch:0,zoom:1},open=math.cameraFor(self,settings,'third'),wall=math.cameraFor(self,settings,'third',[{x:30,y:80,w:10,h:40}]);assert(wall.x>open.x);assert(wall.x>47);assert.deepEqual(self,{x:100,y:100,angle:0});
const c=math.cameraFor(self,settings,'first'),clipped=renderer.clipped([{x:99,y:90,z:0,u:0,v:0},{x:110,y:90,z:0,u:1,v:0},{x:110,y:110,z:60,u:1,v:1},{x:99,y:110,z:60,u:0,v:1}],c);assert.equal(clipped.length,4);assert(clipped.every(p=>p.depth>=c.near&&p.depth<=c.far));assert(clipped.some(p=>p.depth===c.near));
console.log('OK mode cycle, look/strafe, wrapped vehicle follow, projection/rays, wall collision and near clipping');

const boom={fraction:1,dt:1/60};
const blocked=math.cameraFor(self,{...settings,boom},'third',[{x:55,y:80,w:1,h:40}]);
assert(blocked.x>60,'thin obstacle stops the boom before contact');
const clearing=math.cameraFor(self,{...settings,boom},'third');
assert(clearing.x<blocked.x && clearing.x>open.x,'the boom returns gradually');
