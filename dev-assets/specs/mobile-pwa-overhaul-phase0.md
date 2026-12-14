# Mobile PWA overhaul — Phase 0 evidence and architecture gate

Date: 2026-12-13. Baseline: `develop` f8958fefd44d4a9d30407aceda98b3ca27c305f0. Feature: `feature/mobile-pwa-overhaul`. Canonical product/technical requirements: [mobile-pwa-overhaul.md](mobile-pwa-overhaul.md). This report does not supersede scope or authorize production writes. All local tests used synthetic data/disposable vaults.

## Gate assessment: partial validation; HOLD

The direct Homebase browser client is technically plausible. Crypto wire compatibility is demonstrated in desktop Chromium and Node. Real mobile storage, device-specific remembered unlock, authenticated cross-origin Homebase deployment, merge and concurrent publication are not yet proven. No production source files, endpoint behavior, dependencies, deployments, or desktop task syntax changed. Tests are isolated under [tools/mobile-pwa-phase0](../../tools/mobile-pwa-phase0/README.md).

| Gate | Evidence | Status |
|---|---|---|
| Exact SPHB1 crypto | Five vectors each in actual Chromium and Node against current Python crypto, including empty content, UTF-8 Markdown, binary, different vault and Unicode passphrase; exact derived key, envelope, object ID; Python decrypt of JS and vice versa. Tamper/hash mismatch, wrong key, truncated header/magic reject. | PASS for vectors on tested runtimes; mobile performance/worker/security review pending |
| Remembered-unlock primitive | Non-extractable AES-GCM key + encrypted synthetic 32-byte value persisted in IndexedDB, reopened after fresh Chromium process. Raw export and wrong associated data rejected. Same-origin script can still decrypt. | Primitive PASS, security gate OPEN |
| Concurrent publication | Two clients read same real temporary Homebase head; both PUT with same expected previous ID succeed, second becomes latest. | Gap reproduced; safe CAS not implemented |
| Task identity | Actual parser returns path:line; shift/move changes ID. Proposed HTML comment marker is not recognized, priority parser strips its exclamation mark and part of marker appears in task text; existing task text rewrite drops it. | Gap reproduced |
| Markdown interoperability | Current hierarchy, inherited due/priority/tags, colon path, capture ID and day-page fixture pass. Existing tests below. No complete TS parser or semantic merge yet. | Partial |
| Deployment, storage and devices | Static source review; no actual Android/iOS or hosted Homebase deployment available in this run. | OPEN |
| User review | User must approve Phase 0 technical contracts and decide any required security tradeoffs before advancing. | OPEN |

## 1. Test results

Environment: Node 24.24.0; Python 3.12; `argon2-cffi` 25.1.0, PyNaCl 1.6.2; pytest 9.2.0; pinned `@noble/hashes` and `@noble/ciphers` 2.5.0 in isolated test package. System Chromium binary missing and Playwright download denied (HTTP 403). Obtained a runnable headless Chromium 158.0.8127.0 through the npm-distributed @sparticuz/chromium package in a temporary directory, not a project dependency. Browser test used a disposable profile on loopback. This is desktop-class headless Chromium, not an installed mobile PWA.

- `run_crypto_browser.py --node-only`: all 5 vectors pass; measured KDF roughly 0.97–1.17 s (three independent derivations). Identical key reused for repeated vectors.
- `run_crypto_browser.py` with alternate Chromium executable: all 5 vectors pass; approximately 0.79–0.92 s per independent KDF on this runner. IndexedDB wrap/reopen probe passes. Timings are exploratory, not mobile performance or UI latency targets. Synchronous KDF executed for validation only; production must run off the UI thread.
- `python -m pytest -q tools/mobile-pwa-phase0/test_baseline_contracts.py`: 3 passed. Initial test expected the entire HTML marker to survive parser display; actual legacy parser removes the '!' character, so corrected characterization to assert visible marker ID instead.
- `python -m pytest --noconftest -q tests/test_task_hierarchy.py tests/test_task_mutations.py tests/test_capture_triage.py tests/test_tasks.py tests/test_tasks_nested.py tests/test_homebase_refresh_tokens.py`: **41 passed**, 2 dependency deprecation warnings.
- `python -m pytest --noconftest -q tests/test_homebase_gc.py tests/test_homebase_local_recovery.py tests/test_homebase_image_sync.py`: **54 passed**, **6 setup errors** (one recovery manager, five image-path UI tests lacked qapp). PySide6 is not installed and repo conftest imports Qt globally; --noconftest was necessary to run pure-domain tests. No assertion failures in the 54 executed cases. Full desktop/Qt suite, API integration beyond selected tests, and full PWA build not run.
- Total existing behavioral tests passed: 95. New baseline characterization tests: 3 passed. Five vector cases in each of two JS runtimes are reported separately, not counted as pytest tests.

Reproduction instructions are in the isolated probe README. No real credentials, vault data, or keys recorded; all test vectors synthetic and generated dynamically by actual Python library.

## 2. Crypto and storage decision proposal

Noble candidate interoperates by padding Python's 13-byte BLAKE2b personalization string to the 16-byte parameter field (zero-padded exactly); Argon2id and XChaCha20-Poly1305 matched current desktop. Use exact SPHB1 envelope, deterministic object IDs and authenticated decryption; do not switch to AES-GCM for Homebase file objects. Evaluate Noble JS in a worker vs interoperable WASM Argon2/libsodium combination. Prefer the tested JS route for initial prototype if mobile measurements, package review, and memory pressure pass; WASM is an alternative if KDF latency/memory or worker bundling is unacceptable. The experiment is not a library security audit or production key implementation.

Local encrypted storage can use separate random local-storage key(s) for app records and AES-GCM with unique random nonces and authenticated scope/record identifiers, without changing Homebase's wire encryption. Proposed persisted storage scope includes authenticated server identity, vault ID, identity and schema version. Use opaque keys and encrypted values; rebuild search indexes in memory on unlock unless encrypted on-disk index design proves safe. Do not persist raw passphrase or unwrapped Homebase key, plaintext cache or plaintext searchable IndexedDB index columns. Scope and independently validate the local key and Homebase key. Use transactional IDB dirty intents; OPFS large media must have recoverable staged intents, and must never be assumed transactional with IndexedDB.

Remembered unlock alternatives:

1. Non-extractable WebCrypto key stored in IndexedDB: demonstrated convenience, but origin scripts can decrypt and browser/profile protection varies. Not by itself proof of device-bound or biometric security. Only offer after explicit threat-model acceptance and safe platform validation.
2. WebAuthn PRF or equivalent OS/user-verification-backed wrapping: evaluate on real target iOS/Android, including offline reopen, re-registration and recovery. Do not assume passkey/biometrics APIs expose a portable secret or are supported on all devices.
3. Passphrase unlock: secure fallback when a sufficiently protected remembered mechanism is unavailable, no silent downgrade.

Recommended policy: prefer a tested device/user-verification-backed mechanism where feasible. Offer remembered unlock on validated platforms according to agreed threat model; require passphrase otherwise. Lock clears decrypted state, cancels work and blocks cross-vault displays; this is not guaranteed physical memory erasure. Before any production approval, demonstrate app-level lock/unlock, offline reopen, vault isolation, browser storage inspection and draft recovery. Obtain explicit approval before adopting a convenience-only wrapper as the default.

## 3. Proposed Homebase concurrency contract

Legacy actual endpoint: `sp/server/homebase_api.py:788–820`, separate read and atomic file replacement, no expected-head validation. Atomic replace prevents torn ref file, not lost updates. Current manifest/checkpoint files contain no meaningful parent lineage in server metadata; preserve base snapshots/receipts and consider versioned parent metadata to reason about acknowledging a lost response.

**Option A:** per-vault opt-in endpoint capability with strict CAS. Retain legacy behavior on non-opted-in vaults; upgraded desktop and mobile clients use the same guarded publish path. This is recommended because older desktop clients cannot silently bypass CAS on upgraded vaults. A mismatch returns 409 with current checkpoint, no ref mutation. Missing expected previous value on a strict vault returns a distinct precondition-required error; explicit null means expected no current head. Idempotent same-head retries must validate immutable manifest/object availability and report the actual committed head. Do not claim remote acknowledgment if another head has superseded it; reconcile with actual state.

**Option B:** global breaking API upgrade requiring all desktops and servers to upgrade simultaneously. Simpler enforcement, high deployment disruption; avoid as default.

**Option C:** process lock or last-writer-wins around legacy API. Process locks cannot serialize multiple workers; even cross-process locks without expected-head compare do not reject stale clients. Reject.

Implementation contract to validate before Phase 2:
- Advertise capabilities/strict-vault mode via an authenticated version endpoint or versioned bootstrap response; deploy server then compatible desktop, then explicit strict-mode activation. Old writes rejected for strict vault with actionable upgrade error; old non-strict vault unaffected.
- Under a per-vault cross-process lock or transactional durable DB, read head, compare expected previous, validate new manifest hash/schema/vault+referenced objects and update head atomically. Verify storage semantics across deployment (single host vs shared filesystem). Failure does not publish. Keep manifest/object writes idempotent.
- Coordinate head commits, protected staging objects, base/retained checkpoints, and existing GC; inspect retention before choosing lease/lock design. A local-only mutex is insufficient. No server-side plaintext merge or task index.
- Clients store durable common base and operations; after rejected CAS refetch/rebase/three-way merge. Conflicted paths preserve local/base/remote and do not replace remote entry; unrelated safe paths can publish. Unhydrated remote references copied into outgoing manifest unchanged. Crash, lost receipt, duplicate requests, two tabs and device mismatch tested.
- Make old unguarded client rejection, concurrent stale publish, staging/GC race, read-only permission, and lost ACK explicit tests. Current baseline test asserts legacy gap intentionally until Phase 2.

## 4. Markdown, IDs, merge and promotion contract candidates

Canonical desktop page syntax and user-facing vault guide: folder-backed `Topic/Topic.md`, colon links `[:Parent:Child|Child]`, relative media links alongside owning page. Preserve legacy .txt where desktop supports it; new .md. Use actual current task parser, not secondary server adapter which has different syntax. Existing sections use `<!-- sp:capture:ID -->`.

Proposed new task marker: `<!-- sp:task:<uuid> -->`, lowercase standard UUID. Must first be protected/extracted before any priority regex or Markdown rendering; mutations must preserve marker bytes during field edits and move, remove/reassign only through defined operations (e.g. duplicate new UUID). Scope ID by vault. Legacy targets use actual parsed identity and expected base, assign UUID and intended edit atomically at first mutation. Duplicate/ambiguous legacy matches, possible concurrent assignment to same line, and copied IDs become conflicts or explicit repair; no silent bulk change. Support nested task block boundaries, attachment links and plain Markdown without wholesale reserialization. Add cross-language shared fixture suite (desktop canonical parse/rewrite, expected content, JS parse/rewrite, preserve unknown formatting), including fences, Unicode, CRLF, symbols, inherited fields and colon links. Current parser behavior needs deliberate fence/priority fixes in both clients if changing, not silently divergence.

Merge algorithm proposal: compare base/local/remote per stable logical task + field, not line; independent fields combine, same-field divergent changes conflict. Capture/quick-note append merges by stable IDs and timestamps with deterministic tie breaker. Nonoverlapping plain text changes can use a conservative diff3; ambiguous text edits, task moves, deletion vs edit or duplicate IDs require conflict resolution. Full page merge must preserve unrecognized text, comments, line endings, ordering, links, and shared attachment references. No proven semantic merge yet; create fixtures for due-date vs completion, same-field divergence, independent captures, duplicate legacy lines, promotion interrupted mid-move, and concurrent moves before claiming AC-08/09/10.

Quick notes need unique section marker analogous to capture IDs; suggested `sp:note:<uuid>`. Final grammar for boundaries, promotion and note redirect/page rename identity not yet validated. Require canonical path/ownership and reference rewriting, journal/notes/task conversion preserving IDs/provenance and media; no new proprietary content database.

## 5. Configuration, deployment and UX open contracts

- Existing local settings.db is under excluded `.stillpoint`; storing there alone cannot synchronize dashboard, pin, collection or default-capture settings. Candidate: versioned encrypted ordinary vault metadata file in explicitly reserved namespace, excluded from task/page indexing by upgraded desktop/mobile and protected from ordinary file edits. Alternative: versioned encrypted Homebase metadata object with explicit lifecycle (more server/client changes). Need confirm collision policy, older desktop behavior, cross-vault collection ownership, and whether aggregate UI settings use a designated home vault or a separate user-scoped encrypted configuration. No cleartext server task/index data.
- `sp/server/api.py` existing CORS permits `https://pwa.stillpoint.info`, loopback/LAN regex, and null origins, credentials, all methods/headers. This is static evidence only, not validation of production preflight, service worker scope, TLS, deployment proxy limits, auth/CORS or cross-origin security. Recommend scoped allowlist, no unnecessary null origins, no unrestricted credentialed origins, and real deployment tests. Inspect actual Homebase-hosted PWA setup before shipping.
- Browser selective storage: full logical manifest and Markdown hydration, distinguish absent remote-only file from local delete. Prototype durable IDB intent, quota failure, multi-tab locks, encrypted records, outbox migration and offline draft recovery with fault injection. Real mobile quota/eviction/restart and large photo/audio/video measurements required. No automatic eviction of pending content.
- Web Push not found on current tracked develop; inspect other/unpublished work if user supplies it. Do not duplicate or assume existing scheduler. Need real HTTPS/installed mobile tests and agreement on generic notification metadata.
- UX contracts already chosen in canonical spec; create actual reviewable wireframes for dashboard, tasks, journal, adaptive capture, note promotion, vault filtering, conflict UI and lock states before large UI integration. Validate capture speed and touch accessibility. No clickable prototype in this phase so far.

## 6. Remaining gate checklist and next increment

- [x] Feature branch on latest develop; canonical spec recorded.
- [x] Exact Homebase crypto feasibility in desktop browser and Node; isolated reproducible probes.
- [x] Establish existing API race, task marker gap and representative desktop Markdown behavior.
- [x] Compare CAS migration and storage alternatives; record security risks.
- [ ] Validate crypto worker and memory/latency on supported physical Android/iOS devices, including large objects and interruption.
- [ ] Agree remembered-unlock threat model; verify device-backed path or explicitly opt for documented convenience/fallback; prove encrypted app-level persistence and lock boundaries.
- [ ] Approve precise CAS protocol and version/deployment/GC design; add fault/parallel process tests before production mobile writes.
- [ ] Approve task/note/config storage contracts and cross-language parser/merge fixtures; no production UUID mutation yet.
- [ ] Validate real Homebase CORS/HTTPS and proxy/storage limits without deploying writes; check prior push work.
- [ ] Review wireframes and measurable performance targets; run full Qt regression tests in suitable environment.
- [ ] Obtain design gate approval before Phase 1.

Recommended next action: finish these Phase 0 exit criteria, starting with cross-language parser fixture design and a mobile device crypto/remembered-unlock test harness. Then proceed to read-only native Homebase access in Phase 1, never jump directly to writing. Full production write support must wait for Phase 2 safety gate.

**Decision requested:** approve the scoped strict-CAS/desktop upgrade path and remembered unlock policy above (protected device/user-verification where available; passphrase fallback, no silent downgrade), or specify changes. No new production mobile writes or deployment.

## 7. Phase 0 increment 2 — executable contract experiments

Branch and develop were verified unchanged upstream at start (feature 8d524d9, develop f8958fe). Only isolated tests and this evidence document change. The canonical specification remains unchanged. **Phase 0 gate remains HOLD.**

### Results

| Test group | Result | Scope |
|---|---:|---|
| Python reference model (`test_sync_contract.py`) | 15 passed | 8 structured merge cases, 3 selective-manifest cases, 4 publication/receipt cases |
| JS desktop task projection and UUID marker (`test-task-contract.mjs`) | 14 passed | 8 desktop-generated fixtures, 6 marker experiments |
| JS app-record encryption (`test-storage-contract.mjs`) | 5 passed | AES-GCM roundtrip, wrong scope, nonce, tamper/wrong key/version, key-holder visibility |
| Desktop fixture drift check | 8 fixtures match | Recomputed using actual `sp/app/indexer.py:252` |
| Total newly executed tests | **34 passed, 0 failed** | Not production integration or mobile tests |

Reproduction commands in [the phase 0 README](../../tools/mobile-pwa-phase0/README.md). Prior browser and desktop suite results remain in section 1; those suites were not rerun in this increment (pytest and Qt are absent in this environment). No live vaults or credentials used.

### A. Conditional publication and receipts (recommended contract)

- Use a server-serialized transactional comparison of both expected checkpoint and monotonic per-vault generation. A content ID alone permits ABA if a prior checkpoint becomes head again. For the strict protocol use a unique operation ID, candidate checkpoint, expected checkpoint + generation, and authenticated authorization; return current head/generation on conflict (proposed HTTP 409).
- Persist head, parent lineage/generation and operation receipt atomically. Same authenticated scoped operation with same parameters returns original publication receipt, even when head has since moved; changed parameters reject. A replay is not proof the content is still current. Receipt generation and current generation are distinct; reconcile latest before dropping local dirty intents. Define retention and durable recovery; reject or reconcile ambiguous/expired receipts rather than blindly republish.
- Candidate object/manifest upload precedes publication. Validate existence and format and coordinate GC before admitting new head. Serialize capability activation and writes, not just concurrent strict callers. Legacy unconditional PUT must be rejected on opted-in vaults; migrated desktop and mobile share the contract. For existing local clients do not enable strict mode until migration/recovery paths are available.
- Prototype `sync_contract.py` commits head and receipt in one SQLite transaction using `BEGIN IMMEDIATE`. Two spawned OS processes observe the same base/generation; exactly one wins, the loser receives current head. Simulated pre-commit exception rolls back head and receipt. A replay after newer publish returns original receipt, altered operation rejected. Repeated checkpoint ID with advanced generation rejects stale publisher.
- **Alternative:** retain file refs with per-vault OS locks and a durable journal covering ref/receipt atomicity, crash recovery and all worker/GC paths. Prefer SQLite metadata transaction if compatible with actual Homebase deployment and backup/restore; it avoids ad hoc cross-file atomicity. A distributed multi-instance/shared-filesystem deployment requires verifying reliable locking or using a transactional shared store. This experiment is single-host local SQLite only, not a migration or actual network/API race fix.

### B. Task identity and preservation

Actual desktop outputs are checked in `task-fixtures.json`: nested/inherited metadata, Unicode, CRLF, alternate checkboxes, URL tag exclusion, fenced examples, attachment/colon links, duplicate legacy text. JS mirrors those outputs on eight fixtures, not on arbitrary Markdown. This exposes an existing issue: desktop indexes a checkbox inside a fenced example, and strips punctuation even when it is ordinary prose. Preserve compatibility in read-only projections until the two clients deliberately fix those semantics together; do not assign new IDs inside fences/comments.

Candidate exact suffix: one ASCII-space-delimited terminal `<!-- sp:task:<lowercase UUIDv4> -->` (allow horizontal whitespace before/after; do not normalize other source bytes). Reserve the `sp:task:` namespace; malformed, multiple or nonterminal marker on a task is an explicit error, not a legacy task eligible for reassignment. The probe removes the suffix before interpreting priority and text, and keeps stable UUID for moves, edits and nesting. Duplicate IDs within a page reject; a separate complete-scope reference model rejects duplicate logical IDs. Actual vault-wide index and lazy assignment need guarded base source revisions and complete scope. No persisted mutation or serializer yet; cross-page moves, unknown metadata, arbitrary Markdown/fences, copy/paste, undo, legacy same-line concurrent UUID assignment and mixed-version desktop writers remain open. Do not deploy UUIDs on writable vaults with legacy clients that can strip them.

### C. Merge and selective storage

The reference model distinguishes actual changes from derived/inherited values. Merge explicit logical fields independently (status versus due, rename/move versus text), preserve unknown fields, and treat independent captures as distinct ID additions. Same field disagreement, delete/edit, divergent moves and duplicate IDs produce conflicts; retain originals, do not omit them from persisted candidate state. The model returns merged nonconflicted records and separate conflict versions, not a serializable page. It deliberately does not merge two different additions with the same new ID. A successful logical move does not prove correct physical file/attachment or link rebasing. Full Markdown diff3, page/multi-file application, journals, promotion, ownership and interruption recovery still required.

Selective-manifest model starts from full remote manifest and applies only explicit local dirty intents against base. Never derive deletion from unhydrated/evicted bytes. Remote-only media and unknown files remain referenced. Delete/edit retains remote reference and records conflict; caller must retain base/local intent. No automatic conflict publication is implemented.

### D. Encrypted app records

A separate nonextractable AES-256-GCM key and random 96-bit nonce model scopes authenticated data to a versioned domain and canonical opaque server/account/vault/kind/record identifiers. Wrong scope, key or ciphertext fails closed. Do not change SPHB1. The sample contains no plaintext body persisted in envelope fields. Scope values are external authenticated context, not a proposal to store sensitive page paths in cleartext. Same-origin code with key access still decrypts; nonce sample test is not statistical proof of uniqueness or an audit. Production needs bounded key usage/rotation, actual encrypted IDB/OPFS durable intent testing, lock/reload and XSS threat review, worker isolation, quota and physical-device testing. Browser persistence and remembered unlock remain open beyond prior Chromium primitive.

### E. Remaining decisions before Phase 1

1. Approve strict CAS with generation, receipt, and legacy-client capability gate; choose storage migration only after inspecting deployment topology/GC and backup compatibility.
2. Keep Markdown UUID marker candidate; coordinate desktop task parser and mutation updates before writing. Finalize quick note/reminder/recurrence representation, reserved encrypted configuration metadata and page identity.
3. Remembered unlock requires explicit security choice: protected user/device verification when available, otherwise passphrase fallback; no silent downgrade to browser-profile trust. An explicit convenience opt-in is an alternative with same-origin risk.
4. Complete browser durable outbox/IDB/OPFS and lock tests, real Android/iOS validation, deployment checks, full desktop regression and UX wireframes/performance targets; check existing push work.

No production API, sync client, UI, desktop behavior, or configuration changed. No production mobile writes enabled. Next increment: concrete UX wireframes and storage/metadata contracts plus physical-device/deployment test plan, then design review; no Phase 1 or later without gate approval.

## 8. Phase 0 increment 3 — UX, configuration, durable local intent

Base remains develop f8958fe, feature start 8ddb224. Canonical spec unmodified; additional proposals in [design contracts](mobile-pwa-overhaul-contracts.md). **Phase 0 gate HOLD.** No production application or sync writes changed.

- Standalone [mobile wireframe preview](../../tools/mobile-pwa-phase0/ux/preview.webp) and interactive HTML/JS/CSS under the isolated phase-0 tools. Synthetic Home, scoped tasks, journal timeline/tasks/page, vault, quick notes, adaptive capture, search/settings, dashboard controls and promotion. Media, lock and saved state are simulated; full feature scope is deliberately not claimed. No real data, permissions, network, encrypted app state or production bundle integration.
- Actual desktop-class Chromium run (390 × 844 viewport, temporary profile; npm-distributed Chromium in /tmp only) passed six test groups: task completion projection; capture resume/classify/promote; vault filtering/lock/journal/dashboard; atomic encrypted IndexedDB draft/outbox rollback; two-tab guarded revision with stale ack retained; fresh process reopening draft/intent/receipt, matching ack clears intent. Initial run caught nav accessible-name mismatch; fixed with explicit accessible labels, reran successfully. Screenshot review adjusted Home default ordering so quick notes are visible sooner and reset scroll on navigation. This is not mobile Safari/Android or a power-loss simulation.
- Metadata: 3 new Python tests pass against actual source: candidate root JSON is synced but not indexable as a page; bounded note comments produce no phantom tasks in ordinary text fixture; existing capture ID preserved. Install synthetic test dependencies in temporary path if missing. Existing 15 sync-contract tests and 19 JS tests passed again; 8 generated desktop fixtures match. Full Qt and physical device tests not run.
- Candidate config path exact `.stillpoint-mobile-v1.json`, private owner vault for aggregate config (alternate device-local if none), schema/version/collision and old-client gates. Proposed note/page identity and reminder/recurrence rules, with interoperability and full parser coverage still needed. Current root JSON proof does not establish invisibility in all desktop UI. Do not modify canonical spec without approval.
- Browser intent model uses simplified encrypted record + one pending intent, local revision guard and receipts; no production multi-operation graph, actual quota enforcement, OPFS or WebAuthn PRF. Same-origin convenience key persists in disposable IDB and is not secure device protection. Pending encrypted data should survive app lock, no silent destination fallback.

Remaining gate: actual Android/iOS, deployed staging CORS/HTTPS/proxy, push implementation/device tests, worker memory and quota, production security and metadata review, full Qt regression, precise approved design contracts and visual review. Physical-device/deployment execution plan and proposed performance goals recorded in the design contracts. No Phase 1 transition or production writes authorized by these experiments.
