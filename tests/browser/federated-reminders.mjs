import assert from 'node:assert/strict';
import {build} from 'esbuild';
import {chromium,webkit} from 'playwright';

const {outputFiles}=await build({entryPoints:['web/modules/tasks/index.js'],bundle:true,format:'iife',
  globalName:'SpaceReminders',write:false,loader:{'.css':'empty'}});
const browser=await (process.env.DRG_BROWSER_ENGINE==='webkit'?webkit:chromium).launch();
try{
  const page=await browser.newPage({locale:'ru-RU',viewport:{width:1250,height:850}});
  await page.route('https://reminders.test/',route=>route.fulfill({
    contentType:'text/html',body:'<main id="reminders"></main><aside id="toast"></aside>',
  }));
  await page.goto('https://reminders.test/');
  await page.addScriptTag({content:outputFiles[0].text});
  await page.evaluate(()=>{
    const self='a'.repeat(32),peer='b'.repeat(32),actor='c'.repeat(32),now=Math.floor(Date.now()/1000);
    const contact={peer_id:peer,actor_id:actor,display_name:'Друг',origin:'https://remote.test',status:'accepted'};
    const task={id:'local-task',list_id:'local-list',parent_id:null,title:'Свой билет',notes:'Открыть файл',
      day:'2030-07-14',time:'12:00',done:false,flagged:false,priority:0,url:'',tags:[],created:now,version:1,position:0};
    const list={id:task.list_id,name:'Мои напоминания',owner:true,owner_id:self,is_default:true,members:[],invitations:[]};
    const offer={id:'d'.repeat(32),peer_id:peer,actor_id:actor,name:'Друг',status:'pending',revision:2,
      expires:now+86400,reminder:{...task,title:'Билет от друга'}};
    const inbox=[offer],outbox=[],tasks=[task];
    window.transfers=[];
    const ctx={state:{me:{id:self,federation_enabled:true},tasksFocus:{kind:'smart',id:'all'}},navigate(){},toast(){},
      modal(html){
        const dialog=document.createElement('dialog');
        dialog.innerHTML='<button class="modal-close">×</button>'+html;
        dialog.querySelector('.modal-close').onclick=()=>dialog.remove();
        document.body.append(dialog);dialog.showModal();return dialog;
      },
      async api(path,method,payload){
        if(path==='/tasks')return tasks;
        if(path==='/task-lists')return [list];
        if(path==='/task-lists/friends')return [];
        if(path==='/federation/contacts')return {contacts:[contact]};
        if(path==='/federation/reminders'&&method==='POST'){
          transfers.push(payload);
          const item={...contact,...payload,name:'Друг',title:task.title,status:'pending',action:'offer',delivery:'queued',revision:1};
          outbox.push(item);return item;
        }
        if(path==='/federation/reminders')return {incoming:[...inbox],outgoing:[...outbox]};
        if(path.endsWith('/accept')){
          transfers.push(payload);
          inbox.length=0;tasks.push({...task,id:'received-task',title:offer.reminder.title});
          return {status:'accepted'};
        }
        if(path.endsWith('/cancel')){
          outbox[0].status='cancelled';return {status:'cancelled'};
        }
        throw Error('Unexpected request: '+path);
      }};
    SpaceReminders.mountTaskWorkspace(document.querySelector('#reminders'),ctx);
  });
  const trigger=page.locator('[data-federated-reminders]');
  await trigger.locator('.federated-reminder-badge').getByText('1',{exact:true}).waitFor();
  await page.locator('.tasks-row-title[data-select-task="local-task"]').click();
  await page.locator('[data-share-federated-reminder]').click();
  await page.locator('dialog').getByText('Открыть файл',{exact:true}).waitFor();
  await page.locator('dialog button[type=submit]').click();
  await page.locator('dialog').waitFor({state:'detached'});
  const transfer=await page.evaluate(()=>transfers[0]);
  assert.equal(transfer.task_id,'local-task');
  assert.equal(transfer.task_version,1);
  assert.equal(transfer.peer_id,'b'.repeat(32));
  assert.match(transfer.id,/^[a-f0-9]{32}$/);

  await trigger.click();
  await page.locator('[data-incoming] [data-reminder-action=accept]').click();
  await page.locator('.tasks-row-title').getByText('Билет от друга',{exact:true}).waitFor();
  await trigger.locator('.federated-reminder-badge').waitFor({state:'hidden'});
  assert.equal(await page.evaluate(()=>transfers[1].revision),2);
  await page.locator('[data-outgoing] [data-reminder-action=cancel]').click();
  await page.locator('[data-outgoing]').getByText(/Отозвано/).waitFor();
  console.log('Federated reminders: preview, explicit send, pending badge, acceptance and withdrawal passed.');
}finally{await browser.close();}
