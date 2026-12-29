import {expect} from './installed-test.mjs';

const phrase='Private device phrase 56';
export const path='/offline-notes';

export async function enable(page){
  await page.goto('/');
  await page.locator('.sidebar [data-view=settings]').click();
  await page.locator('[data-preference-key=offline] summary').click();
  await page.locator('[data-offline=enable]').click();
  await page.locator('#offline-settings [name=phrase]').fill(phrase);
  await page.locator('#offline-settings [name=repeat]').fill(phrase);
  await page.locator('#offline-settings [type=submit]').click();
  await expect(page.locator('[data-offline-progress]')).toContainText('Синхронизировано',{timeout:15000});
  await expect(page.locator('[data-offline=open]')).toBeVisible();
}
export async function unlock(page){
  await expect(page.locator('.of-box')).toBeVisible();
  expect(await page.locator('body').textContent()).not.toContain('First notebook');
  await page.locator('.of-box [name=phrase]').fill(phrase);
  await page.locator('.of-box [type=submit]').click();
  await expect(page.locator('.of-layout')).toBeVisible();
}
