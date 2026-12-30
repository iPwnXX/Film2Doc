'use strict';
(() => {
  const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
  const aside=$('.sidebar'), locale=$('#locale'), menu=$('#menu');
  const lang=()=>document.documentElement.lang==='en'?'en':'zh';
  const description = $('meta[name="description"]');
  const chineseDescription = description.content;
  const canonical = document.createElement('link');
  canonical.rel = 'canonical';
  document.head.append(canonical);
  function translate(l){
    description.content = l === 'en' ? description.dataset.en : chineseDescription;
    canonical.href = $('link[hreflang="' + l + '"]').href;
    document.documentElement.lang=l==='en'?'en':'zh-CN';
    locale.textContent=l==='en'?'中文':'English';
    document.title=document.body.dataset[l]+' · Film2Doc';
    for(const a of $$('a[href]')){
      if(!a.dataset.original)a.dataset.original=a.getAttribute('href');
      const path=a.dataset.original;
      if(/^(index|archive|workflow|play)\.html/.test(path)){
        const url=new URL(path,location.href);
        if(path==='index.html'){a.href=l==='en'?'en.html':path;continue}
        if(l==='en')url.searchParams.set('lang','en');
        a.href=url
      }else if(a.dataset.enHref)a.href=l==='en'?a.dataset.enHref:path
    }
    for(const e of $$('[data-placeholder]')) e.placeholder=l==='en'?e.dataset.placeholderEn:e.dataset.placeholder;
    document.dispatchEvent(new CustomEvent('language',{detail:l}));
  }
  function toggle(open){
    aside.classList.toggle('open',open);
    menu.setAttribute('aria-expanded',String(open))
  }
  menu.onclick=()=>toggle(!aside.classList.contains('open'));
  document.addEventListener('keydown',e=>{if(e.key==='Escape')toggle(false)});
  document.addEventListener('click',e=>{if(!aside.contains(e.target)||e.target.closest('a'))toggle(false)});
  locale.onclick=()=>{
    const l=lang()==='en'?'zh':'en';
    translate(l);
    const url=new URL(location.href);
    if(l==='en')url.searchParams.set('lang','en');else url.searchParams.delete('lang');
    try{history.replaceState({},'',url)}catch{}
  };
  for(const group of $$('[data-tabs]')){
    const buttons=[...group.querySelectorAll('[data-pick]')],panels=[...group.querySelectorAll('[data-pane]')];
    const pick=key=>{
      for(const b of buttons)b.setAttribute('aria-pressed',String(b.dataset.pick===key));
      for(const p of panels)p.hidden=p.dataset.pane!==key
    };
    for(const b of buttons)b.onclick=()=>pick(b.dataset.pick);
    if(buttons.length)pick(buttons[0].dataset.pick)
  }
  for(const b of $$('[data-copy]')) b.onclick=async()=>{
    const node=document.getElementById(b.dataset.copy);
    const s=node.innerText.trim(),before=b.innerHTML;
    try{await navigator.clipboard.writeText(s);b.textContent=lang()==='en'?'Copied':'已复制'}
    catch{
      const selection=window.getSelection();selection.removeAllRanges();selection.selectAllChildren(node);
      b.textContent=lang()==='en'?'Copy selected text':'请复制选中文字'
    }
    setTimeout(()=>{b.innerHTML=before},2100)
  };
  const toc=$$('.toc a');
  function update(){
    let now=toc[0];
    for(const a of toc){const target=document.getElementById(a.hash.slice(1));if(target&&target.getBoundingClientRect().top<innerHeight*.38)now=a}
    for(const a of toc)a.classList.toggle('active',a===now)
  }
  window.addEventListener('scroll',update,{passive:true});update();
  translate(new URLSearchParams(location.search).get('lang')==='en'?'en':'zh')
})();
