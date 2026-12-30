// Run after "npm run build". No real notes, accounts or network credentials.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {createServer} from 'node:http';
import {chromium, firefox, webkit} from 'playwright';

const engine = {chromium, firefox, webkit}[process.env.DRG_BROWSER_ENGINE || 'chromium'];
const {offline} = JSON.parse(await readFile('app/static/asset-manifest.json', 'utf8'));
const path = '/assets/' + offline.name;
const packageBody = await readFile('app/static' + path);
let worker = await readFile('app/static/push-sw.js');
const module = await readFile('web/core/offline-shell.js');
const packageRequests = [];
let status = 200, corrupt = false;
const server = createServer((request, response) => {
  const send = (type, data, code=200) => response.writeHead(code, {'Content-Type': type}).end(data);
  if (request.url === '/push-sw.js') return send('text/javascript', worker);
  if (request.url === '/activate.js') return send('text/javascript', module);
  if (request.url === path) {
    packageRequests.push(request.headers);
    response.setHeader('Cache-Control', 'public, max-age=31536000, immutable');
    return send('text/html', corrupt ? 'changed' : packageBody);
  }
  if (request.url === '/offline-notes') return send('text/plain', 'Missing', 404);
  if (request.url === '/' || request.url.startsWith('/page/')) {
    if (status === 0) return request.socket.destroy();
    response.setHeader('Cache-Control', 'no-store');
    response.setHeader('Set-Cookie', 'user=private; HttpOnly; SameSite=Lax');
    return send('text/html', '<main>online workspace</main>', status);
  }
  return send('text/plain', 'Missing', 404);
});
const browser = await engine.launch();
try {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = 'http://127.0.0.1:' + server.address().port;
  const context = await browser.newContext({baseURL: origin});
  const page = await context.newPage();
  const enable = () => page.evaluate(async () => (await import('/activate.js')).activateOfflineShell());
  const entries = () => page.evaluate(async () => {
    const list = [];
    for (const name of await caches.keys()) {
      const cache = await caches.open(name);
      for (const request of await cache.keys()) list.push(request.url);
    }
    return list;
  });
  await page.goto('/');
  await page.evaluate(async () => {
    await navigator.serviceWorker.register('/push-sw.js', {scope:'/'});
    await navigator.serviceWorker.ready;
  });
  assert.deepEqual(await entries(), [], 'push alone does not enable notes');
  assert.equal(packageRequests.length, 0);
  corrupt = true;
  await assert.rejects(enable());
  assert.deepEqual(await entries(), [], 'unverified bytes never enter the cache');
  corrupt = false;
  await enable();
  await enable();
  assert.equal(packageRequests.length, 2, 'verified package reused');
  assert.ok(packageRequests.every(headers => !headers.cookie && !headers.authorization && !headers.referer));
  assert.deepEqual(await entries(), [origin + path]);
  // A new worker must prune obsolete packages even with multiple clients.
  const second = await context.newPage();
  await second.goto('/');
  await page.evaluate(async () => {
    window.previousWorker = (await navigator.serviceWorker.ready).active;
    const cache = await caches.open('drg-offline-shell-v1');
    await cache.put('/assets/offline-previous.html', new Response('previous'));
  });
  worker = Buffer.concat([worker, Buffer.from('\n// worker update')]);
  await page.evaluate(async () => { await (await navigator.serviceWorker.ready).update(); });
  await page.waitForFunction(() => navigator.serviceWorker.controller?.state === 'activated'
    && navigator.serviceWorker.controller !== window.previousWorker, null, {timeout: 10000});
  assert.deepEqual(await entries(), [origin + path], 'obsolete packages pruned after claiming clients');
  assert.deepEqual(await (await second.goto('/offline-notes')).body(), packageBody);
  await second.close();
  for (status of [200, 401, 403, 423, 503]) {
    const reply = await page.goto('/page/abc_123');
    assert.equal(reply.status(), status);
    assert.equal(await page.locator('main').textContent(), 'online workspace');
  }
  for (const target of ['/offline-notes', '/', '/page/abc_123']) {
    status = target === '/offline-notes' ? 200 : 0;
    const reply = await page.goto(target);
    assert.equal(reply.status(), 200);
    assert.equal(reply.headers()['content-security-policy'], offline.policy);
    assert.deepEqual(await reply.body(), packageBody);
    await page.locator('.of-box').waitFor({state:'visible', timeout:5000});
    assert.deepEqual(await entries(), [origin + path]);
  }
  status = 200;
  await page.goto('/');
  await page.evaluate(async () => {
    const other = await caches.open('other-app');
    await other.put('/other', new Response('unrelated'));
    await (await import('/activate.js')).deactivateOfflineShell();
    if (!(await navigator.serviceWorker.getRegistration('/'))?.active) throw new Error('Push worker removed');
  });
  assert.deepEqual(await entries(), [origin + '/other']);
  assert.equal((await page.goto('/offline-notes')).status(), 404);
  console.log('Offline shell passed:', engine.name());
} finally {
  await browser.close();
  server.close();
}
