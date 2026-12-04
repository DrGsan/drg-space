import assert from 'node:assert/strict';
import {build} from 'esbuild';
import {chromium,webkit} from 'playwright';
import {readFile} from 'node:fs/promises';

const bundle=await build({entryPoints:['web/modules/chat/index.js'],bundle:true,format:'iife',globalName:'SpaceChat',write:false,
  loader:{'.css':'empty'},plugins:[{name:'unrelated-inbox',setup(builder){
    builder.onLoad({filter:/\/modules\/notifications\/index\.js$/},()=>({contents:'export const inboxController={attach(){}};',loader:'js'}));
  }}]});
const browser=await (process.env.DRG_BROWSER_ENGINE==='webkit'?webkit:chromium).launch();
try{
  const page=await browser.newPage({locale:'ru-RU',viewport:{width:1350,height:900}});
  await page.route('https://federation-ui.test/**',route=>route.fulfill({contentType:'text/html',body:'<main id="host"></main>'}));
  const photo=await readFile('web/public/assets/wallpapers/abstract-paper.webp');
  let avatarRequests=0;
  await page.route('**/api/federation/contacts/*/*/avatar',route=>{
    ++avatarRequests;
    return route.fulfill({contentType:'image/webp',body:photo});
  });
  await page.goto('https://federation-ui.test/');
  await page.addScriptTag({content:bundle.outputFiles[0].text});
  await page.evaluate(async()=>{
    const actor='a'.repeat(32),peer='b'.repeat(32),created=Math.floor(Date.now()/1000);
    const prefs={nickname:'',favorite:false,pinned:false,retention:0,history_version:0};
    const room={peer_id:peer,actor_id:actor,name:'Друг с другого сервера',profile_name:'Друг с другого сервера',
      login:'remote',origin:'https://remote.test:8444',unread:1,
      last_message:{id:1,body:'Привет через федерацию',created}};
    const history=[{...room.last_message,client_id:'c'.repeat(32),incoming:1,delivered:1}];
    window.requests=[];
    const context={state:{me:{id:'user',login:'local',role:'owner',settings:{}},spaces:[]},moduleEnabled:()=>false,toast(){},navigate(){},
      modal(html){
        const dialog=document.createElement('dialog');
        dialog.innerHTML='<button class="modal-close">×</button>'+html;
        dialog.querySelector('.modal-close').onclick=()=>dialog.remove();
        document.body.append(dialog);dialog.showModal();return dialog;
      },
      push:{state:async()=>({enabled:true})},async api(path,method,payload){
        requests.push({path,method,payload});
        if(path==='/chat/rooms')return {items:[],federated:[{...room,...prefs,name:prefs.nickname||room.profile_name}]};
        if(path==='/chat/typing')return {rooms:{}};
        if(path===`/federation/chats/${peer}/${actor}`)return {items:history,more:false,preferences:{...prefs}};
        if(path.endsWith('/read')){room.unread=0;return {ok:true};}
        if(path.endsWith('/preferences')){
          Object.assign(prefs,payload);
          if(payload.retention)++prefs.history_version;
          return {...prefs};
        }
        if(path.includes('/search?')){
          const query=new URLSearchParams(path.split('?')[1]).get('q');
          return {items:history.filter(message=>message.body.includes(query)),next_before:null};
        }
        if(path.endsWith('/history')&&method==='DELETE'){
          history.length=0;room.last_message=null;++prefs.history_version;return {...prefs};
        }
        if(path.endsWith('/queue')){
          history.push({id:2,client_id:payload.message_id,body:payload.text,created,incoming:0,delivered:0});
          return {message_id:payload.message_id};
        }
        if(path.endsWith('/attachments')){
          const bytes=await payload.arrayBuffer();
          const length=new DataView(bytes).getUint32(0);
          const header=JSON.parse(new TextDecoder().decode(bytes.slice(4,4+length)));
          if(header.size!==bytes.byteLength-4-length)throw Error('Incorrect attachment frame');
          const attachment={name:header.name,size:header.size,sha256:'f'.repeat(64)};
          history.push({id:3,client_id:header.message_id,body:header.text,attachment,created,incoming:0,delivered:0});
          return {...header,attachment};
        }
        if(path==='/federation/info')throw Error('Synthetic peer offline');
        throw Error('Unexpected request: '+path);
      }};
    await SpaceChat.mountChat(document.querySelector('#host'),context);
  });
  const conversation=page.locator('[data-room^="federation:"]');
  assert.match(await conversation.innerText(),/Друг с другого сервера.*Привет через федерацию/s);
  assert.equal(await conversation.locator('.chat-room-unread').innerText(),'1');
  await conversation.click();
  await page.waitForFunction(()=>['[data-room^="federation:"]','#chat-main .chat-header'].every(selector=>{
    const photo=document.querySelector(selector+' img[data-avatar-source]');
    return photo?.complete&&photo.naturalWidth>0;
  }));
  assert.equal(avatarRequests,1);
  await page.getByText('Привет через федерацию',{exact:true}).last().waitFor();
  await page.waitForFunction(()=>requests.some(value=>value.path.endsWith('/read')));
  await page.locator('[data-federation-menu-toggle]').click();
  await page.locator('[data-federation-action="info"]').click();
  await page.locator('[data-federation-nickname]').click();
  await page.locator('[data-personal-name] input').fill('Личное имя друга');
  await page.locator('[data-personal-name] button[type=submit]').click();
  await page.locator('#chat-main h2').filter({hasText:'Личное имя друга'}).waitFor();
  await conversation.getByText('Личное имя друга',{exact:true}).waitFor();
  await page.locator('[data-federation-favorite]').click();
  await page.locator('[data-federation-favorite][aria-pressed=true]').waitFor();
  await page.locator('[data-federation-menu-toggle]').click();
  await page.locator('[data-federation-action="pin"]').click();
  await conversation.locator('.chat-room-pin').waitFor();
  await page.locator('[data-federation-search-toggle]').click();
  await page.locator('[data-federation-search] input').fill('Привет');
  await page.locator('[data-federation-search] input').press('Enter');
  await page.waitForFunction(()=>requests.some(value=>value.path.includes('/search?')));
  await page.locator('[data-federation-search-close]').click();
  await page.locator('#chat-main textarea').fill('Сообщение, пока сервер недоступен');
  await page.locator('#chat-main button[type=submit]').click();
  await page.getByText('Сообщение, пока сервер недоступен',{exact:true}).waitFor();
  await page.locator('[data-retry]').waitFor();
  assert.equal(await page.evaluate(()=>requests.filter(value=>value.path.endsWith('/queue')).length),1);
  await page.locator('[data-federation-file]').setInputFiles({
    name:'Билеты.txt', mimeType:'text/plain', buffer:Buffer.from('fixture tickets'),
  });
  await page.locator('[data-federation-file-draft]').getByText(/Билеты\.txt/).waitFor();
  await page.locator('#chat-main button[type=submit]').click();
  const uploaded=page.locator('a.federation-chat-file').filter({hasText:'Билеты.txt'});
  await uploaded.waitFor();
  assert.match(await uploaded.getAttribute('href'),/\/attachments\/[a-f0-9]{32}\/out$/);
  await page.locator('[data-federation-file-draft]').waitFor({state:'hidden'});
  await page.locator('[data-federation-menu-toggle]').click();
  await page.locator('[data-federation-action="clear"]').click();
  await page.locator('dialog form button[type=submit]').click();
  await page.waitForFunction(()=>requests.some(value=>value.path.endsWith('/history')&&value.method==='DELETE'));
  await page.locator('[data-federation-history] article').first().waitFor({state:'detached'});
  console.log('Federated conversation appears in Messages, marks read and retains an offline queued message.');
}finally{await browser.close();}
