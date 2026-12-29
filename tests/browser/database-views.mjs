import {expect} from '@playwright/test';
import {chromium,webkit} from 'playwright';
import {spawn,execFileSync} from 'node:child_process';
import {mkdtemp,rm,mkdir} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {createHmac} from 'node:crypto';

function totp(secret){
  let bits='';for(const c of secret)bits+='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(c).toString(2).padStart(5,'0');
  const bytes=[];for(let i=0;i+8<=bits.length;i+=8)bytes.push(parseInt(bits.slice(i,i+8),2));
  const counter=Buffer.alloc(8);counter.writeBigUInt64BE(BigInt(Math.floor(Date.now()/30000)));
  const hash=createHmac('sha1',Buffer.from(bytes)).update(counter).digest(),offset=hash[19]&15;
  return String((hash.readUInt32BE(offset)&0x7fffffff)%1000000).padStart(6,'0');
}

// Only authentication comes from the fixture. The draft, schema, views and
// records below all go through the same controls as a new user's first list.
async function blankPageList(browser,storageState,standalone){
  const context=await browser.newContext({locale:'ru-RU',baseURL:origin,storageState,
    viewport:standalone?{width:390,height:844}:{width:1440,height:960},isMobile:standalone,hasTouch:standalone});
  try{
    if(standalone)await context.addInitScript(()=>Object.defineProperty(navigator,'standalone',{value:true}));
    const page=await context.newPage(),errors=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.route('**/api/widgets/**/rss',route=>route.fulfill({json:{items:[],errors:[]}}));
    const title=standalone?'Список с телефона':'Список с компьютера';
    const tab=name=>page.getByRole('tab',{name,exact:true});
    const rows=page.locator('.db-list-row');
    const row=name=>rows.filter({has:page.getByText(name,{exact:true})});
    const tags=page.locator('#record-form [data-property=tags]');
    async function configure(name,operator,copy=false){
      await page.locator('#db-view-config').click();
      await expect(page.locator('#db-view-type')).toHaveValue('list');
      await page.locator('#db-view-name').fill(name);
      await page.locator('#db-filter-property').selectOption('tags');
      await page.locator('#db-filter-operator').selectOption(operator);
      await page.locator('#db-filter-value').fill('Архив');
      await page.locator(copy?'#db-copy-view':'#db-view-form [type=submit]').click();
      await expect(tab(name)).toHaveAttribute('aria-selected','true');
    }
    async function add(name,tag){
      await page.locator('#db-add-bottom').click();
      await page.locator('#record-title').fill(name);
      if(tag==='Архив')await expect(tags).toHaveValues(['Архив']);
      else if(tag)await tags.selectOption(tag);
      else await expect(tags).toHaveValues([]);
      await page.locator('#record-form [type=submit]').click();
      await expect(row(name)).toBeVisible();
    }
    async function checkLists(){
      await tab('Заметки').click();
      await expect(rows).toHaveCount(2);
      await expect(row('Без метки')).toBeVisible();
      await expect(row('Похожая метка').locator('.db-tag')).toHaveText('Архивный');
      await tab('Архив').click();
      await expect(rows).toHaveCount(1);
      await expect(row('В архиве').locator('.db-tag')).toHaveText('Архив');
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    }

    await page.goto('/');
    await page.locator(standalone?'.mobile-app-tabs [data-mobile-view=notes]':'.sidebar [data-view=notes]').click();
    await expect(page.locator('#notes-space')).toHaveValue('private');
    await page.locator('#add-root-page').click();
    await expect(page.locator('[data-start-view]')).toHaveCount(6);
    if(!standalone){
      await page.locator('#page-title').fill('Рабочая');
      await expect(page).toHaveURL(/\/page\/[\w-]+$/);
      const namedPage=page.url();
      const rename=page.waitForResponse(r=>r.request().method()==='PUT'&&r.url().includes('/api/notes/'));
      await page.locator('#page-title').fill('Рабочая неделя');
      expect((await rename).ok()).toBe(true);
      await page.locator('[data-start-view=board]').click();
      await expect(page.locator('.note-database')).toHaveAttribute('data-layout','board');
      await expect(page).toHaveURL(namedPage);
      await expect(page.locator('#page-title')).toHaveValue('Рабочая неделя');
      await page.locator('#add-root-page').click();
      await page.route('**/api/databases',route=>route.fulfill({status:409,json:{detail:'Conflict'}}),{times:1});
      await page.locator('[data-start-view=calendar]').click();
      await expect(page.locator('.page-starters')).toBeVisible();
      await page.locator('[data-start-template]').click();
      await page.locator('.modal [data-template=meeting]').click();
      await expect(page.locator('.page-starters')).toHaveCount(0);
      await expect(page).toHaveURL(/\/page\/[\w-]+$/);
      await page.reload();
      await expect(page.locator('.bn-editor')).not.toBeEmpty();
      await expect(page.locator('[data-start-view]')).toHaveCount(0);
      await page.locator('#add-root-page').click();
    }
    await page.locator('[data-start-view="list"]').click();
    await expect(page.locator('.note-database')).toHaveAttribute('data-layout','list');
    await expect(page.locator('[data-db-view]')).toHaveCount(6);
    await expect(page.locator('[data-db-view]').first()).toHaveAttribute('aria-selected','true');
    await expect(page).toHaveURL(/\/page\/[\w-]+$/);
    const original=page.url();
    const saved=page.waitForResponse(r=>r.request().method()==='PATCH'&&r.url().endsWith('/database-title'));
    await page.locator('#page-title').fill(title);
    expect((await saved).ok()).toBe(true);

    await page.locator('#db-config').click();
    const options=page.locator('.db-property-card').filter({has:page.locator('[data-prop-name][value="Метки"]')}).locator('[data-prop-options]');
    const defaults=await options.inputValue();
    expect(defaults.split(',').map(s=>s.trim())).toContain('Архив');
    await options.fill(defaults+', Архивный');
    await page.locator('#db-save-properties').click();
    await expect(page.locator('#db-properties')).toBeHidden();
    await configure('Заметки','not_contains');
    await configure('Архив','contains',true);
    await add('В архиве','Архив');
    await tab('Заметки').click();
    await add('Без метки');
    await add('Похожая метка','Архивный');
    await page.reload();
    await expect(page.locator('#page-title')).toHaveValue(title);
    await checkLists();

    await page.locator('#page-actions').click();
    await page.locator('[data-page-action=duplicate]').click();
    await expect(page.locator('#page-title')).toHaveValue(title+' (копия)');
    await expect(page).not.toHaveURL(original);
    await checkLists();
    await row('В архиве').locator('[data-db-edit]').click();
    await tags.selectOption([]);
    await page.locator('#record-form [type=submit]').click();
    await expect(rows).toHaveCount(0);
    await tab('Заметки').click();
    await expect(rows).toHaveCount(3);
    await expect(row('В архиве')).toBeVisible();
    await page.goto(original);
    await checkLists();
    expect(errors).toEqual([]);
  }finally{await context.close();}
}
const python=process.env.DRG_PYTHON||'.venv/bin/python';
const origin='http://127.0.0.1:8038',directory=await mkdtemp(tmpdir()+'/drg-notion-import-');
const env={...process.env,DATA_DIR:directory,DATABASE_URL:'',DATA_ENCRYPTION_ENABLED:'true',DATA_ENCRYPTION_KEY:'dGVzdC1vbmx5LWVuY3J5cHRpb24ta2V5LTMyLWJ5dGU=',APP_SECRET:'isolated-notion-import-secret-'.repeat(3),SETUP_TOKEN:'browser-test-setup-key',PUBLIC_URL:origin,CALL_STUN_URLS:'',CALL_TURN_URLS:''};
const server=spawn(python,['-m','gunicorn','--config','gunicorn.conf.py','--bind','127.0.0.1:8038','tests.browser_app:app'],{env,stdio:['ignore','ignore','pipe']});
let output='',browser;server.stderr.on('data',data=>output=(output+data).slice(-5000));
try{
  for(let i=0;i<100;i++){
    try{if((await fetch(origin+'/api/health')).ok)break;}catch{}
    if(server.exitCode!==null)throw Error(output);
    await new Promise(resolve=>setTimeout(resolve,100));
  }
  browser=await (process.env.DRG_BROWSER_ENGINE==='webkit'?webkit:chromium).launch({headless:true});
  const context=await browser.newContext({locale:'ru-RU',baseURL:origin}),page=await context.newPage(),errors=[];
  page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/api/widgets/**/rss',route=>route.fulfill({json:{items:[],errors:[]}}));
  let csrf='';
  async function api(path,method='GET',data){
    const response=await context.request.fetch(origin+'/api'+path,{method,headers:{Origin:origin,'X-CSRF-Token':csrf},data});
    expect(response.ok(),path+' '+await response.text()).toBeTruthy();return response.json();
  }
  const password='Import-browser-password-123';
  csrf=(await api('/setup','POST',{login:'importowner',password,token:'browser-test-setup-key'})).csrf;
  const enrollment=await api('/2fa/enroll','POST',{password});
  await api('/2fa/confirm','POST',{code:totp(enrollment.secret)});
  csrf=(await api('/2fa/activate','POST',{saved_recovery_codes:true})).csrf;
  const database=await api('/databases','POST',{title:'Заметки'}),nid=database.id;
  let db=await api('/databases/'+nid);
  const properties=[{id:'tags',name:'Тег',type:'multi_select',options:['IT','Архив']},{id:'edited',name:'Last edited time',type:'text'}];
  const views=[{id:'notes',name:'Заметки',type:'list',visible:['tags','edited'],filter:{property:'tags',operator:'not_contains',value:'Архив'}},{id:'archive',name:'Архив',type:'list',visible:['tags','edited'],filter:{property:'tags',operator:'contains',value:'Архив'}}];
  await api('/databases/'+nid,'PUT',{properties,views,version:db.version});
  for(let i=0;i<20;i++)await api('/databases/'+nid+'/records','POST',{title:i===0?'LetterBoxD':(i<10?'Заметка '+i:'Архив '+i),properties:{tags:i<10?(i===0?['IT']:[]):['Архив'],edited:'February 18, 2022 4:02 PM'}});
  await page.goto('/page/'+nid);
  await expect(page.locator('.db-list-row')).toHaveCount(10);
  await expect(page.locator('.db-edited-time').first()).toHaveText('18/02/2022 16:02');
  await expect(page.locator('.db-tag').first()).toHaveText('IT');
  await expect(page.locator('#share-page')).toBeVisible();await page.locator('#share-page').click();
  const sharing=page.locator('.note-access-popover');
  await sharing.locator('[data-access-publish]').click();
  await expect(sharing.locator('#share-form [name=permission]')).toBeDisabled();
  await sharing.locator('.modal-close').click();
  await page.getByRole('tab',{name:'Архив',exact:true}).click();await expect(page.locator('.db-list-row')).toHaveCount(10);
  await expect(page.locator('.db-list-row').first()).toContainText('Архив');
  await page.locator('#db-add-bottom').click();
  await expect(page.locator('[data-property=tags] option[value=Архив]')).toHaveJSProperty('selected',true);
  await page.locator('#record-title').fill('Archive new');await page.locator('#record-form [type=submit]').click();
  await expect(page.locator('.db-list-row')).toHaveCount(11);
  await page.getByRole('tab',{name:'Заметки',exact:true}).click();
  await page.getByRole('button',{name:'Поиск в базе',exact:true}).click();await page.locator('#db-search').fill('Letter');
  await expect(page.locator('.db-list-row')).toHaveCount(1);await page.locator('#db-search').fill('');await expect(page.locator('.db-list-row')).toHaveCount(10);
  await page.getByRole('button',{name:'Поиск в базе',exact:true}).click();
  await mkdir('artifacts',{recursive:true});await page.screenshot({path:'artifacts/database-list-desktop.png',fullPage:true});
  await page.setViewportSize({width:390,height:844});await page.screenshot({path:'artifacts/database-list-mobile.png',fullPage:true});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.setViewportSize({width:1440,height:1000});
  const guitars=await api('/databases','POST',{title:'Гитары'}),gid=guitars.id,g=await api('/databases/'+gid);
  await api('/databases/'+gid,'PUT',{properties:[{id:'brand',name:'Бренд',type:'select',options:['Yamaha','Ibanez']},{id:'price',name:'Цена',type:'number'}],views:[{id:'gallery',name:'Галерея',type:'gallery'}],version:g.version});
  const png=execFileSync(python,['-c',"import io,sys;from PIL import Image;s=io.BytesIO();Image.new('RGB',(700,350),'#55766f').save(s,format='PNG');sys.stdout.buffer.write(s.getvalue())"]);
  const uploaded=await context.request.post(origin+'/api/notes/'+gid+'/assets/cover',{headers:{Origin:origin,'X-CSRF-Token':csrf},data:png});expect(uploaded.ok()).toBe(true);
  let first;
  for(let i=0;i<9;i++){
    const r=await api('/databases/'+gid+'/records','POST',{title:'Guitar '+i,properties:{brand:i%2?'Ibanez':'Yamaha',price:65000}});first||=r.id;
    const image=await context.request.post(origin+'/api/notes/'+r.id+'/files?name=guitar.png',{headers:{Origin:origin,'X-CSRF-Token':csrf,'Content-Type':'image/png'},data:png});expect(image.ok()).toBe(true);
    const url=origin+(await image.json()).url,n=await api('/notes/'+r.id);
    await api('/notes/'+r.id,'PUT',{title:n.title,body:'',version:n.version,blocks:[{id:'img'+i,type:'image',props:{url},children:[]}]});
  }
  await page.goto('/page/'+gid);await expect(page.locator('.db-card-preview img')).toHaveCount(9);
  await expect.poll(()=>page.locator('.db-card-preview img').first().evaluate(i=>i.naturalWidth)).toBeGreaterThan(0);
  await expect(page.locator('.page-cover img')).toBeVisible();
  await expect(page.locator('.db-card').first()).toContainText('65');await page.screenshot({path:'artifacts/database-gallery-desktop.png',fullPage:true});
  await page.locator('.db-card .db-open').first().click();await expect(page.locator('#page-title')).toHaveValue('Guitar 0');await expect(page.locator('#share-page')).toBeVisible();
  const link=await api('/notes/'+gid+'/shares','POST',{mode:'public'});
  const guest=await browser.newContext({locale:'ru-RU',baseURL:origin}),publicPage=await guest.newPage();
  await publicPage.goto(link.url);await expect(publicPage.locator('.db-card-preview img')).toHaveCount(9);
  await expect.poll(()=>publicPage.locator('.db-card-preview img').first().evaluate(i=>i.naturalWidth)).toBeGreaterThan(0);
  await publicPage.locator('.db-card .db-open').first().click();await expect(publicPage.locator('h1')).toContainText('Guitar 0');
  await expect.poll(()=>publicPage.locator('.markdown [data-content-type=image] img').first().evaluate(i=>i.naturalWidth)).toBeGreaterThan(0);
  await publicPage.getByRole('link',{name:'← К базе'}).click();await expect(publicPage.locator('.db-card')).toHaveCount(9);
  await api('/shares/'+link.token,'DELETE');await publicPage.reload();await expect(publicPage.locator('#shared-content')).toContainText('отозвана');
  for(const standalone of [false,true])await blankPageList(browser,await context.storageState(),standalone);
  expect(errors).toEqual([]);console.log('Database list/gallery/share passed: '+(process.env.DRG_BROWSER_ENGINE||'chromium'));
}finally{
  await browser?.close();server.kill('SIGTERM');
  await new Promise(resolve=>server.exitCode!==null?resolve():server.once('exit',resolve));await rm(directory,{recursive:true,force:true});
}
