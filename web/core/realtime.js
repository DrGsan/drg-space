import { csrfCookie } from './auth.js';
// Same-origin cookie authentication; secrets never appear in socket URLs.
export function connectRoom(path, ctx, options = {}) {
  // A dropped transport can stay OPEN without delivering a close event.
  const {readyType, timeoutMs=15000}=options;
  let socket, request, timer, ping, handshake;
  let disposed=false, attempt=0, accepted=false, connected=false, handshakeFailed=false, lastMessageAt=0;
  const clientId=options.clientId ?? Math.floor(Math.random()*2**32);
  const delay=()=>Math.min(15000,500*2**Math.min(attempt++,5));
  function close(){
    clearTimeout(timer);
    clearTimeout(handshake);
    clearInterval(ping);
    request?.abort();
    request=null;
    const previous=socket;
    socket=null;
    accepted=connected=false;
    previous?.close();
  }
  function reconnect(wait){
    if(disposed)return;
    handshakeFailed=!connected;
    close();
    options.onStatus?.('offline');
    if(!disposed)timer=setTimeout(start,wait);
  }
  const start=async()=>{
    if(disposed)return;
    const controller=new AbortController();
    const {signal}=controller;
    request=controller;
    try {
      // Rotates an expired JWT before each reconnect.
      await ctx.api('/me','GET',undefined,true,{}, {signal,timeoutMs});
      if(signal.aborted)return;
      if(options.validate)await options.validate({handshakeFailed,signal,timeoutMs});
      if(signal.aborted)return;
      request=null;
      const current=new WebSocket(`${location.protocol==='https:'?'wss':'ws'}://${location.host}/api/live/${path}`);
      socket=current;
      handshake=setTimeout(()=>reconnect(delay()),timeoutMs);
      current.onopen=()=>{
        if(current!==socket)return;
        try{current.send(JSON.stringify({...options.state?.(),type:'auth',csrf:csrfCookie(),client_id:clientId}));}
        catch{reconnect(delay());}
      };
      current.onmessage=event=>{
        if(current!==socket)return;
        try {
          const data=JSON.parse(event.data);lastMessageAt=Date.now();
          if(['ready','sync','init'].includes(data.type))accepted=true;
          if(accepted&&!connected&&(!readyType||data.type===readyType)){
            connected=true;
            attempt=0;
            clearTimeout(handshake);
            options.onStatus?.('online');
            ping=setInterval(()=>{
              if(Date.now()-lastMessageAt>(options.pingInterval??20000)+timeoutMs){
                reconnect(delay());
                return;
              }
              send({...options.state?.(),type:'ping'});
            },options.pingInterval??20000);
          }
          if(data.type==='error')options.onError?.(data);
          else options.onMessage?.(data);
        } catch(e){options.onError?.({message:e.message,status:422});}
      };
      current.onclose=event=>{
        if(current!==socket)return;
        if(event.code===4409){close();options.onReset?.();return;}
        reconnect(delay());
      };
    } catch(e){
      if(signal.aborted)return;
      request=null;
      if([401,403,404,423].includes(e.status)){
        close();
        options.onStatus?.('offline');
        options.onError?.({message:e.message,status:e.status});
        return;
      }
      // Preserve the existing HTTP retry cadence and chat error reporting.
      reconnect(options.timeoutMs?delay():5000);
      if(e.status&&!options.timeoutMs)options.onError?.({message:e.message,status:e.status});
    }
  };
  function send(value){
    if(!accepted || socket?.readyState!==WebSocket.OPEN)return false;
    try{socket.send(JSON.stringify(value));return true;}
    catch{return false;}
  }
  start();
  return {
    send,
    retry(immediate=false){reconnect(immediate?0:delay());},
    pause:close,
    get online(){return connected;},
    get lastMessageAt(){return lastMessageAt;},
    destroy(){disposed=true;close();},
  };
}
