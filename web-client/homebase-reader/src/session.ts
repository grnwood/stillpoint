import {HomebaseReader,HomebaseAccessError,isPage} from './protocol.ts';
import type {Manifest,Entry} from './protocol.ts';
import {VaultIndex} from './indexClient.ts';
import type {ScopedTask} from './views.ts';
import {VaultCrypto} from './workerClient.ts';
import {readSlot,isSnapshot,compareSave,readPendingObject} from './cache.ts';
import {makeSnapshot,decodeSnapshot,cachedBytes,cachedSize,objectEntries,CACHE_BUDGET} from './snapshot.ts';
import type {OpenSnapshot} from './snapshot.ts';
import type {Identity} from './privateRecords.ts';
import type {Page} from './views.ts';
import type {PendingState} from './write-session.ts';

export type Session={scope:string;label:string;identity:Identity;reader:HomebaseReader|null;crypto:VaultCrypto;index:VaultIndex;cache:OpenSnapshot|null;closed:boolean;cacheBusy:boolean;preferencesRevision?:string|null;writeMode:boolean;writeAccess:boolean;pending:PendingState|null;remoteManifest:Manifest|null;remotePages:Page[];view:VaultView|null;work:Promise<unknown>;syncing:boolean};
export type VaultView={scope:string;label:string;online:boolean;manifest:Manifest|null;pages:Page[];tasks:ScopedTask[];failures:string[];progress:{done:number;total:number};status:'hydrating'|'ready';message:string;cachedIds:string[];cacheWritable:boolean;reused:number;fetched:number;writable?:boolean;pendingPaths?:string[];conflicts?:string[];syncing?:boolean};
export type Connection={scope:string;label:string;base:string;vault:string;username:string;password:string;passphrase:string;online:boolean;keep:boolean;writable?:boolean};
const utf8=new TextDecoder('utf-8',{fatal:true});
export function createSession(c:Connection,worker?:VaultCrypto):Session{
 return {scope:c.scope,label:c.label,identity:{base:c.base,vault:c.vault,username:c.username,label:c.label},reader:c.online?new HomebaseReader(c.base,c.vault,fetch.bind(globalThis),!!c.writable):null,crypto:worker??new VaultCrypto(),index:new VaultIndex(),cache:null,closed:false,cacheBusy:false,writeMode:!!c.writable,writeAccess:false,pending:null,remoteManifest:null,remotePages:[],view:null,work:Promise.resolve(),syncing:false};
}
export function closeSession(s:Session){s.closed=true;s.reader?.close();s.crypto.close();s.index.close();s.cache=null;s.pending=null;s.remoteManifest=null;s.remotePages=[];s.view=null}
export async function readObject(s:Session,entry:Entry){
 let encrypted:Uint8Array|undefined;
 try{if(s.writeMode)encrypted=await readPendingObject(s.scope,entry.object_id)}catch(err){if(!s.reader)throw err}
 try{if(!encrypted&&s.cache)encrypted=await cachedBytes(s.scope,s.cache,entry)}catch(err){if(!s.reader)throw err}
 encrypted??=await s.reader?.object(entry);
 return encrypted?await s.crypto.decrypt(encrypted,entry):null;
}
/** Explicit snapshot-bound attachment caching; current ciphertext only, no remote writes. */
export async function setAttachmentCached(s:Session,manifest:Manifest,entry:Entry,keep:boolean){
 if(s.closed||!s.reader||s.cacheBusy||!s.cache||s.cache.legacy||s.cache.manifest.checkpoint!==manifest.checkpoint)throw new Error('Save a complete online snapshot first');
 // An object shared with a page is necessary for offline page hydration.
 if([...manifest.entries].some(([path,e])=>isPage(path)&&e.object_id===entry.object_id))throw new Error('This object is required by an offline page');
 s.cacheBusy=true;
 try{
  const old=s.cache,ids=new Set(old.ids),writes=new Map<string,Uint8Array>();
  if(keep){
   ids.add(entry.object_id);cachedSize(manifest,ids);
   const bytes=await s.reader.object(entry),plain=await s.crypto.decrypt(bytes,entry);plain.fill(0);
   writes.set(entry.object_id,bytes);
  }else ids.delete(entry.object_id);
  const next=await makeSnapshot(s.scope,manifest,ids,s.crypto);
  if(s.closed)throw new Error('Vault locked');
  if(!await compareSave(next,old.revision,writes))throw new Error('Offline copy changed in another tab; reconnect before changing it');
  if(!s.closed)s.cache={manifest,ids,revision:next.revision,legacy:null};
  return [...ids];
 }finally{s.cacheBusy=false}
}
export async function loadSession(s:Session,c:Connection,active:()=>boolean,publish:(view:VaultView)=>void,progress:(text:string)=>void,preUnlocked=false){
 if(c.writable&&c.online)c.keep=true;
 let prior:Awaited<ReturnType<typeof readSlot>>,cacheError=false,old:OpenSnapshot|null=null;
 if(c.keep||!c.online){
  try{prior=await readSlot(c.scope)}catch{if(!c.online)throw new Error('Offline storage unavailable');cacheError=true}
 }
 if(!active())return;
 if(c.online){try{
  await s.reader!.connect(c.username,c.password);
  if(c.writable){
   s.writeAccess=await s.reader!.writeAccess();
   if(s.label===c.vault&&s.reader!.vaultName){s.label=s.reader!.vaultName;s.identity.label=s.label}
  }
 }finally{c.password=''}}
 if(!active())return;
 try{if(!preUnlocked)await s.crypto.unlock(c.passphrase,c.vault)}finally{c.passphrase=''}
 if(!active())return;
 if(isSnapshot(prior)){
  try{old=await decodeSnapshot(c.scope,c.vault,prior,s.crypto);s.cache=old}
  catch(err){if(!c.online)throw err;/* remote authenticated hydration can repair an invalid local cache */}
 }
 if(!active())return;
 let snapshot:Manifest|null=null,sampleVerified=false,reused=0,fetched=0;
 const writes=new Map<string,Uint8Array>(),ids=new Set<string>();
 let cacheBytes=0,cacheTooLarge=false;
 let sampleBuffer:{id:string;bytes:Uint8Array}|null=null;
 function retain(entry:Entry,bytes:Uint8Array,existing:boolean){
  if(!c.keep||cacheError||cacheTooLarge||ids.has(entry.object_id))return;
  if(cacheBytes+bytes.length>CACHE_BUDGET){cacheTooLarge=true;writes.clear();ids.clear();return}
  ids.add(entry.object_id);cacheBytes+=bytes.length;
  if(!existing||old?.legacy)writes.set(entry.object_id,bytes);
 }
 async function obtain(entry:Entry){
  if(sampleBuffer?.id===entry.object_id)return sampleBuffer.bytes;
  const staged=writes.get(entry.object_id);
  if(staged)return staged;
  let bytes:Uint8Array|undefined;
  try{if(old)bytes=await cachedBytes(s.scope,old,entry)}catch(err){if(!c.online)throw err}
  if(bytes){reused++;retain(entry,bytes,true);return bytes}
  bytes=await s.reader?.object(entry);
  if(bytes){fetched++;retain(entry,bytes,false)}
  return bytes;
 }
 if(!c.online){
  if(!old)throw new Error('No offline copy for this server, account and vault');
  // Verify the exact signed membership before publishing any decrypted content.
  const expected=objectEntries(old.manifest);
  for(const id of old.ids){
   if(!active())return;
   await cachedBytes(s.scope,old,expected.get(id)!);
  }
  snapshot=old.manifest;s.cache=old;sampleVerified=true;
 }else{
  progress('Reading latest checkpoint…');
  snapshot=await s.reader!.manifest(old?.manifest);
  if(!active())return;
  if(snapshot){
   const entries=[...snapshot.entries].filter(([path])=>isPage(path));
   const sample=[...(entries.length?entries:snapshot.entries)].sort((a,b)=>a[1].size-b[1].size)[0];
   if(sample){
    const bytes=await obtain(sample[1]);if(!bytes)throw new Error('Key check object missing');
    const plain=await s.crypto.decrypt(bytes,sample[1]);plain.fill(0);
    if(!active())return;sampleVerified=true;sampleBuffer={id:sample[1].object_id,bytes};
   }
  }
 }
 const entries=[...(snapshot?.entries??new Map<string,Entry>())].filter(([path])=>isPage(path)).sort(([a],[b])=>a.localeCompare(b));
 const pages:Page[]=[],tasks:ScopedTask[]=[],failures:string[]=[];
 let done=0,hydratedBytes=0;
 const view=(status:VaultView['status'],message:string):VaultView=>({scope:s.scope,label:s.label,online:c.online,manifest:snapshot,pages:[...pages],tasks:[...tasks],failures:[...failures],progress:{done,total:entries.length},status,message,cachedIds:[...(s.cache?.ids??[])],cacheWritable:status==='ready'&&!!s.reader&&!!s.cache&&!s.cache.legacy,reused,fetched});
 if(!active())return;
 publish(view('hydrating',c.online?'Hydrating Markdown…':'Opening cached Markdown…'));
 for(const [path,entry] of entries){
  if(!active())return;
  try{
   if(hydratedBytes+entry.size>64*1024*1024)throw new Error('Session hydration limit');
   const bytes=await obtain(entry);if(!bytes)throw new Error('Page not cached');
   const plain=await s.crypto.decrypt(bytes,entry);
   try{if(!active())return;const text=utf8.decode(plain),projected=await s.index.add(path,text);if(!active())return;pages.push({path,text});tasks.push(...projected.map(t=>({...t,scope:s.scope,vaultLabel:s.label,path})));hydratedBytes+=entry.size}finally{plain.fill(0)}
  }catch(err){if(!active())return;if(err instanceof HomebaseAccessError)throw err;failures.push(path)}
  done++;
  // Avoid rebuilding every cross-vault projection on each individual page.
  if(active()&&(done%32===0||done===entries.length))publish(view('hydrating',c.online?'Hydrating Markdown…':'Opening cached Markdown…'));
 }
 let result=c.online?(failures.length?'Partial hydration: some pages could not be read.':sampleVerified?'Read-only snapshot loaded.':snapshot?'Empty checkpoint. Passphrase not verified.':'No published checkpoint in this vault. Passphrase not verified; prior offline copy not changed.'):(failures.length?'Offline snapshot partially available. Some cached pages are unavailable.':'Offline snapshot loaded. It may be older than Homebase.');
 if(c.keep){
  if(cacheError)result+=' Offline storage unavailable; prior copy not changed.';
  else if(!snapshot||!sampleVerified||failures.length||cacheTooLarge)result+=' Offline copy not replaced (unverified, partial hydration or cache budget exceeded).';
  else{
   try{
    // Retain user-selected media only while its exact immutable ciphertext still occurs in the head.
    const current=objectEntries(snapshot);
    for(const id of old?.ids??[]){
     if(!active())return;
     if(ids.has(id)||!current.has(id))continue;
     const entry=current.get(id)!;
     try{const bytes=await cachedBytes(s.scope,old!,entry);if(bytes)retain(entry,bytes,true)}catch{/* corrupt optional cached file is not retained */}
     if(cacheTooLarge)break;
    }
    if(cacheTooLarge)throw new Error('Cache budget exceeded');
    const record=await makeSnapshot(c.scope,snapshot,ids,s.crypto);
    if(!active())return;
    if(await compareSave(record,prior?.revision??null,writes)){
     if(active())s.cache={manifest:snapshot,ids:new Set(ids),revision:record.revision,legacy:null};
     result+=' Encrypted offline copy saved.';
    }else result+=' Offline copy changed in another tab; this snapshot was not saved.';
   }catch{result+=' Offline save failed; prior copy retained.'}
  }
 }
 writes.clear();sampleBuffer=null;
 if(active()){
  s.remoteManifest=snapshot;s.remotePages=[...pages];
  s.view=view('ready',result);publish(s.view);
 }
}
