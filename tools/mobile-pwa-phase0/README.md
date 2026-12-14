# Phase 0 isolated validation tools

These are disposable characterization/proof tests, not production PWA code. No actual Homebase account, private vault or network service is used. The Python tests create temporary vaults. The browser probe serves only this directory from loopback and uses a disposable Chromium profile.

## Reproduce

From the repository root, in a Python environment with the existing server dependencies and pytest (or the minimal argon2-cffi, PyNaCl, pytest, FastAPI, httpx and playwright):

```sh
(cd tools/mobile-pwa-phase0 && npm ci --ignore-scripts)
PYTHONPATH=. python tools/mobile-pwa-phase0/run_crypto_browser.py --node-only
# Install Playwright Chromium, or point to an installed executable:
python -m playwright install chromium
PYTHONPATH=. python tools/mobile-pwa-phase0/run_crypto_browser.py
# Alternative:
CHROMIUM_EXECUTABLE=/path/to/chromium PYTHONPATH=. python tools/mobile-pwa-phase0/run_crypto_browser.py
PYTHONPATH=. python -m pytest -q tools/mobile-pwa-phase0/test_baseline_contracts.py
PYTHONPATH=. python -m pytest --noconftest -q tests/test_task_hierarchy.py tests/test_task_mutations.py tests/test_capture_triage.py tests/test_tasks.py tests/test_tasks_nested.py tests/test_homebase_refresh_tokens.py
```

The browser run checks actual Python↔JavaScript envelope bytes, object IDs, encryption and rejection paths, then verifies a non-extractable AES key can be stored in IndexedDB and reopened in a new Chromium process. It intentionally shows that same-origin scripts can use the key; it does NOT demonstrate protection against malicious origin scripts, OS-level compromise, or biometric unlocking. The probe has no secure production key lifecycle, so never point it at a real vault.

The baseline tests **assert observed legacy gaps**, including unconditional head replacement and unsupported UUID markers. They are characterization tests, not success criteria for production mobile writes. Update them to assert the required safe behavior in Phase 2.

Noble 2.5.0 packages are pinned solely in this isolated probe; nothing changes production frontend dependencies. The candidate libraries still require production review, worker integration, and phone performance testing.

## Phase 0 increment 2: contract experiments

No extra dependencies beyond Python 3 and Node with WebCrypto:

```sh
PYTHONPATH=. python tools/mobile-pwa-phase0/generate_task_fixtures.py --check
python tools/mobile-pwa-phase0/test_sync_contract.py -v
node --test tools/mobile-pwa-phase0/test-task-contract.mjs tools/mobile-pwa-phase0/test-storage-contract.mjs
```

The fixture JSON is generated from the actual desktop parser by running the generator without `--check`. Review changes instead of silently updating expected values. The JS projection purposely reproduces legacy behavior including fenced examples and punctuation; the optional marker experiment is a proposed compatibility extension, not a full Markdown parser or serializer.

The SQLite reference model tests conditional head publication and receipts with independent processes, using disposable databases. It also tests structured-record merge and full-manifest versus local-intent semantics. It has no production authorization, validity checking, storage migration, GC, Markdown diff3, or network retry implementation. The AES-GCM model proves per-record scope authentication in Node only; the previous real Chromium probe separately establishes IndexedDB key persistence, not secure device-bound unlock.

## Phase 0 increment 3: UX and durable intent experiments

From root:

```sh
python -m http.server 8765 --bind 127.0.0.1 --directory tools/mobile-pwa-phase0
# open http://127.0.0.1:8765/ux/ in browser (synthetic data only)
# in a separate terminal, while the server is not required for the automated test:
CHROMIUM_EXECUTABLE=/path/to/chromium python tools/mobile-pwa-phase0/run_ux_storage_browser.py
PYTHONPATH=. python tools/mobile-pwa-phase0/test_metadata_contract.py -v
```

The browser test launches its own loopback server and disposable profile; optional `SCREENSHOT_DIR=/tmp/phase0-shots` records six screens. Playwright, Chromium and existing Python Homebase dependencies are required. The UX demo resets when reloaded, simulates media and lock, and uses no real Homebase access. Do not mistake its in-memory state for actual durable capture. The separate outbox probe tests actual IndexedDB atomicity, local revision races and restart with synthetic encrypted records only; no OS-/device-protected unlock, OPFS, quota or production merge/ack proof.
