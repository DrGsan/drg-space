import {createHmac} from 'node:crypto';
import {expect} from './installed-test.mjs';

function totp(secret) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  const bits = [...secret].map(letter => alphabet.indexOf(letter).toString(2).padStart(5, '0')).join('');
  const key = Buffer.from(bits.match(/.{8}/g).map(byte => parseInt(byte, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
  const hash = createHmac('sha1', key).update(counter).digest();
  return String((hash.readUInt32BE(hash[19] & 15) & 0x7fffffff) % 1000000).padStart(6, '0');
}

export async function setupNotes(page) {
  let csrf = '';
  async function post(path, data) {
    const result = await page.request.post('/api' + path, {
      headers: {Origin: 'http://127.0.0.1:8001', 'X-CSRF-Token': csrf},
      data,
    });
    expect(result.ok(), path + ' ' + await result.text()).toBe(true);
    return result.json();
  }
  const password = 'Isolated-notes-recovery-owner-123';
  csrf = (await post('/setup', {login: 'notesowner', password, token: 'browser-test-setup-key'})).csrf;
  const enrollment = await post('/2fa/enroll', {password});
  await post('/2fa/confirm', {code: totp(enrollment.secret)});
  csrf = (await post('/2fa/activate', {saved_recovery_codes: true})).csrf;
  const user = await (await page.request.get('/api/me')).json();
  const create = (title, body) => post('/notes', {title, body});
  const note = await create('First notebook', 'Original body stays visible');
  return {note, user, create, post};
}
