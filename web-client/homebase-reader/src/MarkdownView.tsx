import Markdown from 'react-markdown';
import type {ReactNode} from 'react';
import {resolveLocalLink} from './views.ts';

type Node={type:string;value?:string;url?:string;children?:Node[]};
// Translate StillPoint's stored [target|label] only in parsed text nodes.
// Code, existing links and raw HTML are not interpreted as wiki links.
function wikiLinks(){
 return (tree:Node)=>{
  function visit(node:Node){
   if(!node.children||['link','image','code','inlineCode','html'].includes(node.type))return;
   node.children=node.children.flatMap(child=>{
    if(child.type!=='text'||!child.value){visit(child);return [child]}
    const parts:Node[]=[];let end=0;
    for(const match of child.value.matchAll(/\[([^\]\n|]+)\|([^\]\n]+)\]/g)){
     if(match.index>end)parts.push({type:'text',value:child.value.slice(end,match.index)});
     parts.push({type:'link',url:'__spwiki__/'+encodeURIComponent(match[1]),children:[{type:'text',value:match[2]}]});
     end=match.index+match[0].length;
    }
    if(!parts.length)return [child];
    if(end<child.value.length)parts.push({type:'text',value:child.value.slice(end)});
    return parts;
   });
  }
  visit(tree);
 };
}
export function MarkdownView({text,path,paths,open}:{text:string;path:string;paths:string[];open:(path:string)=>void}){
 function link(href:string|undefined,children:ReactNode){
  const target=href&&resolveLocalLink(href,path,paths);
  return target?<button className="inline-link" onClick={()=>open(target)}>{children}</button>:<span className="unresolved" title="External or unresolved link; view source for target">{children}</span>;
 }
 return <div className="markdown"><Markdown skipHtml remarkPlugins={[wikiLinks]} components={{
  a:({href,children})=>link(href,children),
  img:({src,alt})=>link(src,alt||'Attachment'),
  input:({checked,type})=>type==='checkbox'?<input type="checkbox" checked={!!checked} disabled aria-label="Read-only task"/>:null
 }}>{text}</Markdown></div>;
}
