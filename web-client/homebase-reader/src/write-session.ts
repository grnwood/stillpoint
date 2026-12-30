import {compareOutbox, compareSave, readOutbox, readPendingObject, readSlot} from './cache.ts';
import {cachedBytes, cachedSize, makeSnapshot, objectEntries, validateObject, CACHE_BUDGET} from './snapshot.ts';
import {digest, HomebaseAccessError, HomebaseCheckpointConflict, HomebaseReader, isPage, parseManifest, safePath} from './protocol.ts';
import type {Entry, Manifest} from './protocol.ts';
import type {Session, VaultView} from './session.ts';
import type {Page, ScopedTask} from './views.ts';

export type PendingFile = {path:string; base:string|null; entry:Entry};
export type PendingPage = PendingFile & {attachments:PendingFile[]};
export type PendingState = {revision:string|null; pages:PendingPage[]};
export type LocalAttachment = {path:string; file:File};
type Publish = (view:VaultView)=>void;
const encoder=new TextEncoder();
const decoder=new TextDecoder('utf-8',{fatal:true});
const hash=/^[a-f0-9]{64}$/;
const MAX_OBJECT=32*1024*1024;
const filesFor=(page:PendingPage)=>[page,...page.attachments];
const objectId=(manifest:Manifest|null,path:string)=>manifest?.entries.get(path)?.object_id??null;

function serialize<T>(s:Session,operation:()=>Promise<T>):Promise<T>{
 const next=s.work.then(()=>{if(s.closed)throw new Error('Vault locked');return operation()});
 s.work=next.catch(()=>{});return next;
}

function validFile(file:PendingFile){
 return !!file&&typeof file.path==='string'&&safePath(file.path)&&
  (file.base===null||typeof file.base==='string'&&hash.test(file.base))&&
  file.entry?.kind==='file'&&hash.test(file.entry.object_id)&&Number.isSafeInteger(file.entry.size)&&file.entry.size>=0&&file.entry.size<=MAX_OBJECT&&Number.isFinite(file.entry.mtime);
}

function pendingObjects(pages:PendingPage[]){
 const objects=new Map<string,Entry>(),paths=new Set<string>();
 let size=0;
 for(const page of pages){
  if(!validFile(page)||!isPage(page.path)||!Array.isArray(page.attachments))throw new Error('Invalid encrypted pending page');
  const folder=page.path.slice(0,page.path.lastIndexOf('/')+1);
  for(const file of filesFor(page)){
   if(!validFile(file)||paths.has(file.path)||!file.path.startsWith(folder)||file.path.slice(folder.length).includes('/'))throw new Error('Invalid pending attachment path');
   paths.add(file.path);
   if(!objects.has(file.entry.object_id)){objects.set(file.entry.object_id,file.entry);size+=file.entry.size+45}
  }
 }
 if(size>CACHE_BUDGET)throw new Error('Pending edits exceed the local storage budget');
 return objects;
}

async function loadPending(s:Session):Promise<PendingState|null>{
 const record=await readOutbox(s.scope);if(!record)return null;
 const plain=await s.crypto.openOutbox(record);
 try{
  const value=JSON.parse(decoder.decode(plain));
  if(value?.version!==1||!Array.isArray(value.pages))throw new Error('Invalid encrypted pending edits');
  const objects=pendingObjects(value.pages);
  if(record.objectIds.length!==objects.size||record.objectIds.some(id=>!objects.has(id)))throw new Error('Pending object membership mismatch');
  return {revision:record.revision,pages:value.pages};
 }finally{plain.fill(0)}
}

async function persist(s:Session,pages:PendingPage[],writes=new Map<string,Uint8Array>()){
 const objects=pendingObjects(pages),revision=crypto.randomUUID();
 const plain=encoder.encode(JSON.stringify({version:1,pages}));
 try{
  const sealed=await s.crypto.sealOutbox(s.scope,revision,plain);
  if(s.closed)throw new Error('Vault locked');
  if(!await compareOutbox({...sealed,objectIds:[...objects.keys()]},s.pending?.revision??null,writes))
   throw new Error('Local edits changed in another tab. Reopen the vault before retrying.');
  s.pending={revision,pages};
 }finally{plain.fill(0)}
}

export function pendingConflict(page:PendingPage,manifest:Manifest|null){
 return filesFor(page).some(file=>{
  const current=objectId(manifest,file.path);
  return current!==file.base&&current!==file.entry.object_id;
 });
}

export function pendingApplied(page:PendingPage,manifest:Manifest|null){
 return filesFor(page).every(file=>objectId(manifest,file.path)===file.entry.object_id);
}

export function mergeManifest(vault:string,remote:Manifest|null,pages:PendingPage[]):Manifest{
 const raw=remote?JSON.parse(decoder.decode(remote.bytes)):{schema_version:1,vault_id:vault,entries:{}};
 const entries={...raw.entries};
 for(const page of pages)for(const file of filesFor(page))entries[file.path]=file.entry;
 const bytes=encoder.encode(JSON.stringify({...raw,created_at:new Date().toISOString(),device_id:'mobile-pwa',entries}));
 return parseManifest(bytes,digest(bytes),vault);
}

async function pendingBytes(s:Session,entry:Entry){return validateObject(await readPendingObject(s.scope,entry.object_id),entry)}

async function publishView(s:Session,publish:Publish,message:string){
 if(s.closed||!s.view)return;
 const previous=s.view,remote=s.remoteManifest;
 const pages=new Map(s.remotePages.map(page=>[page.path,page]));
 const entries=new Map(remote?.entries??[]);
 const pending=s.pending?.pages??[];
 for(const page of pending){
  const plain=await s.crypto.decrypt(await pendingBytes(s,page.entry),page.entry);
  try{pages.set(page.path,{path:page.path,text:decoder.decode(plain)})}finally{plain.fill(0)}
  for(const file of filesFor(page))entries.set(file.path,file.entry);
 }
 const previousPages=new Map(previous.pages.map(page=>[page.path,page.text]));
 const taskMap=new Map<string,ScopedTask[]>();
 for(const task of previous.tasks){const items=taskMap.get(task.path)??[];items.push(task);taskMap.set(task.path,items)}
 for(const path of previousPages.keys())if(!pages.has(path)){await s.index.remove(path);taskMap.delete(path)}
 for(const page of pages.values())if(previousPages.get(page.path)!==page.text){
  const tasks=await s.index.add(page.path,page.text);
  taskMap.set(page.path,tasks.map(task=>({...task,scope:s.scope,vaultLabel:s.label,path:page.path})));
 }
 if(s.closed)return;
 const manifest=remote?{...remote,entries}:pending.length?mergeManifest(s.identity.vault,null,pending):null;
 const view:VaultView={...previous,online:!!s.reader,manifest,pages:[...pages.values()],tasks:[...taskMap.values()].flat(),
  cachedIds:[...(s.cache?.ids??[])],cacheWritable:!!s.reader&&!!s.cache&&!s.cache.legacy&&pending.length===0,
  writable:!!s.pending&&(!s.reader||s.writeAccess),pendingPaths:pending.map(page=>page.path),
  conflicts:pending.filter(page=>pendingConflict(page,remote)).map(page=>page.path),syncing:s.syncing,message};
 s.view=view;publish(view);
}

export async function initializeWriting(s:Session,publish:Publish){
 if(!s.writeMode||!s.cache)return;
 s.pending=await loadPending(s);
 if(!s.pending&&s.writeAccess)await persist(s,[]);
 if(s.pending)await publishView(s,publish,s.pending.pages.length?'Local edits restored.':'Ready. Edits are saved locally before synchronization.');
 else if(s.view&&s.reader){s.view={...s.view,writable:false,message:'Read-only connection. A write-enabled account and updated Homebase server are required.'};publish(s.view)}
}

export async function initializeEmptyVault(s:Session,publish:Publish){
 if(!s.reader||!s.writeAccess||s.remoteManifest?.entries.size)throw new Error('This vault is not an empty writable vault');
 const latest=await s.reader.manifest();
 if(latest?.entries.size)throw new Error('Homebase is no longer empty. Reconnect to verify its encryption key.');
 const manifest=latest??mergeManifest(s.identity.vault,null,[]);
 if(!latest){await s.reader.putManifest(manifest);await s.reader.compareLatest(null,manifest.checkpoint)}
 await cacheRemote(s,manifest);
 s.pending=await loadPending(s);if(!s.pending)await persist(s,[]);
 await publishView(s,publish,'Empty vault initialized. Create your first page.');
}

export async function reconnectWriting(s:Session,password:string,publish:Publish){
 if(s.closed||s.reader||!s.writeMode)throw new Error('Vault is already connected or locked');
 const reader=new HomebaseReader(s.identity.base,s.identity.vault,fetch.bind(globalThis),true);
 try{
  await reader.connect(s.identity.username,password);
  const writable=await reader.writeAccess();
  if(s.closed)throw new Error('Vault locked');
  s.reader=reader;s.writeAccess=writable;
  await serialize(s,async()=>{
   if(!s.pending&&writable&&s.cache)await persist(s,[]);
   await publishView(s,publish,writable?'Connected. Synchronizing local edits.':'Connected read-only. Local drafts are retained.');
  });
  void syncVault(s,publish);
 }catch(err){if(s.reader===reader)s.reader=null;reader.close();throw err}
}

async function encryptFile(s:Session,path:string,base:string|null,plain:Uint8Array,writes:Map<string,Uint8Array>):Promise<PendingFile>{
 if(plain.length>MAX_OBJECT)throw new Error('A file exceeds the 32 MiB attachment limit');
 const bytes=await s.crypto.encrypt(plain),entry:Entry={kind:'file',size:plain.length,mtime:Math.floor(Date.now()/1000),object_id:digest(bytes)};
 writes.set(entry.object_id,bytes);return {path,base,entry};
}

export function saveLocalPage(s:Session,path:string,text:string,expected:string|null,attachments:LocalAttachment[],publish:Publish){
 return serialize(s,async()=>{
  if(!s.pending||s.reader&&!s.writeAccess||!isPage(path)||!safePath(path))throw new Error('Vault is not writable');
  const prior=s.pending.pages.find(page=>page.path===path);
  if(prior&&prior.entry.object_id!==expected)throw new Error('This page has another local draft. Reopen it before saving.');
  const writes=new Map<string,Uint8Array>(),plain=encoder.encode(text);
  let pageFile:PendingFile;
  try{pageFile=await encryptFile(s,path,prior?.base??expected,plain,writes)}finally{plain.fill(0)}
  // A new page must retain a null base through subsequent local edits.
  if(prior)pageFile.base=prior.base;
  const media=[...(prior?.attachments??[])];
  for(const attachment of attachments){
   if(attachment.file.size>MAX_OBJECT)throw new Error('Attachment exceeds the 32 MiB limit');
   const bytes=new Uint8Array(await attachment.file.arrayBuffer());
   try{media.push(await encryptFile(s,attachment.path,null,bytes,writes))}finally{bytes.fill(0)}
  }
  const page:PendingPage={...pageFile,attachments:media};
  const next=s.pending.pages.filter(p=>p.path!==path);
  if(page.entry.object_id!==page.base||media.length)next.push(page);
  await persist(s,next,writes);
  await publishView(s,publish,'Saved locally. Pending synchronization.');
  return page.entry.object_id;
 });
}

// Publish a complete authenticated offline snapshot before removing acknowledged drafts.
async function cacheRemote(s:Session,manifest:Manifest){
 if(s.remoteManifest?.checkpoint===manifest.checkpoint&&s.cache?.manifest.checkpoint===manifest.checkpoint)return;
 if(!s.reader)throw new Error('Homebase connection unavailable');
 const old=s.cache,prior=await readSlot(s.scope),ids=new Set<string>(),writes=new Map<string,Uint8Array>(),pages:Page[]=[];
 if(old&&prior?.revision!==old.revision)throw new Error('Offline snapshot changed in another tab');
 const remoteEntries=objectEntries(manifest);
 let total=0;
 for(const [path,entry] of manifest.entries){
  if(!isPage(path))continue;
  if(s.closed)throw new Error('Vault locked');
  let bytes:Uint8Array|undefined;
  try{if(old)bytes=await cachedBytes(s.scope,old,entry)}catch{/* replace invalid cache from server */}
  if(!bytes){
   bytes=await readPendingObject(s.scope,entry.object_id)??await s.reader.object(entry);
   writes.set(entry.object_id,validateObject(bytes,entry));
  }else if(old?.legacy)writes.set(entry.object_id,bytes);
  const plain=await s.crypto.decrypt(bytes,entry);
  try{pages.push({path,text:decoder.decode(plain)})}finally{plain.fill(0)}
  if(!ids.has(entry.object_id)){ids.add(entry.object_id);total+=bytes.length;if(total>CACHE_BUDGET)throw new Error('Offline snapshot exceeds cache budget')}
 }
 // Keep previously selected offline attachments, and locally captured media acknowledged by this checkpoint.
 const retained=new Set([...(old?.ids??[]),...pendingObjects(s.pending?.pages??[]).keys()]);
 for(const id of retained){
  if(ids.has(id)||!remoteEntries.has(id))continue;
  const entry=remoteEntries.get(id)!;
  let bytes=await readPendingObject(s.scope,id);
  if(bytes)writes.set(id,validateObject(bytes,entry));
  else{try{if(old)bytes=await cachedBytes(s.scope,old,entry)}catch{/* optional attachment can be fetched again */}if(bytes&&old?.legacy)writes.set(id,bytes)}
  if(!bytes||total+bytes.length>CACHE_BUDGET){writes.delete(id);continue}
  ids.add(id);total+=bytes.length;
 }
 cachedSize(manifest,ids);
 const snapshot=await makeSnapshot(s.scope,manifest,ids,s.crypto);
 if(s.closed||!await compareSave(snapshot,prior?.revision??null,writes))throw new Error('Offline snapshot changed in another tab');
 s.cache={manifest,ids,revision:snapshot.revision,legacy:null};s.remoteManifest=manifest;s.remotePages=pages;
}

export async function syncVault(s:Session,publish:Publish){
 if(!s.reader||!s.writeAccess||!s.pending||s.syncing||s.closed)return;
 s.syncing=true;
 try{
  await serialize(s,()=>publishView(s,publish,'Synchronizing…'));
  for(let attempt=0;attempt<3;attempt++){
   const current=await s.reader.manifest(s.remoteManifest??undefined);
   if(!current&&s.remoteManifest)throw new Error('Homebase no longer reports a checkpoint; reconnect before publishing');
   const staged=await serialize(s,async()=>{
    const eligible=(s.pending?.pages??[]).filter(page=>!pendingConflict(page,current));
    const changed=eligible.filter(page=>!pendingApplied(page,current));
    const objects=new Map<string,Uint8Array>();
    for(const page of changed)for(const file of filesFor(page))if(objectId(current,file.path)!==file.entry.object_id)
     objects.set(file.entry.object_id,await pendingBytes(s,file.entry));
    return {eligible,changed,objects};
   });
   let head=current;
   if(staged.changed.length){
    for(const page of staged.changed)for(const file of filesFor(page)){
     const bytes=staged.objects.get(file.entry.object_id);
     if(bytes)await s.reader.putObject(file.entry,bytes);
    }
    head=mergeManifest(s.identity.vault,current,staged.changed);
    await s.reader.putManifest(head);
    try{await s.reader.compareLatest(current?.checkpoint??null,head.checkpoint)}catch(err){if(err instanceof HomebaseCheckpointConflict)continue;throw err}
   }
   if(head)await cacheRemote(s,head);
   await serialize(s,async()=>{
    const pending=s.pending?.pages??[];
    const remaining=pending.filter(page=>!pendingApplied(page,head)).map(page=>{
     // Edits saved during upload descend from the locally staged page. Its
     // acknowledged object is now their base, not a conflicting remote edit.
     const acknowledged=staged.eligible.find(old=>old.path===page.path&&old.base===page.base&&pendingApplied(old,head));
     if(!acknowledged)return page;
     return {...page,base:acknowledged.entry.object_id,attachments:page.attachments.map(file=>{
      const old=acknowledged.attachments.find(item=>item.path===file.path&&item.entry.object_id===file.entry.object_id);
      return old?{...file,base:old.entry.object_id}:file;
     })};
    });
    if(JSON.stringify(remaining)!==JSON.stringify(pending))await persist(s,remaining);
    const conflicts=remaining.some(page=>pendingConflict(page,head));
    await publishView(s,publish,conflicts?'Some local edits conflict with Homebase. Review them before syncing.':remaining.length?'Local edits pending.':'All local edits synced.');
   });
   return;
  }
  throw new Error('Homebase changed repeatedly; local edits remain pending');
 }catch(err){
  if(err instanceof HomebaseAccessError){s.reader?.close();s.reader=null;s.writeAccess=false}
  if(!s.closed)await serialize(s,()=>publishView(s,publish,(err instanceof Error?err.message:'Sync failed')+'. Local edits are retained.')).catch(()=>{})
 }
 finally{s.syncing=false;if(!s.closed&&s.view){s.view={...s.view,syncing:false};publish(s.view)}}
}

export function resolvePendingConflict(s:Session,path:string,keepLocal:boolean,publish:Publish){
 return serialize(s,async()=>{
  if(!s.pending)throw new Error('No pending edits');
  const page=s.pending.pages.find(item=>item.path===path);if(!page)return;
  const pages=s.pending.pages.filter(item=>item.path!==path);
  if(keepLocal)pages.push({...page,base:objectId(s.remoteManifest,path),attachments:page.attachments.map(file=>({...file,base:objectId(s.remoteManifest,file.path)}))});
  await persist(s,pages);await publishView(s,publish,keepLocal?'Local version queued for sync.':'Server version restored.');
 });
}
