import assert from 'node:assert/strict';
import {test} from 'node:test';
import {loadSavedConnections,rememberConnection,removeConnection,SAVED_CONNECTIONS_KEY} from '../src/saved-connections.ts';

function storage(){
 const values=new Map<string,string>();
 return {getItem:(key:string)=>values.get(key)??null,setItem:(key:string,value:string)=>{values.set(key,value)}};
}
const identity={base:'https://example.test/',vault:'vault-one',username:'alice',label:'Personal'};

test('successful connections are scoped by server, vault, and account and contain only metadata',()=>{
 const local=storage();
 const fullLogin={...identity,password:'secret-password',passphrase:'secret-passphrase',accessToken:'secret-token'};
 const first=rememberConnection(fullLogin,local);
 assert.equal(first[0].base,'https://example.test');
 const serialized=local.getItem(SAVED_CONNECTIONS_KEY)!;
 assert.ok(!serialized.includes('secret-'));
 assert.deepEqual(loadSavedConnections(local),first);
 const renamed=rememberConnection({...identity,label:'Renamed'},local);
 assert.equal(renamed.length,1);assert.equal(renamed[0].label,'Renamed');
 assert.deepEqual(rememberConnection({...identity,label:identity.vault},local),renamed);
 const second=rememberConnection({...identity,username:'bob'},local);
 assert.equal(second.length,2);assert.notEqual(second[0].id,second[1].id);
 assert.deepEqual(removeConnection(second[0].id,local),renamed);
});

test('malformed or unsafe saved records are skipped',()=>{
 const local=storage();
 local.setItem(SAVED_CONNECTIONS_KEY,JSON.stringify([identity,{...identity,base:'https://user:password@example.test'},{...identity,vault:'../bad'},null]));
 assert.equal(loadSavedConnections(local).length,1);
 local.setItem(SAVED_CONNECTIONS_KEY,'not json');assert.deepEqual(loadSavedConnections(local),[]);
});

import {discoverHomebaseVaults,digest,vaultLabel} from '../src/protocol.ts';

test('server discovery sends only the admin password hash and returns named vaults',async()=>{
 const secret='server-test-password';
 const fetcher:typeof fetch=async(url,options)=>{
  assert.equal(url,'https://example.test/v1/homebase/bootstrap/vaults');
  assert.equal(new Headers(options?.headers).get('X-Server-Admin-Password'),digest(new TextEncoder().encode(secret)));
  assert.equal(options?.body,undefined);assert.equal(options?.credentials,'omit');assert.equal(options?.redirect,'error');
  return new Response(JSON.stringify({vaults:[{vault_id:'bbbbb123-1234',vault_name:'Work'},{vault_id:'aaaaa123-1234',vault_name:'Personal'},{vault_id:'.gc',vault_name:''},{vault_id:'../bad',vault_name:'Bad'}]}));
 };
 const vaults=await discoverHomebaseVaults('https://example.test/',secret,fetcher);
 assert.deepEqual(vaults,[{id:'aaaaa123-1234',name:'Personal'},{id:'bbbbb123-1234',name:'Work'}]);
 assert.equal(vaultLabel(vaults[0].name,vaults[0].id),'Personal · aaaaa123…');
 await assert.rejects(discoverHomebaseVaults('https://example.test',secret,async()=>new Response(null,{status:403})),/Invalid server admin password/);
});
