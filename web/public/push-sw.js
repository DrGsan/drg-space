// A build pins a single anonymous, self-contained HTML file. Never cache a
// navigation, URL supplied by a client, credential, API response or note.
const shellCache = 'drg-offline-shell-v1';
const shellURL = () => self.location.origin + '/assets/' + DRG_OFFLINE_SHELL.name;

async function verifiedBytes(response) {
  const bytes = await response.arrayBuffer();
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  const digest = Array.from(hash, b => b.toString(16).padStart(2, '0')).join('');
  if (digest !== DRG_OFFLINE_SHELL.sha256) throw new Error('Invalid offline package');
  return bytes;
}

async function prepareShell(cache) {
  const url = shellURL();
  const previous = await cache.match(url);
  if (previous && await verifiedBytes(previous).catch(() => null)) return;
  const response = await fetch(url, {
    mode: 'same-origin', credentials: 'omit', redirect: 'error', cache: 'no-store',
    referrerPolicy: 'no-referrer', signal: AbortSignal.timeout(30000),
  });
  if (response.status !== 200 || response.type !== 'basic' || response.redirected || response.url !== url ||
      !response.headers.get('Content-Type')?.startsWith('text/html') ||
      !response.headers.get('Cache-Control')?.includes('immutable'))
    throw new Error('Offline package unavailable');
  const bytes = await verifiedBytes(response);
  // Construct a clean response so neither cookies, redirects nor a response
  // URL from the network survive in storage. Commit only after verification.
  await cache.put(url, new Response(bytes, {headers: {'Content-Type': 'text/html; charset=UTF-8'}}));
}

async function upgradeShell() {
  // A push-only installation does not download the editor or create a cache.
  if (!self.caches || !await caches.has(shellCache).catch(() => false)) return;
  const cache = await caches.open(shellCache);
  if (!(await cache.keys()).length) return;
  // An incomplete update leaves the previous worker and its package intact.
  await prepareShell(cache);
}
async function pruneShell(activeWindow) {
  if (!await caches.has(shellCache)) return;
  if (activeWindow) {
    const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    if (windows.some(client => client.id !== activeWindow)) return;
  }
  const cache = await caches.open(shellCache);
  if (!await cache.match(shellURL())) return;
  for (const key of await cache.keys()) {
    if (key.url !== shellURL()) await cache.delete(key);
  }
}
self.addEventListener('install', event => event.waitUntil(upgradeShell().then(() => self.skipWaiting())));
self.addEventListener('activate', event => event.waitUntil((async () => {
  // Existing editors are self-contained. Once this worker controls all tabs,
  // subsequent navigations use its verified shell, even in older tabs.
  await self.clients.claim();
  await pruneShell().catch(() => {});
})()));

let shellChange = Promise.resolve();
function changeShell(event) {
  const port = event.ports?.[0];
  if (!port || event.source?.type !== 'window' || new URL(event.source.url).origin !== self.location.origin) return;
  shellChange = shellChange.then(async () => {
    if (event.data.type === 'drg-offline-disable') {
      await caches.delete(shellCache);
      if (await caches.has(shellCache)) throw new Error('Offline cache is busy');
    } else {
      const cache = await caches.open(shellCache);
      await prepareShell(cache);
      await pruneShell(event.source.id).catch(() => {});
    }
  }).then(() => port.postMessage({ok: true}), () => port.postMessage({ok: false}));
  event.waitUntil(shellChange);
}

async function savedShell() {
  const response = await caches.match(shellURL(), {cacheName: shellCache});
  if (!response) return null;
  return new Response(await verifiedBytes(response), {headers: {
    'Content-Type': 'text/html; charset=UTF-8', 'Cache-Control': 'no-store',
    'Content-Security-Policy': DRG_OFFLINE_SHELL.policy, 'X-Frame-Options': 'DENY',
    'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
    'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
  }});
}

async function navigate(request, explicit) {
  if (explicit) return (await savedShell().catch(() => null)) || fetch(request);
  // Only a failed network navigation can fall back. HTTP errors, including
  // 401/403/423 and maintenance responses, are returned unchanged.
  try { return await fetch(request); }
  catch (error) {
    const shell = await savedShell().catch(() => null);
    if (!shell) throw error;
    return shell;
  }
}

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET' || request.mode !== 'navigate' || request.destination !== 'document' ||
      request.headers.has('authorization') || request.headers.has('range')) return;
  const url = new URL(request.url);
  if (url.href !== self.location.origin + url.pathname) return;
  const explicit = url.pathname === '/offline-notes';
  if (explicit || url.pathname === '/' || /^\/page\/[A-Za-z0-9_-]{1,128}$/.test(url.pathname))
    event.respondWith(navigate(request, explicit));
});

function chatTarget(value) {
  try {
    const url = new URL(value || '/', self.location.origin);
    if (url.origin !== self.location.origin || url.pathname !== '/' || url.search) return {url: '/', space: null};
    const family=/^#admin\/family-photos\/(-\d{1,20}|export:[a-f0-9]{8,24})$/.exec(url.hash);
    if(family)return {url:'/#admin/family-photos/'+family[1],space:null,family_group:family[1]};
    if (url.hash === '#admin') return {url: '/#admin', space: null, security: true};
    const match = /^#chat\/((?:[A-Za-z0-9_-]{1,128}|telegram:(?:-\d{1,20}|export:[a-f0-9]{8,24})|federation:[a-f0-9]{32}:[a-f0-9]{32}))$/.exec(url.hash);
    return match ? {url: '/#chat/' + match[1], space: match[1]} : {url: '/', space: null};
  } catch { return {url: '/', space: null}; }
}

const notificationMessages=DRG_PUSH_MESSAGES;
const readWatermarks=new Map();
function readNotice(notice){
  const data=notice.data||{},room=chatTarget(data.url).space,through=readWatermarks.get(data.account_id)?.get(room);
  return Number.isSafeInteger(data.message_id)&&data.message_id>0&&Number.isSafeInteger(through)&&data.message_id<=through;
}
self.addEventListener('message',event=>{
  const data=event.data||{};
  if(data.type==='drg-offline-enable'||data.type==='drg-offline-disable')return changeShell(event);
  if(data.type!=='drg-chat-reads'||typeof data.account_id!=='string'||!/^[a-f0-9]{32}$/.test(data.account_id))return;
  try{if(new URL(event.source.url).origin!==self.location.origin)return;}catch{return;}
  const reads=readWatermarks.get(data.account_id)||new Map();
  for(const [room,through] of Object.entries(data.reads||{}))if(Number.isSafeInteger(through)&&through>=0&&chatTarget('/#chat/'+room).space===room)reads.set(room,Math.max(reads.get(room)||0,through));
  readWatermarks.set(data.account_id,reads);
  event.waitUntil((async()=>{for(const notice of await self.registration.getNotifications())if(readNotice(notice))notice.close();})());
});
self.addEventListener('push', event => {
  let payload = {};
  try { payload = event.data?.json() || {}; } catch {}
  const target = chatTarget(payload.url);
  const messages=notificationMessages[payload.language]||notificationMessages.ru;
  // Web Push payload is encrypted in transit. Render bounded plain text;
  // never fetch private content or trust notification URLs/tags as redirects.
  const text=(value,max,fallback)=>typeof value==='string'&&value.trim()?value.slice(0,max):fallback;
  event.waitUntil((async () => {
    const data={url:target.url};
    if(target.space&&/^[a-f0-9]{32}$/.test(payload.account_id||'')&&Number.isSafeInteger(payload.message_id)&&payload.message_id>0)Object.assign(data,{account_id:payload.account_id,message_id:payload.message_id});
    const tag=target.family_group?'drg-family-export:'+target.family_group:target.security?'drg-security':payload.type==='call'?'drg-call:'+target.space:target.space?'drg-message:'+target.space:'drg-message';
    const delivered=await self.registration.getNotifications?.({tag})||[];
    // An older in-flight message must not replace the newer unread part of a
    // grouped notification. The existing newer notification stays displayed.
    if(data.message_id&&delivered.some(n=>n.data?.account_id===data.account_id&&n.data?.message_id>data.message_id))return;
    await self.registration.showNotification(payload.type==='push-test'?'DrG Space':text(payload.title,80,'DrG Space'), {
    body: payload.type==='push-test'?messages.test:payload.type==='call'?messages.call:text(payload.body,500,messages.message),
    icon: '/assets/icons/drg-d8-192.png',
    badge: '/assets/icons/drg-d8-192.png',
    tag,data,
    });
    // A read can race an in-flight push. Close only covered messages, leaving
    // a newer notification in this collapsed chat group visible.
    for(const notice of await self.registration.getNotifications?.()||[])if(readNotice(notice))notice.close();
    // Use the server's total instead of incrementing: retries and collapsed
    // notifications must not inflate the count. Test pushes leave it alone.
    if (payload.type!=='push-test' && Number.isSafeInteger(payload.badge) && payload.badge>=0) {
      try {
        if(payload.badge)await self.navigator?.setAppBadge?.(payload.badge);
        else await self.navigator?.clearAppBadge?.();
      } catch {}
    }
  })());
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const target = chatTarget(event.notification.data?.url);
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    const main = windows.find(client => {
      try { const url = new URL(client.url); return url.origin === self.location.origin && url.pathname === '/'; }
      catch { return false; }
    });
    if (main) {
      await main.focus();
      if (target.space) main.postMessage({type: 'drg-open-chat', space_id: target.space});
      if(target.family_group)main.postMessage({type:'drg-open-family-export',group_id:target.family_group});
      if (target.security) main.postMessage({type: 'drg-open-security'});
      return;
    }
    await self.clients.openWindow(target.url);
  })());
});
