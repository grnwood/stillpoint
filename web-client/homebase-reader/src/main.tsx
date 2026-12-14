import {useMemo,useRef,useState} from 'react';
import type {FormEvent} from 'react';
import {createRoot} from 'react-dom/client';
import {HomebaseReader,isPage} from './protocol.ts';
import type {Manifest,Entry} from './protocol.ts';
import {VaultCrypto} from './workerClient.ts';
import {projectTasks} from './tasks.ts';
import './style.css';

type Session={reader:HomebaseReader;crypto:VaultCrypto};
type Page={path:string;text:string};
type State='locked'|'connecting'|'hydrating'|'ready'|'error';
const utf8=new TextDecoder('utf-8',{fatal:true});
function App(){
 const [status,setStatus]=useState<State>('locked'),[message,setMessage]=useState('');
 const [manifest,setManifest]=useState<Manifest|null>(null),[pages,setPages]=useState<Page[]>([]);
 const [failures,setFailures]=useState<string[]>([]),[progress,setProgress]=useState({done:0,total:0});
 const [query,setQuery]=useState(''),[selected,setSelected]=useState<string|null>(null);
 const [filter,setFilter]=useState<'pages'|'files'|'tasks'>('pages');
 const [attachment,setAttachment]=useState<{path:string;url:string}|null>(null);
 const current=useRef<Session|null>(null), objectUrl=useRef<string|null>(null), attachmentRequest=useRef(0);
 const connection=useRef<HTMLFormElement>(null);
 function clearAttachment(){attachmentRequest.current++;if(objectUrl.current){URL.revokeObjectURL(objectUrl.current);objectUrl.current=null}setAttachment(null)}
 function lock(){
   const s=current.current;current.current=null;s?.reader.close();s?.crypto.close();clearAttachment();
   setPages([]);setManifest(null);setFailures([]);setProgress({done:0,total:0});setQuery('');setSelected(null);setFilter('pages');setStatus('locked');setMessage('');
 }
 function active(s:Session){return current.current===s}
 async function start(e:FormEvent<HTMLFormElement>){
   e.preventDefault();if(current.current)return;
   const form=e.currentTarget,fd=new FormData(form);
   const base=String(fd.get('server')||''),vault=String(fd.get('vault')||'').trim(),username=String(fd.get('username')||'').trim();
   const password=String(fd.get('password')||''),passphrase=String(fd.get('passphrase')||'');
   (form.elements.namedItem('password') as HTMLInputElement).value='';
   (form.elements.namedItem('passphrase') as HTMLInputElement).value='';
   let s:Session;
   try{s={reader:new HomebaseReader(base,vault),crypto:new VaultCrypto()}}
   catch(err){setMessage(err instanceof Error?err.message:'Unable to initialize');return}
   current.current=s;setStatus('connecting');setMessage('Authenticating and deriving vault key…');
   try{
     await s.reader.connect(username,password);
     if(!active(s))return;
     await s.crypto.unlock(passphrase,vault);
     if(!active(s))return;
     setMessage('Reading latest checkpoint…');
     const snapshot=await s.reader.manifest();
     if(!active(s))return;
     if(!snapshot){setManifest(null);setStatus('ready');setMessage('No published checkpoint in this vault. Passphrase not verified.');return}
     const entries=[...snapshot.entries].filter(([path])=>isPage(path)).sort(([a],[b])=>a.localeCompare(b));
     // Prove key against an actual authenticated object before displaying paths.
     // Prefer smallest object, including non-page assets for a vault with no pages.
     const sample=[...(entries.length?entries:snapshot.entries)].sort((a,b)=>a[1].size-b[1].size)[0];
     if(sample){
       const bytes=await s.reader.object(sample[1]);
       const plain=await s.crypto.decrypt(bytes,sample[1]);plain.fill(0);
     }
     if(!active(s))return;
     setManifest(snapshot);setProgress({done:0,total:entries.length});setStatus('hydrating');
     setMessage(sample?'Hydrating Markdown…':'Empty checkpoint. Passphrase not verified.');
     const hydrated:Page[]=[],failed:string[]=[];
     let done=0,hydratedBytes=0;
     for(const [path,entry] of entries){
       if(!active(s))return;
       try{
         if(hydratedBytes+entry.size>64*1024*1024)throw new Error('Session hydration limit');
         const bytes=await s.reader.object(entry),plain=await s.crypto.decrypt(bytes,entry);
         try{
           if(!active(s))return;
           hydrated.push({path,text:utf8.decode(plain)});hydratedBytes+=entry.size;
         }finally{plain.fill(0)}
       }catch{if(!active(s))return;failed.push(path)}
       done++;if(active(s)){setProgress({done,total:entries.length});setPages([...hydrated]);setFailures([...failed])}
     }
     if(!active(s))return;
     setStatus('ready');setMessage(failed.length?'Partial hydration: some pages could not be read.':sample?'Read-only snapshot loaded.':'Empty checkpoint. Passphrase not verified.');
   }catch(err){
     if(!active(s))return;
     lock();setStatus('error');setMessage(err instanceof Error?err.message:'Connection failed');
   }
 }
 function openPage(path:string){clearAttachment();setSelected(path)}
 async function download(path:string,entry:Entry){
   const s=current.current;if(!s)return;
   clearAttachment();const request=attachmentRequest.current;
   setMessage('Fetching and authenticating attachment…');
   try{
     const encrypted=await s.reader.object(entry),plain=await s.crypto.decrypt(encrypted,entry);
     try{
       if(!active(s)||request!==attachmentRequest.current)return;
       const url=URL.createObjectURL(new Blob([plain.slice().buffer],{type:'application/octet-stream'}));
       objectUrl.current=url;setAttachment({path,url});setMessage('Attachment ready to download; decrypted bytes are not persisted by this app.');
     }finally{plain.fill(0)}
   }catch{if(active(s)&&request===attachmentRequest.current)setMessage('Attachment unavailable or failed authentication.')}
 }
 const busy=status==='connecting'||status==='hydrating',unlocked=status==='ready'||status==='hydrating';
 const needle=query.toLocaleLowerCase(),visible=pages.filter(p=>(p.path+'\n'+p.text).toLocaleLowerCase().includes(needle));
 const selectedPage=pages.find(p=>p.path===selected);
 const taskList=useMemo(()=>pages.flatMap(p=>projectTasks('/'+p.path,p.text).map(t=>({...t,path:p.path}))),[pages]);
 return <div className="reader">
  <header><div className="brand"><span className="mark">SP</span><div><strong>StillPoint</strong><small>Homebase reader · experimental</small></div></div>{current.current&&<button onClick={lock}>Lock / disconnect</button>}</header>
  <main>
   {!unlocked&&<section className="panel">
    <h1>Connect to Homebase</h1><p>This separate reader cannot publish changes. Use a disposable or read-only vault account during testing.</p>
    <form ref={connection} onSubmit={start}>
     <label>Server URL<input name="server" type="url" placeholder="https://homebase.example.org" required disabled={busy}/></label>
     <label>Vault ID<input name="vault" required disabled={busy} autoCapitalize="none" autoCorrect="off"/></label>
     <label>Homebase username<input name="username" required disabled={busy} autoComplete="username"/></label>
     <label>Homebase account password<input name="password" type="password" required disabled={busy} autoComplete="current-password"/></label>
     <label>Vault encryption passphrase<input name="passphrase" type="password" required disabled={busy} autoComplete="off"/></label>
     <p className="note">Account credentials go to the specified Homebase server. The vault passphrase is used by the local crypto worker only. No credentials or pages are stored by this increment.</p>
     <button className="primary" disabled={busy} type="submit">{busy?'Connecting…':'Connect read-only'}</button>
    </form>
   </section>}
   <p role="status" className={status==='error'?'error':'status'}>{message}</p>
   {unlocked&&<>
    <div className="split"><h1>Vault</h1><span className="pill">Read-only</span></div>
    <p className="note">{progress.done}/{progress.total} Markdown pages attempted · {pages.length} available · {failures.length} unavailable</p>
    {manifest&&<p className="note">Checkpoint {manifest.checkpoint.slice(0,12)}… · {manifest.entries.size} files</p>}
    {failures.length>0&&<details><summary>Unavailable pages</summary><ul>{failures.map(p=><li key={p}>{p}</li>)}</ul></details>}
    <label>Search {filter==='pages'?'hydrated pages':filter==='tasks'?'hydrated tasks':'file paths'}<input type="search" value={query} onChange={e=>setQuery(e.target.value)} placeholder="Search vault"/></label>
    <div className="tabs"><button aria-pressed={filter==='pages'} onClick={()=>{setFilter('pages');clearAttachment()}}>Pages</button><button aria-pressed={filter==='tasks'} onClick={()=>{setFilter('tasks');clearAttachment()}}>Tasks</button><button aria-pressed={filter==='files'} onClick={()=>{setFilter('files');clearAttachment()}}>All files</button></div>
    {filter==='pages'?<div className="list">{visible.map(p=><button key={p.path} onClick={()=>openPage(p.path)}>{p.path}</button>)}</div>:filter==='tasks'?<div className="list">{taskList.filter(t=>(t.text+' '+t.path+' '+t.tags.join(' ')).toLocaleLowerCase().includes(needle)).map(t=><button key={t.id} onClick={()=>{setFilter('pages');openPage(t.path)}}>{t.status==='done'?'☑':'☐'} {t.text}<small>{t.path} · line {t.line}{t.due?' · due '+t.due:''}</small></button>)}</div>:
     <div className="list">{[...(manifest?.entries||new Map<string,Entry>())].filter(([path])=>path.toLocaleLowerCase().includes(needle)).map(([path,entry])=><div className="file" key={path}><span>{path}<small>{entry.size.toLocaleString()} bytes</small></span><button onClick={()=>void download(path,entry)}>Fetch</button></div>)}</div>}
    {selectedPage&&filter==='pages'&&<section className="panel"><div className="split"><h2>{selectedPage.path}</h2><button onClick={()=>setSelected(null)}>Close</button></div><pre>{selectedPage.text}</pre></section>}
    {attachment&&<section className="panel"><p>{attachment.path}</p><a download={attachment.path.split('/').at(-1)} href={attachment.url}>Download verified file</a><button onClick={clearAttachment}>Clear</button></section>}
    <p className="note">This increment uses memory only. Lock clears the session and terminates the worker. Offline reopening and encrypted persistent storage are not yet enabled.</p>
   </>}
  </main>
 </div>
}
createRoot(document.getElementById('root')!).render(<App/>);
