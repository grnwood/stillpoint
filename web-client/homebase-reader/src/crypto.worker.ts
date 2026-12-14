import { derive, decrypt } from './crypto.ts';
type Request = {id:number;kind:'unlock';passphrase:string;vault:string}|{id:number;kind:'decrypt';bytes:ArrayBuffer;hash:string;size:number};
const worker = self as unknown as {onmessage:(e:MessageEvent<Request>)=>void;postMessage:(message:unknown,transfer?:Transferable[])=>void};
let key:Uint8Array|undefined;
worker.onmessage = ({data}) => {
  try {
    if(data.kind==='unlock') {
      key?.fill(0); key=undefined;
      key=derive(data.passphrase,data.vault);
      worker.postMessage({id:data.id,ok:true});
    } else {
      if(!key)throw new Error('Vault locked');
      const plain=decrypt(key,new Uint8Array(data.bytes),data.hash,data.size);
      const buffer=plain.slice().buffer;
      plain.fill(0);
      worker.postMessage({id:data.id,ok:true,bytes:buffer},[buffer]);
    }
  }catch{worker.postMessage({id:data.id,ok:false,error:data.kind==='unlock'?'Unlock failed':'Object authentication/decryption failed'});}
};
