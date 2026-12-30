import Markdown from 'react-markdown';
import type {ReactNode} from 'react';
import {useEffect,useRef,useState} from 'react';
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
type MediaLoader=(path:string)=>Promise<Blob|null>;
function InlineMedia({path,kind,label,load,version}:{path:string;kind:'image'|'audio'|'video';label:string;load:MediaLoader;version?:string}){
 const loader=useRef(load);loader.current=load;
 const [url,setUrl]=useState(''),[error,setError]=useState(false);
 useEffect(()=>{
  let current=true,objectUrl='';setUrl('');setError(false);
  void loader.current(path).then(blob=>{if(!current)return;if(!blob){setError(true);return}objectUrl=URL.createObjectURL(blob);setUrl(objectUrl)}).catch(()=>{if(current)setError(true)});
  return()=>{current=false;if(objectUrl)URL.revokeObjectURL(objectUrl)};
 },[path,version]);
 if(error)return <span className="note">{label||path.split('/').at(-1)} (attachment unavailable)</span>;
 if(!url)return <span className="note">Loading {kind}…</span>;
 return kind==='image'?<img className="inline-media" src={url} alt={label} loading="lazy"/>:kind==='audio'?<audio className="inline-media" src={url} controls preload="metadata"/>:<video className="inline-media" src={url} controls playsInline preload="metadata"/>;
}
export function MarkdownView({text,path,paths,open,media,mediaVersion}:{text:string;path:string;paths:string[];open:(path:string)=>void;media?:MediaLoader;mediaVersion?:(path:string)=>string|undefined}){
 function link(href:string|undefined,children:ReactNode){
  const target=href&&resolveLocalLink(href,path,paths);
  return target?<button className="inline-link" onClick={()=>open(target)}>{children}</button>:<span className="unresolved" title="External or unresolved link; view source for target">{children}</span>;
 }
 return <div className="markdown"><Markdown skipHtml remarkPlugins={[wikiLinks]} components={{
  a:({href,children})=>{
   const target=href&&resolveLocalLink(href,path,paths);
   if(media&&target&&/\.(webm|m4a|mp3|wav|ogg|mp4)$/i.test(target))return <InlineMedia path={target} kind={/\.(mp4)$/i.test(target)?'video':'audio'} label="Audio attachment" load={media} version={mediaVersion?.(target)}/>;
   return link(href,children);
  },
  img:({src,alt})=>{
   const target=src&&resolveLocalLink(src,path,paths);
   return media&&target?<InlineMedia path={target} kind="image" label={alt||''} load={media} version={mediaVersion?.(target)}/>:link(src,alt||'Attachment');
  },
  input:({checked,type})=>type==='checkbox'?<input type="checkbox" checked={!!checked} disabled aria-label="Read-only task"/>:null
 }}>{text}</Markdown></div>;
}
