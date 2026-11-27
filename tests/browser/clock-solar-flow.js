import {expect} from '@playwright/test';

async function checkGeometry(face) {
  await expect(face.locator('.solar-marker')).toBeVisible();
  const bounds = await face.evaluate(el => {
    const rect = selector => el.querySelector(selector).getBoundingClientRect();
    const widget = el.getBoundingClientRect();
    const rise = rect('.solar-rise time'), chart = rect('.solar-chart'), set = rect('.solar-set time');
    const marker = rect('.solar-marker');
    return {
      within: [rise, chart, set].every(b => b.width > 0 && b.height > 0 &&
        b.left >= widget.left - 1 && b.right <= widget.right + 1 &&
        b.top >= widget.top - 1 && b.bottom <= widget.bottom + 1),
      readable: rise.bottom <= chart.top + 1 && chart.bottom <= set.top + 1 &&
        marker.top >= rise.bottom - 1 && marker.bottom <= set.top + 1,
    };
  });
  expect(bounds).toEqual({within: true, readable: true});
}

export async function solarClockFlow(page, api, reload) {
  const widget = page.locator('[data-widget-id=review_clock]');
  const face = widget.locator('.clock-solar');
  const dialog = page.getByRole('dialog').last();
  const preview = dialog.locator('[data-clock-preview] .clock-solar');
  const openSettings = async () => {
    await page.locator('#customize-dashboard').click();
    await page.locator('[data-configure="0"]').click();
  };
  const save = async () => {
    await dialog.getByRole('button', {name: 'Сохранить виджет', exact: true}).click();
    await dialog.getByRole('button', {name: 'Сохранить настройки', exact: true}).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
  };
  await page.setViewportSize({width: 1280, height: 900});
  await page.clock.setFixedTime(new Date('2026-03-08T10:30:00Z'));
  await openSettings();
  await dialog.locator('[name=clock_world]').uncheck();
  await dialog.getByLabel('Регион часов').selectOption('local');
  await dialog.locator('[data-clock-mode=solar]').click();
  await expect(preview).toHaveAttribute('data-solar-state', 'unavailable');
  await expect(preview.locator('.solar-status')).toBeVisible();
  await expect(preview.locator('.solar-rise time')).toBeHidden();

  await dialog.locator('.clock-city-disclosure > summary').click();
  await dialog.locator('[data-city-query]').fill('Лимасол');
  const choice = dialog.locator('[data-city="0"]');
  await expect(choice).toContainText('Кипр');
  await choice.click();
  await expect(preview).toHaveAttribute('data-solar-state','day');
  const firstRise = await preview.locator('.solar-rise time').getAttribute('datetime');
  await dialog.getByLabel('Регион часов').selectOption('Asia/Tokyo');
  await expect(preview).toHaveAttribute('data-solar-state','night');
  await expect(preview.locator('.solar-rise time')).not.toHaveAttribute('datetime',firstRise);
  for (const size of ['1x1','2x1','1x2','2x2']) {
    await dialog.locator('[name=size]').selectOption(size);
    await checkGeometry(preview);
  }
  await dialog.locator('[name=size]').selectOption('1x1');
  await save();
  const rise = await face.locator('.solar-rise time').getAttribute('datetime');
  const set = await face.locator('.solar-set time').getAttribute('datetime');
  await reload();
  await expect(face).toHaveAttribute('data-clock-zone','Asia/Tokyo');
  await expect(face.locator('.solar-rise time')).toHaveAttribute('datetime',rise);
  await expect(face.locator('.solar-set time')).toHaveAttribute('datetime',set);
  const config = (await api('/dashboard/layout',undefined,'GET')).instances[0].config;
  expect(config.mode).toBe('solar');
  expect(config.latitude).toBeCloseTo(35.7,0);
  expect(config.longitude).toBeCloseTo(139.7,0);

  for (const scheme of ['light','dark']) {
    await api('/appearance',{theme:'ocean',style:'glass',mode:scheme,wallpaper:'mountains',seasonal:'off'},'PUT');
    await reload();
    await expect(page.locator('html')).toHaveAttribute('data-scheme',scheme);
    await checkGeometry(face);
  }
  await page.addInitScript(() => Object.defineProperty(navigator,'standalone',{value:true,configurable:true}));
  for (const width of [390,320]) {
    await page.setViewportSize({width,height:844});
    await reload();
    expect(await page.evaluate(() => navigator.standalone)).toBe(true);
    await page.locator('[data-mobile-view=settings]').click();
    await page.locator('[data-mobile-open=home]').click();
    await checkGeometry(face);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }

  // Tokyo reaches midnight during the previous UTC day. Keep this page open
  // across the boundary so the ordinary shared clock ticker must redraw it.
  await page.clock.install({time: new Date('2026-03-08T14:59:50Z')});
  await page.clock.setSystemTime(new Date('2026-03-08T14:59:50Z'));
  await reload();
  await page.locator('[data-mobile-view=settings]').click();
  await page.locator('[data-mobile-open=home]').click();
  await expect(face.locator('.solar-rise time')).toHaveAttribute('datetime', /^2026-03-07T/);
  await page.clock.fastForward(65_000);
  await expect(face.locator('.solar-rise time')).toHaveAttribute('datetime', /^2026-03-08T/);
}
