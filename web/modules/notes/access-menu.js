import {tText,tHtml} from "../../core/i18n.js";
import {$,esc} from '../../core/ui.js';
import {personAvatar,personName,personLabel} from '../../core/people.js';
import './access-menu.css';
import {audienceMarkup,bindAudience,accessExplanation} from './audience.js';
import {remoteRecipients,setRemoteRole} from '../federation/sharing.js';
import {externalLabel} from '../federation/labels.js';
import {federationAvatar} from '../federation/avatars.js';
let closeActive;
const roles=[['editor',tText("notes:editing"),tText("notes:editContentAndComments")],['commenter',tText("notes:commenting"),tText("notes:readAndComment")],['viewer',tText("notes:view"),tText("notes:readOnlyPage")]];
export function permissionsDialog(page,ctx,onChanged){
  closeActive?.();
  const anchor=document.querySelector('#page-participants')||document.querySelector('#share-page')||document.querySelector('#page-actions');
  const overlay=document.createElement('div');overlay.className='note-access-overlay';
  overlay.innerHTML=`<section class="note-access-popover" role="dialog" aria-modal="true" aria-label="${tHtml("notes:accessToPage")}"><header class="note-access-tabs"><button class="active" data-access-people type="button" aria-current="page">${tHtml("notes:access")}</button><button type="button" data-access-publish hidden>${tHtml("notes:linksTab")}</button><button type="button" class="modal-close" aria-label="${tHtml("notes:close")}">×</button></header><div class="note-access-body" aria-live="polite"><p class="hint">${tHtml("notes:loadingParticipants")}</p></div><div class="note-access-links" hidden></div><footer class="note-access-footer"><span>${tHtml("notes:byInvitation")}</span><button type="button" class="secondary compact" data-copy-page-link>${tHtml("notes:copyLink")}</button></footer><p class="note-access-error error" role="alert"></p></section>`;
  const panel=$('.note-access-popover',overlay),body=$('.note-access-body',overlay),error=$('.note-access-error',overlay);
  let disposed=false,roleMenu,opener=document.activeElement,data,busy=false;
  const place=()=>{
    const rect=anchor?.getBoundingClientRect(),width=Math.min(456,innerWidth-24);
    panel.style.width=width+'px';panel.style.left=Math.max(12,Math.min((rect?.right||innerWidth-12)-width,innerWidth-width-12))+'px';
    panel.style.top=Math.max(12,Math.min((rect?.bottom||64)+8,innerHeight-panel.offsetHeight-12))+'px';
    closeRoles();
  };
  function closeRoles(){roleMenu?.remove();roleMenu=null;panel.querySelectorAll('[aria-expanded=true]').forEach(b=>b.setAttribute('aria-expanded','false'));}
  const observer=new ResizeObserver(()=>{if(!disposed)place();});
  observer.observe(panel);
  function close(){if(disposed)return;disposed=true;observer.disconnect();closeRoles();overlay.remove();window.removeEventListener('resize',place);window.removeEventListener('scroll',place,true);document.removeEventListener('keydown',keys,true);window.removeEventListener('popstate',close);if(closeActive===close)closeActive=null;if(opener?.isConnected)opener.focus();}
  function keys(e){
    if(e.key==='Escape'){e.preventDefault();e.stopPropagation();if(roleMenu){const button=panel.querySelector('[aria-expanded=true]');closeRoles();button?.focus();}else close();}
    if(e.key==='Tab'){
      const controls=[...(roleMenu||panel).querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled),summary')].filter(el=>el.getClientRects().length);
      const first=controls[0],last=controls.at(-1);
      if(!controls.includes(document.activeElement)){e.preventDefault();(e.shiftKey?last:first)?.focus();return;}
      if(e.shiftKey&&document.activeElement===first){e.preventDefault();last?.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first?.focus();}
    }
  }
  overlay.onpointerdown=e=>{if(e.target===overlay)close();else if(roleMenu&&!roleMenu.contains(e.target)&&!e.target.closest('[data-access-role]'))closeRoles();};
  $('.modal-close',overlay).onclick=close;
  const links=$('.note-access-links',overlay),peopleTab=$('[data-access-people]',overlay),linksTab=$('[data-access-publish]',overlay);
  function showTab(publish){
    closeRoles();
    body.hidden=publish;
    $('.note-access-footer',panel).hidden=publish;
    links.hidden=!publish;
    for(const button of [peopleTab,linksTab]){
      const selected=button===(publish?linksTab:peopleTab);
      button.classList.toggle('active',selected);
      if(selected)button.setAttribute('aria-current','page');else button.removeAttribute('aria-current');
    }
    if(publish&&!links.childElementCount)ctx.sharePanel(page.id,{database:page.kind==='database',host:links});
    panel.scrollTop=0;place();
  }
  linksTab.onclick=()=>showTab(true);
  peopleTab.onclick=()=>showTab(false);

  $('[data-copy-page-link]',overlay).onclick=async()=>{try{await navigator.clipboard.writeText(new URL('/page/'+page.id,location.origin).href);ctx.toast(tText("notes:linkCopiedItIsOnlyAccessibleToPage"));}catch{error.textContent=tText("notes:failedToCopyLink");}};
  const local=(path,method,payload)=>ctx.api('/notes/'+page.id+path,method,payload);
  async function change(work){
    if(busy||disposed)return;
    busy=true;error.textContent='';closeRoles();
    body.inert=true;linksTab.disabled=true;
    try{await work();}
    catch(e){error.textContent=e.message;}
    try{await onChanged?.();}catch(e){error.textContent=e.message;}
    if(!disposed)await load();
    busy=false;body.inert=false;linksTab.disabled=false;
  }
  const action=(path,method,payload)=>change(()=>local(path,method,payload));
  function setRole(user,role){
    if(user.remote)return change(()=>setRemoteRole(ctx,page.id,user,role));
    if(role==='none')return action('/members/'+encodeURIComponent(user.id),'DELETE');
    return action('/permissions','PUT',{user_id:user.id,role});
  }
  function openRoles(user,button){
    const already=button.getAttribute('aria-expanded')==='true';closeRoles();if(already)return;
    roleMenu=document.createElement('div');roleMenu.className='note-access-role-menu';roleMenu.setAttribute('role','menu');roleMenu.setAttribute('aria-label',tText("notes:permissions", {value0:(user.remote?user.name:personName(user))}));
    roleMenu.innerHTML=`<p>${tHtml("notes:accessLevel")}</p>${roles.filter(([key])=>!user.remote||key!=='commenter').map(([key,label,description])=>`<button type="button" role="menuitemradio" aria-checked="${user.role===key}" data-set-role="${key}"><span><strong>${label}</strong><small>${description}</small></span><span aria-hidden="true">${user.role===key?'✓':''}</span></button>`).join('')}<hr><button type="button" role="menuitem" class="note-access-remove" data-remove-access><svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7"/></svg><span>${tHtml("notes:removeAccess")}</span></button>`;
    overlay.append(roleMenu);button.setAttribute('aria-expanded','true');
    const rect=button.getBoundingClientRect(),width=Math.min(276,innerWidth-24);
    roleMenu.style.width=width+'px';roleMenu.style.left=Math.max(12,Math.min(rect.right-width,innerWidth-width-12))+'px';roleMenu.style.top=Math.max(12,Math.min(rect.bottom+5,innerHeight-roleMenu.offsetHeight-12))+'px';
    roleMenu.querySelectorAll('[data-set-role]').forEach(b=>b.onclick=()=>{if(b.dataset.setRole===user.role){closeRoles();button.focus();return;}setRole(user,b.dataset.setRole);});
    $('[data-remove-access]',roleMenu).onclick=()=>setRole(user,'none');
    roleMenu.onkeydown=e=>{if(!['ArrowDown','ArrowUp','Home','End'].includes(e.key))return;e.preventDefault();const items=[...roleMenu.querySelectorAll('button')],index=items.indexOf(document.activeElement);items[e.key==='Home'?0:e.key==='End'?items.length-1:(index+(e.key==='ArrowDown'?1:items.length-1))%items.length].focus();};
    roleMenu.querySelector('[aria-checked=true]')?.focus();
  }
  const avatar=u=>u.remote?federationAvatar(u,u.name):personAvatar(u);
  const label=u=>u.remote?esc(u.name):personLabel(u);
  const secondary=u=>[u.login?'@'+u.login:'',u.remote?externalLabel(u):''].filter(Boolean).map(esc).join(' · ');
  function memberRow(user){
    const owner=user.owner?` · <span class="page-owner-label">${data.work_space?tHtml("notes:author"):tHtml("notes:owner")}</span>`:'';
    const source=user.remote?(user.inherited?tText('notes:inheritedAccess'):tText('notes:directInvite')):accessExplanation(user);
    const role=roles.find(r=>r[0]===user.role)?.[1]||tText("notes:view");
    const control=user.manager?`<span class="note-access-manager">${tHtml("notes:fullAccess")}</span>`:
      `<button type="button" class="note-access-role" data-access-role="${esc(user.key||user.id)}" aria-haspopup="menu" aria-expanded="false" ${data.manage&&!user.protected?'':'disabled'}>${esc(role)}<span aria-hidden="true">⌄</span></button>`;
    return `<div class="note-access-member" ${user.remote?'data-external':''}>${avatar(user)}
      <div class="note-access-person"><strong>${label(user)}${!user.remote&&user.id===ctx.state.me.id?` <span>${tHtml("notes:you")}</span>`:''}</strong>
      <small>${secondary(user)}${owner}</small>${source?`<small class="note-access-source">${esc(source)}</small>`:''}</div>${control}</div>`;
  }
  function invitation(options,title){
    const choices=options.map((u,i)=>`<label ${u.remote?'data-external':''}>
      <input type="checkbox" name="friend" data-index="${i}" value="${esc(u.remote?u.key:u.login)}">${avatar(u)}
      <span><strong>${label(u)}</strong><small>${secondary(u)}</small></span></label>`).join('');
    return `<form class="note-access-invite">
      <details class="note-access-friends"><summary>${esc(title)}</summary>
        <div class="note-access-friend-list">${choices||`<p class="hint">${tHtml("notes:noParticipantsAvailableYet")}</p>`}</div>
      </details>
      <p class="note-access-note">${tHtml("notes:shareBranchHint")}</p>
      <select name="role" aria-label="${tHtml("notes:permissionsForNewParticipants")}">${roles.map(([key,label])=>`<option value="${key}" ${key==='viewer'?'selected':''}>${esc(label)}</option>`).join('')}</select>
      <button type="submit" class="primary" disabled>${tHtml("notes:add")}</button>
    </form>`;
  }
  function bindInvitation(form,options,title){
    const role=form.elements.role,submit=$('[type=submit]',form);
    const chosen=()=>[...form.querySelectorAll('[name=friend]:checked')].map(input=>options[Number(input.dataset.index)]);
    form.onchange=()=>{
      const selected=chosen(),outside=selected.some(option=>option.remote);
      if(outside&&role.value==='commenter')role.value='viewer';
      role.querySelector('[value=commenter]').disabled=outside;
      role.querySelector('[value=commenter]').hidden=outside;
      submit.disabled=!selected.length||selected.length>20;
      $('summary',form).textContent=selected.length?tText('notes:recipientCount',{count:selected.length}):title;
      error.textContent=selected.length>20?tText('notes:tooManyRecipients'):'';
    };
    form.onsubmit=e=>{
      e.preventDefault();
      const selected=chosen(),value=role.value;
      if(!selected.length||selected.length>20)return;
      const logins=selected.filter(u=>!u.remote).map(u=>u.login);
      change(async()=>{
        if(logins.length)await local('/members','POST',{logins,role:value});
        const failed=[];
        for(const user of selected.filter(u=>u.remote)){
          try{await setRemoteRole(ctx,page.id,user,value);}
          catch(e){failed.push([user.name,externalLabel(user),e.message].join(' · '));}
        }
        if(failed.length)throw new Error(failed.join('\n'));
      });
    };
  }
  async function load(){
    if(disposed)return;
    try{
      data=await local('/permissions','GET');
      if(disposed)return;
      linksTab.hidden=!(data.publish??data.manage);
      if(linksTab.hidden&&!links.hidden)showTab(false);
      const invite=data.manage&&!page.notion_sync?.read_only;
      const [friends,remote,audience]=await Promise.all([
        invite?local('/member-options','GET'):[],
        invite&&!page.locked?remoteRecipients(ctx,page.id).catch(()=>null):[],
        data.manage&&data.audience_supported&&(data.advanced||data.has_audience)?local('/audience','GET'):null,
      ]);
      if(disposed)return;
      const options=[...friends,...(remote||[]).filter(u=>!u.role)];
      const members=[...data.members,...(remote||[]).filter(u=>u.role)];
      const title=audience?tText("notes:selectParticipants"):tText("notes:selectFriends");
      body.innerHTML=`${invite?invitation(options,title):''}
        ${remote===null?`<p class="hint">${tHtml('notes:remoteAccessUnavailable')} <button type="button" class="text-link" data-retry-grants>${tHtml('notes:retryAccess')}</button></p>`:''}
        ${data.work_space?`<p class="hint">${tHtml("notes:projectOrOrganizationRolesAreAssignedInPeople")}</p>`:''}
        ${audienceMarkup(audience)}<div class="note-access-members">${members.map(memberRow).join('')}</div>
        ${data.manage?`<p class="note-access-note">${tHtml("notes:independentAccess")}</p>`:''}`;
      const retry=$('[data-retry-grants]',body);
      if(retry)retry.onclick=()=>change(async()=>{});
      body.querySelectorAll('[data-access-role]').forEach(b=>b.onclick=()=>openRoles(members.find(u=>(u.key||u.id)===b.dataset.accessRole),b));
      bindAudience(body,audience,value=>action('/audience','PUT',value),value=>local('/audience/preview','POST',value));
      if(invite)bindInvitation($('form.note-access-invite',body),options,title);
      place();
    }catch(e){
      if(disposed)return;
      body.replaceChildren();error.textContent=e.message;
      const retry=document.createElement('button');retry.type='button';retry.className='secondary compact';
      retry.textContent=tText('notes:retryAccess');retry.onclick=()=>load();body.append(retry);place();
    }
  }
  closeActive=close;window.addEventListener('popstate',close);document.body.append(overlay);place();window.addEventListener('resize',place);window.addEventListener('scroll',place,true);document.addEventListener('keydown',keys,true);
  load().then(()=>{if(!disposed)(body.querySelector('summary')||body.querySelector('select')||$('.modal-close',overlay)).focus();});
  return close;
}
