import assert from 'node:assert/strict';
import {build} from 'esbuild';
import {chromium,webkit} from 'playwright';
const {outputFiles}=await build({entryPoints:['web/modules/tracker/transport.js'],bundle:true,format:'iife',globalName:'SpaceTracker',write:false});
for(const engine of [chromium,webkit]){
  const browser=await engine.launch();
  try{
    const page=await browser.newPage();
    await page.route('https://tracker.test/',route=>route.fulfill({contentType:'text/html',body:'<main></main>'}));
    await page.goto('https://tracker.test/');
    await page.addScriptTag({content:outputFiles[0].text});
    const result=await page.evaluate(async()=>{
      const tracker=new SpaceTracker.TrackerTransport({});
      const addresses=[{peer_id:'a'.repeat(32),actor_id:'b'.repeat(32),revision:1},{peer_id:'a'.repeat(32),actor_id:'b'.repeat(32),revision:2}];
      const old={id:'project',role:'viewer',version:1,remote:addresses[0]};
      const active={id:'project',role:'editor',version:2,editable:true,remote:addresses[1]};
      let revoked=false,catalogFetches=0;
      const forbidden=()=>Object.assign(new Error('Current grant required'),{status:403});
      tracker.remoteCatalog=async()=>{++catalogFetches;return revoked?[]:[active];};
      tracker.call=async(project,operation)=>{
        if(revoked||project.remote.revision!==2)throw forbidden();
        if(operation==='tracker_project')return {...active,grant_revision:2};
        if(operation==='tracker_page')return {project:active,items:[{id:'task'}],view_counts:{todo:1},cursor:1,more:false};
        throw Error(operation);
      };
      const projection=await tracker.allIssues(old);
      const current=await tracker.project(old);
      const successfulFetches=catalogFetches;
      revoked=true;
      let code;
      try{await tracker.allIssues(active);}catch(error){code=error.status;}
      return {pageRole:projection.project.role,pageRevision:projection.project.remote.revision,viewRole:current.role,successfulFetches,code};
    });
    assert.deepEqual(result,{pageRole:'editor',pageRevision:2,viewRole:'editor',successfulFetches:2,code:403});
    console.log(engine.name()+': updated role refreshes the project, revoked role stays closed');
  }finally{await browser.close();}
}
