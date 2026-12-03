import {createHmac} from 'node:crypto';
import {test, expect} from './installed-test.mjs';
import {appSection, openAdminAccount} from './notes-ui.js';

const origin = 'http://127.0.0.1:8001';
const oldPassword = 'Fixture-password-123';
const newPassword = 'Replaced-password-456';

function code(secret) {
  const bits = Array.from(secret, character => 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(character).toString(2).padStart(5, '0')).join('');
  const key = Buffer.from(bits.match(/.{8}/g).map(byte => parseInt(byte, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30000)));
  const hash = createHmac('sha1', key).update(counter).digest();
  return String((hash.readUInt32BE(hash.at(-1) & 15) & 0x7fffffff) % 1000000).padStart(6, '0');
}

function accountApi(request) {
  let csrf = '';
  return async (path, method = 'GET', data) => {
    const response = await request.fetch(origin + '/api' + path, {method, data, headers: {Origin: origin, 'X-CSRF-Token': csrf}});
    expect(response.ok(), method + ' ' + path + ' · HTTP ' + response.status()).toBe(true);
    const result = await response.json();
    if (result.csrf) csrf = result.csrf;
    return result;
  };
}

async function enable2fa(api) {
  const {secret} = await api('/2fa/enroll', 'POST', {password: oldPassword});
  const {recovery_codes} = await api('/2fa/confirm', 'POST', {code: code(secret)});
  await api('/2fa/activate', 'POST', {saved_recovery_codes: true});
  return recovery_codes;
}

async function fillNewPassword(page, password, repeat = password) {
  await page.getByLabel('Новый пароль', {exact: true}).fill(password);
  await page.getByLabel('Повторите пароль', {exact: true}).fill(repeat);
  await page.getByRole('button', {name: 'Сохранить пароль', exact: true}).click();
}

test('administrator copies instructions and a member resets a password from a mobile message', async ({page, browser}, info) => {
  const admin = accountApi(page.request);
  await admin('/setup', 'POST', {login: 'reviewowner', password: oldPassword, token: 'browser-test-setup-key'});
  await enable2fa(admin);
  await admin('/admin/access/unlock', 'POST', {password: oldPassword});
  const member = await admin('/admin/users', 'POST', {login: 'reset-member', password: oldPassword});

  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.goto(origin);
  await appSection(page, 'Управление');
  const account = await openAdminAccount(page, member.id);
  await account.getByRole('button', {name: 'Ссылка сброса пароля', exact: true}).click();
  const dialog = page.getByRole('dialog').last();
  await dialog.getByRole('button', {name: 'Создать ссылку сброса', exact: true}).click();
  const message = await dialog.getByLabel('Сообщение для получателя').inputValue();
  await dialog.getByRole('button', {name: 'Скопировать сообщение'}).click();
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(message);
  expect(message).toContain('введите его дважды');
  expect(message).toContain('действует до');
  const reset = new URL(message.split('\n').find(line => line.startsWith(origin)));

  const mobile = await browser.newContext({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true, locale: 'ru-RU'});
  try {
    const conversation = 'https://messenger.test/conversation';
    await mobile.route(conversation, route => route.fulfill({
      contentType: 'text/html; charset=utf-8',
      body: `<a href="${reset.href}" target="_blank" rel="noopener">Открыть ссылку из сообщения</a>`,
    }));
    const messenger = await mobile.newPage();
    await messenger.goto(conversation);
    expect((await messenger.request.get(reset.href)).ok()).toBe(true);
    const [recipient] = await Promise.all([
      messenger.waitForEvent('popup'),
      messenger.getByRole('link', {name: 'Открыть ссылку из сообщения'}).click(),
    ]);
    await expect(recipient.getByText('От 12 символов.', {exact: false})).toBeVisible();
    await expect(recipient.locator('details input[name=password_hint]')).toBeHidden();
    const newField = recipient.getByLabel('Новый пароль', {exact: true});
    const repeatField = recipient.getByLabel('Повторите пароль', {exact: true});
    const strength = recipient.locator('#new-password-strength');
    const match = recipient.locator('#new-password-match');
    for (const [value,label,bars] of [
      ['weak','Очень слабый пароль',1],
      ['weak1','Слабый пароль',2],
      ['Weak1','Средний пароль',3],
      ['Weak1!','Почти соответствует требованиям',4],
    ]) {
      await newField.fill(value);
      await expect(strength).toHaveText(label);
      await expect(recipient.locator('.new-password-bars .filled')).toHaveCount(bars);
    }
    await fillNewPassword(recipient, 'Weak1!');
    await newField.fill('PresentButNoSymbol123');
    await expect(strength).toHaveText('Почти соответствует требованиям');
    await expect(recipient.locator('.new-password-bars .filled')).toHaveCount(4);
    await expect(recipient.getByRole('button',{name:'Продолжить с 2FA',exact:true})).toBeVisible();
    await newField.fill(newPassword);
    await repeatField.fill(oldPassword);
    await expect(strength).toHaveText('Пароль соответствует требованиям');
    await expect(recipient.locator('.new-password-bars .filled')).toHaveCount(5);
    await expect(match).toHaveText('Пароли не совпадают.');
    await repeatField.fill(newPassword);
    await expect(match).toHaveText('Пароли совпадают.');
    await newField.fill(newPassword + '!');
    await expect(match).toHaveText('Пароли не совпадают.');
    await newField.fill(newPassword);
    await expect(match).toHaveText('Пароли совпадают.');
    await recipient.screenshot({path: info.outputPath('recipient-mobile.png')});
    await fillNewPassword(recipient, newPassword);
    await expect(recipient.getByRole('heading', {name: 'Пароль изменён'})).toBeVisible();
    await expect(recipient.getByRole('button', {name: 'Настроить аутентификатор'})).toBeVisible();
    await recipient.screenshot({path: info.outputPath('success-mobile.png')});
    await recipient.getByRole('button', {name: 'Настроить позже', exact: true}).click();
    await expect(recipient.getByRole('heading', {name: 'Привет, reset-member.'})).toBeVisible();
    const login = await accountApi(mobile.request)('/login', 'POST', {login: 'reset-member', password: newPassword});
    expect(login.needs_enrollment).toBeFalsy();
    await recipient.goto(reset.href);
    await expect(recipient.getByRole('heading', {name: 'Ссылка больше не действует'})).toBeVisible();
    await expect(recipient.getByText('Попросите администратора', {exact: false})).toBeVisible();
    await expect(recipient.locator('[data-reset-password]')).toHaveCount(0);
  } finally {
    await mobile.close();
  }
});

test('desktop recovery handles a link replaced during entry and keeps administrator 2FA mandatory', async ({page, browser}, info) => {
  const owner = accountApi(page.request);
  await owner('/setup', 'POST', {login: 'reviewowner', password: oldPassword, token: 'browser-test-setup-key'});
  await enable2fa(owner);
  await owner('/admin/access/unlock', 'POST', {password: oldPassword});
  const context = await browser.newContext({viewport: {width: 1280, height: 900}, locale: 'ru-RU'});
  try {
    const invite = await owner('/invites', 'POST', {login: 'reset-admin'});
    const recipient = accountApi(context.request);
    await recipient('/register', 'POST', {login: 'reset-admin', password: oldPassword, invite: new URL(invite.url).pathname.split('/').at(-1)});
    await enable2fa(recipient);
    const {id} = await recipient('/me');
    await owner('/admin/users/' + id + '/role', 'PUT', {role: 'admin', previous_role: 'member'});
    const issueLink = () => owner('/admin/users/' + id + '/password-reset', 'POST', {});

    const desktop = await context.newPage();
    await desktop.goto((await issueLink()).url);
    await expect(desktop.getByText('От 12 символов.', {exact: false})).toBeVisible();
    const replacement = await issueLink();
    await fillNewPassword(desktop, newPassword);
    await expect(desktop.getByRole('heading', {name: 'Ссылка больше не действует'})).toBeVisible();

    await desktop.goto(replacement.url);
    await fillNewPassword(desktop, newPassword);
    await expect(desktop.getByRole('heading', {name: 'Пароль изменён'})).toBeVisible();
    await expect(desktop.getByRole('button', {name: 'Настроить позже', exact: true})).toHaveCount(0);
    await desktop.screenshot({path: info.outputPath('success-admin-desktop.png')});
    await desktop.getByLabel('Подтвердите пароль').fill(newPassword);
    await desktop.getByRole('button', {name: 'Настроить аутентификатор'}).click();
    const secret = await desktop.locator('.secret').textContent();
    await desktop.getByLabel('Код из приложения').fill(code(secret));
    await desktop.getByRole('button', {name: 'Проверить код'}).click();
    await desktop.getByLabel('Я сохранил резервные коды').check();
    await desktop.getByRole('button', {name: 'Открыть пространство', exact: false}).click();
    await expect(desktop.getByRole('heading', {name: 'Привет, reset-admin.'})).toBeVisible();
  } finally {
    await context.close();
  }
});

test('security settings share password feedback and still require the current password and 2FA', async ({page}) => {
  const owner = accountApi(page.request);
  await owner('/setup', 'POST', {login: 'reviewowner', password: oldPassword, token: 'browser-test-setup-key'});
  const recovery = await enable2fa(owner);
  await page.goto(origin);
  await appSection(page, 'Настройки');
  await page.getByRole('button', {name: 'Безопасность', exact: true}).click();

  const form = page.locator('[data-change-password]');
  const first = form.getByLabel('Новый пароль', {exact: true});
  const repeat = form.getByLabel('Повторите новый пароль', {exact: true});
  const change = form.getByRole('button', {name: 'Сменить пароль', exact: true});
  await expect(page.locator('#new-password-requirements')).toContainText('От 12 символов.');
  await first.fill('Testpassword123');
  await expect(form.locator('.new-password-bars .filled')).toHaveCount(4);
  await repeat.fill(newPassword);
  await expect(form.locator('#new-password-match')).toHaveText('Пароли не совпадают.');
  await first.fill(newPassword);
  await expect(form.locator('.new-password-bars .filled')).toHaveCount(5);
  await expect(form.locator('#new-password-match')).toHaveText('Пароли совпадают.');
  await form.getByLabel('Текущий пароль', {exact: true}).fill(oldPassword);
  const factor = form.getByLabel('Код 2FA или резервный код');
  await factor.fill('00000000');
  await change.click();
  await expect(form.locator('#new-password-error')).toContainText(/пароль или код 2FA/i);
  await factor.fill(recovery[0]);
  await change.click();
  await expect(page.locator('#toast')).toContainText('Пароль изменён.');
  await expect.poll(async () => (await page.request.get(origin + '/api/me')).status()).toBe(200);
});

test('a shorter password offers explicit 2FA and becomes usable after enrollment', async ({page,browser}) => {
  const owner=accountApi(page.request);
  await owner('/setup','POST',{login:'reviewowner',password:oldPassword,token:'browser-test-setup-key'});
  await enable2fa(owner);
  await owner('/admin/access/unlock','POST',{password:oldPassword});
  const member=await owner('/admin/users','POST',{login:'short-member',password:oldPassword});
  const {url}=await owner('/admin/users/'+member.id+'/password-reset','POST',{});
  const context=await browser.newContext({locale:'ru-RU',viewport:{width:390,height:844},isMobile:true,hasTouch:true});
  try {
    const recipient=await context.newPage();
    await recipient.goto(url);
    const first=recipient.getByLabel('Новый пароль',{exact:true});
    const repeat=recipient.getByLabel('Повторите пароль',{exact:true});
    const short='кедр-сова';
    await first.fill(short);
    await repeat.fill(short);
    const next=recipient.getByRole('button',{name:'Продолжить с 2FA',exact:true});
    await expect(next).toBeVisible();
    await expect(recipient.locator('[data-password-factor]')).toContainText('потребуется код из приложения');
    await repeat.press('Enter');
    await expect(next).toBeFocused();
    await next.click();
    await expect(recipient.getByRole('heading',{name:'Настроим 2FA'})).toBeVisible();
    await expect(recipient.getByRole('button',{name:'Настроить позже',exact:true})).toHaveCount(0);
    expect((await recipient.request.get(origin+'/api/notes')).status()).toBe(403);
    const secret=await recipient.locator('.secret').textContent();
    await recipient.getByLabel('Код из приложения').fill(code(secret));
    await recipient.getByRole('button',{name:'Проверить код'}).click();
    await recipient.getByLabel('Я сохранил резервные коды').check();
    await recipient.getByRole('button',{name:'Сохранить пароль',exact:true}).click();
    await expect(recipient.getByRole('heading',{name:'Пароль изменён'})).toBeVisible();
    await recipient.getByRole('button',{name:'Открыть пространство'}).click();
    await expect(recipient.getByRole('heading',{name:'Привет, short-member.'})).toBeVisible();
    const login=await accountApi(context.request)('/login','POST',{login:'short-member',password:short});
    expect(login.needs_2fa).toBe(true);
  } finally {
    await context.close();
  }
});
