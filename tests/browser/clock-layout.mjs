import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {build} from 'esbuild';
import {chromium,webkit} from 'playwright';
const engine=process.env.DRG_BROWSER_ENGINE==='webkit'?'webkit':'chromium',manifest=JSON.parse(await readFile('app/static/asset-manifest.json','utf8'));
const css=await readFile('app/static/assets/'+manifest.aliases['app.css'],'utf8'),bundle=await build({entryPoints:['web/modules/dashboard/widgets/clock.js'],bundle:true,format:'iife',globalName:'Clock',write:false});
const browser=await({chromium,webkit}[engine]).launch();
try{
 const page=await browser.newPage({viewport:{width:800,height:900}}),errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.route('http://clock.test/**',r=>r.fulfill({contentType:'text/html',body:'<html data-theme="ocean" data-scheme="light"><body><section class="widget clock-panel"><div data-widget-body id="clocks"></div></section></body></html>'}));await page.goto('http://clock.test/');await page.addStyleTag({content:css});await page.addScriptTag({content:bundle.outputFiles[0].text});
 for(const [size,width,height] of [['1x1',260,230],['2x1',536,230],['1x2',260,506],['2x2',536,506],['2x1',280,230],['2x2',280,506]]){
  for(const mode of ['analog','digital'])for(const theme of mode==='analog'?['classic','minimal','station','roman','orbit','bold']:['classic','minimal','station','segments','flip','accent']){
   await page.evaluate(({size,width,height,mode,theme})=>{window.stopClock?.();const host=document.querySelector('#clocks');Object.assign(host.style,{width:width+'px',height:height+'px',flex:'none'});window.stopClock=Clock.mountClock(host,{instance:{size,config:{mode,theme,hour_format:'12h',date_format:'weekday',cities:[{timezone:'Europe/Moscow',label:'Москва'},{timezone:'Asia/Vladivostok',label:'Владивосток'},{timezone:'America/New_York',label:'Нью-Йорк'},{timezone:'Australia/Lord_Howe',label:'Остров Лорд-Хау'}]}}});},{size,width,height,mode,theme});
   await page.waitForTimeout(20);
   const geometry=await page.locator('.clock-widget').evaluateAll(clocks=>clocks.map(el=>{const b=el.getBoundingClientRect();return {width:b.width,height:b.height,scroll:el.scrollHeight,client:el.clientHeight,overflow:[...el.querySelectorAll('.clock-digits>*,.clock-face,.clock-details')].some(c=>{const r=c.getBoundingClientRect();return r.left<b.left-1||r.right>b.right+1||r.top<b.top-1||r.bottom>b.bottom+1;})};}));
   assert(geometry.every(g=>g.scroll<=g.client+1&&!g.overflow),JSON.stringify({engine,size,width,mode,theme,geometry}));
  }
 }
 // The live preview can give each of four cities considerably less space than the dashboard.
 for(const scheme of ['light','dark'])for(const [size,width,height] of [
  ['1x1',260,230],['2x1',536,230],['1x2',260,506],['2x2',536,506],['2x1',280,160],['2x2',216,170],
 ]){
  await page.evaluate(({scheme,size,width,height})=>{
   window.stopClock?.();
   document.documentElement.dataset.scheme=scheme;
   const host=document.querySelector('#clocks');
   Object.assign(host.style,{width:width+'px',height:height+'px',flex:'none'});
   const cities=[
    {timezone:'Europe/Moscow',label:'Москва',latitude:55.75,longitude:37.62},
    {timezone:'Asia/Vladivostok',label:'Владивосток',latitude:43.12,longitude:131.89},
    {timezone:'America/New_York',label:'Нью-Йорк',latitude:40.71,longitude:-74.01},
    {timezone:'Australia/Lord_Howe',label:'Остров Лорд-Хау',latitude:-31.55,longitude:159.08},
   ];
   window.stopClock=Clock.mountClock(host,{instance:{size,config:{mode:'solar',cities,hour_format:'12h',date_format:'weekday'}}});
  },{scheme,size,width,height});
  const clipped=await page.locator('.clock-solar').evaluateAll(clocks=>clocks.flatMap(clock=>{
   const bounds=clock.getBoundingClientRect(),issues=[];
   const items=['.solar-rise time','.solar-set time','.solar-chart','.clock-details'].map(selector=>{
    const rect=clock.querySelector(selector).getBoundingClientRect();
    if(rect.width<1||rect.height<1||rect.left<bounds.left-1||rect.right>bounds.right+1||rect.top<bounds.top-1||rect.bottom>bounds.bottom+1)issues.push(selector);
    return rect;
   });
   for(let i=0;i<items.length;i++)for(let j=i+1;j<items.length;j++){
    const a=items[i],b=items[j];
    if(Math.min(a.right,b.right)-Math.max(a.left,b.left)>1&&Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>1)issues.push(`overlap ${i}/${j}`);
   }
   return issues;
  }));
  assert.deepEqual(clipped,[],JSON.stringify({engine,scheme,size,width,height,clipped}));
 }
 await page.evaluate(()=>stopClock());assert.deepEqual(errors,[]);console.log(`Clock layout passed (${engine}): 12 faces and the solar clock, four sizes, narrow world grids, both solar color schemes, 12-hour time and long dates fit.`);
}finally{await browser.close();}
