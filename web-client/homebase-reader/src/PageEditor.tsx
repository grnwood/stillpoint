import {forwardRef,useEffect,useImperativeHandle,useRef,useState} from 'react';
import {CameraCapture} from '../../src/pages/CameraCapture';
import boldIcon from '../../src/assets/bold.svg';
import italicIcon from '../../src/assets/italic.svg';
import linkIcon from '../../src/assets/link.svg';
import checkboxIcon from '../../src/assets/checkbox.svg';
import imageIcon from '../../src/assets/add-image.svg';
import cameraIcon from '../../src/assets/camera.svg';
import micIcon from '../../src/assets/microphone.svg';
import type {LocalAttachment} from './write-session.ts';

export type EditorHandle={flush:()=>Promise<boolean>};
type Props={path:string;text:string;objectId:string|null;save:(text:string,expected:string|null,files:LocalAttachment[])=>Promise<string>};
const MAX_ATTACHMENT=32*1024*1024;

export const PageEditor=forwardRef<EditorHandle,Props>(function PageEditor({path,text,objectId,save},ref){
 const [draft,setDraft]=useState(text),[status,setStatus]=useState(''),[busy,setBusy]=useState(false);
 const [cameraOpen,setCameraOpen]=useState(false),[cameraStream,setCameraStream]=useState<MediaStream|null>(null),[cameraError,setCameraError]=useState('');
 const [recording,setRecording]=useState(false),[paused,setPaused]=useState(false),[elapsed,setElapsed]=useState(0);
 const draftRef=useRef(text),saved=useRef(text),expected=useRef(objectId),inFlight=useRef<Promise<boolean>|null>(null),mediaBusy=useRef(false);
 const area=useRef<HTMLTextAreaElement>(null),imageInput=useRef<HTMLInputElement>(null),fileInput=useRef<HTMLInputElement>(null),audioInput=useRef<HTMLInputElement>(null);
 const camera=useRef<MediaStream|null>(null),cameraRequest=useRef(0),microphone=useRef<MediaStream|null>(null),recorder=useRef<MediaRecorder|null>(null),mounted=useRef(true),recordStart=useRef(0);
 const [error,setError]=useState('');
 function change(value:string){draftRef.current=value;setDraft(value);setError('');setStatus('Unsaved changes')}
 useEffect(()=>{
  if(!inFlight.current&&draftRef.current===saved.current){draftRef.current=text;saved.current=text;expected.current=objectId;setDraft(text)}
 },[text,objectId]);
 useEffect(()=>{
  mounted.current=true;
  return ()=>{mounted.current=false;cameraRequest.current++;camera.current?.getTracks().forEach(t=>t.stop());microphone.current?.getTracks().forEach(t=>t.stop());if(recorder.current&&recorder.current.state!=='inactive'){recorder.current.onstop=null;recorder.current.stop()}};
 },[]);
 function commit(value:string,files:LocalAttachment[]=[]){
  if(inFlight.current)return inFlight.current;
  if(value===saved.current&&!files.length)return Promise.resolve(true);
  setStatus('Saving locally…');setError('');
  const job=save(value,expected.current,files).then(id=>{
   expected.current=id;saved.current=value;if(mounted.current)setStatus('Saved locally');return true;
  }).catch(err=>{
   if(mounted.current){setError(err instanceof Error?err.message:'Local save failed');setStatus('Unsaved changes')}return false;
  }).finally(()=>{inFlight.current=null});
  inFlight.current=job;return job;
 }
 async function flush(){
  if(mediaBusy.current||cameraOpen||recording){setError('Finish or cancel media capture before leaving this page.');return false}
  if(inFlight.current&&!await inFlight.current)return false;
  while(draftRef.current!==saved.current){if(!await commit(draftRef.current))return false}
  return true;
 }
 useImperativeHandle(ref,()=>({flush}));
 useEffect(()=>{
  if(draft===saved.current||busy||error||recording)return;
  const timer=window.setTimeout(()=>{if(!inFlight.current)void commit(draftRef.current)},400);
  return ()=>window.clearTimeout(timer);
 },[draft,status,busy,error,recording]);
 useEffect(()=>{
  const leaving=(event:BeforeUnloadEvent)=>{if(draftRef.current!==saved.current||mediaBusy.current){event.preventDefault();event.returnValue=''}};
  window.addEventListener('beforeunload',leaving);return()=>window.removeEventListener('beforeunload',leaving);
 },[]);
 function wrap(before:string,after=''){
  const el=area.current;if(!el)return;
  const start=el.selectionStart,end=el.selectionEnd;
  change(draftRef.current.slice(0,start)+before+draftRef.current.slice(start,end)+after+draftRef.current.slice(end));
  requestAnimationFrame(()=>{el.focus();el.setSelectionRange(start+before.length,end+before.length)});
 }
 async function attach(files:File[]){
  if(!files.length||mediaBusy.current)return;
  if(files.some(file=>file.size>MAX_ATTACHMENT)){setError('Each attachment must be 32 MiB or smaller.');return}
  mediaBusy.current=true;setBusy(true);
  try{
   if(inFlight.current&&!await inFlight.current)return;
   const folder=path.slice(0,path.lastIndexOf('/')+1);
   const attachments=files.map(file=>{
    const name=file.name.replace(/[^A-Za-z0-9._-]/g,'_')||'attachment';
    return {path:folder+crypto.randomUUID().slice(0,12)+'-'+name,file};
   });
   const links=attachments.map(({path,file})=>`${file.type.startsWith('image/')?'!':''}[${file.type.startsWith('image/')?'':file.type.startsWith('audio/')?'Audio clip':file.name.replace(/[\[\]]/g,'')}](${encodeURIComponent(path.split('/').at(-1)!)})`);
   const next=draftRef.current+(draftRef.current?'\n\n':'')+links.join('\n')+'\n';
   if(await commit(next,attachments)){draftRef.current=next;setDraft(next)}
  }finally{mediaBusy.current=false;if(mounted.current)setBusy(false)}
 }
 function closeCamera(){cameraRequest.current++;camera.current?.getTracks().forEach(t=>t.stop());camera.current=null;setCameraStream(null);setCameraOpen(false)}
 async function openCamera(){
  const request=++cameraRequest.current;setCameraOpen(true);setCameraError('');
  try{
   if(!navigator.mediaDevices?.getUserMedia)throw new Error('Camera access needs a trusted HTTPS connection. Choose an existing photo instead.');
   const stream=await navigator.mediaDevices.getUserMedia({audio:false,video:{facingMode:{ideal:'environment'},width:{ideal:1280,max:1280},height:{ideal:720,max:960}}});
   if(request!==cameraRequest.current||!mounted.current){stream.getTracks().forEach(t=>t.stop());return}
   camera.current=stream;setCameraStream(stream);
  }catch(err){if(request===cameraRequest.current)setCameraError(err instanceof Error?err.message:'Camera unavailable. Choose a photo instead.')}
 }
 async function startAudio(){
  if(!navigator.mediaDevices?.getUserMedia||typeof MediaRecorder==='undefined'){audioInput.current?.click();return}
  mediaBusy.current=true;
  try{
   const stream=await navigator.mediaDevices.getUserMedia({audio:true});
   if(!mounted.current){stream.getTracks().forEach(t=>t.stop());return}
   microphone.current=stream;
   const type=['audio/webm;codecs=opus','audio/mp4','audio/ogg;codecs=opus'].find(m=>MediaRecorder.isTypeSupported(m));
   const r=type?new MediaRecorder(stream,{mimeType:type}):new MediaRecorder(stream);recorder.current=r;
   const chunks:Blob[]=[];let bytes=0;
   r.ondataavailable=e=>{if(e.data.size){chunks.push(e.data);bytes+=e.data.size;if(bytes>=MAX_ATTACHMENT&&r.state!=='inactive')r.stop()}};
   r.onstop=()=>{
    stream.getTracks().forEach(t=>t.stop());microphone.current=null;recorder.current=null;mediaBusy.current=false;
    if(!mounted.current)return;setRecording(false);setPaused(false);
    const mime=r.mimeType||chunks[0]?.type||'audio/webm',ext=mime.includes('mp4')?'m4a':mime.includes('ogg')?'ogg':'webm';
    const file=new File(chunks,`audio-${Date.now()}.${ext}`,{type:mime});
    if(file.size)void attach([file]);
   };
   r.start(1000);recordStart.current=Date.now();setElapsed(0);setPaused(false);setRecording(true);
  }catch(err){microphone.current?.getTracks().forEach(t=>t.stop());microphone.current=null;mediaBusy.current=false;setError(err instanceof Error?err.message:'Microphone unavailable');audioInput.current?.click()}
 }
 useEffect(()=>{if(!recording)return;const timer=window.setInterval(()=>setElapsed(Math.floor((Date.now()-recordStart.current)/1000)),1000);return()=>window.clearInterval(timer)},[recording]);
 const tools=[{label:'Bold',icon:boldIcon,action:()=>wrap('**','**')},{label:'Italic',icon:italicIcon,action:()=>wrap('_','_')},{label:'Link',icon:linkIcon,action:()=>wrap('[','](url)')},{label:'Task',icon:checkboxIcon,action:()=>wrap('- [ ] ')},{label:'Choose image',icon:imageIcon,action:()=>imageInput.current?.click()},{label:'Take photo',icon:cameraIcon,action:()=>void openCamera()},{label:'Record audio',icon:micIcon,action:()=>void startAudio()}];
 return <div className="page-editor">
  <div className="editor-toolbar">{tools.map(tool=><button key={tool.label} type="button" aria-label={tool.label} title={tool.label} disabled={busy||recording} onClick={tool.action}><img src={tool.icon} alt=""/></button>)}<button type="button" onClick={()=>fileInput.current?.click()} disabled={busy||recording}>Attach file</button></div>
  <input type="file" ref={imageInput} accept="image/*" multiple hidden onChange={e=>{const files=Array.from(e.target.files??[]);e.target.value='';void attach(files)}}/>
  <input type="file" ref={fileInput} multiple hidden onChange={e=>{const files=Array.from(e.target.files??[]);e.target.value='';void attach(files)}}/>
  <input type="file" ref={audioInput} accept="audio/*" hidden onChange={e=>{const files=Array.from(e.target.files??[]);e.target.value='';void attach(files)}}/>
  {cameraOpen&&<CameraCapture stream={cameraStream} error={cameraError} onClose={closeCamera} onChoosePhoto={()=>{closeCamera();imageInput.current?.click()}} onCapture={file=>{closeCamera();void attach([file])}}/>}
  {recording&&<div className="panel"><strong>Recording · {elapsed}s</strong><div className="tabs"><button type="button" onClick={()=>{const r=recorder.current;if(r?.state==='paused'){r.resume();setPaused(false)}else if(r?.state==='recording'){r.pause();setPaused(true)}}}>{paused?'Resume':'Pause'}</button><button type="button" onClick={()=>{if(recorder.current?.state!=='inactive')recorder.current?.stop()}}>Stop and attach</button></div></div>}
  <textarea ref={area} aria-label="Page Markdown" rows={18} value={draft} disabled={busy} onChange={e=>change(e.target.value)} spellCheck={false}/>
  <div className="split"><span role="status" className="note">{busy?'Saving attachment locally…':status||'Ready'}</span><button type="button" disabled={busy||recording} onClick={()=>void flush()}>Save locally</button></div>
  {error&&<p className="error" role="alert">{error}</p>}
 </div>;
});
