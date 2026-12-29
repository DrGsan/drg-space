import {editor} from './core/offline-editor.js';
import {tText} from './core/i18n.js';

const root=document.getElementById('offline-root');
document.title=tText('offline:title')+' · DrG Space';
if(location.hash || location.search){
  // Never resolve a deep link, invitation or reset fragment from private storage.
  const link=document.createElement('a');
  link.href='/';link.textContent=tText('offline:backOnline');
  root.append(link);
}else{
  // Unlock checks identity (including session refresh) before rendering.
  // An independent /me request could race refresh and reject a valid session.
  editor(root);
}
