import {useEffect,useMemo,useRef,useState} from 'react';
import type {FormEvent,ReactNode} from 'react';
import {createRoot} from 'react-dom/client';
import {HomebaseAccessError,isPage,serverUrl,validateVaultId} from './protocol.ts';
import {cacheScope,forget,listRemembered,readPrivate,savePrivate} from './cache.ts';
import {createSession,closeSession,loadSession,readObject,setAttachmentCached} from './session.ts';
import type {Session,VaultView,Connection} from './session.ts';
import {localDate,journalPath,journalCaptures,filterTasks,collectionTasks,listFolder,pageKey} from './views.ts';
import type {ScopedPage,ScopedTask,PageRef,TaskView,Collection} from './views.ts';
import {MarkdownView} from './MarkdownView.tsx';
import {VaultCrypto} from './workerClient.ts';
import {enrollPrf,evaluatePrf,passkeyAvailable} from './passkey.ts';
import type {Remembered,Envelope} from './privateRecords.ts';
import {dashboardDefaults,startupChoices,parsePreferences} from './preferences.ts';
import type {Preferences} from './preferences.ts';
import './style.css';

const STAGING=import.meta.env.MODE==='staging';
type Screen='Home'|'Tasks'|'Journal'|'Vault'|'Search'|'Settings';
const taskViews:TaskView[]=['Today','Inbox','Upcoming','All','Completed','Overdue'];
const MAX_SESSIONS=3; // experimental memory cap, not a production multi-vault limit
function App(){
 const [views,setViews]=useState<VaultView[]>([]),sessions=useRef(new Map<string,Session>()),pending=useRef<Session|null>(null);
 const [formOpen,setFormOpen]=useState(true),[mode,setMode]=useState<'online'|'offline'>('online'),[busy,setBusy]=useState(false),[message,setMessage]=useState('');
 const [offlineReady,setOfflineReady]=useState(false),[shellMessage,setShellMessage]=useState('');
 const [screen,setScreen]=useState<Screen>('Home'),[scope,setScope]=useState('all'),[vaultScope,setVaultScope]=useState(''),[journalScope,setJournalScope]=useState('');
 const [taskFilter,setTaskFilter]=useState<TaskView>('Today'),[collectionId,setCollectionId]=useState<string|null>(null),[collections,setCollections]=useState<Collection[]>([]);
 const [query,setQuery]=useState(''),[folder,setFolder]=useState(''),[vaultMode,setVaultMode]=useState<'tree'|'pages'|'files'>('tree');
 const [date,setDate]=useState(localDate),[journalMode,setJournalMode]=useState<'Timeline'|'Tasks'|'Page'>('Timeline');
 const [selected,setSelected]=useState<PageRef|null>(null),[raw,setRaw]=useState(false);
 const [recent,setRecent]=useState<PageRef[]>([]),[pins,setPins]=useState<PageRef[]>([]);
 const [dashboard,setDashboard]=useState(dashboardDefaults),[hidden,setHidden]=useState<string[]>([]),[compact,setCompact]=useState(false);
 const [attachment,setAttachment]=useState<{scope:string;path:string;url:string}|null>(null),objectUrl=useRef<string|null>(null),attachmentRequest=useRef(0);
 const connection=useRef<HTMLFormElement>(null);
 const [cacheActions,setCacheActions]=useState<string[]>([]);
 const [remembered,setRemembered]=useState<Remembered[]|null>(null),[privateBusy,setPrivateBusy]=useState(false),privateFlight=useRef(false),unlockEpoch=useRef(0);
 const [installPrompt,setInstallPrompt]=useState<Event|null>(null);
 const [startup,setStartup]=useState<Preferences['startup']>('Home'),[preferenceOwner,setPreferenceOwner]=useState<string|null>(null);
 useEffect(()=>{
  if(!import.meta.env.PROD||!('serviceWorker' in navigator)){setShellMessage('Offline shell unavailable in this environment.');return}
  let mounted=true;
  navigator.serviceWorker.register('./sw.js',{scope:'./'}).then(()=>navigator.serviceWorker.ready).then(()=>{if(mounted){setOfflineReady(true);setShellMessage('Offline app shell ready.')}}).catch(()=>{if(mounted)setShellMessage('Offline app shell installation failed.')});
  return ()=>{mounted=false};
 },[]);
 useEffect(()=>{
  const install=(e:Event)=>{e.preventDefault();setInstallPrompt(e)};
  window.addEventListener('beforeinstallprompt',install);
  const installed=()=>setInstallPrompt(null);window.addEventListener('appinstalled',installed);
  return ()=>{window.removeEventListener('beforeinstallprompt',install);window.removeEventListener('appinstalled',installed)}
 },[]);
 const lockAllRef=useRef<()=>void>(()=>{});lockAllRef.current=()=>lockAll();
 useEffect(()=>{
  let hiddenAt=0,timer:ReturnType<typeof setTimeout>|undefined;
  const clear=()=>{if(timer!==undefined)clearTimeout(timer);timer=undefined};
  const visibility=()=>{clear();if(document.hidden){hiddenAt=Date.now();timer=setTimeout(()=>lockAllRef.current(),300000)}else if(hiddenAt&&Date.now()-hiddenAt>=300000){lockAllRef.current();hiddenAt=0}};
  const pageHide=()=>lockAllRef.current();
  const pageShow=(event:PageTransitionEvent)=>{if(event.persisted)lockAllRef.current()};
  document.addEventListener('visibilitychange',visibility);window.addEventListener('pagehide',pageHide);window.addEventListener('pageshow',pageShow);
  return ()=>{clear();document.removeEventListener('visibilitychange',visibility);window.removeEventListener('pagehide',pageHide);window.removeEventListener('pageshow',pageShow)}
 },[]);
 async function installApp(){
  const p=installPrompt as Event&{prompt:()=>Promise<unknown>};if(!p)return;
  try{await p.prompt()}finally{setInstallPrompt(null)}
 }
 function active(s:Session){return sessions.current.get(s.scope)===s}
 function clearAttachment(){attachmentRequest.current++;if(objectUrl.current){URL.revokeObjectURL(objectUrl.current);objectUrl.current=null}setAttachment(null)}
 function lock(id:string){
  const s=sessions.current.get(id);if(!s)return;
  sessions.current.delete(id);closeSession(s);
  if(pending.current===s){pending.current=null;setBusy(false)}
  setViews(old=>old.filter(v=>v.scope!==id));
  setSelected(old=>old?.scope===id?null:old);setRecent(old=>old.filter(p=>p.scope!==id));setPins(old=>old.filter(p=>p.scope!==id));
  // Collection terms may refer to sensitive vault data; clear all in-memory definitions on lock.
  setCollections([]);setCollectionId(null);setQuery('');setMessage('');clearAttachment();
  if(preferenceOwner===id){setPreferenceOwner(null);setDashboard(dashboardDefaults);setHidden([]);setCompact(false);setStartup('Home')}
  setScope(old=>old===id?'all':old);
  setVaultScope(old=>old===id?'':old);setJournalScope(old=>old===id?'':old);setFolder('');
  if(!sessions.current.size){setFormOpen(true);setScreen('Home')}
 }
 function lockAll(){unlockEpoch.current++;for(const id of [...sessions.current.keys()])lock(id);setFormOpen(true)}
 function formScope(form:HTMLFormElement){
  const fd=new FormData(form),base=serverUrl(STAGING?location.origin:String(fd.get('server')||'')),vault=validateVaultId(String(fd.get('vault')||'').trim()),username=String(fd.get('username')||'').trim();
  return {fd,base,vault,username,scope:cacheScope(base,vault,username)}
 }
 async function forgetCache(){
  if(busy||!connection.current)return;
  try{const {scope:id}=formScope(connection.current);if(sessions.current.has(id))throw new Error('Lock this vault before forgetting its copy');
   if(!window.confirm('Remove this vault’s encrypted offline copy from this browser? Homebase data will not be changed.'))return;
   await forget(id);setRemembered(null);setMessage('Offline copy removed from this browser.');
  }catch(err){setMessage(err instanceof Error?err.message:'Unable to remove cache')}
 }
 async function start(e:FormEvent<HTMLFormElement>){
  e.preventDefault();if(pending.current||privateFlight.current)return;
  const form=e.currentTarget;let info:ReturnType<typeof formScope>;
  try{info=formScope(form)}catch(err){setMessage(err instanceof Error?err.message:'Invalid connection');return}
  const {fd,base,vault,username,scope:id}=info,online=mode==='online';
  if(sessions.current.has(id)){setMessage('This vault is already open. Lock it before reconnecting.');return}
  if(sessions.current.size>=MAX_SESSIONS){setMessage('Experimental limit: three open vaults. Lock one before opening another.');return}
  const label=String(fd.get('label')||'').trim()||vault;
  const c:Connection={scope:id,label,base,vault,username,online,keep:online&&fd.get('keep')==='on',password:String(fd.get('password')||''),passphrase:String(fd.get('passphrase')||'')};
  for(const field of ['password','passphrase']){const input=form.elements.namedItem(field) as HTMLInputElement|null;if(input)input.value=''}
  await connect(c);
 }
 async function connect(c:Connection,worker?:VaultCrypto){
  const id=c.scope,online=c.online;
  if(pending.current||sessions.current.has(id)||sessions.current.size>=MAX_SESSIONS){worker?.close();setMessage('Lock an existing vault before opening this connection.');return}
  let s:Session;
  try{s=createSession(c,worker)}catch(err){worker?.close();setMessage(err instanceof Error?err.message:'Unable to initialize');return}
  sessions.current.set(id,s);pending.current=s;setBusy(true);setMessage(online?'Authenticating and deriving vault key…':'Unlocking local encrypted snapshot…');
  try{
   await loadSession(s,c,()=>active(s),v=>{
    setViews(old=>active(s)?[...old.filter(x=>x.scope!==id),v]:old);
   },text=>{if(active(s))setMessage(text)},!!worker);
   if(!active(s))return;
   pending.current=null;setBusy(false);setFormOpen(false);setMessage('');setScope('all');setVaultScope(id);setJournalScope(id);setFolder('');setScreen('Home');setSelected(null);setQuery('');
   if(sessions.current.size===1&&s.cache){try{await loadPreferences(s,true)}catch{if(active(s))setMessage('Saved preferences could not be authenticated. Using session defaults.')}}
  }catch(err){if(!active(s))return;lock(id);setFormOpen(true);setMessage(err instanceof Error?err.message:'Connection failed')}
  finally{c.password='';c.passphrase=''}
 }
 async function showRemembered(){
  try{setRemembered(await listRemembered())}catch{setMessage('Saved connections are unavailable in this browser.')}
 }
 async function rememberVault(s:Session){
  if(privateFlight.current||!active(s)||!s.cache)return;
  privateFlight.current=true;setPrivateBusy(true);
  let prf:Uint8Array|undefined;
  try{
   const old=await readPrivate<Remembered>('remembered',s.scope),snapshotRevision=s.cache.revision;
   const enrolled=await enrollPrf();prf=enrolled.prf;
   if(!active(s))throw new Error('Vault locked');
   const wrapped=await s.crypto.wrapRemembered(s.scope,crypto.randomUUID(),s.identity,prf);
   if(!active(s))throw new Error('Vault locked');
   if(!await savePrivate('remembered',{...wrapped,credentialId:enrolled.credentialId,salt:enrolled.salt} as Remembered,snapshotRevision,old?.revision??null))throw new Error('Offline copy changed; reconnect before remembering it');
   if(active(s))setMessage('Protected offline unlock saved. Keep your vault passphrase as recovery.');setRemembered(null);
  }catch(err){if(active(s))setMessage(err instanceof Error?err.message:'Protected unlock failed; use your passphrase.')}
  finally{prf?.fill(0);privateFlight.current=false;setPrivateBusy(false)}
 }
 async function openSaved(record:Remembered){
  if(privateFlight.current||pending.current||sessions.current.size>=MAX_SESSIONS)return;
  privateFlight.current=true;setPrivateBusy(true);
  const epoch=unlockEpoch.current,worker=new VaultCrypto();let prf:Uint8Array|undefined,handedOff=false;
  try{
   prf=await evaluatePrf(record.credentialId,record.salt);
   const identity=await worker.openRemembered(record,prf);prf.fill(0);
   if(cacheScope(identity.base,identity.vault,identity.username)!==record.id)throw new Error('Saved connection scope mismatch');
   const latest=await readPrivate<Remembered>('remembered',record.id);
   if(epoch!==unlockEpoch.current)throw new Error('Unlock cancelled');
   if(latest?.revision!==record.revision)throw new Error('Saved connection changed or was forgotten');
   handedOff=true;
   await connect({scope:record.id,...identity,online:false,keep:false,password:'',passphrase:''},worker);
  }catch(err){setMessage(err instanceof Error?err.message:'Protected unlock failed; use your passphrase.')}
  finally{if(!handedOff)worker.close();prf?.fill(0);privateFlight.current=false;setPrivateBusy(false)}
 }
 async function savePreferences(s:Session){
  if(privateFlight.current||!active(s)||!s.cache)return;
  privateFlight.current=true;setPrivateBusy(true);
  let plain:Uint8Array|undefined;
  try{
   const prior=await readPrivate<Envelope>('preferences',s.scope),snapshotRevision=s.cache.revision;
   if(s.preferencesRevision===undefined&&prior)throw new Error('Load existing preferences before replacing them.');
   const expected=s.preferencesRevision??null;
   const prefs:Preferences={version:1,dashboard,hidden,compact,startup,pins:pins.filter(p=>p.scope===s.scope).map(p=>p.path),collections:collections.filter(c=>c.scope===s.scope)};
   plain=new TextEncoder().encode(JSON.stringify(prefs));parsePreferences(plain,s.scope);
   const record=await s.crypto.sealPreferences(s.scope,crypto.randomUUID(),plain);
   if(!active(s))throw new Error('Vault locked');
   if(!await savePrivate('preferences',record,snapshotRevision,expected))throw new Error('Local preferences changed in another tab; load them and retry');
   if(active(s)){s.preferencesRevision=record.revision;setPreferenceOwner(s.scope);setMessage('Encrypted device preferences saved for this vault.')}
  }catch(err){if(active(s))setMessage(err instanceof Error?err.message:'Unable to save preferences')}
  finally{plain?.fill(0);privateFlight.current=false;setPrivateBusy(false)}
 }
 async function loadPreferences(s:Session,automatic=false){
  const record=await readPrivate<Envelope>('preferences',s.scope);if(!record){s.preferencesRevision=null;if(!automatic)setMessage('No saved preferences for this vault.');return}
  const bytes=await s.crypto.openPreferences(record);
  try{
   const p=parsePreferences(bytes,s.scope);if(!active(s))return;s.preferencesRevision=record.revision;
   setDashboard(p.dashboard);setHidden(p.hidden);setCompact(p.compact);setStartup(p.startup);setPreferenceOwner(s.scope);
   setPins(old=>[...old.filter(x=>x.scope!==s.scope),...p.pins.map(path=>({scope:s.scope,path}))]);
   setCollections(old=>[...old.filter(x=>x.scope!==s.scope),...p.collections]);setCollectionId(null);
   if(automatic)setScreen(p.startup);else setMessage('Encrypted device preferences loaded.')
  }finally{bytes.fill(0)}
 }
 async function forgetSaved(record:Remembered){
  if(privateFlight.current||sessions.current.has(record.id))return;
  if(!window.confirm('Forget this saved connection, encrypted preferences and offline copy? Homebase is unchanged.'))return;
  try{await forget(record.id);await showRemembered();setMessage('Saved connection and offline copy removed.')}catch{setMessage('Unable to forget saved connection')}
 }
 function navigate(next:Screen){setScreen(next);setSelected(null);setQuery('');clearAttachment();window.scrollTo(0,0)}
 const allPages:ScopedPage[]=useMemo(()=>views.flatMap(v=>v.pages.map(p=>({...p,scope:v.scope,vaultLabel:v.label}))),[views]);
 const allTasks=useMemo(()=>views.flatMap(v=>v.tasks),[views]);
 const scopedPages=allPages.filter(p=>scope==='all'||p.scope===scope),scopedTaskList=allTasks.filter(t=>scope==='all'||t.scope===scope);
 const today=localDate(),vaultView=views.find(v=>v.scope===vaultScope)??views[0],journalView=views.find(v=>v.scope===journalScope)??views[0];
 const selectedPage=selected&&allPages.find(p=>pageKey(p)===pageKey(selected));
 const needle=query.trim().toLocaleLowerCase();
 const [globalSearch,setGlobalSearch]=useState<{query:string;pages:Set<string>;tasks:Set<string>}|null>(null);
 useEffect(()=>{
  let current=true;setGlobalSearch(null);
  if(screen!=='Search'||!needle)return;
  Promise.all(views.map(async v=>{const s=sessions.current.get(v.scope);if(!s)return null;const r=await s.index.search(needle);return active(s)?{scope:v.scope,...r}:null})).then(results=>{
   if(!current)return;
   const pages=new Set<string>(),tasks=new Set<string>();
   for(const r of results){if(!r)continue;for(const path of r.paths)pages.add(pageKey({scope:r.scope,path}));for(const id of r.tasks)tasks.add(JSON.stringify([r.scope,id]))}
   setGlobalSearch({query:needle,pages,tasks});
  }).catch(()=>{if(current)setMessage('Local search index unavailable. Reconnect the vault.')});
  return ()=>{current=false};
 },[screen,needle,views]);
 const searchPages=scopedPages.filter(p=>screen==='Search'?globalSearch?.query===needle&&globalSearch.pages.has(pageKey(p)):(p.path+'\n'+p.text).toLocaleLowerCase().includes(needle));
 const searchTasks=scopedTaskList.filter(t=>screen==='Search'?globalSearch?.query===needle&&globalSearch.tasks.has(JSON.stringify([t.scope,t.id])):(t.text+' '+t.path+' '+t.tags.join(' ')).toLocaleLowerCase().includes(needle));
 const currentCollection=collections.find(c=>c.id===collectionId);
 const shownTasks=currentCollection?collectionTasks(searchTasks,currentCollection):filterTasks(searchTasks,taskFilter,today);
 function openPage(ref:PageRef){if(!sessions.current.has(ref.scope))return;clearAttachment();setSelected(ref);setRaw(false);setRecent(old=>[ref,...old.filter(p=>pageKey(p)!==pageKey(ref))].slice(0,30));window.scrollTo(0,0)}
 function follow(ref:PageRef){if(allPages.some(p=>pageKey(p)===pageKey(ref)))openPage(ref);else{const v=views.find(x=>x.scope===ref.scope);if(v?.manifest?.entries.has(ref.path))void download(ref)}}
 async function download(ref:PageRef){
  const s=sessions.current.get(ref.scope),entry=views.find(v=>v.scope===ref.scope)?.manifest?.entries.get(ref.path);if(!s||!entry)return;
  clearAttachment();const request=attachmentRequest.current;setMessage('Fetching and authenticating attachment…');
  try{const plain=await readObject(s,entry);
   if(!plain){if(active(s)&&request===attachmentRequest.current)setMessage('This attachment is not available in the offline copy. Reconnect to fetch it.');return}
   try{if(!active(s)||request!==attachmentRequest.current)return;
    const url=URL.createObjectURL(new Blob([plain.slice().buffer],{type:'application/octet-stream'}));objectUrl.current=url;setAttachment({...ref,url});setMessage('Attachment ready to download; decrypted bytes are not persisted by this app.');
   }finally{plain.fill(0)}
  }catch(err){if(active(s)&&err instanceof HomebaseAccessError){lock(s.scope);setMessage(err.message)}else if(active(s)&&request===attachmentRequest.current)setMessage('Attachment unavailable or failed authentication.')}
 }
 function togglePin(ref:PageRef){setPins(old=>old.some(p=>pageKey(p)===pageKey(ref))?old.filter(p=>pageKey(p)!==pageKey(ref)):[...old,ref])}
 function taskRows(tasks:ScopedTask[]){return tasks.length?<div className="task-list">{tasks.map(t=><button className="task" key={JSON.stringify([t.scope,t.id])} onClick={()=>openPage(t)}><span aria-hidden="true" className={'checkmark '+(t.status==='done'?'done':'')}>{t.status==='done'?'✓':'○'}</span><span><strong>{t.text}</strong><small>{t.vaultLabel} · {t.path} · line {t.line}{t.due?' · due '+t.due:''}{t.start?' · start '+t.start:''}</small>{t.tags.length>0&&<small>{t.tags.map(x=>'@'+x).join(' ')}</small>}</span></button>)}</div>:<p className="empty">No matching tasks in hydrated pages.</p>}
 function cards(pages:ScopedPage[]){return pages.length?<div className={'cards '+(compact?'compact':'')}>{pages.map(p=><button className="card-page" key={pageKey(p)} onClick={()=>openPage(p)}><small>{p.vaultLabel}</small><strong>{p.path.split('/').at(-1)?.replace(/\.(md|txt)$/i,'')}</strong><span>{p.text.replace(/^#+\s+/gm,'').slice(0,120)}</span></button>)}</div>:<p className="empty">No matching pages.</p>}
 function refPages(refs:PageRef[]){return refs.flatMap(r=>{const page=scopedPages.find(p=>pageKey(p)===pageKey(r));return page?[page]:[]})}
 function section(name:string,body:ReactNode,action?:()=>void){return <section className="dash-section" key={name}><div className="split"><h2>{name}</h2>{action&&<button className="text-button" onClick={action}>View all</button>}</div>{body}</section>}
 const dashboardBody:Record<string,()=>ReactNode>={
  Today:()=>section('Today',taskRows(filterTasks(scopedTaskList,'Today',today).filter(t=>t.due===today||t.start===today).slice(0,5)),()=>{setTaskFilter('Today');setCollectionId(null);navigate('Tasks')}),
  Overdue:()=>section('Overdue',taskRows(filterTasks(scopedTaskList,'Overdue',today).slice(0,5)),()=>{setTaskFilter('Overdue');setCollectionId(null);navigate('Tasks')}),
  Inbox:()=>section('Inbox',taskRows(filterTasks(scopedTaskList,'Inbox',today).slice(0,4)),()=>{setTaskFilter('Inbox');setCollectionId(null);navigate('Tasks')}),
  'Quick notes':()=>section('Quick notes',cards(scopedPages.filter(p=>/^Quick Notes\/Quick Notes\.(md|txt)$/i.test(p.path)))),
  Pinned:()=>section('Pinned pages',cards(refPages(pins))),
  Recent:()=>section('Recent pages',cards(refPages(recent))),
  Journal:()=>section('Today’s journal',cards(scopedPages.filter(p=>journalPath(today,[p.path])===p.path)),()=>navigate('Journal')),
  Collections:()=>section('Smart collections',collections.length?<div className="cards">{collections.map(c=><button key={c.id} onClick={()=>{setCollectionId(c.id);navigate('Tasks')}}>{c.label}<small>{collectionTasks(scopedTaskList,c).length} tasks</small></button>)}</div>:<p className="empty">Create a session collection in Tasks.</p>)
 };
 function vaultSelect(value:string,onChange:(value:string)=>void,label:string,aggregate=false){return <label className="scope-label">{label}<select value={value} onChange={e=>onChange(e.target.value)}>{aggregate&&<option value="all">All unlocked vaults</option>}{views.map(v=><option value={v.scope} key={v.scope}>{v.label}</option>)}</select></label>}
 function pageViewer(page:ScopedPage,closeJournal=false){const paths=[...(views.find(v=>v.scope===page.scope)?.manifest?.entries.keys()??[])];return <section className="panel page-view"><div className="split"><div><small>{page.vaultLabel}</small><h2>{page.path}</h2></div><button onClick={()=>{setSelected(null);if(closeJournal)setJournalMode('Timeline');clearAttachment()}}>Close</button></div><div className="tabs"><button aria-pressed={!raw} onClick={()=>setRaw(false)}>Read</button><button aria-pressed={raw} onClick={()=>setRaw(true)}>Source</button><button onClick={()=>togglePin(page)}>{pins.some(p=>pageKey(p)===pageKey(page))?'Unpin':'Pin'}</button></div>{raw?<pre>{page.text}</pre>:<MarkdownView text={page.text} path={page.path} paths={paths} open={path=>follow({scope:page.scope,path})}/>}</section>}
 const journalPagePath=journalView&&journalPath(date,journalView.manifest?.entries.keys()??[]);
 const journalPage=allPages.find(p=>p.scope===journalView?.scope&&p.path===journalPagePath);
 const filePaths=[...(vaultView?.manifest?.entries.keys()??[])],folderListing=listFolder(filePaths,folder);
 const requiredObjectIds=useMemo(()=>new Set([...(vaultView?.manifest?.entries??[])].filter(([name])=>isPage(name)).map(([,e])=>e.object_id)),[vaultView?.manifest]);
 const cachedObjectIds=useMemo(()=>new Set(vaultView?.cachedIds??[]),[vaultView?.cachedIds]);
 async function cacheAttachment(v:VaultView,path:string,keep:boolean){
  const s=sessions.current.get(v.scope),entry=v.manifest?.entries.get(path);if(!s||!v.manifest||!entry||s.cacheBusy)return;
  setCacheActions(old=>[...old,v.scope]);
  try{
   const cachedIds=await setAttachmentCached(s,v.manifest,entry,keep);
   if(active(s)){setViews(old=>old.map(x=>x.scope===v.scope?{...x,cachedIds}:x));setMessage(keep?'Encrypted attachment saved for offline use.':'Attachment removed from the offline copy.')}
  }catch(err){if(active(s)){if(err instanceof HomebaseAccessError)lock(s.scope);setMessage(err instanceof Error?err.message:'Offline attachment change failed')}}
  finally{setCacheActions(old=>old.filter(x=>x!==v.scope))}
 }
 function fileRow(path:string){
  const v=vaultView;if(!v)return null;const p=v.pages.find(p=>p.path===path),entry=v.manifest?.entries.get(path);
  const cached=!!entry&&cachedObjectIds.has(entry.object_id),required=!!entry&&requiredObjectIds.has(entry.object_id);
  return <div className="file" key={path}><span>{path}<small>{v.label} · {entry?.size.toLocaleString()} bytes{cached?' · Offline copy':''}</small></span><button onClick={()=>p?openPage({scope:v.scope,path}):void download({scope:v.scope,path})}>{p?'Open':'Fetch'}</button>{v.cacheWritable&&!required&&<button disabled={cacheActions.includes(v.scope)} onClick={()=>void cacheAttachment(v,path,!cached)}>{cached?'Remove offline':'Save offline'}</button>}</div>
 }
 function addCollection(e:FormEvent<HTMLFormElement>){
  e.preventDefault();const fd=new FormData(e.currentTarget),label=String(fd.get('name')||'').trim();if(!label)return;
  const priority=String(fd.get('priority')||'');
  const c:Collection={id:crypto.randomUUID(),label,text:String(fd.get('text')||''),tag:String(fd.get('tag')||''),priority:priority===''?null:Number(priority),status:String(fd.get('status')) as Collection['status'],scope};
  setCollections(old=>[...old,c]);setCollectionId(c.id);e.currentTarget.reset();
 }
 return <div className="reader">
  <header><div className="brand"><span className="mark">SP</span><div><strong>StillPoint</strong><small>Read-only mobile</small></div></div><div className="header-actions">{views.length>0&&<><button aria-label="Search" onClick={()=>navigate('Search')}>⌕</button><button aria-label="Settings" onClick={()=>navigate('Settings')}>⚙</button><button onClick={lockAll}>Lock all</button></>}{busy&&<button onClick={()=>pending.current&&lock(pending.current.scope)}>Cancel opening</button>}</div></header>
  <main className={views.length?'with-nav':''}>{installPrompt&&<button onClick={()=>void installApp()}>Install StillPoint</button>}
   {formOpen&&<section className="panel">
    <div className="split"><h1>{mode==='online'?'Connect to Homebase':'Open offline copy'}</h1>{views.length>0&&!busy&&<button onClick={()=>setFormOpen(false)}>Cancel</button>}</div>
    <div className="tabs"><button aria-pressed={mode==='online'} disabled={busy} onClick={()=>{setMode('online');setMessage('')}}>Online</button><button aria-pressed={mode==='offline'} disabled={busy} onClick={()=>{setMode('offline');setMessage('')}}>Offline</button></div>
    <p className="note">Use a disposable or read-only vault during testing.</p>
    <button disabled={busy||privateBusy} onClick={()=>void showRemembered()}>Find saved connections</button>
    {remembered&&<div>{remembered.length===0?<p className="note">No protected saved connections.</p>:remembered.map((r,i)=><div className="split" key={r.id}><span>Saved vault {i+1}</span><button disabled={busy||privateBusy||!passkeyAvailable()} onClick={()=>void openSaved(r)}>Verify and open offline</button><button disabled={busy||privateBusy||sessions.current.has(r.id)} onClick={()=>void forgetSaved(r)}>Forget</button></div>)}</div>}
    <form ref={connection} onSubmit={start}>
     <label>Display name (session only)<input name="label" placeholder="Personal or Work" disabled={busy}/></label>
     <label>Server URL<input name="server" type="url" placeholder="https://homebase.example.org" defaultValue={STAGING?location.origin:undefined} readOnly={STAGING} required disabled={busy}/></label>
     <label>Vault ID<input name="vault" required disabled={busy} autoCapitalize="none" autoCorrect="off"/></label>
     <label>Homebase username<input name="username" required disabled={busy} autoComplete="username"/></label>
     {mode==='online'&&<label>Homebase account password<input name="password" type="password" required disabled={busy} autoComplete="current-password"/></label>}
     <label>Vault encryption passphrase<input name="passphrase" type="password" required disabled={busy} autoComplete="off"/></label>
     {mode==='online'&&<label className="check"><input type="checkbox" name="keep" disabled={busy}/> Keep verified pages for offline use</label>}
     <p className="note">{mode==='online'?'Account credentials go only to the specified server. Passphrase stays local.':'Use the same server, account and vault. No online login is needed. Revocation cannot remove an already saved copy.'} The app does not persist passwords or tokens.</p>
     <button className="primary" disabled={busy||privateBusy} type="submit">{busy?'Opening…':mode==='online'?'Connect read-only':'Unlock offline'}</button>
     {mode==='offline'&&<button type="button" disabled={busy} onClick={()=>void forgetCache()}>Forget offline copy</button>}
    </form><p className="note" role="status" aria-label="Offline shell">{shellMessage}</p>
   </section>}
   {message&&<p role="status" className="status">{message}</p>}
   {views.length>0&&<>
    <div className="scope-bar">{vaultSelect(scope,setScope,'Vault filter',true)}<span className="pill">Read-only</span></div>
    <details className="sync-details"><summary>{views.length} unlocked · {views.filter(v=>!v.online).length} offline · {views.reduce((n,v)=>n+v.pages.length,0)} pages</summary>{views.map(v=><div className="sync-row" key={v.scope}><strong>{v.label}</strong><span role="status">{v.message}</span><small>{v.progress.done}/{v.progress.total} attempted · {v.failures.length} unavailable · {v.fetched} object fetches · {v.reused} cache reads {v.manifest?' · '+v.manifest.checkpoint.slice(0,12):''}</small>{v.failures.length>0&&<ul>{v.failures.map(p=><li key={p}>{p}</li>)}</ul>}<button onClick={()=>lock(v.scope)}>Lock {v.label}</button></div>)}</details>
    {selectedPage?pageViewer(selectedPage):<>
    {screen==='Home'&&<><div className="split"><div><h1>Home</h1><p className="note">{today} · Your day at a glance</p></div><button onClick={()=>navigate('Settings')}>Customize</button></div>{dashboard.filter(x=>!hidden.includes(x)).map(x=>dashboardBody[x]?.())}</>}
    {screen==='Tasks'&&<><h1>Tasks</h1><div className="tabs scroll">{taskViews.map(v=><button aria-pressed={!collectionId&&taskFilter===v} key={v} onClick={()=>{setTaskFilter(v);setCollectionId(null)}}>{v}</button>)}{collections.map(c=><button aria-pressed={collectionId===c.id} key={c.id} onClick={()=>setCollectionId(c.id)}>{c.label}</button>)}</div><label>Search hydrated tasks<input type="search" value={query} onChange={e=>setQuery(e.target.value)}/></label><h2>{currentCollection?.label??taskFilter}</h2>{taskFilter==='Today'&&!currentCollection?<>{section('Overdue',taskRows(shownTasks.filter(t=>t.due&&t.due<today)))}{section('Today',taskRows(shownTasks.filter(t=>!t.due||t.due>=today)))}</>:taskRows(shownTasks)}
    <details className="panel"><summary>Smart collections (session only)</summary>{collections.map(c=><div className="split" key={c.id}><span>{c.label}</span><button onClick={()=>{setCollections(old=>old.filter(x=>x.id!==c.id));setCollectionId(null)}}>Remove</button></div>)}<form onSubmit={addCollection}><label>Name<input name="name" required/></label><label>Text contains<input name="text"/></label><label>Tag<input name="tag"/></label><label>Priority<select name="priority"><option value="">Any</option>{[0,1,2,3].map(p=><option key={p}>{p}</option>)}</select></label><label>Status<select name="status"><option value="all">Any</option><option value="todo">Open</option><option value="done">Completed</option></select></label><button type="submit">Save collection</button></form></details></>}
    {screen==='Journal'&&<><h1>Journal</h1>{vaultSelect(journalView?.scope??'',setJournalScope,'Journal vault')}<label>Date<input type="date" value={date} onChange={e=>setDate(e.target.value)}/></label><div className="tabs">{(['Timeline','Tasks','Page'] as const).map(m=><button key={m} aria-pressed={journalMode===m} onClick={()=>setJournalMode(m)}>{m}</button>)}</div>{!journalPage?<p className="empty">{journalPagePath?'Journal page not hydrated.':'No journal page for this date.'}</p>:journalMode==='Tasks'?taskRows(allTasks.filter(t=>t.scope===journalPage.scope&&t.path===journalPage.path)):journalMode==='Page'?pageViewer(journalPage,true):<>{journalCaptures(journalPage.text).map(c=><article className="panel" key={c.line}><small>{c.time}</small><MarkdownView text={c.body} path={journalPage.path} paths={[...(journalView?.manifest?.entries.keys()??[])]} open={path=>follow({scope:journalPage.scope,path})}/></article>)}<div className="panel"><p className="note">All journal text, including unclassified entries, remains available in the full page.</p><button onClick={()=>setJournalMode('Page')}>Open full journal page</button></div></>}</>}
    {screen==='Vault'&&<><h1>Vault</h1>{vaultSelect(vaultView?.scope??'',v=>{setVaultScope(v);setFolder('');setQuery('')},'Browse vault')}<div className="tabs"><button aria-pressed={vaultMode==='tree'} onClick={()=>setVaultMode('tree')}>Folders</button><button aria-pressed={vaultMode==='pages'} onClick={()=>setVaultMode('pages')}>Pages</button><button aria-pressed={vaultMode==='files'} onClick={()=>setVaultMode('files')}>All files</button></div>
    {vaultMode==='tree'?<><div className="split"><button onClick={()=>setFolder('')}>Root</button>{folder&&<button onClick={()=>setFolder(folder.split('/').slice(0,-1).join('/'))}>Up</button>}</div><p className="note">{folder||'/'}</p><div className="list">{folderListing.dirs.map(d=><button key={d} onClick={()=>setFolder(folder?folder+'/'+d:d)}>▱ {d} ›</button>)}{folderListing.files.map(fileRow)}</div></>:<><label>Search {vaultMode==='pages'?'hydrated pages':'file paths'}<input type="search" value={query} onChange={e=>setQuery(e.target.value)}/></label><div className="list">{vaultMode==='pages'?allPages.filter(p=>p.scope===vaultView?.scope&&(p.path+'\n'+p.text).toLocaleLowerCase().includes(needle)).map(p=><button key={pageKey(p)} onClick={()=>openPage(p)}>{p.path}</button>):filePaths.filter(p=>p.toLocaleLowerCase().includes(needle)).map(fileRow)}</div></>}</>}
    {screen==='Search'&&<><h1>Search</h1><label>Search unlocked vaults<input type="search" value={query} onChange={e=>setQuery(e.target.value)}/></label>{needle?globalSearch?.query===needle?<>{section('Pages',cards(searchPages))}{section('Tasks',taskRows(searchTasks))}</>:<p className="note">Searching unlocked vaults…</p>:<p className="empty">Enter text to search available vaults.</p>}</>}
    {screen==='Settings'&&<><h1>Settings</h1><section className="panel"><h2>Unlocked vaults</h2>{views.map(v=><div className="split" key={v.scope}><span>{v.label}<small>{v.online?'Online':'Offline'} · {v.pages.length} pages</small></span><button onClick={()=>lock(v.scope)}>Lock {v.label}</button></div>)}<button className="primary" onClick={()=>setFormOpen(true)}>Add vault</button></section><section className="panel"><h2>Dashboard layout</h2><p className="note">Device-local encrypted preferences can be explicitly saved to an unlocked vault’s local copy. Cross-vault collections remain session-only; no settings are synced to Homebase.</p>{dashboard.map((d,i)=><div className="layout-row" key={d}><label className="check"><input type="checkbox" checked={!hidden.includes(d)} onChange={e=>setHidden(old=>e.target.checked?old.filter(x=>x!==d):[...old,d])}/>{d}</label><button aria-label={'Move '+d+' up'} disabled={i===0} onClick={()=>setDashboard(old=>old.map((x,j)=>j===i?old[i-1]:j===i-1?d:x))}>↑</button><button aria-label={'Move '+d+' down'} disabled={i===dashboard.length-1} onClick={()=>setDashboard(old=>old.map((x,j)=>j===i?old[i+1]:j===i+1?d:x))}>↓</button></div>)}<label className="check"><input type="checkbox" checked={compact} onChange={e=>setCompact(e.target.checked)}/> Compact cards</label><label>Startup screen<select value={startup} onChange={e=>setStartup(e.target.value as Preferences['startup'])}>{startupChoices.map(x=><option key={x}>{x}</option>)}</select></label>
    {views.filter(v=>sessions.current.get(v.scope)?.cache).map(v=><div className="split" key={v.scope}><span>{v.label}</span><button disabled={privateBusy} onClick={()=>{const s=sessions.current.get(v.scope);if(s)void savePreferences(s)}}>Save preferences</button><button disabled={privateBusy} onClick={()=>{const s=sessions.current.get(v.scope);if(s)void loadPreferences(s).catch(()=>setMessage('Saved preferences could not be authenticated.'))}}>Load preferences</button></div>)}
    </section><section className="panel"><h2>Offline security</h2><p>{offlineReady?'Offline shell ready.':'Offline shell not verified.'} The reader locks on page exit or after five minutes in the background. Protected offline unlock requires a user-verified PRF passkey; manual passphrase remains available. Account passwords and tokens are never saved. No remote writes.</p>{views.filter(v=>sessions.current.get(v.scope)?.cache).map(v=><div className="split" key={v.scope}><span>{v.label}</span><button disabled={privateBusy||!passkeyAvailable()} onClick={()=>{const s=sessions.current.get(v.scope);if(s)void rememberVault(s)}}>Remember protected unlock</button></div>)}</section></>}
    </>}
    {attachment&&<section className="panel"><p>{attachment.path}</p><a download={attachment.path.split('/').at(-1)} href={attachment.url}>Download verified file</a><button onClick={clearAttachment}>Clear</button></section>}
   </>}
  </main>
  {views.length>0&&<nav className="bottom-nav" aria-label="Primary">{(['Home','Tasks','Journal','Vault'] as const).map((v,i)=><button key={v} aria-current={screen===v?'page':undefined} onClick={()=>navigate(v)}><span aria-hidden="true">{['⌂','☑','▤','▱'][i]}</span>{v}</button>)}</nav>}
 </div>
}
createRoot(document.getElementById('root')!).render(<App/>);
