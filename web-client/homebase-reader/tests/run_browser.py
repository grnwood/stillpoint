"""Real production Homebase routes and Python crypto, disposable loopback only.

The fixture writer exists only in this test. The compiled reader runs on its own
origin and all browser requests are recorded to enforce the read-only allowlist.
"""
from pathlib import Path
import asyncio
import functools
import hashlib
import http.server
import json
import os
import re
import socket
import tempfile
import threading
import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright
import uvicorn

from sp.server.homebase_api import register_homebase_routes
from sp.sync.crypto import derive_key_from_passphrase, encrypt_bytes, object_id_from_ciphertext

ROOT=Path(__file__).resolve().parents[1]
PASS="synthetic vault key — café"
PASSWORD="synthetic-reader-password"
MARKDOWN="# Fixture\n\n- [ ] Repair tile !! @home <2026-12-19\n\t- [ ] Buy tile\n\nA unique search phrase: café.\n\n[:Journal:2026:12:14|Journal link]\n\n![External image](https://example.invalid/private.png)\n"
FILES={"Home/Home.md":MARKDOWN.encode(),"Journal/2026/12/14/14.md":b"# Journal\nA thought.\n","Home/photo.bin":bytes(range(256)),"unknown.dat":b"opaque"}
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self,*_):pass

def seed(app, files=FILES, passphrase=PASS, name="Fixture"):
    with TestClient(app) as client:
        created=client.post("/v1/homebase/bootstrap/create",json={"username":"owner","password":"synthetic-owner","vault_name":name})
        assert created.status_code==200,created.text
        vault=created.json()["vault_id"]
        auth={"Authorization":"Bearer "+created.json()["access_token"]}
        base="/v1/homebase/"+vault
        assert client.post(base+"/users",headers=auth,json={"username":"reader","password":PASSWORD,"role":"member","perm":"read_only"}).status_code==200
        key=derive_key_from_passphrase(passphrase,vault)
        entries={}
        for path,plain in files.items():
            envelope=encrypt_bytes(key,plain)
            oid=object_id_from_ciphertext(envelope)
            assert client.put(base+"/objects/"+oid,headers=auth,content=envelope).status_code==200
            entries[path]={"size":len(plain),"mtime":1765700000,"kind":"file","object_id":oid}
        data=json.dumps({"schema_version":1,"vault_id":vault,"entries":entries,"created_at":"2026-12-14","device_id":"desktop-fixture"},sort_keys=True).encode()
        checkpoint=hashlib.sha256(data).hexdigest()
        assert client.put(base+"/manifests/"+checkpoint,headers=auth,content=data).status_code==200
        assert client.put(base+"/latest",headers=auth,json={"checkpoint_id":checkpoint}).status_code==200
        readonly=client.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault,"username":"reader","password":PASSWORD}).json()
        assert client.put(base+"/latest",headers={"Authorization":"Bearer "+readonly["access_token"]},json={"checkpoint_id":checkpoint}).status_code==403
        return vault,checkpoint,entries
def main():
    if not (ROOT/"dist-homebase-reader/index.html").is_file():raise SystemExit("Run npm run build first")
    ui=http.server.ThreadingHTTPServer(("127.0.0.1",0),functools.partial(Quiet,directory=str(ROOT/"dist-homebase-reader")))
    ui_thread=threading.Thread(target=ui.serve_forever,daemon=True);ui_thread.start()
    ui_origin=f"http://127.0.0.1:{ui.server_port}"
    with tempfile.TemporaryDirectory() as tmp:
        app=FastAPI()
        hold_manifest=threading.Event();entered=threading.Event();release=threading.Event()
        @app.middleware("http")
        async def pause_manifest(request,call_next):
            if hold_manifest.is_set() and request.method=="GET" and "/manifests/" in request.url.path:
                entered.set()
                if not await asyncio.to_thread(release.wait,15):raise RuntimeError("fixture hold timed out")
            return await call_next(request)
        app.add_middleware(CORSMiddleware,allow_origins=[ui_origin],allow_methods=["GET","POST","OPTIONS"],allow_headers=["Authorization","Content-Type"])
        register_homebase_routes(app,ensure_vaults_root=lambda:Path(tmp),admin_dependency=lambda:{"username":"admin"})
        vault,checkpoint,entries=seed(app)
        vault2,checkpoint2,_=seed(app,{"Home/Home.md":b"# Work\n- [ ] Send report @work\nA distinct work phrase.","Journal/2026/12/14/14.md":b"# Journal\n## QuickCaptures\n- *09:15*\n  work capture\n"},PASS+"2","Work")
        sock=socket.socket();sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
        api=f"http://127.0.0.1:{port}"
        server=uvicorn.Server(uvicorn.Config(app,log_level="error",access_log=False))
        thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True);thread.start()
        try:
            deadline=time.monotonic()+10
            while not server.started:
                if time.monotonic()>deadline:raise RuntimeError("Fixture server did not start")
                time.sleep(.05)
            requests=[]; external=[]
            with sync_playwright() as p:
                profile=str(Path(tmp)/"browser-profile")
                def launch():
                    return p.chromium.launch_persistent_context(profile,headless=True,executable_path=os.environ.get("CHROMIUM_EXECUTABLE"),viewport={"width":390,"height":844},accept_downloads=True)
                context=launch()
                page=context.new_page();page.on("request",lambda r:requests.append((r.method,r.url,r.post_data or "")) if r.url.startswith(api+"/") else None)
                errors=[];page.on("pageerror",lambda e:errors.append(str(e)))
                page.on("request",lambda r:external.append(r.url) if r.url.startswith("https://example.invalid/") else None)
                page.goto(ui_origin)
                def connect(passphrase,keep=False,vault_id=vault,label="Personal"):
                    for label,value in [("Display name (session only)",label),("Server URL",api),("Vault ID",vault_id),("Homebase username","reader"),("Homebase account password",PASSWORD),("Vault encryption passphrase",passphrase)]:
                        page.get_by_label(label,exact=True).fill(value)
                    page.get_by_label("Keep verified pages for offline use").set_checked(keep)
                    page.get_by_role("button",name="Connect read-only").click()
                def ready(status):
                    page.get_by_role("heading",name="Home",exact=True).wait_for(timeout=20000)
                    page.get_by_role("button",name="Connect read-only").wait_for(state="hidden",timeout=20000)
                    details=page.locator("details.sync-details")
                    details.evaluate("(el)=>el.open=true")
                    page.get_by_text(status,exact=True).wait_for(timeout=20000)
                def nav(name):
                    page.get_by_role("navigation",name="Primary").get_by_role("button",name=name,exact=True).click()
                def search_page():
                    nav("Vault")
                    page.get_by_role("button",name="Pages",exact=True).click()
                    page.get_by_label("Search hydrated pages").fill("unique search phrase")
                    page.get_by_role("button",name="Home/Home.md",exact=True).click()
                    page.get_by_role("button",name="Source",exact=True).click()
                def tasks():
                    nav("Tasks")
                    page.get_by_role("button",name="All",exact=True).click()
                    page.get_by_role("button",name=re.compile("Repair tile")).wait_for()
                def files():
                    nav("Vault")
                    page.get_by_role("button",name="All files",exact=True).click()
                connect("wrong key")
                try:page.get_by_text("Object authentication/decryption failed",exact=True).wait_for(timeout=12000)
                except Exception:
                    print("Fixture status",page.locator("p.status,p.error").inner_text(),"requests",[(m,u) for m,u,_ in requests],"errors",errors)
                    raise
                assert page.get_by_role("heading",name="Vault",exact=True).count()==0
                print("PASS incorrect encryption key fails closed before showing vault")
                page.get_by_text("Offline app shell ready.",exact=True).wait_for(timeout=15000)
                connect(PASS,keep=True)
                ready("Read-only snapshot loaded. Encrypted offline copy saved.")
                search_page()
                assert page.locator("pre").inner_text()==MARKDOWN.rstrip("\n") or page.locator("pre").inner_text()==MARKDOWN
                page.get_by_role("button",name="Read",exact=True).click()
                page.get_by_text("External image",exact=True).wait_for()
                assert page.locator("img").count()==0 and not external
                page.get_by_role("button",name="Journal link",exact=True).click()
                page.get_by_text("A thought.",exact=True).wait_for()
                print("PASS actual cross-origin auth, Python ciphertext/manifest and worker decryption, Markdown search and safe links")
                tasks()
                files()
                photo_id=entries["Home/photo.bin"]["object_id"]
                assert not any("/objects/"+photo_id in url for _,url,_ in requests)
                page.get_by_text("Home/photo.bin",exact=False).locator("..").get_by_role("button",name="Fetch").click()
                with page.expect_download() as info:page.get_by_role("link",name="Download verified file").click()
                assert Path(info.value.path()).read_bytes()==FILES["Home/photo.bin"]
                print("PASS read-only task projection and on-demand binary fetch")
                page.get_by_role("button",name="Settings").click()
                page.get_by_role("button",name="Add vault").click()
                connect(PASS+"2",vault_id=vault2,label="Work")
                ready("Read-only snapshot loaded.")
                tasks()
                page.get_by_role("button",name=re.compile("Send report")).wait_for()
                page.get_by_label("Vault filter").select_option(label="Work")
                assert page.get_by_role("button",name=re.compile("Repair tile")).count()==0
                page.get_by_role("button",name=re.compile("Send report")).click()
                page.get_by_role("button",name="Pin",exact=True).click()
                nav("Home")
                page.get_by_role("heading",name="Pinned pages").locator("..").locator("..").get_by_role("button",name=re.compile("A distinct work phrase")).wait_for()
                page.get_by_role("button",name="Settings").click()
                page.get_by_label("Quick notes",exact=True).uncheck()
                nav("Home")
                assert page.get_by_role("heading",name="Quick notes",exact=True).count()==0
                nav("Tasks");page.get_by_role("button",name="All",exact=True).click()
                page.get_by_text("Smart collections (session only)",exact=True).click()
                page.get_by_label("Name",exact=True).fill("Work filter")
                page.get_by_label("Tag",exact=True).fill("work")
                page.get_by_role("button",name="Save collection").click()
                page.get_by_role("heading",name="Work filter",exact=True).wait_for()
                page.get_by_role("button",name=re.compile("Send report")).click()
                assert page.get_by_text("A distinct work phrase.").count()==1
                nav("Journal")
                page.get_by_label("Date",exact=True).fill("2026-12-14")
                page.get_by_text("work capture",exact=True).wait_for()
                page.get_by_role("button",name="Settings").click()
                page.locator("section.panel").get_by_role("button",name="Lock Work",exact=True).click()
                nav("Home")
                assert page.get_by_text("A distinct work phrase.",exact=False).count()==0
                tasks()
                assert page.get_by_role("button",name=re.compile("Send report")).count()==0
                print("PASS two vaults with identical paths, task filter, journal capture and lock isolation")
                page.get_by_role("button",name="Lock all").click()
                assert page.get_by_text("A unique search phrase",exact=False).count()==0
                assert page.get_by_role("heading",name="Connect to Homebase").count()==1
                assert page.evaluate("localStorage.length === 0 && sessionStorage.length === 0")
                # Check the actual IndexedDB schema, value types and absence of sensitive strings.
                def records(page):
                    return page.evaluate("""() => new Promise((resolve,reject)=>{
                        const r=indexedDB.open('stillpoint-homebase-reader-v1',1);
                        r.onerror=()=>reject(r.error);
                        r.onsuccess=()=>{const d=r.result,q=d.transaction('snapshots').objectStore('snapshots').getAll();q.onsuccess=()=>{resolve(q.result.map(v=>({keys:Object.keys(v).sort(),id:v.id,revision:v.revision,strings:JSON.stringify(v),objects:v.objects?.length??0,nonce:v.nonce?.length??0})));d.close()};q.onerror=()=>reject(q.error)}
                    })""")
                saved=records(page)
                assert len(saved)==1 and saved[0]["keys"]==["id","nonce","objects","revision","sealed"]
                assert saved[0]["objects"]==2 and saved[0]["nonce"]==12
                for secret in [PASS,PASSWORD,"Home/Home.md","Repair tile","unique search phrase",vault,api]:
                    assert secret not in saved[0]["strings"],secret
                shell=page.evaluate("""async()=>{const result=[];for(const k of await caches.keys()){for(const req of await (await caches.open(k)).keys())result.push(req.url)}return result}""")
                assert any(url.endswith("/index.html") for url in shell) and any("crypto.worker-" in url for url in shell)
                assert all(url.startswith(ui_origin+"/") and (url.endswith("/index.html") or "/assets/" in url) for url in shell)
                print("PASS encrypted IndexedDB record, no plaintext credential/path/text fields, static-only shell cache")
                assert not errors,errors
                context.close()
                # New Chromium process, same profile, no network.
                context=launch()
                context.set_offline(True)
                page=context.new_page();page.on("request",lambda r:requests.append((r.method,r.url,r.post_data or "")) if r.url.startswith(api+"/") else None)
                before=len(requests)
                page.goto(ui_origin,wait_until="domcontentloaded")
                page.get_by_role("button",name="Offline",exact=True).click()
                def offline_attempt(passphrase,user="reader"):
                    for label,value in [("Server URL",api),("Vault ID",vault),("Homebase username",user),("Vault encryption passphrase",passphrase)]:
                        page.get_by_label(label,exact=True).fill(value)
                    page.get_by_role("button",name="Unlock offline",exact=True).click()
                offline_attempt("wrong key")
                page.get_by_text("Cached snapshot authentication failed",exact=True).wait_for(timeout=20000)
                assert page.get_by_role("heading",name="Vault",exact=True).count()==0
                offline_attempt(PASS,"different-account")
                page.get_by_text("No offline copy for this server, account and vault",exact=True).wait_for(timeout=20000)
                offline_attempt(PASS)
                ready("Offline snapshot loaded. It may be older than Homebase.")
                search_page()
                assert "A unique search phrase: café." in page.locator("pre").inner_text()
                tasks()
                files()
                page.get_by_text("Home/photo.bin",exact=False).locator("..").get_by_role("button",name="Fetch").click()
                page.get_by_text("This attachment is not available in the offline copy. Reconnect to fetch it.",exact=True).wait_for()
                assert len(requests)==before
                print("PASS cold offline restart, wrong passphrase/account rejection, search/tasks and uncached media status")
                page.get_by_role("button",name="Lock all").click()
                # Corrupt original SPHB1 object, reject before displaying manifest.
                def flip_cached_object():
                    page.evaluate("""() => new Promise((resolve,reject)=>{
                        const r=indexedDB.open('stillpoint-homebase-reader-v1',1);r.onerror=()=>reject(r.error);
                        r.onsuccess=()=>{const d=r.result,t=d.transaction('snapshots','readwrite'),s=t.objectStore('snapshots'),q=s.getAll();q.onsuccess=()=>{const v=q.result[0];v.objects[0].bytes[0]^=1;s.put(v)};t.oncomplete=()=>{d.close();resolve()};t.onabort=()=>reject(t.error)}
                    })""")
                flip_cached_object()
                offline_attempt(PASS)
                page.get_by_text("Cached object failed integrity check",exact=True).wait_for(timeout=20000)
                assert page.get_by_role("heading",name="Vault",exact=True).count()==0
                flip_cached_object()
                print("PASS corrupted cached SPHB1 object rejected")
                # Tamper with the authenticated cache envelope and verify fail closed.
                page.evaluate("""() => new Promise((resolve,reject)=>{
                    const r=indexedDB.open('stillpoint-homebase-reader-v1',1);r.onerror=()=>reject(r.error);
                    r.onsuccess=()=>{const d=r.result,t=d.transaction('snapshots','readwrite'),s=t.objectStore('snapshots'),q=s.getAll();q.onsuccess=()=>{const v=q.result[0];v.sealed[0]^=1;s.put(v)};t.oncomplete=()=>{d.close();resolve()};t.onabort=()=>reject(t.error)}
                })""")
                offline_attempt(PASS)
                page.get_by_text("Cached snapshot authentication failed",exact=True).wait_for(timeout=20000)
                page.get_by_label("Vault encryption passphrase").fill("")
                page.once("dialog",lambda dialog:dialog.accept())
                page.get_by_role("button",name="Forget offline copy").click()
                page.get_by_text("Offline copy removed from this browser.",exact=True).wait_for()
                remaining=records(page)
                assert len(remaining)==1 and remaining[0]["keys"]==["forgotten","id","revision"]
                offline_attempt(PASS)
                page.get_by_text("No offline copy for this server, account and vault",exact=True).wait_for(timeout=20000)
                assert len(requests)==before
                print("PASS tampered snapshot rejected; explicit forget removes ciphertext")
                # Deterministic race: online tab reads prior revision, server pauses
                # before manifest response, second tab forgets, first cannot resurrect.
                context.set_offline(False)
                page.get_by_role("button",name="Online",exact=True).click()
                hold_manifest.set()
                connect(PASS,keep=True)
                assert entered.wait(12),"first tab did not reach manifest barrier"
                second=context.new_page();second.goto(ui_origin)
                second.get_by_role("button",name="Offline",exact=True).click()
                for label,value in [("Server URL",api),("Vault ID",vault),("Homebase username","reader")]:
                    second.get_by_label(label,exact=True).fill(value)
                second.once("dialog",lambda dialog:dialog.accept())
                second.get_by_role("button",name="Forget offline copy").click()
                second.get_by_text("Offline copy removed from this browser.",exact=True).wait_for()
                forgotten_revision=records(second)[0]["revision"]
                release.set()
                ready("Read-only snapshot loaded. Offline copy changed in another tab; this snapshot was not saved.")
                assert records(second)[0]["revision"]==forgotten_revision
                assert records(second)[0]["keys"]==["forgotten","id","revision"]
                print("PASS real two-tab compare-and-save rejects stale hydration after forget")
                context.close()
            assert requests
            assert all(method=="GET" or method=="POST" and url.endswith(("/bootstrap/connect","/bootstrap/refresh")) for method,url,_ in requests)
            assert all(PASS not in data and "wrong key" not in data for _,_,data in requests)
            with TestClient(app) as c:
                auth=c.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault,"username":"reader","password":PASSWORD}).json()
                assert c.get(f"/v1/homebase/{vault}/latest",headers={"Authorization":"Bearer "+auth["access_token"]}).json()["checkpoint_id"]==checkpoint
                auth2=c.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault2,"username":"reader","password":PASSWORD}).json()
                assert c.get(f"/v1/homebase/{vault2}/latest",headers={"Authorization":"Bearer "+auth2["access_token"]}).json()["checkpoint_id"]==checkpoint2
            print("PASS lock clears UI, network allowlist and unchanged remote checkpoint")
        finally:
            release.set();server.should_exit=True;thread.join(timeout=10)
            ui.shutdown();ui.server_close();ui_thread.join()
if __name__=="__main__":main()
