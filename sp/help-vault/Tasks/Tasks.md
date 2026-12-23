# Tasks

## Separate Tasks Window

Right-click the Tasks icon in the top toolbar and choose **Open in New Window**. The Tasks window runs in its own process with a task badge on the StillPoint icon, so it can be selected independently in Alt+Tab (Cmd+Tab on macOS). Reopening surfaces the existing window. Its last size and position are saved for the vault, and closing it leaves StillPoint running.

Task editing, indented notes, dates, tags, and undo remain available. File reads and task changes go through the running StillPoint instance, retaining its authentication and saving pending page edits before task mutations. Mouse navigation and Shift+Enter keep the Tasks window in front; Enter opens the task in the main editor. Vault and navigation-filter changes are synchronized when the window is refreshed or activated.

## What Are Tasks?
![paste_image_001](./paste_image_001.png)

Tasks are checkboxes inside your notes.
- Keep planning and execution in the same place.
- No separate task app required.
- Every task stays connected to its original page context.

## Task Syntax
Fast entry:
- Type `()` then space to create a new task.
- Type `(x)` then space to create a completed task.
- Press `F12` on a task line to toggle done/undone in any editor mode. In vi navigation mode, `Space` does the same thing.
- Press `Ctrl+Alt+E` on a task line to open the Task Editor in any editor mode. In vi navigation mode, you can use `e` instead.

Task line options:
- `@tag` for task categories (example: `@work`, `@email`)
- `>YYYY-MM-DD` for start date
- `<YYYY-MM-DD` for due date
- `!`, `!!`, `!!!` for priority emphasis

Example:
```markdown
# Project Tasks

- [ ] Research competitors @work !! >2026-02-10 <2026-02-14
- [x] Set up kickoff meeting @team
- [ ] Write report @writing ! <2026-02-20
```

- Use `Ctrl+D` to insert dates quickly from a date dialog.
- The date input supports natural language like `today`, `tomorrow`, and `next week`.

## Task Panel
![paste_image_002](./paste_image_002.png)

The Tasks panel shows all tasks from your vault.
- Activate a task to jump straight to the page and line.
- Double-click on the priority/checkbox column to toggle completion.
- Click or double-click date columns to update start/due dates quickly.
- Use the search box to filter tasks.
- While editing, use `Ctrl+\` to jump focus to Tasks quickly.
- Fast keyboard flow: `Ctrl+\` -> type search text -> arrow keys -> `Enter` to jump and focus editor.
- Use `Shift+Enter` to jump but keep focus in the task list.
- The same `Enter` / `Shift+Enter` behavior applies in both the main Tasks panel and the Calendar tab's task list.
- Open the Tasks panel in its own window (`View -> Open Task Panel Window`) to keep it on a second monitor.

## Keyboard Actions

When focus is in the task list:

- `Space`: complete or reopen selected tasks.
- `E` or `F2`: edit task text, indented notes, status, priority, dates, or tags.
- `D` / `S`: open the due/start date menu.
- `[` / `]`: move the due date one day; hold `Shift` to move one week.
- `P`: cycle priority.
- `T`: edit tags.
- `R`: remove task indicators and convert the selected task to a plain dash item.
- `Delete`: delete after confirmation.
- `Ctrl+Z`: safely undo the last Tasks-panel change when the affected pages have not changed.
- `?`: show the contextual shortcut reference.

Task-list edits keep keyboard focus in the list. If an edit removes the current row, the next row at the same position is selected, so repeated completion and cleanup commands can continue without refocusing the pane. Changes to the page already open in the editor are refreshed together after a short pause rather than flashing the editor after every command.

While the task search box has focus, letters including `j`, `k`, `e`, `d`, and `t` type normally. Task commands and vi list navigation stay inactive there. Press `Enter` to apply the search and select the first matching task, or use `Up` / `Down` to move into the results. With no matches, focus stays in search. For server results, focus moves once the reply arrives unless you have started typing again or moved elsewhere. Background refreshes do not take focus away from search.

The Tasks list keeps up to **10 task edits** for undo and redo during the current session. Use `Ctrl+Z` / `Ctrl+Y` (`Cmd+Z` / `Cmd+Y` on macOS), or `u` / `y` in vi mode. `Ctrl+Shift+Z` / `Cmd+Shift+Z` also redoes. This includes completing a task after its row disappears, changing its fields, and creating a task. A new edit after undo replaces the redo branch. Press `h` or choose **Task Edit History (H)** to see the retained edits, their Applied/Undone state, counts, and next undo/redo actions in a read-only window. History is scoped to the current vault.

Right-click a task in Tasks, the calendar task list, or a Markdown editor and choose **New task** to open a blank task with its tags prefilled. Creation uses **Store new todos in** under Preferences → Tasks: today's journal by default, or the configured custom page. Saving appends the new task at the bottom; it does not replace the task you right-clicked.

The task editor opens beside the selected row and shows page locations with colon paths. The task title and notes have separate fields, with the notes inset beneath the task. Each note line implies one level of indentation in the Markdown page; `Tab` moves focus between fields. Use `Ctrl+D` (`Cmd+D` on macOS) or `Meta/Win+D` to open the date picker at the text cursor when that shortcut is available from the desktop. The popup uses the main Markdown editor and its vi cursor setting. In vi navigation mode, `dd` or `Delete` removes the current note line and `u` undoes the edit. Only immediately following indented notes (tabs or spaces) load with the task; the next task, heading, or unindented text ends its scope. Nested tasks keep their own notes outside the popup. Task-to-page Move is not offered in the editor.

With the task input focused in vi navigation mode, `Space` toggles completion without changing the text. In insert mode it types a space; the notes field does not get the completion shortcut. Press `o` from the task input to start a new first note line in insert mode, above any existing notes. An untouched draft line is excluded from saved notes and does not count as an unsaved edit. Discarding the editor leaves the original task and notes unchanged.

On macOS, the date picker opens above the task editor in fullscreen as an owned modal dialog. Selecting a date or cancelling returns focus to the note without leaving fullscreen.

`Ctrl+Shift+J` / `Ctrl+Shift+K` cycle fields in displayed order, including the Page / Line link. In vi mode, use `j` / `k` on Status or Priority to choose values; in an open dropdown, the vi navigation shortcuts also move through values and `Enter` selects. In the text fields, `Up` / `Down` move within the text. The yellow `INS` indicator in the status bar shows when vi insert mode is active: use `h/j/k/l` or `w/b` to navigate and `i` or `a` to insert. `Esc` leaves insert mode while keeping your edits and cursor position. Another `Esc` moves to column zero; `Esc` at column zero closes the popup. `Ctrl+Enter` (or `Cmd+Enter` on macOS) saves the task and closes the editor; the Save button does the same. When closing an edited task with `Esc` or Cancel, choose **Save changes** or **Forget changes**; `Esc` dismisses that prompt and keeps editing. Unchanged tasks close immediately. `Esc` dismisses an open dropdown first. Tab to the Page / Line link and press `Enter` to open the source, or press `g` from a text field in vi navigation mode. Start and Due accept ISO dates, words such as `tomorrow` and `fri`, relative values such as `+3d`, and `clear`; press `Enter` in either field to open its calendar. The editor's urgency badge and Due field use the same overdue/today/tomorrow colors as the Tasks list and update as you edit. Priority retains its own color. Tags autocomplete from known vault-wide tags.

In the main Markdown editor, press `F12` to complete or reopen the task on the cursor line, or press `Ctrl+Alt+E` to open its Task Editor. In vi navigation mode, `Space` and `e` are the shorter equivalents. Vi navigation mode also shows a pencil button in the left rail when the mouse is over a task; select it to open the same Task Editor for that line. Press `Ctrl+Alt+R` to remove task indicators from the task at the cursor or every selected task; the task marker, tags, priority, and start/due dates are stripped and each line becomes a plain dash item. In vi navigation mode, bare `r` is the shorter equivalent for the current task. In the Tasks pane, use `R` on the focused task or choose **Remove Task Indicators** from its context menu. The button is hidden in vi insert mode.

In the task editor's vi navigation mode, `o` on the task title focuses Notes. Empty notes enter insert mode immediately; existing notes stay in navigation mode so you can choose a line first. Within Notes, `o` opens a line below and `O` opens a line above the current note.

## Process Quick Captures

Choose **Tools > Process Quick Captures…** from any page to work through captures in the main editor. StillPoint opens each source page, highlights the complete capture, and keeps keyboard focus in a narrow processor immediately to the right of the editor. At the screen edge it uses the rightmost available position. Closing it restores your original page and cursor.

The default **Active sources** scope includes the configured capture page and journal pages within one week of the selected Calendar date. Other scopes cover only the configured page, only that Calendar range, or every Quick Capture page in the vault. The processor reports captures outside a bounded scope.

- Press `M` to focus the inline Move page picker. It searches the complete page index and moves the timestamp, body, attachments, and trailing horizontal rule together without opening another dialog.
- `Up` / `Down` navigate captures; vi mode also supports `j/k`.
- In the page picker, vi mode uses `Ctrl+Shift+J/K` (on macOS: `Control+J` / `Control+K`) to navigate suggestions and `Enter` to select one. Suggestions are never selected automatically, and `Esc` clears the search.
- `Ctrl+Z` safely undoes the most recent processing action.

There is no processed marker and no Keep, Delete, or Make Task action: a capture remains pending until it is moved.

## Filtering Tasks
- Type keywords to find specific tasks.
- Use tags like `@work` or `@personal`.
- Type `/@ ` on a task line to insert a task tag from the picker.
- Use start/due dates to narrow time-based work.

Example filters:
- `@work` - show work-related tasks
- `meeting` - show tasks mentioning meetings

## Task Date Formats
Use date markers directly in task lines:
- `>YYYY-MM-DD` = starts on/after date
- `<YYYY-MM-DD` = due by date
You can include both on the same task line.

Example:
```markdown
- [ ] Draft proposal >2026-02-10 <2026-02-14
```

## Actionable Tasks
The 'Show tasks you can act on now' toggle hides:
- Completed tasks
- Tasks with unfinished subtasks
- Tasks marked as non-actionable (like @wait)

## Organizing Tasks

- Group related tasks under headings.
- Use `@tags` for task categories (page tags use `#tags`).
- Create separate pages for big projects.

Example nested tags:
```markdown
# Launch Plan

Tags: #launch #marketing

- [ ] Write announcement @writing
  - [ ] Review copy @review
  - [ ] Schedule post @social
- [ ] Collect feedback @research
```

### Task Board

Enable **Use boards in Tasks** under Preferences → Tasks and define the stage tags there. Then click the Kanban icon beside the date range calendar in the Tasks tab. The board opens in a separate process and stays open if StillPoint closes. Its current filter is saved per vault. Choose a named preset from **Saved filters**, or enter a filter and click **Save filter** to keep it for later. **Delete preset** removes the selected preset while leaving the current filter in place.

Opening Kanban from Tasks copies the highlighted tag-picker tags into the board filter, separated by spaces—for example, `@project @phase1`. This also updates an already-running board. With no tags highlighted, the board's text/tag filter opens empty.

Board stage tags and **Store new todos in** appear only while boards are enabled. New todos default to **Today's journal page**; choose **Custom page** and enter a page such as `:INBOX` to use another destination in the board's vault.

Click the `+` beside a column's date filter, or right-click empty space in the column and choose **New task**. The Task Editor opens ready to type, with the column's stage and active non-stage filter tags filled in. Page / Line shows the destination and planned insertion line. Save appends the task and its indented notes at the bottom of the page without adding a Tasks heading; cancelling leaves the page untouched. Creating in Done starts with the task marked complete. A saved task is selected if it matches the current filters; otherwise the status bar reports that it was saved but is hidden. The red `×` beside the editor's urgency badge closes it with the usual save-or-forget prompt.

You can also press `n` from the current column (including an empty one), or right-click a card and choose **New task**. In the board search field, `n` continues to type normally.

Enter tags such as `@projectx @phase1` in the board filter to show tasks with **both** tags; add ordinary words to search task text. **Unsorted** contains matching open tasks without an explicit stage tag. The middle columns use the configured stage tags. **Done** contains completed tasks. Tags inherited from a parent task can match the filter, but the board reads a stage tag from each task's own line.

Drag a card within or between columns. A dashed card-sized target shows the insertion point at the top, between cards, or at the bottom of a column. The pointer carries a shadowed image of the card while dragging. The board saves card order per vault. Each card includes a clickable source page/line link. Press `g` or choose **Go to task (G)** from the context menu to open that exact source line in StillPoint. **Move to** places the card at the end of another column. Cross-column moves rewrite the task's stage tag in its source page; moving to Done checks its checkbox, and moving from Done reopens it. Double-click a card to edit it. Boards currently work with local vaults.

The board keeps its own **10-action undo/redo history** during the current session. This covers card moves and manual reordering, completion and reopening, additions, deletions, and edits to task text, notes, dates, priority, and tags. Grouped moves count as one action. Use the **Undo** / **Redo** buttons, the right-click menu, `Ctrl+Z` / `Ctrl+Y` (`Cmd+Z` / `Cmd+Y` on macOS), or `u` / `y` while the board has focus. `Ctrl+Shift+Z` / `Cmd+Shift+Z` also redoes. Search and task-editor fields keep their normal text undo. Filters, sorting, and display settings are outside this history. A new task change after undo replaces the redo branch. Undo and redo check source pages for intervening changes before restoring them.

Open **History** from the toolbar or right-click menu, or press `Shift+H`, to inspect the board's last 10 changes. The read-only popup shows Applied/Undone state, counts, and the next undo and redo actions, and stays updated while open. `h` still moves left, and `Ctrl+Shift+H` / `Cmd+Shift+H` still moves cards left. The board's searchable `?` popup and the main keyboard reference share the same board bindings.

Use `Left` / `Right` or `h` / `l` to move between visible columns, including empty ones. The focused column has an accent outline; in an empty column, press `n` to create a task there. `Enter` edits the current card in a populated column. Keyboard focus remains in the same column after board refreshes. `Ctrl+Shift+Left` / `Right` or `Ctrl+Shift+h` / `l` moves the focused card to the adjacent column, including empty columns; selecting multiple cards moves them as a group.

Moving right from the last active column completes the card or selected group, even with **Show done** unchecked. The card slides right and a green **Moved to Done** confirmation appears. With Done hidden, focus stays in the source column so you can keep working. **Undo** restores the completed cards.

Extend the card selection down with `Shift+N` or up with `Shift+U`, just like `Shift+Down` / `Shift+Up`. `Shift+J` / `Shift+K` also work. Reversing direction shrinks the range until you reach its starting card, then extends it on the other side.

Sort the focused column with `Shift+S` for start date, `Shift+D` for due date, or `Shift+P` for priority. Repeated presses cycle dates through earliest first → latest first → off, and priority through highest first → lowest first → off. Each column has one active sort; choosing a different field starts its cycle. The **Start**, **Due**, and **!!** controls show `off`, `↑`, or `↓`, and the active control is highlighted. Clicking a control follows the same cycle. Off restores manual card order, equal values keep manual order, and undated cards remain last in either date direction.

On the selected card, `Tab` focuses its page/line link and `Enter` opens it. `Shift+Tab` returns to the card, where `Enter` edits the task. The card colors and relative date/priority badges match the Tasks list: overdue is red, due today is orange, and due tomorrow (`1d`) is yellow. Urgent due dates take precedence over priority colors, and selection retains the task's color.

Only one task board runs at a time. Opening Task Board again restores and raises the existing board, retaining its vault, filters, and selection.

`Esc` clears the text and date filters and selects the first card in the first visible column containing cards. Start typing `@tag` or a search word to focus the text filter; card action and navigation keys keep their shortcuts until the filter has focus. `/` focuses search without inserting a slash; `Ctrl+F` (`Cmd+F` on macOS) also focuses search, and `f` opens saved filters. Press `Enter` or `Tab` from search to apply the filter immediately and focus the first matching card. With no matches, `Enter` keeps focus in search. On a card, `o` opens the task editor ready to add a new first note line.

Hover over a board card or a row in Tasks to inspect the full task, its immediately following indented notes, status, priority, tags, dates, and source page in a terminal-style key/value table. The same preview works in attached, detached, and full-screen task panels. It opens beside the pointer on the current monitor, scrolls long notes, and leaves keyboard focus on the task list. Notes load in the background; nested tasks keep their own notes separate.

While the inspector is visible, `Tab` moves focus to its Page / Line link and `Enter` opens that task's exact source line. Further `Tab` / `Shift+Tab` presses cycle its links, including completion and parent tasks; `Esc` returns to the task list. In vi mode, `g` goes directly to the inspected task (or the selected task when no inspector is open). The task title, urgency badge, and Due value carry the same date and priority colors as the board cards.

## Tips
- Keep tasks near the notes they relate to.
- Use the Task Panel daily to review and reschedule.
- Review your task list daily.
- Use dates for time-sensitive items.
- Keep priorities simple (`!`, `!!`, `!!!`) so high-signal items stand out.
- Print tasks when you need a clean review or shareable summary.
