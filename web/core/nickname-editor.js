import {tText,tHtml} from "./i18n.js";
import {$,esc,formBind} from './ui.js';
import {personNickname,setPeopleNames} from './person-names.js';

export function editNickname(ctx,person,changed=()=>{}){
  if(!person?.id||person.id===ctx.state.me.id)return;
  return nicknameDialog(ctx,{name:person.display_name||person.login,login:person.login,value:personNickname(person)},async value=>{
    const result=await ctx.api('/users/'+person.id+'/nickname',value?'PUT':'DELETE',value?{nickname:value}:undefined);
    ctx.state.me.people_names=result;setPeopleNames(ctx.state.me.id,result);
  },async()=>{document.dispatchEvent(new Event('drg-people-names-change'));await changed();});
}

export function nicknameDialog(ctx,{name,login,value},persist,changed=()=>{}){
  const dialog=ctx.modal(`<h2>${tHtml("common:personalName")}</h2><p>${esc(name)}${login?' · @'+esc(login):''}</p><form data-personal-name><label>${tHtml("common:howToCallThisPerson")}<input name="nickname" maxlength="80" value="${esc(value||'')}" placeholder="${tHtml("common:enterNickname")}" autocomplete="off"></label><p class="hint">${tHtml("common:thisNameIsOnlyVisibleToYouIt")}</p><button class="primary compact" type="submit">${tHtml("common:saveName")}</button><button class="text-link" type="button" data-reset-personal-name>${tHtml("common:removeNickname")}</button></form>`);
  async function save(next){
    await persist(next);
    $('.modal-close',dialog)?.click();await changed();ctx.toast(tText("common:personalNameSaved"));
  }
  formBind($('[data-personal-name]',dialog),async data=>save(data.get('nickname').trim()));
  $('[data-reset-personal-name]',dialog).onclick=async e=>{e.target.disabled=true;try{await save('');}catch(error){ctx.toast(error.message);e.target.disabled=false;}};
  $('input',dialog).focus();
}
