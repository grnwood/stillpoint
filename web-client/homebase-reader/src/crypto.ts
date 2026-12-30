// Wire-compatible SPHB1 encryption and decryption. Worker owns the derived key.
import { argon2id } from '@noble/hashes/argon2.js';
import { sha256 } from '@noble/hashes/sha2.js';
import { xchacha20poly1305 } from '@noble/ciphers/chacha.js';
import { blake2b } from '@noble/hashes/blake2.js';
import { digest } from './protocol.ts';
const utf8=new TextEncoder();
export function encrypt(key:Uint8Array,plain:Uint8Array){
  const personalization=new Uint8Array(16);
  personalization.set(utf8.encode('sphb-nonce-v1'));
  const nonce=blake2b(plain,{dkLen:24,key,personalization});
  const encrypted=xchacha20poly1305(key,nonce).encrypt(plain);
  const envelope=new Uint8Array(29+encrypted.length);
  envelope.set(utf8.encode('SPHB1'));envelope.set(nonce,5);envelope.set(encrypted,29);
  return envelope;
}
export function derive(passphrase: string,vault:string) {
  if(!passphrase)throw new Error('Passphrase required');
  const secret=utf8.encode(passphrase);
  try{return argon2id(secret,sha256(utf8.encode('stillpoint-homebase:'+vault)).subarray(0,16),{t:3,m:65536,p:1,dkLen:32});}
  finally{secret.fill(0)}
}
export function decrypt(key:Uint8Array,envelope:Uint8Array,expected:string,size:number) {
  if(envelope.length!==size+45||envelope.length<45||new TextDecoder().decode(envelope.subarray(0,5))!=='SPHB1'||digest(envelope)!==expected)
    throw new Error('Invalid ciphertext envelope');
  return xchacha20poly1305(key,envelope.subarray(5,29)).decrypt(envelope.subarray(29));
}
