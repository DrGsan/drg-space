import {csrfCookie,refreshSession} from './auth.js';
import {abortable} from './request.js';
import {vaultBytes,VAULT_LIMIT} from './offline-vault.js';

const MAX_PAGES=50, AUTO_LIMIT=VAULT_LIMIT-2*1024*1024;
const now=()=>Date.now();
const reject=code=>{throw Object.assign(new Error(code),{code});};
export const pending=item=>Boolean(item.dirty || item.flight || item.conflict || item.uncertain || !item.id);
export const available=item=>!item.revoked && item.validUntil>now();
const equal=(a,b)=>a.title===b.title && a.body===b.body;
const content=({title,body})=>({title,body});
const byAge=(a,b)=>b.updated-a.updated || (a.id<b.id?-1:a.id===b.id?0:1);
const sameOwner=(a,b)=>['account_id','installation','generation'].every(k=>a[k] && a[k]===b[k]);
const binding=({device_id,account_id,installation,generation})=>({device_id,account_id,installation,generation});
const expiry=res=>{
  const ttl=Math.min(86400,res.valid_until-res.server_time);
  if(!Number.isFinite(ttl)||ttl<=0)reject('expired');
  return now()+ttl*1000;
};
export function initialState(res){
  return {schema:1,origin:location.origin,device:binding(res),validUntil:expiry(res),items:[],partial:true};
}
export function checkOwner(state,identity){
  if(state.schema!==1 || state.origin!==location.origin || !sameOwner(state.device,identity))reject('account');
}
export async function request(action,data={},signal){
  return abortable(async active=>{
    async function send(){
      return fetch('/api/offline/'+action,{method:'POST',credentials:'same-origin',cache:'no-store',redirect:'error',
        signal:active,headers:{'Content-Type':'application/json','X-CSRF-Token':csrfCookie()},body:JSON.stringify(data)});
    }
    let response=await send();
    if(response.status===401 && csrfCookie() && await refreshSession())response=await send();
    const result=await response.json().catch(()=>null);
    if(!response.ok || !result){
      const status=response.ok?502:response.status;
      throw Object.assign(new Error('offline request'),{status,code:result?.code||result?.detail,
        retryAfter:response.headers.get('Retry-After')});
    }
    return result;
  },{timeoutMs:20000,signal});
}

function addItem(state,item,keep){
  if(state.items.length>=MAX_PAGES){
    const oldest=state.items.filter(x=>x.key!==keep && !pending(x)).sort(byAge).at(-1);
    if(!oldest)reject('full');
    state.items.splice(state.items.indexOf(oldest),1);
    state.more=true;
  }
  state.items.unshift(item);
}
export function draft(state,text,keep,key=crypto.randomUUID()){
  if(state.validUntil<=now())reject('expired');
  addItem(state,{key,id:null,version:null,updated:now()/1000,rev:1,validUntil:state.validUntil,...content(text),dirty:true},keep);
  return key;
}
export function edit(state,key,expected,text){
  const item=state.items.find(i=>i.key===key);
  if(!item||!available(item))reject('expired');
  if(item.rev!==expected && !equal(item,text)){
    // Another tab won. Preserve this edit independently and never submit it as an overwrite.
    const fork=draft(state,text,key);
    state.items[0].uncertain=true;
    state.items[0].source=item.id||item.source;
    return fork;
  }
  if(!equal(item,text)){
    if(!pending(item))item.base=content(item);
    Object.assign(item,content(text),{dirty:true,updated:now()/1000,rev:item.rev+1});
    delete item.error;
  }
  return key;
}
function adopt(item,remote){
  const rev=item.rev+Number(!equal(item,remote));
  Object.assign(item,content(remote),{version:remote.version,updated:remote.updated,dirty:false,rev});
  for(const name of ['conflict','base','error','uncertain'])delete item[name];
}
export function resolve(state,key,rev,version,choice,text){
  const item=state.items.find(i=>i.key===key);
  if(!item || !available(item)||item.rev!==rev||item.conflict?.version!==version)reject('changed');
  if(item.flight)reject('busy');
  if(choice==='drop'){
    if(item.id||item.unknownCreation)reject('changed');
    state.items.splice(state.items.indexOf(item),1);
    return null;
  }
  if(item.uncertain&&!item.id){
    if(choice!=='copy')reject('changed');
    delete item.uncertain;delete item.unknownCreation;item.dirty=true;item.rev++;return key;
  }
  if(!item.conflict)reject('changed');
  let selected=key;
  if(choice==='copy'){
    selected=draft(state,item,key);
    state.items[0].source=item.id;
  }
  const remote=item.conflict;
  adopt(item,remote);
  if(choice==='merge')edit(state,key,item.rev,text);
  return selected;
}

function removeAccess(state,item){
  if(!pending(item))state.items.splice(state.items.indexOf(item),1);
  else {item.revoked=true;item.validUntil=0;}
}
function confirm(item,receipt){
  const op=item.flight;
  if(!op || receipt?.operation_id!==op.operation_id || !receipt.note_id ||
    (item.id && item.id!==receipt.note_id) || !Number.isInteger(receipt.version))reject('receipt');
  item.id=receipt.note_id;
  delete item.source;
  item.version=receipt.version;
  item.dirty=!equal(item,op);
  if(item.dirty)item.base=content(op);
  else {delete item.base;item.updated=receipt.updated;}
  delete item.flight;
  delete item.error;
  delete item.conflict;
}
function reconcile(item,note,until){
  item.validUntil=until;
  delete item.revoked;
  if(item.flight)return;
  if(item.uncertain || (pending(item) && item.version!==note.version && !equal(item,note))){
    item.conflict=note;
  }else if(!pending(item)||item.version!==note.version){
    adopt(item,note);
  }
}

// Never evict drafts or the current editor. Admission uses encrypted record sizes,
// leaves space for local work, and runs in the same transaction as replacement.
function fill(state,notes,until,keep,appendOnly=false){
  const saved=new Set(state.items.map(x=>x.id));
  const flights=new Set(state.items.filter(i=>!i.id&&i.flight).map(i=>i.flight.operation_id));
  const candidates=notes.filter(x=>!saved.has(x.id)&&!flights.has(x.operation_id));
  const protectedItems=state.items.filter(x=>appendOnly||pending(x)||x.key===keep);
  const clean=appendOnly?[]:state.items.filter(x=>!pending(x)&&x.key!==keep);
  const sorted=[...clean,...candidates.map(n=>({...content(n),key:crypto.randomUUID(),id:n.id,
    version:n.version,updated:n.updated,rev:1,validUntil:until}))].sort(byAge);
  state.items=protectedItems;
  state.more=false;
  let size=vaultBytes(state);
  for(const item of sorted){
    if(state.items.length===MAX_PAGES){state.more=true;break;}
    const itemSize=new TextEncoder().encode(JSON.stringify(item)).length+1;
    if(size+itemSize>AUTO_LIMIT){state.more=true;continue;}
    size+=itemSize;
    state.items.push(item);
  }
}
function validNote(n){
  return typeof n?.id==='string' && n.id.length>0 && Number.isInteger(n.version) &&
    typeof n.title==='string' && typeof n.body==='string' && Number.isFinite(n.updated);
}

async function pull(lease,keep,only=false,progress=()=>{}){
  const snapshot=await lease.read(),device=snapshot.device;
  const known=Array.from(new Set(snapshot.items.map(x=>x.id||x.source).filter(Boolean)));
  let page=await request('sync',{device,known,check_only:only},lease.signal);
  checkOwner(snapshot,page);
  if(!Array.isArray(page.checked)||!Array.isArray(page.revoked)||!page.checked.every(validNote))reject('server');
  const current=new Map(page.checked.map(note=>[note.id,note]));
  const denied=new Set(page.revoked),until=expiry(page);
  if(known.some(id=>!current.has(id)&&!denied.has(id)))reject('server');
  await lease.update(state=>{
    state.validUntil=until;
    for(const item of [...state.items]){
      if(!item.id){
        if(item.source&&denied.has(item.source))removeAccess(state,item);
        else if(!item.revoked || item.source && current.has(item.source)){
          delete item.revoked;item.validUntil=until;
        }
        continue;
      }
      if(denied.has(item.id))removeAccess(state,item);
      else if(current.has(item.id))reconcile(item,current.get(item.id),until);
    }
    if(!only)state.partial=true;
    // A formerly small page may have grown while offline. Retain the drafts
    // and free space from clean pages before the encrypted transaction.
    if(vaultBytes(state)>VAULT_LIMIT)fill(state,[],until,keep());
  });
  // Reflect confirmed withdrawals immediately, even if a later page times out.
  progress('checking');
  if(only)return;
  const notes=new Map();
  const seen=new Set(current.keys());
  // A bounded scan prevents an interrupted or adversarial catalog from exhausting memory.
  const cursors=new Set();
  let scanned=0,bytes=0,free=snapshot.items.length<MAX_PAGES;
  while(true){
    if(!Array.isArray(page.notes)||!page.notes.every(validNote))reject('server');
    const batch=[];
    for(const note of page.notes){
      if(seen.has(note.id)||denied.has(note.id))continue;
      seen.add(note.id);
      if(bytes<AUTO_LIMIT && notes.size<MAX_PAGES){
        notes.set(note.id,note);
        batch.push(note);
        bytes+=new TextEncoder().encode(JSON.stringify(note)).length;
      }
    }
    if(!page.cursor || seen.size>=MAX_PAGES && scanned+page.notes.length>=MAX_PAGES ||
       bytes>=AUTO_LIMIT || cursors.size>=49)break;
    if(cursors.has(page.cursor))reject('server');
    if(free && batch.length){
      // A cold device can already read this batch if the connection drops.
      // Do not displace any earlier copy until the bounded scan completes.
      const saved=await lease.update(state=>{
        if(!state.items.some(i=>i.unknownCreation))fill(state,batch,until,keep(),true);
      });
      free=saved.items.length<MAX_PAGES;
      progress('checking');
    }
    cursors.add(page.cursor);
    scanned+=page.notes.length;
    page=await request('sync',{device,known:[],cursor:page.cursor},lease.signal);
    checkOwner(snapshot,page);
  }
  return lease.update(state=>{
    // A creation with a missing receipt must not be re-imported under a different key.
    const waiting=state.items.some(i=>!i.id && i.unknownCreation);
    if(!waiting)fill(state,[...notes.values()],until,keep());
    state.more=Boolean(state.more||page.cursor||seen.size>state.items.length);
    state.partial=waiting;
  });
}

async function settle(lease,device,flight,expired=false){
  const operation_id=flight.operation_id;
  let receipt;
  try{
    ({receipt}=await request('receipt',{device,operation_id},lease.signal));
    if(!receipt&&!expired)return;
  }catch(error){
    if(error.status!==410 && error.status!==404)throw error;
    if(error.status===404){
      await lease.update(state=>{
        const item=state.items.find(i=>i.flight?.operation_id===operation_id);
        if(item){delete item.flight;removeAccess(state,item);}
      });
      return;
    }
  }
  await lease.update(state=>{
    const item=state.items.find(i=>i.flight?.operation_id===operation_id);
    if(!item)return;
    if(receipt)confirm(item,receipt);
    else {
      if(!item.id)item.unknownCreation=true;
      delete item.flight;item.uncertain=true;
    }
  });
}

async function prepare(lease,keep,only,progress){
  const snapshot=await lease.read();
  const identity=await request('identity',{},lease.signal);
  checkOwner(snapshot,identity);
  for(const item of snapshot.items){
    if(item.flight)await settle(lease,snapshot.device,item.flight);
  }
  try{
    await pull(lease,keep,only,progress);
  }catch(error){
    if(error.status!==410)throw error;
    const renewed=await request('renew',{device:snapshot.device},lease.signal);
    checkOwner(snapshot,renewed);
    for(const item of (await lease.read()).items){
      if(item.flight)await settle(lease,snapshot.device,item.flight,true);
    }
    await lease.update(state=>{
      for(const item of state.items){
        if(item.flight){delete item.flight;item.uncertain=true;}
      }
      state.device=binding(renewed);
    });
    await pull(lease,keep,only,progress);
  }
}

async function submit(lease,key){
  const snapshot=await lease.update(state=>{
    const item=state.items.find(x=>x.key===key);
    if(!item||!available(item)||item.conflict||item.uncertain||item.flight||!item.dirty)return;
    if(!item.title.trim()){item.error='title';return;}
    item.flight={operation_id:crypto.randomUUID(),note_id:item.id,version:item.version,...content(item)};
  });
  const item=snapshot.items.find(x=>x.key===key);
  if(!item?.flight||!available(item))return false;
  const operation=item.flight;
  let receipt;
  try{
    receipt=await request('apply',{device:snapshot.device,...operation},lease.signal);
  }catch(error){
    if(![409,404,413,422].includes(error.status))throw error;
    await lease.update(state=>{
      const current=state.items.find(i=>i.flight?.operation_id===operation.operation_id);
      if(!current)return;
      delete current.flight;
      if(error.status===404)removeAccess(state,current);
      else if(error.status===409){
        if(error.code==='offlineOperationMismatch')current.uncertain=true;
      }else current.error='rejected';
    });
    return error.status===409;
  }
  await lease.update(state=>{
    const current=state.items.find(i=>i.flight?.operation_id===operation.operation_id);
    if(current)confirm(current,receipt);
  });
  return false;
}
export async function syncVault(vault,{keep=()=>null,checkOnly=false,progress=()=>{}}={}){
  return vault.withLease(async lease=>{
    await prepare(lease,keep,checkOnly,progress);
    if(!checkOnly){
      const snapshot=await lease.read();
      let refresh=false;
      for(const item of snapshot.items){
        if(!available(item)||!pending(item)||item.conflict||item.uncertain||item.error)continue;
        progress('sending');
        if(await submit(lease,item.key))refresh=true;
      }
      if(refresh)await pull(lease,keep,true);
    }
    return lease.read();
  });
}

export async function exportEdits(vault){
  const state=await syncVault(vault,{checkOnly:true});
  // Never export inaccessible data, session material or replayable operations.
  return {origin:state.origin,schema:1,device:{account_id:state.device.account_id,
    installation:state.device.installation,generation:state.device.generation},
    edits:state.items.filter(i=>pending(i)&&available(i)).map(i=>({id:i.id||i.source||null,...content(i)}))};
}
export async function recover(vault,backup){
  const identity=await request('identity');
  checkOwner(backup,identity);
  const local=await vault.read();
  checkOwner(local,identity);
  if(!Array.isArray(backup.edits)||!backup.edits.length||backup.edits.length>MAX_PAGES ||
    !backup.edits.every(i=>i && (i.id===null||typeof i.id==='string') && typeof i.title==='string' &&
      typeof i.body==='string' && [...i.title].length<=200 && [...i.body].length<=200000))reject('corrupt');
  const known=Array.from(new Set(backup.edits.map(i=>i.id).filter(Boolean)));
  const {checked}=await request('sync',{device:local.device,known,check_only:true});
  if(known.some(id=>!checked.some(i=>i.id===id)))reject('blocked');
  await vault.update(state=>{
    for(const note of backup.edits){
      // Import as isolated drafts. The user must explicitly save each as a new page.
      draft(state,note,null);
      state.items[0].uncertain=true;
      state.items[0].source=note.id;
    }
  });
}
