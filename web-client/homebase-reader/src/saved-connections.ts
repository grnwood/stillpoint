import {cacheScope} from './cache.ts';
import {serverUrl,validateVaultId} from './protocol.ts';
import type {Identity} from './privateRecords.ts';

export const SAVED_CONNECTIONS_KEY='stillpoint.homebase.connections.v1';
export type SavedConnection=Identity&{id:string};
type ConnectionStorage=Pick<Storage,'getItem'|'setItem'>;

function normalize(identity:Identity):SavedConnection{
 const base=serverUrl(identity.base),vault=validateVaultId(identity.vault),username=identity.username.trim();
 return {id:cacheScope(base,vault,username),base,vault,username,label:identity.label.trim()||vault};
}

export function loadSavedConnections(storage?:ConnectionStorage):SavedConnection[]{
 try{
  const records:unknown=JSON.parse((storage??localStorage).getItem(SAVED_CONNECTIONS_KEY)||'[]');
  if(!Array.isArray(records))return [];
  const connections=new Map<string,SavedConnection>();
  for(const record of records){
   if(!record||!['base','vault','username','label'].every(key=>typeof record[key]==='string'))continue;
   try{const connection=normalize(record);connections.set(connection.id,connection)}catch{/* Ignore invalid stored entries. */}
  }
  return [...connections.values()];
 }catch{return []}
}

export function rememberConnection(identity:Identity,storage:ConnectionStorage=localStorage):SavedConnection[]{
 const connection=normalize(identity);
 const previous=loadSavedConnections(storage),existing=previous.find(item=>item.id===connection.id);
 if(connection.label===connection.vault&&existing)connection.label=existing.label;
 const next=[connection,...previous.filter(item=>item.id!==connection.id)];
 // Persist only connection metadata, even when supplied a full login object.
 storage.setItem(SAVED_CONNECTIONS_KEY,JSON.stringify(next));
 return next;
}

export function removeConnection(id:string,storage:ConnectionStorage=localStorage):SavedConnection[]{
 const next=loadSavedConnections(storage).filter(item=>item.id!==id);
 storage.setItem(SAVED_CONNECTIONS_KEY,JSON.stringify(next));
 return next;
}
