import type {Task} from './tasks.ts';
type Reply={id:number;paths?:string[];tasks?:Task[]|string[];error?:string};
export class VaultIndex{
 private worker=new Worker(new URL('./index.worker.ts',import.meta.url),{type:'module'});
 private serial=0;private closed=false;
 private pending=new Map<number,{resolve:(r:Reply)=>void;reject:(e:Error)=>void}>();
 constructor(){
  this.worker.onmessage=({data}:MessageEvent<Reply>)=>{const p=this.pending.get(data.id);if(p){this.pending.delete(data.id);data.error?p.reject(new Error(data.error)):p.resolve(data)}};
  this.worker.onerror=()=>this.close();
 }
 private call(value:object):Promise<Reply>{
  if(this.closed)return Promise.reject(new Error('Index locked'));
  const id=++this.serial;
  return new Promise((resolve,reject)=>{this.pending.set(id,{resolve,reject});try{this.worker.postMessage({...value,id})}catch{this.pending.delete(id);reject(new Error('Index unavailable'))}});
 }
 async add(path:string,text:string){return (await this.call({kind:'add',path,text})).tasks as Task[]}
 async remove(path:string){await this.call({kind:'remove',path})}
 async search(query:string){const r=await this.call({kind:'search',query});return {paths:r.paths??[],tasks:r.tasks as string[]}}
 close(){if(this.closed)return;this.closed=true;this.worker.terminate();for(const p of this.pending.values())p.reject(new Error('Index locked'));this.pending.clear()}
}
