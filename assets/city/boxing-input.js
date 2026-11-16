/* Pointer gestures use landscape game coordinates, including rotated WebViews. */
(function(root){
'use strict';
class Gestures {
 constructor(emit,threshold=24,clock=()=>performance.now()){this.clock=clock;this.emit=emit;this.threshold=threshold;this.pointers=new Map();}
 down(id,x,y,width){if(this.pointers.has(id))return;this.pointers.set(id,{x,y,at:this.clock(),hand:x<width/2?'left':'right',fired:false});}
 move(id,x,y){const p=this.pointers.get(id);if(!p||p.fired)return false;const dx=x-p.x,dy=y-p.y;if(Math.hypot(dx,dy)<this.threshold)return false;
 p.fired=true;const action=Math.abs(dy)>=Math.abs(dx)?(dy<0?'boxing_uppercut':'boxing_body'):'boxing_hook';this.emit(action,{hand:p.hand});return true;}
 up(id,x,y){const p=this.pointers.get(id);if(!p)return;this.move(id,x,y);if(!p.fired&&this.clock()-p.at<400)this.emit('boxing_jab',{hand:p.hand});this.pointers.delete(id);}
 cancel(id){this.pointers.delete(id);}
 clear(){this.pointers.clear();}
}
root.SCMBoxingInput={Gestures};if(typeof module!=='undefined')module.exports=root.SCMBoxingInput;
})(typeof window!=='undefined'?window:globalThis);
