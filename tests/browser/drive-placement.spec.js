import {createHmac} from 'node:crypto';
import {test, expect} from './installed-test.mjs';
import {appSection} from './notes-ui.js';

function totp(secret) {
  const bits = [...secret].map(ch => 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(ch).toString(2).padStart(5, '0')).join('');
  const key = Buffer.from(bits.match(/.{8}/g).map(byte => parseInt(byte, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
  const mac = createHmac('sha1', key).update(counter).digest();
  return String((mac.readUInt32BE(mac[19] & 15) & 0x7fffffff) % 1000000).padStart(6, '0');
}

test('one confirmation covers the upload selection and cancellation sends no files', async ({page}, info) => {
  const origin = 'http://127.0.0.1:8001';
  const password = 'Synthetic-drive-owner-123';
  let csrf = '';
  async function api(path, method = 'GET', data) {
    const response = await page.request.fetch(origin + '/api' + path, {method, data, headers: {Origin: origin, 'X-CSRF-Token': csrf}});
    expect(response.ok(), path + ' · HTTP ' + response.status()).toBe(true);
    const body = await response.json();
    csrf = body.csrf ?? csrf;
    return body;
  }
  await api('/setup', 'POST', {login: 'driveowner', password, token: 'browser-test-setup-key'});
  const {secret} = await api('/2fa/enroll', 'POST', {password});
  await api('/2fa/confirm', 'POST', {code: totp(secret)});
  await api('/2fa/activate', 'POST', {saved_recovery_codes: true});
  const root = await api('/files/folders', 'POST', {name: 'Общая папка'});
  const nested = await api('/files/folders', 'POST', {name: 'Вложенная папка', parent_id: root.id});
  const share = {mode: 'public', duration: 10, unit: 'minutes', auto_delete: true};
  const plan = await api('/files/' + root.id + '/share-preview', 'POST', share);
  const created = await api('/files/' + root.id + '/shares', 'POST', {...share, confirmation: plan.confirmation});
  const entries = [{name: 'первый.txt', mimeType: 'text/plain', buffer: Buffer.from('one')},
                   {name: 'второй.txt', mimeType: 'text/plain', buffer: Buffer.from('two')}];
  const current = () => api('/files?parent_id=' + nested.id).then(result => result.items);
  await page.goto(origin);
  await appSection(page, 'Файлы');
  await page.locator(`[data-open-file="${root.id}"]`).click();
  await page.locator(`[data-open-file="${nested.id}"]`).click();
  await expect(page.locator('.drive-heading h2')).toHaveText('Вложенная папка');
  const picker = page.locator('[data-upload-files]');
  const dialog = page.getByRole('dialog');
  await expect(picker).toBeEnabled();
  await picker.setInputFiles(entries);
  await expect(dialog).toContainText('Эти файлы будут перемещены в корзину');
  await expect(dialog).toHaveCount(1);
  expect(await current()).toEqual([]);
  await dialog.getByRole('button', {name: 'Отмена', exact: true}).click();
  await expect(dialog).toHaveCount(0);
  await expect(picker).toBeEnabled();
  expect(await current()).toEqual([]);

  await picker.setInputFiles(entries);
  await expect(dialog).toBeVisible();
  await dialog.screenshot({path: info.outputPath('placement-confirmation.png')});
  const delayed = await api('/files/' + root.id + '/shares', 'POST', {...share, duration: 20,
    confirmation: (await api('/files/' + root.id + '/share-preview', 'POST', {...share, duration: 20})).confirmation});
  expect(delayed.expires).toBeGreaterThan(created.expires);
  const stale = page.waitForResponse(response => response.url().includes('/api/files/upload?') && response.status() === 409);
  await dialog.getByRole('button', {name: 'Продолжить', exact: true}).click();
  await stale;
  await expect(dialog).toContainText('Эти файлы будут перемещены в корзину');
  expect(await current()).toEqual([]);
  await dialog.getByRole('button', {name: 'Продолжить', exact: true}).click();
  await expect.poll(async () => (await current()).map(item => item.delete_at)).toEqual([delayed.expires, delayed.expires]);
  await expect(dialog).toHaveCount(0);
});
