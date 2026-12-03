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

test('admin can switch from unlimited storage to a persisted numeric quota', async ({page}) => {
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
  const limits = () => api('/admin/users').then(data => data.users.find(user => user.id === member.id).quota.limit_bytes);
  const row = page.locator(`[data-admin-user="${member.id}"]`);
  const quota = page.locator('[data-quota-form]');
  const amount = quota.getByLabel('Лимит, ГБ', {exact: true});
  const limited = quota.getByRole('radio', {name: 'С лимитом', exact: true});
  const unlimited = quota.getByRole('radio', {name: 'Без ограничения места'});
  const submit = quota.getByRole('button', {name: 'Сохранить квоту'});
  const openQuota = async () => {
    const details = await openAdminAccount(page, member.id);
    await details.getByRole('button', {name: 'Изменить квоту'}).click();
  };
  const expectCompactOptions = async () => {
    for (const radio of [limited, unlimited]) {
      const input = await radio.boundingBox();
      const text = await radio.locator('xpath=following-sibling::span').boundingBox();
      expect(input.width).toBeLessThanOrEqual(20);
      expect(text.x - (input.x + input.width)).toBeGreaterThanOrEqual(6);
      expect(text.x - (input.x + input.width)).toBeLessThanOrEqual(14);
      expect(input.y + input.height / 2).toBeCloseTo(text.y + text.height / 2, 0);
    }
    expect(await quota.evaluate(form => form.scrollWidth)).toBe(await quota.evaluate(form => form.clientWidth));
  };
  await page.goto(origin);
  await appSection(page, 'Управление');

  for (const limit of [10, 1]) {
    await openQuota();
    await expectCompactOptions();
    await unlimited.check();
    await expect(amount).toBeDisabled();
    await expect(amount).toBeHidden();
    await submit.click();
    await expect(row).toContainText('∞');
    await expect(page.locator('#toast')).toContainText('без ограничения места');
    expect(await limits()).toBeNull();

    await openQuota();
    await expect(unlimited).toBeChecked();
    await limited.check();
    await expect(amount).toBeEnabled();
    await expect(amount).toHaveValue('');
    await submit.click();
    expect(await amount.evaluate(input => input.validity.valueMissing)).toBe(true);
    expect(await limits()).toBeNull();
    await amount.fill('-1');
    await submit.click();
    expect(await amount.evaluate(input => input.validity.rangeUnderflow)).toBe(true);
    expect(await limits()).toBeNull();
    await amount.fill(String(limit));
    await submit.click();
    await expect(row).toContainText(new RegExp(`/\\s*${limit},00\\s*ГБ`, 'i'));
    await expect(page.locator('#toast')).toContainText(new RegExp(`Лимит сохранён: ${limit},00\\s*ГБ`, 'i'));
    expect(await limits()).toBe(limit * gib);
    await page.reload();
    await appSection(page, 'Управление');
    await expect(row).toContainText(new RegExp(`/\\s*${limit},00\\s*ГБ`, 'i'));
    await openQuota();
    await expect(limited).toBeChecked();
    await expect(amount).toHaveValue(String(limit));
    await page.setViewportSize({width: 390, height: 844});
    await expectCompactOptions();
    await page.setViewportSize({width: 1280, height: 900});
    await page.getByRole('dialog').last().locator('.modal-close').click();
  }
});
