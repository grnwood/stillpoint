import {test} from 'node:test';
import assert from 'node:assert/strict';
import {digest,parseManifest} from '../src/protocol.ts';
import {makeSnapshot,decodeSnapshot,cachedSize,validateObject} from '../src/snapshot.ts';
import {sealManifest,openManifest} from '../src/cacheCrypto.ts';
import type {VaultCrypto} from '../src/workerClient.ts';
const scope='a'.repeat(64),vault='vault',key=new Uint8Array(32).fill(3);
const enc=new TextEncoder(),bytes=new Uint8Array(48).fill(8),id=digest(bytes);
const manifestBytes=enc.encode(JSON.stringify({schema_version:1,vault_id:vault,entries:{'A/A.md':{size:3,mtime:0,kind:'file',object_id:id}}}));
const manifest=parseManifest(manifestBytes,digest(manifestBytes),vault);
const worker={sealManifest:async(s:string,r:string,p:Uint8Array)=>sealManifest(key,s,r,p),openManifest:async(s:string,r:string,n:Uint8Array,c:Uint8Array)=>openManifest(key,s,r,n,c)} as unknown as VaultCrypto;
test('partitioned snapshot authenticates exact membership, does not embed objects',async()=>{
 const record=await makeSnapshot(scope,manifest,[id,id],worker);
 assert.equal(record.version,2);assert.deepEqual(record.objectIds,[id]);assert.ok(!('objects' in record));
 const opened=await decodeSnapshot(scope,vault,record,worker);
 assert.equal(opened.manifest.checkpoint,manifest.checkpoint);assert.deepEqual([...opened.ids],[id]);
 await assert.rejects(decodeSnapshot(scope,vault,{...record,objectIds:[]},worker),/membership/);
 await assert.rejects(decodeSnapshot(scope,vault,{...record,revision:crypto.randomUUID()},worker));
});
test('legacy v1 authenticated envelope remains readable and can migrate',async()=>{
 const revision=crypto.randomUUID(),plain=new Uint8Array(64+manifestBytes.length);
 plain.set(enc.encode(manifest.checkpoint));plain.set(manifestBytes,64);
 const old={id:scope,revision,...sealManifest(key,scope,revision,plain),objects:[{id,bytes}]};
 const decoded=await decodeSnapshot(scope,vault,old,worker);
 assert.deepEqual(decoded.legacy?.get(id),bytes);
 const migrated=await makeSnapshot(scope,decoded.manifest,decoded.ids,worker);
 assert.deepEqual(migrated.objectIds,[id]);assert.equal((await decodeSnapshot(scope,vault,migrated,worker)).legacy,null);
});
test('reject wrong ciphertext or unknown membership',()=>{
 assert.equal(cachedSize(manifest,[id]),48);
 assert.throws(()=>cachedSize(manifest,['b'.repeat(64)]),/Unknown/);
 const e=manifest.entries.get('A/A.md')!;
 assert.equal(validateObject(bytes,e),bytes);assert.throws(()=>validateObject(bytes.slice(1),e),/integrity/);
});
