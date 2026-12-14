import {test} from 'node:test';
import assert from 'node:assert/strict';
import {sealPrivate,openPrivate,wrapIdentity,unwrapIdentity} from '../src/privateRecords.ts';
import {parsePreferences,dashboardDefaults} from '../src/preferences.ts';
const scope='a'.repeat(64),rev=crypto.randomUUID(),key=new Uint8Array(32).fill(1),prf=new Uint8Array(32).fill(2);
test('remembered connection wraps identity and key; wrong PRF, scope or ciphertext fails',()=>{
 const identity={base:'https://homebase.example',vault:'secret-vault',username:'alice',label:'Work'};
 const record=wrapIdentity(key,prf,scope,rev,identity);
 assert.deepEqual(unwrapIdentity(prf,record),{identity,key});
 assert.ok(!JSON.stringify(record).includes('secret-vault'));
 assert.throws(()=>unwrapIdentity(key,record));
 assert.throws(()=>unwrapIdentity(prf,{...record,id:'b'.repeat(64)}));
 const sealed=record.sealed.slice();sealed[0]^=1;assert.throws(()=>unwrapIdentity(prf,{...record,sealed}));
});
test('preferences are independently authenticated and scoped',()=>{
 const value={version:1,dashboard:dashboardDefaults,hidden:['Recent'],compact:true,startup:'Tasks',pins:['Home/Home.md'],collections:[{scope,id:'1',label:'Private',text:'secret',tag:'',status:'all',priority:null}]};
 const bytes=new TextEncoder().encode(JSON.stringify(value)),record=sealPrivate('preferences',key,scope,rev,bytes);
 assert.deepEqual(parsePreferences(openPrivate('preferences',key,record),scope),value);
 assert.throws(()=>openPrivate('remembered',key,record));
 assert.throws(()=>parsePreferences(bytes,'b'.repeat(64)));
 assert.throws(()=>openPrivate('preferences',prf,record));
});
