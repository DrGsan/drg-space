import {tText} from '../../core/i18n.js';
import {taskMoveRevision} from './move.js';

export const route='/federation/task-lists';
export const emptyFederation=()=>({friends:[],managed:[],lists:[],tasks:[],invites:[]});
const scoped=(address,id)=>'federation:'+address.peer_id+':'+address.actor_id+':'+id;
const raw=id=>typeof id==='string'&&id.startsWith('federation:')?id.split(':').at(-1):id;

export function relay(ctx,address,action,data={}){
  return ctx.api(route+'/peer/'+encodeURIComponent(address.peer_id)+'/'+encodeURIComponent(address.actor_id),
    'POST',{action,data},true,{}, {timeoutMs:4000});
}

function prefixedTask(task,address){
  return {...task,id:scoped(address,task.id),list_id:scoped(address,task.list_id),
    parent_id:task.parent_id?scoped(address,task.parent_id):null};
}

export async function fetchFederation(ctx){
  if(!ctx.state.me?.federation_enabled)return emptyFederation();
  const data=await ctx.api(route,'GET',undefined,true,{}, {timeoutMs:4000});
  const result={...emptyFederation(),...data};
  for(let offset=0;offset<data.friends.length;offset+=4){
    const peers=await Promise.allSettled(data.friends.slice(offset,offset+4).map(async address=>{
      const catalog=await relay(ctx,address,'catalog');
      const lists=[],invites=[],tasks=[];
      for(const entry of catalog.items){
        const {id,members,...fields}=entry.list;
        const remote={...address,list_id:id,grant_id:entry.id};
        const list={...fields,id:scoped(address,id),remote,shared:true,owner:false,can_manage:false,
          members:members.map(member=>({...member,id:scoped(address,member.id),origin:address.origin,active:true}))};
        if(entry.status==='active')lists.push(list);
        else if(entry.status==='pending')invites.push(list);
      }
      if(lists.length){
        const allowed=new Set(lists.map(list=>list.id));
        let after='';
        for(let page=0;page<=50;page++){
          const response=await relay(ctx,address,'tasks',{after});
          tasks.push(...response.items.map(task=>prefixedTask(task,address)).filter(task=>allowed.has(task.list_id)));
          if(!response.next)break;
          if(response.next<=after)throw new Error(tText('tasks:federationListUnavailable'));
          after=response.next;
        }
      }
      return {lists,invites,tasks};
    }));
    for(const entry of peers)if(entry.status==='fulfilled'){
      for(const key of ['lists','invites','tasks'])result[key].push(...entry.value[key]);
    }
  }
  return result;
}

export function federatedMembers(list,managed){
  const sharing=managed.filter(item=>item.list_id===list.id);
  if(!sharing.length)return list;
  const active=sharing.filter(item=>item.status==='active');
  return {...list,shared:list.shared||!!active.length,
    members:[...(list.members||[]),...active.map(item=>({...item.person,active:true}))],
    invitations:[...(list.invitations||[]),...sharing.filter(item=>item.status==='pending').map(item=>({
      ...item,recipient:item.person,recipient_id:item.person.id,remote:true,
    }))]};
}

export async function listTask(ctx,list,action,data={},taskId,snapshot){
  const address=list.remote;
  const payload={list_id:address.list_id,grant_id:address.grant_id};
  if(taskId)payload.task_id=raw(taskId);
  if(action!=='delete'){
    payload.task={...data};
    for(const field of ['list_id','parent_id','before_id'])if(payload.task[field])payload.task[field]=raw(payload.task[field]);
    if(action==='move'){
      const original=snapshot.filter(task=>task.list_id===list.id)
        .map(task=>({...task,id:raw(task.id),parent_id:raw(task.parent_id),list_id:address.list_id}));
      payload.task.revision=await taskMoveRevision(original,address.list_id);
    }
  }
  const result=await relay(ctx,address,action,payload);
  return action==='create'||action==='update'?prefixedTask(result,address):result;
}
