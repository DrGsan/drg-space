import {tText} from "../../core/i18n.js";
import {personName} from '../../core/person-names.js';
import * as Y from 'yjs';
import { Awareness } from 'y-protocols/awareness';
import { connectRoom } from '../../core/realtime.js';
import { seedCollaborativeDoc } from './editor-runtime.js';
import {documentUpdates} from './document-sync.js';
const encode=bytes=>{let result='';for(let i=0;i<bytes.length;i+=8192)result+=String.fromCharCode(...bytes.subarray(i,i+8192));return btoa(result);};
const decode=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
const syncTimeout=10000;
export function collaborativePage(page,ctx,options={}){
  const doc=new Y.Doc(),awareness=new Awareness(doc),remoteUsers=new Map();
  let synced=false,disposed=false,blocked=false,epoch=null,error=null,resolveReady,rejectReady,presenceTimer,ackTimer;
  const ready=new Promise((resolve,reject)=>{resolveReady=resolve;rejectReady=reject;});
  // Attach a handler immediately: navigation may destroy a pending connection.
  ready.catch(()=>{});
  const user={id:ctx.state.me.id,name:ctx.state.me.login,color:'#'+ctx.state.me.id.slice(0,6)};
  const updates=documentUpdates(doc,(update,seq)=>{
    if(!room.send({type:'update',epoch,update:encode(update),seq})){
      room.retry();
      return false;
    }
    // A connection can stay open while a write or its acknowledgement is lost.
    ackTimer=setTimeout(()=>room.retry(),syncTimeout);
    return true;
  },{onDirty:()=>{options.onDirty?.();status();}});
  function status(){
    options.onStatus?.(blocked?'blocked':error?'error':!synced?'offline':updates.dirty?'saving':'saved');
  }
  function offline(){
    synced=false;
    updates.offline();
    clearTimeout(ackTimer);
    const removed=[...awareness.states.keys()].filter(id=>id!==doc.clientID);
    for(const id of removed)awareness.states.delete(id);
    remoteUsers.clear();
    if(removed.length)awareness.emit('change',[{added:[],updated:[],removed},'remote']);
    options.onPresence?.([user.name]);
    status();
  }
  function sendPresence(){clearTimeout(presenceTimer);presenceTimer=null;if(synced)room.send({type:'presence',state:awareness.getLocalState()});}
  function reset(){
    if(blocked)return;
    blocked=true;
    room.pause();
    offline();
    rejectReady(new Error(tText("notes:anotherVersionOfThePageHasBeenRestored")));
    options.onReset?.();
  }
  const room=connectRoom('notes/'+page.id,ctx,{
    clientId:doc.clientID,
    readyType:'sync',
    timeoutMs:syncTimeout,
    validate:async({signal,timeoutMs})=>{
      const current=await ctx.api('/notes/'+page.id,'GET',undefined,true,{}, {signal,timeoutMs});
      if(current.role!=='editor'||(current.locked&&!current.unlock_until))
        throw Object.assign(new Error(tText("notes:permissionsHaveChanged")),{status:403});
    },
    onStatus:state=>{if(state==='offline')offline();},
    onReset:reset,
    onError:e=>{
      if(e.status===409){reset();return;}
      if(e.status===429||e.status>=500){room.retry();return;}
      blocked=[401,403,404,423].includes(e.status);
      error=e;
      room.pause();
      offline();
      if(blocked)rejectReady(new Error(e.message));
      options.onError?.(e);
    },
    onMessage:data=>{
      if(disposed)return;
      if(data.type==='init'){
        const seeded=seedCollaborativeDoc(data.page);
        try{
          if(!room.send({type:'init',update:encode(Y.encodeStateAsUpdate(seeded)),version:data.page.version}))room.retry();
        }finally{seeded.destroy();}
      }
      if(data.type==='sync'){
        if(epoch&&epoch!==data.epoch){reset();return;}
        epoch=data.epoch;const state=decode(data.state);Y.applyUpdate(doc,state,'remote');updates.sync(state);
        const reconnected=!synced;
        synced=true;error=null;resolveReady();
        options.onVersion?.(data.version);updates.flush();status();
        if(reconnected)sendPresence();
      }
      if(data.type==='update'){
        if(data.epoch!==epoch){reset();return;}
        Y.applyUpdate(doc,decode(data.update),'remote');options.onVersion?.(data.version);status();
      }
      if(data.type==='ack'){
        if(!updates.ack(data.seq))return;
        clearTimeout(ackTimer);
        options.onVersion?.(data.version);status();
      }
      if(data.type==='presence'&&data.client_id!==doc.clientID){
        const id=data.client_id,exists=awareness.states.has(id);
        if(data.state){
          const cursor=data.state.cursor;
          if(cursor){ // Only valid Yjs relative positions reach the cursor plugin.
            try{for(const key of ['anchor','head'])Y.createRelativePositionFromJSON(cursor[key]);}catch{return;}
          }
          const rawUser=data.state.user||{};remoteUsers.set(id,rawUser);const profile=(page.participants||[]).find(p=>p.id===rawUser.id)||{id:rawUser.id,login:rawUser.name};
          awareness.states.set(id,{...data.state,user:{...rawUser,name:personName(profile)}});
        }else awareness.states.delete(id);
        awareness.emit('change',[{added:data.state&&!exists?[id]:[],updated:data.state&&exists?[id]:[],removed:!data.state&&exists?[id]:[]},'remote']);
        options.onPresence?.([...awareness.states.values()].map(s=>s.user?.name).filter(Boolean));
      }
    }
  });
  awareness.on('update',(_change,origin)=>{if(origin!=='remote'&&synced){if(!presenceTimer)presenceTimer=setTimeout(sendPresence,120);options.onPresence?.([...awareness.states.values()].map(s=>s.user?.name).filter(Boolean));}});
  const namesChanged=()=>{const updated=[];for(const [id,state] of awareness.states){if(id===doc.clientID)continue;const raw=remoteUsers.get(id)||state.user||{};const profile=(page.participants||[]).find(p=>p.id===raw.id)||{id:raw.id,login:raw.name};awareness.states.set(id,{...state,user:{...raw,name:personName(profile)}});updated.push(id);}if(updated.length)awareness.emit('change',[{added:[],updated,removed:[]},'remote']);options.onPresence?.([...awareness.states.values()].map(s=>s.user?.name).filter(Boolean));};
  document.addEventListener('drg-people-names-change',namesChanged);
  const meta=doc.getMap('meta');
  meta.observe(()=>options.onTitle?.(meta.get('title')||tText("notes:untitled")));
  return {
    ready,doc,collaboration:{fragment:doc.getXmlFragment('prosemirror'),user,provider:{awareness},showCursorLabels:'always'},
    get online(){return synced;},
    get hasUnsavedChanges(){return updates.dirty;},
    title(value){meta.set('title',value||tText("notes:untitled"));},
    retry(){if(!blocked&&!disposed){error=null;room.retry(true);}},
    async flush(){
      if(!synced)return false;
      const target=updates.version,deadline=Date.now()+syncTimeout;
      updates.flush();
      while(!disposed&&synced&&updates.acknowledged<target&&Date.now()<deadline)await new Promise(r=>setTimeout(r,40));
      return !disposed&&synced&&updates.acknowledged>=target;
    },
    destroy(){disposed=true;document.removeEventListener('drg-people-names-change',namesChanged);updates.destroy();clearTimeout(presenceTimer);clearTimeout(ackTimer);rejectReady(new Error(tText("notes:connectionClosed")));room.destroy();awareness.destroy();doc.destroy();}
  };
}
