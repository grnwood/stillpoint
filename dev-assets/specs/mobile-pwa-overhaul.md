# StillPoint Mobile PWA Overhaul — Product and Technical Specification

**Status:** Design agreement consolidated; implementation not yet authorized by this document alone.
**Date:** 2026-12-13
**Repository:** `grnwood/stillpoint`
**Target branch:** `feature/mobile-pwa-overhaul` (proposed; use a fresh branch from current `develop` when implementation is authorized)
**Reviewed baseline:** `develop`, commit `f8958fefd44d4a9d30407aceda98b3ca27c305f0` (v1.8.3, 2026-12-12).
**Intended audience:** Codex and StillPoint maintainers.

## 1. Mission and scope

Transform the existing React/TypeScript mobile PWA from a primarily REST-connected page editor into a fast, private, local-first productivity companion, with frictionless capture and card-based notes, action-oriented tasks, daily journaling, and connected vault knowledge. Use the functional strengths of Google Keep and Todoist as inspiration, not their visual interfaces or proprietary data formats.

**Desktop: think, write, analyze, organize and create. Mobile: capture, remember, retrieve and act. One knowledge system, synchronized through Homebase. Data parity, not feature parity.**

### Essential outcomes

- A usable mobile application even when Homebase or the desktop is unavailable, for previously synchronized content and new local captures.
- A cross-vault task manager with Inbox, Today, Upcoming, All, Completed, and smart collections.
- A configurable dashboard combining task awareness with pinned, recent, and quick-note cards.
- A hybrid journal and hybrid Markdown editor.
- Adaptive capture of text, photos, audio, video, files, and page relationships into tasks, notes, or journals.
- Direct encrypted Homebase sync and conflict-safe interoperability with desktop StillPoint.
- The existing Markdown vault remains the system of record. Indexes and caches are derived; no parallel authoritative task or notes store.

### Explicit non-goals

- Reproduce the desktop UI, specialized editor suite, terminal, or advanced agent orchestration on mobile.
- Replace Markdown with a proprietary document format or require a plaintext Remote Vault/gateway.
- Replace the Homebase cryptographic protocol or migrate every existing task merely to assign an ID.
- Clone Google Keep or Todoist visually.
- Guarantee uninterrupted background recording, background upload, or punctual push delivery on every browser/OS.
- Build native iOS/Android applications as a prerequisite. Native wrappers may be reconsidered only after documented PWA limitations and user approval.

Backlinks are high priority after core flows. AI capture triage/transcription, diagram rendering, mind maps and specialized attachment viewers are future enhancements; preserve their underlying data without destructive conversion.

## 2. Confirmed design decisions

These summarize the approved conversation. Technical implementation details marked proposed or requiring validation below are not additional product approvals.

| Decision | Approved direction |
|---|---|
| Architecture | Browser-native Homebase client is the recommended target; no plaintext vault service dependency for normal mobile workflows. |
| Canonical data | Markdown files and vault attachments; derived local indexes. |
| Task identity | Persistent UUIDs, assigned lazily. |
| Capture destinations | Hybrid: journal-first thoughts, task inbox for actionable tasks, lightweight quick notes; override per capture. |
| Local storage security | Encrypt persisted vault content with remembered unlock; device/browser limitations explicitly tested. |
| Sync coverage | Intelligent sync: all Markdown and vault structure, attachments on demand, offline pinning. |
| Conflicts | Intelligent three-way merge with visible recovery for genuine conflicts. |
| Multi-vault UX | Unified views across unlocked vaults with persistent filters; each vault independently secured/synchronized. |
| Projects | Smart collections using saved filters, not separate project entities. |
| Journal | Hybrid timeline / tasks / full-page views. |
| Page editor | Hybrid interactive rendered view plus dedicated Markdown editing. |
| Reminders | Hybrid Homebase Web Push scheduling plus local in-app awareness, privacy-preserving registrations. |
| Capture | Adaptive capture: capture immediately or select a shortcut, classify/route before saving or later. |
| Quick notes | Lightweight identifiable sections with promotion to standalone pages or other canonical destinations. |
| Landing | Configurable dashboard; configurable startup screen. |
| Scope | Data parity, not feature parity. |

The approved branch name supersedes the earlier proposed `feature/mobile-productivity`.

## 3. Repository findings and reuse

All links below are pinned to the reviewed commit. Re-inspect current HEAD before implementation, including repository AGENTS.md, relevant tests, and merged changes. Static review only: no devices or builds were exercised.

| Existing source | Findings / reuse |
|---|---|
| [`web-client/src/pages/HomePage.tsx`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/web-client/src/pages/HomePage.tsx) | Large monolithic React component with Markdown rendering/editing, recent pages, search, wiki links, camera/image downscaling, audio MediaRecorder and playback. Extract reusable presentation and capture components. Existing uploads require active page; recording names hard-code `.webm` even when codec differs. Creation uses legacy `.txt`; canonical pages now use `.md`. |
| [`web-client/src/lib/api.ts`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/web-client/src/lib/api.ts) | Traditional plaintext vault REST API, not direct Homebase. `getTasks` expects `tasks` while endpoint returns `items`. Existing tokens and password-hash handling need a security review; do not log credential fragments. |
| [`web-client/src/lib/db.ts`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/web-client/src/lib/db.ts), [`sync.ts`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/web-client/src/lib/sync.ts) | Dexie pages/tree/tasks/outbox foundation, separate from editor localStorage cache. Outbox drops failed items after retry exhaustion; pull cursor advances despite individual fetch failures. Replace unsafe flow; do not migrate it blindly. |
| [`HomePage.tsx` 653–855](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/web-client/src/pages/HomePage.tsx#L653-L855) | Editor saves direct to server, can refresh revision immediately before writing rather than validate the actual edit base; path-only plaintext cache risks cross-vault collisions and stale content. |
| [`App.tsx`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/web-client/src/App.tsx), [`AuthContext.tsx`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/web-client/src/contexts/AuthContext.tsx), [`vite.config.ts`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/web-client/vite.config.ts) | Existing auth bootstrap is online-dependent; sync lifecycle and service worker cache isolation need review. Reuse PWA shell/installability, not unsafe caching or auth assumptions. |
| [`sp/app/indexer.py` 252–323](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/app/indexer.py#L252-L323) | Canonical desktop parser supports checkbox syntax and symbols, start/due, tags, priority, hierarchy and inherited fields. Identity currently `path:line`. Secondary parser in `sp/server/adapters/tasks.py` differs; use actual canonical behavior and shared fixtures. |
| [`sp/app/task_mutations.py`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/app/task_mutations.py), [`sp/server/api.py` 5007–5236](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/server/api.py#L5007-L5236) | Existing task edits, target guards, notes, moves, undo and triage behavior provide reference semantics. Native Homebase PWA must implement local equivalents, not depend on remote plaintext task API. |
| [`sp/server/adapters/files.py` 279–302](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/server/adapters/files.py#L279-L302), [`sp/app/quickcapture_common.py`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/app/quickcapture_common.py), [`sp/app/capture_triage.py`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/app/capture_triage.py) | Standard dated journal layout, capture sections and IDs (`<!-- sp:capture:ID -->`), editable inbox triage. Reuse conventions. |
| [`sp/server/api.py`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/server/api.py) | `/recent` means recently modified, not viewed. `page_views` and `/api/files/activity` track viewed/edited/created activity. `/api/vault/tree`, `/files/attach`, `/api/file/write` exist for legacy REST. |
| [`sp/sync/crypto.py`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/sync/crypto.py), [`sp/sync/homebase_client.py`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/sync/homebase_client.py) | Argon2id, deterministic keyed BLAKE2b nonce, XChaCha20-Poly1305, SPHB1 envelope and SHA-256 ciphertext object IDs; HTTP object/manifest/latest protocol. Exact interoperability required. |
| [`sp/sync/engine.py`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/sync/engine.py), [`sp/sync/local_fs.py`](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/sync/local_fs.py), `sp/sync/recovery.py` | File/object scanning, manifest mapping, known object IDs, conflict copies, recovery; binary files already supported. Local metadata dir excluded, so synchronized app metadata needs an explicitly agreed location/protocol. |
| [`sp/server/homebase_api.py` 788–820](https://github.com/grnwood/stillpoint/blob/f8958fefd44d4a9d30407aceda98b3ca27c305f0/sp/server/homebase_api.py#L788-L820) | Head publication currently lacks enforced expected-head check; race possible. Manifest upload stores plaintext JSON with paths/sizes/mtime; file contents are encrypted, not all metadata. Object API consumes full byte bodies. |

No VAPID, PushManager or Web Push implementation was located in the reviewed `develop` snapshot. Check newer branches/workspaces before duplicating any unpublished implementation. Historical `feature/pwa-app` was not the latest branch.

## 4. Product design

### 4.1 Navigation and dashboard

Use thumb-friendly responsive navigation: Home, Tasks, Journal, Vault, and a persistent global Capture action; an expanded note-card view is reachable from Home. Global search and settings/vault filter are accessible without obscuring content. All controls accessible by touch, keyboard and assistive technology; preserve safe areas, readable text and contrast, light/dark/system themes. Prefer StillPoint's own identity and blue accents; avoid copying competitor interfaces.

Configurable dashboard sections: Today, Overdue, Inbox, today's journal, pinned pages, quick notes, recently viewed, recently edited, recently created (where tracked), smart collections. Reorder, show/hide, choose compact/card density. Startup options: dashboard, Today, task inbox, journal, notes, last screen. Make empty states meaningful and distinguish locked, not hydrated, offline, and genuinely empty states. Display compact sync status, drill-in pending/conflicts/errors.

### 4.2 Tasks and smart collections

- Inbox, Today, Upcoming, All, Completed; show overdue separately and no-date tasks in appropriate views. Keep start date distinct from due date and reminder.
- Create, complete/uncomplete, edit, delete, undo where safe, reschedule, change priority and tags, add notes/subtasks/media, move task, open source page or related page. Support existing inherited properties and actionable logic. Do not silently overwrite inherited values when only editing an unrelated field.
- A task's containing Markdown block is canonical; one task may be surfaced in many views. Attachment links and task notes are part of that block. Show vault/page context and media counts. Parent tasks retain subtree semantics; moving a task must preserve children, notes and references.
- Smart collections are saved query definitions, not new project entities or copies of tasks. Filters: vaults, folders/pages, tags, priority, status, dates, text, media presence/type; document Boolean AND/OR semantics, date windows, ordering and timezone. Support create/edit/delete/pin and preserve collection settings across devices through encrypted metadata. Cross-vault definitions must not leak locked-vault information; resolve storage/ownership of cross-vault definitions in Phase 0.
- Recurrence and reminders are later increments: distinguish completion of one occurrence from editing a series, define recurrence grammar, calendar/timezone, occurrence IDs and idempotent creation. No speculative recurrence syntax until compatibility is approved.

### 4.3 Journal and quick capture

Existing canonical page layout `Journal/YYYY/MM/DD/DD.md`; retain templates and configured quick-capture section conventions. Derive the journal date from selected local date/timezone at capture creation, not a delayed server clock. Three views: Timeline (captures/reflections/media), Tasks (source day tasks), Page (full Markdown). Let users choose date via calendar, add entries to any day, play media, and optionally overlay existing app activity without automatically writing every activity into the document. Timeline must handle arbitrary handwritten Markdown with a full-page fallback; never silently omit text.

Adaptive capture: global `+` opens immediately usable composer; shortcuts task/photo/audio/video/note; text plus multiple simultaneous media attachments; optional due/start/priority/tags/links, destination vault/page, and classification. Default thought → journal, task → dedicated persistent task inbox, note → Quick Notes; unlabeled media → journal. Configurable per vault, override per item. A selected journal date or contextual task/page can override generic defaults. Draft must survive reload/disconnect; classify later. Support share target only on supported platforms; offer file picker/copy fallback. No camera/mic permissions until clear user action.

Default new vault convention (not forced on existing vaults): `Inbox/Inbox.md` for tasks, `Quick Notes/Quick Notes.md` for lightweight notes. Resolve actual paths using existing conventions and per-vault settings. Never rewrite or create duplicates of existing configured destinations. Use real source Markdown and preserve triage markers for journal captures.

### 4.4 Notes and promotion

Render pinned, recent, and quick notes as cards with meaningful excerpt/checklist/media preview, source vault, title and access/edit time as appropriate. Open an actual note/page; no independent sticky-note database. Recent viewed history is initially device-local, distinctly separate from edited history. Pinning and durable note metadata sync via encrypted file/config data, not plaintext Homebase metadata.

Lightweight notes initially live as individually identified sections in a configured Quick Notes page; propose a comment marker `<!-- sp:note:<uuid> -->` and validate with desktop rendering/parsing before finalizing. They can be promoted to a standalone page, converted to a task or journal entry, appended to an existing page, or archived. Preserve identity/provenance, content, media and links. Move, do not duplicate, canonical content; do not delete source until destination and needed references are committed atomically locally. Preserve relative path semantics by moving or rewriting owned attachments/links safely; shared attachments must not be removed. A note ID can map to the new page or maintained redirect metadata as needed. Define archive as retained data, not deletion.

### 4.5 Page view, vault and search

Interactive Markdown rendered view default: checkboxes, wiki links, source tasks, images/audio/video, attachment metadata and copy/share. Dedicated raw Markdown editor with formatting tools; preserve unknown Markdown, comments, code fences, whitespace and existing link conventions. Do not round-trip through lossy HTML serialization. Reuse canonical `.md` page names and same-name directory layout; legacy `.txt` compatibility and canonicalization must follow desktop. Validate real stored link syntax (`[target|label]`, colon links, Markdown links, and any supported wiki forms) against desktop fixtures, rather than assume `[[...]]` is canonical storage.

Folder drilldown, breadcrumbs, search by title and full Markdown text, page selection for capture relationships, new page, vault switching. Cross-vault Home/Tasks/Search default to all unlocked connected vaults with persistent user filters. Journal is scoped to one selected vault. Vault browser scoped to individual vault. Show origin for each item. Never resolve ambiguous links across vaults by guessing. Do not reveal locked-vault decrypted text, indexes, pins or previews in aggregate views. Default capture vault and fallback must be explicit; no silent save into wrong vault.

## 5. Architecture and module boundaries

```mermaid
flowchart TD
  UI[Mobile productivity UI] --> D[Vault domain services]
  D --> S[Encrypted browser vault store]
  D --> I[Local indexes while unlocked]
  S --> O[Durable pending operations]
  O --> H[Homebase sync engine]
  H --> C[Compatible crypto worker]
  H --> A[Authenticated Homebase object API]
  A <--> DS[Desktop Homebase client]
  SW[Service worker] --> P[App shell and private push handling]
  D --> R[Reminder registration]
  R --> A
```

Retain React/TypeScript/Vite/Dexie. Refactor by feature (dashboard, tasks, journal, notes, capture, vault, settings) and shared UI components (editor, media, navigation). Separate domain operations from storage and transport. Define platform-neutral logical vault path/file abstractions; make index/parser and merge logic pure and fixture-tested wherever practical. Use existing Python desktop as behavioral reference; evaluate shared WASM or a small TypeScript port based on measured compatibility rather than blindly port the entire large desktop engine. All writes go through one durable vault mutation service, not React components or two independent caches.

Homebase native flow uses `/v1/homebase/bootstrap/connect`, `/bootstrap/refresh` and per-vault authenticated `/latest`, `/manifests/{id}`, `/objects/{id}` (GET/PUT/HEAD where supported). Verify CORS, HTTPS, static PWA/worker deployment, URL/origin trust, new auth contract and read/write permissions. No operation requiring server-side decryption or a running desktop for normal mobile use. Keep legacy REST mode only if separately justified and compatibility requirements are agreed; do not extend it as the new primary architecture.

## 6. Local-first storage and security

Use IndexedDB (Dexie) for encrypted records, transactionally managed logical references and outbox. Evaluate OPFS for large binary payloads with a fallback to IndexedDB blobs; if storage spans systems, use staged transaction intents and crash recovery, never claim cross-store atomic transactions that do not exist. Suggested per-vault store namespace comprises server identity + vault ID + user/device scope where relevant. Data classes:

- Vault connection and versioned encrypted key wrapping metadata; auth tokens kept separate.
- Manifest/base checkpoint and remote object locators; distinguish clean, dirty, unhydrated, tombstone, conflicted.
- Encrypted page versions and media bytes; verify object hashes/authenticated encryption before exposing data.
- Encrypted task/search/tag/link indexes at rest OR encrypted underlying data with indexes rebuilt in memory while unlocked (avoid cleartext IndexedDB index keys containing sensitive terms or paths).
- Encrypted pending operations, base snapshots, conflict copies, media staging, capture drafts and durable commit receipts.
- Device settings, history, quota state; do not persist sensitive plaintext derived metadata.

Remembered unlock: initial vault passphrase unlocks Homebase key on device. Prefer audited wrapping/key mechanisms and OS-/browser-protected storage where actually available, test supported WebAuthn/PRF or non-extractable WebCrypto approaches as appropriate, and document what origin scripts can access. Do not store passphrase or raw long-lived key in localStorage. Browser-only protection cannot guarantee resistance to malicious scripts/origin takeover or local device compromise. If no suitably protected remembered unlock is available, fall back to passphrase unlock with clear messaging; do not silently downgrade encryption. Biometric unlocking optional, not promised. Support manual lock, configurable auto-lock, remembered unlock revocation, offline unlock and explicit forget-device. Lock clears keys and decrypted indexes/caches from application/worker memory as far as practical; cancel/contain in-flight work, hide previews, prevent decrypted notification payloads. Browser cleanup cannot guarantee physical memory erasure. Server credential refresh must not discard local unsynced edits or require online auth merely to unlock an existing local vault.

Threat model: malicious untrusted Markdown/links/attachments, XSS, credential leakage, shared device, browser storage eviction, compromise of hosting origin. Sanitize HTML, constrain URL schemes, CSP and dependencies, avoid third-party scripts with vault access, no plaintext content in logs/telemetry/service-worker caches, revoke object URLs. Never send vault key or passphrase to Homebase. Authentication password is a different credential. File contents encrypted under existing Homebase protocol; acknowledge plaintext manifest paths/sizes/times and ciphertext equality leakage. Local encrypted metadata must not inadvertently create additional Homebase plaintext disclosure. Test read-only and revoked users, lock/unlock during recording and synchronization. Distinguish local pending data from server acknowledgment and provide safe export/recovery before clearing site data or removing vault.

## 7. Homebase protocol compatibility and consistency

### 7.1 Cryptography and object interchange

Implement exact format from `sp/sync/crypto.py`, not an alternative chosen for browser convenience. Key derivation: Argon2id, salt SHA-256 of UTF-8 `stillpoint-homebase:<vault_id>` truncated to 16 bytes, time cost 3, memory cost 65536 KiB, parallelism 1, output 32 bytes. Nonce: keyed BLAKE2b of plaintext, digest 24 bytes, personalization `sphb-nonce-v1` exactly matching Python semantics. Encrypt with XChaCha20-Poly1305, no AAD in v1, envelope `SPHB1 || nonce || ciphertext+tag`; SHA-256 envelope determines object ID. Verify bytes against pinned Python implementation; use audited libraries, workers and resource measurement on phones. No custom cryptographic primitives. Key verification must not publish files encrypted with a wrong passphrase; demonstrate decrypt of existing trusted object/checkpoint where available and design explicit empty-vault initialization. Test corrupted envelopes, wrong keys, hash mismatch and cross-vault isolation. Preserve existing desktop compatibility and make changes to protocol explicitly versioned.

### 7.2 Intelligent selective sync

Always maintain full logical manifest and synchronize Markdown text when practical, so task/search/link indexes are complete once hydration finishes. Attachments/blobs remotely referenced but not fetched are not deletions. Fetch on demand, offline-pin pages/folders and owned/referenced attachments as defined by UI, generate/cache previews locally subject to encryption. Cache eviction never emits deletion/tombstones. Never garbage-collect unsynced local captures, base snapshots needed for merge, or conflict versions. When storage pressure prevents saving, show explicit failure and recovery/export rather than pretend success. Preserve raw unknown files/attachments and remote entries even if mobile cannot render them; no accidental write or deletion from partial hydration. Actual browser quota and eviction risks must be surfaced; request persistent storage where supported, but avoid promising it is guaranteed.

### 7.3 Safe publish and convergence

Existing `PUT /latest` is unconditional. Before enabling mobile writes, introduce an atomic compare-and-swap (CAS) head update with expected previous checkpoint, immutable manifest validation and explicit rejection (409/412) on mismatch. Exact API versioning, per-vault locking/atomicity across deployed workers/processes and transition from old desktop clients are implementation gates. Old unconditional publishers must not bypass the concurrency guarantee for a mobile-enabled vault: coordinate server and supported desktop upgrade, protocol capability negotiation or reject unsafe writes after scoped opt-in. Do not silently break older non-mobile vaults. Confirm references to uploaded objects are valid before publication and coordinate with existing GC/retention so staged objects/base snapshots are not removed while needed.

Sync triggers: startup/unlock, foreground/resume, reconnect, manual sync, local commits and bounded polling while foreground. Serialize push/pull per vault and coordinate multiple browser tabs. Do not rely on background sync availability. Backoff with jitter; durable failure states and explicit retry. Cancellation/lock must preserve durable data.

1. Load last acknowledged base checkpoint and current remote head; hydrate changed needed files with hash/AEAD verification; preserve outstanding data on failure.
2. Build local dirty state from durable operations, not a partial filesystem scan. Three-way reconcile base/local/remote; preserve remote unhydrated references.
3. Stage and encrypt changed files, upload objects idempotently, upload manifest; keep base/intent until publication is confirmed.
4. CAS expected remote head → new head; on conflict refetch/reconcile/retry, never replace blindly. If response lost, read head/manifest and reconcile idempotently.
5. Only mark operations synced once their resulting content is verifiably included in acknowledged lineage/state. Persist cursor/base updates and receipts atomically; do not move past failed downloads without durable pending hydration state.

### 7.4 Three-way merge and conflicts

Base = version both sides diverged from; local/remote parsed versions. Apply compatible path/file changes, Markdown edits and structured edits; stable UUID supports semantic merging of independently edited fields. Combine completion vs due-date change, distinct fields, separate tasks, independent journal captures and separately added attachments. Same field changed differently, overlapping prose, delete-vs-edit, ambiguous moves, duplicated IDs and incompatible attachment edits become explicit conflicts. Use conservative text diff/merge for other Markdown. No last-write-wins by timestamp; never interpret clock skew as authority. Preserve both versions and base, show conflict center with local/remote/merged choices, revalidate latest head when resolving and keep unrelated work syncable without overwriting conflicted data. Recovery behavior must interoperate with existing desktop conflict handling; test desktop/mobile and two mobiles. Concurrent task moves across pages need coordinated multi-file operations/ID matching; prefer flagging ambiguous changes rather than duplicate or delete task. Preserve existing exclusions for nested vaults, `.stillpoint`, AGENTS.md and conflict artifacts unless deliberately versioned.

## 8. Persistent identifiers and Markdown contracts

Task identities must be independent of line number, text, or page path. Proposed wire/storage syntax (confirm against fixtures and editor support):

```markdown
- [ ] Repair kitchen tile !! @home <2026-12-19 <!-- sp:task:550e8400-e29b-41d4-a716-446655440000 -->
    Inspect tile near the refrigerator.
    ![](kitchen-tile.jpg)
    [Voice note](repair-notes.m4a)
```

Use standard randomly generated UUIDs. Preserve ID across changes, moves, completion/uncompletion, and re-indexing; new task or user duplication gets a fresh UUID. Fully qualify local lookup by vault + task ID. Parser strips marker from displayed text; Markdown editor/serializer, task mutation tools, conversion, copy/paste, indent, and undo must preserve correct semantics. Existing tasks without IDs remain usable with guarded legacy path/line/text/status/source revision locators while being assigned IDs only at creation or first task-management mutation. Assign ID and requested edit as one canonical mutation. If concurrently assigning IDs to the same legacy line, reconcile conservatively using common base; ambiguous match is a conflict, not duplication or automatic ID adoption. Duplicate IDs already present after external edits are detected and repaired with user-safe semantics, not silently conflated. Exclude comments/code examples/fenced content consistent with canonical parser or explicitly improve desktop/mobile together. Preserve unknown annotations and raw text when modifying known fields. Use shared parser/serializer fixtures generated from desktop behavior; document exact marker grammar before implementing. No bulk task migration.

Reuse `sp:capture` IDs and capture section conventions. Proposed `sp:note` IDs are analogous. Validate notes/task block boundaries, nested notes and child task relationships. The representation for reminder/recurrence metadata, collection/pin/dashboard sync, note redirects, and page identity on rename must be determined in Phase 0 with backwards-compatible examples and regression coverage. Do not assume `.stillpoint/settings.db` will sync: existing Homebase excludes `.stillpoint`. If synchronized settings are stored as encrypted ordinary vault files, reserve a boundary-aware path, avoid collisions with user pages, prevent indexing as knowledge/tasks, preserve older clients, and define ownership, schema evolution and cross-vault reference policy. Do not introduce a new server-readable task database.

## 9. Capture media and attachment durability

Reuse existing image downscaling, MediaRecorder, audio playback and attachment-link code where correct, extracting from `HomePage.tsx`. New camera/video via supported browser capture APIs, fallback file picker; microphone capture with feature and MIME detection. HTTPS, permission denial, no device/media API, interruption, audio focus, locked screen, app suspension and unexpected process termination are expected paths. Provide visible recording duration, pause/resume where supported, stop, preview, delete/retake, and cancel. Do not promise true background recording. Correct extension to actual validated MIME/container; retain original where sensible and check desktop playback/link compatibility. Handle malicious or malformed media safely.

Capture session generates stable capture/draft ID, timestamps and selected target; media blobs stored durably (encrypted) as early as feasible, with explicit status for in-progress recordings. Use bounded recording sizes/quality and warn before exceeding capacity. Establish size limits and target photo/audio/video durations after measuring devices, proxy/server and encryption memory. At save, stage media and Markdown mutation together and commit with recoverable intent. A capture can be reported as saved locally only after all required bytes and references are durable. Upload binary objects before publishing referencing page/manifest; no broken links in published content. Idempotent retries, unique collision-safe filenames, correct relative links, cancellation and orphan cleanup only when references are proven absent. Promotion/move preserves ownership, shared attachments, references and preview state. Support selective fetch, encrypted cached media, playback via temporary decrypted blob URLs, revoke on close/lock. Test actual codec playback both mobile/desktop. Existing object format is whole-file; large resumable transfers/chunk format deferred unless measurement proves needed, then separate versioned design (not incompatible ad hoc segmentation).

## 10. Reminders and Web Push

Hybrid: app computes reminders locally from decrypted tasks and uses Homebase scheduling of minimal metadata for push. In-app due/overdue and reminders work when local data is available; push is best-effort, independent of foreground page. Reminder due timestamp distinct from start/due dates. Per-vault/device subscription and reminder registration with authenticated permissions; opaque identifier, notification UTC time, necessary subscription/device reference and minimal delivery state only. Do not send task title, notes, source path, plaintext task ID or encryption key. Explicit opt-in for metadata disclosure, generic notification by default (including lock screen), app unlock before revealing sensitive task. Register/update/cancel atomically or idempotently via local pending operations; finish/snooze/reschedule/recurrence update delivery state and tolerate races/stale pushes. Decide multi-device deduplication, device removal, offline completion eventual cancellation, expired subscriptions, retries and retention. Push subscription secrets and VAPID private key are server-side protected; no secrets in logs or frontend. Service worker handles subscription events as supported and notification click routes via opaque ID after authentication/unlock. No hard guarantee delivery or exact timing; test installed iOS/Android, permission denied/revoked, closed/background app, notification deep links, and generic no-leak behavior. If external unpublished VAPID work exists, re-audit and reuse rather than implement parallel scheduler.

## 11. Failure and usability requirements

- Each status clearly distinguishes **Saved locally**, **Syncing/Pending**, **Synced**, **Conflicted**, and **Needs attention**. Never claim server save before acknowledgment. Offline or pending captures visible and editable.
- App reload/update, browser termination during recording/composition, OS suspension, intermittent networks, token expiry or refresh failure, partial download, bad crypto, quota exceeded, failed uploads, API errors, lock and switching vaults must not silently lose data. Recordings interrupted before media bytes are durably available may be incomplete; disclose recovery state.
- Preserve unsupported files and arbitrary Markdown content exactly unless the user explicitly changes them. Unhydrated remote content must not be reported as searchable or locally available. Mark search/task index completeness during initial sync.
- Sign-out/forget-device/uninstall or browser storage clear cannot guarantee recovery of never-uploaded data. Warn and offer synchronize/export before destructive local clearing. Never mix users/vaults sharing a path or same server. Offer retry/copy/export for failures and conflict details.
- UI actions provide accessible labels, loading/disabled/error feedback, clear confirmation for destructive operations; test small phone, tablet, Android/iOS installed PWA, dark mode, on-screen keyboard and connectivity changes. Use safe data fixtures, no real private vault contents in test logs.

## 12. Implementation plan and checkpoints

All implementation begins only on user authorization. Use small reviewable commits and retain existing desktop behavior. Reinspect current `develop`; verify clean status, latest remote branch, repository instructions and existing work. Use `feature/mobile-pwa-overhaul` from trusted current `develop` (if already exists inspect, do not overwrite). Do not create unrelated branches or automatically merge. Add this canonical spec to project docs after approval (suggest `dev-assets/specs/mobile-pwa-overhaul.md`, confirm repo convention). Record ADRs/proofs and test results in repo. Before each phase, inventory reusable code and tests, identify dependencies, and report any genuine blockers rather than narrow scope silently.

| Phase | Deliverable | Exit gate |
|---|---|---|
| 0 — Feasibility and contracts | Reconfirm repo/current push work, browser crypto proof, protocol compatibility, storage/lock threat model, canonical task/capture/note formats, UX wireframes and sync/merge design. Test CORS/HTTPS and memory/quota on supported device matrix. | Exact Python↔browser vectors pass; agreed protocol and metadata contracts; documented secure remembered-unlock fallback; design review approves selected implementation. No production writes. |
| 1 — Read-only Homebase foundation | Native auth/connect/refresh; encrypted per-vault store; app shell/offline unlock; manifest, Markdown hydration, on-demand attachments; local indexes and tree; status UI. | Desktop fixture vault loads identically, locked data stays protected, offline reopen/search/task index works for hydrated content; no accidental publication. |
| 2 — Safe writes and identities | Durable outbox/commit intents, CAS API plus desktop migration/capability gate, three-way merge/conflict recovery, lazy task IDs and cross-platform canonical parser fixtures, fault injection. | Concurrent publication and edits converge or preserve explicit conflicts; no silent loss under retries, offline or partial hydration; desktop compatibility tests pass. Do not enable production mobile writes before this gate. |
| 3 — Productivity shell and text capture | Dashboard config, tabs, recent/pinned cards, vault filters, search, interactive page view/Markdown edit, journal timeline/tasks/page, adaptive text drafts, quick notes and promotion. | User can open app, find pages, capture locally, sync and see same canonical content on desktop. Dashboard settings persist; cross-vault isolation tested. |
| 4 — Task manager and collections | Inbox/Today/Upcoming/All/Completed, CRUD, metadata, nesting, notes, source jumps, move, task links, smart collections and vault filters. | Task parity fixtures pass, edits work offline, task UUID persists across line/page moves, desktop/mobile independent fields merge. |
| 5 — Multimedia | Photo/audio/video/file capture, playback, encrypted staging, conditional publishing, attachment on-demand/offline pin and preservation during promotion/move. | Capture offline, terminate/reopen, sync, and open exact underlying files/links on desktop; storage-limit/media-failure and permission tests pass. |
| 6 — Reminders and polish | Push scheduler/subscriptions, generic deep links, in-app reminders, recurrence, gestures, share target/fallbacks, accessibility and performance. | Real installed PWA tests on target Android/iOS; no task content leaked to reminder server; recurrence/dedup/cancel tested; user acceptance of platform limitations. |

Where useful, build UI components and fixtures ahead of full sync, but do not release them on top of unsafe direct-save/outbox flows. Migrate legacy browser caches only with explicit vault verification and user review of unsynced drafts; quarantine ambiguous data. Do not discard old outbox records automatically. Keep legacy desktop and non-mobile Homebase deployments working or document any coordinated minimum-version requirement and approval.

## 13. Acceptance and verification matrix

Codex must implement automated unit, integration, browser/E2E and regression tests where feasible; record real device tests separately, not claim emulator proves hardware behavior. Use existing `tests/test_task_mutations.py`, `test_task_api_mutations.py`, `test_task_hierarchy.py`, `test_tasks_nested.py`, `test_capture_triage.py`, `test_quick_capture.py`, `test_homebase_image_sync.py`, `test_homebase_conflict_resolution.py`, `test_homebase_local_recovery.py`, `test_homebase_auth_permissions.py`, `test_homebase_refresh_tokens.py`, `test_homebase_gc.py`, `test_homebase_vault_metadata.py` and relevant attachment tests as starting points; check current names at HEAD. Add shared test vectors/fixtures and frontend test framework if absent, run actual commands and report outcomes.

| ID | Test scenario | Expected |
|---|---|---|
| AC-01 | Python encrypt → browser decrypt; browser encrypt → Python decrypt; same input/key both sides | Exact envelope and object ID interoperability; invalid hash/key rejected, no corrupt publish. |
| AC-02 | Connect multiple vaults with identical paths, lock one, switch/filter, logout/re-auth | No decrypted cross-vault exposure; independent credentials/sync/indexes; pending data retained. |
| AC-03 | Close/reopen offline after successful setup, remembered unlock | Hydrated content available and searchable; no online dependency; lockdown still works. Unsupported protected unlock falls back explicitly. |
| AC-04 | Capture thought, task, note offline; reload before sync | Correct configured destination, durable draft/committed content, clear saved-local status. Sync and verify exact desktop Markdown. |
| AC-05 | Retry failure indefinitely, quota failure, auth expiry, network loss at every stage | No pending record deleted, visible failure, safe recovery; no false synced state. |
| AC-06 | Pull partially fails; cursor/head advancement; attachment not fetched or evicted | Failed hydration tracked/retried, remote references preserved, no false tombstones or hidden task index incompleteness. |
| AC-07 | Desktop/mobile publish from same head; crash/lost acknowledgment; two tabs | CAS prevents overwrite; retry/rebase, idempotence, single logical capture; legacy version policy tested. |
| AC-08 | Desktop changes due, phone completes; independent task or capture additions | All compatible edits survive, no duplicate IDs or captures. |
| AC-09 | Same field edited differently, overlapping prose, delete vs edit, simultaneous move | Both versions preserved and explicit conflict; unrelated files continue to sync; safe user resolution. |
| AC-10 | Legacy checkbox modified, line insertion, move, duplicate, copy/paste externally | Lazy UUID creation; same logical task retains ID; duplication fresh ID; ambiguous collisions surfaced. |
| AC-11 | Canonical parser across desktop/mobile, inherited metadata, nested tasks, notes, unknown syntax | Equivalent task projections, mutation preserves unrelated content and markers; no bulk rewrite. |
| AC-12 | Camera/audio/video/file from installed devices, denied permissions, codecs, interruption, resume | Usable fallback, proper MIME/name, durable recorded content where supported, no false success. |
| AC-13 | Offline multimedia capture → checkpoint → desktop open, media upload failure mid-save | All attachments referenced and readable after sync, no broken published references; retries idempotent. |
| AC-14 | Notes promotion, move/archive/conversion with attachments and links | One canonical item, preserved content/provenance, no orphaned shared attachment, crash recovery tested. |
| AC-15 | Dashboard/startup customization, smart collection query across unlocked vaults | Persistent configuration, predictable filter semantics, no leakage from locked vault. |
| AC-16 | Journal date around midnight/timezone, timeline/tasks/page | Correct path/date, existing quick-capture rules, independent captures merge, arbitrary Markdown readable. |
| AC-17 | Reminder registration/cancel/complete/snooze/notification tap, expiry and offline | Generic push, minimal metadata only, task resolved after unlock; stale delivery tolerated, no false guarantee. |
| AC-18 | Browser inspection of persisted DB, service worker caches, logs and lock state | No plaintext sensitive content or key/passphrase, document metadata leakage of existing remote manifest only. |
| AC-19 | Desktop introduces unsupported diagram/attachment/page, mobile sync partially hydrates | Byte-preservation and no accidental deletion; links/placeholder or supported viewer; data parity. |
| AC-20 | Existing desktop and Homebase regression suite, staged upgrades and GC | No unintended behavior change; compatibility/migration documented, test results recorded. |

Performance acceptance: agree concrete baseline/thresholds in Phase 0 on representative vaults and real devices (cold startup/unlock, cached Today, search, capture-to-durable-save, memory under Argon2/media, initial sync, quota). Document dataset sizes and network conditions; don't invent results. Prioritize rapid locally available task and capture flows over waiting for a full media download. Release acceptance includes human review of UI on narrow phones and explicit verification of actual supported iOS/Android PWA feature coverage.

## 14. Open technical questions (not permission to change product scope)

- Can exact Python crypto interoperability and protected remembered unlock meet acceptable latency and threat model on target phones? Which audited JS/WASM libraries support nonce personalization exactly?
- What is the compatible version handshake and rollout for CAS when older desktop clients publish unconditionally? Does the existing server deployment permit atomic multi-worker CAS and correct GC coordination?
- What precise sync metadata storage/reserved path and permissions work for per-vault and cross-vault settings/collections without exposing plaintext or syncing ignored `.stillpoint` files?
- How do we represent stable page identity/references across renames, quick-note blocks, recurring task rules and reminder state in existing Markdown? Confirm syntax with desktop maintainer before extending.
- What browser quota/durability and secure storage behaviors are observed, especially iOS? How large can media clips safely be under current whole-object protocol and reverse proxy?
- How should a previously active vault's legacy REST plaintext cache/outbox be recovered/migrated with identity verification? Which legacy REST modes, if any, must remain supported?
- Is prior Web Push/VAPID development unpublished or in another branch? Reuse if present. Confirm Homebase hosting/deployment, HTTPS, service worker scope, permissions and push capability matrix.

These are implementation gates or measured design follow-ups. Do not substitute plaintext server-side task storage, lossy Markdown conversions, unconditional last-write-wins, insecure key storage, or unconditional media downloads merely to bypass them. If a gate cannot be met, report the precise blocker, alternatives and consequences and request a decision before proceeding with the affected capability.

## 15. Codex execution instructions (when authorized)

Treat this specification as canonical for product intent. First inspect repo status/remote, current `develop`, AGENTS.md instructions, active branches, existing frontend and Homebase implementations and regression tests. Work on `feature/mobile-pwa-overhaul` only, creating it from current `develop` if it does not exist and authorization is supplied. Preserve unrelated changes. Start with Phase 0 proof and design contracts; propose exact implementation and migration steps with test evidence before production write support. Keep each increment reviewable. No destructive data migrations or force-pushes. Do not silently drop requirements or assume previous unverified review findings are test evidence. Use real source references and document any deviations. Run focused tests and broader relevant suites, report skipped/failed tests and why. End each phase with implementation summary, test evidence, outstanding checklist, security and compatibility risks, and next-phase recommendation. Push/PR only when requested/authorized, with clear acceptance status. A branch with working code is not a claim of full project completion.

**End of specification.**
