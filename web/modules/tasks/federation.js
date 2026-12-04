import {tHtml,tText} from '../../core/i18n.js';
import {$,esc,formBind} from '../../core/ui.js';
import {safeTaskUrl,taskIcon} from './format.js';

const route='/federation/reminders';

function status(item){
  if(item.status==='accepted')return tText('tasks:federationReminderAccepted');
  if(item.status==='declined')return tText('tasks:federationReminderDeclined');
  if(item.status==='cancelled')return tText('tasks:federationReminderCancelled');
  if(item.status==='unavailable'||item.delivery==='unavailable')return tText('tasks:federationReminderUnavailable');
  if(item.action==='cancel')return tText('tasks:federationReminderCancelling');
  if(item.delivery==='sent')return tText('tasks:federationReminderSent');
  return tText('tasks:federationReminderQueued');
}

function preview(item){
  const link=safeTaskUrl(item.url);
  return `${item.day?`<p class="hint"><time datetime="${esc(item.day)}">${esc(item.day)} ${esc(item.time||'')}</time></p>`:''}
    ${item.notes?`<p class="federated-reminder-notes">${esc(item.notes)}</p>`:''}
    ${link?`<p><a href="${esc(link)}" target="_blank" rel="noopener noreferrer">${esc(link)}</a></p>`:''}
    ${item.tags?.length?`<p class="hint">${esc(item.tags.map(tag=>'#'+tag).join(' '))}</p>`:''}`;
}

export function createFederatedReminders(ctx,trigger,{received,flush}){
  if(!trigger||!ctx.state.me.federation_enabled)return null;
  const account=ctx.state.me.id;
  const current=()=>ctx.state.me?.id===account&&trigger.isConnected;
  let data, disposed=false, manager, share, busy=false, loading=0;
  const close=dialog=>$('.modal-close',dialog)?.click();

  function draw(){
    const inboxCount=data?.incoming.length||0;
    const label=tText('tasks:federationReminderTitle');
    trigger.setAttribute('aria-label',inboxCount?label+' ('+inboxCount+')':label);
    $('.federated-reminder-badge',trigger).textContent=inboxCount||'';
    $('.federated-reminder-badge',trigger).hidden=!inboxCount;
    if(!manager?.isConnected||!data)return;
    const area=$('[data-federated-reminder-list]',manager);
    const button=(action,label)=>`<button class="${action==='accept'?'primary':'secondary'} compact" type="button" data-reminder-action="${action}">${label}</button>`;
    const incoming=data.incoming.map((item,index)=>`<article data-incoming="${index}">
      <strong>${esc(item.reminder.title)}</strong><small>${esc(item.name)}</small>${preview(item.reminder)}
      <div class="federated-reminder-actions">${button('accept',tHtml('social:accept'))}${button('decline',tHtml('social:decline'))}</div></article>`);
    const outgoing=data.outgoing.map((item,index)=>`<article data-outgoing="${index}">
      <strong>${esc(item.title)}</strong><small>${esc(item.name)} · ${esc(status(item))}</small>
      ${item.status==='pending'?`<div class="federated-reminder-actions">
        ${item.action==='offer'?button('update',tHtml('tasks:federationReminderUpdate'))+button('cancel',tHtml('tasks:federationReminderCancel')):''}
        ${item.delivery!=='sent'?button('retry',tHtml('tasks:federationReminderRetry')):''}</div>`:''}
    </article>`);
    area.innerHTML=`${incoming.length?`<h3>${tHtml('tasks:federationReminderIncoming')}</h3>${incoming.join('')}`:''}
      ${outgoing.length?`<h3>${tHtml('tasks:federationReminderOutgoing')}</h3>${outgoing.join('')}`:''}
      ${incoming.length||outgoing.length?'':`<p class="hint">${tHtml('tasks:federationReminderEmpty')}</p>`}`;
    area.onclick=async event=>{
      const selected=event.target.closest('[data-reminder-action]');
      if(!selected||busy||disposed||!current())return;
      const row=selected.closest('article');
      const inbound=Object.hasOwn(row.dataset,'incoming');
      const item=inbound?data.incoming[Number(row.dataset.incoming)]:data.outgoing[Number(row.dataset.outgoing)];
      const action=selected.dataset.reminderAction;
      const path=inbound?'/incoming/'+[item.peer_id,item.actor_id,item.id,action].map(encodeURIComponent).join('/')
        :'/outgoing/'+[item.id,action].map(encodeURIComponent).join('/');
      const error=$('[data-federated-reminder-error]',manager);
      error.textContent='';busy=true;selected.disabled=true;
      try{
        const result=await ctx.api(route+path,'POST',{revision:item.revision});
        if(inbound&&result.status==='accepted'&&current())await received();
      }catch(problem){error.textContent=problem.message;}
      finally{busy=false;selected.disabled=false;await refresh(true);}
    };
  }

  async function refresh(force=false){
    if(disposed||busy||!current())return;
    const request=++loading;
    try{
      const next=await ctx.api(route);
      if(disposed||request!==loading||!current()||busy)return;
      const unchanged=JSON.stringify(data)===JSON.stringify(next);
      data=next;
      if(force||!unchanged)draw();
    }catch(error){
      if(force&&manager?.isConnected)$('[data-federated-reminder-error]',manager).textContent=error.message;
    }
  }

  trigger.hidden=false;
  trigger.innerHTML=taskIcon('users')+'<span class="federated-reminder-badge" aria-hidden="true" hidden></span>';
  trigger.onclick=async()=>{
    if(manager?.isConnected||!(await flush())||!current()||manager?.isConnected)return;
    manager=ctx.modal(`<h2>${tHtml('tasks:federationReminderTitle')}</h2><section class="federated-reminder-list" data-federated-reminder-list></section>
      <p class="error" role="alert" data-federated-reminder-error></p>
      <button type="button" class="secondary compact" data-federated-reminder-refresh>${tHtml('tasks:refreshReminders')}</button>`);
    $('[data-federated-reminder-refresh]',manager).onclick=()=>refresh(true);
    draw();void refresh(true);
  };
  return {
    refresh,
    async share(task){
      if(!current()||share?.isConnected)return;
      const result=await ctx.api('/federation/contacts');
      if(disposed||!current()||share?.isConnected)return;
      const friends=result.contacts.filter(person=>person.status==='accepted');
      share=ctx.modal(`<h2>${tHtml('tasks:federationReminderShare')}</h2><p><strong>${esc(task.title)}</strong></p>
        ${preview(task)}
        ${friends.length?`<p class="hint">${tHtml('tasks:federationReminderShareHelp')}</p><form>
          <label>${tHtml('tasks:federationReminderRecipient')}<select name="friend" required>${friends.map((person,index)=>
            `<option value="${index}">${esc(person.nickname||person.display_name||person.login||person.actor_id)} · ${esc(person.origin)}</option>`).join('')}</select></label>
          <button type="submit" class="primary">${tHtml('tasks:federationReminderSend')}</button></form>`
          :`<p class="hint">${tHtml('tasks:federationReminderNoFriends')}</p>`}`);
      const identifiers=new Map();
      formBind($('form',share),async fields=>{
        const selected=fields.get('friend');
        const friend=friends[Number(selected)];
        if(!friend||disposed||!current())return;
        if(!identifiers.has(selected))identifiers.set(selected,crypto.randomUUID().replaceAll('-',''));
        const item=await ctx.api(route,'POST',{id:identifiers.get(selected),task_id:task.id,task_version:task.version,
          peer_id:friend.peer_id,actor_id:friend.actor_id});
        if(!current())return;
        close(share);ctx.toast(status(item));await refresh(true);
      });
    },
    destroy(){
      disposed=true;
      if(manager?.isConnected)close(manager);
      if(share?.isConnected)close(share);
    },
  };
}
