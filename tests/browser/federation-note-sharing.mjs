// Real application servers, independent encrypted stores and the production mTLS protocol.
// After npm run build: DRG_PYTHON=.venv/bin/python node tests/browser/federation-note-sharing.mjs
import {chromium, webkit, expect} from '@playwright/test';
import {spawn} from 'node:child_process';
import {createHmac, randomBytes} from 'node:crypto';
import {mkdtemp, rm} from 'node:fs/promises';
import {createServer} from 'node:net';
import {tmpdir} from 'node:os';
import {setTimeout as delay} from 'node:timers/promises';
import {fileURLToPath} from 'node:url';
import {appSection} from './notes-ui.js';

function totp(secret) {
  let bits = '';
  for (const c of secret) bits += 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(c).toString(2).padStart(5, '0');
  const key = Buffer.from(bits.match(/.{8}/g).map(byte => parseInt(byte, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
  const hash = createHmac('sha1', key).update(counter).digest();
  return String((hash.readUInt32BE(hash.at(-1) & 15) & 0x7fffffff) % 1000000).padStart(6, '0');
}

async function ports() {
  const sockets = Array.from({length: 4}, () => createServer());
  try {
    for (const socket of sockets) {
      await new Promise((resolve, reject) => {
        socket.once('error', reject);
        socket.listen(0, '127.0.0.1', resolve);
      });
    }
    return sockets.map(socket => socket.address().port);
  } finally {
    await Promise.all(sockets.filter(socket => socket.listening).map(socket => new Promise(resolve => socket.close(resolve))));
  }
}

function server(root, name, port, tls, peer) {
  const origin = 'http://127.0.0.1:' + port;
  const token = randomBytes(32).toString('hex');
  const child = spawn(process.env.DRG_PYTHON || '.venv/bin/python', [
    '-B', '-m', 'gunicorn', '--no-control-socket', '--config', 'gunicorn.conf.py', '--bind', '127.0.0.1:' + port,
    'tests.browser.federation_note_server:create_app()',
  ], {
    env: {
      PATH: process.env.PATH, HOME: process.env.HOME, PYTHON_DOTENV_DISABLED: '1',
      GUNICORN_WORKERS: '1', GUNICORN_THREADS: '8', DATA_DIR: root + '/' + name, DATABASE_URL: '',
      DATA_ENCRYPTION_ENABLED: 'true', DATA_ENCRYPTION_KEY: randomBytes(32).toString('base64url') + '=',
      APP_SECRET: randomBytes(48).toString('hex'), SETUP_TOKEN: token, PUBLIC_URL: origin,
      FEDERATION_PUBLIC_URL: 'https://' + name + '.example:' + tls, FEDERATION_BIND_PORT: String(tls),
      DRG_TEST_NOTE_PEER: peer, WEB_PUSH_ENABLED: 'false', CALL_STUN_URLS: '', CALL_TURN_URLS: '',
    },
    stdio: ['ignore', 'ignore', 'pipe'],
  });
  let logs = '', failed;
  child.stderr.on('data', data => { logs = (logs + data).slice(-2000); });
  const exited = new Promise(resolve => {
    child.once('error', error => { failed = error; resolve(); });
    child.once('exit', resolve);
  });
  return {
    origin, token,
    async ready() {
      for (let i = 0; i < 150; i++) {
        if (failed || child.exitCode !== null) throw failed || Error(logs);
        if (await fetch(origin + '/api/health', {signal: AbortSignal.timeout(700)}).then(r => r.ok, () => false)) return;
        await delay(100);
      }
      throw Error('Disposable server failed to start. ' + logs);
    },
    async stop() { if (child.pid && child.exitCode === null) child.kill(); await exited; },
  };
}

async function account(browser, node, login, errors, invite) {
  const context = await browser.newContext({locale: 'ru-RU', baseURL: node.origin, viewport: {width: 1280, height: 900}});
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  page.on('pageerror', error => errors.push(error.message));
  let csrf = '';
  async function api(path, method = 'GET', data) {
    const r = await context.request.fetch('/api' + path, {method, data, headers: {Origin: node.origin, 'X-CSRF-Token': csrf}});
    if (!r.ok()) throw Error(path + ' returned HTTP ' + r.status() + ' ' + (await r.text()).slice(0, 200));
    const value = await r.json();
    if (value.csrf) csrf = value.csrf;
    return value;
  }
  const password = 'Test-only-' + randomBytes(16).toString('hex') + '-1!';
  if (invite) await api('/register', 'POST', {login, password, invite});
  else await api('/setup', 'POST', {login, password, token: node.token});
  const {secret} = await api('/2fa/enroll', 'POST', {password});
  await api('/2fa/confirm', 'POST', {code: totp(secret)});
  await api('/2fa/activate', 'POST', {saved_recovery_codes: true});
  if (!invite) {
    await api('/admin/access/unlock', 'POST', {password});
    await api('/admin/federation/enable', 'POST', {enabled: true});
  }
  return {page, api, login, context};
}

export async function exchangeCards(alice, bob) {
  async function card(page) {
    await page.locator('[data-own-contact]').click();
    await expect(page.locator('[data-contact-card]')).toBeVisible();
    const value = await page.locator('[data-contact-card]').inputValue();
    await page.getByRole('dialog').locator('.modal-close').click();
    return value;
  }
  async function accept(page, value) {
    await page.locator('[data-add-contact]').click();
    await page.locator('[data-contact-import] textarea').fill(value);
    await page.locator('[data-check-contact]').click();
    await expect(page.locator('[data-contact-preview]')).toBeVisible();
    await page.locator('[name=verified]').check();
    await page.locator('[data-confirm-contact]').click();
    await expect(page.locator('[data-contact-import]')).toHaveCount(0);
    await expect(page.locator('[data-federation-person]')).toHaveCount(1);
  }
  const aliceCard = await card(alice), bobCard = await card(bob);
  await accept(alice, bobCard);
  await accept(bob, aliceCard);
}

export async function befriendPeers(alice, bob) {
  await alice.locator('[data-federation-invite]').click();
  await expect(alice.locator('[data-federation-person]')).toContainText('Приглашение отправлено');
  await bob.locator('#refresh-social').click();
  await bob.locator('[data-federation-accept]').click();
  await expect(bob.locator('[data-federation-person]')).toContainText('В друзьях');
  await alice.locator('#refresh-social').click();
  await expect(alice.locator('[data-federation-person]')).toContainText('В друзьях');
}

export async function shareWithExternalFriend(page, role, localLogin) {
  await expect(page.locator('#page-title')).toBeEnabled();
  await page.locator('#share-page').click();
  const panel = page.locator('.note-access-popover');
  const external = panel.locator('.note-access-member[data-external]');
  const capture = async stage => {
    if (localLogin) await panel.screenshot({path: 'artifacts/federation-note-sharing-' + stage + '-' + page.context().browser().browserType().name() + '.png'});
  };
  let action;
  if (role === 'editor') {
    const form = panel.locator('form.note-access-invite');
    await form.locator('summary').click();
    const option = form.locator('label[data-external]');
    if (localLogin) {
      await expect(form.locator('[name=friend]')).toHaveCount(2);
      await expect(option).toContainText('@' + localLogin);
      await expect(option).toContainText('bob.example:');
      await form.locator('[name=friend][value="' + localLogin + '"]').check();
      await expect(form.locator('option[value=commenter]')).toBeEnabled();
    }
    await option.locator('[name=friend]').check();
    await expect(form.locator('option[value=commenter]')).toBeDisabled();
    await form.locator('[name=role]').selectOption(role);
    await capture('before');
    action = form.locator('button[type=submit]');
  } else {
    await external.locator('[data-access-role]').click();
    await expect(page.locator('[data-set-role=commenter]')).toHaveCount(0);
    action = page.locator(role === 'none' ? '[data-remove-access]' : '[data-set-role=viewer]');
  }
  const [response] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname === '/api/federation/grants' && r.request().method() === 'POST'),
    action.click(),
  ]);
  expect(response.ok()).toBe(true);
  expect((await response.json()).role).toBe(role);
  await expect(panel.locator('[data-access-publish]')).toBeEnabled();
  await expect(panel.locator('.note-access-error')).toBeEmpty();
  await capture('after');
  if (role === 'none') await expect(external).toHaveCount(0);
  else {
    await external.locator('[data-access-role]').click();
    await expect(page.locator('[data-set-role=' + role + ']')).toHaveAttribute('aria-checked', 'true');
    await page.keyboard.press('Escape');
  }
  await panel.locator('.modal-close').click();
}

async function checkSharing(owner, local, remote) {
  const note = await owner.api('/notes', 'POST', {
    title: 'Общая страница', blocks: [{id: 'federation_text', type: 'paragraph', content: 'Начальная запись'}],
  });
  const child = await owner.api('/notes', 'POST', {title: 'Дочерняя страница', parent_id: note.id});
  const other = await owner.api('/notes', 'POST', {title: 'Отдельная личная страница'});
  const localNotes = async () => (await local.api('/notes')).map(row => row.id);
  const tree = (page, section) => page.locator('[data-sidebar-section=' + section + '] [data-open-page="' + note.id + '"]');
  expect(await localNotes()).not.toContain(note.id);
  const block = page => page.locator('[data-id=federation_text] .bn-inline-content').first();
  await owner.page.goto('/page/' + note.id);
  await expect(block(owner.page)).toContainText('Начальная запись', {timeout: 15000});
  await expect(tree(owner.page, 'private')).toBeVisible();
  await shareWithExternalFriend(owner.page, 'editor', local.login);
  await expect(tree(owner.page, 'shared')).toContainText('Вы поделились');
  await expect(tree(owner.page, 'private')).toHaveCount(0);
  const granted = await localNotes();
  expect(granted).toEqual(expect.arrayContaining([note.id, child.id]));
  expect(granted).not.toContain(other.id);
  await local.page.goto('/page/' + note.id);
  await expect(block(local.page)).toContainText('Начальная запись', {timeout: 15000});
  await expect(tree(local.page, 'shared')).toContainText(owner.login);
  await expect(local.page.locator('#page-title')).toBeEnabled();
  await appSection(remote.page, 'Заметки');
  // Fail only the first catalog call. The retry must go through both live servers.
  const send = '**/api/federation/send';
  const unavailable = route => route.request().postDataJSON().intent?.operation === 'catalog'
    ? route.fulfill({status: 503, json: {detail: 'Catalog unavailable'}})
    : route.continue();
  await remote.page.route(send, unavailable);
  await remote.page.locator('[data-sidebar-section=shared] [data-remote-contact]').click();
  await expect(remote.page.locator('[data-remote-catalog] [data-retry-remote]')).toBeVisible();
  await remote.page.unroute(send, unavailable);
  await remote.page.locator('[data-retry-remote]').click();
  const remoteNote = id => remote.page.locator('[data-remote-note="' + id + '"]');
  await expect(remoteNote(child.id)).toBeVisible();
  await expect(remoteNote(other.id)).toHaveCount(0);
  await remoteNote(note.id).click();
  await expect(block(remote.page)).toContainText('Начальная запись', {timeout: 15000});
  await expect(remote.page.locator('#share-page')).toBeHidden();
  console.log('PASS: invited both namesakes together, nested page inherited, unrelated note private.');

  for (const [page, text] of [[remote.page, 'REMOTE_EDIT'], [owner.page, 'OWNER_EDIT'], [local.page, 'LOCAL_EDIT']]) {
    await block(page).click();
    await page.keyboard.press(process.platform === 'darwin' ? 'Meta+ArrowRight' : 'End');
    await page.keyboard.type(' ' + text, {delay: 5});
    for (const user of [owner, local, remote]) await expect(block(user.page)).toContainText(text, {timeout: 15000});
  }
  const saved = await owner.api('/notes/' + note.id);
  expect(saved.space_id).toBeNull();
  for (const text of ['REMOTE_EDIT', 'OWNER_EDIT', 'LOCAL_EDIT']) expect(saved.body).toContain(text);
  console.log('PASS: three browser editors converge, content persisted with original owner.');

  // A publication and a direct invitation have independent lifecycles.
  expect(await owner.api('/notes/' + note.id + '/shares')).toEqual([]);
  await owner.page.locator('#share-page').click();
  const panel = owner.page.locator('.note-access-popover');
  await panel.locator('[data-access-publish]').click();
  await panel.locator('#share-form [name=mode]').selectOption('public');
  await expect(panel.locator('#share-form [name=permission]')).toHaveValue('view');
  await panel.locator('#share-form [type=submit]').click();
  const url = await panel.locator('#share-url').inputValue();
  await panel.locator('.modal-close').click();

  await shareWithExternalFriend(owner.page, 'viewer');
  await remote.page.locator('[data-refresh-remote]').click();
  await remoteNote(note.id).click();
  await expect(remote.page.locator('#page-title')).toBeDisabled();
  await expect(remote.page.locator('.tiptap')).toHaveAttribute('contenteditable', 'false');
  await shareWithExternalFriend(owner.page, 'none');
  await expect(remote.page.locator('[data-remote-access-lost]')).toBeVisible({timeout: 15000});
  await remote.page.locator('[data-refresh-remote]').click();
  await expect(remote.page.locator('[data-remote-catalog]')).toContainText(/доступ/i);
  await expect(remote.page.locator('[data-remote-note]')).toHaveCount(0);
  expect(await localNotes()).toEqual(expect.arrayContaining([note.id, child.id]));
  await expect(local.page.locator('#page-title')).toBeEnabled();
  console.log('PASS: external viewer, revocation on an open page and subtree, independent local access.');

  const guest = await owner.context.browser().newPage({locale: 'ru-RU'});
  await guest.goto(url);
  await expect(guest.locator('.markdown')).toContainText('LOCAL_EDIT');
  await owner.page.locator('#share-page').click();
  await panel.locator('[data-access-publish]').click();
  await panel.locator('[data-revoke]').click();
  await expect(panel.locator('[data-revoke]')).toHaveCount(0);
  await guest.reload();
  await expect(guest.getByRole('heading', {name: 'Страница недоступна'})).toBeVisible();
  await panel.locator('[data-access-people]').click();
  const user = await local.api('/me');
  await panel.locator('[data-access-role="' + user.id + '"]').click();
  await owner.page.locator('[data-remove-access]').click();
  await expect(panel.locator('[data-access-role="' + user.id + '"]')).toHaveCount(0);
  for (const id of [note.id, child.id]) expect((await local.context.request.get('/api/notes/' + id)).status()).toBe(404);
  const root = (await owner.api('/notes?catalog=true')).find(item => item.id === note.id);
  expect(root.shared_personal).toBeFalsy();
  await panel.locator('.modal-close').click();
  await expect(tree(owner.page, 'private')).toBeVisible();
  await expect(tree(owner.page, 'shared')).toHaveCount(0);
  console.log('PASS: independent publication and local membership removed, direct access closed.');

  // The same chooser must grant only the selected account when logins collide.
  const db = await owner.api('/databases', 'POST', {title: 'База внешнего друга'});
  await owner.page.goto('/page/' + db.id);
  await expect(owner.page.locator('.note-database')).toBeVisible({timeout: 15000});
  await shareWithExternalFriend(owner.page, 'editor');
  await expect(owner.page.locator('[data-sidebar-section=shared] [data-open-page="' + db.id + '"]')).toContainText('Вы поделились');
  expect(await localNotes()).not.toContain(db.id);
  await remote.page.locator('[data-refresh-remote]').click();
  await remoteNote(db.id).click();
  await expect(remote.page.locator('.note-database #db-add')).toBeVisible({timeout: 15000});
  await shareWithExternalFriend(owner.page, 'none');
  await expect(remote.page.locator('[data-remote-access-lost]')).toBeVisible({timeout: 15000});
  console.log('PASS: shared a database only with the external namesake, revoked it while open.');
}

async function run() {
  const [a, b, tlsA, tlsB] = await ports();
  const root = await mkdtemp(tmpdir() + '/drg-note-sharing-');
  const nodes = [], errors = [];
  let browser;
  try {
    nodes.push(server(root, 'alice', a, tlsA, 'https://bob.example:' + tlsB));
    nodes.push(server(root, 'bob', b, tlsB, 'https://alice.example:' + tlsA));
    await Promise.all(nodes.map(node => node.ready()));
    browser = await (process.env.DRG_BROWSER_ENGINE === 'webkit' ? webkit : chromium).launch();
    const owner = await account(browser, nodes[0], 'alice', errors);
    const remote = await account(browser, nodes[1], 'neighbor', errors);
    const invitation = await owner.api('/invites', 'POST', {login: remote.login});
    const local = await account(browser, nodes[0], remote.login, errors, invitation.url.split('/').at(-1));
    const request = await owner.api('/social/friends', 'POST', {login: local.login});
    await local.api('/social/requests/' + request.id + '/accept', 'POST');
    for (const {page} of [owner, remote]) {
      await page.goto('/');
      await appSection(page, 'Люди и группы');
    }
    await exchangeCards(owner.page, remote.page);
    await befriendPeers(owner.page, remote.page);
    console.log('PASS: independent encrypted sites, same-login local and remote friends, confirmed mTLS contact exchange.');
    await checkSharing(owner, local, remote);
    expect(errors).toEqual([]);
  } finally {
    await browser?.close();
    await Promise.all(nodes.map(node => node.stop()));
    await rm(root, {recursive: true, force: true});
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) await run();
