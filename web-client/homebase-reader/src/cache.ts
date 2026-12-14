// Read-only encrypted snapshot cache. No credentials or plaintext paths are stored.
import {digest,serverUrl,validateVaultId} from './protocol.ts';
export type CachedObject={id:string;bytes:Uint8Array};
export type Snapshot={id:string;revision:string;nonce:Uint8Array;sealed:Uint8Array;objects:CachedObject[]};
type Tombstone={id:string;revision:string;forgotten:true};
export type Slot=Snapshot|Tombstone;
const DB='stillpoint-homebase-reader-v1', STORE='snapshots';
export function cacheScope(server:string,vault:string,username:string){
  const user=username.trim();
  if(!user)throw new Error('Homebase username required');
  return digest(new TextEncoder().encode(JSON.stringify(['sp-reader-scope-v1',serverUrl(server),validateVaultId(vault),user])));
}
function request<T>(req:IDBRequest<T>):Promise<T>{
  return new Promise((resolve,reject)=>{req.onsuccess=()=>resolve(req.result);req.onerror=()=>reject(req.error||new Error('Cache request failed'))});
}
function completion(tx:IDBTransaction){
  return new Promise<void>((resolve,reject)=>{tx.oncomplete=()=>resolve();tx.onabort=()=>reject(tx.error||new Error('Cache transaction aborted'));tx.onerror=()=>reject(tx.error||new Error('Cache transaction failed'))});
}
async function db():Promise<IDBDatabase>{
  const req=indexedDB.open(DB,1);
  req.onupgradeneeded=()=>req.result.createObjectStore(STORE,{keyPath:'id'});
  return request(req);
}
export async function readSlot(scope:string):Promise<Slot|undefined>{
  const d=await db();
  try{return await request(d.transaction(STORE).objectStore(STORE).get(scope))}finally{d.close()}
}
export function isSnapshot(slot:Slot|undefined):slot is Snapshot{
  return !!slot&&!('forgotten' in slot);
}
export async function compareSave(snapshot:Snapshot,expected:string|null):Promise<boolean>{
  const d=await db();
  try{
    const tx=d.transaction(STORE,'readwrite'),done=completion(tx);
    // Observe transaction rejection even if a request rejects first.
    void done.catch(()=>{});
    const store=tx.objectStore(STORE);
    const prior=await request(store.get(snapshot.id)) as Slot|undefined;
    if((prior?.revision??null)!==expected){await done;return false}
    store.put(snapshot);
    await done;return true;
  }finally{d.close()}
}
export async function forget(scope:string){
  const d=await db();
  try{
    const tx=d.transaction(STORE,'readwrite'),done=completion(tx);
    // Observe transaction rejection even if a request rejects first.
    void done.catch(()=>{});
    // Tombstone invalidates an in-flight writer, including first hydration.
    tx.objectStore(STORE).put({id:scope,revision:crypto.randomUUID(),forgotten:true} satisfies Tombstone);
    await done;
  }finally{d.close()}
}
