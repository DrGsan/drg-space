// Isolated browser origins. No server, user profile, credentials, or live API.
import {readFile} from 'node:fs/promises';
import {expect, chromium, firefox, webkit} from '@playwright/test';

const engine = process.env.DRG_BROWSER_ENGINE || 'chromium';
const source = await readFile('web/core/offline-vault.js', 'utf8');
const browser = await ({chromium, firefox, webkit})[engine].launch();
try {
  const context = await browser.newContext();
  await context.route('**/*', route => route.request().url().endsWith('/vault.js')
    ? route.fulfill({contentType:'text/javascript', body:source})
    : route.fulfill({contentType:'text/html', body:'<!doctype html><title>Vault test</title>'}));

  async function tab(url = 'https://local-notes.test/') {
    const page = await context.newPage();
    await page.goto(url);
    await page.evaluate(async () => {
      window.api = await import('/vault.js');
      window.phrase = 'autumn persimmon 🌱';
      window.errorCode = promise => promise.then(() => 'success', error => error.code || error.message);
      window.initial = () => ({
        owner:'private-test-owner', validUntil:Date.now() + 86400000,
        notes:[{id:'secret-page-id', title:'private-title', body:'private-text'}], count:0,
      });
      window.inspectStore = change => new Promise((resolve, reject) => {
        const request = indexedDB.open('drg-offline-notes');
        request.onerror = () => reject(request.error);
        request.onsuccess = () => {
          const db = request.result;
          const tx = db.transaction('vault', 'readwrite');
          const store = tx.objectStore('vault');
          const header = store.get('meta'), body = store.get('body');
          let result;
          body.onsuccess = () => { result = change(header.result, body.result, store); };
          tx.oncomplete = () => { db.close(); resolve(result); };
          tx.onabort = () => { db.close(); reject(tx.error); };
        };
      });
    });
    return page;
  }

  const a = await tab(), b = await tab();
  expect(await a.evaluate(() => api.vaultStatus())).toEqual({exists:false, blocked:false});
  expect(await a.evaluate(() => errorCode(api.unlockVault(phrase)))).toBe('missing');
  expect(await a.evaluate(() => errorCode(api.createVault('too short', initial())))).toBe('secret');
  expect(await a.evaluate(() => errorCode(api.createVault(phrase, {...initial(), validUntil:1})))).toBe('expired');
  await a.evaluate(async () => { window.v = await api.createVault(phrase, initial()); });
  expect(await b.evaluate(() => errorCode(api.createVault(phrase, initial())))).toBe('exists');
  expect(await b.evaluate(() => errorCode(api.unlockVault('wrong long phrase')))).toBe('secret');
  await b.evaluate(async () => { window.v = await api.unlockVault(phrase); });

  const stored = await a.evaluate(() => inspectStore((meta, body) => ({
    keys:Object.keys(meta).sort(), fields:Object.keys(body).sort(), wrapped:meta.wrapped.length,
    raw:new TextDecoder().decode(body.data), iv:Array.from(body.iv),
    revision:meta.revision, plainKeys:Object.values(meta).some(value => value instanceof CryptoKey),
  })));
  expect(stored.keys).toEqual(['blocked','epoch','format','id','revision','salt','wrapped']);
  expect(stored.fields).toEqual(['data','iv']);
  expect(stored.wrapped).toBe(40);
  expect(stored.plainKeys).toBe(false);
  expect(stored.raw).not.toMatch(/persimmon|private-|secret-page-id/);
  expect(stored.iv.length).toBe(12);

  // Two racing mutations must both be retained, and a failed mutation must
  // never create a new revision or overwrite the prior snapshot.
  await a.evaluate(() => { window.changes = 0; v.onchange = () => changes++; });
  await Promise.all([a,b].map(page => page.evaluate(() => v.update(s => s.count++))));
  await expect.poll(() => a.evaluate(() => changes)).toBe(1);
  expect(await a.evaluate(async () => (await v.read()).count)).toBe(2);
  expect(await b.evaluate(() => errorCode(v.update(s => { s.count++; throw Error('rejected'); })))).toBe('rejected');
  expect(await a.evaluate(() => errorCode(v.update(async s => s.count++)))).toBe('Synchronous mutator required');
  expect(await b.evaluate(() => errorCode(v.update(s => s.body = 'x'.repeat(api.VAULT_LIMIT))))).toBe('quota');
  // Fail the second put after the replacement ciphertext has already been
  // queued. The original ciphertext and revision must survive together.
  expect(await b.evaluate(async () => {
    const put = IDBObjectStore.prototype.put;
    IDBObjectStore.prototype.put = function(value, key) {
      if (key === 'meta') throw new DOMException('Full', 'QuotaExceededError');
      return put.call(this, value, key);
    };
    try { return await errorCode(v.update(s => s.count++)); }
    finally { IDBObjectStore.prototype.put = put; }
  })).toBe('quota');
  expect(await a.evaluate(async () => (await v.read()).count)).toBe(2);
  const after = await a.evaluate(() => inspectStore((meta, body) => ({rev:meta.revision, iv:Array.from(body.iv)})));
  expect(after.rev).toBe(stored.revision + 2);
  expect(after.iv).not.toEqual(stored.iv);

  // A stale sender is fenced even when a network response arrives after a
  // different window acquired and released the lease.
  await a.evaluate(async () => {
    const held = new Promise(resolve => { window.finish = resolve; });
    const ready = new Promise(resolve => { window.started = resolve; });
    window.old = errorCode(v.withLease(async lease => {
      await lease.read();
      started();
      await held;
      await lease.update(s => s.count = 999);
    }));
    await ready;
  });
  expect(await b.evaluate(() => errorCode(v.withLease(() => {})))).toBe('busy');
  await b.evaluate(async () => {
    const clock = Date.now;
    Date.now = () => clock() + 20000;
    try { await v.withLease(lease => lease.update(s => s.count++)); }
    finally { Date.now = clock; }
  });
  expect(await a.evaluate(() => { finish(); return old; })).toBe('busy');
  expect(await a.evaluate(async () => (await v.read()).count)).toBe(3);

  // Locking one tab is local. Blocking an account takes effect in all tabs,
  // revokes existing senders, and persists across page restarts.
  await b.evaluate(() => window.dispatchEvent(new Event('pagehide')));
  expect(await b.evaluate(() => errorCode(v.read()))).toBe('locked');
  await b.evaluate(async () => { window.v = await api.unlockVault(phrase); });
  await a.evaluate(() => api.blockVault(v));
  await expect.poll(() => b.evaluate(() => v.locked)).toBe(true);
  expect(await a.evaluate(() => api.vaultStatus())).toEqual({exists:true,blocked:true});
  expect(await b.evaluate(() => errorCode(api.unlockVault(phrase)))).toBe('blocked');
  await b.evaluate(async () => {
    window.v = await api.unlockVault(phrase, {online:true});
    await v.update(s => { s.validUntil = Date.now() + 100000; });
    await v.allowOnline();
  });
  expect(await a.evaluate(() => errorCode(api.deleteVault(v)))).toBe('locked');
  expect(await b.evaluate(() => api.vaultStatus())).toEqual({exists:true,blocked:false});
  expect(await a.evaluate(async () => {
    const clock = Date.now;
    Date.now = () => clock() - 600000;
    try { return await errorCode(api.unlockVault(phrase)); }
    finally { Date.now = clock; }
  })).toBe('expired');
  expect(await a.evaluate(async () => {
    const clock = Date.now;
    Date.now = () => clock() + 120000;
    try {
      const expired = await errorCode(api.unlockVault(phrase));
      const online = await api.unlockVault(phrase, {online:true});
      const confirm = await errorCode(online.allowOnline());
      await online.update(s => { s.validUntil = Date.now() + 3600000; });
      await online.allowOnline();
      window.v = online;
      return [expired, confirm, (await v.read()).count];
    } finally { Date.now = clock; }
  })).toEqual(['expired','expired',3]);

  const file = await a.evaluate(async () => {
    const blob = await api.backupVault('different phrase!', {title:'private-title', body:'private-text'});
    return Array.from(new Uint8Array(await blob.arrayBuffer()));
  });
  expect(Buffer.from(file).toString()).not.toContain('private-');
  expect(await b.evaluate(async file => {
    const bytes = new Uint8Array(file);
    const ok = await api.restoreVault('different phrase!', new Blob([bytes]));
    const wrong = await errorCode(api.restoreVault(phrase, new Blob([bytes])));
    bytes[bytes.length - 1] ^= 1;
    const corrupt = await errorCode(api.restoreVault('different phrase!', new Blob([bytes])));
    return [ok,wrong,corrupt];
  }, file)).toEqual([{title:'private-title',body:'private-text'}, 'secret', 'corrupt']);
  const other = await tab('https://other-space.test/');
  expect(await other.evaluate(file => errorCode(api.restoreVault('different phrase!', new Blob([new Uint8Array(file)]))), file))
    .toBe('corrupt');
  expect(await other.evaluate(() => api.vaultStatus())).toEqual({exists:false,blocked:false});

  // While the owner considers disabling the feature, another window saves a
  // draft. The review snapshot is stale and must not authorize its deletion.
  await a.evaluate(async () => { window.reviewed = await v.read(); });
  await b.evaluate(() => v.update(s => s.count++));
  expect(await a.evaluate(() => errorCode(v.prepareDeletion(reviewed)))).toBe('changed');
  expect(await a.evaluate(async () => (await v.read()).count)).toBe(4);
  expect(await a.evaluate(() => api.vaultStatus())).toEqual({exists:true,blocked:false});
  await a.evaluate(async () => v.prepareDeletion(await v.read()));
  expect(await a.evaluate(() => v.locked)).toBe(true);
  await expect.poll(() => b.evaluate(() => v.locked)).toBe(true);
  expect(await b.evaluate(() => errorCode(v.update(s => s.count++)))).toBe('locked');
  expect(await b.evaluate(() => errorCode(api.unlockVault(phrase)))).toBe('blocked');
  // Failed revoke: the owner signs back in and a delayed response cannot erase
  // the restored copy, even if the exact same account and phrase were used.
  await b.evaluate(async () => {
    window.v = await api.unlockVault(phrase, {online:true});
    await v.allowOnline();
  });
  expect(await a.evaluate(() => errorCode(api.deleteVault(v)))).toBe('changed');
  expect(await b.evaluate(async () => (await v.read()).count)).toBe(4);
  await b.evaluate(async () => {
    await v.prepareDeletion(await v.update(s => s.count++));
    await api.deleteVault(v);
  });
  expect(await a.evaluate(() => api.vaultStatus())).toEqual({exists:false,blocked:false});
  await a.evaluate(async () => { window.v = await api.createVault(phrase, initial()); });
  await b.evaluate(async () => { window.v = await api.unlockVault(phrase); });
  await a.evaluate(() => inspectStore((meta, body, store) => {
    new Uint8Array(body.data)[0] ^= 1;
    store.put(body, 'body');
  }));
  expect(await b.evaluate(() => errorCode(v.read()))).toBe('corrupt');
  expect(await b.evaluate(() => errorCode(v.update(s => s.count++)))).toBe('corrupt');
  await a.evaluate(() => api.deleteVault(v));
  await expect.poll(() => b.evaluate(() => v.locked)).toBe(true);
  expect(await a.evaluate(() => inspectStore((meta, body) => [!!meta, !!body]))).toEqual([false,false]);
  expect(await a.evaluate(() => api.vaultStatus())).toEqual({exists:false,blocked:false});
  console.log(engine, 'offline vault passed');
} finally { await browser.close(); }
