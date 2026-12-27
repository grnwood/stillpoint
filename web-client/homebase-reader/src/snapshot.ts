import {digest,parseManifest} from './protocol.ts';
import type {Manifest,Entry} from './protocol.ts';
import {isPartitioned,readCachedObject} from './cache.ts';
import type {Snapshot,LegacySnapshot} from './cache.ts';
import type {VaultCrypto} from './workerClient.ts';
const encoder=new TextEncoder(), decoder=new TextDecoder('utf-8',{fatal:true});
export const CACHE_BUDGET=70*1024*1024;
export type OpenSnapshot={manifest:Manifest;ids:Set<string>;revision:string;legacy:Map<string,Uint8Array>|null};
export function objectEntries(manifest:Manifest){
 const result=new Map<string,Entry>();
 for(const entry of manifest.entries.values()){
  const old=result.get(entry.object_id);
  if(old&&old.size!==entry.size)throw new Error('Conflicting object sizes');
  result.set(entry.object_id,entry);
 }
 return result;
}
export function validateObject(bytes:Uint8Array|undefined,entry:Entry):Uint8Array{
 if(!(bytes instanceof Uint8Array)||bytes.length!==entry.size+45||digest(bytes)!==entry.object_id)throw new Error('Cached object failed integrity check');
 return bytes;
}
export function cachedSize(manifest:Manifest,ids:Iterable<string>){
 const entries=objectEntries(manifest);let size=0;
 for(const id of ids){const entry=entries.get(id);if(!entry)throw new Error('Unknown cached object');size+=entry.size+45;if(size>CACHE_BUDGET)throw new Error('Cached object budget exceeded')}
 return size;
}
export async function makeSnapshot(scope:string,manifest:Manifest,ids:Iterable<string>,cryptoWorker:VaultCrypto):Promise<Snapshot>{
 const objectIds=[...new Set(ids)].sort();cachedSize(manifest,objectIds);
 const revision=crypto.randomUUID(),header=encoder.encode(manifest.checkpoint+'\n'+JSON.stringify(objectIds)+'\n'),plain=new Uint8Array(header.length+manifest.bytes.length);
 plain.set(header);plain.set(manifest.bytes,header.length);
 try{return {id:scope,version:2,revision,...await cryptoWorker.sealManifest(scope,revision,plain),objectIds}}
 finally{plain.fill(0)}
}
export async function decodeSnapshot(scope:string,vault:string,slot:Snapshot|LegacySnapshot,cryptoWorker:VaultCrypto):Promise<OpenSnapshot>{
 if(slot.id!==scope||!(slot.nonce instanceof Uint8Array)||!(slot.sealed instanceof Uint8Array))throw new Error('Invalid cached snapshot');
 const plain=await cryptoWorker.openManifest(scope,slot.revision,slot.nonce,slot.sealed);
 try{
  if(plain.length<64)throw new Error('Invalid cached manifest');
  let manifest:Manifest, ids:Set<string>,legacy:Map<string,Uint8Array>|null=null;
  if(isPartitioned(slot)){
   const end=plain.indexOf(10,65);
   if(plain[64]!==10||end<0||!Array.isArray(slot.objectIds))throw new Error('Invalid cached manifest');
   const sealedIds:unknown=JSON.parse(decoder.decode(plain.subarray(65,end)));
   if(!Array.isArray(sealedIds)||sealedIds.some(x=>typeof x!=='string')||JSON.stringify(sealedIds)!==JSON.stringify(slot.objectIds)||new Set(sealedIds).size!==sealedIds.length)throw new Error('Cached object membership failed integrity check');
   ids=new Set(sealedIds);manifest=parseManifest(plain.slice(end+1),decoder.decode(plain.subarray(0,64)),vault);
  }else{
   if(!Array.isArray(slot.objects))throw new Error('Invalid cached snapshot');
   manifest=parseManifest(plain.slice(64),decoder.decode(plain.subarray(0,64)),vault);
   const expected=objectEntries(manifest);legacy=new Map();
   for(const item of slot.objects){
    if(!item||!expected.has(item.id)||legacy.has(item.id))throw new Error('Cached object failed integrity check');
    legacy.set(item.id,validateObject(item.bytes,expected.get(item.id)!));
   }
   ids=new Set(legacy.keys());
  }
  cachedSize(manifest,ids);
  return {manifest,ids,revision:slot.revision,legacy};
 }finally{plain.fill(0)}
}
export async function cachedBytes(scope:string,opened:OpenSnapshot,entry:Entry){
 if(!opened.ids.has(entry.object_id))return undefined;
 return validateObject(opened.legacy?.get(entry.object_id)??await readCachedObject(scope,entry.object_id),entry);
}
