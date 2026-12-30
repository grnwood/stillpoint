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
import uuid
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright
import uvicorn

from sp.server import homebase_api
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
            assert client.put(base+"/objects/"+oid,headers={**auth,"Content-Type":"application/octet-stream"},content=envelope).status_code==200
            entries[path]={"size":len(plain),"mtime":1765700000,"kind":"file","object_id":oid}
        data=json.dumps({"schema_version":1,"vault_id":vault,"entries":entries,"created_at":"2026-12-14","device_id":"desktop-fixture"},sort_keys=True).encode()
        checkpoint=hashlib.sha256(data).hexdigest()
        assert client.put(base+"/manifests/"+checkpoint,headers={**auth,"Content-Type":"application/octet-stream"},content=data).status_code==200
        assert client.put(base+"/latest",headers=auth,json={"checkpoint_id":checkpoint}).status_code==200
        readonly=client.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault,"username":"reader","password":PASSWORD}).json()
        assert client.put(base+"/latest",headers={"Authorization":"Bearer "+readonly["access_token"]},json={"checkpoint_id":checkpoint}).status_code==403
        return vault,checkpoint,entries
def previous_cache(app,vault,checkpoint,entries,api):
    """Independently generate the preceding release's exact v1 cache."""
    domain="stillpoint/mobile-reader/cache-manifest/v1"
    scope=hashlib.sha256(json.dumps(["sp-reader-scope-v1",api,vault,"reader"],separators=(",",":")).encode()).hexdigest()
    revision=str(uuid.uuid4())
    derived=HKDF(algorithm=hashes.SHA256(),length=32,salt=domain.encode(),info=scope.encode()).derive(derive_key_from_passphrase(PASS,vault))
    with TestClient(app) as c:
        auth={"Authorization":"Bearer "+c.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault,"username":"reader","password":PASSWORD}).json()["access_token"]}
        base=f"/v1/homebase/{vault}"
        manifest=c.get(base+"/manifests/"+checkpoint,headers=auth).content
        objects=[{"id":e["object_id"],"bytes":list(c.get(base+"/objects/"+e["object_id"],headers=auth).content)} for p,e in entries.items() if p.endswith(".md")]
    nonce=os.urandom(12)
    aad=json.dumps([domain,scope,revision],separators=(",",":")).encode()
    sealed=AESGCM(derived).encrypt(nonce,checkpoint.encode()+manifest,aad)
    return {"id":scope,"revision":revision,"nonce":list(nonce),"sealed":list(sealed),"objects":objects}

def change_journal(app,vault,entries):
    """Owner publishes one new immutable object and manifest in the disposable test."""
    with TestClient(app) as c:
        a=c.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault,"username":"owner","password":"synthetic-owner"}).json()
        auth={"Authorization":"Bearer "+a["access_token"]}
        base=f"/v1/homebase/{vault}"
        plain=b"# Journal\nA thought.\nA new desktop edit.\n"
        ciphertext=encrypt_bytes(derive_key_from_passphrase(PASS,vault),plain)
        oid=object_id_from_ciphertext(ciphertext)
        path="Journal/2026/12/14/14.md"
        updated={**entries,path:{**entries[path],"size":len(plain),"object_id":oid}}
        assert c.put(base+"/objects/"+oid,headers={**auth,"Content-Type":"application/octet-stream"},content=ciphertext).status_code==200
        data=json.dumps({"schema_version":1,"vault_id":vault,"entries":updated,"created_at":"2026-12-14","device_id":"desktop-fixture"},sort_keys=True).encode()
        checkpoint=hashlib.sha256(data).hexdigest()
        assert c.put(base+"/manifests/"+checkpoint,headers={**auth,"Content-Type":"application/octet-stream"},content=data).status_code==200
        assert c.put(base+"/latest",headers=auth,json={"checkpoint_id":checkpoint}).status_code==200
        return checkpoint,updated

def main():
    if not (ROOT/"dist-homebase-reader/index.html").is_file():raise SystemExit("Run npm run build first")
    ui=http.server.ThreadingHTTPServer(("127.0.0.1",0),functools.partial(Quiet,directory=str(ROOT/"dist-homebase-reader")))
    ui_thread=threading.Thread(target=ui.serve_forever,daemon=True);ui_thread.start()
    ui_origin=f"http://localhost:{ui.server_port}"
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
        vault2,checkpoint2,_=seed(app,{"Home/Home.md":b"# Work\n- [ ] Send report @work\nA distinct work phrase.","Journal/2026/12/14/14.md":b"# Journal\n## QuickCaptures\n- *09:15*\n  work capture\n","Home/expiry.bin":b"expiry","Home/revocation.bin":b"revocation"},PASS+"2","Work")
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
                legacy=previous_cache(app,vault,checkpoint,entries,api)
                page.evaluate("""v=>new Promise((resolve,reject)=>{
                 const r=indexedDB.open('stillpoint-homebase-reader-v1',1);r.onerror=()=>reject(r.error);
                 r.onupgradeneeded=()=>r.result.createObjectStore('snapshots',{keyPath:'id'});
                 r.onsuccess=()=>{const d=r.result,t=d.transaction('snapshots','readwrite');v.nonce=new Uint8Array(v.nonce);v.sealed=new Uint8Array(v.sealed);v.objects=v.objects.map(o=>({...o,bytes:new Uint8Array(o.bytes)}));t.objectStore('snapshots').put(v);t.oncomplete=()=>{d.close();resolve()};t.onabort=()=>reject(t.error)}
                })""",legacy)
                page.get_by_role("button",name="Offline",exact=True).click()
                page.get_by_label("Vault encryption passphrase").fill(PASS)
                page.get_by_role("button",name="Unlock offline").click()
                ready("Offline snapshot loaded. It may be older than Homebase.")
                page.get_by_role("button",name="Lock all").click()
                page.get_by_role("button",name="Online",exact=True).click()
                before_reconnect=len(requests)
                connect(PASS,keep=True)
                ready("Read-only snapshot loaded. Encrypted offline copy saved.")
                assert not any("/objects/" in url or "/manifests/" in url for _,url,_ in requests[before_reconnect:])
                print("PASS v1 offline unlock and atomic v2 migration with zero unchanged object/manifest downloads")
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
                page.get_by_label("Compact cards",exact=True).check()
                page.get_by_role("button",name="Save preferences",exact=True).click()
                page.get_by_text("Encrypted device preferences saved for this vault.",exact=True).wait_for()
                page.get_by_label("Compact cards",exact=True).uncheck()
                page.get_by_role("button",name="Load preferences",exact=True).click()
                page.get_by_text("Encrypted device preferences loaded.",exact=True).wait_for()
                assert page.get_by_label("Compact cards",exact=True).is_checked()
                page.get_by_role("button",name="Search",exact=True).click()
                page.get_by_label("Search unlocked vaults").fill("unique search phrase")
                page.get_by_role("button",name=re.compile("unique search phrase")).wait_for()
                print("PASS encrypted preference round trip and worker-backed global search")
                page.get_by_role("button",name="Settings").click()
                cdp=context.new_cdp_session(page);cdp.send("WebAuthn.enable")
                options={"protocol":"ctap2","ctap2Version":"ctap2_1","transport":"internal","hasResidentKey":True,"hasUserVerification":True,"isUserVerified":True,"automaticPresenceSimulation":True}
                unsupported=cdp.send("WebAuthn.addVirtualAuthenticator",{"options":{**options,"hasPrf":False}})["authenticatorId"]
                page.get_by_role("button",name="Remember protected unlock").click()
                page.get_by_text("This authenticator/browser does not provide PRF unlock. Use the vault passphrase.",exact=True).wait_for(timeout=20000)
                cdp.send("WebAuthn.removeVirtualAuthenticator",{"authenticatorId":unsupported})
                def private_rows(store):
                    return page.evaluate("""name=>new Promise((resolve,reject)=>{const r=indexedDB.open('stillpoint-homebase-reader-v1',3);r.onerror=()=>reject(r.error);r.onsuccess=()=>{const d=r.result,q=d.transaction(name).objectStore(name).getAll();q.onsuccess=()=>{resolve(q.result.map(v=>({keys:Object.keys(v).sort(),text:JSON.stringify(v)})));d.close()};q.onerror=()=>reject(q.error)}})""",store)
                assert private_rows("remembered")==[]
                authenticator=cdp.send("WebAuthn.addVirtualAuthenticator",{"options":{**options,"hasPrf":True}})["authenticatorId"]
                page.get_by_role("button",name="Remember protected unlock").click()
                page.get_by_text("Protected offline unlock saved. Keep your vault passphrase as recovery.",exact=True).wait_for(timeout=20000)
                records_private=private_rows("remembered")+private_rows("preferences")
                assert len(records_private)==2
                for r in records_private:
                    for secret in [PASS,PASSWORD,api,vault,"Personal","Home/Home.md","Compact cards"]:assert secret not in r["text"]
                page.get_by_role("button",name="Lock all").click()
                page.get_by_role("button",name="Find saved connections").click()
                page.get_by_text("Saved vault 1",exact=True).wait_for()
                before_protected=len(requests)
                page.get_by_role("button",name="Verify and open offline").click()
                ready("Offline snapshot loaded. It may be older than Homebase.")
                assert len(requests)==before_protected
                search_page()
                assert "A unique search phrase" in page.locator("pre").inner_text()
                page.evaluate("()=>window.dispatchEvent(new PageTransitionEvent('pagehide'))")
                page.get_by_role("heading",name="Connect to Homebase").wait_for()
                assert page.locator("pre").count()==0
                cdp.send("WebAuthn.removeVirtualAuthenticator",{"authenticatorId":authenticator})
                print("PASS real virtual PRF enrollment/unlock, unsupported fallback, encrypted identity, page-exit lock")
                connect(PASS,keep=True)
                ready("Read-only snapshot loaded. Encrypted offline copy saved.")
                files()
                page.get_by_text("Home/photo.bin",exact=False).locator("..").get_by_role("button",name="Save offline").click()
                page.get_by_text("Encrypted attachment saved for offline use.",exact=True).wait_for()
                page.get_by_text("Home/photo.bin",exact=False).locator("..").get_by_role("button",name="Remove offline").click()
                page.get_by_text("Attachment removed from the offline copy.",exact=True).wait_for()
                page.get_by_text("Home/photo.bin",exact=False).locator("..").get_by_role("button",name="Save offline").click()
                page.get_by_text("Encrypted attachment saved for offline use.",exact=True).wait_for()
                # Inject a synchronous quota-like failure after object puts are enqueued.
                # This is a transaction rollback test, not a physical device quota test.
                page.evaluate("""()=>{window.realPut=IDBObjectStore.prototype.put;IDBObjectStore.prototype.put=function(...args){if(this.name==='snapshots')throw new DOMException('Synthetic quota failure','QuotaExceededError');return window.realPut.apply(this,args)}}""")
                page.get_by_text("unknown.dat",exact=False).locator("..").get_by_role("button",name="Save offline").click()
                page.get_by_text("Synthetic quota failure",exact=True).wait_for()
                page.evaluate("()=>{IDBObjectStore.prototype.put=window.realPut;delete window.realPut}")
                print("PASS attachment remove/re-add and injected atomic storage failure roll back")
                page.get_by_role("button",name="Lock all").click()
                checkpoint,updated=change_journal(app,vault,entries)
                start_index=len(requests)
                connect(PASS,keep=True)
                ready("Read-only snapshot loaded. Encrypted offline copy saved.")
                object_requests=[u for m,u,_ in requests[start_index:] if m=="GET" and "/objects/" in u]
                assert object_requests==[api+f"/v1/homebase/{vault}/objects/"+updated["Journal/2026/12/14/14.md"]["object_id"]],object_requests
                search_page()
                page.get_by_role("button",name="Read",exact=True).click()
                page.get_by_role("button",name="Journal link",exact=True).click()
                page.get_by_text("A new desktop edit.",exact=False).wait_for()
                print("PASS changed checkpoint downloads only new ciphertext, retains unchanged page and selected media")
                page.get_by_role("button",name="Settings").click()
                page.get_by_role("button",name="Add vault").click()
                homebase_api._ACCESS_TTL_SECONDS=3
                connect(PASS+"2",vault_id=vault2,label="Work")
                ready("Read-only snapshot loaded.")
                homebase_api._ACCESS_TTL_SECONDS=3600
                time.sleep(3.2)
                start_index=len(requests)
                files()
                page.get_by_text("Home/expiry.bin",exact=False).locator("..").get_by_role("button",name="Fetch").click()
                with page.expect_download() as expired:page.get_by_role("link",name="Download verified file").click()
                assert Path(expired.value.path()).read_bytes()==b"expiry"
                assert sum(m=="POST" and u.endswith("/bootstrap/refresh") for m,u,_ in requests[start_index:])==1
                print("PASS actual expired access token triggers one refresh and retries object read")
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
                with TestClient(app) as c:
                    owner=c.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault2,"username":"owner","password":"synthetic-owner"}).json()
                    assert c.delete(f"/v1/homebase/{vault2}/users/reader",headers={"Authorization":"Bearer "+owner["access_token"]}).status_code==200
                files()
                page.get_by_text("Home/revocation.bin",exact=False).locator("..").get_by_role("button",name="Fetch").click()
                page.get_by_text("Homebase access denied. Unlock again with valid account credentials.",exact=True).wait_for()
                assert page.get_by_label("Vault filter").locator("option").all_text_contents()==["All unlocked vaults","Personal"]
                print("PASS actual account revocation locks only affected online session on next denied read")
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
                        const r=indexedDB.open('stillpoint-homebase-reader-v1',3);
                        r.onerror=()=>reject(r.error);
                        r.onsuccess=()=>{const d=r.result,q=d.transaction('snapshots').objectStore('snapshots').getAll();q.onsuccess=()=>{resolve(q.result.map(v=>({keys:Object.keys(v).sort(),id:v.id,revision:v.revision,strings:JSON.stringify(v),objects:v.objectIds?.length??0,nonce:v.nonce?.length??0})));d.close()};q.onerror=()=>reject(q.error)}
                    })""")
                saved=records(page)
                assert len(saved)==1 and saved[0]["keys"]==["id","nonce","objectIds","revision","sealed","version"]
                assert saved[0]["objects"]==3 and saved[0]["nonce"]==12
                for secret in [PASS,PASSWORD,"Home/Home.md","Repair tile","unique search phrase",vault,api]:
                    assert secret not in saved[0]["strings"],secret
                def object_rows(page):
                    return page.evaluate("""()=>new Promise((resolve,reject)=>{
                     const r=indexedDB.open('stillpoint-homebase-reader-v1',3);r.onerror=()=>reject(r.error);
                     r.onsuccess=()=>{const d=r.result,q=d.transaction('objects').objectStore('objects').getAll();q.onsuccess=()=>{resolve(q.result.map(v=>({keys:Object.keys(v).sort(),id:v.id,scope:v.scope,strings:JSON.stringify(v)})));d.close()};q.onerror=()=>reject(q.error)}
                    })""")
                rows=object_rows(page)
                assert len(rows)==3 and all(r["keys"]==["bytes","id","scope"] for r in rows)
                assert entries["Journal/2026/12/14/14.md"]["object_id"] not in [r["id"] for r in rows]
                for row in rows:
                    for secret in [PASS,PASSWORD,"Home/Home.md","Repair tile","unique search phrase",vault,api]:assert secret not in row["strings"]
                shell=page.evaluate("""async()=>{const result=[];for(const k of await caches.keys()){for(const req of await (await caches.open(k)).keys())result.push(req.url)}return result}""")
                assert any(url.endswith("/index.html") for url in shell) and any("crypto.worker-" in url for url in shell)
                assert all(url.startswith(ui_origin+"/") and (url.endswith(("/index.html","/manifest.webmanifest","/icon-256.png","/icon-512.png")) or "/assets/" in url) for url in shell)
                assert any("index.worker-" in url for url in shell) and any(url.endswith("/manifest.webmanifest") for url in shell)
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
                page.get_by_role("button",name="Settings").click()
                assert page.get_by_label("Compact cards",exact=True).is_checked()
                search_page()
                assert "A unique search phrase: café." in page.locator("pre").inner_text()
                tasks()
                files()
                page.get_by_text("Home/photo.bin",exact=False).locator("..").get_by_role("button",name="Fetch").click()
                with page.expect_download() as pinned:page.get_by_role("link",name="Download verified file").click()
                assert Path(pinned.value.path()).read_bytes()==FILES["Home/photo.bin"]
                page.get_by_text("unknown.dat",exact=False).locator("..").get_by_role("button",name="Fetch").click()
                page.get_by_text("This attachment is not available in the offline copy. Reconnect to fetch it.",exact=True).wait_for()
                assert len(requests)==before
                print("PASS cold offline restart, wrong passphrase/account rejection, search/tasks and uncached media status")
                page.get_by_role("button",name="Lock all").click()
                # Corrupt original SPHB1 object, reject before displaying manifest.
                def flip_cached_object():
                    page.evaluate("""() => new Promise((resolve,reject)=>{
                        const r=indexedDB.open('stillpoint-homebase-reader-v1',3);r.onerror=()=>reject(r.error);
                        r.onsuccess=()=>{const d=r.result,t=d.transaction('objects','readwrite'),s=t.objectStore('objects'),q=s.getAll();q.onsuccess=()=>{const v=q.result[0];v.bytes[0]^=1;s.put(v)};t.oncomplete=()=>{d.close();resolve()};t.onabort=()=>reject(t.error)}
                    })""")
                flip_cached_object()
                offline_attempt(PASS)
                page.get_by_text("Cached object failed integrity check",exact=True).wait_for(timeout=20000)
                assert page.get_by_role("heading",name="Vault",exact=True).count()==0
                flip_cached_object()
                print("PASS corrupted cached SPHB1 object rejected")
                # Tamper with the authenticated cache envelope and verify fail closed.
                page.evaluate("""() => new Promise((resolve,reject)=>{
                    const r=indexedDB.open('stillpoint-homebase-reader-v1',3);r.onerror=()=>reject(r.error);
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
                assert object_rows(page)==[]
                assert private_rows("remembered")==[] and private_rows("preferences")==[]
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
                assert object_rows(second)==[]
                print("PASS real two-tab compare-and-save rejects stale hydration after forget")
                context.close()
            assert requests
            assert all(method=="GET" or method=="POST" and url.endswith(("/bootstrap/connect","/bootstrap/refresh")) for method,url,_ in requests)
            assert all(PASS not in data and "wrong key" not in data for _,_,data in requests)
            with TestClient(app) as c:
                auth=c.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault,"username":"reader","password":PASSWORD}).json()
                assert c.get(f"/v1/homebase/{vault}/latest",headers={"Authorization":"Bearer "+auth["access_token"]}).json()["checkpoint_id"]==checkpoint
                auth2=c.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault2,"username":"owner","password":"synthetic-owner"}).json()
                assert c.get(f"/v1/homebase/{vault2}/latest",headers={"Authorization":"Bearer "+auth2["access_token"]}).json()["checkpoint_id"]==checkpoint2
            print("PASS lock clears UI, network allowlist and unchanged remote checkpoint")
        finally:
            release.set();server.should_exit=True;thread.join(timeout=10)
            ui.shutdown();ui.server_close();ui_thread.join()
if __name__=="__main__":main()
