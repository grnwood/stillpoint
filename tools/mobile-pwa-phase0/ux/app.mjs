// Synthetic UX exercise only. No real vault, persistence, network, camera, microphone or sync.
const $ = id => document.getElementById(id);
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const TODAY = "2026-12-14";
let screen = "Home", scope = "all", view = "Today", journalView = "Timeline", date = TODAY, journalVault = "Personal", vault = "Personal", folder = "", offline = false, draft = null, toastTimer;
const locked = new Set();
let tasks = [
 {id:1,title:"Review architecture decisions",vault:"Work",page:"Projects / OMS",due:TODAY,priority:2,tags:"architecture",done:false},
 {id:2,title:"Call about car service",vault:"Personal",page:"Home / Car",due:"2026-12-13",priority:1,tags:"errands",done:false},
 {id:3,title:"Pick up ingredients",vault:"Personal",page:"Inbox",due:TODAY,priority:0,tags:"errands",done:false},
 {id:4,title:"Send meeting notes",vault:"Work",page:"Inbox",due:"",priority:0,tags:"work",done:false},
 {id:5,title:"Plan weekend hike",vault:"Personal",page:"Outdoors",due:"2026-12-19",priority:0,tags:"home",done:false},
 {id:6,title:"Renew library card",vault:"Personal",page:"Inbox",due:TODAY,priority:0,tags:"errands",done:true}
];
let notes = [
 {id:10,title:"Weekend ideas",body:"Try the trail near the river. Pack a thermos and a book.",vault:"Personal",page:"Quick Notes"},
 {id:11,title:"Integration questions",body:"Which events need a durable receipt? Review with the team.",vault:"Work",page:"Quick Notes"}
];
let pages = [
 {id:20,title:"OMS architecture",body:"Decisions and boundaries for release orchestration.",vault:"Work",page:"Projects / OMS",pin:true},
 {id:21,title:"Home projects",body:"Kitchen tile, garage shelves, winter maintenance.",vault:"Personal",page:"Home",pin:true},
 {id:22,title:"Reading list",body:"Books, quotes and ideas to revisit.",vault:"Personal",page:"Library",pin:false},
 {id:23,title:"Meeting notes",body:"Discuss rollout and deployment dependencies.",vault:"Work",page:"Projects",pin:false}
];
let captures = [{id:30,date:TODAY,time:"08:40",vault:"Personal",body:"A quiet morning. Plan the week before opening email."},{id:31,date:TODAY,time:"12:15",vault:"Personal",body:"Photo: paint color sample (demo attachment)"}];
let collections = [{name:"Errands",tag:"errands"},{name:"Architecture",tag:"architecture"}];
let sections = ["Today","Quick notes","Pinned","Overdue","Inbox","Journal","Recent","Collections"];
const hidden = new Set();
let density = "Cards", startup = "Home";
const available = item => !locked.has(item.vault);
const visible = item => available(item) && (scope === "all" || item.vault === scope);
const visibleTasks = () => tasks.filter(visible);
const uid = () => Date.now() + Math.floor(Math.random()*1000);
const blank = msg => '<div class="blank">'+esc(msg)+'</div>';
const chip = (label,action,active=false) => '<button class="chip '+(active?'active':'')+'" data-action="'+action+'" aria-pressed="'+active+'">'+esc(label)+'</button>';
const section = (name, content, action="", label="View all") => '<section class="section"><div class="section-head"><h2>'+esc(name)+'</h2>'+(action?'<button data-action="'+action+'">'+label+'</button>':'')+'</div>'+content+'</section>';
const taskRows = items => items.length?items.map(t=>'<article class="task '+(t.done?'done':'')+'"><button class="check" data-action="toggle:'+t.id+'" aria-label="'+(t.done?'Reopen ':'Complete ')+esc(t.title)+'" aria-pressed="'+t.done+'">'+(t.done?'✓':'')+'</button><button class="detail" data-action="task:'+t.id+'"><strong>'+esc(t.title)+'</strong><small>'+esc(t.vault)+' · '+esc(t.page)+'</small><div class="'+(t.due&&t.due<TODAY&&!t.done?'due':'muted')+'">'+esc(t.due||"No due date")+(t.priority?' · Priority '+t.priority:'')+'</div></button></article>').join(""):blank("Nothing here in the selected unlocked vaults.");
const cards = (items,type) => items.length?'<div class="tiles">'+items.map(n=>'<button class="tile" data-action="'+type+':'+n.id+'"><small>'+esc(n.vault)+' · '+esc(n.page)+'</small><strong>'+esc(n.title)+'</strong><span class="muted">'+esc(n.body)+'</span></button>').join("")+'</div>':blank("No items in this view.");
function tasksFor(v) {
 const xs=visibleTasks(), c=collections.find(x=>x.name===v);
 return xs.filter(t=>v==="Completed"?t.done:!t.done&&(v==="All"||v==="Inbox"&&t.page==="Inbox"||v==="Today"&&t.due&&t.due<=TODAY||v==="Overdue"&&t.due&&t.due<TODAY||v==="Upcoming"&&t.due>TODAY||c&&t.tags.split(/\s+/).includes(c.tag)));
}
function home(){
 const sectionsHtml = {
 Today:()=>section("Today",taskRows(tasksFor("Today").filter(t=>t.due===TODAY).slice(0,3)),"view:Today"),
 Overdue:()=>section("Overdue",taskRows(tasksFor("Overdue").slice(0,2)),"view:Today"),
 Inbox:()=>section("Inbox",'<button class="tile accent" data-action="view:Inbox"><span class="count">'+tasksFor("Inbox").length+'</span><strong>Unprocessed tasks</strong></button>'),
 Journal:()=>section("Journal",'<button class="tile" data-action="screen:Journal"><small>Monday, December 14</small><strong>Open today’s journal</strong><span class="muted">Capture a thought, reflect, or plan.</span></button>'),
 Pinned:()=>section("Pinned pages",cards(pages.filter(n=>n.pin&&visible(n)),"page")),
 "Quick notes":()=>section("Quick notes",cards(notes.filter(visible),"note"),"notes","Open notes"),
 Recent:()=>section("Recent pages",cards(pages.filter(visible).slice().reverse().slice(0,3),"page")),
 Collections:()=>section("Smart collections",'<div class="tiles">'+collections.map(c=>'<button class="tile" data-action="view:'+esc(c.name)+'"><strong>'+esc(c.name)+'</strong><span class="muted">'+tasksFor(c.name).length+' open tasks</span></button>').join("")+'</div>',"collections","Manage")
 };
 return '<h1>Home</h1><p class="muted">Monday, December 14 · Your day at a glance</p><div class="line"><button class="link" data-action="dashboard">Customize dashboard</button><button class="link" data-action="notes">Quick notes</button></div>'+sections.filter(s=>!hidden.has(s)).map(s=>sectionsHtml[s]()).join("");
}
function taskScreen(){
 return '<div class="line"><h1>Tasks</h1><button class="secondary" data-action="new-task">+ Task</button></div><div class="chips">'+["Inbox","Today","Upcoming","All","Completed",...collections.map(c=>c.name)].map(v=>chip(v,"view:"+esc(v),view===v)).join("")+'</div><div class="line"><h2>'+esc(view)+'</h2><button class="link" data-action="collections">Collections</button></div>'+ (view==="Today"?section("Overdue",taskRows(tasksFor(view).filter(t=>t.due<TODAY)))+section("Due today",taskRows(tasksFor(view).filter(t=>t.due===TODAY))):taskRows(tasksFor(view)));
}
function journal(){
 const items=captures.filter(c=>c.vault===journalVault&&c.date===date);
 const text=journalView==="Timeline"?(items.length?'<div class="timeline">'+items.map(c=>'<article><small>'+esc(c.time)+'</small><div class="panel">'+esc(c.body)+'</div></article>').join("")+'</div>':blank("No captures on this date.")) : journalView==="Tasks"?taskRows(tasks.filter(t=>t.vault===journalVault&&t.page==="Journal / "+date)):'<div class="panel"><h3>'+esc(date)+'</h3><pre class="mono">'+esc("# "+date+"\n\n## QuickCaptures\n"+items.map(c=>"- "+c.time+" — "+c.body).join("\n"))+'</pre><button class="link" data-action="journal-edit">Markdown editor</button></div>';
 return '<h1>Journal</h1><div class="line"><select id="journal-vault" aria-label="Journal vault">'+["Personal","Work"].map(v=>'<option '+(v===journalVault?'selected':'')+'>'+v+'</option>').join("")+'</select><input class="date" id="date" aria-label="Journal date" type="date" value="'+esc(date)+'"></div>'+ (locked.has(journalVault)?blank("Vault locked. Unlock from settings to view journal."):'<div class="chips">'+["Timeline","Tasks","Page"].map(v=>chip(v,"journal:"+v,journalView===v)).join("")+'</div><button class="secondary" data-action="journal-capture">+ Add entry</button>'+text);
}
function vaultScreen(){
 const ns=pages.filter(p=>p.vault===vault&&available(p)&&(folder===""||p.page.startsWith(folder)));
 return '<h1>Vault</h1><label class="label">Vault<select id="browse-vault">'+["Personal","Work"].map(v=>'<option '+(v===vault?'selected':'')+'>'+v+'</option>').join("")+'</select></label>'+ (locked.has(vault)?blank("This vault is locked."):'<div class="line"><button class="link" data-action="folder:">Root</button><small>'+esc(folder||"Folders and pages")+'</small></div>'+(!folder?[...new Set(ns.map(n=>n.page.split(" / ")[0]))].map(f=>'<button class="list-button" data-action="folder:'+esc(f)+'">▱ '+esc(f)+' <span>›</span></button>').join(""):"")+section("Pages",cards(ns,"page")));
}
function notesScreen(){return '<div class="line"><h1>Quick notes</h1><button class="secondary" data-action="new-note">+ Note</button></div><p class="muted">Capture now. Organize when ready.</p>'+section("Notes",cards(notes.filter(visible),"note"))+section("Pinned",cards(pages.filter(n=>visible(n)&&n.pin),"page"))}
function render(){
 $("main").innerHTML=(screen==="Home"?home:screen==="Tasks"?taskScreen:screen==="Journal"?journal:screen==="Vault"?vaultScreen:notesScreen)();
 $("scope").value=scope;
 $("sync").textContent=offline?"● Offline demo":"● Local demo";
 $("sync").classList.toggle("offline",offline);
 document.querySelectorAll("[data-screen]").forEach(b=>b.getAttribute("data-screen")===(screen==="Notes"?"Home":screen)?b.setAttribute("aria-current","page"):b.removeAttribute("aria-current"));
}
function toast(text){$("toast").textContent=text;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$("toast").textContent="",3500)}
function sheet(title,html){$("sheet-title").textContent=title;$("sheet-body").innerHTML=html;if(!$("sheet").open)$("sheet").showModal()}
function close(){if($("sheet").open)$("sheet").close()}
function show(newScreen){screen=newScreen;close();render();window.scrollTo(0,0);$("main").focus({preventScroll:true})}
const options=(values,current)=>values.map(v=>'<option '+(v===current?'selected':'')+'>'+esc(v)+'</option>').join("");
function capture(kind="Thought",context={}){
 if(!draft)draft={kind,text:"",vault:scope==="all"?"Personal":scope,media:[],date:TODAY,...context};
 if(locked.has(draft.vault)){sheet("Draft locked",'<p>Unlock the original destination vault to resume. The demo will not route this draft to another vault.</p><button class="secondary" data-action="settings">Open settings</button>');return}
 const kindNames=["Thought","Task","Note","Unclassified"];
 sheet("Capture",'<div class="stack"><div class="chips">'+kindNames.map(k=>chip(k,"classify:"+k,draft.kind===k)).join("")+'</div><label class="label">Content<textarea id="draft-text" placeholder="What’s on your mind?">'+esc(draft.text)+'</textarea></label><div class="chips">'+["Photo","Audio","Video","File"].map(m=>chip("+ "+m,"media:"+m)).join("")+'</div><small>'+esc(draft.media.join(" · ")||"No attachments")+' · Media controls are simulated</small><label class="label">Vault<select id="draft-vault">'+options(["Personal","Work"].filter(v=>!locked.has(v)),draft.vault)+'</select></label><label class="label">Destination<select id="draft-destination">'+options(["Automatic","Journal","Inbox","Quick Notes","Existing page"],draft.destination||"Automatic")+'</select></label>'+ (draft.destination==="Existing page"?'<label class="label">Page<select id="draft-page">'+options(pages.filter(p=>p.vault===draft.vault).map(p=>p.title),draft.page)+'</select></label>':"")+ (draft.kind==="Task"?'<label class="label">Due date<input type="date" id="draft-due" value="'+esc(draft.due||"")+'"></label>':"")+'<div class="notice">Demo only: drafts are in memory; no vault files or device media are written.</div><div class="sheet-actions"><button class="secondary" data-action="keep-draft">Keep draft</button><button class="primary" data-action="save-capture">Save locally (demo)</button></div></div>');
}
function rememberDraft(){if(!draft||!$("draft-text"))return;draft.text=$("draft-text").value;draft.vault=$("draft-vault").value;draft.destination=$("draft-destination").value;draft.page=$("draft-page")?.value||draft.page;draft.due=$("draft-due")?.value||draft.due}
function saveCapture(){
 rememberDraft(); if(!draft?.vault||locked.has(draft.vault)){toast("Choose an unlocked vault");return}
 if(!draft.text.trim()&&!draft.media.length){toast("Add content or simulated media");return}
 const body=draft.text+(draft.media.length?" · Demo media: "+draft.media.join(", "):"");const id=uid();
 let destination=draft.destination||"Automatic";
 if(destination==="Automatic")destination=draft.kind==="Task"?"Inbox":draft.kind==="Note"?"Quick Notes":draft.kind==="Unclassified"?"Draft":"Journal";
 if(destination==="Draft"){close();toast("Unclassified draft kept in this demo session");return}
 if(destination==="Inbox")tasks.push({id,title:body,vault:draft.vault,page:"Inbox",due:draft.due||"",priority:0,tags:"",done:false});
 else if(destination==="Quick Notes")notes.push({id,title:body.split("\n")[0].slice(0,40),body,vault:draft.vault,page:"Quick Notes"});
 else if(destination==="Existing page"){const p=pages.find(p=>p.title===draft.page&&p.vault===draft.vault);if(!p){toast("Select an available page");return}p.body+="\n"+body}
 else captures.push({id,date:draft.date,time:"15:30",vault:draft.vault,body});
 draft=null;close();render();toast("Saved in demo · "+destination);
}
function taskDetail(t){
 sheet("Task",'<div class="stack"><label class="label">Title<input id="task-title" value="'+esc(t.title)+'"></label><small>'+esc(t.vault)+' · '+esc(t.page)+'</small><label class="label">Due date<input id="task-due" type="date" value="'+esc(t.due)+'"></label><label class="label">Priority<select id="task-priority">'+options(["0","1","2","3"],String(t.priority))+'</select></label><label class="label">Tags<input id="task-tags" value="'+esc(t.tags)+'"></label><label class="label">Notes<textarea id="task-notes">'+esc(t.notes||"")+'</textarea></label><div class="sheet-actions"><button class="secondary" data-action="task-source:'+t.id+'">Source Markdown</button><button class="primary" data-action="task-save:'+t.id+'">Done</button></div><button class="warn" data-action="task-delete:'+t.id+'">Delete task (demo)</button></div>');
}
function pageDetail(p){
 sheet(p.title,'<small>'+esc(p.vault)+' · '+esc(p.page)+'</small><div class="panel"><p>'+esc(p.body)+'</p></div><div class="sheet-actions"><button class="secondary" data-action="page-raw:'+p.id+'">Edit Markdown</button><button class="secondary" data-action="pin:'+p.id+'">'+(p.pin?"Unpin":"Pin")+'</button></div>');
}
function noteDetail(n){
 sheet(n.title,'<small>'+esc(n.vault)+' · Quick Notes</small><div class="panel">'+esc(n.body)+'</div><div class="sheet-actions"><button class="primary" data-action="promote:'+n.id+'">Promote / move</button><button class="secondary" data-action="archive:'+n.id+'">Archive (demo)</button></div>');
}
function settings(){sheet("Settings",'<div class="stack"><div class="notice">Prototype controls affect this session only.</div>'+["Personal","Work"].map(v=>'<div class="vault-row"><span>'+esc(v)+'</span><button class="secondary" data-action="lock:'+v+'">'+(locked.has(v)?"Unlock":"Lock")+'</button></div>').join("")+'<button class="list-button" data-action="dashboard">Dashboard layout <span>›</span></button><label class="label">Startup screen<select id="startup">'+options(["Home","Tasks","Journal","Notes","Vault"],startup)+'</select></label><button class="secondary" data-action="test-offline">'+(offline?"Go online (demo)":"Simulate offline")+'</button></div>')}
function dashboard(){sheet("Dashboard layout",'<div class="stack">'+sections.map((s,i)=>'<div class="option-row"><input type="checkbox" id="sec-'+i+'" data-section="'+esc(s)+'" '+(!hidden.has(s)?"checked":"")+'><label for="sec-'+i+'">'+esc(s)+'</label><button aria-label="Move '+esc(s)+' up" data-action="up:'+i+'" '+(i===0?"disabled":"")+'>↑</button><button aria-label="Move '+esc(s)+' down" data-action="down:'+i+'" '+(i===sections.length-1?"disabled":"")+'>↓</button></div>').join("")+'<label class="label">Density<select id="density">'+options(["Cards","Compact"],density)+'</select></label><button class="primary" data-action="close">Done</button></div>')}
function manageCollections(){sheet("Smart collections",'<small>Saved filters, not separate task lists.</small>'+collections.map(c=>'<button class="list-button" data-action="view:'+esc(c.name)+'">'+esc(c.name)+' <small>@'+esc(c.tag)+'</small></button>').join("")+'<div class="stack"><label class="label">Name<input id="collection-name"></label><label class="label">Tag<input id="collection-tag" placeholder="errands"></label><button class="primary" data-action="collection-add">Add filter</button></div>')}
function search(){sheet("Search",'<label class="label">Search unlocked vaults<input type="search" id="query" placeholder="Tasks, notes, pages"></label><div id="results">'+blank("Enter a search term.")+'</div>');$("query").focus()}
function action(value){
 const cut=value.indexOf(":"), a=cut<0?value:value.slice(0,cut), arg=cut<0?"":value.slice(cut+1), id=Number(arg);
 const t=tasks.find(x=>x.id===id),p=pages.find(x=>x.id===id),n=notes.find(x=>x.id===id);
 if(a==="screen")show(arg);else if(a==="view"){view=arg;show("Tasks")}else if(a==="notes")show("Notes");else if(a==="journal"){journalView=arg;render()}else if(a==="folder"){folder=arg;render()}
 else if(a==="toggle"&&t&&available(t)){t.done=!t.done;render();toast(t.done?"Task completed":"Task reopened")}
 else if(a==="task"&&t&&available(t))taskDetail(t);else if(a==="task-save"&&t){const title=$("task-title").value.trim();if(!title){toast("Title is required");return}Object.assign(t,{title,due:$("task-due").value,priority:Number($("task-priority").value),tags:$("task-tags").value,notes:$("task-notes").value});close();render()}
 else if(a==="task-delete"&&t){tasks=tasks.filter(x=>x!==t);close();render();toast("Deleted in demo")}
 else if(a==="task-source"&&t)sheet("Source Markdown",'<pre class="mono">'+esc("- ["+(t.done?"x":" ")+"] "+t.title+" "+(t.due?"<"+t.due:"")+" <!-- sp:task:example UUID -->\n"+(t.notes||""))+'</pre><button class="secondary" data-action="task:'+t.id+'">Back to task</button>')
 else if(a==="page"&&p&&available(p))pageDetail(p);else if(a==="page-raw"&&p)sheet("Edit Markdown",'<div class="stack"><label class="label">Source<textarea id="page-edit">'+esc(p.body)+'</textarea></label><button class="primary" data-action="page-save:'+p.id+'">Save (demo)</button></div>');else if(a==="page-save"&&p){p.body=$("page-edit").value;close();render()}
 else if(a==="pin"&&p){p.pin=!p.pin;pageDetail(p);render()}else if(a==="note"&&n&&available(n))noteDetail(n);
 else if(a==="promote"&&n)sheet("Promote note",'<p>Move this note into your vault without creating a second copy.</p><div class="stack"><label class="label">Page title<input id="promote-title" value="'+esc(n.title)+'"></label><label class="label">Folder<input id="promote-folder" value="Notes"></label><button class="primary" data-action="promote-save:'+n.id+'">Move to page (demo)</button></div>')
 else if(a==="promote-save"&&n){const title=$("promote-title").value.trim();if(!title)return;pages.push({...n,id:uid(),title,page:$("promote-folder").value,pin:false});notes=notes.filter(x=>x!==n);close();render();toast("Promoted in demo")}
 else if(a==="archive"&&n){pages.push({...n,id:uid(),page:"Archive",pin:false});notes=notes.filter(x=>x!==n);close();render();toast("Archived in demo")}
 else if(a==="new-task"||a==="new-note"||a==="journal-capture"){if(draft){toast("Resuming existing draft");capture()}else capture(a==="new-task"?"Task":a==="new-note"?"Note":"Thought",a==="journal-capture"?{vault:journalVault,date,destination:"Journal"}:{})}
 else if(a==="classify"){rememberDraft();draft.kind=arg;draft.destination="Automatic";capture()}
 else if(a==="media"){rememberDraft();draft.media.push(arg);capture()}
 else if(a==="keep-draft"){rememberDraft();close();toast("Draft kept in this demo session")}
 else if(a==="save-capture")saveCapture();
 else if(a==="dashboard")dashboard();else if(a==="up"||a==="down"){const i=Number(arg),j=i+(a==="up"?-1:1);[sections[i],sections[j]]=[sections[j],sections[i]];dashboard();render()}
 else if(a==="close")close();else if(a==="settings")settings();else if(a==="lock"){locked.has(arg)?locked.delete(arg):locked.add(arg);settings();render()}
 else if(a==="test-offline"){offline=!offline;settings();render()}else if(a==="collections")manageCollections();
 else if(a==="collection-add"){const name=$("collection-name").value.trim(),tag=$("collection-tag").value.trim().replace(/^@/,"");if(!name||!tag||collections.some(c=>c.name===name)||["Inbox","Today","Upcoming","All","Completed","Overdue"].includes(name)){toast("Use a unique name and tag");return}collections.push({name,tag});close();render()}
 else if(a==="journal-edit")sheet("Journal Markdown",'<p>This wireframe shows the entry point. Full Markdown editing, date validation and arbitrary prose preservation require the real editor contract.</p>');
}
document.addEventListener("click",e=>{const b=e.target.closest("button");if(!b)return;if(b.dataset.action)action(b.dataset.action);if(b.dataset.screen)show(b.dataset.screen)});
$("capture").onclick=()=>capture();$("settings").onclick=settings;$("search").onclick=search;$("sync").onclick=()=>sheet("Sync status",'<p>'+(offline?"Offline simulation":"Connected simulation")+'</p><p class="notice">No Homebase connection. Changes only affect synthetic session data.</p><h3>Example states</h3><p>Saved locally · Pending upload · Conflict · Synced</p><button class="secondary" data-action="test-offline">Toggle offline (demo)</button>');
$("close").onclick=()=>{rememberDraft();close()};$("sheet").addEventListener("cancel",()=>rememberDraft());
document.addEventListener("change",e=>{const x=e.target;if(x.id==="scope"){scope=x.value;render()}else if(x.id==="date"){date=x.value;render()}else if(x.id==="journal-vault"){journalVault=x.value;render()}else if(x.id==="browse-vault"){vault=x.value;folder="";render()}else if(x.dataset.section){x.checked?hidden.delete(x.dataset.section):hidden.add(x.dataset.section);render()}else if(x.id==="density"){density=x.value;document.body.classList.toggle("compact",density==="Compact")}else if(x.id==="startup"){startup=x.value;toast("Startup preference selected (demo)")}else if(x.id==="draft-destination"||x.id==="draft-vault"){rememberDraft();capture()}});
document.addEventListener("input",e=>{if(e.target.id==="query"){const q=e.target.value.trim().toLowerCase();$("results").innerHTML=q?taskRows(visibleTasks().filter(t=>t.title.toLowerCase().includes(q)))+cards(notes.filter(n=>visible(n)&&(n.title+" "+n.body).toLowerCase().includes(q)),"note")+cards(pages.filter(n=>visible(n)&&(n.title+" "+n.body).toLowerCase().includes(q)),"page"):blank("Enter a search term.")}});
render();
