'use strict';
(function(){
const $=id=>document.getElementById(id);
// Only the original dancing-couple video supplies background audio.
// Telegram WebView may block autoplay with sound until the first gesture.
const heroVideo=$('heroVideo');
const hero=$('home')?.querySelector('.hero');
const heroSoundToggle=$('heroSoundToggle');
let videoWantsPlay=true;
// A single controller follows page navigation and Telegram app visibility.
let syncHeroVideoPlayback=()=>{};
if(heroVideo){
 heroVideo.muted=false;
 heroVideo.volume=1;
 // Video sound is the only audio source; there is no background music file.
 // When the browser permits, drive speaker diaphragms from the actual bass
 // frequency of the playing video, keeping its original sound audible.
 const reduceSpeakerMotion=window.matchMedia('(prefers-reduced-motion: reduce)');
 let heroAudioContext=null,heroAnalyser=null,bassFrame=0,lastBassFrame=0,previousBass=.12;
 let bassLastNonzero=0;
 const onVisibleHome=()=>!document.hidden&&(!document.body.dataset.page||document.body.dataset.page==='home');
 const videoAudible=()=>onVisibleHome()&&!heroVideo.paused&&!heroVideo.muted&&heroVideo.volume>0;
 const stopBassAnimation=()=>{
  if(bassFrame){cancelAnimationFrame(bassFrame);bassFrame=0;}
  hero?.style.removeProperty('--scm-speaker-bass');
  hero?.style.removeProperty('--scm-speaker-scale');
  hero?.style.removeProperty('--scm-speaker-ring-scale');
  hero?.style.removeProperty('--scm-speaker-ring-opacity');
  hero?.classList.remove('audio-reactive');
  previousBass=.12;
 };
 const runBassAnimation=()=>{
  if(!heroAnalyser||!heroAudioContext||heroAudioContext.state!=='running'||!videoAudible()||reduceSpeakerMotion.matches){stopBassAnimation();return;}
  if(bassFrame)return;
  const bands=new Uint8Array(heroAnalyser.frequencyBinCount);
  const sample=timestamp=>{
   bassFrame=0;
   if(!videoAudible()||!heroAnalyser||heroAudioContext.state!=='running'||reduceSpeakerMotion.matches){stopBassAnimation();return;}
   if(timestamp-lastBassFrame>=42){
    lastBassFrame=timestamp;
    try{
     heroAnalyser.getByteFrequencyData(bands);
     let total=0;
     // At fftSize 256, bins 1–12 cover the low/mid bass range.
     const count=Math.min(13,bands.length);
     for(let i=1;i<count;i++)total+=bands[i];
     const raw=total/Math.max(1,count-1)/255;
     if(raw>.022)bassLastNonzero=timestamp;
     // Android WebView can return silent analyser samples during playback.
     const bassAvailable=timestamp-bassLastNonzero<1100;
     hero.classList.toggle('audio-reactive',bassAvailable);
     previousBass=previousBass*.5+Math.min(1,raw*3.15)*.5;
     if(bassAvailable){
      const level=Math.max(.18,previousBass);
      // Precompute CSS values: older WebView doesn't support calc multiplication.
      hero.style.setProperty('--scm-speaker-scale',(1+level*.47).toFixed(3));
      hero.style.setProperty('--scm-speaker-ring-scale',(1+level*.22).toFixed(3));
      hero.style.setProperty('--scm-speaker-ring-opacity',(0.22+level*.7).toFixed(3));
     }else{
      hero.style.removeProperty('--scm-speaker-scale');
      hero.style.removeProperty('--scm-speaker-ring-scale');
      hero.style.removeProperty('--scm-speaker-ring-opacity');
     }
    }catch(e){stopBassAnimation();return;}
   }
   bassFrame=requestAnimationFrame(sample);
  };
  bassFrame=requestAnimationFrame(sample);
 };
 const initVideoBass=()=>{
  if(reduceSpeakerMotion.matches||!heroVideo||!hero||!onVisibleHome())return;
  if(heroAudioContext){
   if(heroAudioContext.state==='suspended'){
    heroAudioContext.resume().then(runBassAnimation).catch(()=>{hero.classList.remove('audio-reactive')});
   }else runBassAnimation();
   return;
  }
  const AC=window.AudioContext||window.webkitAudioContext;
  if(!AC)return;
  try{
   const ctx=new AC();
   heroAudioContext=ctx;
   // Only reroute the audio after WebAudio is running, to avoid muting
   // video when Telegram's autoplay restrictions block an AudioContext.
   Promise.resolve(ctx.resume()).then(()=>{
    if(ctx.state!=='running')return;
    const source=ctx.createMediaElementSource(heroVideo);
    const analyser=ctx.createAnalyser();
    analyser.fftSize=256;analyser.smoothingTimeConstant=.76;
    source.connect(analyser);
    analyser.connect(ctx.destination);
    heroAnalyser=analyser;
    bassLastNonzero=0;
    hero.classList.remove('audio-reactive');
    runBassAnimation();
   }).catch(()=>{
    hero.classList.remove('audio-reactive');
   });
  }catch(e){hero.classList.remove('audio-reactive');}
 };
 const syncVideoSound=()=>{
  const muted=heroVideo.muted||heroVideo.volume===0;
  if(heroSoundToggle){
   heroSoundToggle.dataset.muted=String(muted);
   heroSoundToggle.setAttribute('aria-pressed',String(muted));
   heroSoundToggle.setAttribute('aria-label',muted?'Включить звук видео':'Выключить звук видео');
   heroSoundToggle.title=muted?'Включить звук видео':'Выключить звук видео';
  }
  hero?.classList.toggle('music-active',onVisibleHome()&&!heroVideo.paused&&!muted&&!heroVideo.ended);
  if(muted||heroVideo.paused||document.hidden)stopBassAnimation();
  else runBassAnimation();
 };
 const playVideo=()=>{
  if(!onVisibleHome()||!videoWantsPlay||!heroVideo.paused)return;
  const pending=heroVideo.play();
  if(pending&&typeof pending.catch==='function')pending.catch(()=>{
   // Telegram may require a direct tap to start video with sound.
  });
 };
 syncHeroVideoPlayback=()=>{
  if(!onVisibleHome()){
   // Pause the media itself, not merely mute it: Android WebView must stop
   // decoding frames and producing audio while another tab is shown.
   stopBassAnimation();
   hero?.classList.remove('music-active');
   if(!heroVideo.paused)heroVideo.pause();
   if(heroAudioContext&&heroAudioContext.state==='running'){
    // Rapid tab changes can race an in-flight suspend(). Resume again if
    // the player already returned to Home before suspension completed.
    heroAudioContext.suspend().then(()=>{
     if(onVisibleHome())heroAudioContext.resume().then(runBassAnimation).catch(()=>{});
    }).catch(()=>{});
   }
   return;
  }
  // Keep the user's muted/unmuted selection and the current playback
  // position. Telegram may require another user gesture for sound.
  if(heroAudioContext&&heroAudioContext.state==='suspended'){
   heroAudioContext.resume().then(()=>{
    if(onVisibleHome())runBassAnimation();
   }).catch(()=>{});
  }
  if(heroVideo.paused)playVideo();
  else syncVideoSound();
 };
 heroSoundToggle?.addEventListener('pointerdown',event=>event.stopPropagation());
 heroSoundToggle?.addEventListener('click',()=>{
  heroVideo.muted=!heroVideo.muted;
  syncVideoSound();
  if(!heroVideo.muted)initVideoBass();
  playVideo();
 });
 heroVideo.addEventListener('volumechange',syncVideoSound);
 heroVideo.addEventListener('play',syncVideoSound);
 heroVideo.addEventListener('playing',syncVideoSound);
 heroVideo.addEventListener('pause',syncVideoSound);
 heroVideo.addEventListener('error',syncVideoSound);
 hero?.addEventListener('pointerdown',()=>{
  initVideoBass();
  if(!heroVideo.paused)return;
  playVideo();
 },{passive:true});
 document.addEventListener('visibilitychange',syncHeroVideoPlayback);
 window.addEventListener('pagehide',()=>{
  stopBassAnimation();
  if(!heroVideo.paused)heroVideo.pause();
 });
 syncVideoSound();
 playVideo();
}

const tg=window.Telegram&&window.Telegram.WebApp;
try{tg&&tg.ready();tg&&tg.expand();}catch(e){}
let state=null,taskData=null,inventoryData=null,adminData=null,adminTaskData=null;
let currentPage='home',prizeTab='possible',inventoryTab='active',rotation=0,spinning=false,timer=null,soundOn=true;
let activeWheelAnimation=null;
let pendingSpinKey=null;
// Sound is always enabled at full app output: users control device volume.
const soundVolume=1;
let paintedWheelSignature='';
let renderedPrizeListSignature=null,renderedHistorySignature=null;
// Reuse the same approved classic gold 3D coin on the wallet, the spin
// cost and the actual wheel canvas. Keep canvas fallback until asset loads.
const goldCoinArt=new Image();
goldCoinArt.onload=()=>{paintedWheelSignature='';if(state)drawWheel()};
goldCoinArt.src='/roulette-gold-coin.svg?v=20261031-gold3d';

let adminHistoryOffset=0;
let adminHistoryUser=null,adminHistorySearch='',adminHistoryVersion=0;
const adminHistoryUsers=new Map();
let adminEditorIndex=-1;
const icons={e:'<span class="e-coin e-coin-list" aria-label="Е-баллы">Е</span>',free:'🎟️',gift:'🎁',boost:'⚡',pass:'🎟️',coupon:'🎫'};
const taskIcons={visit_bot:'🏠',taps:'👆',clicker_registered:'🎮',collection:'🏆',chat_member:'👥',referrals:'💌'};
const kindLabels={e:'Е-баллы',free:'Бесплатный прокрут',gift:'Подарок',boost:'×2 к доходу за тап',pass:'Бесплатный пропуск гостя на сбор за Е',coupon:'Купон или промокод'};
const rarityLabels={common:'Обычный',rare:'Редкий',epic:'Эпический',legendary:'Легендарный'};
const taskKindLabels={visit_bot:'Вход в SCM Bot',taps:'Клики в Clicker',clicker_registered:'Аккаунт Clicker',collection:'Участие в сборе',chat_member:'Участие в основном чате',referrals:'Приглашённые друзья'};
const palette=['#a809ea','#e98008','#0665e7','#d91677','#13a85a','#6b28d2','#e34b21','#884bd5','#e1aa10','#17a1c2','#ed38a6','#6e26e1'];
const fmt=n=>Number(n||0).toLocaleString('ru-RU');
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const at=s=>esc(s);
const dateStr=t=>{try{return new Date(t.endsWith('Z')?t:t+'Z').toLocaleString('ru-RU',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'})}catch(e){return t}};
let toastTimeout=null;
function notify(text){const x=$('toast');x.textContent=String(text);x.classList.add('visible');clearTimeout(toastTimeout);toastTimeout=setTimeout(()=>x.classList.remove('visible'),3500)}
async function api(path,method='GET',data){
 const opts={method,credentials:'same-origin',cache:'no-store',headers:{'X-Telegram-Init-Data':tg&&tg.initData||''}};
 if(data!==undefined){opts.headers['Content-Type']='application/json';opts.body=JSON.stringify(data);}
 // A stalled Telegram WebView request must never leave the wheel spinning
 // forever. A timed-out POST may still have committed server-side, so the
 // spin idempotency key is intentionally retained for the next retry.
 const controller=typeof AbortController==='function'?new AbortController():null;
 if(controller)opts.signal=controller.signal;
 const timeout=controller?setTimeout(()=>controller.abort(),18000):null;
 let res;
 try{res=await fetch(path,opts)}
 catch(err){
  if(err&&err.name==='AbortError')throw Error('Сервер не ответил вовремя');
  throw err;
 }finally{if(timeout!==null)clearTimeout(timeout)}
 let out={};try{out=await res.json()}catch(e){}
 if(!res.ok){
  if(out.secondary_profile_forbidden===true||out.registration_required===true||out.account_blocked===true){
   // Close the game view even if profile #2 was selected after opening it.
   $('app').hidden=true;
   $('bottomNav').hidden=true;
   $('boot').hidden=false;
   $('boot').innerHTML='<div class="boot-glow">⛔</div><h1>Игра недоступна</h1>'+
     '<p>'+esc(out.error)+'</p><p>Вернитесь в SCM Bot, выберите основной профиль и откройте рулетку заново.</p>';
  }
  if(out.registration_required===true){
   $('boot').innerHTML='<div class="boot-glow">🏷️</div><h1>Нужна регистрация SCM</h1><p>'+esc(out.error)+'</p><p><a href="https://t.me/Scm_maria" target="_blank" rel="noopener">💬 Связаться с администратором SCM</a></p>';
  }
  const error=Error(out.error||'Ошибка сервера: '+res.status);
  error.status=res.status;error.registrationRequired=out.registration_required===true;throw error
 }
 return out;
}
// Telegram WebView sometimes prevents document/body scrolling. Keep one
// independent scroll surface for every page and every admin editor.
function updateVisibleViewport(){
 const viewport=window.visualViewport;
 const height=(viewport&&Number.isFinite(viewport.height)&&viewport.height>280)
  ?viewport.height:window.innerHeight;
 if(Number.isFinite(height)&&height>280){
  document.documentElement.style.setProperty('--scm-viewport-height',Math.round(height)+'px');
  const header=document.querySelector('.topbar');
  const bar=document.getElementById('bottomNav');
  const headerHeight=header?.getBoundingClientRect().height||58;
  const navHeight=bar?.hidden?76:(bar?.getBoundingClientRect().height||76);
  const usable=height-headerHeight-navHeight;
  // Avoid clipping the hero title on unusually short Telegram windows.
  // This fallback is never needed on normal-height phones.
  document.body.classList.toggle('home-compact-scroll',usable<520);
  if(document.body.dataset.page==='wheel'){
   requestAnimationFrame(()=>{
    const app=$('app'),panel=document.querySelector('#wheel .spin-panel');
    if(!app||!panel)return;
    const nav=$('bottomNav').getBoundingClientRect().height;
    const available=app.clientHeight-nav-panel.getBoundingClientRect().height-32;
    document.documentElement.style.setProperty('--scm-wheel-size',
     Math.max(64,Math.min(app.clientWidth-36,available))+'px');
   });
  }
 }
}
updateVisibleViewport();
if(typeof ResizeObserver!=='undefined'){
 const wheelLayoutObserver=new ResizeObserver(updateVisibleViewport);
 wheelLayoutObserver.observe(document.querySelector('#wheel .spin-panel'));
}
window.addEventListener('resize',updateVisibleViewport,{passive:true});
if(window.visualViewport)window.visualViewport.addEventListener('resize',updateVisibleViewport,{passive:true});
if(tg&&tg.onEvent){
 try{tg.onEvent('viewportChanged',updateVisibleViewport)}catch(e){}
}
function scrollContentTop(){
 const content=$('app');
 if(content)content.scrollTop=0;
 // Harmless compatibility fallback when the browser uses document scrolling.
 try{window.scrollTo({top:0,behavior:'instant'})}catch(e){try{window.scrollTo(0,0)}catch(_){}}
}
function showRegistrationGuide(){
 if($('registrationOverlay'))$('registrationOverlay').hidden=false;
}
async function checkRegistration(){
 const btn=$('registrationCheck');
 btn.disabled=true;btn.textContent='⏳ Проверяем…';
 try{
  const fresh=await api('/api/roulette/state');
  state=fresh;render();
  if(state.registered){
   $('registrationOverlay').hidden=true;
   notify('✅ Игровой ник и тег подтверждены. Теперь можно крутить рулетку!');
  }else{
   notify('Регистрация ещё не найдена. Сначала укажите ник и тег в группе.');
  }
 }catch(error){notify(error.message||'Не удалось проверить регистрацию')}
 finally{btn.disabled=false;btn.textContent='✅ ПРОВЕРИТЬ РЕГИСТРАЦИЮ'}
}
$('registrationCheck').addEventListener('click',checkRegistration);
$('registrationBot').addEventListener('click',()=>{
 if(tg&&typeof tg.close==='function')tg.close();
 else notify('Вернитесь в SCM Bot в Telegram');
});
$('registrationLater').addEventListener('click',()=>{$('registrationOverlay').hidden=true});
function goto(page){
 if(!state||!['home','wheel','tasks','prizes','admin'].includes(page))return;
 if(spinning&&page!==currentPage)return;
 if(page==='admin'&&!state.is_super)return;
 document.querySelectorAll('.page').forEach(x=>x.classList.toggle('active',x.id===page));
 document.querySelectorAll('#bottomNav [data-nav]').forEach(b=>{
  b.classList.toggle('active',b.dataset.nav===page);
  if(b.dataset.nav===page)b.setAttribute('aria-current','page');
  else b.removeAttribute('aria-current');
 });
 currentPage=page;document.body.dataset.page=page;scrollContentTop();
 updateVisibleViewport();
 syncHeroVideoPlayback();
 if(page==='tasks')loadTasks();
 if(page==='prizes'){
  if(prizeTab==='mine')loadInventory();
  if(prizeTab==='history')refreshState(false);
 }
 if(page==='admin')loadAdmin();
 if(page==='home')loadHallOfFame();
 if((page==='wheel'||page==='tasks')&&!state.registered)showRegistrationGuide();
}
document.addEventListener('click',e=>{
 const nav=e.target.closest('[data-nav]');
 if(nav){goto(nav.dataset.nav);return;}
 const tab=e.target.closest('[data-prizetab]');
 if(tab){prizeTab=tab.dataset.prizetab;setPrizeTab();return}
 const inventory=e.target.closest('[data-inventorytab]');
 if(inventory&&prizeTab==='mine'){
  inventoryTab=inventory.dataset.inventorytab==='used'?'used':'active';
  renderInventory();
 }
});
$('helpBtn').addEventListener('click',()=>{$('helpOverlay').hidden=false});
$('closeHelp').addEventListener('click',()=>{$('helpOverlay').hidden=true});
function setPrizeTab(){
 if(!['possible','mine','history'].includes(prizeTab))prizeTab='possible';
 const prizeHeadings={
  possible:['🎁 Возможные призы','Настоящие шансы и действующие призы рулетки'],
  mine:['🎁 Мои призы','Полученные награды, пропуска и усилители'],
  history:['📜 История вращений','Списания, выигрыши и результат каждого прокрута']
 };
 $('prizeHeading').textContent=prizeHeadings[prizeTab][0];
 $('prizeSubheading').textContent=prizeHeadings[prizeTab][1];
 document.querySelectorAll('[data-prizetab]').forEach(b=>b.classList.toggle('selected',b.dataset.prizetab===prizeTab));
 $('possibleList').hidden=prizeTab!=='possible';
 $('myPrizePanel').hidden=prizeTab!=='mine';
 $('historyList').hidden=prizeTab!=='history';
 if(prizeTab==='mine')loadInventory();
 if(prizeTab==='history'&&!spinning)refreshState(false);
}
function sectors(){return state?state.config.prizes.filter(p=>p.active&&(p.weight>0||p.chance_percent!=null)&&Number(p.chance||0)>0):[]}
function drawCanvasECoin(c,x,y,r){
 if(goldCoinArt.complete&&goldCoinArt.naturalWidth>0){
  c.drawImage(goldCoinArt,x-r,y-r,r*2,r*2);
  return;
 }
 c.save();c.translate(x,y);
 c.shadowColor='#ffca35';c.shadowBlur=r*.5;
 const gold=c.createRadialGradient(-r*.4,-r*.5,r*.1,0,0,r);
 gold.addColorStop(0,'#fff9ae');gold.addColorStop(.23,'#ffdc47');
 gold.addColorStop(.58,'#f3a01e');gold.addColorStop(.85,'#b35d0b');gold.addColorStop(1,'#ffe774');
 c.beginPath();c.arc(0,0,r,0,Math.PI*2);c.fillStyle=gold;c.fill();
 c.shadowBlur=0;c.lineWidth=Math.max(1,r*.085);c.strokeStyle='#ffe7a1';c.stroke();
 c.beginPath();c.arc(0,0,r*.79,0,Math.PI*2);c.lineWidth=Math.max(1,r*.055);c.strokeStyle='#ba7319';c.stroke();
 c.font='900 '+Math.round(r*1.43)+'px Arial,sans-serif';
 c.fillStyle='#8c3801';c.strokeStyle='#ffec88';c.lineWidth=Math.max(1,r*.035);
 c.textAlign='center';c.textBaseline='middle';c.strokeText('Е',-r*.05,r*.08);c.fillText('Е',-r*.05,r*.08);
 c.restore();
}

function drawGiftIcon(c,x,y,r,kind){
 c.save();c.translate(x,y);
 c.shadowColor='#210333';c.shadowBlur=r*.28;
 if(kind==='boost'){
  c.beginPath();c.moveTo(-r*.05,-r);c.lineTo(-r*.75,r*.08);c.lineTo(-r*.15,r*.03);
  c.lineTo(-r*.44,r);c.lineTo(r*.81,-r*.19);c.lineTo(r*.13,-r*.15);c.lineTo(r*.44,-r);
  c.closePath();const g=c.createLinearGradient(-r,-r,r,r);g.addColorStop(0,'#fff5b4');g.addColorStop(.4,'#ffc82b');g.addColorStop(1,'#ed6a07');
  c.fillStyle=g;c.fill();c.strokeStyle='#fff3a4';c.lineWidth=r*.085;c.stroke();
 }else if(kind==='free'||kind==='pass'){
  c.rotate(-.10);
  c.fillStyle='#2b7bfd';c.strokeStyle='#9ae9ff';c.lineWidth=r*.11;
  c.beginPath();c.roundRect(-r,-r*.65,2*r,1.3*r,r*.22);c.fill();c.stroke();
  c.strokeStyle='#d2f1ff';c.lineWidth=r*.10;c.setLineDash([r*.1,r*.13]);
  c.beginPath();c.moveTo(0,-r*.55);c.lineTo(0,r*.55);c.stroke();c.setLineDash([]);
  c.font='900 '+Math.round(r*.98)+'px Arial';c.textAlign='center';c.textBaseline='middle';
  c.fillStyle='#fffad5';c.fillText(kind==='pass'?'★':'⟳',0,r*.05);
 }else{
  const box=c.createLinearGradient(-r,-r,r,r);
  box.addColorStop(0,'#fff18b');box.addColorStop(.27,'#ff4fe0');box.addColorStop(.70,'#c009b6');box.addColorStop(1,'#6d0d91');
  c.fillStyle=box;c.strokeStyle='#ffcf6f';c.lineWidth=r*.09;
  c.beginPath();c.roundRect(-r*.85,-r*.42,r*1.7,r*1.28,r*.16);c.fill();c.stroke();
  c.fillStyle='#ffe06b';c.fillRect(-r*.16,-r*.43,r*.32,r*1.29);
  c.fillStyle='#fce4ff';c.beginPath();c.roundRect(-r,-r*.62,2*r,r*.31,r*.12);c.fill();
  c.strokeStyle='#fff5a3';c.lineWidth=r*.15;
  c.beginPath();c.moveTo(0,-r*.66);c.bezierCurveTo(-r*1.12,-r*.7,-r*.8,-r*1.35,0,-r*.86);
  c.bezierCurveTo(r*.8,-r*1.35,r*1.12,-r*.7,0,-r*.66);c.stroke();
 }
 c.restore();
}
// Preserve original prize titles in inventory and win receipts.
// Only the small wheel sectors use compact display titles.
function wheelDisplayTitle(prize,count){
 if(prize.kind==='e')return fmt(prize.amount);
 if(count>=15){
  const compact={free:'ПРОКРУТ',pass:'ГОСТЬ',boost:'×2 ТАП',coupon:'КУПОН',gift:'ПРИЗ'};
  return compact[prize.kind]||'ПРИЗ';
 }
 if(prize.kind==='free')return 'БЕСПЛАТНЫЙ ПРОКРУТ';
 if(prize.kind==='pass')return 'ПРОПУСК ГОСТЯ';
 if(prize.kind==='boost'&&/доход|тап/i.test(prize.title||''))return '×2 ДОХОД ЗА ТАП';
 return String(prize.title||'ПРИЗ').replace(/[\u{1F300}-\u{1FAFF}\u2600-\u27BF\uFE0F]/gu,'').trim()||'ПРИЗ';
}
function wheelLabelLines(ctx,title,maxWidth,maxLines=3){
 const words=String(title||'ПРИЗ').trim().toUpperCase().split(/\s+/).filter(Boolean);
 const lines=[];let current='';
 for(const word of words){
  const candidate=current?current+' '+word:word;
  if(current&&ctx.measureText(candidate).width>maxWidth){lines.push(current);current=word;}
  else current=candidate;
 }
 if(current)lines.push(current);
 if(lines.length>maxLines){
  lines.splice(maxLines-1,lines.length-maxLines+1,lines.slice(maxLines-1).join(' '));
 }
 return (lines.length?lines:['ПРИЗ']).map(line=>{
  if(ctx.measureText(line).width<=maxWidth)return line;
  const original=line;
  while(line.length>1&&ctx.measureText(line+'…').width>maxWidth)line=line.slice(0,-1);
  return line===original?line:line+'…';
 });
}
function drawWheel(){
 const cvs=$('wheelCanvas'),c=cvs.getContext('2d');if(!c||!state)return;
 const d=cvs.width,mid=d/2,r=d/2-13,items=sectors(),count=items.length||1;
 const signature=JSON.stringify(items.map(p=>[p.id,p.kind,p.amount,p.title,p.weight,p.active,p.rarity,p.chance_percent]));
 if(signature===paintedWheelSignature)return;
 paintedWheelSignature=signature;c.clearRect(0,0,d,d);
 const colors=[
  ['#ff9e20','#d76b07','#762600'],['#279fff','#0457e9','#041e88'],
  ['#ff46cb','#cf008e','#5e064c'],['#26da7e','#009550','#004534'],
  ['#b759ff','#6f12cc','#320459'],['#ff6d55','#d91e35','#6a0823'],
  ['#ffbb33','#dd8900','#763a00'],['#329cfa','#0059d8','#043878'],
  ['#ed41ef','#9300bf','#45045c'],['#24d58e','#007d73','#023c44'],
  ['#f55477','#ca1359','#5c0934'],['#9e76ff','#5613c1','#2b0c61']
 ];
 const sweep=2*Math.PI/count,iconSize=Math.max(23,Math.min(49,Math.round(210/count+16)));
 // Decorative golden backplate underneath the 3D wedges.
 c.save();const back=c.createRadialGradient(mid-r*.25,mid-r*.4,10,mid,mid,r);
 back.addColorStop(0,'#fff4b3');back.addColorStop(.42,'#b86d12');back.addColorStop(.96,'#ffe075');back.addColorStop(1,'#6a2509');
 c.beginPath();c.arc(mid,mid,r,0,Math.PI*2);c.fillStyle=back;c.fill();c.restore();
 for(let i=0;i<count;i++){
  const p=items[i],start=-Math.PI/2+i*sweep,end=start+sweep,m=start+sweep/2;
  c.save();c.beginPath();c.moveTo(mid,mid);c.arc(mid,mid,r-8,start,end);c.closePath();c.clip();
  const rarity=p.rarity||'common';
   const col=rarity==='legendary'?['#ff8565','#d31c41','#58091b']:
    rarity==='rare'?['#ffe37b','#dfaa20','#633300']:
    rarity==='epic'?['#c77eff','#8223c6','#310651']:colors[i%colors.length];
   const gx=mid+Math.cos(m)*r*.65,gy=mid+Math.sin(m)*r*.65;
  const g=c.createLinearGradient(mid,mid,gx,gy);
  g.addColorStop(0,col[2]);g.addColorStop(.40,col[1]);g.addColorStop(.72,col[0]);g.addColorStop(1,col[1]);
  c.fillStyle=g;c.fillRect(0,0,d,d);
  const beam=c.createRadialGradient(mid+Math.cos(m)*r*.8,mid+Math.sin(m)*r*.8,r*.02,mid,mid,r*1.07);
  beam.addColorStop(0,'#ffffff44');beam.addColorStop(.34,'#ffffff13');beam.addColorStop(1,'#07071c33');
  c.fillStyle=beam;c.fillRect(0,0,d,d);
  c.beginPath();c.arc(mid,mid,r*.91,start+.06,end-.06);
  c.strokeStyle='#fffcb5a9';c.lineWidth=8;c.shadowColor='#ffed97';c.shadowBlur=6;c.stroke();c.shadowBlur=0;
  c.beginPath();c.arc(mid,mid,r*.53,start+.06,end-.06);
  c.strokeStyle='#00000037';c.lineWidth=4;c.stroke();
  c.restore();
  c.beginPath();c.moveTo(mid+Math.cos(start)*r*.30,mid+Math.sin(start)*r*.30);
  c.lineTo(mid+Math.cos(start)*(r-8),mid+Math.sin(start)*(r-8));
  c.strokeStyle='#ffed9d';c.lineWidth=6;c.shadowColor='#3d1300';c.shadowBlur=6;c.stroke();c.shadowBlur=0;
  // Icons, titles, and E values stay tied to real server prize metadata.
  c.save();c.translate(mid+Math.cos(m)*r*.70,mid+Math.sin(m)*r*.70);
  c.rotate(m+Math.PI/2);
  c.textAlign='center';c.textBaseline='middle';
  if(p.kind==='e')drawCanvasECoin(c,0,-iconSize*.85,iconSize*.72);
  else drawGiftIcon(c,0,-iconSize*.85,iconSize*.8,p.kind);
  c.shadowColor='#130017';c.shadowBlur=5;c.fillStyle='#fff';
  const label=wheelDisplayTitle(p,count);
  const subtitle=p.rarity==='legendary'?'★ ЛЕГЕНДА':p.rarity==='rare'?'★ РЕДКИЙ':p.rarity==='epic'?'✦ ЭПИК':p.kind==='e'?'е-баллов':p.kind==='boost'?fmt(p.amount)+' мин':'';
  // Restrict text to the width of the inner wedge, not its outer border.
  const safeRadius=r*.55;
  const maxTextWidth=Math.max(46,Math.min(r*.76,2*safeRadius*Math.sin(sweep/2)*.91));
  let fontSize=Math.max(13,Math.min(29,Math.round(216/count+2)));
  const maxLines=count>=11?2:3;
  let lines=[];
  while(fontSize>=13){
   c.font='900 '+fontSize+'px Arial,sans-serif';
   lines=wheelLabelLines(c,label,maxTextWidth,maxLines);
   if(!lines.some(line=>line.endsWith('…')))break;
   if(fontSize===13)break;
   fontSize--;
  }
  const labelY=lines.length===1?fontSize*.32:-fontSize*.20;
  lines.forEach((line,index)=>{
   const y=labelY+index*fontSize*.94;
   c.font='900 '+fontSize+'px Arial,sans-serif';
   c.fillStyle='#fff';c.shadowColor='#100420';c.shadowBlur=5;
   c.strokeStyle='#2b0b45';c.lineWidth=Math.max(2,fontSize*.11);
   c.strokeText(line,0,y,maxTextWidth);
   c.fillText(line,0,y,maxTextWidth);
  });
  if(subtitle){
   c.font='700 '+Math.max(11,Math.round(fontSize*.57))+'px Arial,sans-serif';
   c.fillStyle='#fff2c6';c.shadowBlur=3;
   c.fillText(subtitle,0,labelY+lines.length*fontSize*.94+fontSize*.20,maxTextWidth);
  }
  c.restore();
 }
 c.beginPath();c.arc(mid,mid,r-5,0,Math.PI*2);c.strokeStyle='#ffeda9';c.lineWidth=10;c.shadowColor='#ffdf4e';c.shadowBlur=8;c.stroke();c.shadowBlur=0;
 const glass=c.createLinearGradient(mid-r,mid-r,mid+r,mid+r);
 glass.addColorStop(0,'#ffffff15');glass.addColorStop(.34,'#ffffff08');
 glass.addColorStop(.58,'#ffffff00');glass.addColorStop(1,'#00031e35');
 c.beginPath();c.arc(mid,mid,r-11,0,Math.PI*2);c.fillStyle=glass;c.fill();
}
function prizeMiddleDeg(prizeid){
 const p=sectors(),span=360/(p.length||1);
 for(let i=0;i<p.length;i++)if(p[i].id===prizeid)return (i+.5)*span;
 return 0;
}

function bulbs(){
 let html='',sparks='';
 for(let i=0;i<48;i++){
  const a=i*Math.PI*2/48-Math.PI/2;
  const left=(50+47.3*Math.cos(a)).toFixed(2),top=(50+47.3*Math.sin(a)).toFixed(2);
  html+='<span class="bulb" style="left:'+left+'%;top:'+top+'%;--blink:'+(i%7*.18).toFixed(2)+'s;--chase:'+(i%6*-.08).toFixed(2)+'s;--bulb-hue:'+(i*360/48).toFixed(0)+'deg"></span>';
 }
 for(let i=0;i<24;i++){
  const a=i*Math.PI*2/24-.7,rad=53+(i%4)*5;
  sparks+='<i style="left:'+(50+rad*Math.cos(a)).toFixed(2)+'%;top:'+
          (50+rad*Math.sin(a)).toFixed(2)+'%;--angle:'+(a*180/Math.PI+90).toFixed(1)+
          'deg;--delay:'+(i%11*-.13).toFixed(2)+'s;--duration:'+(1+i%5*.13).toFixed(2)+'s"></i>';
 }
 $('bulbRing').innerHTML=html;
 $('wheelSparks').innerHTML=sparks;
}
let hallLoadedAt=0;
let hallLoading=false;
function renderHallOfFame(data){
 const board=$('hallLeaders');
 if(!board)return;
 const leaders=Array.isArray(data?.leaders)?data.leaders:[];
 const lookup=new Map(leaders.map(item=>[Number(item.place),item]));
 const decorations={
  1:{medal:'👑',rank:'1 МЕСТО'},
  2:{medal:'🥈',rank:'2 МЕСТО'},
  3:{medal:'🥉',rank:'3 МЕСТО'}
 };
 board.innerHTML=[2,1,3].map(place=>{
  const player=lookup.get(place);
  const meta=decorations[place];
  const label=player?String(player.nickname||'Игрок без ника').slice(0,32):'Место свободно';
  const points=player?fmt(Math.max(0,Number(player.won_e)||0)):'—';
  const wins=player?fmt(Math.max(0,Number(player.wins)||0))+' выигр.':'Ожидаем победителя';
  return '<article class="hof-place hof-place-'+place+(player?'':' hof-vacant')+'" aria-label="'+meta.rank+'">'+
   '<div class="hof-medal" aria-hidden="true">'+meta.medal+'</div>'+
   '<div class="hof-position">'+meta.rank+'</div>'+
   '<div class="hof-nickname" title="'+at(label)+'">'+esc(label)+'</div>'+
   '<div class="hof-prize"><span class="coin-sm e-coin" aria-hidden="true">Е</span><strong>'+points+'</strong></div>'+
   '<div class="hof-wins">'+wins+'</div></article>';
 }).join('');
 const shortDate=raw=>/^\d{4}-\d{2}-\d{2}$/.test(raw||'')?raw.slice(8,10)+'.'+raw.slice(5,7):'';
 const start=shortDate(data?.week_start),end=shortDate(data?.week_end);
 $('hallWeek').textContent=start&&end?start+' — '+end+' · по UTC':'Текущая неделя · по UTC';
 const footer=$('hallFootnote');
 if(footer){
  footer.textContent=leaders.length
   ?'Только выигранные Е · без расходов и бонусов'
   :'Пока нет победителей. Стань первым!';
 }
}
async function loadHallOfFame(force=false){
 if(!state||hallLoading||(!force&&hallLoadedAt&&Date.now()-hallLoadedAt<60000))return;
 hallLoading=true;
 try{
  const data=await api('/api/roulette/hall-of-fame');
  renderHallOfFame(data);
  hallLoadedAt=Date.now();
 }catch(error){
  if(!hallLoadedAt&&$('hallLeaders')){
   $('hallLeaders').innerHTML='<div class="hof-loading">Не удалось загрузить рейтинг. Открой главную ещё раз.</div>';
  }
 }finally{hallLoading=false}
}
// A lightweight refresh only while this screen is visible. No polling on the
// wheel page, in admin settings, or while the Telegram app is backgrounded.
window.setInterval(()=>{
 if(!document.hidden&&currentPage==='home'&&state)loadHallOfFame();
},120000);
document.addEventListener('visibilitychange',()=>{
 if(!document.hidden&&currentPage==='home'&&state)loadHallOfFame();
});
function render(){
 if(!state)return;
 $('walletBalance').textContent=fmt(state.balance_e);
 $('homeBalance').textContent=fmt(state.balance_e);
 $('spinCost').textContent=fmt(state.config.cost_e);
 $('rulesSpinCost').textContent=fmt(state.config.cost_e);
 const bank=state.config.bank_rule||{bps:0,minimum:0};$('rouletteBankRule').textContent='Комиссия SCM Банка: '+fmt(bank.bps/100)+'% с денежного приза от '+fmt(bank.minimum)+' Е. Округление вниз до целого Е. Неденежные подарки и приз «бесплатное вращение» комиссией не облагаются.';
 $('rulesDailyLimit').textContent=fmt(state.config.daily_spin_limit);
 $('freeCount').textContent='🎟 '+fmt(state.free_spins)+' бесплатных';
 $('spinLimit').textContent=fmt(Math.max(0,state.config.daily_spin_limit-state.spins_today))+' вращений осталось';
 // Server-issued role is the sole source for admin navigation visibility.
 // Guests and regular players retain exactly four bottom tabs.
 $('heroAdminBtn').hidden=!state.is_super;
 $('spinBtn').disabled=spinning||!state.registered||state.spins_today>=state.config.daily_spin_limit||(state.free_spins<=0&&state.balance_e<state.config.cost_e);
 $('spinBtn').textContent=!state.registered?'🏷 СНАЧАЛА ЗАРЕГИСТРИРУЙТЕСЬ':spinning?'✨ КРУТИМ КОЛЕСО…':state.spins_today>=state.config.daily_spin_limit?'ЛИМИТ НА СЕГОДНЯ':state.free_spins>0?'🎟 КРУТИТЬ БЕСПЛАТНО':state.balance_e<state.config.cost_e?'НЕ ХВАТАЕТ '+fmt(state.config.cost_e-state.balance_e)+' Е':'⟳ КРУТИТЬ ЗА '+fmt(state.config.cost_e)+' Е';
 const visiblePrizes=state.config.prizes.filter(x=>x.active);
 const prizesSignature=JSON.stringify(visiblePrizes);
 if(prizesSignature!==renderedPrizeListSignature){
  renderedPrizeListSignature=prizesSignature;
  $('possibleList').innerHTML=visiblePrizes.map(p=>{
  const chance=Math.max(0,Math.min(100,Number(p.chance)||0));
  const chanceText=chance.toLocaleString('ru-RU',{maximumFractionDigits:2})+'%';
  const details=p.kind==='boost'?'Действует '+fmt(p.amount)+' минут':kindLabels[p.kind]||'Приз';
  return '<div class="list-card prize-card" data-kind="'+at(p.kind)+'" data-rarity="'+at(p.rarity||'common')+'"><span class="emblem">'+(icons[p.kind]||'🎁')+'</span>'+
   '<span class="list-card-main"><b>'+esc(p.title)+'</b><small>'+esc(details)+'</small>'+
   '<span class="rarity-chip">'+esc(rarityLabels[p.rarity]||'Обычный')+'</span>'+
    '<span class="chance-track" aria-hidden="true"><span style="width:'+chance+'%"></span></span></span>'+
   '<span class="percentage" aria-label="Вероятность '+chanceText+'">'+chanceText+'</span></div>';
  }).join('')||'<div class="empty-card">Нет активных призов</div>';
 }
 const history=state.history||[];
 const historySignature=JSON.stringify(history);
 if(historySignature!==renderedHistorySignature){
  renderedHistorySignature=historySignature;
  $('historyList').innerHTML=history.map(p=>{
  const net=Number(p.net_e??((p.kind==='e'?p.amount:0)-p.price_e));
  return '<div class="list-card"><span class="emblem">'+(icons[p.kind]||'🎁')+'</span><span class="list-card-main"><b>'+esc(p.title)+'</b><small>'+dateStr(p.date)+'</small><small>Прокрут: '+(p.price_e?'−'+fmt(p.price_e)+' Е':'бесплатно')+' · Приз: '+(p.won_e?'+'+fmt(p.won_e)+' Е':esc(p.title))+'</small></span><span class="percentage '+(net<0?'negative':'')+'">'+(net>0?'+':'')+fmt(net)+' Е</span></div>';
  }).join('')||'<div class="empty-card">Пока не было вращений</div>';
 }
 drawWheel();
}
async function refreshState(redraw=true){
 try{const newState=await api('/api/roulette/state');state=newState;if(redraw)render();else render();return true}
 catch(e){notify(e.message);return false}
}


/* SCM PARTY sounds: original user-supplied MP3 recordings.
   'roulette-spin.mp3' is the physical ratchet sound (4.493 seconds).
   'roulette-rare.mp3' is the rare gift melody (2.665 seconds).
   Only E-ball winnings use the short Web Audio beep.
   Sound runs after a user gesture, never as autoplay background music. */
const rouletteAudio={
 spin:new Audio('/roulette-spin.mp3'),
 rare:new Audio('/roulette-rare.mp3')
};
for(const track of Object.values(rouletteAudio)){
 track.preload='auto';
 track.loop=false;
 track.volume=soundVolume;
 track.load();
}
let beepCtx=null,rareAudioPrimed=false;
function silenceTrack(track){
 if(!track)return;
 try{track.pause();track.currentTime=0}catch(e){}
}
function stopWheelMotor(){
 rouletteAudio.spin.loop=false;
 silenceTrack(rouletteAudio.spin);
}
function stopTicks(){} // The user's ratchet MP3 includes clicks and slowdown.
function startTicks(){} // Do not overlay synthetic clicks on the recording.
function stopAllAudio(){
 stopWheelMotor();
 silenceTrack(rouletteAudio.rare);
 if(beepCtx&&beepCtx.state==='running'){
  try{beepCtx.suspend().catch(()=>{})}catch(e){}
 }
}
function audioContextReady(){
 if(!soundOn||soundVolume<=0)return null;
 try{
  const AudioContextCtor=window.AudioContext||window.webkitAudioContext;
  if(!AudioContextCtor)return null;
  beepCtx=beepCtx||new AudioContextCtor();
  if(beepCtx.state==='suspended'){
   const promise=beepCtx.resume();
   if(promise&&promise.catch)promise.catch(()=>{});
  }
  return beepCtx;
 }catch(e){return null}
}
function primeRareAudio(){
 // Prime the gift recording while the wheel button's gesture is active.
 // It remains inaudible until the server returns a non-E prize.
 if(!soundOn||soundVolume<=0||rareAudioPrimed)return;
 const track=rouletteAudio.rare;
 try{
  track.muted=true;
  const p=track.play();
  if(p&&p.then){
   p.then(()=>{
    track.pause();track.currentTime=0;track.muted=false;
    rareAudioPrimed=true;
   }).catch(()=>{track.muted=false});
  }else{
   track.pause();track.currentTime=0;track.muted=false;
   rareAudioPrimed=true;
  }
 }catch(e){track.muted=false}
}
function userAudioPlay(track){
 if(!soundOn||soundVolume<=0||document.hidden)return;
 try{
  silenceTrack(track);
  track.volume=soundVolume;
  track.muted=false;
  const started=track.play();
  if(started&&started.catch)started.catch(err=>{
   // Telegram WebView can reject audio when the OS is in silent mode.
   console.warn('SCM roulette audio blocked:',err?.name||'unknown');
  });
 }catch(e){console.warn('SCM roulette audio unavailable:',e)}
}
function spinStartSound(){
 if(!soundOn||soundVolume<=0)return;
 audioContextReady(); // Unlock E beep now; outcome is resolved asynchronously.
 const track=rouletteAudio.spin;
 track.loop=true; // If the HTTP response is slow, ratchet still sounds.
 track.playbackRate=1;
 userAudioPlay(track);
 primeRareAudio(); // Prime the rare-prize recording in the same user gesture.
}
function alignSpinSound(){
 // Actual landing transition is 4.15 s. The supplied recording is 4.493 s.
 // Play it at 1.083x to finish together with the physical wheel animation.
 if(!soundOn||soundVolume<=0||document.hidden)return;
 const track=rouletteAudio.spin;
 track.loop=false;
 track.playbackRate=4.493063/4.15;
 try{
  track.currentTime=0;
  if(track.paused){
   const started=track.play();
   if(started&&started.catch)started.catch(()=>{});
  }
 }catch(e){userAudioPlay(track)}
}
function shortECoinBeep(){
 if(!soundOn||soundVolume<=0||document.hidden)return;
 const ctx=audioContextReady();if(!ctx)return;
 try{
  const t=ctx.currentTime,osc=ctx.createOscillator(),gain=ctx.createGain();
  osc.type='sine';
  osc.frequency.setValueAtTime(1050,t);
  osc.frequency.exponentialRampToValueAtTime(1330,t+.085);
  gain.gain.setValueAtTime(.0001,t);
  gain.gain.exponentialRampToValueAtTime(Math.max(.0002,.038*soundVolume),t+.009);
  gain.gain.exponentialRampToValueAtTime(.0001,t+.125);
  osc.connect(gain);gain.connect(ctx.destination);
  osc.onended=()=>{try{osc.disconnect();gain.disconnect()}catch(e){}};
  osc.start(t);osc.stop(t+.135);
 }catch(e){}
}
function prizeAudioLevel(prize){
 const p=(state?.config?.prizes||[]).find(x=>x.id===prize.id);
 const chance=Number(p?.chance??100);
 if(p?.rarity==='legendary'||prize.kind==='pass'||(prize.kind==='gift'&&chance<=2)||chance<=1)return 'super';
 if(['rare','epic'].includes(p?.rarity)||prize.kind==='gift'||prize.kind==='coupon'||prize.kind==='boost'||prize.kind==='free'||chance<=5)return 'rare';
 return 'normal';
}
function winSound(prize){
 if(!soundOn||soundVolume<=0||document.hidden)return;
 if(prize?.kind==='e')shortECoinBeep();
 else{
  // Tickets, boosts, boxes, gifts, guest passes: all use the supplied melody.
  rouletteAudio.rare.playbackRate=1;
  userAudioPlay(rouletteAudio.rare);
 }
}
function winConfetti(){
 const colors=['#ffb900','#ff4adb','#38ecf4','#b537ff','#ff7b30','#cbf542'];
 $('confetti').innerHTML=Array.from({length:64},(_,i)=>'<span class="confetti-piece" style="left:'+(Math.random()*100).toFixed(1)+'%;animation-delay:'+(Math.random()*1.7).toFixed(2)+'s;background:'+colors[i%colors.length]+';transform:rotate('+(Math.random()*360).toFixed(0)+'deg)"></span>').join('');
}
function showWin(result){
 const p=result.prize,price=Number(result.price_e??p.price_e??0),win=Number(result.won_e??(p.kind==='e'?p.amount:0));
 const net=Number(result.net_e??(win-price)),isFree=price===0;
 $('winPrize').textContent=p.kind==='e'?fmt(p.amount):p.title;
 $('winCoin').innerHTML=p.kind==='e'
  ?'<span class="e-coin e-coin-win" aria-label="Е-баллы">Е</span>'
  :'<span aria-hidden="true">'+(p.kind==='pass'?'🎟️':p.kind==='free'?'🎡':p.kind==='boost'?'⚡':p.kind==='coupon'?'🎫':'🎁')+'</span>';
 $('winDetail').textContent=p.kind==='e'?'е-баллов':p.kind==='free'?'Бесплатное вращение добавлено':p.kind==='boost'?'Бонус появится в «Моих призах»':p.kind==='pass'?'🎟 Пропуск сохранён! В SCM Bot: «Участвовать» → сбор → «Гость за Е» → «Применить пропуск»':p.kind==='coupon'?'🎫 Купон сохранён в разделе «Мои призы»':'Подарок ожидает выдачи администратором';
 $('receiptCost').textContent=isFree?'Бесплатно':'−'+fmt(price)+' Е';
 $('receiptWin').textContent=win?'+'+fmt(win)+' Е':(p.kind==='free'?'🎟 1 вращение':p.kind==='pass'?'🎟 Пропуск':'Предмет');
 $('receiptNet').textContent=(net>0?'+':'')+fmt(net)+' Е';
 $('receiptNet').classList.toggle('negative',net<0);
 $('receiptBalance').textContent=fmt(result.balance_after??result.balance_e??state.balance_e)+' Е';
 const level=prizeAudioLevel(p);
 $('overlay').dataset.reward=level;
 $('winCoin').classList.toggle('money-win',p.kind==='e');
 const after=Number(result.balance_after??result.balance_e??state.balance_e);
 const freeAfter=Math.max(0,Number(state.free_spins||0)-(price===0&&!result.replayed?1:0)+(p.kind==='free'&&!result.replayed?1:0));
 const remaining=Number(state.config.daily_spin_limit)-Number(state.spins_today)-(result.replayed?0:1);
 const nextFree=freeAfter>0;
 const canSpinAgain=remaining>0&&(nextFree||after>=Number(state.config.cost_e));
 $('spinAgain').disabled=!canSpinAgain;
 $('spinAgain').textContent=remaining<=0?'ДНЕВНОЙ ЛИМИТ ИСЧЕРПАН':
  nextFree?'⟳ КРУТИТЬ ЕЩЁ (БЕСПЛАТНО)':
  '⟳ КРУТИТЬ ЕЩЁ ('+fmt(state.config.cost_e)+' Е)';
 $('overlay').hidden=false;winConfetti();winSound(p);
}
function closeWin(){$('overlay').hidden=true;$('confetti').innerHTML=''}
$('claimWin').addEventListener('click',closeWin);
$('spinAgain').addEventListener('click',()=>{closeWin();goto('wheel');if(!spinning)spin()});
const keyGen=()=>window.crypto&&window.crypto.randomUUID?window.crypto.randomUUID():'roulette_'+Date.now()+'_'+Math.random().toString(36).slice(2)+'____';
function beginWheelMotion(){
 const node=$('wheelRotor');
 if(window.matchMedia('(prefers-reduced-motion: reduce)').matches)return;
 // Keep wheel visibly moving during the server request without guessing
 // an outcome or modifying the prize the server will return.
 activeWheelAnimation=node.animate(
  [{transform:'rotate('+rotation+'deg)'},{transform:'rotate('+(rotation+360)+'deg)'}],
  {duration:680,iterations:Infinity,easing:'linear'});
}
function landWheel(prizeid){
 const node=$('wheelRotor');
 if(activeWheelAnimation){
  const matrix=getComputedStyle(node).transform;
  if(matrix&&matrix!=='none'){
   const nums=matrix.match(/-?[\d.]+(?:e[-+]?\d+)?/gi);
   if(nums&&nums.length>=4)rotation=(Math.atan2(Number(nums[1]),Number(nums[0]))*180/Math.PI+360)%360;
  }
  activeWheelAnimation.cancel();activeWheelAnimation=null;
 }
 node.style.transition='none';
 node.style.transform='rotate('+rotation+'deg)';
 void node.offsetWidth;
 const target=(360-prizeMiddleDeg(prizeid))%360,prior=((rotation%360)+360)%360;
 rotation+=360*7+(target-prior+360)%360;
 node.style.transition='';
 node.style.transform='rotate('+rotation+'deg)';
}
function showSpinDebit(result){
 const price=Number(result.price_e??result.prize?.price_e??0);
 const ledger=$('spinLedger');
 ledger.hidden=false;
 if(result.replayed){
  $('spinLedgerCost').textContent='✓ Повтор';
  $('spinLedgerNote').textContent='Вращение уже оплачено ранее. Повторного списания нет.';
  return;
 }
 const before=Number(result.balance_before??(result.balance_after??result.balance_e)+price-Number(result.won_e||0));
 $('spinLedgerCost').textContent=price?'−'+fmt(price)+' Е':'🎟 Бесплатно';
 $('spinLedgerNote').textContent=price?'Списано: '+fmt(before)+' → '+fmt(before-price)+' Е':'Бесплатное вращение без списания';
 // Show the debit before adding the win while the wheel still spins.
 const shown=fmt(before-price);
 $('walletBalance').textContent=shown;
 $('homeBalance').textContent=shown;
}
async function spin(){
 if(spinning||!state)return;
 if(!state.registered){showRegistrationGuide();return}
 if(state.spins_today>=state.config.daily_spin_limit){notify('Дневной лимит вращений исчерпан');return}
 spinning=true;
 $('wheelStatus').textContent='Крутим колесо…';
 $('wheelStatus').dataset.mode='spinning';
 spinStartSound();
 document.body.classList.add('roulette-spinning');
 render();
 $('spinLedger').hidden=true;
 beginWheelMotion();
 // Preserve the idempotency token across transient network errors, even when
 // Telegram's private WebView refuses sessionStorage access.
 let savedKey=null;
 try{savedKey=sessionStorage.getItem('scmRoulettePendingKey')}catch(e){}
 const key=savedKey||pendingSpinKey||keyGen();
 pendingSpinKey=key;
 try{sessionStorage.setItem('scmRoulettePendingKey',key)}catch(e){}
 try{
  const out=await api('/api/roulette/spin','POST',{request_key:key});
  pendingSpinKey=null;
  try{sessionStorage.removeItem('scmRoulettePendingKey')}catch(e){}
  showSpinDebit(out);
  if(!out.replayed)hallLoadedAt=0;
  if(out.config){
   state.config=out.config;
   // Repaint only if server prize metadata changed. The canvas is static;
   // the rotor CSS transform alone animates each spin.
   drawWheel();
  }
  const canLand=sectors().some(p=>p.id===out.prize.id);
  if(canLand)landWheel(out.prize.id);
  else if(activeWheelAnimation){activeWheelAnimation.cancel();activeWheelAnimation=null;}
  document.body.classList.add('roulette-landing');
  $('wheelStatus').textContent='Колесо замедляется…';
  alignSpinSound();
  $('spinTrack').hidden=false;$('spinTrack').classList.remove('play');void $('spinTrack').offsetWidth;$('spinTrack').classList.add('play');
  startTicks();
  const duration=!canLand||window.matchMedia('(prefers-reduced-motion: reduce)').matches?160:4200;
  await new Promise(resolve=>setTimeout(resolve,duration));
  stopWheelMotor();
  $('wheelStatus').textContent='Приз определён!';
  showWin(out);
  // An HTTP refresh can fail after a successful committed spin. Never
  // revert to the pre-spin balance on that transient failure.
  if(!out.replayed){
   state.balance_e=Number(out.balance_after??out.balance_e);
   state.spins_today+=1;
   if(Number(out.price_e||0)===0&&state.free_spins>0)state.free_spins-=1;
   if(out.prize?.kind==='free')state.free_spins+=1;
  }else{
   state.balance_e=Number(out.balance_e);
  }
  render();
  await refreshState();
 }catch(e){
  // Definitive client rejections do not represent an unfinished charge.
  // Keep the same key for timeouts/5xx because the server may have committed.
  if(e.status>=400&&e.status<500){
   pendingSpinKey=null;
   try{sessionStorage.removeItem('scmRoulettePendingKey')}catch(err){}
  }
  // A failed/ambiguous HTTP request must not leave a spinning UI or a stale
  // displayed debit. Reusing the same key is safe if the server committed.
  $('spinLedger').hidden=true;
  $('wheelStatus').textContent='Не удалось завершить вращение';
  if(e.registrationRequired){await refreshState();showRegistrationGuide()}
  else notify((e.message||'Ошибка соединения')+'. Повторный запрос защищён от двойного списания.');
  await refreshState();
 }
 finally{
  if(activeWheelAnimation){activeWheelAnimation.cancel();activeWheelAnimation=null}
  stopTicks();stopWheelMotor();
  spinning=false;
  document.body.classList.remove('roulette-spinning','roulette-landing');
  $('wheelStatus').dataset.mode='idle';
  $('spinTrack').hidden=true;render()
 }
}
$('spinBtn').addEventListener('click',spin);
// Mobile WebView can suspend when Telegram is backgrounded. Stop the sound
// immediately; never interrupt the server transaction or erase its result.
document.addEventListener('visibilitychange',()=>{
 if(document.hidden)stopAllAudio();
});
document.addEventListener('keydown',e=>{
 if(e.key!=='Escape')return;
 if(!$('helpOverlay').hidden)$('helpOverlay').hidden=true;
 else if(!$('overlay').hidden&&!spinning)closeWin();
});

function rewardText(t){return t.reward_kind==='e'?fmt(t.reward)+' Е':fmt(t.reward)+' бесплатных вращ.'}
const taskExplanations={
 taps:'Открой SCM Clicker и выполни нужное число нажатий.',
 clicker_registered:'Открой SCM Clicker хотя бы один раз.',
 collection:'Только оплаченный дилер или спонсор с подтверждённым чеком в открытом сборе.',
 chat_member:'Вступи в основной чат SCM Sunday City Mafia.',
 referrals:'Друг вступает в группу по приглашению администратора. После регистрации ника и тега он вводит твой код в течение 90 секунд.'
};
function taskAction(t){
 if(t.claimed)return '<button class="tinybtn claimed" disabled>✓ Получено</button>';
 if(t.progress>=t.target)return '<button class="tinybtn" data-claimtask="'+at(t.id)+'">Забрать</button>';
 if(t.kind==='taps'||t.kind==='clicker_registered')return '<button class="tinybtn" data-go-clicker="1">Перейти</button>';
 if(t.kind==='collection')return '<button class="tinybtn" data-go-bot="1">Перейти</button>';
 if(t.kind==='chat_member')return '<button class="tinybtn" data-go-group="1">Вступить</button>';
 if(t.kind==='referrals')return '<button class="tinybtn" data-invite="1">Пригласить</button>';
 return '<button class="tinybtn" disabled>Не выполнено</button>';
}
async function loadTasks(){
 try{
  taskData=await api('/api/roulette/tasks');
  const referralTask=(taskData.tasks||[]).find(t=>t.kind==='referrals'&&t.active);
  $('referralBlock').hidden=!referralTask;
  $('referralAvailability').textContent=taskData.referral_code
   ?'✓ Твой постоянный пригласительный код: '+taskData.referral_code
   :'⚠️ Код временно недоступен. Нажми кнопку, чтобы повторить получение.';
  $('taskList').innerHTML=taskData.tasks.map(t=>
   '<div class="list-card task-card" data-complete="'+(t.claimed?'claimed':t.progress>=t.target?'ready':'pending')+'"><span class="emblem">'+(taskIcons[t.kind]||'⚡')+'</span><div class="list-card-main"><b>'+esc(t.title)+'</b><small>Награда: '+rewardText(t)+'</small>'+
   '<div class="progress-inline"><span style="width:'+Math.min(100,100*t.progress/t.target)+'%"></span></div><small>'+fmt(t.progress)+' / '+fmt(t.target)+'</small>'+
   '<small class="task-instructions">'+esc(taskExplanations[t.kind]||'')+'</small></div>'+taskAction(t)+'</div>').join('')||'<div class="empty-card">Задания временно отключены</div>';
 }catch(e){$('taskList').innerHTML='<div class="empty-card">'+esc(e.message)+'</div>'}
}
// A Telegram WebView can dispatch rapid repeated taps while a task claim
// waits for DB/Telegram verification. Never submit duplicate POSTs in flight.
const pendingTaskClaims=new Set();
async function claimTask(id){
 id=String(id||'');
 if(!state||!state.registered){showRegistrationGuide();return}
 if(!id||pendingTaskClaims.has(id))return;
 pendingTaskClaims.add(id);
 const buttons=[...document.querySelectorAll('[data-claimtask]')].filter(b=>b.dataset.claimtask===id);
 buttons.forEach(b=>{b.disabled=true;b.textContent='⏳ Проверяем…'});
 try{
  const out=await api('/api/roulette/tasks/claim','POST',{task_id:id});
  notify('🎁 '+out.title+': +'+fmt(out.reward)+(out.reward_kind==='e'?' Е':' вращений'));
  await Promise.all([refreshState(),loadTasks()]);
 }catch(e){
  if(e.registrationRequired){await refreshState();showRegistrationGuide();return}
  // 409 means already claimed or not yet verified. Refresh before allowing
  // another attempt; never accidentally grant a second reward client-side.
  if(e.status===409)await loadTasks();
  notify(e.message||'Не удалось проверить задание');
 }finally{
  pendingTaskClaims.delete(id);
  buttons.forEach(b=>{
   if(b.isConnected){b.disabled=false;b.textContent='Забрать'}
  });
 }
}
// Attribution uses a stable PERSONAL CODE, not an invite link to the closed
// group. Admins separately invite newcomers to SCM Sunday City Mafia.
function currentReferralCode(){
 const code=String(taskData?.referral_code||'').trim().toUpperCase();
 return /^SCM-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{10}$/.test(code)?code:'';
}
function referralMessage(text,isError=false){
 const el=$('referralDialogStatus');
 el.textContent=text;
 el.classList.toggle('error',!!isError);
}
function syncReferralDialog(){
 const code=currentReferralCode();
 $('referralLinkInput').value=code;
 $('referralCopyBtn').disabled=!code;
 $('referralShareBtn').disabled=!code;
 $('referralRetryBtn').hidden=!!code;
 referralMessage(code
  ?'✓ Код готов. Отправь его другу, чтобы он указал код после регистрации ника и тега.'
  :'Не удалось получить персональный код. Нажми «Повторить».',!code);
}
function inviteFriend(){
 syncReferralDialog();
 $('referralOverlay').hidden=false;
}
function closeReferral(){$('referralOverlay').hidden=true}
async function copyReferralLink(){
 const code=currentReferralCode();
 if(!code){syncReferralDialog();return}
 try{
  if(navigator.clipboard?.writeText){
   await navigator.clipboard.writeText(code);
   referralMessage('✓ Код '+code+' скопирован. Отправь его другу.');
   return;
  }
 }catch(e){}
 const field=$('referralLinkInput');
 field.focus();field.select();
 try{
  if(document.execCommand?.('copy')){
   referralMessage('✓ Пригласительный код скопирован.');
   field.blur();
   return;
  }
 }catch(e){}
 referralMessage('Выдели код в поле и скопируй вручную.',true);
}
function shareReferralLink(){
 const code=currentReferralCode();
 if(!code){syncReferralDialog();return}
 const message='🎟 Мой пригласительный код SCM PARTY: '+code+
  '\nВступи в закрытую SCM Sunday City Mafia по ссылке от администратора. '+
  'Зарегистрируй ник и тег в теме «Ники и теги» командой +ник ВашНик тег ВашТег. '+
  'Бот попросит код пригласившего: отправь '+code+' в течение 90 секунд. '+
  'Если кода нет, можно нажать «Отмена».';
 referralMessage('Открываем отправку кода… Если Telegram не открылся, скопируй его кнопкой выше.');
 try{
  if(navigator.share){
   Promise.resolve(navigator.share({title:'Пригласительный код SCM PARTY',text:message}))
    .catch(()=>referralMessage('Отправка не открылась. Скопируй код кнопкой выше.',true));
   return;
  }
  const link='https://t.me/share/url?text='+encodeURIComponent(message);
  if(tg?.openTelegramLink){tg.openTelegramLink(link);return}
  const opened=window.open(link,'_blank','noopener,noreferrer');
  if(!opened)referralMessage('Не удалось открыть отправку. Скопируй код кнопкой выше.',true);
 }catch(e){referralMessage('Не удалось открыть отправку. Скопируй код кнопкой выше.',true)}
}
$('inviteBtn').addEventListener('click',inviteFriend);
$('closeReferral').addEventListener('click',closeReferral);
$('referralCopyBtn').addEventListener('click',copyReferralLink);
$('referralShareBtn').addEventListener('click',shareReferralLink);
$('referralRetryBtn').addEventListener('click',async()=>{
 const button=$('referralRetryBtn');
 button.disabled=true;
 referralMessage('Получаем персональный код…');
 try{await loadTasks();syncReferralDialog()}
 catch(e){referralMessage('Не удалось получить код. Попробуй ещё раз.',true)}
 finally{button.disabled=false}
});
$('referralOverlay').addEventListener('click',e=>{
 if(e.target===$('referralOverlay'))closeReferral();
});
$('refreshTasks').addEventListener('click',async ()=>{
 const btn=$('refreshTasks');
 if(btn.disabled)return;
 btn.disabled=true;
 try{await loadTasks();notify('Данные заданий обновлены');}
 finally{btn.disabled=false}
});
// Returning from SCM Clicker or the Telegram group should refresh statuses.
document.addEventListener('visibilitychange',()=>{
 if(!document.hidden&&currentPage==='tasks'&&!spinning)loadTasks();
 if(!document.hidden&&currentPage==='prizes'&&prizeTab==='mine')loadInventory();
});
// Both Mini Apps are served by the same trusted Bothost HTTPS origin.
// Preserve Telegram WebApp launch parameters when navigating from /roulette
// to /index.html; an external browser link or tg.close() loses signed initData.
function openScmClicker(){
 if(!tg||!tg.initData){
  notify('Откройте рулетку через кнопку Telegram в SCM Bot.');
  return;
 }
 try{
  const target=new URL('/index.html',window.location.origin);
  target.search=window.location.search;
  const fragment=new URLSearchParams(window.location.hash.replace(/^#/,''));
  if(!fragment.has('tgWebAppData'))fragment.set('tgWebAppData',tg.initData);
  if(!fragment.has('tgWebAppVersion')&&tg.version)fragment.set('tgWebAppVersion',tg.version);
  if(!fragment.has('tgWebAppPlatform')&&tg.platform)fragment.set('tgWebAppPlatform',tg.platform);
  target.hash=fragment.toString();
  window.location.assign(target.toString());
 }catch(e){
  notify('Не удалось открыть SCM Clicker: '+(e?.message||'ошибка перехода'));
 }
}
async function openMainGroup(){
 // The group has no public URL. Ask the verified SCM Bot backend to create
 // a Telegram single-use 24-hour invitation for THIS authenticated user.
 const el=$('taskList').querySelector('[data-go-group]');
 if(el?.disabled)return;
 if(el)el.disabled=true;
 try{
  const data=await api('/api/roulette/group-invite','POST',{});
  if(data.already_member){
   notify('✓ Ты уже состоишь в SCM Sunday City Mafia');
   await loadTasks();
   return;
  }
  const link=String(data.invite_link||'');
  if(!/^https:\/\/(?:t\.me|telegram\.me)\/(?:\+|joinchat\/)[\w-]+$/.test(link))
   throw Error('Telegram не вернул действительную ссылку-приглашение');
  // Users can SEE and copy their one-time invite even if native Telegram
  // opening is blocked after the asynchronous API request.
  $('groupInviteInput').value=link;
  $('groupInviteOverlay').hidden=false;
 }catch(err){
  notify('Не удалось получить приглашение: '+(err.message||'ошибка'));
 }finally{
  if(el)el.disabled=false;
 }
}
function closeGroupInvite(){$('groupInviteOverlay').hidden=true}
$('closeGroupInvite').addEventListener('click',closeGroupInvite);
$('groupInviteOverlay').addEventListener('click',e=>{
 if(e.target===$('groupInviteOverlay'))closeGroupInvite();
});
$('groupCopyBtn').addEventListener('click',async ()=>{
 const link=$('groupInviteInput').value;
 if(!link)return;
 try{
  if(navigator.clipboard?.writeText){
   await navigator.clipboard.writeText(link);
   notify('✓ Приглашение в группу скопировано');
   return;
  }
 }catch(e){}
 const field=$('groupInviteInput');
 field.focus();field.select();
 try{
  if(document.execCommand?.('copy')){notify('✓ Ссылка скопирована');return}
 }catch(e){}
 notify('Выдели ссылку и скопируй вручную');
});
$('groupOpenBtn').addEventListener('click',()=>{
 const link=$('groupInviteInput').value;
 if(!link)return;
 if(tg&&typeof tg.openTelegramLink==='function'){
  try{tg.openTelegramLink(link);return}catch(e){}
 }
 const opened=window.open(link,'_blank','noopener,noreferrer');
 if(!opened)notify('Не удалось открыть Telegram. Скопируй ссылку выше.');
});
$('taskList').addEventListener('click',e=>{
 const claim=e.target.closest('[data-claimtask]');
 if(claim){claimTask(claim.dataset.claimtask);return}
 if(e.target.closest('[data-invite]')){inviteFriend();return}
 if(e.target.closest('[data-go-clicker]')){openScmClicker();return}
 if(e.target.closest('[data-go-group]')){openMainGroup();return}
 if(e.target.closest('[data-go-bot]')){
  notify('Запишитесь дилером или спонсором в сбор №1/№2 и дождитесь подтверждения чека.');
  if(tg&&tg.close)tg.close();
 }
});
let inventoryServerMs=null,inventoryReceivedAt=0;
function inventoryNow(){
 return inventoryServerMs===null?Date.now():inventoryServerMs+performance.now()-inventoryReceivedAt;
}
function inventorySecondsLeft(p){
 if(!p?.expires_at)return null;
 const iso=String(p.expires_at);
 const expiry=new Date(/[zZ]$|[+-]\d\d:\d\d$/.test(iso)?iso:iso+'Z').getTime();
 return Number.isFinite(expiry)?Math.max(0,Math.ceil((expiry-inventoryNow())/1000)):null;
}
function inventoryExpired(p){
 return inventorySecondsLeft(p)===0;
}
function inventoryIsUsed(p){
 return p.status==='used'||p.status==='expired'||
       (p.status==='activated'&&inventoryExpired(p));
}
function renderInventory(){
 const items=Array.isArray(inventoryData?.prizes)?inventoryData.prizes:[];
 for(const p of items){if(p.kind==='boost'&&p.status==='activated'&&inventoryExpired(p))p.status='expired'}
 const active=items.filter(p=>!inventoryIsUsed(p)),used=items.filter(inventoryIsUsed);
 $('activePrizeCount').textContent=fmt(active.length);
 $('usedPrizeCount').textContent=fmt(used.length);
 document.querySelectorAll('[data-inventorytab]').forEach(b=>{
  const selected=b.dataset.inventorytab===inventoryTab;
  b.classList.toggle('selected',selected);
  b.setAttribute('aria-pressed',String(selected));
 });
 const visible=inventoryTab==='used'?used:active;
 $('myPrizeList').innerHTML=visible.map(p=>{
  const expired=inventoryExpired(p);
  const status=p.status==='pending'?'Ожидает выдачи':
   p.status==='used'?(p.kind==='pass'?'Применён':'Использован'):
   p.status==='activated'?(expired?'Использован':'Используется · осталось '+
    String(Math.floor(inventorySecondsLeft(p)/60)).padStart(2,'0')+':'+
    String(inventorySecondsLeft(p)%60).padStart(2,'0')):
   p.status==='expired'?(p.kind==='boost'?'Использован':'Истёк'):'Доступен';
  const btn=p.status==='active'&&p.kind==='boost'?
   '<button class="tinybtn" type="button" data-useprize="'+p.id+'">Использовать</button>':
   p.status==='pending'?'<span class="inventory-state pending">На выдаче</span>':
   '<span class="inventory-state'+(inventoryIsUsed(p)?' muted':'')+'">'+esc(status)+'</span>';
  const details=dateStr(p.acquired_at)+
   (p.kind==='pass'?' · пропуск в SCM Bot':
    p.kind==='boost'?' · ×2 на '+fmt(p.amount)+' мин':'');
  const promo=p.coupon_code?'<div class="coupon-code">Промокод: <strong>'+esc(p.coupon_code)+'</strong> <button class="tinybtn" type="button" data-copycode="'+at(p.coupon_code)+'">Копировать</button></div>':'';
  const link=p.url&&/^https:\/\/[a-z0-9.-]+(?:[\/:?#]|$)/i.test(p.url)?
   '<a class="coupon-link" href="'+at(p.url)+'" target="_blank" rel="noopener noreferrer">🔗 Открыть ссылку приза</a>':'';
  const action=p.kind==='coupon'&&p.status==='active'?
   '<button class="tinybtn coupon-use" type="button" data-useprize="'+p.id+'">Использован</button>':btn;
  return '<div class="list-card prize-card inventory-card" data-kind="'+at(p.kind)+'"><span class="emblem">'+
   (icons[p.kind]||'🎁')+'</span><span class="list-card-main"><b>'+esc(p.title)+'</b><small>'+
   esc(details)+'</small>'+promo+link+'</span>'+action+'</div>';
 }).join('')||
  '<div class="empty-card">'+(inventoryTab==='used'?
  'Использованных призов пока нет.':'Активных призов пока нет. Е-баллы сразу поступают на баланс, бесплатные вращения отображаются у колеса.')+'</div>';
}
async function loadInventory(){
 try{
  inventoryData=await api('/api/roulette/prizes');
  const serverMs=Date.parse(inventoryData.server_time||'');
  inventoryServerMs=Number.isFinite(serverMs)?serverMs:null;
  inventoryReceivedAt=performance.now();
  renderInventory();
 }catch(e){$('myPrizeList').innerHTML='<div class="empty-card">'+esc(e.message)+'</div>'}
}
window.setInterval(()=>{
 if(!document.hidden&&currentPage==='prizes'&&prizeTab==='mine'&&
    inventoryData?.prizes?.some(p=>p.kind==='boost'&&p.status==='activated'))renderInventory();
},1000);
$('myPrizeList').addEventListener('click',async e=>{
 const copy=e.target.closest('[data-copycode]');
 if(copy){
  try{await navigator.clipboard.writeText(copy.dataset.copycode);notify('Промокод скопирован')}
  catch(err){notify('Выделите и скопируйте код вручную')}
  return;
 }
 const b=e.target.closest('[data-useprize]');if(!b)return;
 if(b.classList.contains('coupon-use')&&!window.confirm('Отметить купон как использованный?'))return;
 b.disabled=true;
 try{await api('/api/roulette/prizes/use','POST',{id:Number(b.dataset.useprize)});notify(b.classList.contains('coupon-use')?'Купон отмечен как использованный':'⚡ Бонус активирован! Открой SCM Clicker');await loadInventory()}
 catch(err){notify(err.message);await loadInventory()}
});

function adminNotice(text){return '<p class="admin-note">'+esc(text)+'</p>'}
async function loadAdmin(){
 if(!state||!state.is_super)return;
 try{
  const [a,t]=await Promise.all([api('/api/roulette/admin'),api('/api/roulette/admin/tasks')]);
  adminData=a;adminTaskData=t;
  $('publicStatus').innerHTML='Доступ обычным пользователям: <strong style="color:'+(a.enabled?'#62f6a3':'#ff8c9b')+'">'+(a.enabled?'🟢 ВКЛЮЧЁН':'🔴 ВЫКЛЮЧЕН')+'</strong><br><small>Включает и выключает только суперадминистратор в SCM Bot.</small>';
  const mass=document.querySelector('[data-adminview="mass"]');if(mass)mass.hidden=!state.is_super;
   document.querySelectorAll('[data-adminview="settings"],[data-adminview="probability"],[data-adminview="cost"],[data-adminview="limits"]').forEach(el=>el.hidden=!state.is_super);
 }catch(e){notify(e.message)}
}
const adminTitles={settings:'Настройка призов',prize_edit:'Редактирование приза',probability:'Вероятности выпадения',cost:'Стоимость вращения',limits:'Лимиты и ограничения',missions:'Ежедневные задания',statistics:'Статистика',allhistory:'История всех выигрышей',gifts:'Выдача подарков',mass:'Массовая выдача призов'};
function numberField(name,value,min,max,label){
 return '<label>'+label+'<input type="number" data-config="'+name+'" value="'+Number(value)+'" min="'+min+'" max="'+max+'"></label>';
}
function effectivePrizeChance(prize,prizes){
 const fixed=prizes.reduce((n,p)=>n+(p.active&&p.chance_percent!=null?Number(p.chance_percent)||0:0),0);
 const flexible=prizes.reduce((n,p)=>n+(p.active&&p.chance_percent==null&&p.weight>0?Number(p.weight):0),0);
 if(!prize.active)return 0;
 if(prize.chance_percent!=null)return Number(prize.chance_percent)||0;
 return flexible&&prize.weight>0?Math.max(0,100-fixed)*prize.weight/flexible:0;
}
function prizeChanceText(prize,prizes){
 return effectivePrizeChance(prize,prizes).toLocaleString('ru-RU',{maximumFractionDigits:4})+'%';
}
function renderPrizeEditor(){
 if(!adminData)return '';
 const prizes=adminData.config.prizes;
 let html='<div class="admin-prize-list">';
 prizes.forEach((p,i)=>{
  const active=p.active&&(p.weight>0||p.chance_percent!=null);
  html+='<button type="button" class="admin-prize-card" data-editprize="'+i+'" data-rarity="'+at(p.rarity||'common')+'">'+
   '<span class="admin-prize-icon">'+(icons[p.kind]||'🎁')+'</span>'+
   '<span class="admin-prize-copy"><strong>'+esc(p.title)+'</strong>'+
   '<small>Слот №'+(i+1)+' · '+esc(kindLabels[p.kind]||'Приз')+' · '+esc(rarityLabels[p.rarity]||'Обычный')+'</small></span>'+
   '<span class="admin-prize-odds">'+prizeChanceText(p,prizes)+
   '<small class="'+(active?'is-on':'is-off')+'">'+(active?'Активен':'Отключён')+'</small></span>'+
   '<span class="admin-prize-chevron" aria-hidden="true">›</span></button>';
 });
 html+='</div><button class="admin-add-prize" type="button" id="addPrize">＋ Добавить приз</button>';
 return html+
  '<button class="admin-primary-save" id="savePrizes" type="button">Сохранить все изменения</button>'+
  adminNotice('Точный шанс 0,1–50% закрепляется за призом. Остаток распределяется по весу остальных активных призов. Выигрыш выбирает только сервер.');
}
function renderSinglePrizeEditor(){
 if(!adminData||adminEditorIndex<0||adminEditorIndex>=adminData.config.prizes.length){
  return adminNotice('Не удалось найти приз для редактирования.');
 }
 const p=adminData.config.prizes[adminEditorIndex];
 const typeOptions=[
  ['e','Е-баллы'],['free','Бесплатный прокрут'],['boost','×2 к тапу'],
  ['gift','Подарок'],['coupon','Купон / ссылка'],['pass','Пропуск на сбор']
 ].map(([type,label])=>'<option value="'+type+'"'+(p.kind===type?' selected':'')+'>'+label+'</option>').join('');
 const rarityOptions=Object.entries(rarityLabels).map(([key,label])=>
  '<option value="'+key+'"'+((p.rarity||'common')===key?' selected':'')+'>'+label+'</option>').join('');
 return '<div class="admin-single-prize" data-prizeindex="'+adminEditorIndex+'">'+
  '<div class="prize-editor-preview">'+
   '<span class="prize-editor-emblem">'+(icons[p.kind]||'🎁')+'</span>'+
   '<span><strong>'+esc(p.title)+'</strong><small>Вероятность сейчас: '+prizeChanceText(p,adminData.config.prizes)+'</small></span>'+
  '</div>'+
  '<div class="prize-editor-fields">'+
    '<label class="field-wide">Название приза<input data-field="title" maxlength="120" value="'+at(p.title)+'" required></label>'+
    '<label class="field-wide">Тип приза<select data-field="kind">'+typeOptions+'</select></label>'+
    '<label data-amount-label>'+(p.kind==='e'?'Количество Е':p.kind==='boost'?'Длительность (мин)':p.kind==='gift'||p.kind==='coupon'?'Количество (не используется)':p.kind==='pass'?'Количество пропусков':'Количество вращений')+'<input data-field="amount" inputmode="numeric" type="number" step="1" value="'+Number(p.amount)+'"></label>'+
    '<label>Редкость<select data-field="rarity">'+rarityOptions+'</select></label>'+
    '<label>Точный шанс 0,1–50%<input data-field="chance_percent" type="text" inputmode="decimal" placeholder="Авто (по весу)" value="'+(p.chance_percent??'')+'"></label>'+
    '<label>Вес обычной вероятности<input data-field="weight" type="number" step="1" min="0" max="100000" inputmode="numeric" value="'+Number(p.weight)+'"></label>'+
    '<div class="prize-link-fields field-wide" data-link-fields '+(['gift','coupon'].includes(p.kind)?'':'hidden')+'>'+
      '<label>HTTPS-ссылка на приз<input data-field="url" type="url" maxlength="500" placeholder="https://example.com/redeem" value="'+at(p.url||'')+'"></label>'+
      '<label data-promo-field '+(p.kind==='coupon'?'':'hidden')+'>Промокод<input data-field="coupon_code" maxlength="80" placeholder="SCM-2026" value="'+at(p.coupon_code||'')+'"></label>'+
    '</div>'+
    '<label class="admin-switch-row field-wide">Активен'+
      '<span class="admin-switch"><input type="checkbox" data-field="active" '+(p.active?'checked':'')+' aria-label="Приз активен"><span class="admin-switch-track" aria-hidden="true"></span></span>'+
    '</label>'+
  '</div>'+
  '<p class="editor-hint">Пустой процент означает распределение по весу. Например, 0,1% — один выигрыш из 1000 вращений в среднем, без гарантии. Гостевой пропуск дополнительно ограничен: один выигрыш на всех игроков за 7 суток с последнего выпадения. Процент действует только после окончания этого срока. Сумма точных процентов не должна превышать 100%. Купону нужен промокод или HTTPS-ссылка.</p>'+
  '<button class="admin-primary-save" type="button" id="savePrizes">Сохранить изменения</button>'+
  '<button class="admin-delete-prize" type="button" data-removeprize="'+adminEditorIndex+'">🗑 Удалить приз</button>'+
  '</div>';
}
const MAX_TASK_REWARD_E=100000, MAX_TASK_REWARD_SPINS=20;
function renderTasksEditor(){
 if(!adminTaskData)return '';
 let html='<div id="editorTasks">';
 adminTaskData.tasks.forEach((t,i)=>{
 html+='<div class="admin-block" data-taskindex="'+i+'"><div class="action-row"><h4>📋 Задание '+(i+1)+'</h4><button type="button" data-removetask="'+i+'" class="danger mini-control">Удалить</button></div><div class="form-grid">'+
 '<label>Название<input maxlength="120" data-taskfield="title" value="'+at(t.title)+'"></label>'+
 '<label>Проверяемое действие<select data-taskfield="kind">'+Object.keys(taskKindLabels).map(k=>'<option value="'+k+'" '+(k===t.kind?'selected':'')+'>'+esc(taskKindLabels[k])+'</option>').join('')+'</select></label>'+
 '<label>Цель<input type="number" data-taskfield="target" min="1" max="10000" value="'+t.target+'"></label>'+
 '<label>Тип награды<select data-taskfield="reward_kind"><option value="e" '+(t.reward_kind==='e'?'selected':'')+'>Е-баллы</option><option value="free" '+(t.reward_kind==='free'?'selected':'')+'>Вращения</option></select></label>'+
 '<label>Сколько выдать<input type="number" data-taskfield="reward" inputmode="numeric" step="1" min="1" max="'+(t.reward_kind==='e'?MAX_TASK_REWARD_E:MAX_TASK_REWARD_SPINS)+'" value="'+t.reward+'"></label>'+
 '<label>Период<select data-taskfield="period"><option value="once" '+(t.period==='once'?'selected':'')+'>Один раз</option><option value="daily" '+(t.period==='daily'?'selected':'')+'>Ежедневно</option></select></label>'+
 '<label class="checkline"><input type="checkbox" data-taskfield="active" '+(t.active?'checked':'')+'> Включено</label></div></div>';
 });
 return adminNotice('Награды настраиваются отдельно для каждого задания: 1–100 000 Е или 1–20 бесплатных вращений. Призы на колесе имеют собственные ограничения. Регистрация в SCM Clicker награждается только один раз.')+
 html+'</div><button class="outlined-button" id="addTask" type="button">＋ Добавить задание</button><button class="neon-button" style="margin-top:13px" id="saveTasks" type="button">💾 Сохранить задания</button>';
}
function pullPrizes(){
 if(!adminData)return;
 document.querySelectorAll('[data-prizeindex]').forEach(row=>{
  const p=adminData.config.prizes[Number(row.dataset.prizeindex)];
  row.querySelectorAll('[data-field]').forEach(input=>{
   const k=input.dataset.field;
   p[k]=k==='active'?input.checked:
     k==='chance_percent'?(input.value.trim()===''?null:input.value.trim().replace(',', '.')):
     (k==='amount'||k==='weight'?Number(input.value):input.value);
  });
 });
}
function pullTasks(){
 if(!adminTaskData)return;
 document.querySelectorAll('[data-taskindex]').forEach(row=>{
  const t=adminTaskData.tasks[Number(row.dataset.taskindex)];
  row.querySelectorAll('[data-taskfield]').forEach(input=>{
   const k=input.dataset.taskfield;
   t[k]=k==='active'?input.checked:(k==='target'||k==='reward'?Number(input.value):input.value);
  });
 });
}
function validateTaskEditorRows(){
 const rows=[...document.querySelectorAll('[data-taskindex]')];
 for(const row of rows){
  const kind=row.querySelector('[data-taskfield="reward_kind"]')?.value;
  const amount=row.querySelector('[data-taskfield="reward"]');
  if(!amount)continue;
  const max=kind==='e'?MAX_TASK_REWARD_E:MAX_TASK_REWARD_SPINS;
  const value=Number(amount.value);
  if(!amount.value.trim()||!Number.isSafeInteger(value)||value<1||value>max){
   const name=row.querySelector('h4')?.textContent||'Задание';
   notify(name+': награда должна быть от 1 до '+fmt(max)+(kind==='e'?' Е':' вращений'));
   amount.focus();return false;
  }
 }
 return true;
}
async function adminOpen(key){
 if(!adminData||!adminTaskData)return notify('Настройки ещё загружаются');
 if(!state.is_super&&['settings','prize_edit','probability','cost','limits'].includes(key))return notify('Редактирование настроек доступно только суперадминистратору');
 $('adminMenu').hidden=true;$('adminDetail').hidden=false;$('returnBotBtn').hidden=true;
 $('admin').classList.add('admin-detail-open');
 $('adminDetailTitle').textContent=adminTitles[key]||key;
 $('adminDetail').dataset.view=key;
 let h='';
 if(key==='settings')h=renderPrizeEditor();
 if(key==='prize_edit')h=renderSinglePrizeEditor();
 if(key==='probability'){
  h='<div class="admin-block">'+adminNotice('Точный шанс (0,1–50%) резервируется за выбранным призом. Остаток распределяется между другими активными призами по весу; неактивные призы не выпадают.')+
   adminData.config.prizes.map(p=>'<div class="list-card prize-card" data-rarity="'+at(p.rarity||'common')+'"><span class="emblem">'+(icons[p.kind]||'🎁')+'</span><span class="list-card-main"><b>'+esc(p.title)+'</b><small>'+esc(rarityLabels[p.rarity]||'Обычный')+' · '+(p.chance_percent==null?'Вес '+p.weight:'Точно '+p.chance_percent+'%')+' · '+(p.active?'Включён':'Отключён')+'</small></span><span class="percentage">'+prizeChanceText(p,adminData.config.prizes)+'</span></div>').join('')+
   '</div><button data-adminview="settings" class="outlined-button">Редактировать призы и проценты</button>';
 }
 if(key==='cost')h='<div class="admin-block"><div class="form-grid">'+numberField('cost_e',adminData.config.cost_e,1,10000,'Стоимость вращения в Е')+'</div></div><button class="neon-button" id="saveConfig">💾 Сохранить</button>';
 if(key==='limits')h='<div class="admin-block"><div class="form-grid">'+numberField('min_e',adminData.config.min_e,1,500,'Минимальная награда Е')+numberField('max_e',adminData.config.max_e,1,500,'Максимальная награда Е')+numberField('daily_spin_limit',adminData.config.daily_spin_limit,1,200,'Вращений в день')+'</div></div>'+adminNotice('Изменение минимума или максимума требует скорректировать денежные слоты, иначе сервер не сохранит настройки.')+'<button class="neon-button" id="saveConfig">💾 Сохранить</button>';
 if(key==='missions')h=renderTasksEditor();
 if(key==='statistics'){
  try{
   const stats=await api('/api/roulette/admin/stats');
   h='<div class="list-stack">'+
   '<div class="list-card"><span class="emblem">🎰</span><span class="list-card-main"><b>'+fmt(stats.spins_total)+' вращений</b><small>За всё время</small></span></div>'+
   '<div class="list-card"><span class="emblem">'+icons.e+'</span><span class="list-card-main"><b>'+fmt(stats.spent_e)+' Е потрачено</b><small>На вращения</small></span></div>'+
   '<div class="list-card"><span class="emblem">🎁</span><span class="list-card-main"><b>'+fmt(stats.won_e)+' Е выиграно</b><small>Е-баллы, без подарков</small></span></div>'+
   '<div class="list-card"><span class="emblem">📦</span><span class="list-card-main"><b>'+fmt(stats.pending_gifts)+' подарков на выдаче</b></span></div>'+
   stats.distribution.map(p=>'<div class="list-card"><span class="list-card-main"><b>'+esc(p.title)+'</b></span><span class="percentage">'+fmt(p.count)+'</span></div>').join('')+'</div>';
  }catch(err){h=adminNotice(err.message)}
 }
 if(key==='allhistory'){
  adminHistoryUser=null;adminHistorySearch='';adminHistoryOffset=0;
  adminHistoryVersion++;adminHistoryUsers.clear();
  h=historyBrowserMarkup();
 }
 if(key==='mass'){
  h=!state.is_super?adminNotice('Только для суперадминистраторов'):adminNotice('Для безопасности выдача Е и бесплатных вращений ограничена 100 получателями за операцию. ID должны принадлежать зарегистрированным пользователям SCM Bot. Повторная отправка с тем же ключом не начислит награды дважды.')+
  '<div class="admin-block"><div class="form-grid">'+
  '<label>Награда<select id="grantKind"><option value="e">Е-баллы</option><option value="free">Бесплатные вращения</option><option value="gift">Подарок (ручная выдача)</option></select></label>'+
  '<label>Количество Е / вращений<input id="grantAmount" type="number" min="0" max="500" value="50"></label>'+
  '<label style="grid-column:span 2">Название награды<input id="grantTitle" value="Подарок от SCM PARTY" maxlength="120"></label>'+
  '<label style="grid-column:span 2">Telegram ID получателей, по одному в строке<textarea id="grantRecipients" rows="7" style="width:100%;background:#200e25;color:#fff;border:1px solid #6c2a49;border-radius:9px;padding:9px" placeholder="123456789&#10;987654321"></textarea></label>'+
  '</div></div><button id="grantSubmit" type="button" class="neon-button">🎁 Выдать призы</button>';
 }
 if(key==='gifts')h=adminNotice('Отметка «Выдан» делается только после реальной передачи подарка пользователю.')+
 '<div class="list-stack">'+(adminTaskData.pending_gifts||[]).map(p=>'<div class="list-card"><span class="emblem">🎁</span><span class="list-card-main"><b>'+esc(p.title)+'</b><small>ID пользователя: '+p.user_id+'</small></span><button class="tinybtn" data-giftfulfilled="'+p.id+'">Выдан</button></div>').join('')+
 ((adminTaskData.pending_gifts||[]).length?'':'<div class="empty-card">Подарков на выдаче нет</div>')+'</div>';
 $('adminDetailContent').innerHTML=h||'<div class="empty-card">Раздел не найден</div>';
 scrollContentTop();
 if(key==='allhistory')loadAllHistory();
}
function historyBrowserMarkup(){
 const selected=adminHistoryUser;
 return (selected?'<button type="button" class="outlined-button" id="historyUsersBack">‹ Все пользователи</button><div class="history-user-heading"><b>'+esc(selected.name)+'</b><small>Telegram ID: '+selected.user_id+'</small></div>':'<p class="admin-history-hint">Выберите пользователя, чтобы посмотреть его выигрыши.</p>')+
  '<form id="historySearchForm" class="history-search"><label for="historySearch">'+(selected?'Найти приз у этого пользователя':'Найти пользователя по ID, имени или нику')+'</label><div><input id="historySearch" type="search" maxlength="120" value="'+at(adminHistorySearch)+'" placeholder="'+(selected?'Например: пропуск':'Telegram ID или имя')+'"><button type="submit" class="outlined-button">Найти</button></div></form>'+
  '<div id="historyAll" class="list-stack"></div><button id="loadAllHistory" type="button" class="outlined-button" style="margin-top:14px">Загрузить ещё</button>';
}
function resetHistoryBrowser(){
 adminHistoryOffset=0;adminHistoryVersion++;
 $('adminDetailContent').innerHTML=historyBrowserMarkup();
 loadAllHistory();
}
async function loadAllHistory(){
 const version=adminHistoryVersion,offset=adminHistoryOffset,selected=adminHistoryUser;
 const button=$('loadAllHistory');
 if(!button||button.disabled)return;
 button.disabled=true;
 try{
  const params=new URLSearchParams({offset:String(offset)});
  if(selected){params.set('user_id',String(selected.user_id));params.set('prize',adminHistorySearch)}
  else{params.set('view','users');params.set('search',adminHistorySearch)}
  const data=await api('/api/roulette/admin/history?'+params);
  if(version!==adminHistoryVersion||!$('historyAll'))return;
  const rows=(selected?data.items:data.users)||[];
  $('historyAll').insertAdjacentHTML('beforeend',rows.map(x=>{
   if(!selected){
    adminHistoryUsers.set(String(x.user_id),x);
    return '<button type="button" class="list-card history-user" data-history-user="'+x.user_id+'"><span class="emblem">👤</span><span class="list-card-main"><b>'+esc(x.name)+'</b><small>ID '+x.user_id+' · Выигрышей: '+fmt(x.wins)+'</small></span><span aria-hidden="true">›</span></button>';
   }
   return '<div class="list-card"><span class="emblem">'+(icons[x.kind]||'🎰')+'</span><span class="list-card-main"><b>'+esc(x.title)+'</b><small>'+dateStr(x.date)+'</small></span><span class="percentage">'+(x.price_e?'−'+fmt(x.price_e)+' Е':'Бесплатно')+'</span></div>';
  }).join(''));
  if(!rows.length&&offset===0)$('historyAll').innerHTML='<div class="empty-card">'+(adminHistorySearch?'Ничего не найдено':'История пока пуста')+'</div>';
  adminHistoryOffset+=rows.length;
  button.hidden=!data.has_more;
 }catch(err){if(version===adminHistoryVersion)notify(err.message)}
 finally{button.disabled=false}
}
function adminBack(){
 adminHistoryVersion++;
 if($('adminDetail').dataset.view==='prize_edit'){
  adminEditorIndex=-1;
  adminOpen('settings');
  return;
 }
 $('adminMenu').hidden=false;
 $('returnBotBtn').hidden=false;
 $('adminDetail').hidden=true;
 $('admin').classList.remove('admin-detail-open');
 $('adminDetailContent').innerHTML='';
 scrollContentTop();
}
$('adminBack').addEventListener('click',adminBack);
$('adminExit').addEventListener('click',()=>{
 if($('admin').classList.contains('admin-detail-open'))adminBack();
 else goto('wheel');
});
// When the Android keyboard opens, scroll the focused input into the visible
// part of the editor (never underneath the Telegram keyboard).
$('admin').addEventListener('focusin',e=>{
 const field=e.target;
 if(!field.matches('input,select,textarea'))return;
 setTimeout(()=>{
  if(document.activeElement!==field||currentPage!=='admin')return;
  updateVisibleViewport();
  const rect=field.getBoundingClientRect();
  const bottom=window.visualViewport?.height||window.innerHeight;
  if(rect.bottom>bottom-24||rect.top<12){
   try{field.scrollIntoView({block:'center',inline:'nearest',behavior:'smooth'})}
   catch(err){field.scrollIntoView()}
  }
 },280);
});
$('returnBotBtn').addEventListener('click',()=>{
 if(tg&&typeof tg.close==='function'){tg.close();return}
 goto('home');
});
$('adminMenu').addEventListener('click',e=>{const b=e.target.closest('[data-adminview]');if(b)adminOpen(b.dataset.adminview)});
$('adminDetail').addEventListener('change',e=>{
 const c=e.target.closest('[data-field="kind"]');
 if(!c)return;
 const row=c.closest('[data-prizeindex]'),amt=row?.querySelector('[data-field="amount"]');
 if(amt){const defaults={e:50,free:1,boost:60,gift:0,coupon:0,pass:1};amt.value=defaults[c.value]??0}
 const amountLabel=row?.querySelector('[data-amount-label]');
 if(amountLabel&&amountLabel.firstChild){
  amountLabel.firstChild.textContent={
   e:'Количество Е',free:'Количество вращений',boost:'Длительность (мин)',
   gift:'Количество (не используется)',coupon:'Количество (не используется)',pass:'Количество пропусков'
  }[c.value]||'Количество';
 }
 const linkFields=row?.querySelector('[data-link-fields]');
 if(linkFields)linkFields.hidden=!['gift','coupon'].includes(c.value);
 const promo=row?.querySelector('[data-promo-field]');
 if(promo)promo.hidden=c.value!=='coupon';
 if(row&&!['gift','coupon'].includes(c.value)){
  const url=row.querySelector('[data-field="url"]'),code=row.querySelector('[data-field="coupon_code"]');
  if(url)url.value='';if(code)code.value='';
 }else if(row&&c.value==='gift'){
  const code=row.querySelector('[data-field="coupon_code"]');if(code)code.value='';
 }
});
$('adminDetail').addEventListener('change',e=>{
 const source=e.target.closest('[data-taskfield="reward_kind"]');
 if(!source)return;
 const input=source.closest('[data-taskindex]')?.querySelector('[data-taskfield="reward"]');
 if(input)input.max=source.value==='e'?String(MAX_TASK_REWARD_E):String(MAX_TASK_REWARD_SPINS);
});
$('adminDetail').addEventListener('submit',e=>{
 if(e.target.id!=='historySearchForm')return;
 e.preventDefault();adminHistorySearch=$('historySearch').value.trim();resetHistoryBrowser();
});
$('adminDetail').addEventListener('click',async e=>{
 const historyUser=e.target.closest('[data-history-user]');
 if(historyUser){
  adminHistoryUser=adminHistoryUsers.get(historyUser.dataset.historyUser);
  adminHistorySearch='';resetHistoryBrowser();return;
 }
 if(e.target.closest('#historyUsersBack')){
  adminHistoryUser=null;adminHistorySearch='';resetHistoryBrowser();return;
 }
 const sub=e.target.closest('[data-adminview]');
 if(sub){adminOpen(sub.dataset.adminview);return}
 const edit=e.target.closest('[data-editprize]');
 if(edit){
  pullPrizes();
  adminEditorIndex=Number(edit.dataset.editprize);
  await adminOpen('prize_edit');
  return;
 }
 const rem=e.target.closest('[data-removeprize]');
 if(rem){
  pullPrizes();
  const index=Number(rem.dataset.removeprize);
  const prizes=adminData.config.prizes;
  if(prizes.length<=2)return notify('Должно быть не менее двух секторов');
  if(!Number.isInteger(index)||index<0||index>=prizes.length)return;
  if(!window.confirm('Удалить приз «'+prizes[index].title+'» из рулетки?'))return;
  const snapshot=prizes.slice();
  prizes.splice(index,1);
  rem.disabled=true;
  try{
   const out=await api('/api/roulette/admin/save','POST',adminData.config);
   adminData.config=out.config;adminEditorIndex=-1;
   await refreshState();await adminOpen('settings');
   notify('Приз удалён. Настройки рулетки сохранены.');
  }catch(err){
   adminData.config.prizes=snapshot;
   rem.disabled=false;
   notify(err.message);
  }
  return;
 }
 if(e.target.closest('#addPrize')){
  pullPrizes();
  if(adminData.config.prizes.length>=24)return notify('Максимум 24 сектора');
  adminData.config.prizes.push({
   id:'p_'+Date.now().toString(36),title:'Новый подарок',
   kind:'gift',amount:0,weight:1,active:false,rarity:'rare',chance_percent:null,url:'',coupon_code:''
  });
  adminEditorIndex=adminData.config.prizes.length-1;
  await adminOpen('prize_edit');
  return;
 }
 const save=e.target.closest('#savePrizes, #saveConfig');
 if(save){
  pullPrizes();
  document.querySelectorAll('[data-config]').forEach(el=>{
   adminData.config[el.dataset.config]=Number(el.value);
  });
  save.disabled=true;
  try{
   const out=await api('/api/roulette/admin/save','POST',adminData.config);
   adminData.config=out.config;adminEditorIndex=-1;
   await refreshState();
   if($('adminDetail').dataset.view==='prize_edit')await adminOpen('settings');
   notify('✓ Настройки рулетки сохранены');
  }catch(err){notify(err.message)}
  finally{save.disabled=false}
  return;
 }
 const rm=e.target.closest('[data-removetask]');if(rm){pullTasks();adminTaskData.tasks.splice(Number(rm.dataset.removetask),1);$('adminDetailContent').innerHTML=renderTasksEditor();return}
 if(e.target.closest('#addTask')){
  pullTasks();if(adminTaskData.tasks.length>=30)return notify('Максимум 30 заданий');
  adminTaskData.tasks.push({id:'task_'+Date.now().toString(36),title:'Новое задание',kind:'taps',target:10,reward_kind:'e',reward:50,period:'daily',active:false});
  $('adminDetailContent').innerHTML=renderTasksEditor();return;
 }
 if(e.target.closest('#saveTasks')){
  if(!validateTaskEditorRows())return;
  pullTasks();try{
   const out=await api('/api/roulette/admin/tasks/save','POST',{tasks:adminTaskData.tasks});
   adminTaskData.tasks=out.tasks;notify('✓ Задания сохранены');
  }catch(err){notify(err.message)}return;
 }
 if(e.target.closest('#loadAllHistory')){await loadAllHistory();return;}
 if(e.target.closest('#grantSubmit')){
  if(!state.is_super)return notify('Доступно только суперадминистратору');
  const ids=$('grantRecipients').value.split(/[\s,;]+/).filter(Boolean);
  const numbers=ids.map(x=>Number(x));
  const kind=$('grantKind').value,amount=Number($('grantAmount').value),title=$('grantTitle').value.trim();
  if(ids.length<1||ids.length>100||numbers.some(x=>!Number.isSafeInteger(x)||x<=0))return notify('Введите от 1 до 100 действительных Telegram ID');
  if(!window.confirm('Выдать '+title+' для '+new Set(numbers).size+' пользователей?'))return;
  const key=keyGen();e.target.disabled=true;
  try{
   const out=await api('/api/roulette/admin/grant','POST',{batch_key:key,kind,amount,title,user_ids:[...new Set(numbers)]});
   notify('✓ Награды выданы: '+out.recipients+' получателей');
  }catch(err){notify(err.message)}finally{e.target.disabled=false}
  return;
 }
 const gift=e.target.closest('[data-giftfulfilled]');
 if(gift){
  if(!window.confirm('Подарок действительно передан пользователю?'))return;
  gift.disabled=true;
  try{await api('/api/roulette/admin/gifts/fulfilled','POST',{id:Number(gift.dataset.giftfulfilled)});notify('Подарок отмечен как выданный');await loadAdmin();await adminOpen('gifts')}
  catch(err){gift.disabled=false;notify(err.message)}return;
 }
});
bulbs();
(async function init(){
 try{
  state=await api('/api/roulette/state');
  $('boot').hidden=true;$('app').hidden=false;
  // Menu lives outside <main> so the spinning wheel cannot reflow it.
  // Reveal only after Telegram auth and the rest of the UI are ready.
  $('bottomNav').hidden=false;
  document.querySelector('#bottomNav [data-nav="home"]').setAttribute('aria-current','page');
  render();
  syncHeroVideoPlayback();
  if(!state.registered)showRegistrationGuide();
  loadHallOfFame();
 }catch(e){
  $('boot').innerHTML='<div class="boot-glow">🔒</div><h1>SCM PARTY</h1><p>'+esc(e.message)+'</p>'+
   (e.registrationRequired?'<p><a href="https://t.me/Scm_maria" target="_blank" rel="noopener">💬 Связаться с администратором SCM</a></p>':'<p>Откройте рулетку через кнопку в SCM Bot.</p>');
 }
})();
})();


