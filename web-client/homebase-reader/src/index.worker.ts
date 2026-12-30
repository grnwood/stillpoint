import {projectTasks} from './tasks.ts';
import type {Task} from './tasks.ts';
const pages=new Map<string,{needle:string;tasks:Task[]}>();
type Request={id:number;kind:'add';path:string;text:string}|{id:number;kind:'remove';path:string}|{id:number;kind:'search';query:string};
const worker=self as unknown as {onmessage:(e:MessageEvent<Request>)=>void;postMessage:(m:unknown)=>void};
worker.onmessage=({data:d})=>{
 try{
  if(d.kind==='remove'){pages.delete(d.path);worker.postMessage({id:d.id});return}
  if(d.kind==='add'){
   const tasks=projectTasks('/'+d.path,d.text);
   pages.set(d.path,{needle:(d.path+'\n'+d.text).toLocaleLowerCase(),tasks});
   worker.postMessage({id:d.id,tasks});return;
  }
  const query=d.query.trim().toLocaleLowerCase(),paths:string[]=[],tasks:string[]=[];
  for(const [path,p] of pages){
   if(p.needle.includes(query))paths.push(path);
   for(const t of p.tasks)if((t.text+' '+path+' '+t.tags.join(' ')).toLocaleLowerCase().includes(query))tasks.push(t.id);
  }
  worker.postMessage({id:d.id,paths,tasks});
 }catch{worker.postMessage({id:d.id,error:'Local index operation failed'})}
};
