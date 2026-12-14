import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import {HomebaseReader,digest,isPage,parseManifest,serverUrl,validateVaultId} from '../src/protocol.ts';
import {projectTasks} from '../src/tasks.ts';
const enc=new TextEncoder();
const obj=new Uint8Array(45);
const entry={size:0,mtime:123,kind:'file' as const,object_id:digest(obj)};
const contents=(entries:object,vault='fixture')=>enc.encode(JSON.stringify({schema_version:1,vault_id:vault,entries}));
const manifest=contents({'A/A.md':entry,'A/audio.m4a':entry,'.stillpoint-mobile-v1.json':entry});
const hash=digest(manifest);
const reply=(x:object,status=200)=>new Response(JSON.stringify(x),{status});
test('HTTPS and explicit loopback only; no URL credentials or path injection via vault',()=>{
 assert.equal(serverUrl('https://example.org/home/'),'https://example.org/home');
 assert.equal(serverUrl('http://127.0.0.1:8000'),'http://127.0.0.1:8000');
 for(const url of ['http://example.org','https://u:p@example.org','https://example.org/?secret=x','file:///tmp/a'])assert.throws(()=>serverUrl(url));
 for(const id of ['..','a/b','%2e%2e'])assert.throws(()=>validateVaultId(id));
});
test('manifest integrity and scope, preserve opaque files',()=>{
 const m=parseManifest(manifest,hash,'fixture');assert.equal(m.entries.size,3);
 assert.equal(m.entries.get('A/audio.m4a')?.object_id,entry.object_id);
 assert.throws(()=>parseManifest(manifest,'0'.repeat(64),'fixture'),/hash/);
 assert.throws(()=>parseManifest(manifest,hash,'other'),/wrong vault/);
});
test('reject unsafe paths and unsupported entries',()=>{
 for(const p of ['../bad','/absolute','A//x','A/./x','A\\x','C:/x']){
  const b=contents({[p]:entry});assert.throws(()=>parseManifest(b,digest(b),'fixture'));
 }
 const b=contents({'A/A.md':{...entry,size:-1}});assert.throws(()=>parseManifest(b,digest(b),'fixture'));
});
test('page namespace matches same-name markdown and legacy text convention',()=>{
 assert.ok(isPage('A/A.md'));assert.ok(isPage('A/B/B.txt'));
 for(const p of ['A.md','A/other.md','.stillpoint/a/a.md','A/A.json'])assert.equal(isPage(p),false);
});
test('read flow refreshes once, no remote mutation requests, no redirect credentials',async()=>{
 let newest='a',refreshes=0;
 const calls:{path:string;method:string}[]=[];
 const fetcher:typeof fetch=async(input,init)=>{
  const p=new URL(String(input)).pathname;calls.push({path:p,method:init!.method!});
  assert.equal(init?.redirect,'error');assert.equal(init?.credentials,'omit');assert.equal(init?.cache,'no-store');
  if(p.endsWith('/connect'))return reply({vault_id:'fixture',token_type:'bearer',access_token:'a',refresh_token:'r'});
  if(p.endsWith('/refresh')){refreshes++;newest='b';return reply({vault_id:'fixture',token_type:'bearer',access_token:'b',refresh_token:'r'});}
  if(p.endsWith('/latest')){
   if(newest==='a')return reply({},401);
   return reply({schema_version:1,vault_id:'fixture',checkpoint_id:hash});
  }
  assert.equal((init?.headers as Record<string,string>).Authorization,'Bearer b');
  if(p.endsWith(hash))return new Response(manifest);
  if(p.endsWith(entry.object_id))return new Response(obj);
  throw Error('unexpected path');
 };
 const reader=new HomebaseReader('https://example.org','fixture',fetcher);
 await reader.connect('fixture','synthetic');
 const m=await reader.manifest();assert.equal(m?.checkpoint,hash);
 assert.deepEqual(await reader.object(entry),obj);
 assert.equal(refreshes,1);
 assert.ok(calls.every(c=>c.method==='GET'||c.method==='POST'&&/bootstrap\/(connect|refresh)$/.test(c.path)));
 reader.close();await assert.rejects(reader.manifest());
});
test('corrupt object hash fails closed',async()=>{
 const reader=new HomebaseReader('https://example.org','fixture',async(input)=>String(input).endsWith('/connect')?
  reply({vault_id:'fixture',token_type:'bearer',access_token:'a',refresh_token:'r'}):new Response(new Uint8Array(45).fill(1)));
 await reader.connect('u','p');await assert.rejects(reader.object(entry),/hash/);
});
const fixtures=JSON.parse(readFileSync(new URL('../../../tools/mobile-pwa-phase0/task-fixtures.json',import.meta.url),'utf8'));
for(const f of fixtures)test('desktop task fixture: '+f.name,()=>assert.deepEqual(projectTasks(f.path,f.markdown),f.expected));
