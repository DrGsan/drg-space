import {tText} from "./i18n.js";
// The navigation badge counts messages, independently of notification history.
let active;
export const chatUnreadController={
  attach(ctx){
    if(!ctx.moduleEnabled('chat')){this.destroy();return;}
    if(active?.uid!==ctx.state.me.id){this.destroy();active=createCounter(ctx);}
    active.attach(ctx);
  },
  destroy(){active?.destroy();active=null;},
};

function createCounter(initial){
  let ctx=initial,disposed=false,timer,view=initial.state.view;
  const totals={site:0,family:0},running=new Set(),again=new Set();
  const uid=ctx.state.me.id,abort=new AbortController();
  let familyEnabled=ctx.moduleEnabled('family_photos'),familyRevision=0;
  function syncFamilyAccess(){
    const enabled=ctx.moduleEnabled('family_photos');
    if(enabled===familyEnabled)return;
    familyEnabled=enabled;familyRevision++;
    totals.family=0;paint();
  }
  function paint(){
    const total=totals.site+totals.family;
    for(const badge of document.querySelectorAll('[data-chat-unread]')){
      badge.hidden=total===0;
      const text=total>99?'99+':String(total);if(badge.textContent!==text)badge.textContent=text;
      const button=badge.closest('button'),description=tText("common:unreadMessages", {value0:(total)});
      button.setAttribute('aria-description',description);button.title=total?tText("common:messages", {value0:(description)}):tText("common:messages2");
    }
  }
  async function refreshSource(source){
    if(disposed||document.hidden)return;
    if(running.has(source)){again.add(source);return;}
    running.add(source);
    const revision=familyRevision;
    const current=()=>!disposed&&(source==='site'||familyEnabled&&familyRevision===revision);
    try{
      const data=await ctx.api(source==='site'?'/chat/unread':'/family-photos/unread','GET',undefined,true,{}, {signal:abort.signal});
      if(!current())return;
      const unread=Number.isSafeInteger(data.unread)&&data.unread>=0?data.unread:(data.items||[]).reduce((sum,room)=>sum+(Number.isSafeInteger(room.unread)&&room.unread>0?room.unread:0),0);
      totals[source]=unread;
      paint();
    }catch(error){if(current()&&[401,403,404,423].includes(error?.status)){totals[source]=0;paint();}}
    finally{running.delete(source);if(again.delete(source)&&!disposed)schedule();}
  }
  function refresh(){
    syncFamilyAccess();
    refreshSource('site');
    if(familyEnabled)refreshSource('family');
  }
  function schedule(){clearTimeout(timer);timer=setTimeout(refresh,180);}
  const events=[[document,'drg-inbox-change'],[document,'drg-family-read'],[document,'visibilitychange'],[window,'focus'],[window,'online']];
  for(const [target,type] of events)target.addEventListener(type,schedule);
  const poll=setInterval(refresh,20000);
  schedule();
  function attach(next){
    // Repainting the navigation already has a current count. Refresh when
    // leaving a conversation, or if access to the second source changed.
    const previous=view,revision=familyRevision;
    ctx=next;view=ctx.state.view;
    syncFamilyAccess();paint();
    if(revision!==familyRevision||previous!==view&&['chat','family_photos'].includes(previous))schedule();
  }
  return {uid,attach,destroy(){disposed=true;abort.abort();clearTimeout(timer);clearInterval(poll);for(const [target,type] of events)target.removeEventListener(type,schedule);}};
}
