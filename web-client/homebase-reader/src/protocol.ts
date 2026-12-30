// Homebase transport. Publication is enabled only for explicitly writable sessions.
import { sha256 } from '@noble/hashes/sha2.js';

export type Entry = { size: number; mtime: number; kind: 'file'; object_id: string };
export type Manifest = { checkpoint: string; entries: ReadonlyMap<string, Entry>; bytes: Uint8Array };
type Tokens = { access_token: string; refresh_token: string };
const hashPattern = /^[a-f0-9]{64}$/;
const vaultPattern = /^[A-Za-z0-9._:-]{1,128}$/;
const decoder = new TextDecoder('utf-8', { fatal: true });
export const hex = (bytes: Uint8Array) => Array.from(bytes, x => x.toString(16).padStart(2, '0')).join('');
export const digest = (bytes: Uint8Array) => hex(sha256(bytes));
const record = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
function requireHash(v: unknown): string {
  if (typeof v !== 'string' || !hashPattern.test(v)) throw new Error('Invalid Homebase object identifier');
  return v;
}
export function serverUrl(value: string): string {
  const u = new URL(value.trim());
  if (u.username || u.password || u.search || u.hash) throw new Error('Use a server URL without credentials, query or fragment');
  if (u.protocol !== 'https:' && !(u.protocol === 'http:' && ['localhost','127.0.0.1','[::1]'].includes(u.hostname)))
    throw new Error('Homebase requires HTTPS (HTTP only for loopback development)');
  return u.href.replace(/\/+$/, '');
}
export function validateVaultId(id: string) {
  if (!vaultPattern.test(id) || id === '.' || id === '..') throw new Error('Invalid vault ID');
  return id;
}
export type DiscoveredVault={id:string;name:string};
export function vaultLabel(name:string,id:string){
  const shortId=id.length>8?id.slice(0,8)+'…':id;
  return `${name.trim()&&name!==id?name:'Unnamed vault'} · ${shortId}`;
}
export async function discoverHomebaseVaults(server:string,password:string,fetcher:typeof fetch=fetch.bind(globalThis)):Promise<DiscoveredVault[]>{
  const base=serverUrl(server);
  if(!password)throw new Error('Enter the server admin password');
  const secret=new TextEncoder().encode(password);
  let passwordHash:string;
  try{passwordHash=digest(secret)}finally{secret.fill(0)}
  const response=await fetcher(base+'/v1/homebase/bootstrap/vaults',{
    headers:{'X-Server-Admin-Password':passwordHash},cache:'no-store',credentials:'omit',redirect:'error',
    referrerPolicy:'no-referrer',signal:AbortSignal.timeout(20000),
  });
  if(response.status===401||response.status===403)throw new Error('Invalid server admin password');
  if(!response.ok)throw new Error(`Vault discovery failed (${response.status})`);
  const data:unknown=JSON.parse(decoder.decode(await limitedBytes(response,2*1024*1024)));
  if(!record(data)||!Array.isArray(data.vaults))throw new Error('Invalid vault list returned by Homebase');
  const vaults=new Map<string,DiscoveredVault>();
  for(const item of data.vaults){
    if(!record(item)||typeof item.vault_id!=='string'||item.vault_id.startsWith('.'))continue;
    try{
      const id=validateVaultId(item.vault_id);
      vaults.set(id,{id,name:typeof item.vault_name==='string'?item.vault_name.trim():''});
    }catch{/* Ignore invalid vault directory identifiers. */}
  }
  return [...vaults.values()].sort((a,b)=>(a.name||'Unnamed vault').localeCompare(b.name||'Unnamed vault')||a.id.localeCompare(b.id));
}
export function safePath(path: string) {
  return path.length > 0 && path === path.trim() && !/[\\\u0000-\u001f\u007f]/.test(path) &&
    !path.split('/').some(p => !p || p === '.' || p === '..') && !/^[A-Za-z]:/.test(path);
}
export function parseManifest(bytes: Uint8Array, checkpoint: string, vault: string): Manifest {
  if (digest(bytes) !== requireHash(checkpoint)) throw new Error('Manifest hash mismatch');
  const body: unknown = JSON.parse(decoder.decode(bytes));
  if (!record(body) || body.schema_version !== 1 || body.vault_id !== vault || !record(body.entries))
    throw new Error('Unsupported manifest or wrong vault');
  const entries = new Map<string, Entry>();
  for (const [path, value] of Object.entries(body.entries)) {
    if (!safePath(path) || !record(value) || value.kind !== 'file' ||
      typeof value.size !== 'number' || !Number.isSafeInteger(value.size) || value.size < 0 ||
      typeof value.mtime !== 'number' || !Number.isFinite(value.mtime))
      throw new Error('Unsupported manifest entry or unsafe path');
    entries.set(path, { size: value.size, mtime: value.mtime, kind:'file', object_id:requireHash(value.object_id) });
  }
  return { checkpoint, entries, bytes };
}
export function isPage(path: string): boolean {
  const parts = path.split('/'), name = parts.at(-1) ?? '', parent = parts.at(-2);
  return !!parent && !parts.slice(0,-1).some(p=>['.stillpoint','.sp_folder','.git','.codex'].includes(p)) &&
    !path.includes('.sync-conflict-') && /\.(md|txt)$/i.test(name) && name.slice(0,name.lastIndexOf('.')) === parent;
}
export class HomebaseAccessError extends Error {}
export class HomebaseCheckpointConflict extends Error {}
export class HomebaseReader {
  readonly base: string;
  readonly vault: string;
  vaultName = '';
  private tokens: Tokens | null = null;
  private refreshFlight: Promise<void> | null = null;
  private readonly lifetime = new AbortController();
  private readonly allowWrites: boolean;
  constructor(base: string, vault: string, privateFetch: typeof fetch = fetch.bind(globalThis), allowWrites = false) {
    this.base = serverUrl(base); this.vault = validateVaultId(vault); this.fetcher = privateFetch;
    this.allowWrites = allowWrites;
  }
  private readonly fetcher: typeof fetch;
  close() { this.lifetime.abort(); this.tokens = null; }
  private async call(path: string, method: 'GET'|'POST'|'PUT', body?: object, access?: string) {
    if (this.lifetime.signal.aborted) throw new Error('Session closed');
    const headers: Record<string,string> = {};
    if (body) headers['Content-Type'] = body instanceof ArrayBuffer ? 'application/octet-stream' : 'application/json';
    if (access) headers.Authorization = 'Bearer ' + access;
    const res = await this.fetcher(this.base + '/v1/homebase/' + path, {
      method, headers, body: body instanceof ArrayBuffer ? body : body ? JSON.stringify(body) : undefined,
      cache:'no-store', credentials:'omit', redirect:'error', referrerPolicy:'no-referrer',
      signal:AbortSignal.any([this.lifetime.signal, AbortSignal.timeout(60_000)])
    });
    if (this.lifetime.signal.aborted) throw new Error('Session closed');
    return res;
  }
  private async tokenReply(res: Response) {
    if (res.status===401||res.status===403) throw new HomebaseAccessError('Homebase access denied. Unlock again with valid account credentials.');
    if (!res.ok) throw new Error('Homebase authentication failed (' + res.status + ')');
    const t: unknown = JSON.parse(decoder.decode(await limitedBytes(res,64*1024)));
    if (!record(t) || t.vault_id !== this.vault || t.token_type !== 'bearer' ||
      typeof t.access_token !== 'string' || !t.access_token || typeof t.refresh_token !== 'string' || !t.refresh_token)
      throw new Error('Invalid authentication response');
    if (this.lifetime.signal.aborted) throw new Error('Session closed');
    this.tokens = {access_token:t.access_token,refresh_token:t.refresh_token};
  }
  async connect(username: string, password: string) {
    if (this.tokens) throw new Error('Already connected');
    await this.tokenReply(await this.call('bootstrap/connect','POST',{vault_id:this.vault,username,password}));
  }
  private refresh() {
    if (!this.refreshFlight) {
      const token = this.tokens?.refresh_token;
      if (!token) throw new Error('Not connected');
      this.refreshFlight = this.call('bootstrap/refresh','POST',{vault_id:this.vault,refresh_token:token})
        .then(r=>this.tokenReply(r)).finally(()=>{this.refreshFlight=null});
    }
    return this.refreshFlight;
  }
  private async authorized(path: string, method: 'GET'|'PUT' = 'GET', body?: object) {
    const access = this.tokens?.access_token;
    if (!access) throw new Error('Not connected');
    let res=await this.call(encodeURIComponent(this.vault)+'/'+path,method,body,access);
    if (res.status===401) {
      if (this.tokens?.access_token===access) await this.refresh();
      if (!this.tokens) throw new Error('Session closed');
      res=await this.call(encodeURIComponent(this.vault)+'/'+path,method,body,this.tokens.access_token);
    }
    if(res.status===401||res.status===403)throw new HomebaseAccessError('Homebase access denied. Unlock again with valid account credentials.');
    return res;
  }
  private read(path:string){return this.authorized(path)}
  async writeAccess(){
    if(!this.allowWrites)return false;
    const res=await this.read('auth/me');
    if(!res.ok)throw new Error('Could not verify Homebase write access');
    const user:unknown=JSON.parse(decoder.decode(await limitedBytes(res,64*1024)));
    if(record(user)&&typeof user.vault_name==='string')this.vaultName=user.vault_name.trim();
    return record(user)&&user.can_write===true&&user.checkpoint_cas===true;
  }
  private async put(path:string,body:object){
    if(!this.allowWrites)throw new Error('This connection is read-only');
    const res=await this.authorized(path,'PUT',body);
    if(res.status===409&&path==='latest/cas')throw new HomebaseCheckpointConflict('Homebase checkpoint changed');
    if(!res.ok)throw new Error('Homebase publication failed ('+res.status+')');
    return JSON.parse(decoder.decode(await limitedBytes(res,64*1024))) as Record<string,unknown>;
  }
  async putObject(entry:Entry,bytes:Uint8Array){
    if(bytes.length!==entry.size+45||digest(bytes)!==entry.object_id)throw new Error('Invalid staged object');
    await this.put('objects/'+requireHash(entry.object_id),bytes.slice().buffer);
  }
  async putManifest(manifest:Manifest){
    if(digest(manifest.bytes)!==manifest.checkpoint)throw new Error('Invalid staged manifest');
    await this.put('manifests/'+requireHash(manifest.checkpoint),manifest.bytes.slice().buffer);
  }
  async compareLatest(expected:string|null,checkpoint:string){
    const reply=await this.put('latest/cas',{expected_checkpoint_id:expected,checkpoint_id:requireHash(checkpoint)});
    if(reply.checkpoint_id!==checkpoint)throw new Error('Unverified checkpoint acknowledgement');
  }
  async manifest(verified?: Manifest): Promise<Manifest|null> {
    const latest=await this.read('latest');
    if (latest.status===404) return null;
    if (!latest.ok) throw new Error('Homebase latest failed ('+latest.status+')');
    const head: unknown=JSON.parse(decoder.decode(await limitedBytes(latest,64*1024)));
    if (!record(head)||head.schema_version!==1||head.vault_id!==this.vault) throw new Error('Invalid head');
    const checkpoint=requireHash(head.checkpoint_id);
    if(verified?.checkpoint===checkpoint)return verified;
    const res=await this.read('manifests/'+checkpoint);
    if (!res.ok) throw new Error('Manifest fetch failed ('+res.status+')');
    return parseManifest(await limitedBytes(res,32*1024*1024),checkpoint,this.vault);
  }
  async object(entry: Entry): Promise<Uint8Array> {
    const id=requireHash(entry.object_id);
    // Temporary read-only size ceiling; no unbounded whole-object allocations.
    if (!Number.isSafeInteger(entry.size)||entry.size<0||entry.size>32*1024*1024) throw new Error('Object exceeds reader limit (32 MiB)');
    const res=await this.read('objects/'+id);
    if (!res.ok) throw new Error('Object fetch failed ('+res.status+')');
    const bytes=await limitedBytes(res,entry.size+45);
    if (bytes.length!==entry.size+45||digest(bytes)!==id) throw new Error('Object size or hash mismatch');
    return bytes;
  }
}
async function limitedBytes(res: Response, max: number) {
  const declared=res.headers.get('content-length');
  if (declared && Number(declared)>max) { await res.body?.cancel(); throw new Error('Response exceeds reader limit'); }
  if (!res.body) throw new Error('Missing response body');
  const reader=res.body.getReader(), chunks:Uint8Array[]=[];
  let size=0;
  try {
    while (true) {
      const {done,value}=await reader.read();
      if (done) break;
      size+=value.length;
      if (size>max) {await reader.cancel();throw new Error('Response exceeds reader limit');}
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const out=new Uint8Array(size); let offset=0;
  for (const chunk of chunks) {out.set(chunk,offset);offset+=chunk.length;}
  return out;
}
