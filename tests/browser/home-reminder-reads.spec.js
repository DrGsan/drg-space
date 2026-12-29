import {test, expect} from './installed-test.mjs';
import {setupNotes} from './notes-setup.mjs';

for (const delayed of [false, true]) {
  test('Home shares the initial task read and refreshes on return (delayed=' + delayed + ')', async ({page}) => {
    // Wait for the disposable installation to finish its initial storage maintenance.
    await expect.poll(async () => (await page.request.get('/api/status')).status(), {timeout: 15000}).toBe(200);
    const {post} = await setupNotes(page);
    const day = new Date().toISOString().slice(0, 10);
    const first = await post('/tasks', {title: 'Initial reminder', day});
    let reads = 0, release;
    const gate = new Promise(resolve => { release = resolve; });
    await page.route('**/api/tasks', async route => {
      if (route.request().method() === 'GET' && ++reads === 1 && delayed) await gate;
      await route.continue();
    });
    try {
      await page.goto('/');
      await expect(page.locator('[data-widget=tasks]')).toBeVisible();
    } finally { release(); }
    const row = task => page.locator('[data-task-row="' + task.id + '"]');
    await expect(row(first)).toBeVisible();
    await expect(page.locator('[data-widget=calendar].widget-ready')).toBeVisible();
    expect(reads).toBe(1);

    await page.locator('.sidebar [data-view=settings]').click();
    await expect(page.locator('.dashboard-heading')).toHaveCount(0);
    const second = await post('/tasks', {title: 'Added elsewhere', day});
    await page.locator('.sidebar [data-view=home]').click();
    await expect(row(second)).toBeVisible();
    expect(reads).toBe(2);
  });
}
