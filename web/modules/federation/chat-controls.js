import {tHtml,tText} from '../../core/i18n.js';
import {nicknameDialog} from '../../core/nickname-editor.js';
import {personAvatar} from '../../core/people.js';
import {$,esc,formBind} from '../../core/ui.js';
import {chatIcon} from '../chat/icons.js';
import {federationAvatar} from './avatars.js';
import {externalLabel} from './labels.js';

const button=(icon,label,attributes,extra='')=>`<button class="chat-icon-button ${extra}" type="button" aria-label="${esc(label)}" title="${esc(label)}" ${attributes}>${chatIcon(icon)}</button>`;
const action=(icon,label,key)=>`<button type="button" role="menuitem" data-federation-action="${key}">${chatIcon(icon)}${esc(label)}</button>`;
const retentionChoices=()=>[[0,tText('federation:retainDefault')],[86400,tText('chat:label1Day')],
  [604800,tText('chat:label1Week')],[2592000,tText('chat:label1Month')]];

export function chatHeader(room){
  return `<header class="chat-header">
    ${button('back',tText('chat:toChatList'),'data-federation-back','chat-back')}
    <button class="chat-header-identity" type="button" data-federation-info>
      ${federationAvatar(room,room.name)}<span><h2>${esc(room.name)}</h2><small>${esc(externalLabel(room))}</small></span>
    </button>
    <div class="chat-header-actions">
      ${button('search',tText('chat:searchInConversation'),'data-federation-search-toggle aria-expanded="false"')}
      ${button('star',tText('chat:addChatToFavorites'),'data-federation-favorite aria-pressed="false"')}
      ${button('more',tText('chat:chatActions'),'data-federation-menu-toggle aria-haspopup="menu" aria-expanded="false"')}
      <div class="chat-menu" data-federation-menu role="menu" hidden></div>
    </div>
  </header>
  <form class="chat-search-bar" data-federation-search hidden>
    <label>${chatIcon('search')}<input type="search" name="q" placeholder="${tHtml('chat:searchInConversation')}"
      aria-label="${tHtml('chat:messageSearch')}" maxlength="120" required></label>
    ${button('close',tText('chat:closeSearch'),'data-federation-search-close')}
  </form>`;
}

export function bindChatControls(host,ctx,room,{update,clear,search,stopSearch}){
  const menu=$('[data-federation-menu]',host);
  const toggle=$('[data-federation-menu-toggle]',host);
  const favorite=$('[data-federation-favorite]',host);
  const searchForm=$('[data-federation-search]',host);
  const searchInput=$('input',searchForm);
  const searchToggle=$('[data-federation-search-toggle]',host);
  let searchTimer;
  const muted=()=>room.mute_until>Date.now()/1000;
  const closeMenu=()=>{menu.hidden=true;toggle.setAttribute('aria-expanded','false');};

  function draw(){
    $('[data-federation-info] h2',host).textContent=room.name;
    $('[data-federation-info] .person-avatar > span',host).textContent=room.name.trim().slice(0,1).toLocaleUpperCase();
    favorite.setAttribute('aria-pressed',String(!!room.favorite));
    const label=tText(room.favorite?'chat:removeChatFromFavorites':'chat:addChatToFavorites');
    favorite.title=label;favorite.setAttribute('aria-label',label);
  }

  function info(){
    const me=ctx.state.me,profile=me.settings?.profile||{};
    const name=profile.display_name||me.login||'';
    const revision=profile.avatar_id||profile.avatar_preset;
    const avatar=me.avatar_url||(revision?'/api/account/avatar?v='+encodeURIComponent(revision):undefined);
    const login=room.login?'@'+room.login:room.profile_name;
    const dialog=ctx.modal(`<h2>${esc(room.name)}</h2><div class="chat-info-members">
      <div>${personAvatar({id:me.id,login:me.login,display_name:name,avatar_url:avatar})}<span><strong>${esc(name)}</strong>
        ${me.login?`<small>@${esc(me.login)}</small>`:''}</span></div>
      <div>${federationAvatar(room,room.name)}<span><strong>${esc(room.name)}</strong><small>${esc(login||'')}</small><small>${esc(externalLabel(room))}</small></span>
        <button type="button" class="text-link" data-federation-nickname>${tHtml('common:personalName')}</button></div>
    </div><p class="hint">${tHtml('federation:retentionLocalHelp')}</p>`);
    $('[data-federation-nickname]',dialog).onclick=()=>{
      $('.modal-close',dialog)?.click();
      nicknameDialog(ctx,{name:room.profile_name||room.name,login:room.login,value:room.nickname},nickname=>update({nickname}));
    };
  }

  function confirmHistory(){
    const dialog=ctx.modal(`<h2>${tHtml('chat:clearHistory2')}</h2><p>${tHtml('federation:clearLocalHistoryHelp')}</p>
      <form><button class="primary" type="submit">${tHtml('chat:clear')}</button></form>`);
    formBind($('form',dialog),async()=>{await clear();$('.modal-close',dialog)?.click();});
  }

  function retention(){
    const dialog=ctx.modal(`<h2>${tHtml('chat:automaticMessageDeletion')}</h2><p>${tHtml('federation:retentionLocalHelp')}</p>
      <form><label>${tHtml('federation:retentionLocalLabel')}<select name="retention">${retentionChoices().map(([seconds,label])=>
        `<option value="${seconds}" ${(room.retention||0)===seconds?'selected':''}>${esc(label)}</option>`).join('')}</select></label>
      <button class="primary" type="submit">${tHtml('social:save')}</button></form>`);
    formBind($('form',dialog),async fields=>{await update({retention:Number(fields.get('retention'))});$('.modal-close',dialog)?.click();});
  }

  function muteDialog(){
    const choices=[[3600,tText('chat:label1Hour')],[28800,tText('chat:label8Hours')],
      [86400,tText('chat:label1Day')],[604800,tText('chat:label7Days')]];
    const dialog=ctx.modal(`<h2>${tHtml('chat:disableTemporarily')}</h2><form>
      <label>${tHtml('federation:notificationDuration')}<select name="seconds">${choices.map(([seconds,label])=>
      `<option value="${seconds}">${esc(label)}</option>`).join('')}</select></label>
      <button class="primary" type="submit">${tHtml('social:save')}</button></form>`);
    formBind($('form',dialog),async fields=>{await update({mute_seconds:Number(fields.get('seconds'))});$('.modal-close',dialog)?.click();});
  }

  async function copy(){
    await navigator.clipboard.writeText(location.origin+'/#chat/'+room.id);
    ctx.toast(tText('chat:copied'));
  }

  const actions={
    info, copy, retention, clear:confirmHistory, people:()=>ctx.navigate('social'),
    pin:()=>update({pinned:!room.pinned}),
    mute:()=>muted()?update({mute_seconds:0}):muteDialog(),
  };
  $('[data-federation-info]',host).onclick=info;
  favorite.onclick=async()=>{
    favorite.disabled=true;
    try{await update({favorite:!room.favorite});}catch(error){ctx.toast(error.message);}
    finally{favorite.disabled=false;}
  };
  toggle.onclick=()=>{
    if(!menu.hidden){closeMenu();return;}
    menu.innerHTML=`<button type="button" role="menuitem" data-federation-action="info">${tHtml('chat:participantsAndDetails',{value0:chatIcon('users')})}</button>`
      +action('pin',tText(room.pinned?'chat:unpinChat':'chat:pinChat'),'pin')
      +`<button type="button" role="menuitem" data-federation-action="copy">${tHtml('chat:copyLink',{value0:chatIcon('copy')})}</button>
      <button type="button" role="menuitem" data-federation-action="people">${tHtml('chat:peopleAndGroups2',{value0:chatIcon('users')})}</button>`
      +action(muted()?'bellOff':'bell',tText(muted()?'chat:enableNotifications':'chat:disableTemporarily'),'mute')
      +'<hr>'+action('timer',tText('chat:automaticMessageDeletion'),'retention')
      +`<button type="button" role="menuitem" class="chat-clear-history" data-federation-action="clear">${tHtml('chat:clearHistory',{value0:chatIcon('trash')})}</button>`;
    menu.hidden=false;toggle.setAttribute('aria-expanded','true');$('button',menu)?.focus();
  };
  menu.onclick=async event=>{
    const selected=event.target.closest('[data-federation-action]');
    if(!selected)return;
    closeMenu();
    try{await actions[selected.dataset.federationAction]();}catch(error){ctx.toast(error.message);}
  };
  const outside=event=>{if(!menu.contains(event.target)&&!toggle.contains(event.target))closeMenu();};
  document.addEventListener('pointerdown',outside);
  menu.onkeydown=event=>{
    if(event.key==='Escape'){event.preventDefault();event.stopPropagation();closeMenu();toggle.focus();return;}
    if(event.key!=='ArrowDown'&&event.key!=='ArrowUp')return;
    event.preventDefault();
    const buttons=[...menu.querySelectorAll('button')],index=buttons.indexOf(document.activeElement);
    buttons[(index+(event.key==='ArrowDown'?1:-1)+buttons.length)%buttons.length]?.focus();
  };
  const hideSearch=()=>{
    clearTimeout(searchTimer);
    searchForm.hidden=true;searchForm.reset();searchToggle.setAttribute('aria-expanded','false');
    stopSearch();searchToggle.focus();
  };
  searchToggle.onclick=()=>{
    if(!searchForm.hidden){hideSearch();return;}
    searchForm.hidden=false;searchToggle.setAttribute('aria-expanded','true');searchInput.focus();
  };
  $('[data-federation-search-close]',host).onclick=hideSearch;
  searchInput.oninput=()=>{
    clearTimeout(searchTimer);
    const value=searchInput.value.trim();
    if(!value){stopSearch();return;}
    searchTimer=setTimeout(()=>search(value).catch(error=>ctx.toast(error.message)),250);
  };
  formBind(searchForm,async fields=>{clearTimeout(searchTimer);await search(fields.get('q').trim());});
  searchForm.onkeydown=event=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();hideSearch();}};
  draw();
  return {draw, destroy(){clearTimeout(searchTimer);document.removeEventListener('pointerdown',outside);}};
}
