import {createHmac} from 'node:crypto';
import {test, expect} from './installed-test.mjs';
import {appSection, openAdminAccount} from './notes-ui.js';

const origin = 'http://127.0.0.1:8001';
const gib = 1024 ** 3;

function currentCode(secret) {
  const bits = Array.from(secret, character => 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(character).toString(2).padStart(5, '0')).join('');
  const key = Buffer.from(bits.match(/.{8}/g).map(byte => parseInt(byte, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
  const hash = createHmac('sha1', key).update(counter).digest();
  return String((hash.readUInt32BE(hash.at(-1) & 15) & 0x7fffffff) % 1000000).padStart(6, '0');
}

test('admin can enter a quota and clear it for unlimited storage', async ({page}) => {
  const password = 'Fixture-password-123';
  let csrf = '';
  async function api(path, method = 'GET', data) {
    const response = await page.request.fetch(origin + '/api' + path, {method, data, headers: {Origin: origin, 'X-CSRF-Token': csrf}});
    expect(response.ok(), method + ' ' + path + ' · HTTP ' + response.status()).toBe(true);
    const body = await response.json();
    csrf = body.csrf ?? csrf;
    return body;
  }
  await api('/setup', 'POST', {login: 'reviewowner', password, token: 'browser-test-setup-key'});
  const {secret} = await api('/2fa/enroll', 'POST', {password});
  await api('/2fa/confirm', 'POST', {code: currentCode(secret)});
  await api('/2fa/activate', 'POST', {saved_recovery_codes: true});
  await api('/admin/access/unlock', 'POST', {password});
  const member = await api('/admin/users', 'POST', {login: 'quota-fixture', password});
  await api('/admin/users/' + member.id + '/quota', 'PUT', {limit_bytes: null});
  const limits = () => api('/admin/users').then(data => data.users.find(user => user.id === member.id).quota.limit_bytes);
  const row = page.locator(`[data-admin-user="${member.id}"]`);
  const quota = page.locator('[data-quota-form]');
  const amount = quota.getByLabel('Лимит, ГБ', {exact: true});
  const status = quota.getByRole('status');
  const submit = quota.getByRole('button', {name: 'Сохранить квоту'});
  const openQuota = async () => {
    const details = await openAdminAccount(page, member.id);
    await details.getByRole('button', {name: 'Изменить квоту'}).click();
  };
  await page.goto(origin);
  await appSection(page, 'Управление');
  await openQuota();
  await expect(amount).toHaveValue('');
  await expect(status).toHaveText('Без ограничения места');

  for (const limit of [10, 1, 0]) {
    await amount.fill(String(limit));
    await expect(status).toHaveText('Оставьте поле пустым для безлимита.');
    await submit.click();
    await expect(page.locator('#toast')).toContainText('Лимит сохранён:');
    await expect(row).not.toContainText('∞');
    expect(await limits()).toBe(limit * gib);
    await page.reload();
    await appSection(page, 'Управление');
    await openQuota();
    await expect(amount).toHaveValue(String(limit));
  }

  await amount.fill('-1');
  await submit.click();
  expect(await amount.evaluate(input => input.validity.rangeUnderflow)).toBe(true);
  expect(await limits()).toBe(0);
  await amount.clear();
  await amount.press('e');
  expect(await amount.evaluate(input => input.validity.badInput)).toBe(true);
  await expect(status).toHaveText('Укажите лимит хранилища в ГБ.');
  await submit.click();
  expect(await limits()).toBe(0);

  await amount.clear();
  await expect(status).toHaveText('Без ограничения места');
  await page.setViewportSize({width: 320, height: 700});
  expect(await quota.evaluate(form => form.scrollWidth === form.clientWidth)).toBe(true);
  await submit.click();
  await expect(row).toContainText('∞');
  await expect(page.locator('#toast')).toContainText('без ограничения места');
  expect(await limits()).toBeNull();
});
