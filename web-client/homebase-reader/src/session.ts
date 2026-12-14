import {HomebaseReader,isPage} from './protocol.ts';
import type {Manifest,Entry} from './protocol.ts';
import {VaultCrypto} from './workerClient.ts';
import {readSlot,isSnapshot,compareSave} from './cache.ts';
import {makeSnapshot,decodeSnapshot} from './snapshot.ts';
import type {Page} from './views.ts';

export type Session={scope:string;label:string;reader:HomebaseReader|null;crypto:VaultCrypto;cached:Map<string,Uint8Array>};
export type VaultView={scope:string;label:string;online:boolean;manifest:Manifest|null;pages:Page[];failures:string[];progress:{done:number;total:number};status:'hydrating'|'ready';message:string};
export type Connection={scope:string;label:string;base:string;vault:string;username:string;password:string;passphrase:string;online:boolean;keep:boolean};
const utf8=new TextDecoder('utf-8',{fatal:true});
export function createSession(c:Connection):Session{
 return {scope:c.scope,label:c.label,reader:c.online?new HomebaseReader(c.base,c.vault):null,crypto:new VaultCrypto(),cached:new Map()};
}
export function closeSession(s:Session){s.reader?.close();s.crypto.close();s.cached.clear()}
export async function readObject(s:Session,entry:Entry){
 const encrypted=s.cached.get(entry.object_id)??await s.reader?.object(entry);
 return encrypted?await s.crypto.decrypt(encrypted,entry):null;
}
export async function loadSession(s:Session,c:Connection,active:()=>boolean,publish:(view:VaultView)=>void,progress:(text:string)=>void){
 let prior:Awaited<ReturnType<typeof readSlot>>,cacheError=false;
 if(c.keep||!c.online){
  try{prior=await readSlot(c.scope)}catch{if(!c.online)throw new Error('Offline storage unavailable');cacheError=true}
 }
 if(!active())return;
 if(c.online){try{await s.reader!.connect(c.username,c.password)}finally{c.password=''}}
 if(!active())return;
 try{await s.crypto.unlock(c.passphrase,c.vault)}finally{c.passphrase=''}
 if(!active())return;
 let snapshot:Manifest|null=null,sampleVerified=false;
 if(!c.online){
  if(!isSnapshot(prior))throw new Error('No offline copy for this server, account and vault');
  const {manifest,objects}=await decodeSnapshot(c.scope,c.vault,prior,s.crypto);
  if(!active())return;
  snapshot=manifest;s.cached=objects;sampleVerified=true;
 }else{
  progress('Reading latest checkpoint…');
  snapshot=await s.reader!.manifest();
  if(!active())return;
  if(snapshot){
   const entries=[...snapshot.entries].filter(([path])=>isPage(path));
   const sample=[...(entries.length?entries:snapshot.entries)].sort((a,b)=>a[1].size-b[1].size)[0];
   if(sample){
    const bytes=await s.reader!.object(sample[1]),plain=await s.crypto.decrypt(bytes,sample[1]);plain.fill(0);
    if(!active())return;
    s.cached.set(sample[1].object_id,bytes);sampleVerified=true;
   }
  }
 }
 const entries=[...(snapshot?.entries??new Map<string,Entry>())].filter(([path])=>isPage(path)).sort(([a],[b])=>a.localeCompare(b));
 const pages:Page[]=[],failures:string[]=[];
 let done=0,hydratedBytes=0,cacheBytes=[...s.cached.values()].reduce((n,b)=>n+b.length,0);
 const view=(status:VaultView['status'],message:string):VaultView=>({scope:s.scope,label:s.label,online:c.online,manifest:snapshot,pages:[...pages],failures:[...failures],progress:{done,total:entries.length},status,message});
 if(!active())return;
 publish(view('hydrating',c.online?'Hydrating Markdown…':'Opening cached Markdown…'));
 for(const [path,entry] of entries){
  if(!active())return;
  try{
   if(hydratedBytes+entry.size>64*1024*1024)throw new Error('Session hydration limit');
   const bytes=s.cached.get(entry.object_id)??await s.reader?.object(entry);
   if(!bytes)throw new Error('Page not cached');
   const plain=await s.crypto.decrypt(bytes,entry);
   try{
    if(!active())return;
    const text=utf8.decode(plain);
    if(c.keep&&!cacheError&&!s.cached.has(entry.object_id)){
     if(cacheBytes+bytes.length>70*1024*1024)throw new Error('Cache budget exceeded');
     s.cached.set(entry.object_id,bytes);cacheBytes+=bytes.length;
    }
    pages.push({path,text});hydratedBytes+=entry.size;
   }finally{plain.fill(0)}
  }catch{if(!active())return;failures.push(path)}
  done++;if(active())publish(view('hydrating',c.online?'Hydrating Markdown…':'Opening cached Markdown…'));
 }
 let result=c.online?(failures.length?'Partial hydration: some pages could not be read.':sampleVerified?'Read-only snapshot loaded.':snapshot?'Empty checkpoint. Passphrase not verified.':'No published checkpoint in this vault. Passphrase not verified; prior offline copy not changed.'):(failures.length?'Offline snapshot partially available. Some cached pages are unavailable.':'Offline snapshot loaded. It may be older than Homebase.');
 if(c.keep){
  if(cacheError)result+=' Offline storage unavailable; prior copy not changed.';
  else if(!snapshot||!sampleVerified||failures.length)result+=' Offline copy not replaced (unverified or partial hydration).';
  else{
   try{
    const record=await makeSnapshot(c.scope,snapshot,s.cached,s.crypto);
    if(!active())return;
    result+=await compareSave(record,prior?.revision??null)?' Encrypted offline copy saved.':' Offline copy changed in another tab; this snapshot was not saved.';
   }catch{result+=' Offline save failed; prior copy retained.'}
  }
 }
 if(active())publish(view('ready',result));
}
