import {deactivateOfflineShell} from './offline-shell.js';
import {tHtml,tText} from './i18n.js';
import {preferenceStatus} from './preferences.js';
import {offline,messageKey} from './offline-session.js';
import {editor,phraseFields,readPhrase,summary} from './offline-editor.js';
import {backupVault,restoreVault,vaultStatus,deleteVault} from './offline-vault.js';
import {exportEdits,pending,recover} from './offline-sync.js';

const h=key=>tHtml('offline:'+key);
const label=(key,values)=>tText('offline:'+key,values);
const btn=(action,key,kind='secondary')=>`<button type="button" class="${kind}" data-offline="${action}">${h(key)}</button>`;

let closeDialog;
export function openOffline(){
  if(closeDialog)return;
  const dialog=document.createElement('dialog');
  dialog.className='of-dialog';
  dialog.setAttribute('aria-label',label('title'));
  document.body.append(dialog);
  const close=()=>{
    view.destroy();dialog.close();dialog.remove();closeDialog=null;
  };
  closeDialog=close;
  const view=editor(dialog,close);
  dialog.addEventListener('cancel',async event=>{event.preventDefault();if(await view.flush())close();});
  dialog.showModal();
}
export async function offerOffline(container){
  if(location.search||location.hash||!container || !/^\/(?:page\/[A-Za-z0-9_-]{1,128})?$/.test(location.pathname))return;
  if(!await vaultStatus().then(v=>v.exists).catch(()=>false)||!container.isConnected)return;
  const open=document.createElement('button');
  open.type='button';open.className='secondary';open.textContent=label('openOffline');
  open.onclick=openOffline;
  container.append(open);
}
function confirmErase(data){
  const count=data.items.filter(pending).length;
  if(!confirm(count?label('erasePending',{n:count}):label('erase')))return false;
  if(count && !confirm(label('eraseFinal')))return false;
  return true;
}
export async function prepareOfflineLogout(){
  if(!await vaultStatus().then(v=>v.exists).catch(()=>false))return true;
  if(!navigator.onLine){
    if(confirm(label('lockAsk'))){
      await offline.block();
      location.assign('/offline-notes');
    }
    return false;
  }
  if(!offline.unlocked){
    // A previous user's locked workspace must not prevent signing out this account.
    await offline.block();
    return true;
  }
  await offline.sync();
  const vault=offline.vault;
  if(!vault)return true;
  const data=await vault.read();
  const count=data.items.filter(pending).length;
  if(count){
    if(!confirm(label('logoutPending',{n:count})))return false;
    if(!confirmErase(data))return false;
  }
  await vault.prepareDeletion(data);
  return vault;
}
export async function finishOfflineLogout(vault){
  closeDialog?.();
  if(vault===true){await offline.block();return;}
  try{await deleteVault(vault);await deactivateOfflineShell();}
  catch{await offline.block();throw {code:'storage'};}
}

export function mountOfflineSettings(panel,account){
  let mode,stamp=0,stopped=false;
  const $=s=>panel.querySelector(s);
  function status(message){const hint=$('[data-of-alert]');if(hint)hint.textContent=message;}
  function busy(work){
    return async event=>{
      event.preventDefault();
      const el=event.currentTarget;
      const button=el.tagName==='FORM'?el.querySelector('[type=submit]'):el;
      if(button.disabled)return;
      button.disabled=true;status('');
      try{await work(el);}
      catch(error){status(label(messageKey(error)));}
      finally{button.disabled=false;}
    };
  }
  const bind=(action,work)=>{$('[data-offline="'+action+'"]').onclick=busy(work);};
  function showForm(kind){
    const create=kind==='enable'||kind==='export';
    const submit=kind==='enable'?'enableSubmit':kind==='export'?'download':kind==='import'?'restore':'unlock';
    const box=$('[data-offline-form]');
    box.innerHTML=`<form class="of-form">
      <p class="muted">${h(kind+'Hint')}</p>
      ${kind==='import'?`<label>${h('file')}<input type="file" name="file" required accept=".drg"></label>`:''}
      ${phraseFields(create)}
      <div class="of-actions"><button type="submit" class="primary">${h(submit)}</button>${btn('cancel','cancel','text-link')}</div>
    </form>`;
    panel.querySelector('[data-offline-actions]').hidden=true;
    bind('cancel',()=>{box.replaceChildren();panel.querySelector('[data-offline-actions]').hidden=false;});
    const form=$('form');
    form.elements.phrase.focus();
    form.onsubmit=busy(async form=>{
      const phrase=readPhrase(form);
      form.elements.phrase.value='';
      if(form.elements.repeat)form.elements.repeat.value='';
      if(kind==='enable'){
        void navigator.storage?.persist?.().catch(()=>{});
        status(label('preparing'));
        await offline.enable(phrase,account);
      }else if(kind==='unlock')await offline.unlock(phrase);
      else if(kind==='export'){
        const data=await exportEdits(offline.vault);
        if(!data.edits.length)throw {code:'noEdits'};
        const url=URL.createObjectURL(await backupVault(phrase,data));
        const link=document.createElement('a');
        link.href=url;link.download='space-notes.drg';link.click();
        setTimeout(()=>URL.revokeObjectURL(url),30000);
      }else{
        const data=await restoreVault(phrase,form.elements.file.files[0]);
        await recover(offline.vault,data);
        openOffline();
      }
      mode=null;await draw();
    });
  }
  async function draw(){
    if(!panel.isConnected||stopped){
      stopped=true;offline.removeEventListener('change',update);return;
    }
    const token=++stamp;
    const {exists}=await vaultStatus();
    const next=offline.unlocked?'open':exists?'locked':'off';
    const state=next==='open'?await offline.vault.read():null;
    if(token!==stamp||!panel.isConnected)return;
    preferenceStatus(panel,label(next==='off'?'off':next==='locked'?'locked':'on'));
    if(next!==mode){
      mode=next;
      panel.innerHTML=`<p class="muted">${h('scope')}</p>
        <p data-offline-progress aria-live="polite"></p>
        <div class="of-actions" data-offline-actions>${next==='off'?btn('enable','enable'):next==='locked'?btn('unlock','unlock'):
          btn('open','open')+btn('lock','lock','text-link')+btn('export','export','text-link')+
          btn('import','restore','text-link')+btn('disable','disable','text-link danger')}</div>
        <div data-offline-form></div><div role="alert" data-of-alert></div>`;
      if(next==='off')bind('enable',()=>showForm('enable'));
      else if(next==='locked')bind('unlock',()=>showForm('unlock'));
      else{
        bind('open',openOffline);
        bind('lock',()=>offline.lock());
        bind('disable',async()=>{
          const vault=offline.vault;
          const data=await vault.read();
          if(confirmErase(data))await offline.clear(vault,data);
        });
        bind('export',()=>showForm('export'));
        bind('import',()=>showForm('import'));
      }
    }
    if(state){
      const count=state.items.filter(pending).length;
      $('[data-offline-progress]').textContent=[summary(state),count?label('waiting',{n:count}):'',label(offline.status)].filter(Boolean).join(' · ');
    }
  }
  function update(){draw().catch(error=>{
    if(!panel.children.length)panel.innerHTML='<p role="alert" data-of-alert></p>';
    status(label(messageKey(error)));
  });}
  offline.addEventListener('change',update);
  update();
}
