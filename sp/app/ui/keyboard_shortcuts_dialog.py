"""In-app reference for configured global shortcuts and local key bindings."""
from html import escape
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QPushButton, QTextBrowser, QVBoxLayout

from sp.app import config

from .keyboard_shortcuts import history_cycle_sequences, vi_navigation_sequences
from .clipboard_manager import clipboard_manager_enabled, clipboard_manager_hotkey
from .recording_hotkeys import recording_shortcuts
from .screen_capture import ACTION_KEYS, TOOL_KEYS
from .screen_capture_hotkeys import capture_hotkey
from .shortcut_reference import shortcut_table_html
from .task_board_shortcuts import BOARD_SHORTCUT_GROUPS


# Each row is an action, its standard shortcut, and its vi navigation binding.
# Separate alternatives with " / " so Qt can format each chord for the platform.
_GROUPS = {
    "Pages and vaults": (
        ("Save page", "Ctrl+S", ""),
        ("Save all pages", "Ctrl+Shift+S", ""),
        ("New page", "Ctrl+N", ""),
        ("Jump to page", "Ctrl+J", ""),
        ("Open vault", "Ctrl+O", ""),
        ("Open vault in new window", "Ctrl+Shift+O", ""),
        ("Quick vault picker", "Ctrl+Alt+V", "v"),
        ("Where am I?", "Command palette / View menu", "Shift+V"),
        ("Bookmark picker", "Ctrl+Alt+J", "f"),
        ("Add bookmark", "Ctrl+Alt+B", ""),
        ("Rename page", "F2", ""),
        ("Reload page", "Ctrl+R", ""),
        ("Home page", "Alt+Home", ""),
        ("Today's journal", "Alt+D", ""),
        ("Jump to journal date", "Ctrl+Alt+D", ""),
        ("Move selection or page", "Ctrl+Shift+M", "m"),
    ),
    "Navigation and search": (
        ("Back / forward", "Alt+Left / Alt+Right" + (" / Meta+[ / Meta+]" if sys.platform == "darwin" else ""), "Alt+h / Alt+l"),
        ("Parent / child", "Alt+Up / Alt+Down", "Alt+k / Alt+j"),
        ("Next / previous recent page", " / ".join(history_cycle_sequences()), ""),
        ("File tree selection up / down", "Alt+PgUp / Alt+PgDown", "k / j"),
        ("File tree collapse / expand", "Left / Right", "h / l"),
        ("Collapse entire file tree", "\\", "\\"),
        ("Open item / keep panel focus", "Enter / Shift+Enter", ""),
        ("Heading picker", "Ctrl+Alt+T", "t"),
        ("Find in page", "Ctrl+F", "/"),
        ("Repeat find", "", "n"),
        ("Find word forward / backward", "", "* / #"),
        ("Replace in page", "Ctrl+H", ""),
        ("Search vault", "Ctrl+Shift+F", ""),
    ),
    "Editing": (
        ("Undo / redo", "Ctrl+Z / Ctrl+Y", "u / y"),
        ("Cut / copy / paste", "Ctrl+X / Ctrl+C / Ctrl+V", "x / c / p"),
        ("Select all", "Ctrl+A", ""),
        ("Delete selection or line", "", "d"),
        ("Repeat last edit", "", "."),
        ("Insert link", "Ctrl+L", ""),
        ("Copy page link or heading", "Ctrl+Shift+L", "Ctrl+Shift+L"),
        ("Insert date", "Ctrl+D", ""),
        ("Insert horizontal rule", "", "-"),
        ("List or quote selected text", "", "- / * / >"),
    ),
    "Attachments": (
        ("Paste copied files or an image into attachment list", "Ctrl+V", "Same shortcut"),
    ),
    "Math calculations": (
        ("Current line or selection: insert / update answer", "Ctrl+Shift+E", "Same shortcut"),
        ("Selected lines: insert total (include Total to update)", "Ctrl+Shift+E", "Same shortcut"),
        ("On total =: sum rows above, including labels with amounts", "Ctrl+Shift+E", "Same shortcut"),
        ("Implicit multiplication: (55)(5*5) = 1375", "", ""),
        ("Functions: sqrt(144), abs(-8), round(10/3, 2)", "", ""),
        ("Undo calculation / errors appear in status bar", "Ctrl+Z", "u"),
    ),
    "Vi editor movement": (
        ("Return to navigation mode", "", "Esc"),
        ("Insert before / after cursor", "", "i / a"),
        ("Open line below / above", "", "o / O"),
        ("Move left / down / up / right", "Left / Down / Up / Right", "h / j / k / l"),
        ("Select left / down / up / right", "Shift+Left / Shift+Down / Shift+Up / Shift+Right", "H / N / U / L"),
        ("Start / first nonblank / end of line", "Home / End", "0 or q / ^ / $ or ;"),
        ("Select to end of line", "Shift+End", ":"),
        ("Next / previous word", "Ctrl+Right / Ctrl+Left", "w / b"),
        ("Page down / up", "PgDown / PgUp", " / ".join(QKeySequence(chord).toString(QKeySequence.NativeText) for chord in vi_navigation_sequences())),
        ("Top / bottom of document", "Ctrl+Home / Ctrl+End", "g / G"),
    ),
    "Tasks and calendar": (
        ("Task list: undo / redo up to 10 edits", "Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z", "u / y"),
        ("Task list: view edit history", "h", "h"),
        ("Task list search: apply search and focus first matching task", "Enter", "Enter"),
        ("Toggle task completion", "F12", "Space"),
        ("Edit task", "Ctrl+Alt+E", "e"),
        ("Remove task markers", "Ctrl+Alt+R", "r"),
        ("Focus task search", "Ctrl+\\", ""),
        ("Move between dates", "Left / Down / Up / Right", "h / j / k / l"),
        ("Extend date range", "Shift+Arrow", "Shift+h/j/k/l"),
        ("Select today", "", "t"),
        ("Focus headings or subpages", "", "/"),
        ("Return focus to calendar grid", "", "Esc"),
    ),
    **BOARD_SHORTCUT_GROUPS,
    "Panels and display": (
        ("Command bar", "Ctrl+Shift+P / Alt+G" + (" / Meta+Shift+P" if sys.platform == "darwin" else ""), ""),
        ("Preferences", "Ctrl+.", ""),
        ("Cycle panel focus", "Ctrl+Shift+Space", ""),
        ("Toggle left / right panel", "Ctrl+Shift+B / Ctrl+Shift+N", ""),
        ("Vault / tags / search tabs", "Ctrl+1 / Ctrl+2 / Ctrl+3", ""),
        ("Tag chip navigation", "Shift+Tab / Tab", "h or k / j or l"),
        ("Toggle tag filter", "Enter / Space", ""),
        ("Full Screen from the editor", "", "Shift+F"),
        ("Full Screen in Reading View", "Shift+F", "Shift+F"),
        ("Keyboard Shortcuts", "", "?"),
        ("Focus mode", "Ctrl+Alt+F", ""),
        ("Audience mode", "Ctrl+Alt+A", ""),
        ("Zoom in / out", "Ctrl++ / Ctrl+-", ""),
    ),
    "Task editor and review": (
        ("Task editor: save and close", "Ctrl+Enter", ""),
        ("Task editor: add a new first note line from task input", "", "o"),
        ("Task editor: toggle completion with task input focused in navigation mode", "", "Space"),
        ("Git diff: next / previous change", "Ctrl+J / Ctrl+K / Shift+J / Shift+K", ""),
        ("Quick Capture review: move", "M", ""),
        ("Quick Capture review: undo", "Ctrl+Z", ""),
    ),
    "Screenshot annotation": (
        *((action, key, "") for action, key in TOOL_KEYS.items()),
        *((action, key, "") for action, key in ACTION_KEYS.items()),
        ("Copy / paste", "Ctrl+C / Ctrl+V", ""),
        ("Save attachment", "Ctrl+S", ""),
    ),
    "Map": (
        ("Open node / keep map focus", "Ctrl+Enter / Shift+Enter", ""),
        ("Zoom in / out", "Alt+Up / Alt+Down / Alt+J / Alt+K", ""),
        ("Fit visible map", "F", ""),
        ("Filter subtree / clear filter", "Alt+[ / Alt+]", ""),
        ("Rename node", "Alt+Enter", ""),
        ("Toggle node note", "Ctrl+Space", ""),
        ("Fold or unfold node", "Space", ""),
        ("Collapse map to root", "Esc", ""),
        ("Scroll node note by line", "Up / Down", "k / j"),
        ("Scroll node note by page", "", " / ".join(QKeySequence(chord).toString(QKeySequence.NativeText) for chord in reversed(vi_navigation_sequences()))),
        ("Close node note", "Left / Right", "h / l"),
    ),
}


def _native_keys(keys):
    return " / ".join(
        QKeySequence(key).toString(QKeySequence.NativeText) or key
        if key not in ("Shift+Arrow", "\\") else key
        for key in keys.split(" / ")
    )


def _menu_shortcuts(window):
    """Include the current bindings of menu actions, including user settings."""
    rows = []
    seen = set()
    for action in window.menuBar().findChildren(QAction):
        label = action.text().replace("&", "").strip()
        keys = " / ".join(key.toString(QKeySequence.NativeText) for key in action.shortcuts() if not key.isEmpty())
        if label and keys and (label, keys) not in seen:
            seen.add((label, keys))
            rows.append((label, keys, ""))
    return rows


def _global_shortcuts():
    bindings = [
        ("Capture screen region", capture_hotkey()),
        ("Record audio", config.load_audio_settings()["recording_hotkey"]),
        *((label, key) for _, key, label in recording_shortcuts()),
        ("Show clipboard history", clipboard_manager_hotkey() if clipboard_manager_enabled() else ""),
        ("Open Quick Capture", config.load_quick_capture_app_hotkey()),
        ("Focus StillPoint", config.load_focus_stillpoint_hotkey()),
    ]
    return [
        (label, QKeySequence.fromString(key, QKeySequence.PortableText).toString(QKeySequence.NativeText)
         if key else "Disabled")
        for label, key in bindings
    ]


class KeyboardShortcutsDialog(QDialog):
    def __init__(self, parent, *, groups=None, title="Keyboard Shortcuts", description=""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModal)
        self.setAttribute(Qt.WA_DeleteOnClose)

        screen = parent.screen().availableGeometry()
        width = round(screen.width() * 0.8)
        height = round(screen.height() * 0.8)
        self.resize(width, height)
        self.move(screen.center() - self.rect().center())

        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        heading = QLabel(title)
        font = heading.font()
        font.setPointSizeF(font.pointSizeF() + 5)
        font.setBold(True)
        heading.setFont(font)
        header.addWidget(heading, 1)
        close = QPushButton("Close (Esc)")
        close.setAutoDefault(False)
        close.clicked.connect(self.reject)
        header.addWidget(close)
        layout.addLayout(header)
        context = QLabel(description or "Shortcuts apply to the named window or focused area. Text fields keep text-editing shortcuts.")
        context.setWordWrap(True)
        layout.addWidget(context)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter shortcuts by keyword or key…")
        self.search_edit.setAccessibleName("Filter keyboard shortcuts")
        self.search_edit.setClearButtonEnabled(True)
        layout.addWidget(self.search_edit)

        sections = []
        if groups is None:
            sections.append((
                "Global shortcuts", ("Action", "Configured shortcut"), _global_shortcuts(),
                "Global shortcuts work while StillPoint is running, even when another app has focus. "
                "Recording pause and stop apply during a screen recording.",
            ))
            groups = dict(_GROUPS)
            menu_rows = _menu_shortcuts(parent)
            if menu_rows:
                groups["Menu actions · current bindings"] = menu_rows
        for name, rows in groups.items():
            sections.append((
                name, ("Action", "Standard keys", "Vi keys"),
                [(action, _native_keys(standard), vi) for action, standard, vi in rows], "",
            ))

        columns = QHBoxLayout()
        layout.addLayout(columns, 1)
        categories = QListWidget()
        categories.setAccessibleName("Shortcut categories")
        categories.setWordWrap(True)
        categories.setMaximumWidth(min(210, width // 4))
        categories.setSpacing(2)
        categories.setStyleSheet("QListWidget::item { padding: 5px; }")
        columns.addWidget(categories)
        browser = QTextBrowser()
        browser.setAccessibleName("Shortcut tables")
        browser.document().setDocumentMargin(12)
        columns.addWidget(browser, 1)

        self._sections, self.categories, self.browser = sections, categories, browser
        categories.currentRowChanged.connect(lambda row: browser.scrollToAnchor(f"section-{row}"))
        self.search_edit.textChanged.connect(self._filter_shortcuts)
        self._filter_shortcuts("")
        self._find_shortcut = QShortcut(QKeySequence(QKeySequence.Find), self)
        self._find_shortcut.activated.connect(self.search_edit.setFocus)
        self.search_edit.setFocus()

    def _filter_shortcuts(self, query):
        terms = query.casefold().split()
        selected = self.categories.currentItem().text() if self.categories.currentItem() else None
        self.categories.blockSignals(True)
        self.categories.clear()
        tables = []
        for name, headings, rows, description in self._sections:
            matches = [row for row in rows if all(term in (name + " " + " ".join(row)).casefold() for term in terms)]
            if not matches:
                continue
            index = self.categories.count()
            self.categories.addItem(name)
            tables.append(f"<h2><a name='section-{index}'></a>{escape(name)}</h2>"
                          + (f"<p>{escape(description)}</p>" if description else "")
                          + shortcut_table_html(self.browser.palette(), headings, matches))
        self.browser.setHtml("".join(tables) or f"<p>No shortcuts match ‘{escape(query)}’.</p>")
        self.categories.blockSignals(False)
        matching = self.categories.findItems(selected or "", Qt.MatchExactly)
        self.categories.setCurrentItem(matching[0]) if matching else self.categories.setCurrentRow(0)
