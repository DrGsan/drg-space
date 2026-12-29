import {test,expect} from './installed-test.mjs';
import {setupNotes} from './notes-setup.mjs';
import {enable,unlock,path} from './offline-setup.mjs';

test('encrypted cold start, edit while offline, reconnect and disable',async({page,context,browserName})=>{
  const {note,post}=await setupNotes(page);
  await post('/notes',{title:'Rich content',body:'**rich**',blocks:[{type:'paragraph',content:[{type:'text',text:'rich',styles:{bold:true}}]}]});
  await enable(page);
  await page.locator('[data-offline=open]').click();
  await expect(page.locator('.of-row')).toHaveCount(1);
  await page.locator('[data-of=exit]').click();
  await context.setOffline(true);
  const local=await context.newPage();
  // Firefox's simulated offline state leaves the worker's own fetch online.
  // offline-shell.mjs separately cuts the actual socket on / and /page/:id.
  await local.goto(browserName==='firefox'?path:'/page/'+note.id);
  await unlock(local);
  await expect(local.locator('.of-title')).toHaveValue('First notebook');
  await local.locator('.of-fields textarea').fill('Edited away from home');
  await expect(local.locator('[data-of-state]')).toContainText('Сохранено на устройстве');
  await local.locator('[data-of=new]').click();
  await local.locator('.of-title').fill('From the train');
  await local.locator('.of-fields textarea').fill('Local draft');
  await expect(local.locator('[data-of-state]')).toContainText('Сохранено на устройстве');
  await local.reload();
  await unlock(local);
  await expect(local.locator('.of-row')).toHaveCount(2);
  await context.setOffline(false);
  await local.locator('[data-of=refresh]').click();
  await expect.poll(async()=> (await (await page.request.get('/api/notes/'+note.id)).json()).body,{timeout:15000}).toBe('Edited away from home');
  await expect.poll(async()=> (await (await page.request.get('/api/notes')).json()).filter(n=>n.title==='From the train').length).toBe(1);
  await local.close();
  page.on('dialog',dialog=>dialog.accept());
  await page.locator('[data-offline=disable]').click();
  await expect(page.locator('[data-offline=enable]')).toBeVisible();
  await expect.poll(async()=>page.evaluate(()=>caches.has('drg-offline-shell-v1'))).toBe(false);
  expect(await page.evaluate(async()=>!!await navigator.serviceWorker.getRegistration('/'))).toBeTruthy();
});

test('phone layout keeps both versions over a concurrent update',async({page,context})=>{
  const {note}=await setupNotes(page);
  await enable(page);
  await page.setViewportSize({width:390,height:844});
  await context.setOffline(true);
  await page.goto(path);
  await unlock(page);
  await page.locator('.of-row').first().click();
  await page.locator('.of-fields textarea').fill('My edited text');
  await expect(page.locator('[data-of-state]')).toContainText('Сохранено на устройстве');
  const csrf=(await context.cookies()).find(c=>c.name==='drg_csrf').value;
  const result=await page.request.put('/api/notes/'+note.id,{headers:{Origin:'http://127.0.0.1:8001','X-CSRF-Token':csrf},data:{title:note.title,body:'Remote change',version:note.version}});
  expect(result.ok()).toBeTruthy();
  await context.setOffline(false);
  await page.locator('[data-of=refresh]').click();
  await expect(page.locator('.of-conflict')).toContainText('Remote change');
  await expect(page.locator('.of-conflict mark')).toContainText('Remote change');
  await page.locator('[data-of=mine]').click();
  await expect(page.locator('.of-conflict mark')).toContainText('My edited text');
  await page.locator('[data-of=theirs]').click();
  await expect(page.locator('.of-fields textarea')).toHaveValue('My edited text');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  page.on('dialog',dialog=>dialog.accept());
  await page.locator('[data-of=copy]').click();
  await expect(page.locator('.of-row')).toHaveCount(2);
  await expect.poll(async()=> (await (await page.request.get('/api/notes')).json()).length).toBe(2);
  expect((await (await page.request.get('/api/notes/'+note.id)).json()).body).toBe('Remote change');
});

test('slow workspace startup offers a locked copy without waiting for retries',async({page})=>{
  await setupNotes(page);
  await enable(page);
  await page.addInitScript(()=>{
    const fetch=window.fetch;
    window.fetch=async(...args)=>{
      if(new URL(args[0].url||args[0],location.href).pathname==='/api/modules')
        await new Promise(done=>setTimeout(done,12000));
      return fetch(...args);
    };
  });
  await page.goto('/');
  await page.getByRole('button',{name:'Открыть без сети'}).click({timeout:10000});
  await expect(page.locator('.of-box')).toBeVisible();
  await expect(page.locator('.of-layout')).toHaveCount(0);
  await expect(page.locator('body')).not.toContainText('First notebook');
});

test('Notes tools opens the device editor only after opting in',async({page})=>{
  await setupNotes(page);
  await page.goto('/');
  await page.locator('.sidebar [data-view=notes]').click();
  await page.locator('#pages-tools summary').click();
  await expect(page.locator('#open-offline-notes')).toHaveCount(0);
  await page.locator('#notes-main-menu').click();
  await expect(page.locator('.sidebar [data-view=settings]')).toBeVisible();
  await enable(page);
  await page.locator('.sidebar [data-view=notes]').click();
  await page.locator('#pages-tools summary').click();
  await page.locator('#open-offline-notes').click();
  await expect(page.locator('.of-fields textarea')).toHaveValue('Original body stays visible');
  await page.locator('[data-of=lock]').click();
  await expect(page.locator('.of-box')).toBeVisible();
  await expect(page.locator('.of-root')).not.toContainText('First notebook');
});
