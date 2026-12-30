import {sealPrivate,openPrivate,wrapIdentity,unwrapIdentity} from './privateRecords.ts';
import type {Envelope,Identity} from './privateRecords.ts';
import {derive,decrypt,encrypt} from './crypto.ts';
import {sealManifest,openManifest} from './cacheCrypto.ts';
type Request={id:number;kind:'unlock';passphrase:string;vault:string}
 |{id:number;kind:'decrypt';bytes:ArrayBuffer;hash:string;size:number}
 |{id:number;kind:'encrypt';bytes:ArrayBuffer}
 |{id:number;kind:'sealOutbox';scope:string;revision:string;bytes:ArrayBuffer}
 |{id:number;kind:'openOutbox';record:Envelope}
 |{id:number;kind:'sealManifest';scope:string;revision:string;bytes:ArrayBuffer}
 |{id:number;kind:'sealPreferences';scope:string;revision:string;bytes:ArrayBuffer}
 |{id:number;kind:'openPreferences';record:Envelope}
 |{id:number;kind:'wrapRemembered';scope:string;revision:string;prf:ArrayBuffer;identity:Identity}
 |{id:number;kind:'openRemembered';record:Envelope;prf:ArrayBuffer}
 |{id:number;kind:'openManifest';scope:string;revision:string;nonce:Uint8Array;sealed:Uint8Array};
const worker=self as unknown as {onmessage:(e:MessageEvent<Request>)=>void;postMessage:(message:unknown,transfer?:Transferable[])=>void};
let key:Uint8Array|undefined;
function sendBytes(id:number,plain:Uint8Array){
 const buffer=plain.slice().buffer;plain.fill(0);
 worker.postMessage({id,ok:true,bytes:buffer},[buffer]);
}
worker.onmessage=({data})=>{
 try{
  if(data.kind==='unlock'){
   key?.fill(0);key=undefined;
   key=derive(data.passphrase,data.vault);worker.postMessage({id:data.id,ok:true});return;
  }
  if(data.kind==='openRemembered'){
   const prf=new Uint8Array(data.prf);key?.fill(0);key=undefined;
   try{const opened=unwrapIdentity(prf,data.record);key=opened.key;worker.postMessage({id:data.id,ok:true,identity:opened.identity})}finally{prf.fill(0)}
   return;
  }
  if(!key)throw new Error('Vault locked');
  switch(data.kind){
   case 'encrypt':{
    const plain=new Uint8Array(data.bytes);
    try{sendBytes(data.id,encrypt(key,plain))}finally{plain.fill(0)}
    break;
   }
   case 'sealOutbox':{
    const plain=new Uint8Array(data.bytes);
    try{const {nonce,sealed}=sealPrivate('outbox',key,data.scope,data.revision,plain);worker.postMessage({id:data.id,ok:true,nonce,sealed})}finally{plain.fill(0)}
    break;
   }
   case 'openOutbox':sendBytes(data.id,openPrivate('outbox',key,data.record));break;
   case 'sealPreferences':{
    const plain=new Uint8Array(data.bytes);
    try{const {nonce,sealed}=sealPrivate('preferences',key,data.scope,data.revision,plain);worker.postMessage({id:data.id,ok:true,nonce,sealed})}finally{plain.fill(0)}
    break;
   }
   case 'openPreferences':sendBytes(data.id,openPrivate('preferences',key,data.record));break;
   case 'wrapRemembered':{
    const prf=new Uint8Array(data.prf);
    try{const {nonce,sealed}=wrapIdentity(key,prf,data.scope,data.revision,data.identity);worker.postMessage({id:data.id,ok:true,nonce,sealed})}finally{prf.fill(0)}
    break;
   }
   case 'decrypt':sendBytes(data.id,decrypt(key,new Uint8Array(data.bytes),data.hash,data.size));break;
   case 'sealManifest':{
    const plain=new Uint8Array(data.bytes);
    try{const {nonce,sealed}=sealManifest(key,data.scope,data.revision,plain);worker.postMessage({id:data.id,ok:true,nonce,sealed})}
    finally{plain.fill(0)}
    break;
   }
   case 'openManifest':sendBytes(data.id,openManifest(key,data.scope,data.revision,data.nonce,data.sealed));break;
  }
 }catch{worker.postMessage({id:data.id,ok:false,error:data.kind==='unlock'?'Unlock failed':data.kind==='decrypt'?'Object authentication/decryption failed':'Cached snapshot authentication failed'});}
};
