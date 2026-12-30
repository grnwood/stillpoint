"""Disposable real-browser check of encrypted local edits, media, and Homebase sync."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time

from fastapi import FastAPI, Header, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright
import uvicorn

from sp.server.homebase_api import register_homebase_routes
from sp.sync.crypto import derive_key_from_passphrase, encrypt_bytes, decrypt_bytes, object_id_from_ciphertext

ROOT = Path(__file__).resolve().parents[3]
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+XxV8AAAAASUVORK5CYII=')


def main():
    with tempfile.TemporaryDirectory(prefix='stillpoint-write-browser-') as tmp:
        app = FastAPI()
        def discovery_auth(x_server_admin_password: str | None = Header(default=None)):
            if x_server_admin_password != hashlib.sha256(b'test-admin').hexdigest():
                raise HTTPException(status_code=403)
        register_homebase_routes(app, ensure_vaults_root=lambda: Path(tmp), admin_dependency=lambda: {}, discovery_dependency=discovery_auth)
        with TestClient(app) as fixture:
            account = fixture.post('/v1/homebase/bootstrap/create', json={'username': 'owner', 'password': 'test-password', 'vault_name': 'Mobile Test'}).json()
            vault = account['vault_id']
            key = derive_key_from_passphrase('test-passphrase', vault)
            base = '/v1/homebase/' + vault
            auth = {'Authorization': 'Bearer ' + account['access_token']}
            binary = {**auth, 'Content-Type': 'application/octet-stream'}

            def latest():
                response = fixture.get(base + '/latest', headers=auth)
                if response.status_code == 404:
                    return None, {}
                response.raise_for_status()
                head = response.json()['checkpoint_id']
                return head, fixture.get(base + '/manifests/' + head, headers=auth).json()['entries']

            def publish(changes):
                head, entries = latest()
                for path, plain in changes.items():
                    encrypted = encrypt_bytes(key, plain)
                    oid = object_id_from_ciphertext(encrypted)
                    fixture.put(base + '/objects/' + oid, headers=binary, content=encrypted).raise_for_status()
                    entries[path] = {'kind': 'file', 'size': len(plain), 'mtime': int(time.time()), 'object_id': oid}
                data = json.dumps({'schema_version': 1, 'vault_id': vault, 'entries': entries, 'device_id': 'fixture'}, sort_keys=True).encode()
                checkpoint = hashlib.sha256(data).hexdigest()
                fixture.put(base + '/manifests/' + checkpoint, headers=binary, content=data).raise_for_status()
                fixture.put(base + '/latest/cas', headers=auth, json={'checkpoint_id': checkpoint, 'expected_checkpoint_id': head}).raise_for_status()

            def remote_text(path):
                _, entries = latest()
                oid = entries[path]['object_id']
                return decrypt_bytes(key, fixture.get(base + '/objects/' + oid, headers=auth).content)

            publish({'Welcome/Welcome.md': b'# Welcome\n\nOriginal', 'Other/Other.md': b'# Other\n\nUnchanged'})
            app.mount('/', StaticFiles(directory=ROOT / 'web-client/dist', html=True))
            sock = socket.socket(); sock.bind(('127.0.0.1', 0))
            url = f'http://127.0.0.1:{sock.getsockname()[1]}'
            server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level='warning'))
            thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True); thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started:
                    if time.monotonic() > deadline: raise RuntimeError('Server did not start')
                    time.sleep(.05)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True, executable_path=os.environ.get('CHROMIUM_EXECUTABLE'), args=['--no-sandbox'])
                    context = browser.new_context(viewport={'width': 390, 'height': 844})
                    page = context.new_page()
                    page.on('pageerror', lambda error: print('Browser error:', error, flush=True))
                    page.goto(url)
                    page.evaluate('navigator.serviceWorker.ready.then(()=>true)')
                    page.reload()

                    def connect(online=True, saved=False, discover=False):
                        page.get_by_role('button', name='Online' if online else 'Offline', exact=True).click()
                        if saved:
                            page.locator('.saved-vault').filter(has_text='Mobile Test').click()
                            assert page.locator('input[name=server]').input_value() == url
                            assert page.locator('input[name=vault]').input_value() == vault
                            assert page.locator('input[name=username]').input_value() == 'owner'
                            assert page.locator('input[name=passphrase]').input_value() == ''
                        else:
                            page.locator('input[name=server]').fill(url)
                            if discover:
                                page.locator('input[name=server-admin-password]').fill('wrong')
                                page.get_by_role('button', name='Query vaults').click()
                                page.get_by_text('Invalid server admin password', exact=True).wait_for()
                                page.locator('input[name=server-admin-password]').fill('test-admin')
                                page.get_by_role('button', name='Query vaults').click()
                                picker=page.get_by_role('combobox', name='Available Homebase vaults')
                                picker.wait_for()
                                assert 'Mobile Test · '+vault[:8] in picker.inner_text()
                                picker.select_option(vault)
                                assert page.locator('input[name=vault]').input_value()==vault
                                assert page.locator('input[name=label]').input_value()=='Mobile Test'
                            else:
                                page.locator('input[name=vault]').fill(vault)
                            page.locator('input[name=username]').fill('owner')
                        if online: page.locator('input[name=password]').fill('test-password')
                        page.locator('input[name=passphrase]').fill('test-passphrase')
                        page.get_by_role('button', name='Connect to Homebase' if online else 'Unlock offline').click()
                        page.get_by_role('button', name='Vault', exact=True).wait_for(timeout=30000)

                    def open_page(edit=False):
                        page.get_by_role('button', name='Vault', exact=True).click()
                        page.get_by_role('button', name='Pages', exact=True).click()
                        page.get_by_role('button', name='Welcome/Welcome.md', exact=True).click()
                        if edit: page.get_by_role('button', name='Edit', exact=True).click()

                    def wait_remote(value):
                        deadline = time.monotonic() + 25
                        while time.monotonic() < deadline:
                            if value in remote_text('Welcome/Welcome.md'): return
                            page.wait_for_timeout(250)
                        raise AssertionError('Expected encrypted remote content was not published')

                    connect(discover=True)
                    page.wait_for_function("localStorage.getItem('stillpoint.homebase.connections.v1') !== null")
                    saved = page.evaluate("localStorage.getItem('stillpoint.homebase.connections.v1')")
                    assert 'Mobile Test' in saved and 'test-password' not in saved and 'test-passphrase' not in saved and 'test-admin' not in saved
                    assert 'Mobile Test · '+vault[:8] in page.locator('.scope-bar select').inner_text()
                    print('PASS password-protected server discovery and named vault selection',flush=True)
                    open_page(True)
                    context.set_offline(True)
                    editor = page.get_by_role('textbox', name='Page Markdown')
                    editor.fill('# Welcome\n\nEdited while offline')
                    page.get_by_role('button', name='Save locally').click()
                    page.get_by_text('Saved locally', exact=True).wait_for()
                    page.locator('input[type=file][accept="image/*"]').set_input_files({'name': 'photo.png', 'mimeType': 'image/png', 'buffer': PNG})
                    page.wait_for_function("document.querySelector('textarea').value.includes('photo.png')")
                    assert b'Original' in remote_text('Welcome/Welcome.md')
                    page.reload(); connect(False, saved=True); open_page()
                    print('PASS saved vault picker restores login metadata without storing credentials', flush=True)
                    assert page.get_by_text('Edited while offline', exact=True).is_visible()
                    page.locator('img.inline-media').wait_for()
                    page.wait_for_function("document.querySelector('img.inline-media').naturalWidth > 0")
                    print('PASS local draft and image survived offline reload', flush=True)
                    context.set_offline(False)
                    page.locator('details.sync-details summary').click()
                    page.get_by_role('button', name='Reconnect online').click()
                    page.locator('input[name=reconnect-password]').fill('test-password')
                    page.get_by_role('button', name='Connect and sync').click()
                    wait_remote(b'Edited while offline')
                    _, entries = latest()
                    attached_path = next(name for name in entries if name.endswith('photo.png'))
                    assert remote_text(attached_path) == PNG
                    print('PASS sync publishes the encrypted page and exact image', flush=True)
                    open_page(True); context.set_offline(True)
                    editor = page.get_by_role('textbox', name='Page Markdown')
                    editor.fill('# Welcome\n\nMy conflicting draft')
                    page.get_by_role('button', name='Save locally').click()
                    page.get_by_text('Saved locally', exact=True).wait_for()
                    publish({'Welcome/Welcome.md': b'# Welcome\n\nRemote edit', 'Other/Other.md': b'Unrelated remote update'})
                    context.set_offline(False); page.get_by_role('button', name='Sync', exact=True).click()
                    page.get_by_text('Homebase has a different version of this page.', exact=False).wait_for(timeout=30000)
                    assert b'Remote edit' in remote_text('Welcome/Welcome.md')
                    page.once('dialog', lambda dialog: dialog.accept())
                    page.get_by_role('button', name='Keep local', exact=True).click()
                    wait_remote(b'My conflicting draft')
                    assert remote_text('Other/Other.md') == b'Unrelated remote update'
                    print('PASS conflict requires a choice and preserves the unrelated remote update', flush=True)
                    # Keep the first CAS request in flight while a newer draft is saved locally.
                    page.wait_for_function("document.querySelector('.scope-bar .pill').textContent.includes('0 pending')")
                    held = []
                    page.route('**/latest/cas', lambda route: held.append(route) if not held else route.continue_())
                    editor.fill('# Welcome\n\nFirst concurrent save')
                    page.get_by_role('button', name='Save locally').click()
                    deadline = time.monotonic() + 15
                    while not held and time.monotonic() < deadline: page.wait_for_timeout(100)
                    assert held, 'CAS publication did not start'
                    editor.fill('# Welcome\n\nNewer local save')
                    page.get_by_role('button', name='Save locally').click()
                    page.get_by_text('Saved locally', exact=True).wait_for()
                    held[0].continue_();page.unroute('**/latest/cas')
                    wait_remote(b'First concurrent save')
                    page.get_by_role('button', name='Sync', exact=True).click()
                    wait_remote(b'Newer local save')
                    print('PASS a local edit during upload survives and rebases onto the acknowledged checkpoint', flush=True)
                    context.close(); browser.close()
            finally:
                server.should_exit = True; thread.join(timeout=10)


if __name__ == '__main__':
    main()
