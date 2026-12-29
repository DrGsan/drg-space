// The push registration is shared. Never subscribe, request notification
// permission or unregister it when toggling local notes.
const script = '/push-sw.js';
const cacheName = 'drg-offline-shell-v1';

function command(worker, type) {
  return new Promise((resolve, reject) => {
    const channel = new MessageChannel();
    const done = ok => {
      clearTimeout(timer);
      channel.port1.close();
      if (ok) resolve();
      else reject(new Error('Offline shell unavailable'));
    };
    const timer = setTimeout(() => done(false), 35000);
    channel.port1.onmessage = event => done(event.data?.ok === true);
    channel.port1.onmessageerror = () => done(false);
    try { worker.postMessage({type}, [channel.port2]); }
    catch { done(false); }
  });
}

function activated(worker) {
  return new Promise((resolve, reject) => {
    function check() {
      if (!['activated', 'redundant'].includes(worker.state)) return;
      finish(worker.state === 'activated');
    }
    function finish(ok) {
      clearTimeout(timer);
      worker.removeEventListener('statechange', check);
      if (ok) resolve();
      else reject(new Error('Offline worker unavailable'));
    }
    const timer = setTimeout(() => finish(false), 35000);
    worker.addEventListener('statechange', check);
    check();
  });
}

export async function activateOfflineShell() {
  if (!globalThis.isSecureContext || !navigator.serviceWorker || !globalThis.caches || !globalThis.crypto?.subtle)
    throw new Error('Offline storage unavailable');
  const registration = await navigator.serviceWorker.register(script, {scope: '/', updateViaCache: 'none'});
  const worker = registration.installing || registration.waiting || registration.active;
  if (!worker || worker.scriptURL !== location.origin + script) throw new Error('Unexpected offline worker');
  await activated(worker);
  await command(worker, 'drg-offline-enable');
}

export async function deactivateOfflineShell() {
  const registration = await navigator.serviceWorker?.getRegistration('/');
  const worker = registration?.active;
  if (worker?.scriptURL === location.origin + script) await command(worker, 'drg-offline-disable');
  // The registration may already have been removed in browser settings.
  else await globalThis.caches?.delete(cacheName);
}
