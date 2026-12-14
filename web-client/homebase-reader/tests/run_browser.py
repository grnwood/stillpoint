"""Real production Homebase routes and Python crypto, disposable loopback only.

The fixture writer exists only in this test. The compiled reader runs on its own
origin and all browser requests are recorded to enforce the read-only allowlist.
"""
from pathlib import Path
import functools
import hashlib
import http.server
import json
import os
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
MARKDOWN="# Fixture\n\n- [ ] Repair tile !! @home <2026-12-19\n\t- [ ] Buy tile\n\nA unique search phrase: café.\n"
FILES={"Home/Home.md":MARKDOWN.encode(),"Journal/2026/12/14/14.md":b"# Journal\nA thought.\n","Home/photo.bin":bytes(range(256)),"unknown.dat":b"opaque"}
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self,*_):pass

def seed(app):
    with TestClient(app) as client:
        created=client.post("/v1/homebase/bootstrap/create",json={"username":"owner","password":"synthetic-owner","vault_name":"Fixture"})
        assert created.status_code==200,created.text
        vault=created.json()["vault_id"]
        auth={"Authorization":"Bearer "+created.json()["access_token"]}
        base="/v1/homebase/"+vault
        assert client.post(base+"/users",headers=auth,json={"username":"reader","password":PASSWORD,"role":"member","perm":"read_only"}).status_code==200
        key=derive_key_from_passphrase(PASS,vault)
        entries={}
        for path,plain in FILES.items():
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
        return vault,checkpoint
def main():
    if not (ROOT/"dist-homebase-reader/index.html").is_file():raise SystemExit("Run npm run build first")
    ui=http.server.ThreadingHTTPServer(("127.0.0.1",0),functools.partial(Quiet,directory=str(ROOT/"dist-homebase-reader")))
    ui_thread=threading.Thread(target=ui.serve_forever,daemon=True);ui_thread.start()
    ui_origin=f"http://127.0.0.1:{ui.server_port}"
    with tempfile.TemporaryDirectory() as tmp:
        app=FastAPI()
        app.add_middleware(CORSMiddleware,allow_origins=[ui_origin],allow_methods=["GET","POST","OPTIONS"],allow_headers=["Authorization","Content-Type"])
        register_homebase_routes(app,ensure_vaults_root=lambda:Path(tmp),admin_dependency=lambda:{"username":"admin"})
        vault,checkpoint=seed(app)
        sock=socket.socket();sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
        api=f"http://127.0.0.1:{port}"
        server=uvicorn.Server(uvicorn.Config(app,log_level="error",access_log=False))
        thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True);thread.start()
        try:
            deadline=time.monotonic()+10
            while not server.started:
                if time.monotonic()>deadline:raise RuntimeError("Fixture server did not start")
                time.sleep(.05)
            requests=[]
            with sync_playwright() as p:
                browser=p.chromium.launch(headless=True,executable_path=os.environ.get("CHROMIUM_EXECUTABLE"))
                context=browser.new_context(viewport={"width":390,"height":844},accept_downloads=True)
                page=context.new_page();page.on("request",lambda r:requests.append((r.method,r.url,r.post_data or "")) if r.url.startswith(api+"/") else None)
                errors=[];page.on("pageerror",lambda e:errors.append(str(e)))
                page.goto(ui_origin)
                def connect(passphrase):
                    for label,value in [("Server URL",api),("Vault ID",vault),("Homebase username","reader"),("Homebase account password",PASSWORD),("Vault encryption passphrase",passphrase)]:
                        page.get_by_label(label,exact=True).fill(value)
                    page.get_by_role("button",name="Connect read-only").click()
                connect("wrong key")
                try:page.get_by_text("Object authentication/decryption failed",exact=True).wait_for(timeout=12000)
                except Exception:
                    print("Fixture status",page.get_by_role("status").inner_text(),"requests",[(m,u) for m,u,_ in requests],"errors",errors)
                    raise
                assert page.get_by_role("heading",name="Vault",exact=True).count()==0
                print("PASS incorrect encryption key fails closed before showing vault")
                connect(PASS)
                page.get_by_text("Read-only snapshot loaded.",exact=True).wait_for(timeout=20000)
                page.get_by_label("Search hydrated pages").fill("unique search phrase")
                page.get_by_role("button",name="Home/Home.md",exact=True).click()
                assert page.locator("pre").inner_text()==MARKDOWN.rstrip("\n") or page.locator("pre").inner_text()==MARKDOWN
                print("PASS actual cross-origin auth, Python ciphertext/manifest and worker decryption, Markdown search")
                page.get_by_label("Search hydrated pages").fill("")
                page.get_by_role("button",name="Tasks",exact=True).click()
                page.get_by_role("button",name="☐ Repair tile Home/Home.md · line 3 · due 2026-12-19").wait_for()
                page.get_by_role("button",name="All files").click()
                photo_id=object_id_from_ciphertext(encrypt_bytes(derive_key_from_passphrase(PASS,vault),FILES["Home/photo.bin"]))
                assert not any("/objects/"+photo_id in url for _,url,_ in requests)
                page.get_by_text("Home/photo.bin",exact=False).locator("..").get_by_role("button",name="Fetch").click()
                with page.expect_download() as info:page.get_by_role("link",name="Download verified file").click()
                assert Path(info.value.path()).read_bytes()==FILES["Home/photo.bin"]
                print("PASS read-only task projection and on-demand binary fetch")
                page.get_by_role("button",name="Lock / disconnect").click()
                assert page.get_by_text("A unique search phrase",exact=False).count()==0
                assert page.get_by_role("heading",name="Connect to Homebase").count()==1
                assert page.evaluate("localStorage.length === 0 && sessionStorage.length === 0")
                assert page.evaluate("indexedDB.databases().then(d=>d.length===0)")
                assert not errors,errors
                browser.close()
            assert requests
            assert all(method=="GET" or method=="POST" and url.endswith(("/bootstrap/connect","/bootstrap/refresh")) for method,url,_ in requests)
            assert all(PASS not in data and "wrong key" not in data for _,_,data in requests)
            with TestClient(app) as c:
                auth=c.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault,"username":"reader","password":PASSWORD}).json()
                assert c.get(f"/v1/homebase/{vault}/latest",headers={"Authorization":"Bearer "+auth["access_token"]}).json()["checkpoint_id"]==checkpoint
            print("PASS lock clears UI, no local persistence, network allowlist and unchanged remote checkpoint")
        finally:
            server.should_exit=True;thread.join(timeout=10)
            ui.shutdown();ui.server_close();ui_thread.join()
if __name__=="__main__":main()
