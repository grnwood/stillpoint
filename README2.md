# StillPoint

<p align="center">
  <img src="sp/assets/sp-full-transparent.png" alt="StillPoint logo" width="400">
</p>

**A local-first workspace for notes, projects, tasks, and the things you capture along the way.**

StillPoint brings Markdown writing, daily journals, Kanban boards, diagrams, recordings, and optional AI into one desktop workspace. Your notes live in ordinary folders and files. Start with a private vault on your computer, then choose how you want to back it up, sync it, or share it.

The companion **Folder Navigator** brings the same writing and navigation tools to existing folders and Git repositories, without importing them into a vault.

[Download StillPoint](https://github.com/grnwood/stillpoint/releases) · [Getting started](#get-started) · [Built-in help](sp/help-vault/Welcome/Welcome.md) · [License](LICENSE)

> **Screenshot placeholder 01 — The StillPoint workspace**
> Suggested shot: a real project with the page tree, a readable note containing an image and tasks, and one useful side panel. Show enough content to convey a working notebook without crowding every feature into one frame.
use:  img2/workspace-overview.png 

## Explore

- [Features at a glance](#features-at-a-glance)
- [Write, connect, and find your notes](#write-connect-and-find-your-notes)
- [Plan your days and projects](#plan-your-days-and-projects)
- [Capture text, images, audio, and video](#capture-text-images-audio-and-video)
- [Think visually](#think-visually)
- [Work in ordinary folders with Folder Navigator](#work-in-ordinary-folders-with-folder-navigator)
- [Choose where AI helps](#choose-where-ai-helps)
- [Choose how your vault travels](#choose-how-your-vault-travels)
- [Get started](#get-started)
- [Documentation and development](#documentation-and-development)

## Features at a glance

| What you want to do | What StillPoint provides |
| --- | --- |
| Write and read | Markdown editor, reading view, inline images, tables, code, headings, and page templates. |
| Move through a knowledge base | Page tree, quick link/create picker, full-vault search, history, bookmarks, tags, and project scoping. |
| Keep a daily record | Daily journal pages, date picker, templates, and a calendar that brings together tasks and page activity. |
| Manage work where you write | Tasks embedded in notes, priorities, tags, dates, subtasks, comments, and task review tools. |
| See a project as a board | Kanban stages, draggable cards, filters, sorting, and direct access to each task's source. |
| Capture an idea immediately | Quick Capture from other apps, a global hotkey, text and image capture, and a command-line entry point. |
| Reuse copied material | Optional clipboard history with search, previews, pinned items, and text/image support. |
| Explain something on screen | Screen-region capture with annotation, plus an image editor for existing attachments. |
| Record a thought or demonstration | Audio recording, screen recording with optional microphone narration, playback, and page attachments. |
| Turn speech into text | Optional AI transcription of audio recordings using your configured transcription service. |
| Draw and diagram | Excalidraw, PlantUML, Mermaid, heading-based mindmaps, and a page-link navigator. |
| Work outside a vault | Folder Navigator for ordinary folders and repositories, with editing, search, previews, Git, and optional AI. |
| Get contextual AI help | Local or hosted models, explicit page/file/folder context, inline assistance, and optional agent tools. |
| Keep control of your files | Local-only storage, Cloud Folder sync, Git, or encrypted Homebase sync. |
| Share or present | Browser reading site, clean printing/PDF output, Focus mode, and Audience mode. |

## Write, connect, and find your notes

Write in Markdown with formatting shortcuts, inline images, tables, code blocks, and links. Switch to reading view when you want to review or present a page. A table of contents and heading navigation keep longer documents manageable.

StillPoint's folder-per-page structure gives your notebook a visible shape. Browse the tree, jump through history or bookmarks, search the vault, or narrow your attention to a project subtree. Page tags help connect material across folders; the link navigator shows connections between pages.

Type `//` to find or create a page and insert its link without leaving your writing. The journal picker and “Where am I?” tools help you move between dates and understand the current page's place in the vault.

Themes, font sizing, reading width, Focus mode, Audience mode, and optional vi navigation let you shape the workspace around the way you work. An in-note calculator evaluates expressions and totals selected lines when your notes include numbers.

> **Screenshot placeholder 02 — Writing and reading**
> Suggested shot: the same page in editor and reading view, with headings, a table, links, and an inline attachment. A small inset can show the `//` page picker.
	
## Plan your days and projects

### Tasks stay with their context

Tasks live in your Markdown pages, alongside the decisions, meeting notes, and references that explain them. Give them priorities, tags, start dates, and due dates; nest subtasks when work needs breaking down.

The Tasks panel gathers work across the vault and lets you filter, review, and open the exact source line. The task editor separates the task title from its indented notes, while keeping the underlying page as plain text. The inspector gives you a compact view of the same details.

### Kanban turns those tasks into a board

Organize tasks into stages, drag cards between columns, choose manual ordering or sorting, and use filters and saved views to focus a board. Cards retain their connection to the original note and can show parent-task context and subtask progress. Font controls make the board and task editor comfortable to read, and remember your preferred sizes.

> **Screenshot placeholder 03 — Kanban and task editing**
> Suggested shot: a project board with three or four stages and a task editor beside it. Include a task with a short title and a few indented comments to show how notes and work fit together.

### A journal and calendar for the day-to-day

Daily pages give you a natural place for plans, logs, and quick captures. Navigate by date, start from a journal template, and use the calendar to review task dates alongside page activity. Optional AI day summaries can help you review what happened.

Tasks, Calendar, Link Navigator, and AI Chat can open in separate windows, with their own task-switcher identities and remembered geometry. Keep the views you need on another monitor while writing.

> **Screenshot placeholder 04 — A day in StillPoint**
> Suggested shot: the calendar beside a daily journal containing a short log, a due task, and an attachment. Show the date picker only if it adds useful context.

## Capture text, images, audio, and video

### Quick Capture and clipboard history

Capture an idea while working in another application. Quick Capture opens from a global hotkey, the Tools menu, or the command line, accepts text and images, and remembers your destination. Send something to today's journal or a chosen page without raising the whole workspace.

The optional Clipboard Manager keeps searchable history with previews and pinned items, so useful snippets and images are easy to retrieve.

> **Screenshot placeholder 05 — Capture without changing context**
> Suggested shot: Quick Capture over another application, plus a separate crop of the dark clipboard picker with a useful text preview. Use sample content without private clipboard data.

### Screen-region capture, annotation, and image editing

Freeze a display, select a region, and mark it up with arrows, shapes, highlights, freehand drawing, text, numbered markers, or pixelation. Copy the result, save a PNG, or attach it to the current writable page.

Open an existing image attachment in the image editor to annotate, rotate, zoom, and save it. Screenshots, bug reports, diagrams, and visual instructions can stay next to the note that explains them.

> **Screenshot placeholder 06 — Capture and annotate**
> Suggested shot: a selected region in the annotation window, using an arrow, numbered marker, highlight, and pixelation. Keep the toolbar visible so the tools are discoverable.

### Audio recordings and AI transcription

Record a voice note with microphone selection, an input meter, pause/resume, and a review step before saving. Attach the recording to a page or save it as a file, then play it back from your notes.

When you configure a transcription service, send a recording for AI transcription and copy or save the resulting text. This is optional and uses the server and model you choose in Audio preferences.

### Screen recording

Record a display with optional microphone narration, a countdown, and pause/stop controls. Review the recording before saving it as a page attachment or file. Tray controls and global recording shortcuts help when StillPoint is in the background. Screen recording currently captures the display and optional microphone, rather than system audio.

> **Screenshot placeholder 07 — Recording and transcription**
> Suggested shot: a recording review/player with a transcript beside it, plus a small crop of the screen-recording control bar. Use a short sample demonstration.

Recording depends on operating-system permissions and multimedia support. Screen recording currently serves local-vault workflows; Linux Wayland support also depends on the desktop's capture and shortcut portals. See [Recording help](sp/help-vault/Recording/Recording.md) for setup and limitations.

## Think visually

**Excalidraw** gives you a freeform drawing canvas for sketches, architecture, and visual explanations. Keep the editable drawing and a preview with the page, link drawing elements to pages, and optionally use AI to help iterate on a scene. The Excalidraw integration currently requires a local vault.

**PlantUML and Mermaid** provide dedicated source-and-preview editors, templates, exports, and optional AI assistance. Diagram source files stay with your notes, so the picture and its editable definition travel together.

> **Screenshot placeholder 08 — Sketches and source diagrams**
> Suggested shot: an Excalidraw sketch in one frame and a Mermaid or PlantUML source/preview editor in another. Use related diagrams from the same small project.

**Mindmaps** turn a page's heading structure into an editable visual outline. Add, rename, or reorganize branches and update the same Markdown document. Open the map alongside your note or in its own window.

**Link Navigator** explores relationships between pages. Use it to follow incoming and outgoing links and orient yourself in a connected project or knowledge base.

> **Screenshot placeholder 09 — Two ways to see structure**
> Suggested shot: a heading mindmap next to its source page, with a smaller separate view of Link Navigator. Make the distinction between a page outline and page-to-page links clear.

## Work in ordinary folders with Folder Navigator

Folder Navigator is a separate, Ranger-inspired companion for existing folders, documentation trees, and code repositories. Open a folder directly, keep its current structure, and bookmark useful roots on the vault bar. There is no vault conversion or import step.

- Browse a filesystem tree, filter a subtree, jump to filenames, and search file contents on demand.
- Preview Markdown, code, text, images, and PDFs where supported, and pin files in tabs.
- Edit Markdown with StillPoint's editor, reading view, headings, find tools, themes, and optional vi navigation.
- Work with Git repositories through changed-file diffs, staging, unstaging, pull, commit, and push controls.
- Ask AI about selected files or folders, then optionally promote a useful conversation into a vault chat.

Folder Navigator uses explicit **Save / Save All** and checks for external file changes. It has its own window and application identity and can remain open after the main StillPoint window closes.

Open it through **File → Open Folder Navigator**, a packaged launcher, or from source:

```bash
python -m sp.app.folder_navigator /path/to/folder
```

> **Screenshot placeholder 10 — Folder Navigator in a real repository**
> Suggested shot: the folder tree, two pinned document tabs, a readable Markdown preview, and the Git changes rail. Show a small diff or staged change to convey that this works with an ordinary repository.

See [Folder Navigator help](sp/help-vault/Folder-Navigator/Folder-Navigator.md).

## Choose where AI helps

Connect a local OpenAI-compatible model server or a hosted service. AI is optional: writing, navigation, tasks, and local files remain useful without it.

Use chat, inline writing help, diagram assistance, or audio transcription where they fit your workflow. Add specific pages, files, folders, or attachments as context. Chat reads the selected material when you send a message, including the current page's unsaved buffer; it does not require maintaining a local vector index.

Supported attachments can contribute extracted document text, and capable models can work with images. Optional agent tools can search, read, and propose changes to vault content through approval controls. Folder Navigator supports selected-file context but does not expose the vault agent tools.

Your configured service receives the prompts and context you send to it. Choose a local model when you want that processing to stay on your machine, or configure a hosted model when you prefer that service.

> **Screenshot placeholder 11 — AI with explicit context**
> Suggested shot: an AI conversation with visible page/file context selections and a useful answer about those sources. Avoid implying that the entire vault is uploaded automatically.

See [AI help](sp/help-vault/AI/AI.md) for model configuration, context, and tool behavior.

## Choose how your vault travels

Start with a local vault and choose a sync mode for that vault when you need one. Cloud Folder, Git, and Homebase are alternative approaches, each with different tradeoffs.

| Mode | How it works | Best fit and things to know |
| --- | --- | --- |
| **Local only** | Notes and attachments stay in a folder you choose. | Offline work and your own backup strategy. No StillPoint account or remote server is required. |
| **Cloud Folder** | Put the vault in a folder managed by a desktop sync service such as OneDrive or Google Drive. | Familiar file sync. Keep the vault available offline and work on one computer at a time to reduce conflicts. The provider handles transport and storage privacy. |
| **Git** | Use a repository and remote with explicit Get updates, Save changes, and Publish actions. | Reviewable diffs, history, named versions, and optional automatic backups. Authentication uses your Git/SSH setup. Vault files remain readable by the remote; Git mode does not provide Homebase encryption. |
| **Homebase** | Sync an offline local copy through a StillPoint server, uploading client-encrypted content. | StillPoint-native sync, access roles, and conflict/recovery tools. Keep the vault encryption passphrase safe; it is separate from the account login. |

Cloud Folder mode keeps runtime indexes and locking state out of the synced content. Git gives you explicit control over when to retrieve and publish work. Homebase stores encrypted content blobs and sync metadata on the server, while your working vault remains readable on your own disk.

Homebase includes conflict review and local recovery before incoming changes overwrite or delete files. These workflows support moving work between devices; they are not simultaneous live document coediting.

> **Screenshot placeholder 12 — Choosing sync and reviewing changes**
> Suggested shot: the vault sync-mode selector with its descriptions, paired with a Git diff or Homebase conflict/recovery view. Use demo server and repository names.

### Your own server, plus browser access

You can run the StillPoint backend yourself for Homebase or remote-vault access. Direct remote-vault access and encrypted Homebase sync are distinct workflows; see [Remote Vaults help](<sp/help-vault/Remote Vaults/Remote Vaults.md>) before choosing a setup.

The built-in **Web Server** also provides a browsable reading site with page navigation and attachments. Use clean **Print to Browser** output to print a page or subtree, or save it as a PDF through your browser. Browser reading and publishing are separate from encrypted Homebase sync.

See [Web Server help](<sp/help-vault/Web Server/Web Server.md>), [standalone server setup](README.md#running-as-a-standalone-server), and [server deployment files](packaging/server).

## Get started

### Install the desktop app

Get a package from [GitHub Releases](https://github.com/grnwood/stillpoint/releases):

- **Windows:** x64 installer. See [Windows installation notes](packaging/win32/INSTALL.md).
- **macOS:** Apple Silicon DMG, including StillPoint and the Folder Navigator companion. See [macOS notes](packaging/macos/README.txt).
- **Linux:** x64 Debian package for Ubuntu 24.04 or newer compatible systems, plus a portable ZIP. See [Linux installation notes](packaging/linux-desktop/INSTALL.md) for requirements.

Create or open a vault, write your first page, and try today's journal. Existing Zim and Obsidian notebooks can be brought in through the import tools. The built-in help vault includes workflow guides and a [keyboard shortcut reference](sp/help-vault/Shortcuts/Shortcuts.md).

AI needs a configured model service. PlantUML rendering may require Java and Graphviz, and OCR uses Tesseract. Recording needs the relevant desktop permissions and multimedia support; the help pages explain these optional setup steps.

### Your notes are ordinary files

A page is a folder containing a same-named Markdown file. Its attachments live beside that file, and child pages use child folders:

```text
MyVault/
  Projects/
    Launch/
      Launch.md
      architecture.excalidraw
      architecture.png
      voice-note.m4a
      Research/
        Research.md
  Journal/
    2026/
      12/
        18/
          18.md
```

Markdown is the primary page format, with legacy `.txt` pages also supported. You can inspect, copy, and back up your content using ordinary filesystem tools.

### Run from source

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r sp/requirements.txt
python -m sp.app.main
```

On Windows, activate the environment with `.venv\Scripts\Activate.ps1`. On macOS, use `python tools/run-macos-dev.py` from the activated environment when developing with microphone recording; the launcher supplies the application permission declarations.

The desktop starts its embedded backend automatically. For a standalone server, use the [server instructions](README.md#running-as-a-standalone-server), including authentication and storage configuration.

Quick Capture also accepts command-line input:

```bash
stillpoint --quick-capture --vault /path/to/vault --page :Projects:Ideas --text "An idea to revisit"
```

## Documentation and development

| Topic | Where to look |
| --- | --- |
| Writing, navigation, and modes | [Editor](sp/help-vault/Editor/Editor.md), [Navigation](sp/help-vault/Navigation/Navigation.md), [Modes](sp/help-vault/Modes/Modes.md) |
| Planning | [Tasks](sp/help-vault/Tasks/Tasks.md), [Calendar](sp/help-vault/Calendar/Calendar.md) |
| Media and visual work | [Attachments](sp/help-vault/Attachments/Attachments.md), [Recording](sp/help-vault/Recording/Recording.md), [Diagramming](sp/help-vault/Diagramming/Diagramming.md), [Mindmap](sp/help-vault/Mindmap/Mindmap.md) |
| Files, AI, and remote access | [Folder Navigator](sp/help-vault/Folder-Navigator/Folder-Navigator.md), [AI](sp/help-vault/AI/AI.md), [Remote Vaults](<sp/help-vault/Remote Vaults/Remote Vaults.md>) |
| Configuration and diagnosis | [Preferences](sp/help-vault/Preferences/Preferences.md), [Troubleshooting](sp/help-vault/Troubleshooting/Troubleshooting.md) |
| Operating a server | [Server setup](README.md#standalone-server-systemd-service), [Homebase retention](README.md#home-base-retention-janitor), [environment example](.env.example), [deployment files](packaging/server) |
| Tests and packaging | [Tests](README.md#tests), [PyInstaller builds](README.md#packaging-pyinstaller), [platform packaging](packaging) |

The desktop is built with **Python and PySide6**, with a **FastAPI** backend. The repository also contains browser-client code and the Excalidraw integration under `web-client/`; browser features have their own scope and do not replace every desktop workflow.

```text
sp/app/         Desktop application and companion windows
sp/server/      Backend, storage, and sync services
sp/help-vault/  Help pages shipped with the app
web-client/     Browser client and drawing integration
tests/          Automated tests
packaging/      Desktop and server distribution tools
```

## License and support

StillPoint is open source under the [Apache License 2.0](LICENSE).

Report bugs and share ideas through [GitHub Issues](https://github.com/grnwood/stillpoint/issues). If StillPoint is useful to you, you can support its development through [GitHub Sponsors](https://github.com/sponsors/grnwood) or [Ko-fi](https://ko-fi.com/grnwood).
