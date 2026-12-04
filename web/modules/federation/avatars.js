import {cachedAvatar} from '../../core/avatar-cache.js';
import {esc} from '../../core/ui.js';

export function federationAvatar(contact, name){
  const source=`/api/federation/contacts/${encodeURIComponent(contact.peer_id)}/${encodeURIComponent(contact.actor_id)}/avatar`;
  const cached=cachedAvatar(source);
  const initials=name.trim().slice(0,1).toLocaleUpperCase();
  return `<span class="person-avatar" aria-hidden="true"><span>${esc(initials)}</span><img data-avatar-source="${esc(source)}"${cached?` src="${esc(cached)}"`:''} alt=""></span>`;
}
