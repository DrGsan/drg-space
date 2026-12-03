import {tText} from "../../core/i18n.js";
import {uploadFile} from './upload-panel.js';
import {withUploadRateRetry,UploadStoppedError} from './upload-retry.js';
import {bytes} from '../../core/ui.js';
import {placementChanged,placementHeaders,reviewInsertion} from './placement.js';
const MAX_FILES=10000,MAX_FOLDERS=2048,MAX_DEPTH=32;
function segments(path){
 const parts=path.split('/').map(x=>x.trim());
 if(parts.some(x=>!x||x==='.'||x==='..'||x.length>255||/[\\:\x00-\x1f]/.test(x)))throw Error(tText("files:invalidNameInFolder", {value0:(path)}));
 if(parts.length>MAX_DEPTH+1)throw Error(tText("files:noMoreThan32LevelsOfNesting"));
 return parts;
}
export function planFolder(name,entries,emptyFolders=[]){
 if(segments(name).length!==1)throw Error(tText("files:invalidFolderName"));
 const folders=new Set(['']),paths=new Set();
 const add=path=>{if(!path)return;const parts=segments(path);if(parts.length>MAX_DEPTH)throw Error(tText("files:noMoreThan32LevelsOfNesting"));for(let n=1;n<=parts.length;n++)folders.add(parts.slice(0,n).join('/'));};
 if(entries.length>MAX_FILES)throw Error(tText("files:noMoreThan10000FilesPerUpload"));
 for(const path of emptyFolders)add(path);
 const files=entries.map(({path,file})=>{const parts=segments(path),normalized=parts.join('/');if(paths.has(normalized))throw Error(tText("files:duplicatePath", {value0:(normalized)}));paths.add(normalized);const parent=parts.slice(0,-1).join('/');add(parent);return {path:normalized,parent,name:parts.at(-1),file};});
 if(folders.size>MAX_FOLDERS)throw Error(tText("files:noMoreThan2048FoldersPerUpload"));
 if(files.some(f=>folders.has(f.path)))throw Error(tText("files:fileAndFolderHaveTheSamePath"));
 return {name:name.trim(),folders:[...folders],files};
}
export function fromFileList(list){
 const files=[...list];if(!files.length)throw Error(tText("files:noFilesInTheSelectedFolderThisSelection"));
 let root;
 const entries=files.map(file=>{const parts=file.webkitRelativePath.split('/');if(parts.length<2)throw Error(tText("files:selectAFolderNotIndividualFiles"));root??=parts[0];if(root!==parts[0])throw Error(tText("files:selectOneRootFolder"));return {path:parts.slice(1).join('/'),file};});
 return planFolder(root,entries);
}
export async function fromDirectory(handle){
 const entries=[],folders=[];
 async function walk(dir,path,depth){
  if(depth>MAX_DEPTH)throw Error(tText("files:noMoreThan32LevelsOfNesting"));
  folders.push(path);if(folders.length>MAX_FOLDERS)throw Error(tText("files:noMoreThan2048FoldersPerUpload"));
  for await(const [name,item] of dir.entries()){
   const next=path?path+'/'+name:name;
   if(item.kind==='directory')await walk(item,next,depth+1);
   else{if(entries.length>=MAX_FILES)throw Error(tText("files:noMoreThan10000FilesPerUpload"));entries.push({path:next,file:await item.getFile()});}
  }
 }
 await walk(handle,'',0);return planFolder(handle.name,entries,folders);
}
export function folderPlacement(plan){
 return {kind:'folder-import',name:plan.name,folders:plan.folders,files:plan.files.map(({name,parent})=>({name,parent}))};
}
export async function uploadFolder(plan,ctx,parent,data,transfer,confirmation,refresh){
 for(const item of plan.files)if(item.file.size>data.max_file_bytes)throw Error(tText("files:fileIsTooLargeMaximum", {value0:(item.path), value1:(bytes(data.max_file_bytes))}));
 const {name,folders,files}=folderPlacement(plan);
 const create=()=>withUploadRateRetry(()=>ctx.api('/files/folder-import','POST',{name,parent_id:parent,folders,files},true,placementHeaders(confirmation)),transfer);
 let result;
 try{result=await create();}catch(error){
  if(!placementChanged(error))throw error;
  confirmation=await refresh();
  result=await create();
 }
 let grant=result,deadline=performance.now()+Math.max(0,result.upload_ttl-30)*1000;
 const renew=async()=>{grant=await withUploadRateRetry(()=>ctx.api('/files/folder-import/'+result.root.id+'/renew','POST'),transfer);deadline=performance.now()+Math.max(0,grant.upload_ttl-30)*1000;};
 const refreshFiles=async index=>{
  const entries=plan.files.slice(index).map(item=>({kind:'file',name:item.name,parent_id:result.folders[item.parent]}));
  const proofs=await reviewInsertion(ctx,null,entries);
  if(transfer.isStopped()||!proofs)throw new UploadStoppedError();
  result.file_confirmations.splice(index,proofs.length,...proofs);
 };
 if(!plan.files.length){transfer.start();transfer.complete();}
 for(const [index,item] of plan.files.entries()){
  if(transfer.isStopped())break;
  transfer.start();
  if(performance.now()>=deadline)await renew();
  const send=()=>withUploadRateRetry(()=>uploadFile('/files/upload?name='+encodeURIComponent(item.name)+'&parent_id='+result.folders[item.parent],item.file,{'X-Folder-Upload-Token':grant.upload_token,...placementHeaders(result.file_confirmations[index])},transfer.progress),transfer);
  try{await send();}catch(error){
   if(placementChanged(error))await refreshFiles(index);
   else if(error.status===401)await renew();
   else throw error;
   await send();
  }
  transfer.complete();
 }
 return result.root;
}
