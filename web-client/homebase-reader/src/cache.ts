// Encrypted snapshots only; records are partitioned by opaque scope and ciphertext ID.
import {digest,serverUrl,validateVaultId} from './protocol.ts';
export type CachedObject={id:string;bytes:Uint8Array};
type Header={id:string;revision:string;nonce:Uint8Array;sealed:Uint8Array};
export type LegacySnapshot=Header&{objects:CachedObject[]};
export type Snapshot=Header&{version:2;objectIds:string[]};
type Tombstone={id:string;revision:string;forgotten:true};
export type Slot=Snapshot|LegacySnapshot|Tombstone;
const DB='stillpoint-homebase-reader-v1', STORE='snapshots', OBJECTS='objects';
export function cacheScope(server:string,vault:string,username:string){
 const user=username.trim();if(!user)throw new Error('Homebase username required');
 return digest(new TextEncoder().encode(JSON.stringify(['sp-reader-scope-v1',serverUrl(server),validateVaultId(vault),user])));
}
function request<T>(req:IDBRequest<T>):Promise<T>{
 return new Promise((resolve,reject)=>{req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error||new Error('Cache request failed'))});
}
function completion(tx:IDBTransaction){
 return new Promise<void>((resolve,reject)=>{tx.oncomplete=()=>resolve();tx.onabort=()=>reject(tx.error||new Error('Cache transaction aborted'));tx.onerror=()=>reject(tx.error||new Error('Cache transaction failed'))});
}
async function db():Promise<IDBDatabase>{
 const req=indexedDB.open(DB,2);
 req.onupgradeneeded=()=>{
  if(!req.result.objectStoreNames.contains(STORE))req.result.createObjectStore(STORE,{keyPath:'id'});
  if(!req.result.objectStoreNames.contains(OBJECTS))req.result.createObjectStore(OBJECTS,{keyPath:['scope','id']});
 };
 // Old open tabs must release their database handle for schema upgrades.
 const d=await request(req);d.onversionchange=()=>d.close();return d;
}
export async function readSlot(scope:string):Promise<Slot|undefined>{
 const d=await db();try{return await request(d.transaction(STORE).objectStore(STORE).get(scope))}finally{d.close()}
}
export function isSnapshot(slot:Slot|undefined):slot is Snapshot|LegacySnapshot{return !!slot&&!('forgotten' in slot)}
export function isPartitioned(slot:Snapshot|LegacySnapshot):slot is Snapshot{return 'version' in slot&&slot.version===2}
// Membership is authenticated by the caller's opened snapshot. Immutable object
// IDs are verified against its manifest on every read; no large header cloning
// per object. A concurrent forget removes rows; it cannot resurrect them.
export async function readCachedObject(scope:string,id:string):Promise<Uint8Array|undefined>{
 const d=await db();
 try{
  const row=await request(d.transaction(OBJECTS).objectStore(OBJECTS).get([scope,id]));
  return row?.bytes instanceof Uint8Array?row.bytes:undefined;
 }finally{d.close()}
}
const scopeRange=(scope:string)=>IDBKeyRange.bound([scope,''],[scope,'\uffff']);
/** Atomically publish metadata and changed objects, retaining only authenticated membership.
 * No writes occur on revision mismatch; any failure aborts the whole transaction. */
export async function compareSave(snapshot:Snapshot,expected:string|null,writes:Map<string,Uint8Array>):Promise<boolean>{
 const d=await db();
 try{
  const tx=d.transaction([STORE,OBJECTS],'readwrite'),done=completion(tx);void done.catch(()=>{});
  try{
   const store=tx.objectStore(STORE),objects=tx.objectStore(OBJECTS);
   const prior=await request(store.get(snapshot.id)) as Slot|undefined;
   if((prior?.revision??null)!==expected){await done;return false}
   const ids=new Set(snapshot.objectIds);
   if(ids.size!==snapshot.objectIds.length)throw new Error('Duplicate cached object');
   for(const id of ids){
    const bytes=writes.get(id);
    if(bytes)objects.put({scope:snapshot.id,id,bytes});
    else if(!await request(objects.getKey([snapshot.id,id])))throw new Error('Missing retained object');
   }
   for(const key of await request(objects.getAllKeys(scopeRange(snapshot.id)))){
    if(!Array.isArray(key)||!ids.has(String(key[1])))objects.delete(key);
   }
   store.put(snapshot);
   await done;return true;
  }catch(err){try{tx.abort()}catch{/* already completed */}throw err}
 }finally{d.close()}
}
export async function forget(scope:string){
 const d=await db();
 try{
  const tx=d.transaction([STORE,OBJECTS],'readwrite'),done=completion(tx);void done.catch(()=>{});
  tx.objectStore(OBJECTS).delete(scopeRange(scope));
  tx.objectStore(STORE).put({id:scope,revision:crypto.randomUUID(),forgotten:true} satisfies Tombstone);
  await done;
 }finally{d.close()}
}
