import test from 'node:test';
import assert from 'node:assert/strict';
import {cacheScope} from '../src/cache.ts';
import {sealManifest,openManifest} from '../src/cacheCrypto.ts';
const scope=cacheScope('https://example.com','vault','alice');
const revision='550e8400-e29b-41d4-a716-446655440000';
const plain=new TextEncoder().encode('{"entries":{"private/path.md":"metadata"}}');
const key=new Uint8Array(32).fill(7);
test('scope includes server, vault and account, normalizes trailing slash',()=>{
 assert.equal(scope,cacheScope('https://example.com/','vault','alice'));
 assert.notEqual(scope,cacheScope('https://other.com','vault','alice'));
 assert.notEqual(scope,cacheScope('https://example.com','other','alice'));
 assert.notEqual(scope,cacheScope('https://example.com','vault','bob'));
});
test('manifest uses randomized local AEAD, round trip exact bytes',()=>{
 const a=sealManifest(key,scope,revision,plain),b=sealManifest(key,scope,revision,plain);
 assert.notDeepEqual(a.nonce,b.nonce);assert.notDeepEqual(a.sealed,b.sealed);
 assert.deepEqual(openManifest(key,scope,revision,a.nonce,a.sealed),plain);
});
test('reject wrong key, scope, revision and ciphertext tampering',()=>{
 const a=sealManifest(key,scope,revision,plain),bad=a.sealed.slice();bad[0]^=1;
 assert.throws(()=>openManifest(new Uint8Array(32),scope,revision,a.nonce,a.sealed));
 assert.throws(()=>openManifest(key,cacheScope('https://example.com','vault','bob'),revision,a.nonce,a.sealed));
 assert.throws(()=>openManifest(key,scope,'550e8400-e29b-41d4-a716-446655440001',a.nonce,a.sealed));
 assert.throws(()=>openManifest(key,scope,revision,a.nonce,bad));
});
