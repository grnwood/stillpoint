import {test} from 'node:test';
import assert from 'node:assert/strict';
import {pageKey,scopedTasks,filterTasks,collectionTasks,listFolder,journalPath,journalCaptures,resolveLocalLink,localDate} from '../src/views.ts';
const pages=[{scope:'a',vaultLabel:'Personal',path:'Home/Home.md',text:'- [ ] Repair tile !! @home <2026-12-14\n- [x] Done'}, {scope:'b',vaultLabel:'Work',path:'Home/Home.md',text:'- [ ] Send report ! @work <2026-12-19'}];
test('vault identities and task filters do not collide',()=>{
 const tasks=scopedTasks(pages);
 assert.notEqual(pageKey(pages[0]),pageKey(pages[1]));
 assert.equal(tasks[0].id,tasks[2].id);assert.notEqual(tasks[0].scope,tasks[2].scope);
 assert.deepEqual(filterTasks(tasks,'Today','2026-12-14').map(t=>t.text),['Repair tile']);
 assert.deepEqual(filterTasks(tasks,'Upcoming','2026-12-14').map(t=>t.text),['Send report']);
 assert.equal(filterTasks(tasks,'Completed','2026-12-14').length,1);
 assert.equal(collectionTasks(tasks,{id:'1',label:'X',scope:'a',priority:2,status:'todo',tag:'@HOME',text:'tile'}).length,1);
 assert.equal(collectionTasks(tasks,{id:'2',label:'X',scope:'b',priority:2,status:'todo',tag:'home',text:'tile'}).length,0);
});
test('folder navigation and canonical journal path',()=>{
 assert.deepEqual(listFolder(['Home/Home.md','Home/photo.bin','Journal/2026/12/14/14.md'],'Home'),{dirs:[],files:['Home/Home.md','Home/photo.bin']});
 assert.equal(journalPath('2026-12-14',['Journal/2026/12/14/14.txt','Journal/2026/12/14/14.md']),'Journal/2026/12/14/14.md');
 assert.equal(localDate(new Date(2026,11,14,23)), '2026-12-14');
 assert.equal(journalCaptures('# Journal\n## QuickCaptures\n- *09:15*\n  work capture\n## Other\n- *10:15*\n  no').length,1);
});
test('local links conservative and same-vault only',()=>{
 const paths=['Home/Home.md','Home/photo.bin','Other/Other.md'];
 assert.equal(resolveLocalLink('photo.bin','Home/Home.md',paths),'Home/photo.bin');
 assert.equal(resolveLocalLink('__spwiki__/'+encodeURIComponent(':Other'),'Home/Home.md',paths),'Other/Other.md');
 for(const link of ['https://example.com/a','javascript:alert(1)','../../Other/Other.md','//example.com','photo.bin#x'])assert.equal(resolveLocalLink(link,'Home/Home.md',paths),null);
});
