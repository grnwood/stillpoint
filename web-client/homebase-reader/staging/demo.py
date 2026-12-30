"""Private, disposable, real Homebase staging fixture. No existing vault access."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import uvicorn

from gateway import create_app
from sp.server.homebase_api import register_homebase_routes
from sp.sync.crypto import derive_key_from_passphrase, encrypt_bytes, object_id_from_ciphertext


def seed_disposable(app):
    owner_password=secrets.token_urlsafe(24)
    password=secrets.token_urlsafe(18)
    passphrase=secrets.token_urlsafe(24)
    with TestClient(app) as client:
        result=client.post("/v1/homebase/bootstrap/create",json={"username":"owner","password":owner_password,"vault_name":"Disposable Mobile Pilot"})
        result.raise_for_status()
        created=result.json();vault=created["vault_id"]
        auth={"Authorization":"Bearer "+created["access_token"]}
        base="/v1/homebase/"+vault
        client.post(base+"/users",headers=auth,json={"username":"reader","password":password,"role":"member","perm":"read_only"}).raise_for_status()
        key=derive_key_from_passphrase(passphrase,vault)
        today=time.strftime("%Y-%m-%d")
        y,m,d=today.split("-")
        fixtures={
            "Welcome/Welcome.md":("# Mobile pilot\n\n- [ ] Review phone installation !! @pilot <"+today+"\n- [ ] Verify encrypted offline access\n\n[Quick notes](../Quick%20Notes/Quick%20Notes.md)\n").encode(),
            "Inbox/Inbox.md":b"# Inbox\n\n- [ ] Capture a test idea @pilot\n- [x] Create disposable fixture\n",
            "Quick Notes/Quick Notes.md":b"# Quick Notes\n\nSynthetic notes only. No personal data.\n",
            f"Journal/{y}/{m}/{d}/{d}.md":b"# Journal\n\n## QuickCaptures\n- *08:30*\n  Synthetic mobile pilot entry.\n",
            "Welcome/sample.bin":bytes(range(256)),
        }
        entries={}
        for path,plain in fixtures.items():
            encrypted=encrypt_bytes(key,plain);oid=object_id_from_ciphertext(encrypted)
            client.put(base+"/objects/"+oid,headers={**auth,"Content-Type":"application/octet-stream"},content=encrypted).raise_for_status()
            entries[path]={"size":len(plain),"mtime":time.time(),"kind":"file","object_id":oid}
        manifest=json.dumps({"schema_version":1,"vault_id":vault,"entries":entries,"created_at":today,"device_id":"private-pilot"},sort_keys=True).encode()
        checkpoint=hashlib.sha256(manifest).hexdigest()
        client.put(base+"/manifests/"+checkpoint,headers={**auth,"Content-Type":"application/octet-stream"},content=manifest).raise_for_status()
        client.put(base+"/latest",headers=auth,json={"checkpoint_id":checkpoint}).raise_for_status()
    return vault,password,passphrase


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,default=8765)
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="stillpoint-mobile-pilot-") as tmp:
        homebase=FastAPI()
        register_homebase_routes(homebase,ensure_vaults_root=lambda:Path(tmp),admin_dependency=lambda:{"username":"admin"})
        vault,password,passphrase=seed_disposable(homebase)
        sock=socket.socket();sock.bind(("127.0.0.1",0))
        upstream=uvicorn.Server(uvicorn.Config(homebase,log_level="warning",access_log=False))
        thread=threading.Thread(target=lambda:upstream.run(sockets=[sock]),daemon=True);thread.start()
        try:
            deadline=time.monotonic()+10
            while not upstream.started:
                if time.monotonic()>deadline:raise RuntimeError("Disposable server failed to start")
                time.sleep(.05)
            stage=create_app(f"http://127.0.0.1:{sock.getsockname()[1]}",{vault})
            print(f"Disposable read-only pilot: http://localhost:{args.port}\nVault ID: {vault}\nUsername: reader\nAccount password: {password}\nVault passphrase: {passphrase}\nData is temporary; stopping this process removes the upstream fixture.\nUse a private HTTPS reverse proxy for a phone; never expose the upstream port.",flush=True)
            uvicorn.run(stage,host="127.0.0.1",port=args.port,access_log=False,log_level="warning")
        finally:
            upstream.should_exit=True;thread.join(timeout=10)


if __name__=="__main__":main()
