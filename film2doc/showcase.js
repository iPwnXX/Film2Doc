// Only loaded for the example. All cue targets are checked against the parsed record.
const extra = $('showcase');
$('locale').before(extra.querySelector('.coverlinks'));
document.querySelector('.screen').before(extra.querySelector('.feature'));
document.querySelector('.timeline').before(extra.querySelector('.cuts'));
document.querySelector('.about').after(extra.querySelector('.credit'));
document.querySelector('main').after(extra.querySelector('.examples'));
if(extra.hasAttribute('data-packaged')){
  pending=Number(document.querySelector('.feature').dataset.preview);
  const restart=button('restart','',()=>seek(0));
  restart.append(make('span','zh','从头播'),make('span','en','Restart'));
  $('back').before(restart);
  const zh=words.zh.unverified,en=words.en.unverified;
  words.zh.unverified='随包原片 · 打包时已核对文件';
  words.en.unverified='Bundled film · checked at packaging';
  $('file').addEventListener('change',()=>{words.zh.unverified=zh;words.en.unverified=en});
}
extra.remove();
const sourceLink = make('a');
sourceLink.href='https://video.blender.org/videos/watch/a69d68a5-a0e0-4a80-9d66-49f093c97aaf';
sourceLink.target='_blank';sourceLink.rel='noopener noreferrer';
sourceLink.append(make('span','zh','Blender 官方片源 ↗'),make('span','en','Blender film page ↗'));
$('empty').append(sourceLink);
words.zh.empty='按播放，文字会随影片出现。每条记录到结束时才显示。';
words.zh.privacy='本机回看 · 打开页面无需登录，不会上传影片。';
words.en.privacy='Local playback · no sign-in or video upload.';
words.en.empty='Press play to follow the record, or select a cue to search the film.';
if(!D.video){
  words.zh.empty='点上方“全片搜索”或选择一个片段，即可查阅这份档案。';
  words.en.empty='Select Search all or a scene to read the record without the movie.';
  words.zh.hint='档案可直接搜索。播放请打开完整版演示或选同版原片。';
  words.en.hint='Search the record here. Play from the demo ZIP or choose a matching film.';
}
if(new URLSearchParams(location.search).has('embed'))document.body.classList.add('embedded');
const tip = make('div','language-tip en','Chinese notes · original dialogue. Try 蜗牛 (snail).');
$('filters').after(tip);
const urlLang=new URLSearchParams(location.search).get('lang');
if(['zh','en'].includes(urlLang)) lang=urlLang;
function guideLinks(){
  for(const a of document.querySelectorAll('[data-guide]')){
    const link=new URL(a.href);
    link.searchParams.set('lang',lang);
    a.href=link;
  }
}
$('locale').addEventListener('click',()=>{
  guideLinks();
  const self=new URL(location.href);
  self.searchParams.set('lang',lang);
  try{history.replaceState({},'',self)}catch{}
});
guideLinks();
for(const b of document.querySelectorAll('[data-cue]')){
  b.addEventListener('click',()=>{
    const row=D.rows.find(r=>r.id===b.dataset.cue);
    if(!row)return;
    const term=b.dataset.term;
    const needle=term.toLowerCase();
    track='';query=needle;$('search').value=term;
    if(ready){
      mode('now');
    }else{
      mode('full');filters();
      const index=shown.findIndex(r=>r.id===row.id);
      if(index>=0){
        offset=Math.floor(index/batch)*batch;render(shown.length);
        const target=log.querySelector('[data-id="'+row.id+'"]');
        for(const x of log.querySelectorAll('.record'))x.classList.toggle('pin',x===target);
        if(target)log.scrollTop+=target.getBoundingClientRect().top-log.getBoundingClientRect().top-8;
      }
    }
    for(const x of document.querySelectorAll('.cuts button'))x.setAttribute('aria-pressed',String(x.dataset.cue===row.id));
    if(document.querySelector('.feature').getBoundingClientRect().top<0)document.querySelector('.feature').scrollIntoView({block:'start'});
    seek(row.a);
  });
}
function clearCue(){
  for(const x of document.querySelectorAll('.cuts button'))x.removeAttribute('aria-pressed');
  for(const x of log.querySelectorAll('.pin'))x.classList.remove('pin');
}
$('search').addEventListener('input',clearCue);
$('filters').addEventListener('click',clearCue);
document.querySelector('.desk nav').addEventListener('click',clearCue);
window.addEventListener('hashchange',clearCue);
log.addEventListener('click',e=>{
  const example=e.target.closest('[data-find]');
  if(!example)return;
  track='';
  $('search').value=example.dataset.find;
  query=example.dataset.find.toLowerCase();
  clearCue();filters();mode('full');
  $('full').focus({preventScroll:true});
});
