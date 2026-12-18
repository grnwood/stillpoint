# Debian and Ubuntu dependency audit

Audited 2026-12-07 against StillPoint `v1.8.0b`, commit `8898fe083fb722aadfc56cd3262c4f9e3cb8faff`.

## Decision

StillPoint is a plausible candidate for Debian, but the full application is **not ready for an official archive submission**. A source package using the distribution's Python and Qt would require dependency and asset work. The existing GitHub `.deb` is a working upstream installer; it does not establish archive eligibility.

**Start with Debian unstable (sid).** Its PySide6 matches the validated 6.11.2 runtime. Ubuntu 26.10 has the same upstream binding version. Debian 13 and Ubuntu 26.04 need testing against older Qt bindings; Ubuntu 24.04 has no PySide6 packages in the checked repositories and several incompatible Python requirements.

The largest unresolved workload is the browser assets: rebuilding Excalidraw and Mermaid with available, source-built dependencies and completing their source/license inventory. Chroma initially looks substantial, but its integration is legacy, lazy-loaded, and disabled by default; it need not block a package of the normal application.

## Scope and evidence

The audit covers:

- All 27 entries in `sp/requirements.txt` (26 runtime declarations and pytest).
- Server-only declarations in `sp/requirements-server.txt`, including ONNX Runtime and tokenizers; the development tools in `sp/requirements-dev.txt`.
- Python imports throughout `sp/`, individual Qt modules, subprocess tools, PyInstaller data collection, browser manifests/lockfile, and checked-in third-party assets.
- Debian sid/main and Debian 13 trixie/main; Ubuntu 24.04 noble, 26.04 resolute, and 26.10 stonking main/universe. Stable releases include base, updates, and security pockets. Indexes are for amd64 and contain architecture-independent package records too.

The audit downloaded and parsed **22 official `Packages.xz` indexes** over HTTPS. It checked upstream/source identity when mapping similarly named packages. The CSV records 67 dependency/tool/module rows; the JSON records the selected package, alternative records, repository path, and SHA-256 of each downloaded index.

- [Complete dependency matrix](dependency-audit.csv)
- [Repository evidence and index hashes](dependency-audit-evidence.json)
- [Debian package index](https://deb.debian.org/debian/dists/sid/main/binary-amd64/Packages.xz)
- [Ubuntu package indexes](https://archive.ubuntu.com/ubuntu/dists/)

`version-satisfies` means the archive's upstream version satisfies the declared Python version range, after removing Debian revisions and repack suffixes. It does **not** mean StillPoint has been tested with that version. `not-found` means no matching binary package was found in the checked components/pockets, not that no packaging effort or source package exists elsewhere. PPAs, backports, proposed, contrib, non-free, restricted, and multiverse are outside this audit.

No clean distribution-source build, full transitive installability calculation, multiarchitecture test, or legal approval was performed. The successful GitHub tests exercised our bundled runtime, not system Python/Qt. In particular, sid and current Ubuntu use Python 3.14 while our GitHub desktop builder uses Python 3.12; source-package runtime tests are still required.

## Release comparison

Counts below apply only to the 27 declared entries, including the test dependency. They exclude the additional Qt-module and tool rows in the CSV.

| Target | Version satisfies | Version mismatch | Not found | PySide6 |
| --- | ---: | ---: | ---: | --- |
| Debian unstable | 23 | 0 | 4 | 6.11.2-2 |
| Debian 13 | 20 | 2 | 5 | 6.8.2.1-4 |
| Ubuntu 24.04 LTS | 14 | 8 | 5 | Not found |
| Ubuntu 26.04 LTS | 21 | 1 | 5 | 6.10.2-6ubuntu1 |
| Ubuntu 26.10 | 23 | 0 | 4 | 6.11.2-1build1 |

New official packages normally target development distributions. This table also measures compatibility work for existing releases; it is not a promise that a new package can be added to their stable archives.

## Findings and required work

### 1. Replace the bundle-based build for official submission

`packaging/linux-desktop/build-deb.py` copies the PyInstaller output into `/opt/stillpoint`. That output embeds Python, PySide6/Qt, ripgrep, and Python dependencies. The GitHub build installs from PyPI and downloads a prebuilt ripgrep executable.

Create a separate source-package path with `debian/control`, `debian/rules`, `debian/changelog`, `debian/copyright`, a source format, install manifests, launchers, and tests. Install application Python modules/data and use distribution packages. Build dependencies must already be supplied by the distribution build environment; do not run pip/npm downloads or `fetch_ripgrep.py` in required build targets. Keep the upstream bundled installers available independently.

Resource lookup and child-process launching need installation-layout tests. For example, `sp/server/api.py` imports the internal `tools.homebase_seed_lib` module; packaging only the `sp/` tree would miss it.

Debian policy documents the [network restrictions on builds](https://www.debian.org/doc/debian-policy/ch-source.html#main-building-script-debian-rules) and [treatment of embedded code copies](https://www.debian.org/doc/debian-policy/ch-source.html#embedded-code-copies).

### 2. Four declared packages are absent from sid

| Requirement | Actual use | Consequence and proposed treatment |
| --- | --- | --- |
| `python-jose>=3.3` | Imported at API startup; signs and verifies HS256 authentication tokens in `sp/server/api.py`. | A core startup blocker for a system-dependency build. Prefer a tested migration to packaged PyJWT (`python3-jwt`) or joserfc, or package python-jose separately. Neither alternative is a drop-in import replacement. |
| `python-calamine>=0.8,<0.9` | Lazy imports for workbook previews and attachment extraction, including formats beyond XLSX. | Package the Python Rust binding and its required Rust dependency closure, or explicitly make workbook support optional. Debian sid has `librust-calamine-dev` 0.34.0+ds-1, but that is not the Python module and does not establish compatibility with our binding. openpyxl already exists but does not replace every supported workbook format. |
| `python-pptx>=1.0,<2` | Lazy imports for PowerPoint previews and attachment text extraction. | Package python-pptx, or make these operations optional. Its installed metadata lists Pillow, XlsxWriter, lxml, and typing-extensions; a separate source-build check is still needed. LibreOffice conversion is an existing preview option, but is not a complete substitute for all extraction paths. |
| `chromadb>=0.3.26` | `sp/rag/chroma.py`, reached through the lazy import in `VectorIndexManager._get`. `/vector/*` endpoints require `SP_ENABLE_LEGACY_VECTOR_CONTEXT=1`. | Exclude the legacy vector feature and its dependencies from an initial distribution package, with explicit unavailable-feature behavior. This does not require removing normal AI chat or its current attachment-text flow. If retained, Chroma needs its own substantial source/native/transitive dependency audit. |

The same four declarations are absent from the checked Ubuntu 26.10 indexes. python-calamine, python-pptx, and Chroma are absent from all five checked targets. python-jose exists in Ubuntu 24.04, but that release has other major blockers.

For a JWT migration, preserve token claims, expiry checks, the fixed algorithm allowlist, error handling, and compatibility with previously issued tokens. Test main API, remote-vault, Homebase, and web authentication paths before replacing the library.

### 3. Qt is available, with a compatibility obligation

The application imports these Qt modules: Core, Gui, Widgets, Network, Svg, Multimedia, MultimediaWidgets, Pdf, PdfWidgets, WebChannel, and WebEngineWidgets. All eleven have distribution binary packages in sid, trixie, resolute, and stonking; none were found for PySide6 in noble. `shiboken6` is also imported directly; its Python runtime is supplied by the versioned `libshiboken6-py3-*` packages, rather than the `shiboken6` binding-generator tool. The runtime is covered in the matrix.

The Linux `PySide6==6.11.2` pin is deliberate: the repository documents a Shiboken/Qt 6.12 text-frame parenting hang and includes a version-sensitive workaround in `sp/app/qt_runtime.py`. macOS separately uses 6.12.1 for the QTBUG-149612 accessibility crash fix. Do not simply remove the Linux constraint to satisfy packaging. Validate an accepted system-runtime range using fresh-vault startup, QTextDocument operations, diagrams, PDF previews, and audio/video recording. The older 6.8/6.10 packages are untested here, not proven incompatible.

The installed Qt module packages should supply their own native shared-library dependencies. Replacing our wheel bundle means revisiting the current hand-written runtime library list rather than mechanically copying it to the official package.

### 4. Older-release Python gaps

- **Debian 13:** PySide6 6.8.2.1 differs from the pin, and `python3-argon2` 21.1.0 is below `argon2-cffi>=23.1`. `pytesseract` is absent. The OCR wrapper is imported by `ocr_utils.py`, which `markdown_editor.py` imports at module load; OCR is not safely optional merely because the Tesseract executable is optional.
- **Ubuntu 26.04:** PySide6 6.10.2 differs from the pin; `pytesseract` is absent. The other versioned declarations that exist satisfy their ranges.
- **Ubuntu 24.04:** No PySide6; FastAPI 0.101, Uvicorn 0.27.1, HTTPX 0.26, watchdog 3.0, Pydantic 1.10, pytest 7.4, Argon2 21.1, and Pygments 2.17 fall below requirements. The code imports Pydantic `ConfigDict`; this is more than an arbitrary version-number mismatch. Do not target a system-runtime build for noble without substantial compatibility/backport work.

The older Argon2 constraint may or may not be necessary for the exact APIs we use. It needs an API and sync-encryption compatibility test, not an untested metadata downgrade.

### 5. Multipart has a naming trap

Our PyPI requirement is **python-multipart**. On sid, trixie, resolute, and stonking, its matching binary package is **`python3-python-multipart`**. `python3-multipart` in those releases comes from a different upstream project. Ubuntu noble uses `python3-multipart` for the required project. The audit uses the source-package field to distinguish them.

Get this dependency wrong and FastAPI's file/form endpoints can fail even though an apparently matching package was installed. Include upload/form tests in distribution validation. See the separate Debian entries for [python-multipart](https://packages.debian.org/sid/python3-python-multipart) and [multipart](https://packages.debian.org/sid/python3-multipart).

### 6. Legacy vector dependencies can be separated

The local environment's Chroma 1.5.9 metadata pulls in ONNX Runtime, tokenizers, NumPy, OpenTelemetry, gRPC, Kubernetes, and numerous other packages. This is evidence of the size of the integration, not a lockfile for every build: our requirement has no upper bound.

ONNX Runtime is packaged in sid, trixie, resolute, and stonking, but not noble. Python tokenizers is available in sid and stonking, not the checked older releases. Those observations do not make Chroma itself available or prove its Rust extension/model stack can be rebuilt.

`DefaultEmbeddingFunction()` is constructed when creating a legacy Chroma collection. Any model download/cache behavior must remain outside build-time tests. Excluding the disabled legacy feature avoids importing this stack in the default official package; first add coverage proving ordinary startup and AI flows work without those modules installed.

### 7. Browser assets are a major full-feature blocker

| Component | Repository evidence | Distribution gap |
| --- | --- | --- |
| Mermaid | `sp/assets/vendor/mermaid.min.js`, about 3.2 MiB, identifies itself as 11.15.0. No Mermaid build recipe/version lock for regenerating this particular bundle was found. | sid/stonking provide `node-mermaid` 9.2.2, a major-version mismatch. The checked older targets have no matching node-mermaid package. Supply exact preferred source/build inputs and rebuild offline, or adapt and test against the available version. |
| Excalidraw | `web-client/excalidraw` source/Vite configuration produces `sp/server/static/excalidraw`. The shared lock resolves Excalidraw 0.18.1, React 19.2.3, Vite 7.3.0, and TypeScript 5.9.3. | No node-excalidraw or node-vite binary was found under those names. Distribution React is 18.x, below our manifest's `^19.2.0`; upstream Excalidraw itself permits React 18, so a tested manifest adjustment may help but does not solve the build chain. |
| Fonts | 238 WOFF2 files, about 12.6 MiB, in nine families under the generated Excalidraw directory. The copy script copies npm's generated font directory. | No license/NOTICE/OFL files were found in those copied font trees. Identify each upstream/font license and preferred source, provide attribution, and reuse packaged fonts where feasible. |
| Pico CSS | `sp/webserver/static/vendor/pico.min.css` identifies version 1.5.13 and MIT licensing. | Preserve provenance/license and include preferred source plus an offline regeneration path, or use a suitable packaged copy. |

The main web-client lock contains 868 non-root package records. Traversing dependencies and optional dependencies from the seven Excalidraw/build roots reaches 436 lockfile records, including platform-specific optional packages; this is **not** a claim that 436 new Debian source packages are needed. It does show why this is not solved by adding one npm dependency. Peer dependencies, bundled upstream source, Debian source-package grouping, and alternatives need a dedicated frontend packaging pass.

The independent PWA also has TanStack, Dexie, Workbox, and other dependencies. Its release scope should be decided separately; its entire dependency tree is not automatically required by the desktop. The generated Excalidraw assets are directly included by the desktop PyInstaller spec, so their source problem already applies to desktop submission.

Debian expects source-built packages and generally avoids embedded code copies. Minified/generated output alone is not an adequate replacement for its preferred editable sources. Runtime network features and optional CDN fallbacks are separate from prohibited build-time network access.

### 8. Licensing evidence needs refreshing

The project is Apache-2.0. That is a reasonable starting point, not a complete review of every bundled asset.

`THIRD_PARTY_LICENSES.json` has 139 records and still identifies PySide6/Shiboken 6.10.0 and Chroma 1.3.5; it has no python-calamine or python-pptx record. The checked-in SPDX SBOM is dated 2026-01-15 and likewise describes the older runtime. Neither substitutes for a current, file-level `debian/copyright` inventory, including JavaScript, fonts, icons, and any shipped third-party source.

`tools/generate-sbom.sh` scans an installed Python environment; it does not establish source provenance for the browser/font assets. Its project-specific GPL/AGPL check is not Debian's acceptance policy. Complete the asset/source review before selecting components for the distribution tarball.

### 9. Straightforward cleanup and system tools

- Most ordinary Python dependencies already have matching versions in sid: the FastAPI/HTTPX/Pydantic stack, Markdown, Flask/Jinja2, Pillow, BeautifulSoup, python-docx, and openpyxl.
- Move pytest to test/build dependencies. No actual watchdog or passlib runtime import was found in the `sp/` Python import scan; confirm they are unnecessary before dropping the declarations. `MarkupSafe` is imported directly but currently obtained transitively; declare it directly in distribution metadata. `overrides` is directly imported only by legacy vector telemetry and belongs with that optional feature.
- Faker is a development dependency, packaged as `python3-fake-factory`; noble's version 22 is below our development requirement of 25. The PyInstaller development requirement is irrelevant to a source-package build that installs Python modules directly; its availability is recorded separately in the CSV.
- Replace the downloaded ripgrep binary with the system `ripgrep` package. `_ripgrep_executable()` already falls back to PATH; regex search requires it. sid matches bundled ripgrep 15.2.0; older releases have 14.x, so test the exact CLI operations before declaring a minimum.
- PlantUML, Graphviz, Tesseract, FFmpeg, and LibreOffice are packaged tools. Choose dependency strength based on which features the official binary advertises. PlantUML's packaged 2020 release is old relative to many modern diagrams, so package existence alone does not establish rendering parity. Qt recording uses Qt Multimedia; installing the `ffmpeg` executable alone does not prove the Qt codec/backend path works.
- Audio/video, Wayland portals, global shortcuts, PDF/WebEngine subprocesses, and desktop launchers still need desktop-session integration tests with the system Qt build. The package matrix does not validate permissions, codecs, or portal backends.

## Recommended implementation order

1. Keep the existing upstream installer/release workflow. Prepare an independent Debian source build using system Python/Qt and an installable application layout, targeting sid first.
2. Address the startup-critical python-jose dependency with a tested replacement or separate package. Verify authentication/token compatibility.
3. Remove legacy Chroma from the default distribution dependency set; move test-only and genuinely unused requirements out of runtime declarations. Prove normal startup and AI functionality without the vector stack installed.
4. Decide how to retain workbook and PowerPoint support: package the missing readers, or explicitly scope an initial reduced-feature binary. If targeting older releases, address OCR imports and Qt/Argon2 compatibility too. No feature removals are implemented by this audit.
5. Resolve Mermaid/Excalidraw source builds, the npm dependency closure, and font/source/license provenance. This is likely the largest task if the initial package must retain every current feature.
6. Build with a clean distribution toolchain, run lintian and package tests, and test fresh vaults, auth/uploads, office previews, diagrams, OCR, and recording. Re-run under each intended Python/Qt version. Only then prepare the ITP/sponsorship submission.

For a full-feature package, budget for a packaging project rather than a metadata-only submission. If browser-asset work is larger than desired, the existing GitHub `.deb` plus a separately maintained signed APT repository remains an option for distribution and updates while official packaging is prepared.
