// Separate local manifest encryption. Never modify Homebase wire objects.
// Key and plaintext manifest processing stay in the crypto worker.
import { hkdf } from '@noble/hashes/hkdf.js';
import { sha256 } from '@noble/hashes/sha2.js';
import { gcm } from '@noble/ciphers/aes.js';
const utf8 = new TextEncoder();
const domain = 'stillpoint/mobile-reader/cache-manifest/v1';
function context(scope:string, revision:string) {
  if(!/^[a-f0-9]{64}$/.test(scope)||!/^[a-f0-9-]{36}$/.test(revision))throw new Error('Invalid cache context');
  return utf8.encode(JSON.stringify([domain,scope,revision]));
}
function localKey(key:Uint8Array,scope:string) {
  return hkdf(sha256,key,utf8.encode(domain),utf8.encode(scope),32);
}
export function sealManifest(key:Uint8Array,scope:string,revision:string,plain:Uint8Array){
  const aad=context(scope,revision),derived=localKey(key,scope),nonce=crypto.getRandomValues(new Uint8Array(12));
  try{return {nonce,sealed:gcm(derived,nonce,aad).encrypt(plain)}}finally{derived.fill(0)}
}
export function openManifest(key:Uint8Array,scope:string,revision:string,nonce:Uint8Array,sealed:Uint8Array){
  if(nonce.length!==12||sealed.length<16||sealed.length>32*1024*1024+80)throw new Error('Invalid cached envelope');
  const aad=context(scope,revision),derived=localKey(key,scope);
  try{return gcm(derived,nonce,aad).decrypt(sealed)}finally{derived.fill(0)}
}
