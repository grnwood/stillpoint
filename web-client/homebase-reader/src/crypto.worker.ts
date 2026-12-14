import {derive,decrypt} from './crypto.ts';
import {sealManifest,openManifest} from './cacheCrypto.ts';
type Request={id:number;kind:'unlock';passphrase:string;vault:string}
 |{id:number;kind:'decrypt';bytes:ArrayBuffer;hash:string;size:number}
 |{id:number;kind:'sealManifest';scope:string;revision:string;bytes:ArrayBuffer}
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
  if(!key)throw new Error('Vault locked');
  switch(data.kind){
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
