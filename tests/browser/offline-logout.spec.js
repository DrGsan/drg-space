import {readFile} from 'node:fs/promises';
import {test, expect} from './installed-test.mjs';
import {setupNotes} from './notes-setup.mjs';
import {enable, unlock, path} from './offline-setup.mjs';

test('clean logout removes the local copy and locks an already open offline window', async ({page,context}) => {
  await setupNotes(page);
  await enable(page);
  const local = await context.newPage();
  await local.goto(path);
  await unlock(local);
  await expect(local.locator('.of-fields textarea')).toHaveValue('Original body stays visible');
  await expect(local.locator('[data-of-state]')).toContainText('Сохранено на сервере');
  await page.bringToFront();
  const response = page.waitForResponse('**/api/logout');
  await page.locator('#logout').click();
  expect((await response).ok()).toBe(true);
  await expect(local.locator('.of-box')).toBeVisible();
  await expect(local.locator('.of-layout')).toHaveCount(0);
  await expect(local.locator('body')).not.toContainText('First notebook');
  await expect.poll(() => page.evaluate(() => caches.has('drg-offline-shell-v1')),{timeout:12000}).toBe(false);
  await local.reload();
  await expect(local.locator('.of-box [name=phrase]')).toBeHidden();
  await expect(local.locator('body')).not.toContainText('First notebook');
  await local.close();
});

test('cancelling logout preserves conflicting edits and permits encrypted export and recovery', async ({page,context}) => {
  const {note} = await setupNotes(page);
  await enable(page);
  await page.locator('[data-offline=open]').click();
  await context.setOffline(true);
  const edited = 'Retain the edits from this window';
  const remote = 'The version from the other device';
  const text = page.locator('.of-fields textarea');
  await expect(text).toHaveValue(note.body);
  await text.fill(edited);
  await expect(page.locator('[data-of-state]')).toContainText('Сохранено на устройстве');
  const csrf = (await context.cookies()).find(c=>c.name==='drg_csrf').value;
  const result = await page.request.put('/api/notes/'+note.id,{
    headers:{Origin:'http://127.0.0.1:8001','X-CSRF-Token':csrf},
    data:{title:note.title,body:remote,version:note.version},
  });
  expect(result.ok()).toBeTruthy();
  await context.setOffline(false);
  await expect(page.locator('.of-conflict')).toContainText(remote);
  await page.locator('[data-of=exit]').click();
  const question = page.waitForEvent('dialog');
  const leaving = page.locator('#logout').click();
  const prompt = await question;
  const message = prompt.message();
  await prompt.dismiss();
  await leaving;
  expect(message).toContain('Не отправлено на сервер (1)');
  expect((await page.request.get('/api/me')).ok()).toBe(true);
  await page.locator('[data-offline=open]').click();
  await expect(text).toHaveValue(edited);
  await expect(page.locator('.of-conflict')).toContainText(remote);
  await page.locator('[data-of=exit]').click();

  const phrase = 'Separate recovery phrase 58';
  const settings = page.locator('#offline-settings');
  await settings.locator('[data-offline=export]').click();
  await settings.locator('[name=phrase]').fill(phrase);
  await settings.locator('[name=repeat]').fill(phrase);
  const download = page.waitForEvent('download');
  await settings.locator('[type=submit]').click();
  const file = await download;
  expect(file.suggestedFilename()).toBe('space-notes.drg');
  const buffer = await readFile(await file.path());
  for(const secret of [phrase, edited, remote, note.title])expect(buffer.includes(secret)).toBe(false);

  // Discard the local variation before import to prove the text came from the file.
  await settings.locator('[data-offline=open]').click();
  page.once('dialog',dialog=>dialog.accept());
  await page.locator('[data-of=remote]').click();
  await expect(text).toHaveValue(remote);
  await page.locator('[data-of=exit]').click();
  await settings.locator('[data-offline=import]').click();
  await settings.locator('[name=file]').setInputFiles({name:file.suggestedFilename(),mimeType:'application/octet-stream',buffer});
  await settings.locator('[name=phrase]').fill(phrase);
  await settings.locator('[type=submit]').click();
  await expect(page.locator('.of-row')).toHaveCount(2);
  await expect(text).toHaveValue(edited);
  await expect(page.locator('.of-conflict')).toContainText('Проверьте черновик');
  expect(await (await page.request.get('/api/notes')).json()).toHaveLength(1);
  expect((await (await page.request.get('/api/notes/'+note.id)).json()).body).toBe(remote);
});
