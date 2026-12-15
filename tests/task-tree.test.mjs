import {test} from 'node:test';
import assert from 'node:assert/strict';
import {reminderTree} from '../web/modules/tasks/tree.js';

const day='2026-12-14';
const external='federation:peer:work';
const lists=[{id:external,name:'Shared',shared:true},{id:'work',name:'Personal'}];
const task=(id,fields={})=>({id,title:id,parent_id:null,list_id:'work',position:0,done:false,day:'',...fields});
const ids=items=>items.map(item=>item.id);
const smart=id=>({kind:'smart',id});
const tree=(tasks,view,options={})=>reminderTree({tasks,lists,view,...options},day);

test('list order uses positions, and progress counts hidden completed children',()=>{
 const tasks=[
  task('b',{position:1}),task('a',{position:2}),
  task('first',{parent_id:'b',position:7}),task('second',{parent_id:'b',position:3}),
  task('done',{parent_id:'b',done:true,position:1}),
 ];
 const list={kind:'list',id:'work'};
 const data=tree(tasks,list);
 assert.deepEqual(ids(data.groups[0].rows),['b','a']);
 assert.deepEqual(ids(data.children.get('b')),['second','first']);
 assert.deepEqual(ids(data.allChildren.get('b').filter(item=>item.done)),['done']);
 assert.equal(data.matching.length,4);
 assert.deepEqual(ids(tree(tasks,list,{showCompleted:true}).children.get('b')),['done','second','first']);
 assert.deepEqual(ids(tasks),['b','a','first','second','done']);
});

test('search expands paths to hits, exposing siblings only on explicit expansion',()=>{
 const tasks=[task('root'),task('middle',{parent_id:'root'}),task('other',{parent_id:'root'}),
  task('leaf',{parent_id:'middle',notes:'ПроЕКт'}),task('sibling',{parent_id:'middle'}),
  task('done',{parent_id:'middle',done:true}),task('tag',{tags:['проект'],list_id:external})];
 const options={query:'  ПРОЕКТ '};
 const first=tree(tasks,smart('all'),options);
 assert.deepEqual(ids(first.matching),['leaf','tag']);
 assert.deepEqual(first.groups.map(g=>[g.title,ids(g.rows)]),[['Shared',['tag']],['Personal',['root']]]);
 assert.deepEqual(first.autoExpanded,new Set(['middle','root']));
 assert.deepEqual(ids(first.children.get('middle')),['leaf']);
 const expanded=new Set(['middle']);
 const open=tree(tasks,smart('all'),{...options,expanded});
 assert.deepEqual(ids(open.children.get('root')),['middle']);
 assert.deepEqual(ids(open.children.get('middle')),['leaf','sibling']);
 const closed=tree(tasks,smart('all'),{...options,expanded,collapsed:expanded});
 assert.deepEqual(ids(closed.children.get('middle')),['leaf']);
});

test('scheduled roots use the first visible child date, completed and filtered views retain context',()=>{
 const tasks=[task('no-date'),task('first',{day}),task('later',{day:'2026-12-21',parent_id:'no-date'}),
  task('earlier',{day:'2026-12-16',parent_id:'no-date',tags:['work']}),
  task('done',{parent_id:'no-date',day:'2026-11-30',done:true})];
 const schedule=tree(tasks,smart('scheduled'));
 assert.deepEqual(schedule.groups.map(group=>[group.day,ids(group.rows)]),[[day,['first']],['2026-12-16',['no-date']]]);
 assert.deepEqual(ids(schedule.children.get('no-date')),['earlier','later']);
 assert.ok(schedule.autoExpanded.has('no-date'));
 for(const [view,id] of [[smart('completed'),'done'],[{kind:'tag',tag:'work'},'earlier'],[{kind:'day',day:'2026-12-21'},'later']]){
  const data=tree(tasks,view);
  assert.deepEqual(ids(data.matching),[id]);
  assert.deepEqual(ids(data.groups[0].rows),['no-date']);
  assert.deepEqual(ids(data.children.get('no-date')),[id]);
 }
});

test('scoped views keep prefixed identifiers separate and drop a revoked list on refresh',()=>{
 const remote=external+':root';
 const tasks=[task('root',{day}),task(remote,{day,list_id:external}),
  task(external+':child',{parent_id:remote,list_id:external,day,flagged:true}),
  task(external+':other',{parent_id:remote,list_id:external})];
 const view={...smart('today'),scope:{view:'list',list_id:external}};
 const data=tree(tasks,view);
 assert.deepEqual(ids(data.groups[0].rows),[remote]);
 assert.deepEqual(ids(data.children.get(remote)),[external+':child',external+':other']);
 const revoked=tree(tasks,view,{lists:lists.slice(1),query:'root',expanded:new Set([remote])});
 assert.equal(revoked.matching.length,0);
 assert.equal(revoked.groups.length,0);
 assert.equal(revoked.allChildren.size,0);
 const limited=tree(tasks,{...smart('today'),scope:{view:'today'}},{query:'root',expanded:new Set([remote])});
 assert.deepEqual(ids(limited.children.get(remote)),[external+':child']);
});

test('cycles terminate without hiding valid roots and dangling children',()=>{
 const tasks=[task('a',{parent_id:'b'}),task('b',{parent_id:'a'}),task('self',{parent_id:'self'}),
  task('orphan',{parent_id:'missing'}),task('root')];
 const data=tree(tasks,smart('all'));
 assert.deepEqual(ids(data.groups[0].rows),['orphan','root']);
 assert.equal(data.matching.length,5);
});

test('overlapping paths do not rescan the entire reminder list per node',()=>{
 let reads=0;
 const tasks=Array.from({length:2000},(_,i)=>({
  ...task(String(i),{flagged:true}),
  get parent_id(){reads++;return i?String(Math.floor((i-1)/2)):null;},
 }));
 const data=tree(tasks,smart('flagged'));
 assert.equal(data.matching.length,tasks.length);
 assert.equal(data.groups[0].rows.length,1);
 assert.equal(data.autoExpanded.size,1000);
 assert.ok(reads<10*tasks.length,`Read parent references ${reads} times`);
});
