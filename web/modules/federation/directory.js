import {tHtml,tText} from '../../core/i18n.js';
import {$,esc,formBind} from '../../core/ui.js';
import {ensureDevice,rememberContact} from './client.js';

const route='/federation/directory';

export async function searchFriendAddress(ctx,address){
  const login=address.trim().replace(/^@/,'');
  if(!login.includes('@'))return login;
  const result=await ctx.api(route+'/lookup','POST',{address:login});
  if(result.local)return result.login;
  const person=result.person;
  const dialog=ctx.modal(`<h2>${tHtml('federation:directoryFound')}</h2>
    <p><strong>${esc(person.name)}</strong><br><span class="muted">${esc(person.address)}</span></p>
    <form><button type="submit" class="primary">${tHtml('social:inviteFriend')}</button></form>`);
  formBind($('form',dialog),async()=>{
    const device=await ensureDevice(ctx);
    const answer=await ctx.api(route+'/request','POST',{peer_id:result.peer_id,actor_id:person.actor_id,device_id:device.card.device_id});
    $('.modal-close',dialog).click();
    ctx.toast(tText(answer.status==='accepted'?'federation:inFriends':'social:invitationSent'));
  });
  return null;
}

export async function mountFederationDirectory(host,ctx,changed){
  const panel=document.createElement('section');
  panel.className='preference-rows federation-directory';
  host.append(panel);
  const draw=async()=>{
    const [settings,requests]=await Promise.all([ctx.api(route+'/settings'),ctx.api(route+'/requests')]);
    if(!panel.isConnected)return;
    const site=settings.site?new URL(settings.site).host:'';
    const own='@'+ctx.state.me.login+'@'+site;
    panel.innerHTML=`
      <label class="checkbox-row"><input data-directory-opt-in type="checkbox" ${settings.enabled?'checked':''}>
        ${tHtml('federation:directoryOptIn')}</label>
      <p class="hint">${tHtml('federation:directoryOptInHelp')}</p>
      ${settings.enabled&&site?`<p><code>${esc(own)}</code> <button class="text-link" type="button" data-directory-copy>${tHtml('federation:directoryCopyAddress')}</button></p>`:''}
      ${requests.items.length?`<h3>${tHtml('federation:directoryRequests')}</h3>`:''}
      <div data-directory-requests></div><p class="error" role="alert"></p>`;
    const error=$('.error',panel);
    $('[data-directory-opt-in]',panel).onchange=async event=>{
      const control=event.currentTarget;
      const enabled=control.checked;
      control.disabled=true;
      try{await ctx.api(route+'/settings','PUT',{enabled});await draw();}
      catch(problem){control.checked=!enabled;error.textContent=problem.message;}
      finally{control.disabled=false;}
    };
    $('[data-directory-copy]',panel)?.addEventListener('click',async()=>{
      try{await navigator.clipboard.writeText(own);ctx.toast(tText('federation:directoryAddressCopied'));}
      catch(problem){error.textContent=problem.message;}
    });
    for(const entry of requests.items){
      const row=document.createElement('article');
      const login=entry.profile.login||'',name=entry.profile.display_name||login;
      row.className='panel federation-person';
      row.innerHTML=`<div><strong>${esc(name)}</strong><small>${esc('@'+login+'@'+new URL(entry.site).host)}</small></div>
        <div class="federation-person-actions"><button type="button" class="primary compact" data-directory-accept>${tHtml('federation:acceptInvitation')}</button>
        ${entry.status==='pending'?`<button type="button" class="secondary compact" data-directory-decline>${tHtml('social:decline')}</button>`:''}</div>`;
      $('[data-directory-requests]',panel).append(row);
      const decide=async action=>{
        const account=ctx.state.me.id;
        const buttons=[...row.querySelectorAll('button')];buttons.forEach(button=>{button.disabled=true;});
        try{
          const payload=action==='accept'?{device_id:(await ensureDevice(ctx)).card.device_id}:{};
          const result=await ctx.api(route+'/requests/'+entry.from+'/'+entry.id+'/'+action,'POST',payload);
          if(ctx.state.me?.id!==account)return;
          if(result.card)await rememberContact(ctx,result.card);
          await changed();
        }catch(problem){error.textContent=problem.message;}
        finally{buttons.forEach(button=>{button.disabled=false;});}
      };
      $('[data-directory-accept]',row).onclick=()=>decide('accept');
      $('[data-directory-decline]',row)?.addEventListener('click',()=>decide('decline'));
    }
  };
  try{await draw();}
  catch(error){panel.remove();}
}
