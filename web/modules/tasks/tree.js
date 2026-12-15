import {locale} from '../../core/i18n.js';
import {today} from '../../core/ui.js';
import {matchesSource} from '../dashboard/widgets/task-source.js';
import {matchesView} from './format.js';
import {siblingOrder} from './move.js';

function groupBy(tasks,key){
 const groups=new Map();
 for(const task of tasks){
  const id=key(task);
  if(!groups.has(id))groups.set(id,[]);
  groups.get(id).push(task);
 }
 return groups;
}

function rootGroups(roots,children,lists,view,query){
 if(query||view.kind==='smart'&&view.id==='all'){
  const byList=groupBy(roots,task=>task.list_id);
  return lists.filter(list=>byList.has(list.id)).map(list=>({title:list.name,rows:byList.get(list.id)}));
 }
 if(view.kind==='smart'&&view.id==='scheduled'){
  const byDay=groupBy(roots,task=>task.day||children.get(task.id)?.[0].day||'');
  return [...byDay.keys()].sort().map(day=>({day,rows:byDay.get(day)}));
 }
 return [{title:'',rows:roots}];
}

const dateOrder=(a,b)=>Number(a.done)-Number(b.done)||(a.day||'9999').localeCompare(b.day||'9999')||
 (a.created||0)-(b.created||0)||a.id.localeCompare(b.id);

// Build from the current authorized snapshot on each render. A refresh can change
// membership, parentage or ordering even when the selected view stays the same.
export function reminderTree({tasks,lists,view,query='',showCompleted=false,expanded=new Set(),collapsed=new Set()},day=today()){
 const language=locale(),search=query.trim().toLocaleLowerCase(language);
 const listsById=new Map(lists.map(list=>[list.id,list]));
 if(view.scope?.view==='list'&&!listsById.has(view.scope.list_id)){
  return {groups:[],matching:[],matchingIds:new Set(),children:new Map(),allChildren:new Map(),autoExpanded:new Set(),listsById};
 }
 const byId=new Map(),matching=[],ancestors=new Set();
 const inScope=task=>!view.scope||matchesSource(task,view.scope,day);
 for(const task of tasks){
  byId.set(task.id,task);
  const match=search
   ?inScope(task)&&`${task.title} ${task.notes||''} ${(task.tags||[]).join(' ')}`.toLocaleLowerCase(language).includes(search)
   :matchesView(task,view,showCompleted,day);
  if(match)matching.push(task);
 }
 const allChildren=groupBy(tasks.filter(task=>task.parent_id),task=>task.parent_id);
 for(const task of matching){
  let parent=byId.get(task.parent_id);
  while(parent&&!ancestors.has(parent.id)){
   ancestors.add(parent.id);
   parent=byId.get(parent.parent_id);
  }
 }
 const matchingIds=new Set(matching.map(task=>task.id));
 const included=new Set([...matchingIds,...ancestors]),visited=new Set();
 // Search includes the path to each hit. Only explicitly expanded branches
 // reveal other descendants. Overlapping paths and cycles are traversed once.
 for(const id of search?expanded:matchingIds){
  if(!included.has(id)||search&&collapsed.has(id)||!allChildren.has(id)||visited.has(id))continue;
  const pending=[id];
  while(pending.length){
   const parent=pending.pop();
   if(visited.has(parent))continue;
   visited.add(parent);
   for(const child of allChildren.get(parent)){
    if(inScope(child)&&(!child.done||showCompleted||view.id==='completed'))included.add(child.id);
    if(allChildren.has(child.id))pending.push(child.id);
   }
  }
 }
 const roots=[],nested=[];
 for(const task of tasks){
  if(!included.has(task.id))continue;
  (included.has(task.parent_id)?nested:roots).push(task);
 }
 const compare=view.kind==='list'&&!search?siblingOrder:dateOrder;
 const children=groupBy(nested,task=>task.parent_id);
 roots.sort(compare);
 for(const siblings of children.values())siblings.sort(compare);
 const filtered=!!search||view.kind==='day'||view.kind==='tag'||view.kind==='smart'&&view.id!=='all';
 const groups=roots.length?rootGroups(roots,children,lists,view,search):[];
 return {groups,matching,matchingIds,children,allChildren,autoExpanded:filtered?ancestors:new Set(),listsById};
}
