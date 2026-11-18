// Production WebGL binding, texture lifetime, context-loss fallback and recovery.
const assert=require('node:assert/strict');
globalThis.SCMPerspectiveCamera=require('../assets/city/perspective-camera.js');
let draws=0,uploads=0,deleted=0,lastVertices,depth=false,layer;
const gl=new Proxy({
 createShader:()=>({}),getShaderParameter:()=>true,createProgram:()=>({}),getProgramParameter:()=>true,createBuffer:()=>({}),createTexture:()=>({}),
 enable:value=>{if(value==='DEPTH_TEST')depth=true;},getUniformLocation:(_,name)=>name,getAttribLocation:(_,name)=>name==='aClip'?0:1,
 texImage2D:()=>uploads++,deleteTexture:()=>deleted++,bufferData:(_,vertices)=>lastVertices=vertices,drawArrays:()=>draws++
},{get:(o,k)=>k in o?o[k]:/^[A-Z_0-9]+$/.test(k)?k:()=>{}});
const context=new Proxy({createLinearGradient:()=>({addColorStop(){}})},{get:(o,k)=>k in o?o[k]:()=>{}});
globalThis.document={createElement:()=>({width:1,height:1,style:{},events:{},getContext:kind=>kind==='webgl'?gl:context,addEventListener(k,fn){this.events[k]=fn;},remove(){}})};
const host={firstChild:null,insertBefore:c=>layer=c},renderer=require('../assets/city/perspective-renderer.js').create(host),camera=SCMPerspectiveCamera.cameraFor({x:0,y:0,angle:0},{yaw:0,pitch:0,zoom:1},'first');
const image={},quad={points:[{x:100,y:-20,z:20,u:0,v:1},{x:100,y:20,z:20,u:1,v:1},{x:100,y:20,z:70,u:1,v:0},{x:100,y:-20,z:70,u:0,v:0}],image},screen={w:915,h:412};
assert.equal(renderer.render(context,[quad,quad],camera,screen),'webgl');assert(depth);assert.equal(draws,1);assert.equal(uploads,1);assert.equal(lastVertices.length,120);assert(lastVertices.every(Number.isFinite));assert.equal(layer.width,915);assert.equal(layer.height,412);
renderer.render(context,[quad],camera,screen);assert.equal(uploads,1,'stable image must reuse its GPU texture');
for(let i=0;i<100;i++)renderer.render(context,[{...quad,image:{}}],camera,screen);assert(renderer.textureCount<=80);assert(deleted>0);
let prevented=false;const lostLayer=layer;lostLayer.events.webglcontextlost({preventDefault(){prevented=true;}});assert(prevented);assert.equal(renderer.backend,'software');assert.equal(renderer.render(context,[],camera,screen),'software');assert(lostLayer.hidden);
lostLayer.events.webglcontextrestored();assert.equal(renderer.render(context,[quad],camera,screen),'webgl');assert.notEqual(layer,lostLayer);renderer.hide();assert(layer.hidden);
console.log('OK WebGL depth/vertices, GPU texture reuse/bounds, context-loss fallback and restoration');
