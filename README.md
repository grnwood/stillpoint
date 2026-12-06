# StillPoint

<p align="center">
  <img src="sp/assets/sp-full-transparent.png" alt="StillPoint logo" width="400">
  </p>

StillPoint is a local-first, markdown note system with a PySide6 desktop app and an embedded FastAPI backend. It is built around a folder-per-page vault structure, fast navigation, and Markdown-first editing.  Local and Remote LLM infused alongside your thoughts and writing where you want it.

## Highlights

- Local-first vaults on disk (folders + Markdown files).

<img src="docs/img/full-notebook-app.png"/>

- Fast tree navigation, history popup, and heading switcher.
- Ranger-inspired Folder Navigator for browsing and editing codebases or ordinary folders without turning them into StillPoint vaults.
- Markdown editor with formatting shortcuts, task parsing, inline images, and inline link triggers (`//` quick link, `[[` inline AI prompt).
- In-note calculator with decimal arithmetic, functions, and totals for selected lines (`Cmd+Shift+E` on macOS; `Ctrl+Shift+E` on Windows/Linux).
- Journaling workflows with date navigation and templates.

<img src="docs/img/calendar-page.png"/>

- Quick Capture (global hotkey, Tools menu, or CLI) for low-friction capture into today's page.
- Voice notes and screen recordings saved as page attachments, with playback, optional audio transcription, tray recording controls, and global screen-recording pause/stop shortcuts.
- Focus and Audience modes for distraction-free writing and reading.
- Link graph / navigator and filtered navigation for working in a project context.
- Detached Tasks, Calendar, Link Navigator, and AI Chat windows have separate task-switcher identities, badged icons, and saved window geometry. Detached mindmaps also restore their saved geometry.
- Print to browser with clean HTML output, print CSS, and image support.
- Optional vi-mode navigation/editing.
- Built-in help vault and keyboard shortcuts guide.
- PlantUML and Mermaid diagramming with AI-assisted generation and templates.

<img src="docs/img/puml-render.png"/>
- Mermaid 
<img src="docs/img/mermaid2.png"/>
## License

StillPoint is licensed under the Apache License, Version 2.0.
See the [LICENSE](LICENSE) file for details.

## Getting Started

1. Create / activate a virtual environment (optional):
   ```bash
   python -m venv .venv
   source .venv/bin/activate
   ```
2. Install dependencies:
   ```bash
   pip install -r sp/requirements.txt
   ```
3. Run the desktop app:
   ```bash
   python -m sp.app.main
   ```

The embedded FastAPI server boots automatically and listens on `127.0.0.1:${ZIMX_PORT:-8765}`.

## Vault Structure

A vault is a normal folder on disk. Each page is a folder containing a same-named Markdown file:

```
MyVault/
  Projects/
    Project Phoenix/
      Project Phoenix.md
      attachments/
        diagram.png
```

- Page files use `.md` (legacy `.txt` still works).
- Attachments live in `attachments/` alongside the page file.
- Journal pages are stored under `Journal/YYYY/MM/DD/DD.md`.

## Desktop App Overview

The app lives in `sp/app` and is centered around `sp/app/ui/main_window.py` and the custom editor in `sp/app/ui/markdown_editor.py`.

Key UI features:

- Vault picker, New Vault flow, and multi-window support.
- Left tree navigator with inline rename, create, and delete.
- Tree keyboard navigation is selection-first (`Alt+PgUp/PgDn` or arrows), with explicit open on `Enter` (or `Shift+Enter` to keep tree focus).
- Drag and drop to reorder pages within the same folder.
- Right-click "Move To..." to relocate pages or folders to different parents.
- History popup (Ctrl+Tab) and heading switcher (Ctrl+Shift+Tab or Ctrl+Alt+T).
- Task panel with tag filtering and search.
- Calendar panel and "Today" journal actions.
- Attachments, link navigator, and AI panels (optional).
- Inline editor triggers: type `//` to insert a page link, or `[[` to open the inline AI prompt (when AI is enabled).
- Focus/Audience modes for distraction-free reading.
- Page tags use `#tag` and can appear anywhere in a page (task lines are excluded).
- Task tags use `@tag` and stay scoped to tasks.
- Tag picker: type `/# ` in the editor to browse existing page tags and insert one.
- Task tag picker: type `/@ ` on a task line to browse existing task tags and insert one.

### Journal picker

On a journal page with Journal Navigator enabled, `v` in vi mode opens a calendar picker. The shortcut for all modes is `Ctrl+Alt+V` (`Cmd+Option+V` on macOS). Browsing dates and subpages leaves the open page unchanged until you press Enter.

| Action | Keys |
| --- | --- |
| Move between dates | Arrows, or HJKL in vi mode |
| Select next/previous subpage | Ctrl+Shift+J/K; Cmd+Shift+J/K on macOS |
| Switch between calendar and subpages | Tab / Shift+Tab; Up/Down navigates the focused subpage list |
| Change month | `[` / `]` or Page Up / Down; Fn+↑ / Fn+↓ on Mac |
| Open and return to the editor/reader | Enter |
| Open while keeping the picker focused | Shift+Enter |
| Switch Calendar / Folders | Repeat the picker shortcut, or click the view buttons |
| Close without opening | Esc |

The Folders view reveals the highlighted date or subpage in the original journal tree. With Journal Navigator disabled, the folder picker opens directly. Other pages keep the regular vault picker.

## Folder Navigator

Folder Navigator is StillPoint's detached, keyboard-first companion for ordinary folders. It is useful when your notes, decisions, and tasks belong in a StillPoint vault, but the files you are working with—a source repository, client delivery folder, research collection, or configuration tree—need to remain in their existing layout.

It is inspired by fast terminal file browsers such as Ranger, while using a native tree, tabs, previews, and StillPoint's editor conventions. Opening a folder does not import it, convert it to StillPoint's page-folder structure, or add its contents to the vault index.

From the desktop app, use **File → Open Folder Navigator…**. The navigator launches as a separate process with its own folder-badged StillPoint icon, so it can be identified in the task switcher and can remain open after the main StillPoint window closes. Use **File → Bookmark Folder Navigator…** to pin a folder shortcut to the current vault's bookmark bar.

The companion includes:

- Lazy filesystem browsing, subtree filtering, hidden-file controls, and per-folder state.
- Preview and pinned tabs for Markdown, source code, other text files, images, and PDFs when supported by the packaged Qt build.
- Syntax highlighting, Markdown heading navigation, find, explicit save/save-all, and external-change conflict checks.
- Filename Quick Open (`Ctrl+P` / `Cmd+P`) backed by a filename-only `.sp_folder/catalog.sqlite3` cache. File contents are not placed in this cache.
- On-demand filename and text-content search; no persistent content index is created.
- A repository-only Git rail with grouped working-tree status, multi-select stage/unstage/ignore actions, and Pull/Commit/Push controls. Folder Navigator automatically adds `.sp_folder/` to the repository's `.gitignore`.
- StillPoint vi navigation settings, including `h/j/k/l` in the folder tree and `Escape` from editor navigation mode to return to the current file in the tree.
- Bookmarks for files and folders inside the current root, plus vault-scoped shortcuts that launch commonly used Folder Navigator roots from StillPoint.

For source checkouts, the companion can also be launched directly:

```bash
python -m sp.app.folder_navigator /path/to/folder
```

See the built-in **Folder Navigator** help page for the complete workflow and shortcuts.

## Graph / Project Mode

StillPoint supports project-focused navigation by filtering the vault tree to a chosen root.
This keeps the left nav and related views scoped to the current project area without moving files.

Related features:

- Link graph / navigator for contextual browsing.
- Filtered navigation to work inside a project slice of the vault.

## AI Features

AI features are opt-in and require configuration. Current capabilities include:

- Default server configs ship for local OpenAI-compatible servers (LM Studio on `http://localhost:1234`, plus `http://localhost:8000` and `http://localhost:8080`). These are written into `~/.stillpoint_config.json` only if no servers are configured yet; override or remove them in Preferences → Manage Servers.
- One-shot prompting in-flow (quick refine/transform actions).
- Page chat (contextual chat scoped to the current page).
- Global chat (vault-wide or general context).

<img src="docs/img/ai-chat-panel.png">
- AI actions menu for common edits and transformations.
- Embedded RAG capabilities.
- PDF and .docx extraction with vector indexing (pdfminer, python-docx).
- Image text extraction via Tesseract ([installation instructions](docs/ocr.md)).

### Sample Use Cases (AI / RAG)

- Ask questions with context from a single page or a series of pages.
- RAG over attachments in a folder (PDFs, Word docs, other text).
- Scrape text from images into the context before querying.

## Voice Notes and Screen Recording

Open a page in a writable local vault and use the microphone or video-record icon beside Print, the matching buttons in Attachments, or **Record Voice Note** / **Record Screen** in the command palette. The destination is shown as a StillPoint colon link and stays bound to the original page while you navigate.

Voice notes offer microphone selection, an input meter, pause/resume, playback review, and M4A (when AAC is available) or WAV output. Open an audio attachment and use **Transcribe** after choosing a transcription server/model in **Preferences → Audio**; this sends the recording to that server.

Screen recording offers a display preview, optional microphone narration (off by default), a large 3–2–1 countdown, and an animated transition to a movable recording bar. System audio is not captured. Stop recording, review the video, then choose **Save attachment**. MP4 is preferred, with encoder fallback when necessary. Failed saves retain drafts for retry.

During screen recording, the tray icon is steady red (recording) or amber (paused). Its menu provides elapsed time, Pause/Resume, Stop and review, and a remembered **Show recording bar** option. Hiding the bar reduces recording artifacts; the OS panel and tray menus can still be captured. Without a usable tray, the bar remains available.

Global screen-recording shortcuts work while StillPoint is running, even when another app has focus. Configure or clear these defaults in **Preferences → Video / Capture**. Pause and stop apply during a screen recording.

| Action | Windows / Linux | macOS |
| --- | --- | --- |
| Start screen recording | Ctrl+Alt+Shift+R | Control+Option+Shift+R |
| Pause/resume | Ctrl+Alt+Shift+P | Control+Option+Shift+P |
| Stop and review | Ctrl+Alt+Shift+S | Control+Option+Shift+S |

Start records an attachment when a writable local page is focused in StillPoint. When another app has focus, Start records the desktop for saving to a file. StillPoint reuses the last display and microphone choices and applies the configured countdown. Missing saved devices require a replacement. Wayland opens its system screen picker.

The same desktop-wide access applies to **Capture Region** and **Clipboard Manager**. Configure them in **Preferences → Screen Capture** and **Preferences → General → Clipboard Manager**. Open **Help → Keyboard Shortcuts** to see the configured keys.

macOS uses the physical Control key and ANSI R/P/S key positions. Wayland uses the desktop Global Shortcuts portal and may ask you to approve or choose bindings; the tray shows actual granted bindings or registration errors. Conflicts and unsupported desktops leave the bar and tray available.

Newer Wayland desktops also require an installed application identity; the Linux installer supplies `app.stillpoint.StillPoint.desktop` for portal registration.

Screen capture requires Qt Multimedia's FFmpeg backend. Linux Wayland support is experimental in Qt and requires PipeWire and a screen-sharing portal; global shortcuts require a separate Global Shortcuts portal implementation. macOS needs screen-recording permission and microphone permission for narration. Source macOS users should launch through `venv/bin/python tools/run-macos-dev.py`.

**macOS source-launch permissions:** When launched from Terminal, the Python development app can inherit Terminal as the application responsible for screen capture. In that case, enabling **StillPoint** or **StillPoint Dev** alone does not grant access. Enable the terminal application used to launch StillPoint under **System Settings → Privacy & Security → Screen & System Audio Recording**, then fully quit and reopen both the terminal application and StillPoint. This has been confirmed with Terminal; other launchers may have their own permission entry. The development wrapper supplies the microphone usage declaration but does not isolate screen-capture permissions from its launcher.

The installed PyInstaller **StillPoint.app**, opened normally from Finder or Launchpad, should use StillPoint's own permission identity and should not require Terminal access. Grant StillPoint screen-recording permission and, for voice notes or narration, microphone permission. Launching the packaged executable directly from a terminal can still inherit the terminal's permission attribution.

Full guide: [built-in help](sp/help-vault/Recording/Recording.md) and [website recording documentation](docs/recording.html).

## Calculate Math in Notes

Place the cursor on `8 + 16 + 16 =` and press **Cmd+Shift+E** on macOS or **Ctrl+Shift+E** on Windows/Linux to insert `40` after the equals sign. Without `=`, the command appends it and the answer. Select an expression within prose to calculate just that expression, or select multiple lines to insert `Total = …` beneath them. Include an existing total in the selection to update it.

Supports decimal arithmetic, parentheses, implicit multiplication (`(55)(5*5) = 1375`), powers, percentages (`200 * 15% = 30`), and `sqrt(144)`, `abs(-8)`, and `round(10/3, 2)`. Percentages are fractions: `100 + 10% = 100.1`. Rounding halves go away from zero, so `round(2.675, 2) = 2.68`.

Labels followed by amounts work in totals too: lines containing `one 25`, `two 25`, and `three 75` total to `125`. Put `total =` on the next line and use the shortcut there to fill in the total without a selection. It reads upward to a blank line, heading, or previous total. Run it again after changing an amount to update the total.

Use **Format → Calculate Math**, the editor context menu, or the main window's command palette as alternatives to the shortcut. Works in StillPoint Markdown editors and task notes, including vi mode. Calculations run locally without AI or extra dependencies, preserve the source expressions, and undo in one step. Invalid expressions leave the note unchanged and show an error in the status bar.

Full guide and limits: [Editor help](sp/help-vault/Editor/Editor.md#calculate-math), [website editing guide](docs/editing.html#math), and [shortcut reference](sp/help-vault/Shortcuts/Shortcuts.md#calculate-math).

## Keyboard Shortcuts

The built-in help vault includes a full shortcuts guide:

- Help menu: **Help → Keyboard Shortcuts**
- File in repo: `sp/help-vault/Shortcuts/Shortcuts.md`
- Developer notes: [Clipboard Behavior Matrix](docs/clipboard-behavior.md)
- File nav: `Enter` opens and focuses editor; `Shift+Enter` opens and keeps focus in the tree.
- Search results: `Enter` opens and focuses editor; `Shift+Enter` opens and keeps focus in results.
- Tasks and Calendar task lists: `Enter` opens and focuses editor; `Shift+Enter` opens and keeps focus in the list.
- Calendar day grid and Calendar headings/subpages lists: `Enter` opens and focuses editor; `Shift+Enter` opens and keeps focus in Calendar.

The help vault is copied to `~/.stillpoint/help-vault` on first open. On later opens, StillPoint compares the user copy's help-vault version to the embedded version and refreshes the user copy automatically when the embedded help vault is newer.

## FastAPI Backend

The API lives in `sp/server/api.py` and is embedded in the desktop app. It handles vault file access, tree listing, tasks, search, and journal utilities. Requests expect vault-relative paths starting with `/` and are validated to stay within the selected vault root.

### Embedded Server Security

When running the desktop app (`python -m sp.app.main`), the embedded server:
- Automatically generates a secure random password
- Uses it for server admin authentication
- Passes it to the UI automatically
- Runs on localhost (127.0.0.1) with full security enabled

No manual configuration needed for desktop app usage.

### Running as a Standalone Server

You can run StillPoint as a standalone server for multi-user or remote access:

```bash
export SERVER_ADMIN_PASSWORD="your-secure-password-here"
export STILLPOINT_VAULTS_ROOT="/path/to/vaults"
python -m sp.server.api --host 0.0.0.0 --port 8000
```

You can also use the packaged launcher script in [packaging/server/run-server.sh](packaging/server/run-server.sh):

```bash
cd /opt/stillpoint
export SERVER_ADMIN_PASSWORD="your-secure-password-here"
export STILLPOINT_SERVER_HOST="0.0.0.0"
export STILLPOINT_SERVER_PORT="8000"
export STILLPOINT_VAULTS_ROOT="/path/to/vaults"
./packaging/server/run-server.sh
```

To run the packaged server directly with the real executable launcher used by systemd:

```bash
cd /opt/stillpoint
cp .env.example .env
./packaging/server/_launch.sh
```

If you are using the bundled executable, pass `--server` to start the API server:

```bash
export SERVER_ADMIN_PASSWORD="your-secure-password-here"
export STILLPOINT_VAULTS_ROOT="/path/to/vaults"
./stillpoint --server --host 0.0.0.0 --port 8000
```

**Important Security Settings:**

- **`SERVER_ADMIN_PASSWORD`**: Required for standalone servers. Protects vault creation and listing operations. Without this, the server will refuse to start unless you use the `--insecure` flag (NOT RECOMMENDED).
- **`STILLPOINT_VAULTS_ROOT`**: Base directory where all vaults are stored.
- **`STILLPOINT_SERVER_HOST`**: Host interface for the packaged `run-server.sh` launcher (default: `127.0.0.1`).
- **`STILLPOINT_SERVER_PORT`**: Port for the packaged `run-server.sh` launcher (default: `8000`).
- **`STILLPOINT_SERVER_INSECURE`**: Set to `1` to pass `--insecure` through the packaged launcher (NOT RECOMMENDED).
- **`AUTH_ENABLED`**: Set to `false` to disable per-vault authentication (default: `true`).

**Server Security Model:**

1. **Localhost bypass**: Requests from 127.0.0.1/localhost automatically bypass server admin password checks (password still validated on server, just not required from client on same machine)
2. **Server admin password**: Required for vault creation/listing (protects against unauthorized vault operations)
3. **Per-vault authentication**: Each vault has its own username/password set during creation or via `/auth/setup`

### Standalone Server systemd Service

The packaged server includes a systemd unit in [packaging/server/stillpoint-server.service](packaging/server/stillpoint-server.service).

Install it like this:

```bash
cd /opt/stillpoint
cp .env.example .env
sudo cp packaging/server/stillpoint-server.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now stillpoint-server.service
sudo systemctl status stillpoint-server.service
sudo journalctl -u stillpoint-server.service -n 50 --no-pager
```

Useful commands:

```bash
sudo systemctl restart stillpoint-server.service
sudo systemctl stop stillpoint-server.service
sudo systemctl disable stillpoint-server.service
sudo journalctl -u stillpoint-server.service -f
```

The service assumes the repo or extracted server bundle lives at `/opt/stillpoint` and reads `/opt/stillpoint/.env` via systemd `EnvironmentFile=` before starting the server launcher in [packaging/server/_launch.sh](packaging/server/_launch.sh).

**Client Setup:**

When adding a remote server in the desktop app:
- For localhost servers (127.0.0.1): Automatically uses embedded server password
- For remote servers: Must enter server admin password with option to remember (stored as SHA256 hash)

### Home Base Retention Janitor

Home Base server storage can be kept lean with the retention janitor in [sp/server/homebase_gc.py](sp/server/homebase_gc.py). It prunes old manifests and checkpoint metadata, then deletes object blobs that are no longer reachable from retained manifests.

The janitor is configured from the server environment:

- `STILLPOINT_VAULTS_ROOT`: Base directory where all vaults are stored.
- `SP_HOMEBASE_GC_KEEP_LATEST`: Always keep the newest N checkpoints.
- `SP_HOMEBASE_GC_KEEP_ALL_DAYS`: Keep all checkpoints newer than this many days.
- `SP_HOMEBASE_GC_KEEP_DAILY_DAYS`: After the full-history window, keep one checkpoint per day for this many days.
- `SP_HOMEBASE_GC_KEEP_WEEKLY_DAYS`: After the daily window, keep one checkpoint per ISO week for this many days.
- `SP_HOMEBASE_GC_MIN_CHECKPOINTS`: Never retain fewer than this many checkpoints per vault.
- `SP_HOMEBASE_GC_DRY_RUN`: When `1`, log deletions without removing files.
- `SP_HOMEBASE_GC_FORCE`: When `1`, bypass the interval gate for the current run.
- `SP_HOMEBASE_GC_INTERVAL_SECONDS`: Minimum time between janitor runs.

When you build the packaged server bundle, the janitor runs from the same `stillpoint-server` executable via `--run-gc`.

You can run it manually with the bundled executable, the packaged launcher, or the Python entrypoint:

```bash
cd /opt/stillpoint
cp .env.example .env
./stillpoint-server --run-gc --help
./stillpoint-server --run-gc --dry-run --force
./stillpoint-server --run-gc --force

./packaging/server/run-homebase-gc.sh --help
./packaging/server/run-homebase-gc.sh --dry-run --force
./packaging/server/run-homebase-gc.sh --force

/opt/stillpoint/venv/bin/python -m sp.server.api --run-gc --help
/opt/stillpoint/venv/bin/python -m sp.server.api --run-gc --dry-run --force
/opt/stillpoint/venv/bin/python -m sp.server.api --run-gc --force
```

Current CLI options for the janitor:

- `--dry-run`: Log what would be deleted without removing any files.
- `--force`: Run immediately and bypass the interval gate for this invocation.

To install it as a systemd timer on the server:

```bash
cd /opt/stillpoint
cp .env.example .env
sudo cp packaging/server/homebase-gc.service /etc/systemd/system/
sudo cp packaging/server/homebase-gc.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now homebase-gc.timer
sudo systemctl start homebase-gc.service
sudo journalctl -u homebase-gc.service -n 50 --no-pager
```

Useful systemd commands:

```bash
sudo systemctl status homebase-gc.timer
sudo systemctl list-timers homebase-gc.timer
sudo systemctl stop homebase-gc.timer
sudo systemctl disable homebase-gc.timer
sudo journalctl -u homebase-gc.service -f
```

The service assumes the repo lives at `/opt/stillpoint` and reads `/opt/stillpoint/.env` via systemd `EnvironmentFile=`. It runs `stillpoint-server --run-gc`. If your install lives elsewhere, adjust `WorkingDirectory`, `ExecStart`, and `EnvironmentFile` in [packaging/server/homebase-gc.service](packaging/server/homebase-gc.service). The shared example env file is [`.env.example`](.env.example).

Sample journal output:

```text
[HomebaseGC] vaults_root=/opt/stillpoint/vaults
[HomebaseGC] retention_policy=keep_latest=50 keep_all_days=7 keep_daily_days=30 keep_weekly_days=90 min_checkpoints=1 dry_run=no interval_s=86400
[HomebaseGC] vault=example-vault size_before=12.43 GB policy=(keep_latest=50 keep_all_days=7 keep_daily_days=30 keep_weekly_days=90 min_checkpoints=1 dry_run=no interval_s=86400) checkpoints=184 retained=63
[HomebaseGC] vault=example-vault deleted_manifests=121 deleted_checkpoints=121 deleted_objects=872 saved=3.18 GB size_after=9.25 GB
[HomebaseGC] vault=example-vault savings_breakdown manifests=14.62 MB checkpoints=38.14 KB objects=3.16 GB
[HomebaseGC] vault=example-vault deleted=/opt/stillpoint/vaults/homebase/example-vault/manifests/ab/abcdef...
[HomebaseGC] summary vaults=1 total_before=12.43 GB total_after=9.25 GB total_saved=3.18 GB
```

## Print to Browser

StillPoint renders pages (or a merged subtree) to HTML and opens the system browser for print/PDF. This avoids Qt print fidelity issues and makes it easy to produce clean, paginated PDFs.

Benefits:

- Browser-based rendering with print CSS for consistent output.
- Images render inline via the embedded server.
- Optional subtree merge: page + descendants are combined into a single, well-ordered document.
- Clean layout that prints as separate pages for a tidy bundled PDF.

Local overrides:

- If `print.html` or `print.css` exist under `~/.stillpoint/templates` or `<vault>/.stillpoint/templates`, StillPoint uses those instead of the defaults.

## Themes

StillPoint uses a JSON-based theming engine:

- Base theme: `sp/app/theme-config.json`.
- Overrides: `~/.stillpoint/themes/<theme>.json`.
- Custom themes are deep-merged over the base theme (only specify the keys you want to change).
- Select themes in Preferences → Appearance → Theme (then refresh the theme list if you add new files).

## Templates

Template files live in `sp/templates` and user templates are stored under `~/.stillpoint/templates`. Templates currently use `.txt` names (by design).

Templates are used for:

- New page creation
- Journal/day pages
- Quick Capture destination content
- Creating a whole series of pages/sub-pages (Technical Spec, Class Notes, Research Papers, etc)

## Tests

Tests live in `tests/`:

```bash
pytest tests
```

## Packaging (PyInstaller)

Build scripts and spec live under `packaging/`.

```bash
python packaging/fetch_ripgrep.py
pyinstaller -y packaging/sp.spec
```

The fetch step downloads the pinned native ripgrep release for the current
platform, verifies its SHA-256 digest, and stages it for the desktop bundle.

Artifacts land in `dist/stillpoint/`.

## Install into OS
If you want to install fully into the OS there are some helper scripts in packaging/

### Windows
Open powershell

```bash
> .\venv\Scripts\Activate.ps1
> python .\packaging\fetch_ripgrep.py
> pyinstaller.exe -y .\packaging\sp.spec
> cd .\packaging\win32\
> .\install.ps1
```

Zimx should be installed in menus, etc.

### Linux

The GitHub desktop build produces a Debian installer and the existing ZIP bundle. The `.deb` targets x86-64 Ubuntu 24.04 and compatible newer Debian-based systems (glibc 2.39 or newer).

Install the downloaded package using its actual filename:

```bash
sudo apt install ./stillpoint_1.8.0b_amd64.deb
```

The package installs StillPoint and Folder Navigator launchers, icons, the Wayland portal identity, and the `stillpoint` command. Install a newer `.deb` the same way to upgrade. There is no APT repository configured for automatic updates. Remove the application with `sudo apt remove stillpoint`; package removal leaves your vaults and personal settings alone.

Other distributions can use the ZIP or run from source. The ZIP uses the same binary compatibility baseline as the `.deb`; build from source on older systems. After extracting the ZIP:

```bash
cd stillpoint
./stillpoint                   # run without installing
sudo ./install-linux.sh        # optional system-wide ZIP install
```

To package an existing Linux x86-64 PyInstaller build locally, run `python packaging/linux-desktop/build-deb.py`. It creates `dist/stillpoint_VERSION_amd64.deb` using `dpkg-deb`; Python and Qt are already included in the application bundle. See [Linux installation and packaging](packaging/linux-desktop/INSTALL.md).

## Quick Capture

While StillPoint is running, press **Ctrl+Alt+Space** (macOS **Control+Option+Space**) to open Quick Capture from any application. Change or clear the binding in **Preferences → Quick Capture Hotkey (global)**. On Wayland, approve the shortcut in the desktop portal if prompted.

Choose a vault and destination in the capture window. StillPoint remembers the last vault you picked across app restarts. You can also open Quick Capture from the **Tools** menu.

Quick Capture runs in a separate companion process on macOS, Linux, and Windows, so its shortcut can bring forward the capture window without raising the main StillPoint window. Repeated invocations focus the existing capture window and retain its draft. Vault access, attachments, capture history, and undo still use the running StillPoint instance.

Screen-region capture also uses a separate helper process. StillPoint freezes the display under the pointer before launching the helper, so the global shortcut captures what you were viewing without raising the main window. The owner retains clipboard images and handles attachment saves; after cancel, copy, or save, focus returns to the original application when supported by the desktop.

Scripts can still send text to the main StillPoint executable:

```bash
stillpoint --quick-capture --vault /path/to/vault --page :Projects:Ideas --text "Idea..."
```

## Repo Layout

- `sp/app/` - Desktop app (PySide6)
- `sp/server/` - Embedded FastAPI backend
- `sp/help-vault/` - Bundled help vault content
- `sp/templates/` - Default templates
- `tests/` - pytest suite
- `packaging/` - PyInstaller spec and assets

## Notes

StillPoint stores settings per-vault in `.stillpoint/settings.db` (SQLite). Vault contents always live where the user chooses and remain plain files on disk.

## Funding & Support

This project is developed with a long-term, local-first philosophy:
- Your data stays yours
- Offline-first by default
- No telemetry, ads, or data monetization

If you find this project useful and would like to support its continued development and maintenance, you can do so here:

- ❤️ **GitHub Sponsors** (monthly or one-time):  
  https://github.com/sponsors/grnwood

- ☕ **Ko-fi** (one-time support):  
  https://ko-fi.com/grnwood

Support is always optional. The core project remains fully open source and usable without payment.
