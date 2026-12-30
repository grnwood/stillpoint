import {useEffect,useMemo,useRef,useState} from 'react';
import type {FormEvent,ReactNode} from 'react';
import {createRoot} from 'react-dom/client';
import {discoverHomebaseVaults,HomebaseAccessError,isPage,serverUrl,validateVaultId,vaultLabel} from './protocol.ts';
import type {DiscoveredVault} from './protocol.ts';
import {cacheScope,forget,listRemembered,readPrivate,savePrivate} from './cache.ts';
import {createSession,closeSession,loadSession,readObject,setAttachmentCached} from './session.ts';
import type {Session,VaultView,Connection} from './session.ts';
import {localDate,journalPath,journalCaptures,filterTasks,collectionTasks,listFolder,pageKey} from './views.ts';
import type {ScopedPage,ScopedTask,PageRef,TaskView,Collection} from './views.ts';
import {MarkdownView} from './MarkdownView.tsx';
import {PageEditor} from './PageEditor.tsx';
import type {EditorHandle} from './PageEditor.tsx';
import {initializeWriting,initializeEmptyVault,reconnectWriting,saveLocalPage,syncVault,resolvePendingConflict} from './write-session.ts';
import type {LocalAttachment} from './write-session.ts';
import {projectTasks} from './tasks.ts';
import {loadSavedConnections,rememberConnection,removeConnection,SAVED_CONNECTIONS_KEY} from './saved-connections.ts';
import type {SavedConnection} from './saved-connections.ts';
import {VaultCrypto} from './workerClient.ts';
import {enrollPrf,evaluatePrf,passkeyAvailable} from './passkey.ts';
import type {Remembered,Envelope} from './privateRecords.ts';
import {dashboardDefaults,startupChoices,parsePreferences} from './preferences.ts';
import type {Preferences} from './preferences.ts';
import './style.css';

const STAGING=import.meta.env.MODE==='staging';
const WRITABLE_APP=import.meta.env.MODE==='main';
const LOCAL_HOMEBASE=import.meta.env.DEV||import.meta.env.VITE_HOMEBASE_USE_SAME_ORIGIN==='1';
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
 const connection=useRef<HTMLFormElement>(null),editor=useRef<EditorHandle>(null);
 const [savedConnections,setSavedConnections]=useState(()=>WRITABLE_APP?loadSavedConnections():[]);
 const [selectedConnection,setSelectedConnection]=useState<string|null>(null);
 const [discoveredVaults,setDiscoveredVaults]=useState<DiscoveredVault[]>([]),[selectedDiscovered,setSelectedDiscovered]=useState('');
 const [discovering,setDiscovering]=useState(false),[discoveryMessage,setDiscoveryMessage]=useState(''),[showServerPassword,setShowServerPassword]=useState(false);
 const discoveryRequest=useRef(0);
 const [showPassword,setShowPassword]=useState(false),[showPassphrase,setShowPassphrase]=useState(false);
 const [reconnectScope,setReconnectScope]=useState<string|null>(null),[reconnecting,setReconnecting]=useState(false);
 const [cacheActions,setCacheActions]=useState<string[]>([]);
 const [remembered,setRemembered]=useState<Remembered[]|null>(null),[privateBusy,setPrivateBusy]=useState(false),privateFlight=useRef(false),unlockEpoch=useRef(0);
 const [installPrompt,setInstallPrompt]=useState<Event|null>(null);
 const [startup,setStartup]=useState<Preferences['startup']>('Home'),[preferenceOwner,setPreferenceOwner]=useState<string|null>(null);
 useEffect(()=>{
  if(!WRITABLE_APP)return;
  const update=(event:StorageEvent)=>{if(event.key===SAVED_CONNECTIONS_KEY||event.key===null)setSavedConnections(loadSavedConnections())};
  window.addEventListener('storage',update);return()=>window.removeEventListener('storage',update);
 },[]);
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
 function publish(s:Session,v:VaultView){
  if(!active(s))return;
  setViews(old=>old.some(x=>x.scope===v.scope)?old.map(x=>x.scope===v.scope?v:x):[...old,v]);
 }
 function syncAll(){for(const s of sessions.current.values())void syncVault(s,v=>publish(s,v))}
 async function reconnect(e:FormEvent<HTMLFormElement>){
  e.preventDefault();const s=reconnectScope&&sessions.current.get(reconnectScope);if(!s||reconnecting)return;
  const form=e.currentTarget,password=String(new FormData(form).get('reconnect-password')||'');form.reset();setReconnecting(true);
  try{await reconnectWriting(s,password,v=>publish(s,v));setReconnectScope(null)}catch(err){setMessage(err instanceof Error?err.message:'Reconnect failed')}finally{setReconnecting(false)}
 }
 useEffect(()=>{
  if(!WRITABLE_APP)return;
  const timer=window.setInterval(()=>{if(!document.hidden&&navigator.onLine)syncAll()},15000);
  const online=()=>syncAll();window.addEventListener('online',online);
  return()=>{window.clearInterval(timer);window.removeEventListener('online',online)};
 },[]);
 function afterEditor(action:()=>void){
  if(!editor.current){action();return}
  void editor.current.flush().then(ok=>{if(ok)action()});
 }
 async function savePage(ref:PageRef,text:string,expected:string|null,files:LocalAttachment[]=[]){
  const s=sessions.current.get(ref.scope);if(!s||!active(s))throw new Error('Vault locked');
  const id=await saveLocalPage(s,ref.path,text,expected,files,v=>publish(s,v));
  void syncVault(s,v=>publish(s,v));return id;
 }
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
  if(!sessions.current.size){setFormOpen(true);setSelectedConnection(null);setScreen('Home')}
 }
 function lockAll(){unlockEpoch.current++;for(const id of [...sessions.current.keys()])lock(id);setSelectedConnection(null);setFormOpen(true)}
 function formScope(form:HTMLFormElement){
  const fd=new FormData(form),base=serverUrl(STAGING?location.origin:String(fd.get('server')||'')),vault=validateVaultId(String(fd.get('vault')||'').trim()),username=String(fd.get('username')||'').trim();
  return {fd,base,vault,username,scope:cacheScope(base,vault,username)}
 }
 function resetDiscovery(){
  discoveryRequest.current++;setDiscoveredVaults([]);setSelectedDiscovered('');setDiscovering(false);setDiscoveryMessage('');setShowServerPassword(false);
  const input=connection.current?.elements.namedItem('server-admin-password') as HTMLInputElement|null;if(input)input.value='';
 }
 async function queryVaults(){
  const form=connection.current;if(!form||discovering)return;
  const serverInput=form.elements.namedItem('server') as HTMLInputElement;
  const passwordInput=form.elements.namedItem('server-admin-password') as HTMLInputElement;
  const request=++discoveryRequest.current;
  setDiscoveredVaults([]);setSelectedDiscovered('');setDiscoveryMessage('');setDiscovering(true);
  try{
   const results=await discoverHomebaseVaults(serverInput.value,passwordInput.value);
   if(request!==discoveryRequest.current)return;
   setDiscoveredVaults(results);setDiscoveryMessage(results.length?'Select a vault below.':'No Homebase vaults found.');
  }catch(err){if(request===discoveryRequest.current)setDiscoveryMessage(err instanceof Error?err.message:'Vault discovery failed')}
  finally{if(request===discoveryRequest.current){passwordInput.value='';setDiscovering(false);setShowServerPassword(false)}}
 }
 function chooseDiscovered(id:string){
  const form=connection.current,vault=discoveredVaults.find(item=>item.id===id);
  setSelectedDiscovered(id);if(!form||!vault)return;
  for(const [name,value] of Object.entries({label:vault.name||vault.id,vault:vault.id,password:'',passphrase:''})){
   const input=form.elements.namedItem(name) as HTMLInputElement|null;if(input)input.value=value;
  }
  setSelectedConnection(null);setShowPassword(false);setShowPassphrase(false);
  (form.elements.namedItem('username') as HTMLInputElement|null)?.focus();
 }
 function chooseConnection(saved:SavedConnection){
  const form=connection.current;if(!form||busy)return;
  for(const [name,value] of Object.entries({label:saved.label,server:saved.base,vault:saved.vault,username:saved.username,password:'',passphrase:''})){
   const input=form.elements.namedItem(name) as HTMLInputElement|null;if(input)input.value=value;
  }
  resetDiscovery();setSelectedConnection(saved.id);setMessage('');setShowPassword(false);setShowPassphrase(false);
  (form.elements.namedItem(mode==='online'?'password':'passphrase') as HTMLInputElement|null)?.focus();
 }
 function newConnection(){
  connection.current?.reset();resetDiscovery();setSelectedConnection(null);setMessage('');setShowPassword(false);setShowPassphrase(false);
  (connection.current?.elements.namedItem('label') as HTMLInputElement|null)?.focus();
 }
 function forgetConnection(saved:SavedConnection){
  try{setSavedConnections(removeConnection(saved.id));if(selectedConnection===saved.id)newConnection()}
  catch{setMessage('Could not remove the saved connection from this device.')}
 }
 async function forgetCache(){
  if(busy||!connection.current)return;
  try{const {scope:id}=formScope(connection.current);if(sessions.current.has(id))throw new Error('Lock this vault before forgetting its copy');
   if(!window.confirm('Remove this vault’s encrypted offline copy and any unsynced local edits from this browser? Homebase data will not be changed.'))return;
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
  const c:Connection={scope:id,label,base,vault,username,online,keep:online&&fd.get('keep')==='on',writable:WRITABLE_APP,password:String(fd.get('password')||''),passphrase:String(fd.get('passphrase')||'')};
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
   await loadSession(s,c,()=>active(s),v=>publish(s,v),text=>{if(active(s))setMessage(text)},!!worker);
   if(active(s)&&WRITABLE_APP)await initializeWriting(s,v=>publish(s,v));
   if(!active(s))return;
   pending.current=null;setBusy(false);resetDiscovery();setFormOpen(false);setMessage('');setScope('all');setVaultScope(id);setJournalScope(id);setFolder('');setScreen('Home');setSelected(null);setQuery('');
   if(WRITABLE_APP){
    try{setSavedConnections(rememberConnection(s.identity));setSelectedConnection(id)}
    catch{setMessage('Vault opened, but the connection could not be saved on this device.')}
   }
   if(sessions.current.size===1&&s.cache){try{await loadPreferences(s,true)}catch{if(active(s))setMessage('Saved preferences could not be authenticated. Using session defaults.')}}
   if(WRITABLE_APP)void syncVault(s,v=>publish(s,v));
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
   await connect({scope:record.id,...identity,online:false,keep:false,writable:WRITABLE_APP,password:'',passphrase:''},worker);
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
  if(!window.confirm('Forget this saved connection, encrypted preferences, offline copy and unsynced local edits? Homebase is unchanged.'))return;
  try{await forget(record.id);await showRemembered();setMessage('Saved connection and offline copy removed.')}catch{setMessage('Unable to forget saved connection')}
 }
 function navigate(next:Screen){afterEditor(()=>{setScreen(next);setSelected(null);setQuery('');setRaw(false);clearAttachment();window.scrollTo(0,0)})}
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
 function openPage(ref:PageRef,edit=false){if(!sessions.current.has(ref.scope))return;afterEditor(()=>{clearAttachment();setSelected(ref);setRaw(edit);setRecent(old=>[ref,...old.filter(p=>pageKey(p)!==pageKey(ref))].slice(0,30));window.scrollTo(0,0)})}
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
 async function toggleTask(task:ScopedTask){
  const v=views.find(x=>x.scope===task.scope),page=v?.pages.find(p=>p.path===task.path);
  if(!v?.writable||!page)return;
  const actual=projectTasks('/'+page.path,page.text).find(t=>t.line===task.line);
  if(!actual||actual.text!==task.text||actual.status!==task.status){setMessage('Task changed. Reopen the page before editing.');return}
  const lines=page.text.split(/(\r\n|\n|\r)/),index=(task.line-1)*2,done=task.status==='done';
  lines[index]=lines[index].replace(/^(\s*)([-*]\s*\[)[ xX](\])/,`$1$2${done?' ':'x'}$3`).replace(/^(\s*)[☐☑]/,`$1${done?'☐':'☑'}`);
  try{await savePage(task,lines.join(''),v.manifest?.entries.get(task.path)?.object_id??null)}catch(err){setMessage(err instanceof Error?err.message:'Task save failed')}
 }
 function taskRows(tasks:ScopedTask[]){return tasks.length?<div className="task-list">{tasks.map(t=><div className="task" key={JSON.stringify([t.scope,t.id])}><button type="button" className={'checkmark '+(t.status==='done'?'done':'')} aria-label={t.status==='done'?'Mark open':'Complete task'} disabled={!views.find(v=>v.scope===t.scope)?.writable} onClick={()=>afterEditor(()=>void toggleTask(t))}>{t.status==='done'?'✓':'○'}</button><button className="task-detail" onClick={()=>openPage(t)}><strong>{t.text}</strong><small>{t.vaultLabel} · {t.path} · line {t.line}{t.due?' · due '+t.due:''}{t.start?' · start '+t.start:''}</small>{t.tags.length>0&&<small>{t.tags.map(x=>'@'+x).join(' ')}</small>}</button></div>)}</div>:<p className="empty">No matching tasks in hydrated pages.</p>}
 function writableVault(){return scope==='all'?(views.find(v=>v.scope===vaultScope&&v.writable)??views.find(v=>v.writable)):views.find(v=>v.scope===scope&&v.writable)}
 async function createPage(v:VaultView,path?:string){
  if(!v.writable)return;
  let target=path;
  if(!target){const name=window.prompt('Page name in '+v.label+' (or folder/page)');if(!name?.trim())return;const parts=name.trim().replace(/^\/+|\/+$/g,'').split('/').map(p=>p.trim());if(parts.some(p=>!p||p==='.'||p==='..'||p.startsWith('.')||/[\\\u0000-\u001f]/.test(p))){setMessage('Choose a valid page path.');return}target=[...parts,parts.at(-1)+'.md'].join('/')}
  if(v.manifest?.entries.has(target)){if(v.pages.some(p=>p.path===target))openPage({scope:v.scope,path:target},true);else setMessage('Page exists but is not available locally. Reconnect to open it.');return}
  if(v.manifest?.entries.has(target.replace(/\.md$/,'.txt'))){openPage({scope:v.scope,path:target.replace(/\.md$/,'.txt')},true);return}
  try{await savePage({scope:v.scope,path:target},'# '+target.split('/').at(-1)?.replace(/\.md$/,'')+'\n\n',null);openPage({scope:v.scope,path:target},true)}catch(err){setMessage(err instanceof Error?err.message:'Page creation failed')}
 }
 async function newTask(){
  const v=writableVault();if(!v)return;const text=window.prompt('New task in '+v.label);if(!text?.trim())return;
  const path=v.manifest?.entries.has('Inbox/Inbox.txt')&&!v.manifest.entries.has('Inbox/Inbox.md')?'Inbox/Inbox.txt':'Inbox/Inbox.md';
  const page=v.pages.find(p=>p.path===path);if(!page&&v.manifest?.entries.has(path)){setMessage('Open the Inbox page before adding a task.');return}
  const body=page?.text??'# Inbox\n\n';
  try{await savePage({scope:v.scope,path},body+(body.endsWith('\n')?'':'\n')+'- [ ] '+text.trim().replace(/[\r\n]+/g,' ')+'\n',v.manifest?.entries.get(path)?.object_id??null)}catch(err){setMessage(err instanceof Error?err.message:'Task creation failed')}
 }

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
 function vaultSelect(value:string,onChange:(value:string)=>void,label:string,aggregate=false){return <label className="scope-label">{label}<select value={value} onChange={e=>onChange(e.target.value)}>{aggregate&&<option value="all">All unlocked vaults</option>}{views.map(v=><option value={v.scope} key={v.scope}>{vaultLabel(v.label,sessions.current.get(v.scope)?.identity.vault??v.scope)}</option>)}</select></label>}
 async function mediaBlob(scope:string,path:string){
  const s=sessions.current.get(scope),entry=s?.view?.manifest?.entries.get(path);if(!s||!entry)return null;
  const plain=await readObject(s,entry);if(!plain)return null;
  const ext=path.split('.').at(-1)?.toLowerCase()??'';
  const types:Record<string,string>={jpg:'image/jpeg',jpeg:'image/jpeg',png:'image/png',webp:'image/webp',gif:'image/gif',webm:'audio/webm',m4a:'audio/mp4',mp3:'audio/mpeg',ogg:'audio/ogg',wav:'audio/wav',mp4:'video/mp4'};
  try{return new Blob([plain.slice().buffer],{type:types[ext]??'application/octet-stream'})}finally{plain.fill(0)}
 }
 function pageViewer(page:ScopedPage,closeJournal=false){
  const view=views.find(v=>v.scope===page.scope),paths=[...(view?.manifest?.entries.keys()??[])],writable=!!view?.writable;
  const conflict=view?.conflicts?.includes(page.path);
  return <section className="panel page-view"><div className="split"><div><small>{page.vaultLabel}</small><h2>{page.path}</h2></div><button onClick={()=>afterEditor(()=>{setSelected(null);setRaw(false);if(closeJournal)setJournalMode('Timeline');clearAttachment()})}>Close</button></div>
  <div className="tabs"><button aria-pressed={!raw} onClick={()=>afterEditor(()=>setRaw(false))}>Read</button><button aria-pressed={raw} onClick={()=>setRaw(true)}>{writable?'Edit':'Source'}</button><button onClick={()=>togglePin(page)}>{pins.some(p=>pageKey(p)===pageKey(page))?'Unpin':'Pin'}</button></div>
  {view?.pendingPaths?.includes(page.path)&&<p className="note" role="status">Saved locally · {conflict?'Conflict':view.syncing?'Syncing':'Pending sync'}</p>}
  {conflict&&<div className="panel"><p className="error">Homebase has a different version of this page. Your local version is retained.</p><details><summary>View server version</summary><pre>{sessions.current.get(page.scope)?.remotePages.find(p=>p.path===page.path)?.text??'(Page deleted on server)'}</pre></details><div className="tabs">{[true,false].map(keep=><button key={String(keep)} disabled={view?.syncing} onClick={()=>afterEditor(()=>{const s=sessions.current.get(page.scope);if(!s||!window.confirm(keep?'Keep and publish your local version?':'Discard the pending local version and its unsynced attachments?'))return;void resolvePendingConflict(s,page.path,keep,v=>publish(s,v)).then(()=>{if(keep)void syncVault(s,v=>publish(s,v))}).catch(err=>setMessage(err.message))})}>{keep?'Keep local':'Use server version'}</button>)}</div></div>}
  {raw?writable?<PageEditor key={pageKey(page)} ref={editor} path={page.path} text={page.text} objectId={view?.manifest?.entries.get(page.path)?.object_id??null} save={(text,expected,files)=>savePage(page,text,expected,files)}/>:<pre>{page.text}</pre>:<MarkdownView text={page.text} path={page.path} paths={paths} open={path=>follow({scope:page.scope,path})} media={WRITABLE_APP?path=>mediaBlob(page.scope,path):undefined} mediaVersion={path=>view?.manifest?.entries.get(path)?.object_id}/>}
  </section>;
 }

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
  <header><div className="brand"><span className="mark">SP</span><div><strong>StillPoint</strong><small>{WRITABLE_APP?'Mobile workspace':'Read-only mobile'}</small></div></div><div className="header-actions">{views.length>0&&<><button aria-label="Search" onClick={()=>navigate('Search')}>⌕</button><button aria-label="Settings" onClick={()=>navigate('Settings')}>⚙</button><button onClick={()=>afterEditor(lockAll)}>Lock all</button></>}{busy&&<button onClick={()=>pending.current&&lock(pending.current.scope)}>Cancel opening</button>}</div></header>
  <main className={views.length?'with-nav':''}>{installPrompt&&<button onClick={()=>void installApp()}>Install StillPoint</button>}
   {formOpen&&<section className="panel">
    <div className="split"><h1>{mode==='online'?'Connect to Homebase':'Open offline copy'}</h1>{views.length>0&&!busy&&<button onClick={()=>setFormOpen(false)}>Cancel</button>}</div>
    <div className="tabs"><button aria-pressed={mode==='online'} disabled={busy} onClick={()=>{setMode('online');setMessage('')}}>Online</button><button aria-pressed={mode==='offline'} disabled={busy} onClick={()=>{setMode('offline');setMessage('')}}>Offline</button></div>
    {!WRITABLE_APP&&<p className="note">Use a disposable or read-only vault during testing.</p>}
    {WRITABLE_APP&&savedConnections.length>0&&<section className="saved-vaults" aria-label="Saved connections">
     <div className="split"><h2>Saved vaults</h2><button type="button" className="text-button" disabled={busy} onClick={newConnection}>New connection</button></div>
     <div className="saved-vault-list">{savedConnections.map(saved=><div className="saved-vault-row" key={saved.id}>
      <button className="saved-vault" type="button" aria-pressed={selectedConnection===saved.id} disabled={busy||sessions.current.has(saved.id)} onClick={()=>chooseConnection(saved)}>
       <strong>{vaultLabel(saved.label,saved.vault)}</strong><small>{saved.username} · {saved.base}</small>{sessions.current.has(saved.id)&&<small>Already open</small>}
      </button><button className="saved-vault-remove" type="button" aria-label={'Remove saved connection '+saved.label} title="Remove saved connection" disabled={busy} onClick={()=>forgetConnection(saved)}>×</button>
     </div>)}</div>
    </section>}
    <button disabled={busy||privateBusy} onClick={()=>void showRemembered()}>{WRITABLE_APP?'Protected offline unlock':'Find saved connections'}</button>
    {remembered&&<div>{remembered.length===0?<p className="note">No protected saved connections.</p>:remembered.map((r,i)=><div className="split" key={r.id}><span>Saved vault {i+1}</span><button disabled={busy||privateBusy||!passkeyAvailable()} onClick={()=>void openSaved(r)}>Verify and open offline</button><button disabled={busy||privateBusy||sessions.current.has(r.id)} onClick={()=>void forgetSaved(r)}>Forget</button></div>)}</div>}
    <form ref={connection} onSubmit={start}>
     <label>Server URL<input name="server" type="url" placeholder="https://homebase.example.org" defaultValue={STAGING||WRITABLE_APP&&LOCAL_HOMEBASE?location.origin:WRITABLE_APP?'https://vault.stillpoint.info':undefined} readOnly={STAGING} required disabled={busy} onChange={()=>{resetDiscovery();setSelectedConnection(null)}}/></label>
     {WRITABLE_APP&&mode==='online'&&<div className="vault-discovery">
      <label>Server admin password<div className="password-field"><input name="server-admin-password" type={showServerPassword?'text':'password'} autoComplete="off" autoCapitalize="none" spellCheck={false} disabled={busy||discovering}/><button type="button" onClick={()=>setShowServerPassword(v=>!v)} aria-label={showServerPassword?'Hide server password':'Show server password'}>{showServerPassword?'Hide':'Show'}</button></div></label>
      <button type="button" disabled={busy||discovering} onClick={()=>void queryVaults()}>{discovering?'Finding vaults…':'Query vaults'}</button>
      {discoveredVaults.length>0&&<label>Homebase vault<select aria-label="Available Homebase vaults" value={selectedDiscovered} disabled={busy} onChange={e=>chooseDiscovered(e.target.value)}><option value="">Select a vault</option>{discoveredVaults.map(vault=><option key={vault.id} value={vault.id}>{vaultLabel(vault.name,vault.id)}</option>)}</select></label>}
      {discoveryMessage&&<p role="status" className="note">{discoveryMessage}</p>}
     </div>}
     <label>Vault ID<input name="vault" required disabled={busy} autoCapitalize="none" autoCorrect="off" onChange={()=>{setSelectedConnection(null);setSelectedDiscovered('')}}/></label>
     <label>{WRITABLE_APP?'Display name':'Display name (session only)'}<input name="label" placeholder="Personal or Work" disabled={busy} onChange={()=>setSelectedConnection(null)}/></label>
     <label>Homebase username<input name="username" required disabled={busy} autoComplete="username" autoCapitalize="none" autoCorrect="off" spellCheck={false} onChange={()=>setSelectedConnection(null)}/></label>
     {mode==='online'&&<label>Homebase account password<div className="password-field"><input name="password" type={showPassword?'text':'password'} required disabled={busy} autoComplete="current-password" autoCapitalize="none"/><button type="button" onClick={()=>setShowPassword(v=>!v)} aria-label={showPassword?'Hide password':'Show password'}>{showPassword?'Hide':'Show'}</button></div></label>}
     <label>Vault encryption passphrase<div className="password-field"><input name="passphrase" type={showPassphrase?'text':'password'} required disabled={busy} autoComplete="off" autoCapitalize="none"/><button type="button" onClick={()=>setShowPassphrase(v=>!v)} aria-label={showPassphrase?'Hide passphrase':'Show passphrase'}>{showPassphrase?'Hide':'Show'}</button></div></label>
     {mode==='online'&&<label className="check"><input type="checkbox" name="keep" defaultChecked={WRITABLE_APP} disabled={busy||WRITABLE_APP}/> Keep verified pages for offline use</label>}
     <p className="note">{mode==='online'?'Account credentials go only to the specified server. Passphrase stays local.':'Use the same server, account and vault. No online login is needed. Revocation cannot remove an already saved copy.'} The app does not persist passwords or tokens.</p>
     <button className="primary" disabled={busy||privateBusy} type="submit">{busy?'Opening…':mode==='online'?(WRITABLE_APP?'Connect to Homebase':'Connect read-only'):'Unlock offline'}</button>
     {mode==='offline'&&<button type="button" disabled={busy} onClick={()=>void forgetCache()}>Forget offline copy</button>}
    </form><p className="note" role="status" aria-label="Offline shell">{shellMessage}</p>
   </section>}
   {message&&<p role="status" className="status">{message}</p>}
   {views.length>0&&<>
    <div className="scope-bar">{vaultSelect(scope,setScope,'Vault filter',true)}<span className="pill">{views.some(v=>v.writable)?`${views.reduce((n,v)=>n+(v.pendingPaths?.length??0),0)} pending`:'Read-only'}</span>{WRITABLE_APP&&<button onClick={syncAll}>Sync</button>}</div>
    <details className="sync-details"><summary>{views.length} unlocked · {views.filter(v=>!v.online).length} offline · {views.reduce((n,v)=>n+v.pages.length,0)} pages</summary>{views.map(v=><div className="sync-row" key={v.scope}><strong>{v.label}</strong><span role="status">{v.message}</span>{WRITABLE_APP&&!v.writable&&sessions.current.get(v.scope)?.writeAccess&&!v.manifest?.entries.size&&<button onClick={()=>{const s=sessions.current.get(v.scope);if(s&&window.confirm('This Homebase vault has no encrypted files. Initialize it with the passphrase you entered?'))void initializeEmptyVault(s,next=>publish(s,next)).catch(err=>setMessage(err.message))}}>Initialize empty vault</button>}<small>{v.progress.done}/{v.progress.total} attempted · {v.failures.length} unavailable · {v.fetched} object fetches · {v.reused} cache reads {v.manifest?' · '+v.manifest.checkpoint.slice(0,12):''}</small>{v.failures.length>0&&<ul>{v.failures.map(p=><li key={p}>{p}</li>)}</ul>}{WRITABLE_APP&&!v.online&&<button onClick={()=>setReconnectScope(v.scope)}>Reconnect online</button>}<button onClick={()=>afterEditor(()=>lock(v.scope))}>Lock {v.label}</button></div>)}</details>
    {reconnectScope&&<section className="panel"><h2>Reconnect {views.find(v=>v.scope===reconnectScope)?.label}</h2><form onSubmit={reconnect}><label>Homebase account password<input name="reconnect-password" type="password" autoComplete="current-password" required/></label><button type="submit" disabled={reconnecting}>{reconnecting?'Connecting…':'Connect and sync'}</button><button type="button" disabled={reconnecting} onClick={()=>setReconnectScope(null)}>Cancel</button></form></section>}
    {selectedPage?pageViewer(selectedPage):<>
    {screen==='Home'&&<><div className="split"><div><h1>Home</h1><p className="note">{today} · Your day at a glance</p></div><div className="tabs"><button onClick={()=>navigate('Settings')}>Customize</button>{writableVault()&&<button onClick={()=>afterEditor(()=>void createPage(writableVault()!))}>New page</button>}</div></div>{dashboard.filter(x=>!hidden.includes(x)).map(x=>dashboardBody[x]?.())}</>}
    {screen==='Tasks'&&<><div className="split"><h1>Tasks</h1>{writableVault()&&<button onClick={()=>afterEditor(()=>void newTask())}>New task</button>}</div><div className="tabs scroll">{taskViews.map(v=><button aria-pressed={!collectionId&&taskFilter===v} key={v} onClick={()=>{setTaskFilter(v);setCollectionId(null)}}>{v}</button>)}{collections.map(c=><button aria-pressed={collectionId===c.id} key={c.id} onClick={()=>setCollectionId(c.id)}>{c.label}</button>)}</div><label>Search hydrated tasks<input type="search" value={query} onChange={e=>setQuery(e.target.value)}/></label><h2>{currentCollection?.label??taskFilter}</h2>{taskFilter==='Today'&&!currentCollection?<>{section('Overdue',taskRows(shownTasks.filter(t=>t.due&&t.due<today)))}{section('Today',taskRows(shownTasks.filter(t=>!t.due||t.due>=today)))}</>:taskRows(shownTasks)}
    <details className="panel"><summary>Smart collections (session only)</summary>{collections.map(c=><div className="split" key={c.id}><span>{c.label}</span><button onClick={()=>{setCollections(old=>old.filter(x=>x.id!==c.id));setCollectionId(null)}}>Remove</button></div>)}<form onSubmit={addCollection}><label>Name<input name="name" required/></label><label>Text contains<input name="text"/></label><label>Tag<input name="tag"/></label><label>Priority<select name="priority"><option value="">Any</option>{[0,1,2,3].map(p=><option key={p}>{p}</option>)}</select></label><label>Status<select name="status"><option value="all">Any</option><option value="todo">Open</option><option value="done">Completed</option></select></label><button type="submit">Save collection</button></form></details></>}
    {screen==='Journal'&&<><h1>Journal</h1>{vaultSelect(journalView?.scope??'',value=>afterEditor(()=>{setJournalScope(value);setRaw(false)}),'Journal vault')}<label>Date<input type="date" value={date} onChange={e=>{const value=e.target.value;afterEditor(()=>{setDate(value);setRaw(false)})}}/></label><div className="tabs">{(['Timeline','Tasks','Page'] as const).map(m=><button key={m} aria-pressed={journalMode===m} onClick={()=>afterEditor(()=>{setJournalMode(m);setRaw(false)})}>{m}</button>)}</div>{!journalPage?<div className="empty">{journalPagePath?'Journal page not hydrated.':'No journal page for this date.'}{journalView?.writable&&!journalPagePath&&<button onClick={()=>{const [y,m,d]=date.split('-');if(d)void createPage(journalView,`Journal/${y}/${m}/${d}/${d}.md`)}}>Create journal page</button>}</div>:journalMode==='Tasks'?taskRows(allTasks.filter(t=>t.scope===journalPage.scope&&t.path===journalPage.path)):journalMode==='Page'?pageViewer(journalPage,true):<>{journalCaptures(journalPage.text).map(c=><article className="panel" key={c.line}><small>{c.time}</small><MarkdownView text={c.body} path={journalPage.path} paths={[...(journalView?.manifest?.entries.keys()??[])]} open={path=>follow({scope:journalPage.scope,path})}/></article>)}<div className="panel"><p className="note">All journal text, including unclassified entries, remains available in the full page.</p><button onClick={()=>setJournalMode('Page')}>Open full journal page</button></div></>}</>}
    {screen==='Vault'&&<><div className="split"><h1>Vault</h1>{vaultView?.writable&&<button onClick={()=>void createPage(vaultView)}>New page</button>}</div>{vaultSelect(vaultView?.scope??'',v=>{setVaultScope(v);setFolder('');setQuery('')},'Browse vault')}<div className="tabs"><button aria-pressed={vaultMode==='tree'} onClick={()=>setVaultMode('tree')}>Folders</button><button aria-pressed={vaultMode==='pages'} onClick={()=>setVaultMode('pages')}>Pages</button><button aria-pressed={vaultMode==='files'} onClick={()=>setVaultMode('files')}>All files</button></div>
    {vaultMode==='tree'?<><div className="split"><button onClick={()=>setFolder('')}>Root</button>{folder&&<button onClick={()=>setFolder(folder.split('/').slice(0,-1).join('/'))}>Up</button>}</div><p className="note">{folder||'/'}</p><div className="list">{folderListing.dirs.map(d=><button key={d} onClick={()=>setFolder(folder?folder+'/'+d:d)}>▱ {d} ›</button>)}{folderListing.files.map(fileRow)}</div></>:<><label>Search {vaultMode==='pages'?'hydrated pages':'file paths'}<input type="search" value={query} onChange={e=>setQuery(e.target.value)}/></label><div className="list">{vaultMode==='pages'?allPages.filter(p=>p.scope===vaultView?.scope&&(p.path+'\n'+p.text).toLocaleLowerCase().includes(needle)).map(p=><button key={pageKey(p)} onClick={()=>openPage(p)}>{p.path}</button>):filePaths.filter(p=>p.toLocaleLowerCase().includes(needle)).map(fileRow)}</div></>}</>}
    {screen==='Search'&&<><h1>Search</h1><label>Search unlocked vaults<input type="search" value={query} onChange={e=>setQuery(e.target.value)}/></label>{needle?globalSearch?.query===needle?<>{section('Pages',cards(searchPages))}{section('Tasks',taskRows(searchTasks))}</>:<p className="note">Searching unlocked vaults…</p>:<p className="empty">Enter text to search available vaults.</p>}</>}
    {screen==='Settings'&&<><h1>Settings</h1><section className="panel"><h2>Unlocked vaults</h2>{views.map(v=><div className="split" key={v.scope}><span>{v.label}<small>{v.online?'Online':'Offline'} · {v.pages.length} pages</small></span><button onClick={()=>afterEditor(()=>lock(v.scope))}>Lock {v.label}</button></div>)}<button className="primary" onClick={()=>setFormOpen(true)}>Add vault</button></section><section className="panel"><h2>Dashboard layout</h2><p className="note">Device-local encrypted preferences can be explicitly saved to an unlocked vault’s local copy. Cross-vault collections remain session-only; no settings are synced to Homebase.</p>{dashboard.map((d,i)=><div className="layout-row" key={d}><label className="check"><input type="checkbox" checked={!hidden.includes(d)} onChange={e=>setHidden(old=>e.target.checked?old.filter(x=>x!==d):[...old,d])}/>{d}</label><button aria-label={'Move '+d+' up'} disabled={i===0} onClick={()=>setDashboard(old=>old.map((x,j)=>j===i?old[i-1]:j===i-1?d:x))}>↑</button><button aria-label={'Move '+d+' down'} disabled={i===dashboard.length-1} onClick={()=>setDashboard(old=>old.map((x,j)=>j===i?old[i+1]:j===i+1?d:x))}>↓</button></div>)}<label className="check"><input type="checkbox" checked={compact} onChange={e=>setCompact(e.target.checked)}/> Compact cards</label><label>Startup screen<select value={startup} onChange={e=>setStartup(e.target.value as Preferences['startup'])}>{startupChoices.map(x=><option key={x}>{x}</option>)}</select></label>
    {views.filter(v=>sessions.current.get(v.scope)?.cache).map(v=><div className="split" key={v.scope}><span>{v.label}</span><button disabled={privateBusy} onClick={()=>{const s=sessions.current.get(v.scope);if(s)void savePreferences(s)}}>Save preferences</button><button disabled={privateBusy} onClick={()=>{const s=sessions.current.get(v.scope);if(s)void loadPreferences(s).catch(()=>setMessage('Saved preferences could not be authenticated.'))}}>Load preferences</button></div>)}
    </section><section className="panel"><h2>Offline security</h2><p>{offlineReady?'Offline shell ready.':'Offline shell not verified.'} The reader locks on page exit or after five minutes in the background. Protected offline unlock requires a user-verified PRF passkey; manual passphrase remains available. Account passwords and tokens are never saved. {WRITABLE_APP?'Local edits and attachments are encrypted and synchronized when Homebase is reachable.':'No remote writes.'}</p>{views.filter(v=>sessions.current.get(v.scope)?.cache).map(v=><div className="split" key={v.scope}><span>{v.label}</span><button disabled={privateBusy||!passkeyAvailable()} onClick={()=>{const s=sessions.current.get(v.scope);if(s)void rememberVault(s)}}>Remember protected unlock</button></div>)}</section></>}
    </>}
    {attachment&&<section className="panel"><p>{attachment.path}</p><a download={attachment.path.split('/').at(-1)} href={attachment.url}>Download verified file</a><button onClick={clearAttachment}>Clear</button></section>}
   </>}
  </main>
  {views.length>0&&<nav className="bottom-nav" aria-label="Primary">{(['Home','Tasks','Journal','Vault'] as const).map((v,i)=><button key={v} aria-current={screen===v?'page':undefined} onClick={()=>navigate(v)}><span aria-hidden="true">{['⌂','☑','▤','▱'][i]}</span>{v}</button>)}</nav>}
 </div>
}
createRoot(document.getElementById('root')!).render(<App/>);
