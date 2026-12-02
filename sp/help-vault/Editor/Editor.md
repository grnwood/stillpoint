# Editor

StillPoint’s editor is a Markdown editor designed for fast note-taking, linking, and task tracking.

## Quick Start
- Type normally. Your page auto-saves as you edit.
- Use headings to structure your page.
- Add links between related pages.
- Add tasks directly inside notes.

## Page Preview and Editing
Use **Reading View** for a rendered page preview with formatted headings, links, images, and tables. Use **Edit View** to write and change the underlying Markdown.

Reading View keeps the editor's theme colors for headings, bold and italic text, and fixed-width text, including when using Folder Navigator.

- Press `Ctrl+Space` (`Cmd+Space` on macOS) to switch views, or use the view button in the bottom editor bar.
- Both views show the same page. Switching views does not create a separate copy; edits appear in Reading View when you switch back.
- Reading View supports following links and finding text. Switch to Edit View to change text or insert content.
- Vault permissions still apply in Edit View. Read-only vaults, including the help vault, allow reading, navigation, selection, and copying, but block typing, pasting, and dropping links or attachments into the page.

With vi navigation enabled, the **Line Outline Cursor** frames the active visual line in the vault or folder accent color. Text colors and the line background remain readable inside the outline. The same cursor is used by Folder Navigator's Markdown editor and the Focus and Audience editors.

### Copying Content

**Copy** (`Ctrl+C`, or `Cmd+C` on macOS) works the same in StillPoint and Folder Navigator, in both editing and reading views. It copies clean formatted HTML for email and rich-text applications, with readable plain text as a fallback. Headings, emphasis, links, lists, tables, and code are preserved without the reader's theme colors, font sizes, or page layout. Pasting between StillPoint editors also preserves the underlying Markdown.

Use **Copy as Plain Text** from the context menu for unformatted readable text, or **Copy as Markdown** for source syntax. The copy buttons on reading-view tables and code blocks remain explicit **Copy Markdown** actions.

### Reading Options

The book icon in the bottom bar opens **Reading options**. Choose Narrow, Comfortable, Wide, or Full width; adjust text size independently of the editor; and select Compact, Normal, or Relaxed line spacing. Subtle alternating table rows can be turned off here. These preferences are remembered across sessions and shared with Folder Navigator.

Wide code and tables use the reader's horizontal scrollbar when needed.

In **Edit View**, hold the pointer over a table for three-quarters of a second to open a larger read-only table preview. Move the mouse or press `Escape` to dismiss it. Table hover previews are available only while editing, in both StillPoint and Folder Navigator; Reading View does not open them.

Switching between reading and editing preserves your source position, including individual table rows and code lines, even when the two views use different sizes or widths.

Use the focus icon to hide navigation and top controls temporarily. Press `Escape` or click the icon again to restore the previous layout. If Find or the options popup is open, the first `Escape` closes that control.

The floating collapsible table of contents navigates headings and offers **Copy Link Location** on a heading's context menu. Code blocks and tables have a **Copy Markdown** button at their upper-right edge: code includes its fences and language label, while tables include their Markdown header and alignment row. A checkmark and **Copied** confirm the action.

## Calculate Math

Use this quick reference after placing the cursor on a math line or selecting an expression:

| Expression | Answer |
| --- | --- |
| `8 + 16 + 16 =` | `40` |
| `(55)(5*5) =` | `1375` |
| `0.1 + 0.2 =` | `0.3` |
| `200 * 15% =` | `30` |
| `sqrt(144) =` | `12` |
| `abs(-8) =` | `8` |
| `round(10/3, 2) =` | `3.33` |

Place the cursor on a math line and press **Ctrl+Shift+E** (**Cmd+Shift+E** on macOS), or choose **Format → Calculate Math**. For example, `8 + 16 + 16 =` becomes `8 + 16 + 16 = 40`. Without an equals sign, StillPoint appends ` = 40`. Run it again after changing the expression to update the previous answer.

Select just the expression to calculate within a sentence. The expression stays in place and its answer is inserted after it. Each calculation is one undo step. This also works in task notes and other StillPoint Markdown editors, including vi navigation mode. **Calculate Math** is available in the editor context menu and the main window's command palette.

Supported arithmetic: `+`, `-`, `*`, `/`, parentheses, and powers using `^` or `**`. Unicode `×`, `÷`, and `−` also work. Decimals use a period; decimal arithmetic uses up to 28 significant digits. A numeric percentage is a fraction: `200 * 15% = 30`, while `100 + 10% = 100.1`. Powers accept whole-number exponents from -100 to 100. Markdown list, task, and quote prefixes are preserved.

Adjacent parentheses imply multiplication: `(55)(5*5) = 1375`. Numbers beside parentheses also work, such as `2(3+4) = 14` and `(3+4)2 = 14`. Implicit multiplication has the same precedence as `*`.

Functions can be nested: `sqrt(144) = 12`, `abs(-8) = 8`, and `round(10/3, 2) = 3.33`. `round(x)` rounds to a whole number; its optional second argument sets decimal places from -28 to 28. Negative places round tens, hundreds, and so on. Halfway values round away from zero: `round(2.5) = 3`, `round(-2.5) = -3`, and `round(2.675, 2) = 2.68`.

### Total Selected Lines

Select multiple lines and use the same **Calculate Math** command to insert a `Total = …` line beneath them. Each selected line is evaluated separately and then summed; blank lines are ignored. For example, selecting lines containing `8`, `16`, and `16` inserts `Total = 40`. Expressions, functions, and Markdown lists work too. The selection expands to whole lines; ending the selection at the next line's start excludes that next line. Shared indentation is retained so a total under task notes stays part of those notes.

If a line has an existing answer, the total uses its expression, recalculated, rather than trusting the old answer. Include an existing `Total = …` line in the selection to update it without counting it twice. The original lines keep their formatting, and undo removes the calculation in one step. Select up to 500 lines (64 KB).

Labels followed by a separate numeric amount also work. For example:

```text
one 25
two 25
three 75
total =
```

Place the cursor on `total =` and press **Ctrl+Shift+E** (**Cmd+Shift+E** on macOS) to fill in `total = 125`. No selection is required. This reads the contiguous rows above the total, stopping at a blank line, heading, or previous total. Use a blank line to separate unrelated notes from the amounts. Change an amount and run the command on the total again to recalculate it. Lowercase or uppercase `total` works, and the label and indentation are retained. Labels can contain words and a colon, for example `Travel: 25.5` or `Refund -5.5`; the final amount can be negative. Rows with unsupported text report an error instead of being skipped.

Invalid expressions leave your note unchanged and show an error in the status bar; a failed total identifies the offending line. Variables, currency symbols, unit conversions, and thousands separators are not supported.

## Markdown Basics
StillPoint uses standard Markdown with a few workflow-friendly additions.

It visual like a word processor, but `plain text` on your disk.

![paste_image_001](./paste_image_001.png)

### Headings
- `#` main title
- `##` section
- `###` subsection
- You can type heading markers directly, or use shortcuts: `Ctrl+1` to `Ctrl+5`.

### Text Formatting
- `*italic*` or `_italic_`
- `**bold**` or `__bold__`
- `` `code` `` for inline code
- You can also apply formatting from keyboard shortcuts in the Format menu.

### Lists
- `-` for dash lists
- `•` for bullet lists
- `- [ ]` for checkbox task lists
- Focus on bullets and task lists as your primary structure.

### Links
- `[text](url)` for external links
- `:PageName` for internal page links
- `[:PageName|Display Text]` for custom link labels
- Best practice: create links with `// ` (quick link picker), `Ctrl+L`, or by creating a new page (`Ctrl+N` or right-click -> `New Page`).

### Code Blocks
```language
code here
```

## Tasks in Notes
Tasks live directly in your pages, so planning and notes stay together.

- Type `()` then space to create a new task
- Type `(x)` then space to create a completed task
- Press `F12` on a task line to toggle complete/incomplete in any editor mode
- Press `Ctrl+Alt+E` on a task line to open the Task Editor in any editor mode
- In vi navigation mode, use `Space` to toggle complete/incomplete or `e` to open the Task Editor
- Add task tags with `@tagname` (example: `@errands`, `@email`)

You can also add date markers in task text:
- `<2026-02-16` for due-style dates
- `>2026-03-30` for start-style dates

Example:
```markdown
- [ ] Buy supplies @errands <2026-02-16
- [ ] Draft launch email @email >2026-03-30
```

## Inline Helpers
- Page tags: type `/# ` to browse existing page tags and insert one
- Task tags: type `/@ ` on a task line to browse task tags and insert one
- AI prompt: type `/ai ` (trailing space) to open inline AI prompt when AI is enabled

## Find and Replace
- `Ctrl+F` to find text on the current page
- `Ctrl+H` to replace text
- In VI mode, use `/` for quick in-page search and replace

## Moving Content
- Right-click in the editor and use `Move -> Move Text…` to move selected text to another page.
- Right-click in the editor and use `Move -> Move Page…` to move the current page with the standard move-page dialog.
- In VI mode, `m` keeps the same mental model:
  - With a selection, it moves the selected text.
  - With no selection, it opens the move-page dialog for the current page.

## Printing
- Printing is powerful: print a page to the browser for clean output/PDF export, or print page-tree views for structured sharing.
- Use `File -> Print`, `Ctrl+P`, or right-click menus.

## Working Modes and Extras
- Use the editor for normal writing, journaling, task tracking, and link-based knowledge work.
- Open important pages in separate editor windows when you want side-by-side focus. `Page/Open Page in new Editor`.
  - This is great for reviewing several pages while consolidating notes into one page.
- Use related panels (like navigation and outline/toc features) to move through long pages faster.
- Focus Mode is great when you want distraction-free writing and cleaner concentration.
- If AI is enabled, use inline `/ai ` prompts and AI panels to draft, summarize, and iterate faster without leaving your notes.
- Audience Mode is useful for sharing notes live, with larger readable text and reduced editing clutter.

## New User Tips
- Start simple: one page per topic, connected by links.
- Use headings early so pages stay easy to scan.
- Keep tasks close to the notes they belong to.
- Add tags only when you feel real grouping pain.

## Voice Notes and Screen Recording

Use the microphone or video-record icon beside Print, the matching buttons in Attachments, or **Record Voice Note** / **Record Screen** in the command palette. Recordings attach to the page where you started. See [:Recording] for recording, playback, transcription, tray controls, and global pause/stop shortcuts.
