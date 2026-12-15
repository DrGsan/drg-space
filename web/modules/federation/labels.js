import {tText} from '../../core/i18n.js';

export function externalLabel(person){
  const origin=person?.origin;
  if(!origin)return person?.login||'';
  try{return tText('federation:externalFriend')+' · '+new URL(origin).host;}
  catch{return tText('federation:externalFriend');}
}
