'use strict';
(() => {
const $ = id => document.getElementById(id);
const D = JSON.parse($('data').textContent);
const v = $('video'), log = $('log'), map = $('map');
const words = {
  en:{now:"Now",choose:'Open local film',source:'Choose file',hint:'Choose the film that goes with this record.',error:'Could not play the linked file. Try a local MP4 (H.264 / AAC).',play:'Play',pause:'Pause',map:'TRACKS  /  SOURCE TIME',maphelp:'Shots · Visuals · Speech · Sound. Click the strip to jump.',guide:'Reading notes & source coverage',intro:'Now shows complete entries spanning the playhead and can reveal the rest of an action. Follow shows text when a record ends. The track strip shows timing only. Search all and Overview can reveal later events. The browser seeks approximately. Confirm the film edition and check the source before quoting.',privacy:'Local page with embedded text. Keep private material private.',live:'Follow',full:'Search all',notes:'Overview',placeholder:'Words or ID',shot:'Shots',visual:'Visuals',speech:'Speech',sound:'Sound',all:'All',follow:'Resume follow',watch:'Following',warning:'Includes spoilers',unverified:'Source not verified. Check the film edition.',empty:'Play or seek. Completed records appear here. To read without a video, select Search all.',filtered:'No match here. Search looks for exact wording. Try an object or a name, then look for an action in the results.',widen:'Choose All to search every track.',timing:'Follow only shows records that have ended.',more:'More',prev:'Earlier',details:'Evidence',edit:'Notes · spoilers',unsure:'Uncertain',nooverview:'No end sections in this document.',pending:'Some revisions did not apply. See the original text.',range:'The last record goes past the film. Check the version.',loading:'Choose a film to play this record.',jump:'Jump to',row:'records',nospoil:'So far',summary:'Summary',people:'People',question:'Questions',active:'Now playing',nav:'Search all four tracks'},
  zh:{now:"此刻",choose:'选择本机影片',source:'换片源',hint:'选择这份底稿对应的原片',error:'无法播放关联文件。请重选本机影片，可尝试 H.264 / AAC 的 MP4。',play:'播放',pause:'暂停',map:'四轨分布  /  原片时间',maphelp:'从上到下是镜头、画面、台词、声音。点击色带跳转。',guide:'阅读方法与档案缺口',intro:'“此刻”显示跨过播放时间的完整条目，可能提前说出动作结果。同步跟看时每条记录到结束才出现，色带只显示记录的时间分布。全片搜索和片后内容会透露后续情节。浏览器定位有误差，引用前请核对片源版本和原片。',privacy:'网页包含稿件内容，仅在本地读取影片，请妥善保管。',live:'同步跟看',full:'全片搜索',notes:'片后内容',placeholder:'输入字词或编号',shot:'镜头',visual:'画面',speech:'台词',sound:'声音',all:'全部',follow:'恢复跟随',watch:'正在跟随',warning:'含后续情节',unverified:'未校验影片版本，请与建档片源核对。',empty:'播放或跳到有记录的时刻。每条内容结束后才显示。没有原片也可以用「全片搜索」读稿。',filtered:'这里没搜到。搜索按原文字词匹配。先搜一个物件或人名，再从结果里挑动作词。',widen:'选「全部」可以查四条轨道。',timing:'跟看时只显示已经结束的记录。',more:'再看一些',prev:'前面的记录',details:'查看依据',edit:'修订与注释 · 可能剧透',unsure:'存疑',nooverview:'这份稿没有附片后章节。',pending:'有未生效的修订，请核对原稿开头。',range:'记录超出片长，请核对是否同一版影片。',loading:'选择原片后才能回放这条记录。',jump:'跳到',row:'条',nospoil:'已出现',summary:'总述',people:'人物',question:'疑问',active:'当前时段',nav:'搜索四轨'}
};
const tracks=['shot','visual','speech','sound'];
const fmt=ms=>{
  const s=Math.floor(ms/1000), pad=n=>String(n).padStart(2,'0');
  return (s>=3600?Math.floor(s/3600)+':':'')+pad(Math.floor(s/60)%60)+':'+pad(s%60)+'.'+String(Math.floor(ms%1000)).padStart(3,'0');
};
const make=(name,cls,txt)=>{const e=document.createElement(name);if(cls)e.className=cls;if(txt!=null)e.textContent=txt;return e;};
const button=(cls,txt,fn)=>{let e=make('button',cls,txt);e.onclick=fn;return e;};
const end=D.rows.reduce((m,r)=>Math.max(r.b,m),0);
const ordered=[...D.rows].sort((a,b)=>a.b-b.b||a.a-b.a);
const present=()=>Math.round(v.currentTime*1000)||0;
const length=()=>Math.round(v.duration*1000)||end||1;
let lang=D.lang, t=words[lang], view='live', track='', query='', follow=true, offset=0;
let localURL, pending=null, ready=false, shown=[], lastCount=-1, lastSecond=-1;
const batch=100;
function msg(x){$('status').textContent=x}
function seek(ms,play=true){
  if(!ready){pending=ms;msg(v.error?t.error:t.loading);return}
  v.currentTime=Math.min(length(),Math.max(0,ms))/1000;
  if(play)v.play().catch(()=>{if(v.error)fail()});
  tick()
}
function fail(){
  ready=false;$('empty').hidden=false;$('hint').textContent=t.error;
  msg(t.error);updateControls()
}
function updateControls(){
  $('toggle').textContent=v.paused?t.play:t.pause;
  for(const id of ['toggle','forward','back'])$(id).disabled=!ready;
  $('follow').hidden=view!=='live';
  $('follow').textContent=follow?t.watch:t.follow;
}
function entry(r){
  const el=make('article','record');
  el.dataset.id=r.id;el.dataset.locale=lang;
  const b=button('entry','',()=>seek(r.a));
  const kind=make('span','kind',t[r.k]);
  kind.style.setProperty('--tint','var(--'+r.k+')');
  b.append(make('time','stamp',fmt(r.a)),kind,make('span','body',(r.uncertain?'['+t.unsure+'] ':'')+r.text));
  b.title=t.jump+' '+fmt(r.a);
  const details=make('details');
  details.append(make('summary','',r.id+'  ·  '+t.details),make('p','',fmt(r.a)+' – '+fmt(r.b)+' · L'+r.line),make('p','',r.details));
  if(r.note){
    const n=make('details','note');n.append(make('summary','',t.edit),make('p','',r.note));details.append(n)
  }
  el.append(b,details);return el
}
function summary(){
  log.replaceChildren();
  for(const [name,lines] of Object.entries(D.sections)){
    const label=({'总述':t.summary,'人物':t.people,'疑问':t.question})[name]||name;
    const group=make('details','chapter');group.append(make('summary','',label+' · '+lines.length));
    group.ontoggle=()=>{if(group.open&&group.children.length===1)for(const s of lines)group.append(make('p','',s))};
    log.append(group)
  }
  if(!log.children.length)log.append(make('p','msg',t.nooverview))
}
function filter(){
  const list=view==='live'?ordered:D.rows;
  shown=list.filter(r=>(!track||track===r.k)&&(!query||[r.id,r.kind,r.details].join(' ').toLowerCase().includes(query)));
  lastCount=-1;lastSecond=-1;offset=0;log.scrollTop=0;tick();
}
function count(ms){
  if(view==='full')return shown.length;
  let lo=0,hi=shown.length;
  while(lo<hi){const mid=(lo+hi)>>1;if(shown[mid].b<=ms)lo=mid+1;else hi=mid}
  return lo
}
function render(n){
  if(view==='live'&&follow)offset=Math.max(0,n-batch);
  else if(offset>=n)offset=Math.max(0,n-batch);
  const before=log.scrollTop;
  // Pausing the scroll to inspect a record must also keep its details open.
  const old=new Map(Array.from(log.querySelectorAll('.record'),e=>[e.dataset.id,e]));
  log.replaceChildren();
  if(!n){
    const tips=[query&&t.filtered,track&&t.widen,view==='live'&&t.timing];
    log.append(make('p','msg',!track&&!query?t.empty:tips.filter(Boolean).join(' ')));
    if(view==='live'&&!query&&!track&&$('welcome'))log.append($('welcome').content.cloneNode(true))
  }
  if(offset>0)log.append(button('more',t.prev,()=>page(-1)));
  for(const r of shown.slice(offset,Math.min(n,offset+batch))){
    const prev=old.get(r.id);
    if(prev&&prev.dataset.locale===lang){log.append(prev);continue}
    const row=entry(r);
    if(prev){
      const flags=[...prev.querySelectorAll('details')].map(d=>d.open);
      row.querySelectorAll('details').forEach((d,i)=>{d.open=flags[i]});
    }
    log.append(row)
  }
  if(n>offset+batch)log.append(button('more',t.more,()=>page(1)));
  log.scrollTop=!n?0:follow&&view==='live'?log.scrollHeight:before;
  lastCount=n;lastSecond=-1
}
function page(delta){
  follow=false;offset=Math.max(0,offset+delta*batch);
  render(count(present()));log.scrollTop=0;updateControls()
}
// Use the start and end times from the final document, including overlapping sounds.
// The timeline is half-open. Moving backwards undoes events, including seeks from the end.
const events=D.rows.filter(r=>r.b>r.a).flatMap(r=>[[r.a,true,r],[r.b,false,r]]).sort((a,b)=>a[0]-b[0]);
const activeRows=new Set();
let eventIndex=0,lastNow=-1,lastLanguage='';
function current(ms){
  while(eventIndex>0&&events[eventIndex-1][0]>ms){
    const [,wasStart,r]=events[--eventIndex];
    if(wasStart)activeRows.delete(r);else activeRows.add(r)
  }
  while(eventIndex<events.length&&events[eventIndex][0]<=ms){
    const [,isStart,r]=events[eventIndex++];
    if(isStart)activeRows.add(r);else activeRows.delete(r)
  }
  if(lastNow===eventIndex&&lang===lastLanguage)return;
  const initial=lastNow<0;
  lastNow=eventIndex;lastLanguage=lang;
  const open=new Set([...log.querySelectorAll('details[open]')].map(d=>d.closest('[data-id]')?.dataset.id));
  $('count').textContent=lang==='zh'?'最终稿 · 按播放时间显示，含本条后续内容':'Final record · may reveal how a shot ends';
  const content=document.createDocumentFragment();
  for(const k of tracks){
    const group=make('section','at-track');
    group.style.setProperty('--tint','var(--'+k+')');
    const records=[...activeRows].filter(r=>r.k===k).sort((a,b)=>b.a-a.a||a.b-b.b);
    group.append(make('h3','at-label',t[k]));
    if(!records.length)group.append(make('span','at-blank',lang==='zh'?'此刻没有对应记录':'No matching entry'));
    for(const r of records){
      const box=make('div','at-entry');box.dataset.id=r.id;
      box.append(make('p','',(r.uncertain?'['+t.unsure+'] ':'')+r.text));
      const details=make('details');
      details.append(make('summary','',fmt(r.a)+' – '+fmt(r.b)+'  ·  '+t.details),
        make('small','',r.id+'  ·  L'+r.line),make('p','',r.details));
      if(r.note)details.append(make('strong','',t.edit),make('p','',r.note));
      details.open=open.has(r.id);
      box.append(details);group.append(box)
    }
    content.append(group)
  }
  log.replaceChildren(content);
  if(initial||!v.paused)log.scrollTop=0;
}
let painting=0;
function nextFrame(){
  painting=0;
  if(view!=='now'||v.paused)return;
  if(!v.seeking)tick();
  painting=requestAnimationFrame(nextFrame)
}
function schedule(){
  if(!painting&&view==='now'&&!v.paused)painting=requestAnimationFrame(nextFrame)
}
v.addEventListener('play',schedule);
log.addEventListener('click',e=>{
  if(view==='now'&&e.target.closest('summary'))v.pause()
});

function tick(){
  const ms=present();
  $('clock').textContent=fmt(ms);
  if(view==='now'){current(ms);draw(ms);return}
  if(view!=='notes'){
    const n=count(ms);
    if(n!==lastCount){
      $('count').textContent=(view==='live'?t.nospoil:t.warning)+'  ·  '+n+' '+(lang==='en'&&n===1?'record':t.row);
      if(follow||n<lastCount||lastCount<=offset+batch)render(n);
      lastCount=n
    }
    if(view==='full'&&lastSecond!==ms){
      const dom=log.querySelectorAll('.record');
      for(let i=0;i<dom.length;i++){
        const r=shown[offset+i];
        dom[i].classList.toggle('current',r.a<=ms&&ms<r.b)
      }
      lastSecond=ms
    }
  }
  draw(ms)
}
function filters(){
  $('filters').replaceChildren();
  for(const k of ['',...tracks]){
    const b=button(k===track?'on':'',t[k||'all']+(k?' '+(D.stats[k]||0):''),()=>{track=k;filters();filter()});
    b.setAttribute('aria-pressed',String(k===track));
    if(k)b.style.setProperty('--tint','var(--'+k+')');
    $('filters').append(b)
  }
}
function mode(next){
  view=next;follow=true;
  for(const id of ['now','live','full','notes']){
    $(id).classList.toggle('on',id===view);
    $(id).setAttribute('aria-pressed',String(id===view))
  }
  $('lookup').hidden=view==='notes'||view==='now';updateControls();
  lastNow=-1;
  if(view==='now'){tick();schedule();return}
  if(view==='notes'){$('count').textContent=t.warning;summary();return}
  filter()
}
function translate(){
  t=words[lang];document.documentElement.lang=lang==='en'?'en':'zh-CN';
  for(const e of document.querySelectorAll('[data-t]'))e.textContent=t[e.dataset.t];
  $('title').textContent=document.title=D.title;
  $('locale').textContent=lang==='zh'?'English':'中文';
  $('search').placeholder=t.placeholder;$('search').setAttribute('aria-label',t.nav);
  $('hint').textContent=v.error?t.error:t.hint;
  $('warnings').textContent=[...D.warnings,D.pending?t.pending:''].join(' ');
  msg(ready?(end>length()+1000?t.range:t.unverified):'');
  filters();updateControls();
  if(view==='notes'){$('count').textContent=t.warning;summary()}
  else{lastCount=-1;tick()}
  baseMap()
}
let under;
function baseMap(){
  const rect=map.getBoundingClientRect();
  map.width=Math.max(1,Math.round(rect.width*devicePixelRatio));map.height=Math.max(1,Math.round(rect.height*devicePixelRatio));
  const ctx=map.getContext('2d'),w=map.width,h=map.height/4;
  ctx.fillStyle='#172024';ctx.fillRect(0,0,w,map.height);
  const styles=getComputedStyle(document.body);
  tracks.forEach((k,i)=>{
    ctx.fillStyle=styles.getPropertyValue('--'+k);ctx.globalAlpha=.55;
    for(const r of D.rows)if(r.k===k)ctx.fillRect(r.a*w/length(),i*h+2,Math.max(1,(r.b-r.a)*w/length()-1),h-4)
  });
  ctx.globalAlpha=1;under=ctx.getImageData(0,0,w,map.height);$('span').textContent=fmt(length());draw(present())
}
function draw(ms){
  if(!under)return;
  const ctx=map.getContext('2d');ctx.putImageData(under,0,0);
  ctx.fillStyle='#fff';ctx.fillRect(Math.min(map.width-2,ms/length()*map.width),0,2*devicePixelRatio,map.height)
}
for(const id of ['now','live','full','notes'])$(id).onclick=()=>mode(id);
$('search').oninput=e=>{query=e.target.value.trim().toLowerCase();filter()};
$('locale').onclick=()=>{lang=lang==='zh'?'en':'zh';translate()};
$('follow').onclick=()=>{follow=true;lastCount=-1;updateControls();tick()};
for(const e of ['wheel','touchstart','pointerdown','keydown'])log.addEventListener(e,()=>{follow=false;updateControls()},{passive:true});
$('toggle').onclick=()=>v.paused?v.play().catch(fail):v.pause();
$('back').onclick=()=>seek(present()-5000,false);
$('forward').onclick=()=>seek(present()+5000,false);
$('choose').onclick=$('source').onclick=()=>$('file').click();
$('file').onchange=e=>{
  const f=e.target.files[0];if(!f)return;
  if(localURL)URL.revokeObjectURL(localURL);
  ready=false;v.src=localURL=URL.createObjectURL(f);e.target.value='';updateControls()
};
v.onloadedmetadata=()=>{
  ready=true;$('empty').hidden=true;msg(end>length()+1000?t.range:t.unverified);
  if(pending!==null){const at=pending;pending=null;seek(at,false)}
  baseMap();updateControls();tick()
};
v.onerror=fail;
v.onpause=v.onplay=updateControls;v.onseeked=v.onseeking=v.ontimeupdate=tick;
map.onclick=e=>seek(e.offsetX/map.clientWidth*length());
window.addEventListener('resize',baseMap);
function fromRecordLink(){
  const rid=new URLSearchParams(location.hash.slice(1)).get('record');
  if(!rid)return;
  const r=D.rows.find(x=>x.id===rid);
  if(!r)return;
  v.pause();track='';query=rid.toLowerCase();$('search').value=rid;
  filters();mode('full');seek(r.a,false)
}
window.addEventListener('hashchange',fromRecordLink);
/*optional-feature*/
const initialTime=new URLSearchParams(location.search).get('at');
const supplied=initialTime!==null&&initialTime!==''&&Number.isFinite(+initialTime)&&+initialTime>=0;
if(supplied)pending=Math.round(Number(initialTime)*1000);
translate();mode((document.body.classList.contains('featured')||supplied)&&D.video?'now':'live');
if(D.video)v.src=D.video;
fromRecordLink();
})();
