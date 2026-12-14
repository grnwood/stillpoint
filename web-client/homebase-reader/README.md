# Experimental Homebase reader — Phase 1 increment 1

This is a separate React/TypeScript/Vite **read-only** build, not the legacy web client and not a production release. Use a separate origin (different port for local testing, dedicated hostname for future staging) to avoid inheriting the old app's auth, plaintext cache or service-worker scope. Do not deploy it over the current mobile PWA. No production data migrations or publication capability.

## Run locally

```sh
cd web-client/homebase-reader
npm ci
npm run dev
# open the URL printed by Vite
npm test
npm run build
```

Connect only to a disposable or deliberately read-only Homebase account. Enter the server URL (HTTPS required except explicit loopback), vault ID, Homebase login username/password and separate vault encryption passphrase. Login and refresh affect server authentication session metadata as in the existing API, but the client has no object, manifest or latest PUT path. Password is sent to the entered server, not the encryption passphrase. The key is derived inside a worker. Manifest and object hashes, AES-independent SPHB1 XChaCha20-Poly1305 authentication, file sizes and scope are verified. The UI uses raw Markdown text (not potentially active unsanitized HTML); local task projection is read-only. Non-Markdown files are preserved in the logical manifest, fetched explicitly on demand except for a smallest-object key check when no pages exist. Download is an explicit user action and may create a plaintext file outside the app.

The reader uses only working memory; closing/reloading requires reconnecting, no remembered unlock, no offline shell or cached pages yet. Lock disconnects, aborts fetches, terminates the crypto worker, clears displayed data and revokes object URLs. This is not guaranteed physical memory erasure, remote token revocation or proof of device-backed key protection. No production PWA service worker, persistent storage, upload, tasks mutation, capture, recurrence, notifications or desktop parser changes.

Temporary experimental safety limits: 32 MiB per object and manifest, 64 MiB total hydrated plaintext bytes per session; report unavailable pages rather than pretend full hydration. A read-only snapshot may lag behind current head; reconnect to refresh. Legacy root aliases and additional manifest path/entry compatibility need fixture coverage, not silent canonicalization. No real mobile performance claims.

## Reproduce real browser integration

From repository root, Python Homebase dependencies (FastAPI, httpx, uvicorn, argon2-cffi, PyNaCl) and Playwright with Chromium required:

```sh
(cd web-client/homebase-reader && npm ci && npm run build && npm test)
PYTHONPATH=. CHROMIUM_EXECUTABLE=/path/to/chromium python web-client/homebase-reader/tests/run_browser.py
```

The browser test starts two loopback origins, generated disposable vault, actual Homebase routes and Python SPHB1 ciphertext. The fixture writer uses owner credentials only during setup, then the browser uses a separate read-only account. It verifies wrong passphrase denial, local hydration/search/tasks, binary retrieval, lock and request allowlist; no live Homebase service required.
