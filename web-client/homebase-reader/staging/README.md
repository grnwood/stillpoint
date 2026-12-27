# Private StillPoint mobile pilot (read-only)

This is a staging recipe, not a production deployment. It uses a distinct application origin and a minimal fixed-upstream gateway, avoiding changes to the existing Homebase CORS policy or legacy PWA. No real vault credentials or content are required. The gateway is a defense-in-depth staging boundary, not a general-purpose production API proxy or a substitute for a read-only Homebase account, access controls and rate limiting.

## 1. Run the disposable pilot

From the repository root on a machine you control:

```sh
git switch feature/mobile-pwa-overhaul
(cd web-client/homebase-reader && npm ci && npm run build:staging)
python -m venv /tmp/stillpoint-mobile-pilot-env
. /tmp/stillpoint-mobile-pilot-env/bin/activate
pip install fastapi uvicorn httpx argon2-cffi pynacl
PYTHONPATH=. python web-client/homebase-reader/staging/demo.py
```

The demo prints a randomized disposable vault ID, read-only login and encryption passphrase. It starts actual Homebase routes on an ephemeral loopback port, seeds synthetic Markdown/attachments using the owner, then serves the isolated stage on loopback port 8765. It never contacts a real Homebase server. Stop with Ctrl-C; server fixture is temporary, but encrypted copies on the phone must be explicitly forgotten.

On the host use http://localhost:8765. On a phone, use a **dedicated private HTTPS hostname** with a trusted certificate and a private ingress/VPN. Do not point the phone at localhost, an untrusted IP-literal HTTP origin, or the existing StillPoint domain. A WebAuthn RP needs a suitable hostname. See Caddyfile.example for a separate reverse-proxy vhost (edit the placeholder; do not run it verbatim). Use only a new vhost; validate your Caddy configuration before applying it. Do not expose the upstream Homebase port or log authentication bodies/Authorization. Caddy handles TLS; this recipe does not configure DNS, issue certificates, modify any Caddyfile or deploy anything.

## 2. Alternative: existing disposable Homebase on same host or trusted HTTPS

Only when an administrator has explicitly created a non-production vault and read-only account:

```sh
export STILLPOINT_STAGE_UPSTREAM=http://127.0.0.1:8000
export STILLPOINT_STAGE_VAULTS='REPLACE-WITH-DISPOSABLE-VAULT-ID'
uvicorn --app-dir web-client/homebase-reader/staging gateway:create_app \
    --factory --host 127.0.0.1 --port 8765 --no-access-log
```

The allowlist accepts only alphanumeric, underscore and hyphen vault IDs (actual fixture UUIDs). A fixed upstream must be a bare verified HTTPS origin or HTTP loopback; no arbitrary client URLs, credentials in URL, redirects, cookies, admin routes, mutations or cross-origin login. On connect/refresh the gateway checks actual Homebase `/auth/me` internally and releases tokens only for non-admin accounts with `perm: read` and `can_write: false`. Directly supplied bearer tokens can only reach the allowlisted read routes. Upstream authentication session metadata may still change. Stage build pins the server URL to its own origin. The staging origin is part of the encrypted cache scope; do not expect prior caches from other server URLs/origins to migrate. CSP limits connections/scripts/workers to this origin; camera and microphone are intentionally disabled during Phase 1. HTML, worker and API responses use no-store; hashed static assets may be cached; the service worker still explicitly precaches the static shell. No HSTS on loopback, example applies it only at TLS edge. No CORS expansion. The gateway buffers bounded responses (32 MiB + object overhead); no large media streaming or production load guarantees.

## 3. Physical device acceptance checklist

Repeat on installed Android Chrome and iOS Safari home-screen app, with disposable data only. Record device/OS/browser versions, stage commit, expected/actual, and non-sensitive screenshots. No real passwords, keys, tokens, vault details or screenshots of sensitive data in bug reports.

| ID | Test | Required evidence |
|---|---|---|
| M01 | Reach dedicated HTTPS origin | Valid certificate, no mixed content, server URL locked to stage origin |
| M02 | Install from browser / Add to Home Screen | App icon/name, standalone launch, usable portrait layout, safe areas |
| M03 | Connect read-only; deliberately wrong passphrase | Correct data appears only after valid decryption |
| M04 | Browse Home, Tasks, Journal, Vault and search | Fixture task metadata, canonical date page, cards, source and rendered links |
| M05 | Save encrypted offline copy and an attachment | Close app/browser, airplane mode, reopen standalone, manual passphrase; exact 256-byte sample download |
| M06 | Attempt remembered unlock on supported passkey | Device verification, cold reopen offline, no Homebase request; if unsupported/cancelled, no saved profile and manual unlock works |
| M07 | Lock, suspend >5 min, return, force quit and reopen | Decrypted UI absent after lock/resume; no unprotected unlock |
| M08 | Preferences and multiple-vault isolation | Saved layout returns, locked-vault content not shown (multi-vault needs two disposable allowlisted vaults) |
| M09 | Reconnect after fixture/desktop change | Only changed object transfers; prior offline copy remains if hydration fails |
| M10 | Upgrade static build with app open | Old worker remains active until windows close, then reopen offline; report update behavior |
| M11 | Storage eviction/clear and airplane mode | App fails safely, no false recovery claim; reconnect restores disposable data |
| M12 | Forget local copy | Encrypted snapshot/profile/preferences removed; offline unlock refused, source head unchanged |
| M13 | Test refused remote writes / revoked reader | Gateway denies publication and admin routes; revoked online reader locks on next denied read |
| M14 | Representative larger disposable Markdown vault | Record hydration time, approximate storage quota/usage, search responsiveness, battery/thermal observations |

M08/M09/M10/M13/M14 need additional synthetic setup or a controlled administrator; do not test against production. Camera, microphone, media capture, Web Push, task mutation and sync writes are not implemented in this stage. A passkey virtual emulator is not evidence of hardware protection on phones. Browser storage can be evicted. Phase 2 remains blocked until physical evidence, deployment security review and remaining desktop/regression gaps are resolved.

## 4. Automated staging test

```sh
(cd web-client/homebase-reader && npm run build:staging)
PYTHONPATH=. CHROMIUM_EXECUTABLE=/path/to/chromium python web-client/homebase-reader/tests/run_staging.py
```

Uses Playwright and actual disposable Homebase. Tests gateway method/path/vault/credential boundaries, no cookie/redirect forwarding, CSP, manifest and icons, offline shell, real virtual PRF unlock with CSP, synthetic service-worker version update and source checkpoint. It does not deploy or test real TLS certificates, Caddy, installed mobile browsers, or a live server.
