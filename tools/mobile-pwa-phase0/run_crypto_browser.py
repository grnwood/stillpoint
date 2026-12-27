"""Exercise the real Python crypto and the isolated JS probe in Chromium.

Run after npm ci, with argon2-cffi, PyNaCl, playwright and a Chromium installed.
No production URLs, passwords or vaults are used.
"""
from __future__ import annotations
import argparse
import functools
import json
import subprocess
import http.server
import os
import pathlib
import tempfile
import threading

from sp.sync.crypto import derive_key_from_passphrase, encrypt_bytes, decrypt_bytes, object_id_from_ciphertext


def vectors():
    scenarios = [
        ("empty", "synthetic-pass", "synthetic-vault", b""),
        ("utf8-markdown", "synthetic-pass", "synthetic-vault", "# Élan\n- [ ] 修理 @home <2026-12-19\n".encode()),
        ("binary", "synthetic-pass", "synthetic-vault", bytes(range(256)) * 16),
        ("other-vault", "synthetic-pass", "other-vault", b""),
        ("unicode-passphrase", "synthetic-🔑", "synthetic-vault", b"test"),
    ]
    result = []
    for name, password, vault, data in scenarios:
        key = derive_key_from_passphrase(password, vault)
        envelope = encrypt_bytes(key, data)
        result.append(dict(name=name, passphrase=password, vault_id=vault, plaintext=data.hex(), key=key.hex(),
                           envelope=envelope.hex(), object_id=object_id_from_ciphertext(envelope)))
    return result


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def verify_results(fixture, results, runtime):
    for v, r in zip(fixture, results, strict=True):
        assert v["name"] == r["name"]
        env = bytes.fromhex(r["envelope"])
        assert object_id_from_ciphertext(env) == v["object_id"] == r["object_id"]
        assert decrypt_bytes(bytes.fromhex(v["key"]), env).hex() == v["plaintext"]
        print(f"PASS {v['name']}: {runtime}/Python exact envelope, object ID, bidirectional decrypt, negative checks; KDF {r['kdf_ms']} ms (same key reused)")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--node-only", action="store_true", help="Run exact vectors in Node without browser storage testing")
    args = parser.parse_args()
    fixture = vectors()
    if args.node_only:
        probe = subprocess.run(["node", str(pathlib.Path(__file__).with_name("run-node-probe.mjs"))],
                               input=json.dumps(fixture), text=True, capture_output=True, check=True)
        verify_results(fixture, json.loads(probe.stdout), "Node")
        return
    from playwright.sync_api import sync_playwright
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(pathlib.Path(__file__).parent)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/browser-probe.html"
    try:
        with sync_playwright() as p, tempfile.TemporaryDirectory() as profile:
            executable = os.environ.get("CHROMIUM_EXECUTABLE")
            def open_context():
                return p.chromium.launch_persistent_context(profile, executable_path=executable, headless=True)
            context = open_context()
            try:
                page = context.new_page()
                page.goto(url)
                page.wait_for_function("typeof window.verifyVectors === 'function'")
                results = page.evaluate("(v) => window.verifyVectors(v)", fixture)
                verify_results(fixture, results, "Chromium")
                digest = page.evaluate("window.storeProbe()")
            finally:
                context.close()
            # Use a fresh browser process and same disposable profile; no network auth.
            context = open_context()
            try:
                page = context.new_page()
                page.goto(url)
                page.wait_for_function("typeof window.reopenProbe === 'function'")
                result = page.evaluate("window.reopenProbe()")
                assert result["digest"] == digest
                assert result["exportRejected"] and result["wrongScopeRejected"] and not result["extractable"]
                assert result["originScriptCanDecrypt"]
                print("PASS remembered-key primitive survives Chromium restart, rejects raw export and wrong AAD.")
                print("SECURITY LIMIT: same-origin script can decrypt; device/biometric/XSS protection is NOT established.")
            finally:
                context.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
