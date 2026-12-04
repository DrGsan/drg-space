import {tHtml,tText} from '../../core/i18n.js';
import {$,esc} from '../../core/ui.js';
import {messageTime} from '../chat/format.js';
import {attachmentSize} from '../chat/message-layout.js';
import {operate} from './client.js';
import {refreshAvatars} from '../../core/avatar-cache.js';
import {bindChatControls,chatHeader} from './chat-controls.js';

const route='/federation/chats';
const fileLimit=50*1024*1024;
function attachmentBody(message,file){
  const header=new TextEncoder().encode(JSON.stringify({...message,name:file.name.trim(),size:file.size}));
  const length=new DataView(new ArrayBuffer(4));
  length.setUint32(0,header.length);
  return new Blob([length.buffer,header,file],{type:'application/octet-stream'});
}
export const federationChatId=(peer,actor)=>`federation:${peer}:${actor}`;

export function federationChatRooms(items=[]){
  return items.map(room=>({...room,id:federationChatId(room.peer_id,room.actor_id),kind:'federation',members:[]}));
}

export function mountFederationChat(host,ctx,room,{close,changed,visible}){
  const endpoint=`${route}/${room.peer_id}/${room.actor_id}`;
  host.innerHTML=`${chatHeader(room)}
  <div class="chat-messages" role="log" aria-label="${tHtml('chat:messageHistory')}" data-federation-history></div>
  <form class="chat-compose"><div class="chat-compose-content">
    <div class="chat-composer-shell">
    <button type="button" class="secondary compact" data-federation-attach>${tHtml('chat:attach')}</button>
    <input type="file" data-federation-file hidden>
    <textarea rows="1" maxlength="4000" aria-label="${tHtml('chat:message')}" placeholder="${tHtml('chat:message')}"></textarea>
    <button type="submit" class="primary" aria-label="${tHtml('federation:sendFederatedMessage')}">↑</button></div>
    <div class="federation-file-draft" data-federation-file-draft hidden><span></span><button type="button" class="text-link">×</button></div>
    <p class="error" role="status" data-federation-send-status></p>
  </div></form>`;
  const list=$('[data-federation-history]',host), form=$('.chat-compose',host), input=$('textarea',form);
  const error=$('[data-federation-send-status]',form), send=$('button[type=submit]',form);
  const pick=$('[data-federation-file]',form), attach=$('[data-federation-attach]',form), draft=$('[data-federation-file-draft]',form);
  const remove=$('button',draft), draftTitle=$('span',draft);
  const messages=new Map();
  const profileName=room.profile_name||room.name;
  let destroyed=false, loading=false, flushing=false, submitting=false, more=false, seen=0, composed;
  let revision=0, reload=false, query='', searchItems=[], searchBefore=null, searchRevision=0;
  const controls=bindChatControls(host,ctx,room,{update,clear,search,stopSearch});
  let file=null;

  function selectedFile(next){
    file=next;composed=null;
    draft.hidden=!file;
    if(file){
      draftTitle.textContent=file.name+' · '+attachmentSize(file.size);
      remove.setAttribute('aria-label',tText('chat:removeAttachment',{value0:file.name}));
    }
    if(!file)pick.value='';
  }
  attach.onclick=()=>pick.click();
  remove.onclick=()=>selectedFile(null);
  pick.onchange=()=>{
    const next=pick.files[0];
    if(!next)return;
    if(!next.size||next.size>fileLimit){
      pick.value='';error.textContent=tText('federation:federatedAttachmentSize');return;
    }
    error.textContent='';selectedFile(next);
  };

  function applyPreferences(value){
    if(!value)return;
    if(value.history_version!==undefined&&value.history_version!==(room.history_version||0)){
      messages.clear();more=false;seen=0;
      searchRevision++;searchItems=[];searchBefore=null;query='';
    }
    Object.assign(room,value);
    room.name=room.nickname||profileName;
    controls.draw();
  }

  async function update(data){
    const updated=await ctx.api(endpoint+'/preferences','PUT',data);
    if(destroyed)return;
    revision++;applyPreferences(updated);draw(false);
    await changed();
    if(Object.hasOwn(data,'retention'))await refresh();
  }

  async function clear(){
    const updated=await ctx.api(endpoint+'/history','DELETE');
    if(destroyed)return;
    revision++;applyPreferences(updated);draw(true);
    await changed();
  }

  async function search(next,older=false){
    if(!next){stopSearch();return;}
    const current=++searchRevision;
    const params=new URLSearchParams({q:next});
    if(older&&searchBefore)params.set('before',searchBefore);
    const found=await ctx.api(endpoint+'/search?'+params);
    if(destroyed||current!==searchRevision)return;
    query=next;searchItems=older?[...found.items,...searchItems]:found.items;searchBefore=found.next_before;
    draw(!older);
  }

  function stopSearch(){
    searchRevision++;query='';searchItems=[];searchBefore=null;draw(true);
  }

  function draw(scrollEnd){
    const distance=list.scrollHeight-list.scrollTop;
    const items=query?searchItems:[...messages.values()].sort((a,b)=>a.id-b.id);
    list.innerHTML=((query?searchBefore:more)?`<button type="button" class="text-link" data-federation-older>${tHtml('federation:olderFederatedMessages')}</button>`:'')+
      (items.length?items.map(item=>`<article class="chat-message ${item.incoming?'':'mine'}">
      ${item.body?'<p class="chat-message-text">'+esc(item.body)+'</p>':''}
      ${item.attachment?`<a class="chat-attachment federation-chat-file" download
        href="/api${endpoint}/attachments/${encodeURIComponent(item.client_id)}/${item.incoming?'in':'out'}">
        <strong>${esc(item.attachment.name)}</strong><small>${esc(attachmentSize(item.attachment.size))}</small></a>`:''}
      <footer class="chat-message-footer">
      <time>${esc(messageTime(item.created))}</time>
      ${!item.incoming&&!item.delivered?`<button type="button" class="text-link" data-retry="${item.id}">${tHtml('federation:retryFederatedMessage')}</button>`:''}</footer></article>`).join('')
      :`<p class="chat-empty">${query?tHtml('federation:searchNoMessages'):tHtml('chat:noMessagesYet')}</p>`);
    list.scrollTop=scrollEnd?list.scrollHeight:list.scrollHeight-distance;
    $('[data-federation-older]',list)?.addEventListener('click',()=>query?void search(query,true).catch(problem=>ctx.toast(problem.message)):refresh(true));
    for(const button of list.querySelectorAll('[data-retry]'))button.onclick=()=>flush([messages.get(Number(button.dataset.retry))]);
  }

  async function refresh(older=false){
    if(destroyed)return;
    if(loading){if(!older)reload=true;return;}
    loading=true;
    const current=revision;
    refreshAvatars($('header',host));
    try{
      const before=older?Math.min(...messages.keys()):null;
      const result=await ctx.api(endpoint+(before?`?before=${before}`:''));
      if(destroyed||current!==revision)return;
      applyPreferences(result.preferences);
      if(result.retention_cutoff){
        for(const item of messages.values())if(item.created<=result.retention_cutoff)messages.delete(item.id);
        searchItems=searchItems.filter(item=>item.created>result.retention_cutoff);
      }
      if(older||!messages.size||result.more)more=result.more;
      const scrollEnd=!older&&list.scrollHeight-list.scrollTop-list.clientHeight<45;
      for(const item of result.items)messages.set(item.id,item);
      draw(scrollEnd);
      const newest=result.items.findLast(item=>item.incoming)?.id||0;
      if(!query&&!older&&scrollEnd&&visible()&&!document.hidden&&newest>seen){
        await ctx.api(endpoint+'/read','POST',{through:newest});
        seen=newest;
        if(!destroyed){document.dispatchEvent(new Event('drg-inbox-change'));void changed();}
      }
    }catch(problem){
      if(destroyed)return;
      error.textContent=problem.message;
      if([401,403,404].includes(problem.status)){input.disabled=true;send.disabled=true;attach.disabled=true;}
    }finally{loading=false;if(reload&&!destroyed){reload=false;void refresh();}}
  }

  async function flush(pending=[...messages.values()].filter(item=>!item.incoming&&!item.delivered).slice(0,3)){
    if(!pending.length||destroyed||flushing)return;
    flushing=true;
    let deliveryError;
    try{
      for(const item of pending){
        if(destroyed||!item)return;
        const payload={message_id:item.client_id,text:item.body};
        if(item.attachment)payload.attachment=item.attachment;
        try{await operate(ctx,room.peer_id,room.actor_id,'message_send',payload,{eventId:item.client_id});}
        catch(problem){deliveryError=problem;}
      }
      if(!destroyed)error.textContent=deliveryError?.message||'';
    }
    finally{
      flushing=false;
      if(!destroyed){await refresh();await changed();}
    }
  }

  form.onsubmit=async event=>{
    event.preventDefault();
    const text=input.value.trim();
    if((!text&&!file)||submitting)return;
    submitting=true;send.disabled=true;attach.disabled=true;remove.disabled=true;
    const pendingFile=file;
    error.textContent=pendingFile?tText('chat:uploading'):'';
    try{
      if(composed?.text!==text)composed={message_id:crypto.randomUUID().replaceAll('-',''),text};
      const {message_id}=composed;
      const saved=pendingFile
        ?await ctx.api(endpoint+'/attachments','POST',attachmentBody(composed,pendingFile),true,{}, {timeoutMs:120000})
        :await ctx.api(endpoint+'/queue','POST',composed);
      composed=null;
      if(!destroyed){
        if(input.value.trim()===text)input.value='';
        selectedFile(null);
        await refresh();
        await flush([{client_id:message_id,body:text,attachment:saved.attachment}]);
      }
    }catch(problem){if(!destroyed)error.textContent=problem.message;}
    finally{submitting=false;if(!input.disabled){send.disabled=false;attach.disabled=false;remove.disabled=false;}}
  };
  input.onkeydown=event=>{
    if(event.key==='Enter'&&!event.shiftKey&&!event.isComposing){event.preventDefault();form.requestSubmit();}
  };
  $('[data-federation-back]',host).onclick=close;
  const online=()=>{if(visible())void refresh().then(()=>flush());};
  void refresh().then(()=>flush());
  window.addEventListener('online',online);
  const timer=setInterval(()=>{if(!document.hidden&&visible())online();},15000);
  return {destroy(){destroyed=true;controls.destroy();clearInterval(timer);window.removeEventListener('online',online);}};
}
