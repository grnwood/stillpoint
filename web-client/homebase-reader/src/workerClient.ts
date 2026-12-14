import type { Entry } from './protocol.ts';
type Reply={id:number;ok:boolean;bytes?:ArrayBuffer;nonce?:Uint8Array;sealed?:Uint8Array;error?:string};
export class VaultCrypto {
  private worker=new Worker(new URL('./crypto.worker.ts',import.meta.url),{type:'module'});
  private serial=0;
  private pending=new Map<number,{resolve:(value:Reply)=>void;reject:(reason:Error)=>void}>();
  private closed=false;
  constructor(){
    this.worker.onmessage=({data}:MessageEvent<Reply>)=>{
      const request=this.pending.get(data.id);
      if(!request)return;
      this.pending.delete(data.id);
      data.ok?request.resolve(data):request.reject(new Error(data.error||'Crypto failed'));
    };
    this.worker.onerror=()=>this.close();
  }
  private call(payload:object,transfer:Transferable[]=[]):Promise<Reply>{
    if(this.closed)return Promise.reject(new Error('Vault locked'));
    const id=++this.serial;
    return new Promise((resolve,reject)=>{
      this.pending.set(id,{resolve,reject});
      try{this.worker.postMessage({...payload,id},transfer)}catch{this.pending.delete(id);reject(new Error('Crypto worker unavailable'))}
    });
  }
  async unlock(passphrase:string,vault:string){await this.call({kind:'unlock',passphrase,vault})}
  async decrypt(bytes:Uint8Array,entry:Entry){
    const buffer=bytes.slice().buffer;
    const reply=await this.call({kind:'decrypt',bytes:buffer,hash:entry.object_id,size:entry.size},[buffer]);
    if(!reply.bytes)throw new Error('Missing decrypted object');
    return new Uint8Array(reply.bytes);
  }
  async sealManifest(scope:string,revision:string,plain:Uint8Array){
    const bytes=plain.slice().buffer;
    const reply=await this.call({kind:'sealManifest',scope,revision,bytes},[bytes]);
    if(!reply.nonce||!reply.sealed)throw new Error('Missing encrypted manifest');
    return {nonce:reply.nonce,sealed:reply.sealed};
  }
  async openManifest(scope:string,revision:string,nonce:Uint8Array,sealed:Uint8Array){
    const reply=await this.call({kind:'openManifest',scope,revision,nonce,sealed});
    if(!reply.bytes)throw new Error('Missing cached manifest');
    return new Uint8Array(reply.bytes);
  }
  close(){if(this.closed)return;this.closed=true;this.worker.terminate();for(const r of this.pending.values())r.reject(new Error('Vault locked'));this.pending.clear()}
}
