# Experimental Homebase reader — Phase 1 increment 4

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

Connect only to a disposable or deliberately read-only Homebase account. Enter the server URL (HTTPS required except explicit loopback), vault ID, Homebase login username/password and separate vault encryption passphrase. Login and refresh affect server authentication session metadata as in the existing API, but the client has no object, manifest or latest PUT path. Password is sent to the entered server, not the encryption passphrase. The key is derived inside a worker. Manifest and object hashes, AES-independent SPHB1 XChaCha20-Poly1305 authentication, file sizes and scope are verified. The UI offers safe rendered Markdown and an unchanged raw source view; raw HTML is skipped, external links/images are inert, and resolved local links stay in the same vault. Local task projection is read-only. Non-Markdown files are preserved in the logical manifest, fetched explicitly on demand except for a smallest-object key check when no pages exist. Download is an explicit user action and may create a plaintext file outside the app.

The reader now supports opt-in encrypted offline copies. Select **Keep verified pages for offline use** when connecting. A successful complete Markdown hydration saves a new encrypted snapshot; partial or failed hydration leaves the prior copy untouched. The snapshot contains separately encrypted manifest bytes and authenticated object membership, with original Homebase ciphertext in a scope-partitioned IndexedDB object store. The previous monolithic cache format remains readable and migrates on a successful complete online reconnect. On reconnection with offline storage enabled, the reader checks the remote head, reuses an authenticated unchanged manifest, and transfers only missing/changed ciphertext. It still rehydrates Markdown and rebuilds local task indexes in memory. File paths and metadata are not persisted in plaintext. Attachments fetched on demand are not automatically persisted. In a complete saved online snapshot, choose **Save offline** beside a non-page file to retain its verified ciphertext, or **Remove offline** to remove it. Identical ciphertext stays cached across updated heads; changed/deleted media versions are not automatically pinned. Files required by Markdown hydration cannot be removed independently. The local store is scoped by a hash of normalized server URL, account and vault ID; no account password, token, vault passphrase or raw key is saved by the app. Browser/OS password managers and user-directed downloads are independent of the app.

For offline use serve the **built** reader from a dedicated origin (HTTPS or loopback), load it online once and wait for “Offline app shell ready.” Connect and save a copy, then use the Offline tab after closing/reopening. Enter exactly the same server, vault and account plus vault encryption passphrase; server password unnecessary. Offline snapshot may be stale. Account revocation cannot retroactively remove a local offline copy. On the next online request denied with 401/403 after the refresh attempt, the reader locks the affected session; this is not proactive revocation polling. **Forget offline copy** atomically deletes the scoped object rows and snapshot ciphertext after confirmation; an opaque revision tombstone prevents a concurrently hydrating tab from restoring it. Browser storage can be cleared or evicted, and cache copies are not backups. Lock disconnects, aborts fetches, terminates the crypto worker, clears displayed data and revokes object URLs. This is not guaranteed physical memory erasure, remote token revocation or device-backed key protection. No remembered unlock until a protected mechanism can be validated. No uploads, task mutations, capture, recurrence, notifications or desktop parser changes.

The isolated build generates a static-only service worker; it precaches exact generated HTML, CSS, JS and crypto worker assets, not Homebase or decrypted content. There is no offline shell in the Vite development server; to test locally, run `npm run build` then `python -m http.server 8765 --bind 127.0.0.1 --directory dist-homebase-reader`. Do not use the legacy app origin or deploy publicly before review. Installability manifest/physical PWA tests, CSP, persistent-storage quota/eviction and worker update policy remain pending.

Temporary experimental safety limits: 32 MiB per object and manifest, 64 MiB total hydrated plaintext bytes per session; report unavailable pages rather than pretend full hydration. A read-only snapshot may lag behind current head; reconnect to refresh. Legacy root aliases and additional manifest path/entry compatibility need fixture coverage, not silent canonicalization. No real mobile performance claims.

## Read-only productivity views

Use Home, Tasks, Journal and Vault in the bottom navigation; Search and Settings are in the header. Add another vault in Settings, set an optional session label, and filter aggregate views by vault. Individual Lock closes that vault and drops its displayed content, pins and recent history; Lock all closes every open session. A lock also clears collection definitions and search text as a conservative privacy measure. Up to three independent unlocked sessions are supported experimentally. Each session has its own worker and authenticated connection.

Home provides pinned/recent and Quick Notes page cards, Today/Overdue/Inbox and journal sections. Customize order, visibility and density in Settings. Tasks derives read-only lists from hydrated Markdown; smart collections combine scope, text, tag, priority and status with AND. Journal is scoped to the selected vault and local date: timeline recognizes the existing QuickCaptures section, Tasks shows day-page tasks, Page/Source retains all content. Vault has folder drilldown, page search and all files. Hyperlinks are resolved conservatively within a single vault. Pins, recent history, dashboard preferences, labels and collections are session-only; no configuration write or synced preferences. Quick Notes is currently a page-level preview, not individual promotable note sections. No capture or task editing affordance until write gate passes.

## Reproduce real browser integration

From repository root, Python Homebase dependencies (FastAPI, httpx, uvicorn, argon2-cffi, PyNaCl, cryptography for independent legacy-cache fixture) and Playwright with Chromium required:

```sh
(cd web-client/homebase-reader && npm ci && npm run build && npm test)
PYTHONPATH=. CHROMIUM_EXECUTABLE=/path/to/chromium python web-client/homebase-reader/tests/run_browser.py
```

The browser test starts two loopback origins and two generated disposable vaults, actual Homebase routes and Python SPHB1 ciphertext. The fixture writer uses owner credentials only during setup, then the browser uses a separate read-only account. It verifies wrong passphrase denial, hydration/search/tasks, safe local links, cross-vault isolation with identical paths, dashboard configuration, collections, journal and binary retrieval, opt-in encrypted IndexedDB, static shell, cold browser restart with networking disabled, wrong account/passphrase, tampered ciphertext, scoped forget and real two-tab stale-save rejection, actual v1 upgrade and unchanged/one-changed-object requests, explicit offline attachment save/remove, injected atomic storage failure, real token expiry and user revocation, lock and request allowlist. No live Homebase service required.
