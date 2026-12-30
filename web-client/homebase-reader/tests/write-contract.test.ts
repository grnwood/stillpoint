import assert from 'node:assert/strict';
import {test} from 'node:test';
import {encrypt,decrypt} from '../src/crypto.ts';
import {digest,hex} from '../src/protocol.ts';
import {mergeManifest,pendingApplied,pendingConflict} from '../src/write-session.ts';
import type {PendingPage} from '../src/write-session.ts';

const text=new TextEncoder();
const entry=(value:string)=>({kind:'file' as const,size:value.length,mtime:1,object_id:digest(text.encode(value))});

test('wire encryption matches desktop SPHB1 deterministic envelope',()=>{
 const key=new Uint8Array(32).fill(7),plain=text.encode('mobile draft');
 const encrypted=encrypt(key,plain);
 assert.equal(hex(encrypted),'5350484231e5b21f3b5affbfbf6030ba6bd70d3e9c9bdb2daba4772bcf452cd20690736fff137ae36bf30611a8c9f391043c723b0da6d4229a');
 assert.deepEqual(decrypt(key,encrypted,digest(encrypted),plain.length),plain);
});

test('unrelated remote files survive publication and divergent same-page edits conflict',()=>{
 const base:PendingPage={path:'Page/Page.md',base:null,entry:entry('one'),attachments:[]};
 const other:PendingPage={path:'Other/Other.md',base:null,entry:entry('remote'),attachments:[]};
 const remote=mergeManifest('vault',null,[base,other]);
 const local:PendingPage={...base,base:base.entry.object_id,entry:entry('two')};
 assert.equal(pendingConflict(local,remote),false);
 const updated=mergeManifest('vault',remote,[local]);
 assert.equal(updated.entries.get(other.path)?.object_id,other.entry.object_id);
 assert.equal(pendingApplied(local,updated),true);
 assert.equal(pendingConflict({...local,entry:entry('three')},updated),true);
});
