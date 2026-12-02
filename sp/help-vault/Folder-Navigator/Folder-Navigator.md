# Folder Navigator

With the folder tree focused, use `Ctrl+C` and `Ctrl+V` (`Cmd+C` and `Cmd+V` on macOS) to copy and paste selected files or folders. Paste uses the selected folder, or the containing folder of a selected file. Existing items are preserved and copies receive a `-Copy` suffix. The right-click menu also provides **Copy** and **Paste**.

Folder Navigator is StillPoint's detached, keyboard-first browser and editor for an ordinary folder. It is **Ranger-inspired**, meaning it is designed for fast filesystem movement and a keyboard-driven flow; it is not a clone of Ranger's column layout.

## Where It Fits

Your StillPoint vault is the home base for durable notes, decisions, journal entries, tasks, and links. A code repository or client folder often has a structure of its own that should not be rearranged into StillPoint pages.

Folder Navigator bridges those worlds:

1. Keep the thinking and project record in your vault.
2. Open the external working folder in Folder Navigator.
3. Browse, search, preview, and edit its files with familiar StillPoint behavior.
4. Move back to your vault for notes and context without importing or converting the external folder.

Each root opens in a separate process and has a folder-badged StillPoint application icon. Closing the main StillPoint window does not close an already running Folder Navigator.

## Opening and Pinning a Folder

From StillPoint:

- **File -> Open Folder Navigator…** chooses a root and launches it.
- **File -> Bookmark Folder Navigator…** chooses a root, adds a folder chip to the current vault's bookmark bar, and launches it.
- The arrow beside the main bookmark button also exposes **Bookmark Folder Navigator…**.
- Click a folder chip to launch that root again. Right-click it to reveal the folder in the system file manager or remove the shortcut.

Folder shortcuts in StillPoint are scoped to the current vault. They store an absolute path, not a copy of the external files. A missing path remains visible with a warning so you can remove it deliberately.

From a source checkout, launch the companion directly with:

```bash
python -m sp.app.folder_navigator /path/to/folder
```

## The Folder Tree

- Select a file to open it in the reusable preview tab.
- Press `Enter` or double-click to keep it open as a pinned tab.
- Press `Shift+Enter` to open it and move focus into the editor.
- Use the context menu to create a new file, bookmark a target, filter from a folder, reveal a target, copy its path, open a terminal, or hand a file to its default system application.
- **View -> Show Hidden Files** controls dotfiles and other platform-hidden items.
- A folder filter temporarily makes a subtree the visible navigation and search root. Press `Escape` in the tree to clear the filter; without a filter, `Escape` collapses the tree.

When vi mode is enabled, use `h`, `j`, `k`, and `l` in the tree. In an editor, the first `Escape` leaves insert mode without moving the cursor. Another `Escape` moves to column zero of the current line; at column zero, `Escape` returns focus to the tree and reselects the active file. Markdown status footers show the current heading line as `(Heading 2 - ##)`, with the corresponding level and marker.

## Quick Open, Search, and the Folder Picker

- `Ctrl+P` (`Cmd+P` on macOS) opens **Quick Open**, a fuzzy filename and relative-path picker.
- `Ctrl+Alt+V` opens the hierarchical folder picker.
- `Ctrl+Shift+P` opens the Folder Navigator command bar.
- `Alt+G` is an alternate command-bar shortcut.
- The Search rail performs an on-demand search across filenames and safely readable text content. It supports case-sensitive, whole-word, regular-expression, and include-ignored options.
- Repository roots add a **Git** rail after Search. It groups conflicts, staged changes, unstaged changes, and untracked files; supports multi-select Stage, Unstage, Add to `.gitignore`, and removal of untracked files; and keeps Pull, Commit, Push, and status refresh controls together in that rail. Hover a changed file for quick stage/unstage controls, or an untracked file to stage it or move it to Trash.

Quick Open maintains a filename-only SQLite catalog at `.sp_folder/catalog.sqlite3` under the selected root. It does not store file contents. Content search is performed only when requested and is not persisted as a content index. Hidden and Git-ignored paths are excluded by default from Quick Open and search, with controls to include them for the current operation.

For Git repositories, Folder Navigator automatically adds `.sp_folder/` to the root `.gitignore` so its private filename catalog is never offered as a working-tree change.

## Editing and Tabs

Folder Navigator reuses StillPoint's Markdown editor for Markdown files and a syntax-highlighted source editor for other safely decoded text files. It can also preview common images and PDFs when the installed Qt build supports them. Unknown, binary, oversized, or unsafe-to-decode files open in a details view with system-open and reveal actions.

- Use the standard Save shortcut for the active file; **File -> Save All** writes all dirty tabs.
- Saving is explicit. Folder Navigator does not autosave external files.
- A dot on a tab marks unsaved work.
- If a file changes on disk while your buffer also has edits, Folder Navigator asks before overwriting or reloading it.
- Closing dirty tabs or the window offers Save, Discard, and Cancel choices.
- `Ctrl+Tab` and `Ctrl+Shift+Tab` cycle tabs using StillPoint's familiar switcher.
- In a Markdown editor, `t` in vi navigation mode or `Ctrl+Alt+T` opens the heading picker, fixed in the editor viewport.
- The floating table of contents appears at the upper-right of both Markdown editing and reading views when the document scrolls and has multiple headings. It follows **Enable TOC Widget** in preferences, supports folding and copying heading links, and preserves its fold state when switching views.

### Reading View

If a large Markdown file opens in lightweight mode, use **Render Full Markdown** above the source to render the full document and enable the normal edit/reading controls. It uses your current buffer, including unsaved edits. If rendering fails, the source remains available and you can retry.

Normal **Copy** provides formatted HTML and a readable plain-text fallback in both Markdown views, matching StillPoint. Context menus also offer **Copy as Plain Text** and **Copy as Markdown**. Pasting back into a StillPoint Markdown editor preserves the underlying formatting and link targets.

For Markdown files, `Ctrl+Space` (`Cmd+Space` on macOS) or the bottom view button switches between editing and reading while preserving your source position. Reading uses this folder's local colors when theme colors are enabled.

Table hover previews appear only in Edit View. Reading View keeps tables inline without opening hover popups.

The book icon opens the same **Reading options** as StillPoint: centered reading widths, independent text sizing, line spacing, and subtle alternating table rows. These settings persist across sessions. The floating collapsible table of contents supports heading navigation and copying heading links.

The focus icon temporarily hides the folder rail, bookmarks, tabs, and chat. Press `Escape` or click it again to restore your layout. Use the copy icon on code blocks or tables to copy their source Markdown; the button briefly shows a checkmark and **Copied**.

Folder Navigator follows the global StillPoint vi-mode and vi-cursor preferences. The source editor supports navigation keys, selection, find, copy/cut/paste operations, opening a line, and `d` to delete a selection or the current line.

## Two Kinds of Bookmarks

The word “bookmark” appears in two related scopes:

- A **StillPoint folder shortcut** lives on the current vault's bookmark bar and launches an entire Folder Navigator root.
- A **Folder Navigator bookmark** lives inside one root and points to a file or subfolder there. File bookmarks open pinned tabs; folder bookmarks reveal the folder and can apply a subtree filter.

Keeping these scopes separate prevents an external file from being mistaken for a StillPoint page.

## Boundaries and Local State

Opening a folder does not make it a vault. Folder Navigator does not create StillPoint page folders, resolve vault page links, add files to the vault's search/RAG index, or start the embedded StillPoint API.

Window geometry, open pinned tabs, internal bookmarks, recent files, and related per-root state are stored in `~/.stillpoint_folder_navigator.json`. The filename catalog lives in the root's `.sp_folder` directory. Text edits and explicit new-file creation affect the selected folder; structural rename, move, and delete operations are intentionally not provided in the current version.
