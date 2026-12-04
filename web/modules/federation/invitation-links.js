import {tHtml,tText} from '../../core/i18n.js';
import {$,esc,formBind} from '../../core/ui.js';
import {addContact,contactFingerprint,ensureDevice,friendLinkId,operate,rememberContact,validateContact} from './client.js';

const route='/federation/invitation-links';
export function friendLink(){
  const fragment=new URLSearchParams(location.hash.slice(1));
  const token=fragment.get('friend-link'),issuer=fragment.get('issuer');
  return /^[A-Za-z0-9_-]{43}$/.test(token||'')&&issuer?{token,issuer}:null;
}

export function linkManager(ctx,protectedAction,changed){
  const dialog=ctx.modal(`<h2>${tHtml('federation:friendLinks')}</h2>
    <p class="hint">${tHtml('federation:linkLifetime')}</p>
    <form data-link-create>
      <label>${tHtml('federation:recipientServerSite')}<input name="recipient" type="url" required placeholder="https://"></label>
      <button class="primary" type="submit">${tHtml('federation:createFriendLink')}</button>
      <p class="error" role="alert"></p>
    </form>
    <div data-link-created></div>
    <button class="text-link" type="button" data-link-refresh>${tHtml('federation:refreshFriendLinks')}</button>
    <div data-link-list></div><p data-link-error class="error" role="alert"></p>`);
  const error=$('[data-link-error]',dialog);
  const refresh=async()=>{
    try{
      const {links}=await ctx.api(route);
      if(!dialog.isConnected)return;
      const list=$('[data-link-list]',dialog);
      list.replaceChildren();
      for (const link of links.filter(value=>!['cancelled','completed'].includes(value.status))){
        const row=document.createElement('section');
        const status={pending:tHtml('federation:linkPending'),claimed:tHtml('federation:linkNeedsConfirmation'),approved:tHtml('federation:linkApproved')}[link.status];
        row.innerHTML=`<hr><strong>${esc(link.recipient)}</strong><p class="hint">${status}</p>
          ${link.friend?`<p>${esc(link.friend.display_name||link.friend.login)} · ${esc(link.server)}</p>`:''}
          ${link.status==='claimed'?`<form data-approve><label>${tHtml('federation:enterFriendCode')}<input name="code" inputmode="numeric" pattern="[0-9]{8}" required maxlength="8" autocomplete="off"></label><button class="primary" type="submit">${tHtml('federation:confirm')}</button><p class="error" role="alert"></p></form>`:''}
          ${link.status!=='approved'?`<button class="text-link" data-cancel>${tHtml('federation:cancelFriendLink')}</button>`:''}`;
        list.append(row);
        const form=$('[data-approve]',row);
        if(form)formBind(form,async fields=>{
          const {package:card}=await protectedAction(ctx,()=>ctx.api(route+'/'+link.id+'/approve','POST',{code:fields.get('code').trim()}));
          await rememberContact(ctx,card);
          await refresh();
          await changed();
        });
        $('[data-cancel]',row)?.addEventListener('click',async event=>{
          event.currentTarget.disabled=true;
          try{await ctx.api(route+'/'+link.id+'/cancel','POST',{});$('[data-link-created]',dialog).replaceChildren();await refresh();}
          catch(problem){error.textContent=problem.message;}
        });
      }
    }catch(problem){error.textContent=problem.message;}
  };
  formBind($('[data-link-create]',dialog),async fields=>{
    const device=await ensureDevice(ctx);
    const {url}=await ctx.api(route,'POST',{recipient:fields.get('recipient').trim(),device_id:device.card.device_id});
    const result=$('[data-link-created]',dialog);
    result.innerHTML=`<input type="text" readonly aria-label="${tHtml('federation:friendLinkUrl')}" value="${esc(url)}"><button type="button" class="secondary">${tHtml('federation:copyFriendLink')}</button>`;
    $('button',result).onclick=async()=>{try{await navigator.clipboard.writeText(url);ctx.toast(tText('federation:friendLinkCopied'));}catch{$('input',result).select();}};
    await refresh();
  });
  $('[data-link-refresh]',dialog).onclick=refresh;
  void refresh();
}

export function joinFriendLink(ctx,invitation,protectedAction,changed){
  const dialog=ctx.modal(`<h2>${tHtml('federation:friendLinkJoin')}</h2><p>${esc(invitation.issuer)}</p>
    <div data-link-preview></div><button class="primary" data-link-next>${tHtml('federation:acceptInvitation')}</button>
    <p class="error" role="alert"></p>`);
  const preview=$('[data-link-preview]',dialog),next=$('[data-link-next]',dialog),error=$('.error',dialog);
  let action='claim',issuerFingerprint,expectedCode,timer,expires=0,finished=false;
  dialog.addEventListener('close',()=>{finished=true;clearTimeout(timer);},{once:true});
  async function check(){
    if(finished||next.disabled)return;
    clearTimeout(timer);
    next.disabled=true;error.textContent='';
    let applyApproval=false;
    try{
      const device=await ensureDevice(ctx);
      const result=await ctx.api(route+'/resolve','POST',{...invitation,action,device_id:device.card.device_id});
      if(finished)return;
      const card=await validateContact(result.issuer),fingerprint=await contactFingerprint(card);
      if(issuerFingerprint&&fingerprint!==issuerFingerprint)throw new Error(tText('federation:theServerKeyOrCertificateHasChangedVerify'));
      if(expectedCode&&result.code!==expectedCode)throw new Error(tText('federation:linkConfirmationMismatch'));
      issuerFingerprint=fingerprint;expectedCode=result.code;expires=result.expires;
      action='receipt';next.textContent=tText('federation:checkFriendApproval');
      if(!result.approved){
        preview.innerHTML=`<p><strong>${esc(card.profile?.display_name||card.profile?.login||card.actor.actor_id)}</strong> · ${esc(card.server.origin)}</p>
          <p class="hint">${tHtml('federation:shareFriendCode')}</p><code class="federation-fingerprint">${esc(result.code)}</code>`;
      }else{
        applyApproval=true;
        const link_id=await friendLinkId(invitation.token);
        await protectedAction(ctx,()=>addContact(ctx,card));
        await operate(ctx,card.server.server_id,card.actor.actor_id,'accept_link',{link_id},{eventId:link_id.slice(0,32)});
        history.replaceState(history.state,'',location.pathname+location.search);
        $('.modal-close',dialog).click();
        await changed();
        ctx.toast(tText('federation:inFriends'));
      }
    }catch(problem){
      if(!finished)error.textContent=problem.message;
      if([400,401,403,410,422].includes(problem.status))expires=0;
    }finally{
      next.disabled=false;
      if(!finished&&!applyApproval&&expires*1000>Date.now())timer=setTimeout(check,15000);
    }
  }
  next.onclick=check;
}
