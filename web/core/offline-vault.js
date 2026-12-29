// One encrypted snapshot per origin. Encrypt outside IDB, then atomically replace
// the snapshot and its revision. In particular, a draft and its outbox operation
// cannot be committed separately. No session credentials or plaintext indexes.
const DATABASE = 'drg-offline-notes';
const FORMAT = 1;
const LEASE_MS = 15000;
const DAY = 86400000;
const CLOCK_SKEW = 300000;
const encoder = new TextEncoder();
const decoder = new TextDecoder('utf-8', {fatal:true});
const dataAlgorithm = {name:'AES-GCM', length:256};
const random = size => crypto.getRandomValues(new Uint8Array(size));
const failure = code => Object.assign(new Error(code), {code});
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const bytes = (value, size) => value instanceof Uint8Array && value.length === size;
export const VAULT_LIMIT = 10 * 1024 * 1024;
// Includes the fixed envelope, salt, wrapped key, IV and authentication tag.
const overhead = 256;
export const vaultBytes = state => encoder.encode(JSON.stringify(state)).length + overhead;

function supported() {
  if (!globalThis.isSecureContext || !globalThis.crypto?.subtle || !crypto.randomUUID
      || !globalThis.indexedDB) throw failure('unsupported');
}

async function phraseKey(phrase, salt) {
  supported();
  if (typeof phrase !== 'string' || [...phrase.trim()].length < 12 || [...phrase].length > 1024)
    throw failure('secret');
  const raw = encoder.encode(phrase);
  try {
    const material = await crypto.subtle.importKey('raw', raw, 'PBKDF2', false, ['deriveKey']);
    return await crypto.subtle.deriveKey({name:'PBKDF2', salt, iterations:600000, hash:'SHA-256'},
      material, {name:'AES-KW', length:256}, false, ['wrapKey','unwrapKey']);
  } finally { raw.fill(0); }
}

async function unwrap(kek, wrapped) {
  try {
    return await crypto.subtle.unwrapKey('raw', wrapped, kek, 'AES-KW', dataAlgorithm, false, ['encrypt','decrypt']);
  } catch { throw failure('secret'); }
}

async function newKey(phrase) {
  const salt = random(16);
  const kek = await phraseKey(phrase, salt);
  const temporary = await crypto.subtle.generateKey(dataAlgorithm, true, ['encrypt','decrypt']);
  const wrapped = new Uint8Array(await crypto.subtle.wrapKey('raw', temporary, kek, 'AES-KW'));
  return {salt, wrapped, key:await unwrap(kek, wrapped)};
}

function algorithm(iv, purpose, id, revision) {
  const additionalData = encoder.encode(JSON.stringify([DATABASE, FORMAT, location.origin, purpose, id, revision]));
  return {name:'AES-GCM', iv, additionalData};
}

async function seal(key, purpose, id, revision, state) {
  if (!object(state)) throw failure('corrupt');
  const iv = random(12);
  const written = Date.now();
  const raw = encoder.encode(JSON.stringify({written, state}));
  try {
    const envelope = JSON.stringify({written, state:null}).length - 'null'.length;
    if (raw.length - envelope + overhead > VAULT_LIMIT) throw failure('quota');
    const data = await crypto.subtle.encrypt(algorithm(iv, purpose, id, revision), key, raw);
    return {iv, data};
  } finally { raw.fill(0); }
}

async function unseal(key, purpose, id, revision, record) {
  if (!bytes(record?.iv,12) || !(record.data instanceof ArrayBuffer) || record.data.byteLength > VAULT_LIMIT)
    throw failure('corrupt');
  let raw;
  try {
    raw = new Uint8Array(await crypto.subtle.decrypt(algorithm(record.iv, purpose, id, revision), key, record.data));
    const decoded = JSON.parse(decoder.decode(raw));
    if (!object(decoded.state) || !Number.isSafeInteger(decoded.written)) throw failure('corrupt');
    return decoded;
  } catch { throw failure('corrupt'); }
  finally { raw?.fill(0); }
}

function validate(meta) {
  if (!meta) throw failure('missing');
  if (meta.format !== FORMAT) throw failure('unsupported');
  if (!bytes(meta.salt,16) || !bytes(meta.wrapped,40) || typeof meta.id !== 'string'
      || !Number.isSafeInteger(meta.revision) || !Number.isSafeInteger(meta.epoch)
      || typeof meta.blocked !== 'boolean') throw failure('corrupt');
}

function validateTime({state, written}) {
  const now = Date.now();
  if (!Number.isSafeInteger(state.validUntil) || state.validUntil <= now
      || state.validUntil > now + DAY + CLOCK_SKEW || written > now + CLOCK_SKEW) throw failure('expired');
}

function storageFailure(error) {
  if (error?.name === 'QuotaExceededError') return failure('quota');
  if (error?.name === 'VersionError') return failure('unsupported');
  return failure('storage');
}

// Keep connections short-lived, including in suspended tabs. Only report success
// on transaction completion, never on a single request's success event.
async function transaction(mode, readBody, action) {
  supported();
  let db;
  try {
    db = await new Promise((resolve, reject) => {
      const request = indexedDB.open(DATABASE, FORMAT);
      let blocked = false;
      request.onblocked = () => { blocked = true; reject(failure('busy')); };
      request.onupgradeneeded = () => request.result.createObjectStore('vault');
      request.onerror = () => reject(storageFailure(request.error));
      request.onsuccess = () => {
        if (blocked) request.result.close();
        else resolve(request.result);
      };
    });
    return await new Promise((resolve, reject) => {
      const tx = db.transaction('vault', mode, mode === 'readwrite' ? {durability:'strict'} : {});
      const store = tx.objectStore('vault');
      const header = store.get('meta');
      const body = readBody && store.get('body');
      let result, error;
      (body || header).onsuccess = () => {
        try { result = action(header.result, store, body?.result); }
        catch (cause) { error = cause; tx.abort(); }
      };
      tx.oncomplete = () => resolve(result);
      tx.onabort = () => reject(error || storageFailure(tx.error));
    });
  } catch (error) {
    throw error instanceof DOMException ? storageFailure(error) : error;
  } finally { db?.close(); }
}

// Security decisions use the epoch in IDB, not notification delivery. Messages
// only tell live windows to discard keys or refresh from the encrypted store.
const handles = new Set();
const binding = new WeakMap();
const snapshots = new WeakMap();
let channel;
function signal(message, sender) {
  if (!object(message)) return;
  const {id, epoch, lock} = message;
  for (const handle of handles) {
    const current = binding.get(handle);
    if (handle === sender || current.id !== id || current.epoch !== epoch) continue;
    if (lock) handle.lock();
    else queueMicrotask(() => { if (!handle.locked) handle.onchange?.(); });
  }
}

function notify(meta, lock, sender) {
  const message = {id:meta.id, epoch:meta.epoch, lock};
  signal(message, sender);
  if (typeof BroadcastChannel === 'function') {
    const bus = channel || new BroadcastChannel(DATABASE);
    bus.postMessage(message);
    if (!channel) bus.close();
  } else {
    try {
      localStorage.setItem(DATABASE, JSON.stringify(message));
      localStorage.removeItem(DATABASE);
    } catch { /* Revalidation still checks the committed epoch. */ }
  }
}

function match(meta, expected) {
  validate(meta);
  if (expected && (meta.id !== expected.id || meta.epoch !== expected.epoch)) throw failure('locked');
  if (expected?.prepared && (!meta.blocked || meta.revision !== expected.revision)) throw failure('changed');
}

function validLease(lease) {
  const now = Date.now();
  return lease && lease.until > now && lease.until <= now + LEASE_MS + CLOCK_SKEW;
}

class Vault {
  #key;
  #online;
  #leases = new Set();

  constructor(meta, key, online = false) {
    binding.set(this, {id:meta.id, epoch:meta.epoch});
    this.#key = key;
    this.#online = online;
    handles.add(this);
    if (!channel && typeof BroadcastChannel === 'function') {
      channel = new BroadcastChannel(DATABASE);
      channel.onmessage = event => signal(event.data);
    }
  }

  get locked() { return !this.#key; }
  lock() {
    if (this.locked) return;
    this.#key = null;
    for (const controller of this.#leases) controller.abort();
    handles.delete(this);
    if (!handles.size) { channel?.close(); channel = undefined; }
    this.onlock?.();
  }

  #check(meta, token) {
    if (this.locked) throw failure('locked');
    try {
      match(meta, binding.get(this));
      if (meta.blocked && !this.#online) throw failure('blocked');
    } catch (error) {
      // An inactive page may have missed BroadcastChannel delivery.
      this.lock();
      throw error;
    }
    if (token && (!validLease(meta.lease) || meta.lease.token !== token)) throw failure('busy');
  }

  // The synchronous mutator may run more than once. Callers must check the
  // draft's own revision inside it and perform network work outside it.
  async #access(mutate, token, confirm = false) {
    for (let attempt = 0; attempt < 12; attempt++) {
      const {meta, body} = await transaction('readonly', true, (meta, _, body) => {
        this.#check(meta, token);
        return {meta, body};
      });
      this.#check(meta, token);
      const snapshot = await unseal(this.#key, 'notes', meta.id, meta.revision, body);
      this.#check(meta, token);
      if (!this.#online || confirm) validateTime(snapshot);
      let next;
      if (mutate) {
        const result = mutate(snapshot.state);
        if (typeof result?.then === 'function') throw new TypeError('Synchronous mutator required');
        if (!this.#online) validateTime(snapshot);
        next = await seal(this.#key, 'notes', meta.id, meta.revision + 1, snapshot.state);
      }
      const accepted = await transaction(next || confirm ? 'readwrite' : 'readonly', false, (current, store) => {
        this.#check(current, token);
        if (current.revision !== meta.revision) return false;
        if (next) {
          store.put(next, 'body');
          store.put({...current, revision:current.revision + 1}, 'meta');
        } else if (confirm && current.blocked) store.put({...current, blocked:false}, 'meta');
        return true;
      });
      if (!accepted) continue;
      this.#check(meta, token);
      if (confirm) this.#online = false;
      if (next) notify(meta, false, this);
      snapshots.set(snapshot.state, {owner:binding.get(this), revision:meta.revision + Number(!!next)});
      return snapshot.state;
    }
    throw failure('busy');
  }

  read() { return this.#access(); }
  update(mutate) { return this.#access(mutate); }
  // Only after the server confirmed the encrypted account/installation binding.
  allowOnline() { return this.#access(null, null, true); }

  // Fence all writers before revoking the device. Never discard work from a
  // tab which saved a newer revision while the user was reviewing the prompt.
  // Keep only a deletion fence on this locked handle. If another online login
  // reopens the vault, any delayed deletion must fail.
  async prepareDeletion(state) {
    const snapshot = snapshots.get(state);
    if (snapshot?.owner !== binding.get(this)) throw failure('changed');
    const prior = await transaction('readwrite', false, (meta, store) => {
      this.#check(meta);
      if (meta.revision !== snapshot.revision) throw failure('changed');
      store.put({...meta, epoch:meta.epoch + 1, blocked:true, lease:null}, 'meta');
      return meta;
    });
    notify(prior, true);
    binding.set(this, {id:prior.id, epoch:prior.epoch + 1, prepared:true, revision:prior.revision});
  }

  async withLease(sync) {
    const token = crypto.randomUUID();
    const controller = new AbortController();
    const change = action => transaction('readwrite', false, (meta, store) => {
      if (action === 'release') {
        if (meta?.lease?.token === token) store.put({...meta, lease:null}, 'meta');
        return;
      }
      this.#check(meta, action === 'acquire' ? null : token);
      if (action === 'acquire' && validLease(meta.lease)) throw failure('busy');
      store.put({...meta, lease:{token, until:Date.now() + LEASE_MS}}, 'meta');
    });
    await change('acquire');
    this.#leases.add(controller);
    const timer = setInterval(() => change('renew').catch(() => controller.abort()), LEASE_MS / 3);
    try {
      if (this.locked) throw failure('locked');
      return await sync({
        signal:controller.signal,
        read:() => this.#access(null, token),
        update:mutate => this.#access(mutate, token),
      });
    } finally {
      clearInterval(timer);
      controller.abort();
      this.#leases.delete(controller);
      await change('release').catch(() => {}); // Fenced by token and expiration.
    }
  }
}

export async function vaultStatus() {
  return transaction('readonly', false, meta => {
    if (meta) validate(meta);
    return {exists:!!meta, blocked:!!meta?.blocked};
  });
}

async function openVault(meta, key, online) {
  const vault = new Vault(meta, key, online);
  try {
    await vault.read(); // Also verify the actual transaction after creation.
    return vault;
  } catch (error) { vault.lock(); throw error; }
}

export async function createVault(phrase, initialState) {
  supported();
  validateTime({state:initialState, written:Date.now()});
  const {salt, wrapped, key} = await newKey(phrase);
  const meta = {format:FORMAT, id:crypto.randomUUID(), revision:1, epoch:1, blocked:false, salt, wrapped};
  const body = await seal(key, 'notes', meta.id, meta.revision, initialState);
  await transaction('readwrite', false, (existing, store) => {
    if (existing) throw failure('exists');
    store.add(meta, 'meta');
    store.add(body, 'body');
  });
  return openVault(meta, key, false);
}

export async function unlockVault(phrase, {online = false} = {}) {
  const meta = await transaction('readonly', false, value => value);
  validate(meta);
  if (meta.blocked && !online) throw failure('blocked');
  const kek = await phraseKey(phrase, meta.salt);
  return openVault(meta, await unwrap(kek, meta.wrapped), online);
}

export async function blockVault(vault) {
  const prior = await transaction('readwrite', false, (meta, store) => {
    if (!meta) return;
    match(meta, binding.get(vault));
    store.put({...meta, epoch:meta.epoch + 1, blocked:true, lease:null}, 'meta');
    return meta;
  });
  if (prior) notify(prior, true);
}

export async function deleteVault(vault) {
  const prior = await transaction('readwrite', false, (meta, store) => {
    if (!meta) return;
    match(meta, binding.get(vault));
    store.clear();
    return meta;
  });
  if (prior) {
    notify(prior, true);
    await transaction('readonly', true, (meta, _, body) => {
      if (meta?.id === prior.id || (!meta && body)) throw failure('storage');
    });
  }
}

if (typeof window !== 'undefined') {
  window.addEventListener('pagehide', () => { for (const handle of handles) handle.lock(); });
  window.addEventListener('storage', event => {
    if (event.key === DATABASE && event.newValue) {
      try { signal(JSON.parse(event.newValue)); }
      catch { /* Ignore malformed notifications. Access still checks IDB. */ }
    }
  });
}

// Recovery files are sealed with a separate random key. Origin and purpose are
// authenticated. The caller supplies only permitted edits and validates owner
// and installation against the live session before presenting recovered text.
const magic = encoder.encode('DRG-OFF1');
const headerSize = magic.length + 16 + 40 + 12;

export async function backupVault(phrase, payload) {
  supported();
  const {salt, wrapped, key} = await newKey(phrase);
  const {iv, data} = await seal(key, 'backup', 'recovery', 1, payload);
  const blob = new Blob([magic, salt, wrapped, iv, data], {type:'application/octet-stream'});
  await restoreVault(phrase, blob);
  return blob;
}

export async function restoreVault(phrase, blob) {
  if (!(blob instanceof Blob) || blob.size < headerSize + 16 || blob.size > VAULT_LIMIT) throw failure('corrupt');
  const buffer = await blob.arrayBuffer();
  const header = new Uint8Array(buffer);
  if (!magic.every((byte, i) => byte === header[i])) throw failure('corrupt');
  const kek = await phraseKey(phrase, header.subarray(8,24));
  const key = await unwrap(kek, header.subarray(24,64));
  const record = {iv:header.subarray(64,headerSize), data:buffer.slice(headerSize)};
  return (await unseal(key, 'backup', 'recovery', 1, record)).state;
}
