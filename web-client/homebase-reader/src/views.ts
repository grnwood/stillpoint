import {isPage} from './protocol.ts';
import {projectTasks} from './tasks.ts';
import type {Task} from './tasks.ts';

export type Page={path:string;text:string};
export type ScopedPage=Page&{scope:string;vaultLabel:string};
export type ScopedTask=Task&{scope:string;vaultLabel:string;path:string};
export type PageRef={scope:string;path:string};
export type TaskView='Inbox'|'Today'|'Upcoming'|'All'|'Completed'|'Overdue';
export type Collection={id:string;label:string;text:string;tag:string;priority:number|null;status:'all'|'todo'|'done';scope:string|'all'};
export const pageKey=(ref:PageRef)=>JSON.stringify([ref.scope,ref.path]);
export function localDate(date=new Date()){
 return [date.getFullYear(),String(date.getMonth()+1).padStart(2,'0'),String(date.getDate()).padStart(2,'0')].join('-');
}
export function journalPath(date:string,paths:Iterable<string>):string|null{
 if(!/^\d{4}-\d{2}-\d{2}$/.test(date))return null;
 const [y,m,d]=date.split('-'),prefix='Journal/'+y+'/'+m+'/'+d+'/'+d;
 const set=new Set(paths);
 // Desktop canonical .md wins when legacy .txt also exists.
 return set.has(prefix+'.md')?prefix+'.md':set.has(prefix+'.txt')?prefix+'.txt':null;
}
export function scopedTasks(pages:ScopedPage[]):ScopedTask[]{
 return pages.flatMap(p=>projectTasks('/'+p.path,p.text).map(t=>({...t,scope:p.scope,vaultLabel:p.vaultLabel,path:p.path})));
}
export function filterTasks(tasks:ScopedTask[],view:TaskView,today:string){
 return tasks.filter(t=>view==='Completed'?t.status==='done':view==='All'?true:t.status==='todo'&&(
 view==='Inbox'?/^Inbox\/Inbox\.(md|txt)$/i.test(t.path):
 view==='Today'?t.due===today||t.start===today||!!t.due&&t.due<today:
 view==='Upcoming'?!!t.due&&t.due>today||!!t.start&&t.start>today:
 !!t.due&&t.due<today));
}
export function collectionTasks(tasks:ScopedTask[],c:Collection){
 const text=c.text.toLocaleLowerCase(),tag=c.tag.trim().replace(/^@/,'').toLocaleLowerCase();
 return tasks.filter(t=>(c.scope==='all'||t.scope===c.scope)&&(c.status==='all'||t.status===c.status)&&
 (c.priority===null||t.priority===c.priority)&&(!tag||t.tags.some(x=>x.toLocaleLowerCase()===tag))&&
 (!text||(t.text+' '+t.path).toLocaleLowerCase().includes(text)));
}
export function listFolder(paths:Iterable<string>,folder:string){
 const prefix=folder?folder+'/':'',dirs=new Set<string>(),files:string[]=[];
 for(const path of paths){
  if(!path.startsWith(prefix))continue;
  const rest=path.slice(prefix.length),i=rest.indexOf('/');
  if(i>=0)dirs.add(rest.slice(0,i));else if(rest)files.push(path);
 }
 return {dirs:[...dirs].sort(),files:files.sort()};
}
export function resolveLocalLink(raw:string,source:string,paths:Iterable<string>):string|null{
 let target=raw.trim();
 if(target.startsWith('__spwiki__/')){try{target=decodeURIComponent(target.slice(11))}catch{return null}}
 else {try{target=decodeURIComponent(target)}catch{return null}}
 // Anchors are not resolved in this increment; preserve the source in raw view.
 if(!target||target.includes('#')||target.includes('?')||/[\\\u0000-\u001f]/.test(target)||target.startsWith('//'))return null;
 if(/^[A-Za-z][A-Za-z0-9+.-]*:\/\//.test(target)||/^(?:javascript|data|mailto|file|tel|vbscript):/i.test(target))return null;
 let parts:string[];
 if(target.startsWith(':')||target.includes(':')){
  if(target.includes('/'))return null;
  parts=target.replace(/^:/,'').split(':');
  if(parts.some(p=>!p||p==='.'||p==='..'))return null;
  const last=parts.at(-1)!;parts.push(last+'.md');
 }else{
  parts=target.startsWith('/')?[]:source.split('/').slice(0,-1);
  for(const p of target.replace(/^\//,'').split('/')){
   if(!p||p==='.')continue;
   if(p==='..'){if(!parts.length)return null;parts.pop()}else parts.push(p);
  }
 }
 const path=parts.join('/'),set=new Set(paths);
 if(set.has(path))return path;
 const candidates=[path+'.md',path+'.txt',path+'/'+parts.at(-1)+'.md',path+'/'+parts.at(-1)+'.txt'].filter(p=>set.has(p)&&isPage(p));
 if(target.includes(':')&&path.endsWith('.md')&&set.has(path.slice(0,-3)+'.txt'))candidates.push(path.slice(0,-3)+'.txt');
 return new Set(candidates).size===1?candidates[0]:null;
}
export function journalCaptures(text:string){
 const lines=text.split(/\r\n|\n|\r/),captures:{time:string;body:string;line:number}[]=[];
 let inSection=false,fence='',current:typeof captures[number]|null=null;
 for(let i=0;i<lines.length;i++){
  const line=lines[i],marker=line.match(/^\s{0,3}(`{3,}|~{3,})/);
  if(marker){if(!fence)fence=marker[1][0];else if(fence===marker[1][0])fence='';if(current)current.body+=line+'\n';continue}
  if(!fence&&/^#{1,2}\s+/.test(line)){
   inSection=/^##\s+QuickCaptures\s*$/i.test(line);current=null;continue;
  }
  if(!inSection)continue;
  const capture=!fence&&line.match(/^-\s+\*([^*]+)\*(?:\s|$)/);
  if(capture){current={time:capture[1],body:'',line:i+1};captures.push(current)}
  else if(current)current.body+=line.replace(/^ {2}/,'')+'\n';
 }
 return captures;
}
