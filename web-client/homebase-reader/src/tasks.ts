// Read-only projection of the current desktop extract_tasks behavior.
// Intentionally preserves legacy fence/punctuation quirks. No UUID assignment.
export type Task = {id:string;line:number;text:string;status:'todo'|'done';priority:number;due:string|null;start:string|null;tags:string[];parent:string|null;level:number;actionable:boolean};
const taskPattern=/^(\s*)(?:[-*]\s*\[([ xX])\]|([☐☑]))\s+(.+)$/u;
const tags=/(?<![\p{L}\p{N}_.+-])@([A-Za-z0-9_]+)/gu;
const due=/<([0-9]{4}-[0-9]{2}-[0-9]{2})/g;
const start=/>[0-9]{4}-[0-9]{2}-[0-9]{2}/g;
const priority=/!{1,3}/g;
export function projectTasks(path:string,markdown:string):Task[]{
 const tasks:Task[]=[],stack:{width:number;task:Task}[]=[];
 for(const [offset,raw] of markdown.split(/\r\n|\n|\r/).entries()){
  const match=raw.match(taskPattern);if(!match)continue;
  const [,indent,state,symbol,body]=match;
  const width=[...indent].reduce((sum,c)=>sum+(c==='\t'?4:1),0);
  while(stack.length&&stack.at(-1)!.width>=width)stack.pop();
  const parent=stack.at(-1)?.task;
  const urls=[...body.matchAll(/https?:\/\/[^\s<>"'\])]+/g)];
  const own=[...body.matchAll(tags)].filter(m=>!urls.some(u=>u.index<=m.index&&m.index<u.index+u[0].length)).map(m=>m[1]);
  const task:Task={
   id:`${path}:${offset+1}`,line:offset+1,
   text:body.replace(tags,' ').replace(due,' ').replace(start,' ').replace(priority,' ').replace(/\s{2,}/g,' ').trim(),
   status:state?.toLowerCase()==='x'||symbol==='☑'?'done':'todo',
   priority:[...body.matchAll(priority)].reduce((p,m)=>Math.max(p,m[0].length),0)||parent?.priority||0,
   due:[...body.matchAll(due)][0]?.[1]??parent?.due??null,
   start:[...body.matchAll(start)][0]?.[0].slice(1)??null,
   tags:[...new Set([...(parent?.tags??[]),...own])].sort(),
   parent:parent?.id??null,level:stack.length,actionable:false
  };
  tasks.push(task);stack.push({width,task});
 }
 const openDescendants=new Set<string>();
 for(let i=tasks.length-1;i>=0;i--){
  const t=tasks[i],open=openDescendants.has(t.id);
  t.actionable=t.status!=='done'&&!open;
  if(t.parent&&(t.status!=='done'||open))openDescendants.add(t.parent);
 }
 return tasks;
}
