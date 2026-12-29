import {tText,tHtml,locale} from './i18n.js';
import {offline,messageKey} from './offline-session.js';
import {available,draft,edit,pending,resolve} from './offline-sync.js';
import {vaultStatus} from './offline-vault.js';

const label=(key,values)=>tText('offline:'+key,values);
const html=key=>tHtml('offline:'+key);
const button=(id,key,kind='')=>`<button type="button" class="of-btn ${kind}" data-of="${id}">${html(key)}</button>`;
const date=ts=>new Date(ts).toLocaleString(locale(),{day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'});
// Bound the comparison to a linear scan, even for long, unrelated documents.
// Render the changed span as text nodes, never as user-supplied markup.
function difference(target,version,other){
  const left=[...version.title+'\n'+version.body],right=[...other.title+'\n'+other.body];
  const limit=Math.min(left.length,right.length);
  let start=0,end=0;
  while(start<limit && left[start]===right[start])start++;
  while(end<limit-start && left.at(-1-end)===right.at(-1-end))end++;
  const mark=document.createElement('mark');
  mark.textContent=left.slice(start,left.length-end).join('');
  target.replaceChildren(left.slice(0,start).join(''),mark,left.slice(left.length-end).join(''));
}
const mark='<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="3" width="15" height="18" rx="3"/><path d="M3 7h4M3 12h4M3 17h4M10 12l2 2 4-5"/></svg>';
const banner=()=>`<div class="of-brand">${mark}<strong>${html('title')}</strong></div>`;
export function phraseFields(create){
  return `<label>${html('phrase')}<input type="password" maxlength="1024" name="phrase" autocomplete="off" required></label>
    ${create?`<span class="of-hint">${html('phraseHint')}</span><label>${html('repeat')}<input type="password" name="repeat" autocomplete="off" required maxlength="1024"></label>`:''}`;
}
export function readPhrase(form){
  const value=form.elements.phrase.value;
  if([...value.trim()].length<12)throw {code:'short'};
  if(form.elements.repeat && form.elements.repeat.value!==value)throw {code:'different'};
  return value;
}
export function summary(data){
  const count=data.items.filter(i=>i.id&&available(i)).length;
  return label(data.partial?'partial':data.more?'more':'count',{n:count});
}

export function editor(root,exit){
  const controller=new AbortController(),signal=controller.signal;
  const $=s=>root.querySelector(s),action=id=>$('[data-of="'+id+'"]');
  let vault,selected,rev,edited=false,saveError,saving=Promise.resolve(),display=0,tick,compareVersion;
  let mode='',buffer=0,renderedKey,renderedRev,composition=false;
  root.classList.add('of-root');
  const on=(el,event,handler)=>el.addEventListener(event,handler,{signal});
  function warn(error){
    if(signal.aborted)return;
    const target=$('[data-of-alert]');
    if(target)target.textContent=label(messageKey(error));
    const list=$('[data-of-list-alert]');
    if(list)list.textContent=label(messageKey(error));
  }
  async function leave(){
    if(!await flush())return;
    if(exit){controller.abort();exit();}
    else location.assign('/');
  }
  let switching=false;
  async function switchEditor(work){
    if(switching)return;
    switching=true;
    const inputs=root.querySelectorAll('.of-fields input,.of-fields textarea');
    // Freeze the current inputs synchronously. An IDB round trip must never
    // assign the first keystroke of a new note to the previously active page.
    for(const input of inputs)input.readOnly=true;
    try{await work();}
    catch(error){warn(error);}
    finally{
      for(const input of inputs)input.readOnly=false;
      switching=false;
    }
  }
  function bind(id,fn){
    const target=action(id);
    if(target)target.onclick=()=>['new','discard','copy','merge','remote','list'].includes(id)
      ?switchEditor(fn):Promise.resolve().then(fn).catch(warn);
  }
  function showGate(){
    const token=++display;
    clearTimeout(tick);
    if(!document.hidden)root.classList.remove('of-hidden');
    mode='gate';vault=null;selected=offline.selected=null;edited=false;composition=false;saveError=null;
    root.classList.remove('of-detail');
    renderedKey=renderedRev=compareVersion=null;
    root.innerHTML=`<section class="of-gate"><form class="of-box">${banner()}<p>${html('unlockHint')}</p>
      ${phraseFields(false)}<div role="alert" data-of-alert></div>
      <button class="of-btn of-main" type="submit">${html('unlock')}</button>
      ${button('exit',exit?'close':'backOnline')}</form></section>`;
    bind('exit',leave);
    const form=$('form');
    if(['expired','blocked','account','signIn'].includes(offline.status))$('[data-of-alert]').textContent=label(offline.status);
    form.onsubmit=async e=>{
      e.preventDefault();
      const submit=$('[type=submit]');
      if(submit.disabled)return;
      submit.disabled=true;
      try{
        const phrase=readPhrase(form);form.reset();
        await offline.unlock(phrase);
      }catch(error){warn(error);}
      finally{submit.disabled=false;}
    };
    void vaultStatus().then(({exists,blocked})=>{
      if(token!==display||signal.aborted)return;
      if(!exists || blocked&&!navigator.onLine){
        form.querySelector('label').hidden=true;
        form.querySelector('[type=submit]').hidden=true;
        form.querySelector('p').textContent=label(exists?'blocked':'missing');
      }
    }).catch(warn);
  }
  function mount(){
    mode='open';vault=offline.vault;
    root.innerHTML=`<section class="of-layout">
      <header>${banner()}<div class="of-buttons">${button('refresh','refresh')}${button('lock','lock')}${button('exit',exit?'close':'backOnline')}</div></header>
      <aside><div class="of-count"></div>${button('new','new','of-main')}<div role="alert" data-of-list-alert></div><nav aria-label="${html('title')}"></nav><div class="of-hint" data-local-warning></div></aside>
      <article><div class="of-toolbar">${button('list','list')}<span role="status" data-of-state></span></div>
        <div role="alert" data-of-alert></div><div class="of-empty">${html('empty')}</div>
        <div class="of-fields" hidden>
          <input class="of-title" aria-label="${html('noteTitle')}" placeholder="${html('untitled')}" maxlength="200" autocomplete="off" spellcheck="false">
          <div class="of-conflict" hidden></div>
          <textarea aria-label="${html('text')}" placeholder="${html('start')}" maxlength="200000" autocomplete="off" spellcheck="false"></textarea>
          <div class="of-meta"><span></span>${button('discard','discard','of-danger')}</div>
        </div>
      </article>
    </section>`;
    bind('exit',leave);
    bind('lock',async()=>{if(await flush())offline.lock();});
    bind('refresh',async()=>{if(await flush())await offline.sync();});
    bind('new',async()=>{
      if(!await flush())return;
      const key=crypto.randomUUID();
      await vault.update(state=>draft(state,{title:label('untitled'),body:''},selected,key));
      await select(key);
      $('.of-title')?.select();
    });
    bind('list',async()=>{if(await flush())root.classList.remove('of-detail');});
    bind('discard',async()=>{
      if(!await flush() || !confirm(label('discardAsk')))return;
      await vault.update(state=>resolve(state,selected,rev,undefined,'drop'));
      selected=offline.selected=null;
      root.classList.remove('of-detail');
      await render();
    });
    for(const input of root.querySelectorAll('input,textarea')){
      input.oncompositionstart=()=>{composition=true;};
      input.oncompositionend=()=>{composition=false;queueEdit();};
      input.oninput=queueEdit;
    }
  }

  function queueEdit(){
    edited=true;saveError=null;
    $('[data-of-state]').textContent=label('saving');
    if(composition||switching)return;
    const key=selected,seq=++buffer,v=vault;
    const text={title:$('.of-title').value,body:$('textarea').value};
    saving=saving.then(async()=>{
      if(seq!==buffer || !v || v.locked || selected!==key)return;
      let savedKey;
      try{
        const expected=rev;
        const state=await v.update(state=>{savedKey=edit(state,key,expected,text);});
        if(v.locked||vault!==v)return;
        selected=offline.selected=savedKey;
        renderedKey=savedKey;
        rev=renderedRev=state.items.find(i=>i.key===savedKey).rev;
        if(seq!==buffer){
          if(key!==savedKey)queueEdit();
          return;
        }
        edited=false;
        if(!navigator.onLine)offline.emit('disconnected');
        else offline.schedule(850);
        await render();
      }catch(error){
        if(seq!==buffer || v.locked)return;
        saveError=error;
        if(error.code==='expired'){offline.lock();return;}
        $('[data-of-alert]').textContent=label('unsaved');
        $('[data-of-state]').textContent=label(messageKey(error));
      }
    });
  }
  async function flush(){
    await saving;
    return !saveError && !edited;
  }
  async function select(key){
    if(!await flush())return;
    selected=offline.selected=key;
    root.classList.add('of-detail');
    await render();
  }
  function compare(item){
    const panel=$('.of-conflict');
    panel.hidden=!(item.conflict||item.uncertain);
    if(panel.hidden){panel.replaceChildren();compareVersion=null;return;}
    const version=item.conflict?.version;
    const token=item.key+':'+version+':'+item.rev;
    if(compareVersion===token)return;
    const local=compareVersion?.startsWith(item.key+':') && action('mine')?.getAttribute('aria-pressed')==='true';
    compareVersion=token;
    panel.innerHTML=`<strong>${html(item.uncertain?'uncertain':'conflict')}</strong>
      ${item.conflict?`<div class="of-versions">${button('theirs','serverVersion')}${button('mine','localVersion')}</div>
        <div class="of-hint"></div><pre></pre>`:''}
      <div class="of-buttons">${button('copy','copy')}${item.conflict?button('remote','remote')+button('merge','merge'):''}</div>`;
    if(item.conflict){
      const show=mine=>{
        const version=mine?item:item.conflict;
        action('mine').setAttribute('aria-pressed',String(mine));
        action('theirs').setAttribute('aria-pressed',String(!mine));
        panel.querySelector('.of-hint').textContent=date(version.updated*1000);
        difference(panel.querySelector('pre'),version,mine?item.conflict:item);
      };
      bind('mine',()=>show(true));
      bind('theirs',()=>show(false));
      show(local);
    }
    for(const choice of ['copy','remote','merge'])bind(choice,async()=>{
      if(!await flush()||!confirm(label(choice+'Ask')))return;
      const text={title:$('.of-title').value,body:$('textarea').value};
      let key;
      await vault.update(state=>{key=resolve(state,item.key,rev,version,choice,text);});
      await select(key);
      offline.schedule(0);
    });
  }
  function status(item){
    if(edited)return saveError?'unsaved':'saving';
    if(item?.conflict)return 'conflict';
    if(item?.uncertain)return 'uncertain';
    if(item?.error)return item.error==='title'?'needsTitle':'rejected';
    if(['checking','sending'].includes(offline.status))return offline.status;
    if(item&&pending(item))return 'local';
    return offline.status==='ready'?'saved':offline.status;
  }
  async function render(){
    if(signal.aborted)return;
    if(!offline.unlocked){
      if(mode!=='gate')showGate();
      if(['expired','blocked','account','signIn','quota'].includes(offline.status))$('[data-of-alert]').textContent=label(offline.status);
      return;
    }
    if(vault!==offline.vault)mount();
    const token=++display;
    const state=await vault.read();
    if(token!==display||signal.aborted||!offline.unlocked)return;
    if(!document.hidden)root.classList.remove('of-hidden');
    const items=state.items.filter(available).sort((a,b)=>b.updated-a.updated);
    const active=items.find(n=>n.key===selected);
    if(selected&&!active){edited=false;saveError=null;renderedKey=null;root.classList.remove('of-detail');}
    const item=active||items[0];
    selected=offline.selected=item?.key;
    $('.of-count').textContent=[summary(state),offline.status==='disconnected'?label('disconnected'):''].filter(Boolean).join(' · ');
    const pendingCount=items.filter(pending).length;
    $('[data-local-warning]').textContent=[pendingCount?label('waiting',{n:pendingCount}):'',
      state.items.some(x=>x.revoked)?label('withheld'):'',
      !['checking','sending','ready','disconnected'].includes(offline.status)?label(offline.status):''].filter(Boolean).join(' · ');
    const nav=$('nav');
    nav.replaceChildren(...items.map(note=>{
      const row=document.createElement('button');
      row.type='button';row.className='of-row';
      row.setAttribute('aria-current',String(note===item));
      const title=document.createElement('strong'),meta=document.createElement('span');
      title.textContent=note.title||label('untitled');
      meta.textContent=note.conflict?label('conflict'):pending(note)?label('local'):date(note.updated*1000);
      row.append(title,meta);row.onclick=()=>switchEditor(()=>select(note.key));
      return row;
    }));
    $('[data-of-state]').textContent=label(status(item));
    if(!saveError)$('[data-of-alert]').textContent=$('[data-of-list-alert]').textContent='';
    $('.of-empty').hidden=!!item;
    $('.of-fields').hidden=!item;
    if(!item){renderedKey=null;$('.of-title').value=$('textarea').value='';$('.of-conflict').replaceChildren();return;}
    if(!edited && (renderedKey!==item.key||renderedRev!==item.rev)){
      $('.of-title').value=item.title;
      $('textarea').value=item.body;
      rev=renderedRev=item.rev;renderedKey=item.key;
    }
    compare(item);
    action('discard').hidden=Boolean(item.id||item.flight||item.unknownCreation);
    $('.of-meta span').textContent=label('until',{date:date(Math.min(item.validUntil,state.validUntil))});
    clearTimeout(tick);
    tick=setTimeout(update,Math.max(1,Math.min(state.validUntil,...items.map(i=>i.validUntil))-Date.now()+1));
  }
  function update(){
    render().catch(error=>{
      if(error.code==='expired'||error.code==='blocked')offline.lock();
      else warn(error);
    });
  }
  on(offline,'change',update);
  on(window,'online',()=>{
    // A blocked copy hides the form while disconnected. Let the owner verify
    // it as soon as the network returns, without resetting a typed phrase.
    if(mode==='gate' && $('form label')?.hidden)showGate();
  });
  for(const event of ['pointerdown','keydown','input'])on(root,event,()=>offline.touch());
  on(window,'beforeunload',event=>{if(edited){event.preventDefault();event.returnValue='';}});
  on(document,'visibilitychange',()=>{
    if(document.hidden)root.classList.add('of-hidden');
    else if(!offline.unlocked)root.classList.remove('of-hidden');
    else update();
  });
  update();
  return {flush,destroy(){clearTimeout(tick);controller.abort();offline.selected=null;root.replaceChildren();}};
}
