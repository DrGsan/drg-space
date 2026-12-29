import {activateOfflineShell,deactivateOfflineShell} from './offline-shell.js';
import {blockVault,createVault,deleteVault,unlockVault,vaultStatus} from './offline-vault.js';
import {checkOwner,initialState,request,syncVault} from './offline-sync.js';

const interrupted=error=>!error.status && (error instanceof TypeError || error.name==='TimeoutError') ||
  error.status>=500 || error.status===429;
const refused=error=>[401,403,410,423].includes(error.status)||['account','blocked','expired','locked'].includes(error.code);
const fail=code=>{throw Object.assign(new Error(code),{code});};
export function messageKey(error){
  if(error.status===401)return 'signIn';
  if([403,410,423].includes(error.status))return 'blocked';
  if(interrupted(error))return 'unreachable';
  return ['account','blocked','locked','expired','secret','corrupt','quota','busy','storage',
    'unsupported','full','changed','missing','exists','short','different','noEdits','confirm'].includes(error.code)?error.code:'server';
}

class OfflineSession extends EventTarget{
  #vault;
  #timer;
  #idle;
  #retry=0;
  #active;
  #again=false;
  #refresh=0;
  status='locked';
  selected=null;
  account=null;
  get vault(){return this.#vault;}
  get unlocked(){return this.#vault && !this.#vault.locked;}
  emit(status=this.status){
    this.status=status;
    this.dispatchEvent(new Event('change'));
  }
  touch(){
    if(!this.unlocked)return;
    clearTimeout(this.#idle);
    this.#idle=setTimeout(()=>this.lock(),300000);
  }
  async enable(phrase,account){
    if((await vaultStatus()).exists)fail('exists');
    let registration,vault;
    try{
      await activateOfflineShell();
      registration=await request('register');
      if(!account || registration.account_id!==account || this.account!==account)fail('account');
      vault=await createVault(phrase,initialState(registration));
      if(this.account!==account)fail('account');
    }catch(error){
      if(vault)await deleteVault(vault);
      if(registration)await request('revoke',{device:initialState(registration).device}).catch(()=>{});
      if(!await vaultStatus().then(v=>v.exists).catch(()=>true))await deactivateOfflineShell().catch(()=>{});
      throw error;
    }
    await this.attach(vault);
  }
  async unlock(phrase){
    let vault,needsValidation=false;
    const account=this.account;
    try{
      try{vault=await unlockVault(phrase);}
      catch(error){
        if(!['blocked','expired'].includes(error.code))throw error;
        if(!navigator.onLine)throw error;
        needsValidation=true;
        vault=await unlockVault(phrase,{online:true});
      }
      const state=await vault.read();
      if(account && state.device.account_id!==account || state.origin!==location.origin || state.schema!==1)fail('account');
      if(navigator.onLine){
        try{
          await syncVault(vault,{checkOnly:true});
          await vault.allowOnline();
        }catch(error){
          if(!interrupted(error))throw error;
          // Even if navigator.onLine was true, an ordinary unexpired copy may
          // open during a timeout. Never expose an online-only recovery handle.
          if(needsValidation)fail('blocked');
          vault.lock(); vault=await unlockVault(phrase);
        }
      }else if(needsValidation || (await vaultStatus()).blocked || state.validUntil<=Date.now())fail('blocked');
      const checked=await vault.read();
      checkOwner(checked,state.device);
      if(account!==this.account || account && checked.device.account_id!==account)fail('account');
      await this.attach(vault);
    }catch(error){
      if(vault && refused(error))await blockVault(vault).catch(()=>{});
      vault?.lock();
      throw error;
    }
  }
  async attach(vault){
    this.lock();
    this.#vault=vault;
    vault.onlock=()=>{
      if(this.#vault!==vault)return;
      this.#vault=null;
      this.selected=null;
      this.#active=null;
      this.#again=false;
      this.#refresh++;
      clearTimeout(this.#timer);
      clearTimeout(this.#idle);
      this.emit('locked');
    };
    vault.onchange=()=>this.emit();
    this.touch();
    this.emit('checking');
    this.schedule(0);
  }
  async bind(account){
    if(this.account && this.account!==account)await this.block();
    this.account=account;
    if(!this.unlocked)return;
    try{
      const data=await this.#vault.read();
      if(account!==data.device.account_id)await this.block();
    }catch{this.lock();}
  }
  lock(){this.#vault?.lock();}
  async block(){
    const vault=this.#vault;
    vault?.lock();
    await blockVault(vault).catch(()=>{});
  }
  async clear(vault,data){
    if(!vault||vault.locked)fail('locked');
    checkOwner(data,await request('identity'));
    await vault.prepareDeletion(data);
    await request('revoke',{device:data.device});
    await deleteVault(vault);
    await deactivateOfflineShell();
    this.emit('disabled');
  }
  schedule(delay=1000,reset=true){
    if(!this.unlocked)return;
    clearTimeout(this.#timer);
    if(reset)this.#retry=0;
    this.#timer=setTimeout(()=>this.sync(),delay);
  }
  sync(){
    if(!this.unlocked)return;
    if(this.#active){this.#again=true;return this.#active;}
    clearTimeout(this.#timer);
    if(!navigator.onLine){this.emit('disconnected');return;}
    const vault=this.#vault,epoch=this.#refresh;
    const current=()=>epoch===this.#refresh && !vault.locked;
    this.emit('checking');
    const work=syncVault(vault,{keep:()=>this.selected,progress:key=>{if(current())this.emit(key);}})
      .then(()=>{
        if(current()){
          this.#retry=0;
          this.emit('ready');
          // Keep the copy fresh even when a different device changes the catalog.
          this.schedule(90000);
        }
      })
      .catch(async error=>{
        if(!current())return;
        if(refused(error)||error.code==='quota'){
          await this.block();
          this.emit(messageKey(error));
          return;
        }
        this.emit(messageKey(error));
        if((interrupted(error)||error.code==='busy') && this.#retry<5){
          const wait=[2,5,15,30,60][this.#retry++]*1000;
          const header=error.retryAfter;
          const min=header && (/^\d+$/.test(header)?Number(header)*1000:Date.parse(header)-Date.now());
          if(!(min>3600000))this.schedule(Math.max(min||0,wait*(1+Math.random()*.2)),false);
        }
      }).finally(()=>{
        if(!current())return;
        this.#active=null;
        if(this.#again){this.#again=false;this.schedule(400);}
      });
    this.#active=work;
    return work;
  }
}
export const offline=new OfflineSession();
window.addEventListener('online',()=>offline.schedule(0));
window.addEventListener('offline',()=>{if(offline.unlocked)offline.emit('disconnected');});
window.addEventListener('pageshow',e=>{if(e.persisted)offline.lock();});
document.addEventListener('visibilitychange',()=>{
  if(!document.hidden)offline.schedule(0);
});
document.addEventListener('drg-account-locked',()=>offline.block());
