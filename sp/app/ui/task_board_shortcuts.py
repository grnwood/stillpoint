"""Board bindings shared by its shortcut popup and the main reference."""

BOARD_SHORTCUT_GROUPS = {
    "Kanban: navigation": (
        ("Move up / down through cards", "Up / Down", "k / j"),
        ("Move between visible columns, including empty ones", "Left / Right", "h / l"),
        ("Go to first / last card in column", "Home / End", ""),
        ("Move one page through column", "PgUp / PgDown", ""),
        ("Extend or shrink card selection", "Shift+Down / Shift+Up", "Shift+N / Shift+U / Shift+J / Shift+K"),
        ("Select all cards in current column", "Ctrl+A", ""),
        ("Go to task's source page and line", "g", "g"),
        ("Select page/line link / return to card", "Tab / Shift+Tab", ""),
        ("On page/line link: go to task", "Enter", ""),
        ("On card: edit task", "Enter", "e"),
    ),
    "Kanban: task changes and history": (
        ("Create task in current column", "n", "n"),
        ("Add note on a new first line", "o", "o"),
        ("Move focused or selected cards left", "Ctrl+Shift+Left", "Ctrl+Shift+H"),
        ("Move cards right; from last active column, complete with Done animation", "Ctrl+Shift+Right", "Ctrl+Shift+L"),
        ("Edit due date / start date", "d / s", "d / s"),
        ("Edit tags", "t", "t"),
        ("Remove task indicators", "r", "r"),
        ("Delete current task", "Delete", ""),
        ("Undo up to 10 task changes: moves, additions, deletions, and edits", "Ctrl+Z", "u"),
        ("Redo undone task change", "Ctrl+Y / Ctrl+Shift+Z", "y"),
        ("View task edit history and undo/redo state (read only)", "Shift+H", "Shift+H"),
    ),
    "Kanban: column sorting": (
        ("Column: sort by start date (earliest / latest / off)", "Shift+S", "Shift+S"),
        ("Column: sort by due date (earliest / latest / off)", "Shift+D", "Shift+D"),
        ("Column: sort by priority (highest / lowest / off)", "Shift+P", "Shift+P"),
    ),
    "Kanban: task editor": (
        ("From task input in navigation mode: add new first note line", "", "o"),
        ("Task input focused in navigation mode: toggle completion", "", "Space"),
        ("Save task and close editor", "Ctrl+Enter", ""),
    ),
    "Kanban: search and display": (
        ("Focus search without inserting slash; type shortcut letters here as text", "Ctrl+F / /", "/"),
        ("From search: apply filter and focus first matching card", "Enter / Tab", ""),
        ("Open saved filters; arrows or j/k navigate, Enter applies", "f", "f"),
        ("Clear text/date filters and select first card", "Esc", ""),
        ("Toggle fullscreen outside search", "Shift+F", "Shift+F"),
        ("Show keyboard shortcut reference outside search", "?", "?"),
    ),
}
