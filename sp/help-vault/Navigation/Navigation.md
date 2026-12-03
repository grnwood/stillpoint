# Navigation

## Copy and Paste Pages
With the vault tree focused, press `Ctrl+C` and `Ctrl+V` (`Cmd+C` and `Cmd+V` on macOS) to copy and paste a page within the same vault. Copies include child pages and attachments. Select another page to paste beneath it, or paste while the source remains selected to create a sibling copy. Existing names receive a `-Copy` suffix. Read-only vaults block paste.

StillPoint is designed so you can move quickly once your vault grows. Start with the mouse while learning, then add shortcuts to stay in flow without breaking focus.

For visual structure work, see [:/Mindmap:Mindmap|Mindmap Mode].

## Vault Tree
The left sidebar shows your vault structure.
- Click a page name to open it while keeping focus in the tree. Press `Enter` to move focus into the editor.
- Expand/collapse folders with the arrow icons.
- Right-click for more options like rename or delete.
- You can right-click a folder/page and filter navigation from that point.
- Keyboard nav in the tree is selection-first:
  - `Alt+PgUp` / `Alt+PgDown` (or arrow keys while the tree is focused) moves selection only.
  - `Enter` opens the selected page and focuses the editor.
  - `Shift+Enter` opens the selected page and keeps focus in the tree.
  - `\` collapses the full tree.
- Filtering acts like a project-focused zoom:
  - The app treats that location as your working context.
  - Tasks, jump dialogs, and link pickers follow that filtered scope.

## Search Results
Search results use the same explicit open behavior as the tree:
- Arrow keys move the result selection.
- `Enter` opens the selected result and focuses the editor.
- `Shift+Enter` opens the selected result and keeps focus in the search results.
- Double-click opens the result and leaves the matched editor line selected so it is easier to spot.

## Quick Ways to Move Around
- `Ctrl+J`: jump to a page quickly.
- `Ctrl+Shift+P`: open Command Bar (pages, commands, settings).
- `Alt+Left` / `Alt+Right`: back/forward in history.
- On macOS, use `Cmd+[` / `Cmd+]` for back/forward in history.
- `Alt+Home`: go to your home page.
- `Alt+PgUp` / `Alt+PgDown`: move selection through the current nav list (open with `Enter` or `Shift+Enter`).

## Quick Switchers
- `Ctrl+Tab`: cycle through recent pages so you can jump back to something you were just working on.
- `Ctrl+Shift+Tab`: cycle backward through recent pages.
- `Ctrl+Alt+T`: open page headings so you can jump to a section in the current page.
- `Ctrl+Alt+V`: open the quick vault picker so you can browse the current vault tree in an overlay without leaving the editor.
- These are great when you want to stay in the editor and move without touching the mouse.

Recent pages (`Ctrl+Tab`):
![paste_image_001](./paste_image_001.png)

Topics/headings (`Ctrl+Alt+T`):
![paste_image_002](./paste_image_002.png)

Quick vault picker (`Ctrl+Alt+V`):
- Opens the current vault tree centered over the editor.
- Matches the same filtered tree view you see in the main navigator.
- Highlights the current page.
- Use `j/k` or arrow keys to move, `l` to expand, `m` to collapse, `\` to collapse the entire popup tree back to the top, and `Enter` to open the selected page.
- In VI mode, press `v` from normal mode to open it.

## Keyboard-First Flow
You do not need to memorize everything at once. A strong starter flow is:
- Use `Ctrl+J` to jump directly to pages.
- Use `Ctrl+Shift+P` for commands instead of hunting in menus.
- Use `Alt+Left` / `Alt+Right` to move through your recent context.
- On macOS, use `Cmd+[` / `Cmd+]` for recent-context back/forward and leave `Option+Left/Right` for normal text movement.
- Use `Alt+Home` when you want a consistent reset point.

As these become habits, navigation feels much faster and more focused.

## Bookmarks Bar
The top toolbar includes bookmarks so important pages and working folders are always one click away.
- Use `Ctrl+Alt+B` to add or remove a bookmark for the current page.
- Use the bookmark button's arrow or `File -> Bookmark Folder Navigator…` to pin an external working folder to the current vault. The folder chip reopens Folder Navigator at that folder.
- Right-click a folder chip to reveal it in your file manager or remove the shortcut. Folder shortcuts store only the path and stay scoped to this vault.
- Use bookmarks for your daily start points (for example: Today page, active project, weekly review).
- The bookmark strip can scroll left/right when you have many saved pages.
- Bookmarks are great for staying on point across sessions.

Folder shortcuts launch a separate companion rather than navigating the current vault. See [:Folder-Navigator|Folder Navigator] for the complete external-folder workflow.

## Tags
Tags help group related pages.
- Page tags use `#tagname` and can appear anywhere in a page (task lines are ignored).
- Task tags use `@tagname` and stay scoped to tasks (on task checkbox lines).
- Tag picker: type `/# ` in the editor to browse existing page tags and insert one.
- Task tag picker: type `/@ ` on a task line to browse existing task tags and insert one.
- Click a tag in the Tags panel to see all pages with that tag.
- Use tags to organize by project, topic, or status.

Example:
```markdown
# Project Plan

Status: #active #project

- [ ] Research phase @task1
- [ ] Design phase @task2
```

## Search
Find anything in your vault quickly.
- Type in the Search box to scan all pages.
- Search looks in page titles and content.
- Use quotes for exact phrases: `"project plan"`
- Results show matching pages with snippets.
- Keyboard flow in results: `Enter` opens and focuses editor; `Shift+Enter` opens and keeps focus in results.

## Link Navigator

Right-click a panel icon in the top toolbar (Tasks, Calendar, Link Navigator, Map, AI, or the Attachments paperclip) and choose **Open in New Window** for a separate window. Left-click still reveals the panel in the right rail. The toolbar's default Qt visibility menu is disabled.

Explore connections between pages.
- Shows a graph of how pages link to each other.
- Backlinks show which pages reference the current page.
- Left-click a node or its label to open it. Drag blank canvas with the left or middle mouse button to pan; blank left-clicks do not open a menu.
- In a detached Link Navigator window, opening a node loads the page in the main editor while keeping the navigator in front and focused.
- The detached Link Navigator runs as a separate application window/process, available in the OS task switcher (Alt+Tab or Cmd+Tab) with the Link Navigator badge on the StillPoint icon. Reopening it surfaces the existing window. It remembers its size and position for the vault; closing it does not quit StillPoint.
- Plain mouse-wheel or vertical trackpad scrolling zooms around the pointer. **Shift+scroll** pans left/right; **Ctrl+scroll** pans up/down (Command also works on macOS). **Shift+right-drag** pans horizontally without opening a menu. Left-dragging blank canvas or middle-dragging pans freely.
- Right-click the graph or raw-link view for its menu. The four arrow buttons navigate **Back**, **Forward**, **Up to parent page**, and **Down to child page**. **Home** and the graph/raw-view switch are available below them. These controls work in both the attached right rail and the separate Link Navigator window.
- Optional views can include attachments and raw link details.

## Command Bar
Quick access to everything.
- Press `Ctrl+Shift+P` to open.
- Type to search pages, commands, or settings.
- Examples: type "new page" or "preferences".

## Tips
- Use the vault tree for browsing.
- Use search for finding specific content.
- Use tags for ongoing projects.
- Use tree filtering to zoom into a subproject and reduce noise.

- In VI normal mode, press `Shift+V` to open **Where am I?** and see the current page’s parents and children. It is also available from **View → Where am I?** and the command palette.
