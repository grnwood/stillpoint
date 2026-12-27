import type {Collection} from './views.ts';
export const dashboardDefaults=['Today','Quick notes','Pinned','Overdue','Inbox','Journal','Recent','Collections'];
export const startupChoices=['Home','Tasks','Journal','Vault'] as const;
export type Preferences={version:1;dashboard:string[];hidden:string[];compact:boolean;startup:typeof startupChoices[number];pins:string[];collections:Collection[]};
export function parsePreferences(bytes:Uint8Array,scope:string):Preferences{
 const v=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes)) as Preferences;
 if(!v||v.version!==1||!Array.isArray(v.dashboard)||v.dashboard.length!==dashboardDefaults.length||new Set(v.dashboard).size!==dashboardDefaults.length||v.dashboard.some(s=>!dashboardDefaults.includes(s))||!Array.isArray(v.hidden)||v.hidden.some(s=>!dashboardDefaults.includes(s))||typeof v.compact!=='boolean'||!startupChoices.includes(v.startup)||!Array.isArray(v.pins)||v.pins.length>500||v.pins.some(p=>typeof p!=='string'||!p||p.length>4096)||!Array.isArray(v.collections)||v.collections.length>100)throw new Error('Unsupported local preference record');
 for(const c of v.collections){
  if(!c||c.scope!==scope||typeof c.id!=='string'||typeof c.label!=='string'||typeof c.text!=='string'||typeof c.tag!=='string'||!['all','todo','done'].includes(c.status)||!(c.priority===null||[0,1,2,3].includes(c.priority)))throw new Error('Invalid scoped collection');
 }
 return v;
}
