import {createHmac} from 'node:crypto';
import {expect, test} from './installed-test.mjs';
import {appSection, openAdminAccount} from './notes-ui.js';

const origin = 'http://127.0.0.1:8001';
const password = 'Synthetic-password-123!';
let previousKey;
test.beforeAll(() => {
  previousKey = process.env.OPENAI_API_KEY;
  process.env.OPENAI_API_KEY = 'synthetic-notes-assistant-status-test';
});
test.afterAll(() => {
  if (previousKey === undefined) delete process.env.OPENAI_API_KEY;
  else process.env.OPENAI_API_KEY = previousKey;
});

function totp(secret) {
  const bits = [...secret].map(ch => 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(ch).toString(2).padStart(5, '0')).join('');
  const key = Buffer.from(bits.match(/.{8}/g).map(byte => parseInt(byte, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
  const digest = createHmac('sha1', key).update(counter).digest();
  return String((digest.readUInt32BE(digest.at(-1) & 15) & 0x7fffffff) % 1000000).padStart(6, '0');
}

function requestAs(page) {
  let csrf = '';
  return async (path, method = 'GET', data) => {
    const response = await page.request.fetch(origin + '/api' + path, {method, data, headers: {Origin: origin, 'X-CSRF-Token': csrf}});
    expect(response.ok(), method + ' ' + path + ' · HTTP ' + response.status()).toBe(true);
    const body = await response.json();
    csrf = body.csrf ?? csrf;
    return body;
  };
}

test('one account keeps its assistant access after reload and loses it after revocation', async ({page, browser}) => {
  const api = requestAs(page);
  await api('/setup', 'POST', {login: 'preview-owner', password, token: 'browser-test-setup-key'});
  const {secret} = await api('/2fa/enroll', 'POST', {password});
  await api('/2fa/confirm', 'POST', {code: totp(secret)});
  await api('/2fa/activate', 'POST', {saved_recovery_codes: true});
  await api('/admin/access/unlock', 'POST', {password});
  const first = await api('/admin/users', 'POST', {login: 'anna', password, display_name: 'Анна Волкова'});
  const second = await api('/admin/users', 'POST', {login: 'max', password, display_name: 'Максим Орлов'});
  await page.goto(origin);
  await appSection(page, 'Управление');
  await expect(page.locator('[data-preference-key="notes-assistant"]')).toHaveCount(0);

  async function assistantFor(user) {
    const dialog = await openAdminAccount(page, user.id);
    const control = dialog.getByRole('switch', {name: 'ИИ-помощник заметок'});
    await expect(control).toBeEnabled();
    return {dialog, control};
  }
  async function openPersonalNote(login) {
    const member = await browser.newPage({locale: 'ru-RU'});
    const request = requestAs(member);
    await request('/login', 'POST', {login, password});
    const note = await request('/notes', 'POST', {title: 'Тестовая заметка'});
    await member.goto(origin + '/page/' + note.id);
    await expect(member.locator('#page-actions')).toBeVisible();
    return {member, request};
  }

  const accounts = [];
  try {
    const anna = await openPersonalNote(first.login);
    accounts.push(anna.member);
    const max = await openPersonalNote(second.login);
    accounts.push(max.member);
    await expect(anna.member.locator('#note-ai')).toHaveCount(0);
    await expect(max.member.locator('#note-ai')).toHaveCount(0);

    let panel = await assistantFor(first);
    await expect(panel.control).toHaveAttribute('aria-checked', 'false');
    await panel.control.click();
    await expect(panel.control).toHaveAttribute('aria-checked', 'true');
    await panel.dialog.locator('.modal-close').click();
    panel = await assistantFor(second);
    await expect(panel.control).toHaveAttribute('aria-checked', 'false');
    await panel.dialog.locator('.modal-close').click();
    await anna.member.reload();
    await expect(anna.member.locator('#note-ai')).toBeVisible();
    expect(await max.request('/notes-assistant')).toEqual({enabled: false});

    await page.reload();
    await appSection(page, 'Управление');
    panel = await assistantFor(first);
    await expect(panel.control).toHaveAttribute('aria-checked', 'true');
    await panel.control.click();
    await expect(panel.control).toHaveAttribute('aria-checked', 'false');
    await anna.member.reload();
    await expect(anna.member.locator('#page-actions')).toBeVisible();
    await expect(anna.member.locator('#note-ai')).toHaveCount(0);
    expect(await anna.request('/notes-assistant')).toEqual({enabled: false});
  } finally {
    await Promise.all(accounts.map(member => member.close()));
  }
});
