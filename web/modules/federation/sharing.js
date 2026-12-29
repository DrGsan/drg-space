import {contacts} from './client.js';

// Read the local contact directory only. Opening Share never registers a device
// or connects to a friend's server.
export async function remoteRecipients(ctx,noteId){
  const info=await ctx.api('/federation/info');
  if(!info.enabled)return [];
  const [people,result]=await Promise.all([
    contacts(ctx),ctx.api('/federation/grants?note_id='+encodeURIComponent(noteId)),
  ]);
  const grants=result.effective_grants||result.grants;
  return people.filter(person=>person.status==='accepted').map(person=>{
    const grant=grants.find(item=>item.peer_id===person.peer_id&&item.actor_id===person.actor_id);
    return {...person,remote:true,key:`remote:${person.peer_id}:${person.actor_id}`,
      name:person.nickname||person.display_name||person.login||person.actor_id,
      role:grant?.active&&grant.role!=='none'?grant.role:null,inherited:!!grant?.inherited};
  });
}

export function setRemoteRole(ctx,noteId,friend,role){
  return ctx.api('/federation/grants','POST',{
    note_id:noteId,peer_id:friend.peer_id,actor_id:friend.actor_id,role,
  });
}
