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
    const contact={id:peer+':'+actor,peer_id:peer,actor_id:actor,display_name:'Друг',origin:'https://remote.test'};
    const task={id:'local-task',list_id:'local-list',parent_id:null,title:'Свой билет',notes:'Открыть файл',
      day:'2030-07-14',time:'12:00',done:false,flagged:false,priority:0,url:'',tags:[],created:now,version:1,position:0};
    const list={id:task.list_id,name:'Мои напоминания',owner:true,owner_id:self,is_default:true,members:[],invitations:[]};
    const offer={id:'d'.repeat(32),status:'pending',
      list:{...list,id:'remote-list',name:'Общая поездка'}};
    const remoteTask={...task,id:'received-task',list_id:'remote-list',title:'Билет от друга'};
    const managed=[];
    window.transfers=[];
    const ctx={state:{me:{id:self,federation_enabled:true},tasksFocus:{kind:'list',id:'local-list'}},navigate(){},toast(){},
      async api(path,method,payload){
        if(path==='/tasks')return [task];
        if(path==='/task-lists')return [list];
        if(path==='/task-lists/friends')return [];
        if(path==='/federation/task-lists')return {friends:[contact],managed};
        if(path==='/federation/task-lists/local-list/members'&&method==='POST'){
          transfers.push(payload);
          managed.push({id:'e'.repeat(32),list_id:list.id,status:'pending',person:contact});return {ok:true};
        }
        if(path.startsWith('/federation/task-lists/peer/')){
          const {action,data}=payload;
          if(action==='catalog')return {items:[offer]};
          if(action==='tasks')return {items:[remoteTask],next:null};
          if(action==='accept'){
            transfers.push(data);offer.status='active';return {ok:true};
          }
          if(action==='update'){
            transfers.push(data);
            Object.assign(remoteTask,data.task,{version:remoteTask.version+1});return remoteTask;
          }
        }
        throw Error('Unexpected request: '+path);
      }};
    SpaceReminders.mountTaskWorkspace(document.querySelector('#reminders'),ctx);
  });
  await page.locator('.tasks-row-title[data-select-task="local-task"]').click();
  assert.equal(await page.locator('[data-share-federated-reminder]').count(),0);
  await page.locator('[data-list-settings]').click();
  const share=page.locator('[data-share-task-list]');
  await share.locator('select').locator('option').getByText(/Внешний друг.*remote.test/).waitFor({state:'attached'});
  await share.locator('select').selectOption({index:1});
  await share.locator('button[type=submit]').click();
  await page.locator('[data-cancel-list-invitation]').waitFor();
  assert.equal(await page.evaluate(()=>transfers[0].peer_id),'b'.repeat(32));

  await page.locator('[data-accept-remote-list]').click();
  await page.locator('.tasks-row-title').getByText('Билет от друга',{exact:true}).waitFor();
  await page.locator('[data-task-view-description]').getByText(/Внешний друг.*remote.test/).waitFor();
  assert.equal(await page.evaluate(()=>transfers[1].list_id),'remote-list');
  await page.locator('[data-task-done]').click();
  await page.waitForFunction(()=>transfers.some(item=>item.task_id==='received-task'&&item.task.done===true));
  await page.locator('[data-task-save-status]').getByText(/Сохранено/).waitFor();
  console.log('External friend appears in the shared list picker; live grant and task editing use the usual workspace.');
}finally{await browser.close();}
