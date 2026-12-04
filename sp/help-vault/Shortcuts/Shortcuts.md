# Shortcuts

<!-- StillPoint shortcut platform: template -->
<!-- StillPoint shortcut platform notice -->

## Global Shortcuts

These shortcuts work while StillPoint is running, even when another app has focus. Open **Help → Keyboard Shortcuts** for your configured keys. The defaults and settings below cover the desktop capture tools. See [:Recording|Recording and desktop capture] for the full workflow.

| Action | Default | Change in Preferences |
| --- | --- | --- |
| Capture a screen region | `Alt+Shift+S` | **Screen Capture** |
| Start a standalone audio recording | `Control+Alt+Shift+A` | **Audio** |
| Start screen recording | `Control+Alt+Shift+R` | **Video / Capture** |
| Pause or resume a screen recording | `Control+Alt+Shift+P` | **Video / Capture** |
| Stop a screen recording and open review | `Control+Alt+Shift+S` | **Video / Capture** |
| Show clipboard history | `Ctrl+Shift+Z` after enabling Clipboard Manager | **General → Clipboard Manager** |

Recording defaults use the physical Control key on macOS. The tray shows configured keys beside its actions. Screen recording pause and stop apply during a screen recording. **Preferences → General → Capture** also has global keys for **Quick Capture** and **Focus StillPoint**. Clear a binding to disable its global hotkey.

## Essential Shortcuts
These shortcuts will speed up your workflow:

### File Operations
- `Ctrl+S`: Save the current page
- `Ctrl+N`: Create a new page
- `Ctrl+J`: Open a page (jump to page)
- `Ctrl+Alt+D`: Open the journal date jump popup
- `Ctrl+Alt+J`: Open bookmarked pages picker
- `Ctrl+Alt+V`: Open the quick vault picker (`\` inside it collapses the whole popup tree back to the top)
- `Ctrl+Shift+S`: Save all open pages

### Editing
- `Enter` (cursor on an image block): Open that image in the image editor in StillPoint or Folder Navigator, including vi navigation mode
- `Ctrl+Z`: Undo
- `Ctrl+Y`: Redo
- `Ctrl+X`: Cut
- `Ctrl+C`: Copy
- `Ctrl+V`: Paste
- `Ctrl+A`: Select all
- `Ctrl+F`: Find in page
- `Ctrl+H`: Replace in page

### Calculate Math
- `Ctrl+Shift+E`: Calculate the current line or selected expression; insert or update the answer after `=`. For example, `8 + 16 + 16 =` becomes `8 + 16 + 16 = 40`.
- With multiple lines selected, the same shortcut inserts `Total = …` beneath the selected lines. Include a previous total in the selection to update it. Blank lines are ignored; invalid lines leave the note unchanged and report an error in the status bar.
- On a `total =` line, the shortcut totals the contiguous rows above it without a selection. Labels with trailing amounts work: `one 25`, `two 25`, and `three 75` give `total = 125`. A blank line, heading, or previous total marks the start of the group.
- Works in normal editing and vi navigation/insert modes. Each calculation is one undo step (`Ctrl+Z`, or `u` in vi navigation mode).
- Supports decimals, parentheses, implicit multiplication such as `(55)(5*5)`, powers, numeric percentages, and `sqrt`, `abs`, and `round`.
- Also available from **Format → Calculate Math**, the editor context menu, and the main window's command palette. See [:Editor] under **Calculate Math** for examples, rounding rules, and limits.

### Navigation
- `Alt+Left`: Go back
- `Alt+Right`: Go forward
<!-- StillPoint shortcut macos-only:start -->
- On macOS: `Cmd+[` goes back and `Cmd+]` goes forward
<!-- StillPoint shortcut macos-only:end -->
- `Alt+Home`: Go to home page
- `Ctrl+Tab`: Cycle forward through recent pages
- `Ctrl+Shift+Tab`: Cycle backward through recent pages
<!-- StillPoint shortcut macos-only:start -->
- On macOS: `Control+Tab` / `Control+Shift+Tab` (the physical Control key, not Command) cycle recent pages, since Cmd+Tab is reserved by macOS for app switching
- Use `Control+J` / `Control+K` (the physical Control key, not Command) for vi navigation controls
<!-- StillPoint shortcut macos-only:end -->
- `Alt+PgUp` / `Alt+PgDown`: Move file-nav selection up/down
- `Enter` (file nav selected): Open selected page and focus editor
- `Shift+Enter` (file nav selected): Open selected page and keep focus in file nav
- `Enter` (search result selected): Open selected result and focus editor
- `Shift+Enter` (search result selected): Open selected result and keep focus in search results
- `\` (file nav focused): Collapse the whole tree
- `Ctrl+Alt+T`: Open heading picker
- `Ctrl+Shift+P`: Open command bar
<!-- StillPoint shortcut macos-only:start -->
- On macOS: `Control+Shift+P` (the physical Control key, not Command) also opens the command bar, same as `Option+G`
<!-- StillPoint shortcut macos-only:end -->
- `Ctrl+L`: Insert link
- `Ctrl+Shift+L`: Insert link to new page

### Calendar
- `Alt+D`: Open today's journal page
- `Ctrl+Alt+D`: Open the jump-to-journal-date calendar popup
- In the Calendar tab, arrow keys move the selected day and `Enter` opens that day in the editor
- `Shift+Enter` opens the selected day but keeps focus in the Calendar panel
- In the Calendar headings/subpages/pages lists, `Enter` opens the selected item and focuses the editor
- In the Calendar headings/subpages/pages lists, `Shift+Enter` opens the selected item and keeps focus in Calendar
- In vi mode, `h/j/k/l` also navigate the calendar, `Shift` plus arrows or vi keys extends a date range, `t` jumps to today, `/` moves into headings and subpages, and `Esc` returns focus to the calendar grid

### Tasks
- `F12` (cursor on a task in the editor): Toggle task completion in any editor mode
- `Ctrl+Alt+E` (cursor on a task in the editor): Open the Task Editor in any editor mode
- `Ctrl+Alt+R` (cursor on or selection containing tasks in the editor): Remove task markers, tags, priority, and dates while retaining each task's text
- `Space` / `E` (cursor on a task in editor vi navigation mode): Toggle completion / open the Task Editor
- `Ctrl+\`: Focus tasks search
- `Enter` (task selected in Tasks or Calendar task list): Open task target and focus editor
- `Shift+Enter` (task selected in Tasks or Calendar task list): Open task target and keep focus in the task list

### Panels
- `Ctrl+Shift+Space`: Cycle focus between panels
- In Tags, `Tab` moves from search through matching tag chips and then through page results; `Shift+Tab` moves back
- On a focused tag chip, `Enter` or `Space` toggles the tag filter
- In vi mode, `h/k` and `j/l` move backward and forward through matching tag chips
- In Tags page results, `Enter` opens the page and focuses the editor; `Shift+Enter` opens it while keeping focus in Tags
- `F11`: Toggle fullscreen
- In the Map tab, `Ctrl+Enter` opens the selected node and focuses the editor; `Shift+Enter` opens it and keeps focus in the Map
- In the Map tab, `Alt+Up` / `Alt+Down` zoom in/out around the selected node (Map-active scope)
- In the Map tab, `Alt+J` / `Alt+K` also zoom in/out around the selected node
- In the Map tab, `Ctrl++` / `Ctrl+-` also zoom the map around the selected node instead of changing editor font size
- In the Map tab, `f` fits the currently visible map as tightly as possible in the viewport
- In the Map tab, `Alt+[` filters to the selected subtree and `Alt+]` clears the filter
- In the Map tab, `Alt+Enter` starts editing the selected node name
- In the Map tab, `Ctrl+Space` toggles the selected node note popup
- In the Map tab, `Space` folds or unfolds the selected node; on the root/title node it hides or shows the H1 branches
- In the Map tab, `Esc` collapses the map back to the root/title node and centers it
- In an open Map note popup, `Up` / `Down` scroll by line and `Left` / `Right` close the popup
- In an open Map note popup with VI mode enabled, `j` / `k` scroll by line, `Ctrl+Shift+J` / `Ctrl+Shift+K` (on macOS: `Control+J` / `Control+K`) scroll by page, and `h` / `l` close the popup

### Special
- `Ctrl+.`: Open preferences
- `Ctrl+Shift+F`: Search across all pages

## VI Mode Shortcuts
If VI mode is enabled:
- `Esc`: Return to navigation mode
- `i`: Insert before cursor
- `a`: Insert after cursor
- `o`: Open new line below
- `O`: Open new line above
- `h/j/k/l`: Move left/down/up/right
- `Shift+H`: Select left
- `Shift+L`: Select right
- `Shift+N`: Select down
- `Shift+U`: Select up
- `0` or `q`: Jump to line start
- `^`: Jump to first non-blank character
- `$` or `;`: Jump to line end (`:` selects to end)
- `w`: Next word
- `b`: Previous word
- `g`: Go to top of file
- `Shift+G`: Go to bottom of file
- `/`: Find forward
- `?`: Find backward
- `n`: Repeat last find
- `*`: Find word under cursor (forward)
- `#`: Find word under cursor (backward)
- `t`: Open heading picker
- `v`: Open quick vault picker (`\` inside it collapses the whole popup tree back to the top)
- `Shift+V`: Open **Where am I?** to see the current page’s parents and children (also available in the command palette and **View → Where am I?**)
- In **Where am I?**, use `Up`/`Down` or `k`/`j` to select a page and `Enter` to open it. The outlined row starts on the current page.
- `f`: Open bookmark picker
- `e`: Edit the task on the cursor line
- `r`: Remove task indicators and turn the cursor-line task into a plain dash item
- `c`: Copy selection or current line
- `x`: Cut selection or current character
- `d`: Delete selection or current line
- `p`: Paste
- `u`: Undo
- `y`: Redo
- `.`: Repeat last edit
- `-`: Insert horizontal rule (`---`) when cursor is at position 0 on an empty line
- `m`: Move selected text to another location, or move the current page when nothing is selected
- `Ctrl+Shift+L`: Copy link or heading (also stores it for `p`)
- `Alt+h/j/k/l`: History navigation (back/forward/down/up)
<!-- StillPoint shortcut macos-only:start -->
- On macOS, prefer `Cmd+[` / `Cmd+]` for back/forward outside vi mode because `Option+Left/Right` is reserved for word-wise cursor movement
<!-- StillPoint shortcut macos-only:end -->
- With a selection: `-`, `*`, `>` apply list or quote styles
- While file nav is focused: `j/k` move down/up, `h/l` collapse/expand

## Tips
- Use the command bar (Ctrl+Shift+P) to discover more actions.
- Shortcuts can be customized in Preferences.
- Practice a few shortcuts daily to build muscle memory.

In the **Open Vault** picker, `j` moves down and `k` moves up when VI mode is enabled. Press `Enter` to open the selected vault.
