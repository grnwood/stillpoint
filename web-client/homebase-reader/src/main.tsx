import {useEffect,useMemo,useRef,useState} from 'react';
import type {FormEvent} from 'react';
import {createRoot} from 'react-dom/client';
import {HomebaseReader,isPage,serverUrl,validateVaultId} from './protocol.ts';
import type {Manifest,Entry} from './protocol.ts';
import {VaultCrypto} from './workerClient.ts';
import {projectTasks} from './tasks.ts';
import {cacheScope,readSlot,isSnapshot,compareSave,forget} from './cache.ts';
import {makeSnapshot,decodeSnapshot} from './snapshot.ts';
import './style.css';

type Session={reader:HomebaseReader|null;crypto:VaultCrypto;cached:Map<string,Uint8Array>};
type Page={path:string;text:string};
type State='locked'|'connecting'|'hydrating'|'ready'|'error';
const utf8=new TextDecoder('utf-8',{fatal:true});
function App(){
 const [mode,setMode]=useState<'online'|'offline'>('online'),[offlineReady,setOfflineReady]=useState(false),[shellMessage,setShellMessage]=useState('');
 const [status,setStatus]=useState<State>('locked'),[message,setMessage]=useState('');
 const [manifest,setManifest]=useState<Manifest|null>(null),[pages,setPages]=useState<Page[]>([]);
 const [failures,setFailures]=useState<string[]>([]),[progress,setProgress]=useState({done:0,total:0});
 const [query,setQuery]=useState(''),[selected,setSelected]=useState<string|null>(null);
 const [filter,setFilter]=useState<'pages'|'files'|'tasks'>('pages');
 const [attachment,setAttachment]=useState<{path:string;url:string}|null>(null);
 const current=useRef<Session|null>(null), objectUrl=useRef<string|null>(null), attachmentRequest=useRef(0);
 const connection=useRef<HTMLFormElement>(null);
 useEffect(()=>{
   if(!import.meta.env.PROD||!('serviceWorker' in navigator)){setShellMessage('Offline shell unavailable in this environment.');return}
   let mounted=true;
   navigator.serviceWorker.register('./sw.js',{scope:'./'}).then(()=>navigator.serviceWorker.ready).then(()=>{if(mounted){setOfflineReady(true);setShellMessage('Offline app shell ready.')}}).catch(()=>{if(mounted)setShellMessage('Offline app shell installation failed.')});
   return ()=>{mounted=false};
 },[]);
 function clearAttachment(){attachmentRequest.current++;if(objectUrl.current){URL.revokeObjectURL(objectUrl.current);objectUrl.current=null}setAttachment(null)}
 function lock(){
   const s=current.current;current.current=null;s?.reader?.close();s?.crypto.close();s?.cached.clear();clearAttachment();
   setPages([]);setManifest(null);setFailures([]);setProgress({done:0,total:0});setQuery('');setSelected(null);setFilter('pages');setStatus('locked');setMessage('');
 }
 function active(s:Session){return current.current===s}
 async function hydrate(s:Session,snapshot:Manifest,online:boolean,collect:boolean){
   const entries=[...snapshot.entries].filter(([path])=>isPage(path)).sort(([a],[b])=>a.localeCompare(b));
   setManifest(snapshot);setProgress({done:0,total:entries.length});setStatus('hydrating');setMessage(online?'Hydrating Markdown…':'Opening cached Markdown…');
   const hydrated:Page[]=[],failed:string[]=[];
   let done=0,hydratedBytes=0,cacheBytes=[...s.cached.values()].reduce((n,b)=>n+b.length,0);
   for(const [path,entry] of entries){
     if(!active(s))return null;
     try{
       if(hydratedBytes+entry.size>64*1024*1024)throw new Error('Session hydration limit');
       const bytes=s.cached.get(entry.object_id)??await s.reader?.object(entry);
       if(!bytes)throw new Error('Page not cached');
       const plain=await s.crypto.decrypt(bytes,entry);
       try{
         if(!active(s))return null;
         const text=utf8.decode(plain);
         if(collect&&!s.cached.has(entry.object_id)){
           if(cacheBytes+bytes.length>70*1024*1024)throw new Error('Cache budget exceeded');
           s.cached.set(entry.object_id,bytes);cacheBytes+=bytes.length;
         }
         hydrated.push({path,text});hydratedBytes+=entry.size;
       }finally{plain.fill(0)}
     }catch{if(!active(s))return null;failed.push(path)}
     done++;if(active(s)){setProgress({done,total:entries.length});setPages([...hydrated]);setFailures([...failed])}
   }
   return active(s)?failed:null;
 }
 function formScope(form:HTMLFormElement){
   const fd=new FormData(form),base=serverUrl(String(fd.get('server')||'')),vault=validateVaultId(String(fd.get('vault')||'').trim()),username=String(fd.get('username')||'').trim();
   return {fd,base,vault,username,scope:cacheScope(base,vault,username)};
 }
 async function forgetCache(){
   if(current.current||!connection.current)return;
   try{
     const {scope}=formScope(connection.current);
     if(!window.confirm('Remove this vault’s encrypted offline copy from this browser? Homebase data will not be changed.'))return;
     await forget(scope);setMessage('Offline copy removed from this browser.');
   }catch(err){setMessage(err instanceof Error?err.message:'Unable to remove cache')}
 }
 async function start(e:FormEvent<HTMLFormElement>){
   e.preventDefault();if(current.current)return;
   const form=e.currentTarget;
   let info:ReturnType<typeof formScope>;
   try{info=formScope(form)}catch(err){setMessage(err instanceof Error?err.message:'Invalid connection');return}
   const {fd,base,vault,username,scope}=info,online=mode==='online',keep=online&&fd.get('keep')==='on';
   const password=String(fd.get('password')||''),passphrase=String(fd.get('passphrase')||'');
   for(const field of ['password','passphrase']){const input=form.elements.namedItem(field) as HTMLInputElement|null;if(input)input.value=''}
   let s:Session;
   try{s={reader:online?new HomebaseReader(base,vault):null,crypto:new VaultCrypto(),cached:new Map()}}
   catch(err){setMessage(err instanceof Error?err.message:'Unable to initialize');return}
   current.current=s;setStatus('connecting');setMessage(online?'Authenticating and deriving vault key…':'Unlocking local encrypted snapshot…');
   try{
     // Read the cache revision before network hydration. A concurrent save/forget
     // cannot be overwritten by a download based on an older local revision.
     let prior:Awaited<ReturnType<typeof readSlot>>;
     let cacheError=false;
     if(keep||!online){
       try{prior=await readSlot(scope)}catch{if(!online)throw new Error('Offline storage unavailable');cacheError=true}
     }
     if(!active(s))return;
     if(online)await s.reader!.connect(username,password);
     if(!active(s))return;
     await s.crypto.unlock(passphrase,vault);
     if(!active(s))return;
     if(!online){
       if(!isSnapshot(prior))throw new Error('No offline copy for this server, account and vault');
       const {manifest:snapshot,objects}=await decodeSnapshot(scope,vault,prior,s.crypto);
       if(!active(s))return;
       s.cached=objects;
       const failed=await hydrate(s,snapshot,false,false);
       if(!failed||!active(s))return;
       setStatus('ready');setMessage(failed.length?'Offline snapshot partially available. Some cached pages are unavailable.':'Offline snapshot loaded. It may be older than Homebase.');
       return;
     }
     setMessage('Reading latest checkpoint…');
     const snapshot=await s.reader!.manifest();
     if(!active(s))return;
     if(!snapshot){setStatus('ready');setMessage('No published checkpoint in this vault. Passphrase not verified; prior offline copy not changed.');return}
     const entries=[...snapshot.entries].filter(([path])=>isPage(path));
     const sample=[...(entries.length?entries:snapshot.entries)].sort((a,b)=>a[1].size-b[1].size)[0];
     if(sample){
       const bytes=await s.reader!.object(sample[1]),plain=await s.crypto.decrypt(bytes,sample[1]);plain.fill(0);
       if(!active(s))return;
       s.cached.set(sample[1].object_id,bytes);
     }
     const failed=await hydrate(s,snapshot,true,keep&&!cacheError);
     if(!failed||!active(s))return;
     let result=failed.length?'Partial hydration: some pages could not be read.':sample?'Read-only snapshot loaded.':'Empty checkpoint. Passphrase not verified.';
     if(keep){
       if(cacheError)result+=' Offline storage unavailable; prior copy not changed.';
       else if(!sample||failed.length)result+=' Offline copy not replaced (unverified or partial hydration).';
       else{
         try{
           const record=await makeSnapshot(scope,snapshot,s.cached,s.crypto);
           if(!active(s))return;
           result+=await compareSave(record,prior?.revision??null)?' Encrypted offline copy saved.':' Offline copy changed in another tab; this snapshot was not saved.';
         }catch{result+=' Offline save failed; prior copy retained.'}
       }
     }
     if(!active(s))return;
     setStatus('ready');setMessage(result);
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
     const encrypted=s.cached.get(entry.object_id)??await s.reader?.object(entry);
     if(!encrypted){if(!active(s)||request!==attachmentRequest.current)return;setMessage('This attachment is not available in the offline copy. Reconnect to fetch it.');return}
     const plain=await s.crypto.decrypt(encrypted,entry);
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
    <h1>{mode==='online'?'Connect to Homebase':'Open offline copy'}</h1><div className="tabs"><button aria-pressed={mode==='online'} disabled={busy} onClick={()=>{setMode('online');setMessage('')}}>Online</button><button aria-pressed={mode==='offline'} disabled={busy} onClick={()=>{setMode('offline');setMessage('')}}>Offline</button></div><p>This separate reader cannot publish changes. Use a disposable or read-only vault account during testing.</p>
    <form ref={connection} onSubmit={start}>
     <label>Server URL<input name="server" type="url" placeholder="https://homebase.example.org" required disabled={busy}/></label>
     <label>Vault ID<input name="vault" required disabled={busy} autoCapitalize="none" autoCorrect="off"/></label>
     <label>Homebase username<input name="username" required disabled={busy} autoComplete="username"/></label>
     {mode==='online'&&<label>Homebase account password<input name="password" type="password" required disabled={busy} autoComplete="current-password"/></label>}
     <label>Vault encryption passphrase<input name="passphrase" type="password" required disabled={busy} autoComplete="off"/></label>
     {mode==='online'&&<label className="check"><input type="checkbox" name="keep" disabled={busy}/> Keep verified pages for offline use</label>}
     <p className="note">{mode==='online'?'Account credentials go only to the specified server. The vault passphrase stays local.':'Enter the same server, account and vault as when the copy was saved. No server connection or account password is needed. Revoked access cannot remove a previously saved offline copy.'} Neither passwords nor tokens are stored.</p>
     <button className="primary" disabled={busy} type="submit">{busy?'Opening…':mode==='online'?'Connect read-only':'Unlock offline'}</button>
     {mode==='offline'&&<button type="button" disabled={busy} onClick={()=>void forgetCache()}>Forget offline copy</button>}
    </form><p className="note" role="status" aria-label="Offline shell">{shellMessage}</p>
   </section>}
   <p role="status" className={status==='error'?'error':'status'}>{message}</p>
   {unlocked&&<>
    <div className="split"><h1>Vault</h1><span className="pill">{current.current?.reader?'Read-only':'Offline · Read-only'}</span></div>
    <p className="note">{progress.done}/{progress.total} Markdown pages attempted · {pages.length} available · {failures.length} unavailable</p>
    {manifest&&<p className="note">Checkpoint {manifest.checkpoint.slice(0,12)}… · {manifest.entries.size} files</p>}
    {failures.length>0&&<details><summary>Unavailable pages</summary><ul>{failures.map(p=><li key={p}>{p}</li>)}</ul></details>}
    <label>Search {filter==='pages'?'hydrated pages':filter==='tasks'?'hydrated tasks':'file paths'}<input type="search" value={query} onChange={e=>setQuery(e.target.value)} placeholder="Search vault"/></label>
    <div className="tabs"><button aria-pressed={filter==='pages'} onClick={()=>{setFilter('pages');clearAttachment()}}>Pages</button><button aria-pressed={filter==='tasks'} onClick={()=>{setFilter('tasks');clearAttachment()}}>Tasks</button><button aria-pressed={filter==='files'} onClick={()=>{setFilter('files');clearAttachment()}}>All files</button></div>
    {filter==='pages'?<div className="list">{visible.map(p=><button key={p.path} onClick={()=>openPage(p.path)}>{p.path}</button>)}</div>:filter==='tasks'?<div className="list">{taskList.filter(t=>(t.text+' '+t.path+' '+t.tags.join(' ')).toLocaleLowerCase().includes(needle)).map(t=><button key={t.id} onClick={()=>{setFilter('pages');openPage(t.path)}}>{t.status==='done'?'☑':'☐'} {t.text}<small>{t.path} · line {t.line}{t.due?' · due '+t.due:''}</small></button>)}</div>:
     <div className="list">{[...(manifest?.entries||new Map<string,Entry>())].filter(([path])=>path.toLocaleLowerCase().includes(needle)).map(([path,entry])=><div className="file" key={path}><span>{path}<small>{entry.size.toLocaleString()} bytes</small></span><button onClick={()=>void download(path,entry)}>Fetch</button></div>)}</div>}
    {selectedPage&&filter==='pages'&&<section className="panel"><div className="split"><h2>{selectedPage.path}</h2><button onClick={()=>setSelected(null)}>Close</button></div><pre>{selectedPage.text}</pre></section>}
    {attachment&&<section className="panel"><p>{attachment.path}</p><a download={attachment.path.split('/').at(-1)} href={attachment.url}>Download verified file</a><button onClick={clearAttachment}>Clear</button></section>}
    <p className="note">Lock clears the session and terminates the worker. Offline copies contain only explicitly saved verified pages and encrypted manifest data. Attachments are fetched on demand; unhydrated files remain listed. {offlineReady?'Offline app shell ready.':'Offline shell not verified.'}</p>
   </>}
  </main>
 </div>
}
createRoot(document.getElementById('root')!).render(<App/>);
