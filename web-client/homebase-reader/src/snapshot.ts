import {digest,parseManifest} from './protocol.ts';
import type {Manifest} from './protocol.ts';
import type {Snapshot,CachedObject} from './cache.ts';
import type {VaultCrypto} from './workerClient.ts';
const encoder=new TextEncoder(), decoder=new TextDecoder('utf-8',{fatal:true});
export async function makeSnapshot(scope:string,manifest:Manifest,objects:Map<string,Uint8Array>,cryptoWorker:VaultCrypto):Promise<Snapshot>{
 const revision=crypto.randomUUID(),plain=new Uint8Array(64+manifest.bytes.length);
 plain.set(encoder.encode(manifest.checkpoint));plain.set(manifest.bytes,64);
 try{
  const envelope=await cryptoWorker.sealManifest(scope,revision,plain);
  return {id:scope,revision,...envelope,objects:[...objects].map(([id,bytes])=>({id,bytes}))};
 }finally{plain.fill(0)}
}
export async function decodeSnapshot(scope:string,vault:string,slot:Snapshot,cryptoWorker:VaultCrypto){
 if(slot.id!==scope||!(slot.nonce instanceof Uint8Array)||!(slot.sealed instanceof Uint8Array)||!Array.isArray(slot.objects))
  throw new Error('Invalid cached snapshot');
 const plain=await cryptoWorker.openManifest(scope,slot.revision,slot.nonce,slot.sealed);
 try{
  if(plain.length<64)throw new Error('Invalid cached manifest');
  const manifest=parseManifest(plain.slice(64),decoder.decode(plain.subarray(0,64)),vault);
  const expected=new Map([...manifest.entries.values()].map(e=>[e.object_id,e.size]));
  const objects=new Map<string,Uint8Array>();
  let size=0;
  for(const item of slot.objects as CachedObject[]){
   if(!item||!(item.bytes instanceof Uint8Array)||!expected.has(item.id)||objects.has(item.id)||item.bytes.length!==expected.get(item.id)!+45||digest(item.bytes)!==item.id)
    throw new Error('Cached object failed integrity check');
   size+=item.bytes.length;if(size>70*1024*1024)throw new Error('Cached object budget exceeded');
   objects.set(item.id,item.bytes);
  }
  return {manifest,objects};
 }finally{plain.fill(0)}
}
