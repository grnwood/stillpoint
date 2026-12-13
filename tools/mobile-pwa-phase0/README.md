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
