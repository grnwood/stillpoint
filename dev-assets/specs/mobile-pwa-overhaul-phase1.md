# Mobile PWA — Phase 1 read-only foundation, increment 1

Baseline develop f8958fefd44d4a9d30407aceda98b3ca27c305f0; feature start 3ecea312700f631de46611fe26dd3c0f310cf81d. Verified latest remote refs before beginning. User approved continuing after Phase 0 increment 3; interpreted as approval to start **controlled read-only Phase 1 development**, not waiver of remaining physical-device, security, deployment or Phase 2 write gates. The [canonical specification](mobile-pwa-overhaul.md) is unchanged. Prior [Phase 0](mobile-pwa-overhaul-phase0.md) and [design contracts](mobile-pwa-overhaul-contracts.md) remain applicable.

## Implementation

- New isolated [web-client/homebase-reader](../../web-client/homebase-reader/README.md) React/TypeScript/Vite package with pinned direct dependencies and its own lockfile. Existing PWA package, build, auth/cache/outbox and desktop unchanged. Separate origin required; no deployment. Production build only means compiled static assets in local test environment, not production deployment.
- [protocol.ts](../../web-client/homebase-reader/src/protocol.ts) matches actual `sp/server/homebase_api.py` bootstrap connect/refresh and authenticated latest/manifest/object GET contracts. Only auth POSTs, no mutation method. HTTPS except explicit local loopback, URL identity validation, no redirect/cookie/referrer leakage, no-store fetch, bounded response streams, single-flight refresh and one retry on 401. Authentication POST necessarily updates existing server login/token metadata; “read-only” refers to vault content and head.
- Verify exact SHA-256 manifest bytes and vault/schema, entry structure and safe relative paths; preserve opaque valid files in logical map. Reject unsupported/unsafe manifest entries rather than silently drop. Exact actual desktop `kind:file,size,mtime,object_id` fields; no speculative new wire schema. Legacy root-shortcut aliases currently not normalized; noncanonical entries remain in All files (or fail on unsafe paths), further representative-vault tests pending.
- [crypto.ts](../../web-client/homebase-reader/src/crypto.ts), [crypto.worker.ts](../../web-client/homebase-reader/src/crypto.worker.ts) derive using exact Python Argon2id parameters and SPHB1 XChaCha20-Poly1305. Validate ciphertext SHA-256, length, magic and AEAD. Terminate worker on lock; passphrase stays local. Successful key check requires authenticating an actual object; empty/no checkpoint explicitly cannot verify passphrase. No write/encrypt routine in reader. Browser temporarily owns immutable JS strings and bytes; no physical memory-erasure guarantee.
- Read current snapshot, hydrate same-name .md/.txt pages sequentially, expose progress and individual failed pages, raw Markdown and local text search. [tasks.ts](../../web-client/homebase-reader/src/tasks.ts) ports tested desktop projection, including inherited metadata and current fence/punctuation limitations. No identity assignment or mutations. All-file manifest and explicit verified binary download (object URLs revoked on lock/replacement) keep media selective. Temporary 32 MiB object and manifest limit, 64 MiB aggregate plaintext hydration budget; full-text search only hydrated pages. No guaranteed all-vault coverage beyond limits.
- Lock closes session, aborts network, terminates worker and clears displayed/indexed content. No localStorage, sessionStorage or IndexedDB persistence intentionally implemented in this increment, so key/password/data not persisted by reader. Browser downloads are user-directed plaintext outside app; no persistent offline cache/remembered unlock yet.
- Source references: `sp/sync/crypto.py`, `sp/sync/engine.py:852-891`, `sp/server/homebase_api.py:526-599,777-905`, `sp/app/indexer.py:252`, `sp/server/adapters/files.py:97`. No production server modifications.

## Automated results

| Check | Result |
|---|---|
| Isolated TypeScript/Vite build | PASS, worker built separately; ~215 kB app JS and ~34 kB worker uncompressed |
| Node unit tests | 14 passed, 0 failed: transport/security/path/manifest/hash/refresh and eight actual desktop fixtures |
| Real Chromium integration using actual Python Homebase routes | 4 groups passed: wrong key rejected, authenticated cross-origin manifest/object worker decrypt & search, local task projection & exact on-demand attachment bytes, lock/no local persistence/no remote writes and same head |
| Server read-only account | Explicit fixture PUT latest rejected with 403 |
| CORS | Actual loopback cross-origin allowlist in disposable fixture; not deployed server policy |

Reproduction in reader README. Used desktop-class headless Chromium from transient npm package due missing system runtime binary; Python dependencies installed in /tmp. Test fixture synthetic data only. First browser run caught native fetch invocation error when method was called with incorrect this; fixed by binding default fetch to globalThis and reran successfully. No assertion failures in final build/tests. Existing root package npm dependency warnings occurred during initial investigation (unchanged tracked legacy files); isolated dependency install succeeded. Full desktop Qt regression and physical Android/iOS tests not run. No production server access attempted. Node mock refresh tested; actual token expiry/refresh race and revocation still need browser integration.

## Next increments / Phase 1 exit remains HOLD

1. Add per-vault encrypted IndexedDB/Dexie snapshot and object storage, authenticated manifest checkpoint and scope, restart/offline unlock with passphrase; review remembered-key user verification fallback. No plaintext cache or migrated legacy data.
2. Add dedicated offline app shell/service worker on isolated origin with cache boundaries; real offline reboot/reopen, key isolation and storage quota faults. Multi-vault connections and status/partial hydration, actual refresh expiry and revoked accounts. Efficient worker-based index/search and tree navigation; real links, safe rendering, on-demand/offline-pinned media.
3. Expand parser/manifest compatibility including legacy aliases, nested vault exclusions, unknown formats, representative existing vaults, large/partial hydration. Measure physical devices, validate actual HTTPS/CORS and deployment security (CSP, origin isolation, SW lifecycle), full desktop regression. Do not deploy over legacy PWA or expose live vault credentials until security/deployment review.
4. User review Phase 1 exit criteria before Phase 2 safe writes. Strict CAS, UUID mutation/desktop upgrade, three-way physical Markdown merge, durable write intents, recurrence/notifications/media capture remain in later authorized phases, not silently narrowed.

No production vault writes or desktop changes. No claim Phase 1 is complete.
