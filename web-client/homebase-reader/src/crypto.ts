// Wire-compatible read-only SPHB1 decryption. Worker owns the derived key.
import { argon2id } from '@noble/hashes/argon2.js';
import { sha256 } from '@noble/hashes/sha2.js';
import { xchacha20poly1305 } from '@noble/ciphers/chacha.js';
import { digest } from './protocol.ts';
const utf8=new TextEncoder();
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
