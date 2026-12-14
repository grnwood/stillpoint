import {hkdf} from '@noble/hashes/hkdf.js';
import {sha256} from '@noble/hashes/sha2.js';
import {gcm} from '@noble/ciphers/aes.js';
export type Envelope={id:string;revision:string;nonce:Uint8Array;sealed:Uint8Array};
export type Remembered=Envelope&{credentialId:Uint8Array;salt:Uint8Array};
export type Identity={base:string;vault:string;username:string;label:string};
const enc=new TextEncoder(),dec=new TextDecoder('utf-8',{fatal:true});
const MAX=256*1024;
function context(domain:'preferences'|'remembered',scope:string,revision:string){
 if(!/^[a-f0-9]{64}$/.test(scope)||!/^[a-f0-9-]{36}$/.test(revision))throw new Error('Invalid private record context');
 return enc.encode(JSON.stringify(['stillpoint/mobile-reader/'+domain+'/v1',scope,revision]));
}
export function sealPrivate(domain:'preferences'|'remembered',secret:Uint8Array,id:string,revision:string,plain:Uint8Array){
 if(secret.length!==32||plain.length>MAX)throw new Error('Invalid private record');
 const aad=context(domain,id,revision),key=hkdf(sha256,secret,aad,enc.encode('local record'),32),nonce=crypto.getRandomValues(new Uint8Array(12));
 try{return {id,revision,nonce,sealed:gcm(key,nonce,aad).encrypt(plain)}}finally{key.fill(0)}
}
export function openPrivate(domain:'preferences'|'remembered',secret:Uint8Array,record:Envelope){
 if(secret.length!==32||record.nonce.length!==12||record.sealed.length<16||record.sealed.length>MAX+16)throw new Error('Invalid private record');
 const aad=context(domain,record.id,record.revision),key=hkdf(sha256,secret,aad,enc.encode('local record'),32);
 try{return gcm(key,record.nonce,aad).decrypt(record.sealed)}finally{key.fill(0)}
}
export function wrapIdentity(key:Uint8Array,prf:Uint8Array,scope:string,revision:string,identity:Identity){
 const data=enc.encode(JSON.stringify(identity)),plain=new Uint8Array(32+data.length);
 plain.set(key);plain.set(data,32);
 try{return sealPrivate('remembered',prf,scope,revision,plain)}finally{plain.fill(0);data.fill(0)}
}
export function unwrapIdentity(prf:Uint8Array,record:Envelope){
 const plain=openPrivate('remembered',prf,record);
 try{
  if(plain.length<33)throw new Error('Invalid remembered payload');
  const identity=JSON.parse(dec.decode(plain.subarray(32))) as Identity;
  if(!identity||!['base','vault','username','label'].every(k=>typeof identity[k as keyof Identity]==='string'))throw new Error('Invalid remembered identity');
  return {key:plain.slice(0,32),identity};
 }finally{plain.fill(0)}
}
