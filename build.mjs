import {build} from 'esbuild';
import {createHash} from 'node:crypto';
import {mkdir,cp,rm,readFile,writeFile} from 'node:fs/promises';

await rm('app/static/assets',{recursive:true,force:true});
await mkdir('app/static/assets',{recursive:true});
// One module graph keeps the locale runtime and shared dependencies singleton.
// Dynamic imports become independent files and load only when their view needs them.
const entryPoints={app:'web/app.js','locale-boot':'web/locale-boot.js',i18n:'web/core/i18n.js','native-passkey-create':'web/native-passkey-create.js','native-passkey':'web/native-passkey.js',mermaid:'web/modules/notes/mermaid-runtime.js'};
const result=await build({
  entryPoints,
  outdir:'app/static/assets',entryNames:'[name]-[hash]',chunkNames:'chunk-[name]-[hash]',assetNames:'[name]-[hash]',
  // The pages and ES modules use UTF-8. Keep translated strings as text instead of expanding each character into an escape.
  charset:'utf8',
  bundle:true,minify:true,splitting:true,format:'esm',target:['es2022'],conditions:['style'],metafile:true,
  define:{'process.env.NODE_ENV':'"production"'},
  loader:{'.woff2':'file','.woff':'file','.ttf':'file','.svg':'file','.png':'file'},
});
const aliases={},immutable=[];
for(const [path,value] of Object.entries(result.metafile.outputs)){
  const name=path.replace('app/static/assets/','');immutable.push(name);
  if(value.entryPoint){
    const key=Object.entries(entryPoints).find(([,source])=>source===value.entryPoint)?.[0];
    if(key&&name.endsWith('.js'))aliases[key+'.js']=name;
  }
}
// Keep the established stylesheet order and all editor styles available before
// mounting a lazy editor. Output files share one directory, including font URLs.
const appOutput=Object.values(result.metafile.outputs).find(value=>value.entryPoint==='web/app.js'&&value.cssBundle)?.cssBundle;
const css=(await readFile(appOutput,'utf8'))+'\n'+await readFile('web/style.css','utf8')+'\n'+await readFile('web/themes.css','utf8')+'\n'+await readFile('web/glass.css','utf8');
const cssName='app-'+createHash('sha256').update(css).digest('hex').slice(0,16)+'.css';
// The HTML links one complete stylesheet; companion CSS files are not imported by JS.
for(const path of Object.keys(result.metafile.outputs).filter(path=>path.endsWith('.css'))){await rm(path);immutable.splice(immutable.indexOf(path.replace('app/static/assets/','')),1);}
await writeFile('app/static/assets/'+cssName,css);aliases['app.css']=cssName;immutable.push(cssName);
for(const page of ['index','native-passkey-create','native-passkey']){
  let html=await readFile('web/'+page+'.html','utf8');
  for(const [alias,target] of Object.entries(aliases))html=html.replaceAll('/assets/'+alias,'/assets/'+target);
  await writeFile('app/static/'+page+'.html',html);
}
await cp('web/public/assets','app/static/assets',{recursive:true});
await mkdir('app/static/assets/manifests',{recursive:true});
const manifestBase=JSON.parse(await readFile('web/public/assets/manifest.webmanifest','utf8'));
for(const language of Object.keys(JSON.parse(await readFile('locales/languages.json','utf8')).languages)){
  const messages=JSON.parse(await readFile(`locales/${language}/auth.json`,'utf8'));
  const manifest={...manifestBase,lang:language,description:messages.description};
  await writeFile(`app/static/assets/manifests/${language}.webmanifest`,JSON.stringify(manifest));
  if(language==='ru')await writeFile('app/static/assets/manifest.webmanifest',JSON.stringify(manifest));
}
const pushMessages={};
for(const language of Object.keys(JSON.parse(await readFile('locales/languages.json','utf8')).languages))pushMessages[language]=JSON.parse(await readFile(`locales/${language}/push.json`,'utf8'));

// Keep the entire anonymous offline editor in one immutable file. A single
// Cache.put commits its markup, module and stylesheet together. No app chunks,
// runtime HTML or authenticated responses are needed on a cold offline start.
const shell=await build({
  entryPoints:['web/offline.js','web/offline.css'],outdir:'offline',write:false,
  bundle:true,format:'esm',minify:true,charset:'utf8',target:['es2022'],metafile:true,
  define:{'process.env.NODE_ENV':'"production"'},
});
if(shell.outputFiles.length!==2||Object.values(shell.metafile.outputs).some(output=>output.imports.length))
  throw new Error('The offline editor must be self-contained.');
const content=ext=>shell.outputFiles.find(file=>file.path.endsWith(ext)).text;
const script=content('.js'),style=content('.css');
if(/<\/script/i.test(script)||/<\/style/i.test(style))throw new Error('Unsafe offline markup.');
const document=(await readFile('web/offline.html','utf8'))
  .replace('<!--offline-style-->',()=>style).replace('<!--offline-script-->',()=>script);
const digest=(bytes,encoding='base64')=>createHash('sha256').update(bytes).digest(encoding);
const sha256=digest(document,'hex'),name=`offline-${sha256}.html`;
const offline={name,sha256,policy:`default-src 'none'; script-src 'sha256-${digest(script)}'; style-src 'sha256-${digest(style)}'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`};
await writeFile('app/static/assets/'+name,document);
immutable.push(name);
await build({entryPoints:['web/public/push-sw.js'],bundle:true,minify:true,format:'iife',outfile:'app/static/push-sw.js',target:['es2022'],define:{DRG_PUSH_MESSAGES:JSON.stringify(pushMessages),DRG_OFFLINE_SHELL:JSON.stringify(offline)}});
await writeFile('app/static/asset-manifest.json',JSON.stringify({aliases,immutable:[...new Set(immutable)].sort(),offline}));
if(process.env.DRG_BUILD_METAFILE)await writeFile(process.env.DRG_BUILD_METAFILE,JSON.stringify(result.metafile));
console.log('Built content-addressed assets; editor, emoji and diagrams load on demand.');
