// Exercise the real network client and encrypted outbox against synthetic
// responses, including the two different ways an HTTP response can be lost.
import {chromium, firefox, webkit, expect} from '@playwright/test';
import {build} from 'esbuild';

const engine = process.env.DRG_BROWSER_ENGINE || 'chromium';
const bundle = await build({
  stdin:{contents:`export * from './web/core/offline-vault.js';
    export * from './web/core/offline-sync.js';`, resolveDir:process.cwd()},
  format:'iife', globalName:'Offline', bundle:true, write:false,
});
const device = {account_id:'owner', device_id:'browser', installation:'server', generation:'first'};
const identity = {...device, server_time:100000, valid_until:186400};
const notes = new Map(), receipts = new Map();
const calls = [];
let fault, whileWriting;
let sequence = 200000;
function seed(count) {
  notes.clear();
  for (let i = 1; i <= count; i++) {
    const id = 'page' + String(i).padStart(3,'0');
    notes.set(id, {id, title:'Title ' + id, body:'Body ' + id, version:1, updated:i});
  }
}
async function respond(route) {
  const request = route.request();
  const action = new URL(request.url()).pathname.split('/').pop();
  const args = request.postDataJSON();
  calls.push({action, args});
  const ok = json => route.fulfill({json});
  const fail = status => route.fulfill({status, json:{code:'simulated'}});
  if (action === 'identity') return ok(identity);
  if (action === 'sync') {
    const known = args.known || [];
    const checked = known.filter(id => notes.has(id)).map(id => notes.get(id));
    const revoked = known.filter(id => !notes.has(id));
    const sorted = [...notes.values()].sort((a,b) => b.updated - a.updated || a.id.localeCompare(b.id));
    if (fault === 'empty-batch') {
      fault = null;
      return ok({...identity, checked, revoked, notes:[], cursor:'0'});
    }
    const offset = Number(args.cursor || 0);
    if (fault === 'second-page' && offset) { fault = null; return route.abort(); }
    const end = offset + 13;
    return ok({...identity, checked, revoked, notes:args.check_only ? [] : sorted.slice(offset, end),
      cursor:!args.check_only && end < sorted.length ? String(end) : null});
  }
  if (action === 'receipt') return ok({receipt:receipts.get(args.operation_id) || null});
  if (action !== 'apply') return fail(400);
  if (fault === 'before-commit') { fault = null; return route.abort(); }
  if (receipts.has(args.operation_id)) return ok(receipts.get(args.operation_id));
  const id = args.note_id || ('new' + sequence);
  const previous = notes.get(id);
  if (args.note_id && !previous) return fail(404);
  if (fault === 'newer-version' && previous) {
    fault = null;
    Object.assign(previous, {version:previous.version + 1, body:'Changed during submission', updated:++sequence});
  }
  if (previous && previous.version !== args.version) return fail(409);
  const note = {id, title:args.title, body:args.body, version:(previous?.version || 0) + 1,
    updated:++sequence, operation_id:previous?.operation_id || args.operation_id};
  const receipt = {operation_id:args.operation_id, note_id:id, version:note.version, updated:note.updated};
  notes.set(id, note);
  receipts.set(args.operation_id, receipt);
  if (fault === 'after-commit') { fault = null; return route.abort(); }
  if (whileWriting) {
    const hook = whileWriting;
    whileWriting = null;
    await hook();
  }
  return ok(receipt);
}
const writes = () => calls.filter(c => c.action === 'apply').map(c => c.args);
const browser = await ({chromium, firefox, webkit})[engine].launch();
try {
  const page = await browser.newPage();
  await page.route('**/*', route => route.request().url().startsWith('https://vault-cases.test/api/offline/')
    ? respond(route) : route.fulfill({contentType:'text/html', body:'<!doctype html><title>Test</title>'}));
  async function start(data) {
    await page.goto('https://vault-cases.test/');
    await page.addScriptTag({content:bundle.outputFiles[0].text});
    await page.evaluate(async data => {
      const phrase = 'only for isolated browser tests';
      window.vault = data ? await Offline.createVault(phrase, Offline.initialState(data)) : await Offline.unlockVault(phrase);
      window.sync = () => Offline.syncVault(vault);
      window.errorCode = promise => promise.then(() => 'success', error => error.code || error.name);
      window.create = text => vault.update(state => Offline.draft(state, {title:text, body:text}));
      window.change = (key, body, rev) => vault.update(state => {
        const item = state.items.find(i => i.key === key);
        Offline.edit(state, key, rev ?? item.rev, {title:item.title, body});
      });
    }, data);
  }
  await start(identity);
  const sync = () => page.evaluate(() => sync());
  const read = () => page.evaluate(() => vault.read());
  const change = (key, body, rev) => page.evaluate(args => change(...args), [key,body,rev]);
  const lose = async when => {
    fault = when;
    expect(await page.evaluate(() => errorCode(sync()))).not.toBe('success');
    expect(fault).toBeNull();
  };

  // The first complete batch survives a failed second request and a cold start.
  seed(30);
  await lose('second-page');
  await start();
  expect((await read()).items.map(i=>i.id)).toEqual([...notes.keys()].reverse().slice(0,13));
  expect((await read()).partial).toBe(true);

  // Fill the cache in batches, choose recent pages, and free one clean slot for a draft.
  for (const count of [0,49,50,51,63]) {
    seed(count);
    if (count === 49) fault = 'empty-batch';
    const state = await sync();
    expect(state.items.map(i => i.id)).toEqual([...notes.keys()].reverse().slice(0,50));
    expect(state.more).toBe(count > 50);
  }
  const first = (await page.evaluate(() => create('Draft before commit'))).items[0];
  await lose('second-page');
  let state = await read();
  expect(state.partial).toBe(true);
  expect(state.items.length).toBe(50);
  expect(state.items[0].key).toBe(first.key);
  expect(state.items.some(i => i.id === 'page014')).toBe(false);
  expect(writes()).toHaveLength(0);

  // No server commit: issue exactly the same request after checking the receipt.
  await lose('before-commit');
  const op = writes()[0];
  await start(); // Reopen without any in-memory queue or sender state.
  expect((await read()).items.find(i => i.key === first.key).flight.operation_id).toBe(op.operation_id);
  state = await sync();
  expect(writes()).toEqual([op,op]);
  expect(calls.some(c => c.action === 'receipt' && c.args.operation_id === op.operation_id)).toBe(true);
  expect(notes.size).toBe(64);
  expect(state.items.find(i => i.key === first.key).dirty).toBe(false);

  // Successful commit with lost response: map the temporary identity onto the
  // server ID and preserve a later edit instead of creating a duplicate.
  const second = (await page.evaluate(() => create('Draft after commit'))).items[0];
  await lose('after-commit');
  const createOp = writes().at(-1);
  const id = receipts.get(createOp.operation_id).note_id;
  await start();
  await change(second.key, 'Additional work after disconnect');
  state = await sync();
  expect(notes.size).toBe(65);
  expect(writes().filter(w => w.operation_id === createOp.operation_id)).toHaveLength(1);
  expect(writes().at(-1)).toMatchObject({note_id:id, version:1, body:'Additional work after disconnect'});
  expect(state.items.filter(i => i.id === id)).toHaveLength(1);
  expect(state.items.find(i => i.id === id)).toMatchObject({key:second.key, version:2, dirty:false});

  // A new keystroke arrives while the previous revision is in flight.
  await change(second.key, 'Older edit');
  whileWriting = () => change(second.key, 'Newest edit');
  state = await sync();
  expect(notes.get(id).body).toBe('Older edit');
  expect(state.items.find(i => i.id === id)).toMatchObject({body:'Newest edit', dirty:true, version:3});
  state = await sync();
  expect(notes.get(id)).toMatchObject({body:'Newest edit', version:4});
  expect(state.items.find(i => i.id === id).dirty).toBe(false);

  // Two writers changed the same page. Its pending edit is never submitted
  // over the server version, but unrelated drafts continue to synchronize.
  await change(second.key, 'Local version');
  Object.assign(notes.get(id), {version:5, body:'Remote version', updated:++sequence});
  await page.evaluate(() => create('Independent draft'));
  const before = writes().length;
  state = await sync();
  expect(writes()).toHaveLength(before + 1);
  expect(writes().at(-1).title).toBe('Independent draft');
  const conflicted = state.items.find(i => i.id === id);
  expect(conflicted).toMatchObject({body:'Local version', conflict:{body:'Remote version',version:5}});
  await page.evaluate(item => vault.update(state => {
    Offline.resolve(state,item.key,item.rev,item.conflict.version,'merge',{title:item.title,body:'Reviewed text'});
  }), conflicted);
  state = await sync();
  expect(notes.get(id)).toMatchObject({body:'Reviewed text', version:6});
  expect(state.items.find(i => i.id === id).conflict).toBeUndefined();

  // The earlier permission check is no substitute for the version check in
  // the write transaction. A 409 must retrieve the new version for comparison.
  await change(second.key, 'Racing local edit');
  fault = 'newer-version';
  state = await sync();
  const racing = state.items.find(i => i.id === id);
  expect(racing).toMatchObject({body:'Racing local edit', conflict:{body:'Changed during submission', version:7}});
  await page.evaluate(item => vault.update(state => {
    Offline.resolve(state,item.key,item.rev,item.conflict.version,'remote');
  }), racing);
  expect((await read()).items.find(i => i.id === id)).toMatchObject({body:'Changed during submission', dirty:false});

  // A changed owner/installation/generation must prevent all outgoing work.
  await change(second.key, 'Private change');
  const requests = calls.length;
  for (const field of ['account_id','installation','generation']) {
    identity[field] = 'different';
    expect(await page.evaluate(() => errorCode(sync()))).toBe('account');
    identity[field] = device[field];
  }
  expect(calls.slice(requests).map(c => c.action)).toEqual(['identity','identity','identity']);

  // Explicit denial removes clean text and quarantines unconfirmed edits.
  const clean = state.items.find(i => i.id !== id && !i.dirty);
  notes.delete(clean.id);
  notes.delete(id);
  const applied = writes().length;
  state = await sync();
  expect(state.items.find(i => i.id === clean.id)).toBeUndefined();
  expect(state.items.find(i => i.id === id)).toMatchObject({revoked:true, body:'Private change'});
  expect(await page.evaluate(() => Offline.exportEdits(vault))).toMatchObject({edits:[]});
  expect(writes()).toHaveLength(applied);

  // Last available slots are protected if every page is still pending.
  await page.evaluate(() => vault.update(state => {
    for (const item of state.items) if (!item.revoked)
      Offline.edit(state,item.key,item.rev,{title:item.title,body:'Waiting to send'});
  }));
  const prior = await read();
  expect(prior.items.length).toBe(50);
  expect(await page.evaluate(() => errorCode(create('No room')))).toBe('full');
  expect(await read()).toEqual(prior);
  await page.evaluate(() => Offline.deleteVault(vault));
  console.log(engine, 'offline synchronization passed');
} finally { await browser.close(); }
