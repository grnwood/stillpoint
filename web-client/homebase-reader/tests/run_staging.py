"""Real read-only staging gateway + Homebase + Chromium, no production endpoints."""
from __future__ import annotations
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright
import uvicorn

from run_browser import seed, PASS, PASSWORD, FILES
from sp.server.homebase_api import register_homebase_routes

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "staging"))
from gateway import create_app, upstream_url


def start(app):
    sock = socket.socket(); sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True); thread.start()
    end = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > end: raise RuntimeError("Server startup failed")
        time.sleep(.05)
    return server, thread, port


def main():
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        dist = tmp / "stage"; shutil.copytree(ROOT / "dist-homebase-staging", dist)
        app = FastAPI()
        remote = []
        redirect = threading.Event()
        @app.middleware("http")
        async def collect(request, call_next):
            remote.append((request.method, request.url.path, request.headers.get("cookie")))
            if redirect.is_set() and request.url.path.endswith("/latest"):
                from starlette.responses import RedirectResponse
                return RedirectResponse("https://example.invalid/", status_code=302)
            response = await call_next(request)
            # Synthetic upstream cookie must never reach browser or a later request.
            response.set_cookie("synthetic", "not-forwarded")
            return response
        register_homebase_routes(app, ensure_vaults_root=lambda:tmp/"vaults", admin_dependency=lambda:{"username":"admin"})
        vault, checkpoint, entries = seed(app)
        other, _, _ = seed(app, name="Denied vault")
        owner = TestClient(app).post("/v1/homebase/bootstrap/connect", json={"vault_id":vault,"username":"owner","password":"synthetic-owner"}).json()["access_token"]
        upstream, t1, up_port = start(app)
        stage, t2, port = None, None, None
        try:
            base = f"http://127.0.0.1:{up_port}"
            for invalid in ["http://example.com","https://user:pass@example.com","https://example.com/path","https://example.com?x=1"]:
                try: upstream_url(invalid)
                except ValueError: pass
                else: raise AssertionError("Invalid upstream accepted")
            stage, t2, port = start(create_app(base, {vault}, dist))
            origin = f"http://localhost:{port}"
            with httpx.Client(base_url=origin, trust_env=False) as c:
                before = len(remote)
                auth={"Authorization":"Bearer "+owner}
                cases=[("PUT",f"/v1/homebase/{vault}/latest",{"checkpoint_id":checkpoint}),
                       ("PUT",f"/v1/homebase/{vault}/objects/"+entries["Home/Home.md"]["object_id"],{}),
                       ("DELETE",f"/v1/homebase/{vault}/users/reader",None),
                       ("GET",f"/v1/homebase/{other}/latest",None),
                       ("GET",f"/v1/homebase/{vault}/users",None),
                       ("GET",f"/v1/homebase/{vault}/latest?force=1",None),
                       ("GET",f"/v1/homebase/{vault}/%6catest",None),
                       ("POST","/v1/homebase/bootstrap/create",{}),
                       ("POST","/v1/homebase/bootstrap/connect",{"vault_id":other,"username":"reader","password":PASSWORD})]
                for method,path,body in cases:
                    r=c.request(method,path,headers=auth,json=body)
                    assert r.status_code==403,(method,path,r.status_code,r.text)
                r=c.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault,"username":"reader","password":PASSWORD},headers={"Origin":"https://evil.invalid","Sec-Fetch-Site":"cross-site"})
                assert r.status_code==403
                assert len(remote)==before,remote[before:]
                print("PASS gateway denied mutations, admin/disallowed vault, encoded/query paths and cross-origin auth before upstream")
                rejected=c.post("/v1/homebase/bootstrap/connect",json={"vault_id":vault,"username":"owner","password":"synthetic-owner"})
                assert rejected.status_code==403 and "access_token" not in rejected.text
                assert remote[-1][1].endswith("/auth/me")
                print("PASS owner login token withheld by read-only permission verification")
                r=c.get(f"/v1/homebase/{vault}/latest",headers=auth)
                assert r.status_code==200 and r.json()["checkpoint_id"]==checkpoint and "set-cookie" not in r.headers
                assert r.headers["cache-control"]=="no-store"
                redirect.set()
                assert c.get(f"/v1/homebase/{vault}/latest",headers=auth).status_code==502
                redirect.clear()
                assert c.get(f"/v1/homebase/{vault}/latest",headers=auth).status_code==200
                assert remote[-1][2] is None
                print("PASS fixed upstream, no redirects or cookie forwarding, no-store API")
                r=c.get("/");assert r.status_code==200
                assert "connect-src 'self'" in r.headers["content-security-policy"] and "frame-ancestors 'none'" in r.headers["content-security-policy"]
                manifest=c.get("/manifest.webmanifest").json()
                assert manifest["display"]=="standalone" and manifest["scope"]=="./" and manifest["start_url"]=="./"
                for icon in manifest["icons"]:
                    png=c.get("/"+icon["src"]).content
                    w,h=struct.unpack(">II",png[16:24]);assert icon["sizes"]==f"{w}x{h}"
                assert c.get("/sw.js").headers["cache-control"]=="no-store"
                assert c.get("/.git/config").status_code==403
                print("PASS staging shell MIME/security headers, manifest and real icon dimensions, no arbitrary static files")
            browser_start=len(remote)
            with sync_playwright() as p:
                profile=str(tmp/"profile")
                def launch():
                    return p.chromium.launch_persistent_context(profile,headless=True,executable_path=os.environ.get("CHROMIUM_EXECUTABLE"),viewport={"width":390,"height":844})
                context=launch();page=context.new_page()
                errors=[];page.on("pageerror",lambda e:errors.append(str(e)))
                page.on("console",lambda m: print("BROWSER",m.type,m.text) if m.type=="error" else None)
                page.on("response",lambda r: print("HTTP ERROR",r.status,r.url) if r.status>=400 else None)
                page.goto(origin)
                try: page.get_by_text("Offline app shell ready.",exact=True).wait_for(timeout=15000)
                except Exception:
                    print("BODY",page.locator("body").inner_text(),"ERRORS",errors)
                    raise
                page.reload();page.get_by_text("Offline app shell ready.",exact=True).wait_for()
                assert page.evaluate("()=>navigator.serviceWorker.controller!==null")
                assert page.get_by_label("Server URL").input_value()==origin
                assert page.get_by_label("Server URL").get_attribute("readonly") is not None
                for label,value in [("Vault ID",vault),("Homebase username","reader"),("Homebase account password",PASSWORD),("Vault encryption passphrase",PASS)]:page.get_by_label(label,exact=True).fill(value)
                page.get_by_label("Keep verified pages for offline use").check()
                page.get_by_role("button",name="Connect read-only").click()
                page.get_by_role("heading",name="Home",exact=True).wait_for(timeout=20000)
                page.locator("details.sync-details > summary").click()
                page.get_by_text("Read-only snapshot loaded. Encrypted offline copy saved.",exact=True).wait_for(timeout=20000)
                before=len(remote)
                assert page.evaluate("(url)=>fetch(url).then(()=>false,()=>true)",base+"/v1/homebase/"+vault+"/latest")
                assert len(remote)==before
                page.get_by_role("button",name="Search",exact=True).click()
                page.get_by_label("Search unlocked vaults").fill("unique search phrase")
                page.get_by_role("button",name=__import__("re").compile("unique search phrase")).wait_for()
                assert not errors,errors
                print("PASS real browser hydration/search with restrictive CSP; direct cross-origin fetch blocked")
                page.get_by_role("button",name="Settings").click()
                cdp=context.new_cdp_session(page);cdp.send("WebAuthn.enable")
                authenticator=cdp.send("WebAuthn.addVirtualAuthenticator",{"options":{"protocol":"ctap2","ctap2Version":"ctap2_1","transport":"internal","hasResidentKey":True,"hasUserVerification":True,"isUserVerified":True,"automaticPresenceSimulation":True,"hasPrf":True}})["authenticatorId"]
                page.get_by_role("button",name="Remember protected unlock").click()
                page.get_by_text("Protected offline unlock saved. Keep your vault passphrase as recovery.",exact=True).wait_for(timeout=20000)
                page.get_by_role("button",name="Lock all").click()
                page.get_by_role("button",name="Find saved connections").click()
                page.get_by_role("button",name="Verify and open offline").click()
                page.get_by_role("heading",name="Home",exact=True).wait_for(timeout=20000)
                page.locator("details.sync-details > summary").click()
                page.get_by_text("Offline snapshot loaded. It may be older than Homebase.",exact=True).wait_for(timeout=20000)
                assert len(remote)==before
                cdp.send("WebAuthn.removeVirtualAuthenticator",{"authenticatorId":authenticator})
                print("PASS protected virtual passkey unlock through staging security headers, no upstream traffic")
                # Real service worker update: it must wait rather than replace the live shell.
                sw=dist/"sw.js";old=sw.read_text()
                import re
                sw.write_text(re.sub(r'const CACHE=PREFIX\+"[a-f0-9]+";', 'const CACHE=PREFIX+"staging-update-test";',old))
                page.evaluate("async()=>{const r=await navigator.serviceWorker.ready;await r.update()}")
                page.wait_for_function("async()=>!!(await navigator.serviceWorker.ready).waiting",timeout=15000)
                assert page.evaluate("()=>navigator.serviceWorker.controller!==null")
                print("PASS updated service worker waits while current application remains open")
                context.close()
                context=launch();context.set_offline(True);page=context.new_page()
                page.goto(origin,wait_until="domcontentloaded")
                page.get_by_role("button",name="Offline",exact=True).click()
                for label,value in [("Vault ID",vault),("Homebase username","reader"),("Vault encryption passphrase",PASS)]:page.get_by_label(label,exact=True).fill(value)
                page.get_by_role("button",name="Unlock offline",exact=True).click()
                page.get_by_role("heading",name="Home",exact=True).wait_for(timeout=20000)
                page.locator("details.sync-details > summary").click()
                page.get_by_text("Offline snapshot loaded. It may be older than Homebase.",exact=True).wait_for(timeout=20000)
                assert len(remote)==before
                assert awaitable_cache(page)
                context.close()
                print("PASS cold offline staging restart after update; static-only shell, no Homebase network")
            # The staged browser never writes vault content; owner fixture only seeds.
            assert all(m=="GET" or (m=="POST" and path in ("/v1/homebase/bootstrap/connect","/v1/homebase/bootstrap/refresh")) for m,path,_ in remote[browser_start:])
            with TestClient(app) as c:
                assert c.get(f"/v1/homebase/{vault}/latest",headers={"Authorization":"Bearer "+owner}).json()["checkpoint_id"]==checkpoint
            print("PASS disposable Homebase checkpoint unchanged")
        finally:
            if stage: stage.should_exit=True; t2.join(timeout=10)
            upstream.should_exit=True;t1.join(timeout=10)


def awaitable_cache(page):
    urls=page.evaluate("async()=>{const keys=await caches.keys();return (await Promise.all(keys.map(async k=>(await (await caches.open(k)).keys()).map(x=>x.url)))).flat()}")
    return bool(urls) and all("/v1/" not in u for u in urls)


if __name__=="__main__": main()
