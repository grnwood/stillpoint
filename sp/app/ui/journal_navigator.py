"""Compact journal date navigation without expanding the vault's date folders."""
from __future__ import annotations

import os
from pathlib import Path
import queue
import re
import threading

from PySide6.QtCore import QDate, QEvent, QSignalBlocker, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPalette, QTextCharFormat
from PySide6.QtWidgets import (
    QApplication, QCalendarWidget, QFrame, QHBoxLayout, QListWidget, QListWidgetItem,
    QMenu, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from sp.app import config
from sp.server.adapters.files import LEGACY_SUFFIX, PAGE_SUFFIX, PAGE_SUFFIXES
from .date_insert_dialog import _apply_calendar_style, journal_day_text_format
from .path_utils import path_to_colon
from .theme import apply_menu_theme, chrome_colors


def journal_date(path: str | None) -> QDate:
    match = re.match(r"^/?Journal/(\d{4})/(\d{2})/(\d{2})(?:/|$)", path or "", re.I)
    return QDate(*map(int, match.groups())) if match else QDate()


def load_journal_navigation(root, client, remote, year, month, selected):
    """Read one month and one day's children; never create journal files."""
    month_path = f"/Journal/{year}/{month:02d}"
    day_path = f"/Journal/{selected[0]}/{selected[1]:02d}/{selected[2]:02d}"
    days, children = {}, []
    if remote:
        def fetch(path, recursive):
            response = client.get("/api/vault/tree", params={
                "path": path, "recursive": str(recursive).lower(), "include_journal": "true",
            })
            if response.status_code == 404:
                return []
            response.raise_for_status()
            return response.json().get("tree", [])

        for node in fetch(month_path, False):
            nodes = node.get("children", []) if node.get("path", "").rstrip("/") == month_path else [node]
            for child in nodes:
                name = str(child.get("name", ""))
                if name.isdigit() and QDate(year, month, int(name)).isValid():
                    days[int(name)] = child.get("open_path") or f"{month_path}/{name}/{name}{PAGE_SUFFIX}"

        def visit(node):
            path = str(node.get("path") or "").rstrip("/")
            page = node.get("open_path")
            if path != day_path and path.startswith(day_path + "/") and page:
                label = path_to_colon(page[len(day_path) + 1:])
                children.append((label, page))
            for child in node.get("children", []):
                visit(child)

        for node in fetch(day_path, True):
            visit(node)
    else:
        vault = Path(root)
        month_dir = vault / month_path.lstrip("/")
        if month_dir.is_dir():
            for day in month_dir.iterdir():
                if not day.is_dir() or not day.name.isdigit():
                    continue
                number = int(day.name)
                if not QDate(year, month, number).isValid():
                    continue
                for suffix in PAGE_SUFFIXES:
                    page = day / f"{day.name}{suffix}"
                    if page.is_file():
                        days[number] = "/" + page.relative_to(vault).as_posix()
                        break
        day_dir = vault / day_path.lstrip("/")
        if day_dir.is_dir():
            for directory, dirs, names in os.walk(day_dir):
                dirs[:] = sorted(name for name in dirs if not name.startswith("."))
                for name in sorted(names):
                    page = Path(directory) / name
                    if page.suffix.lower() not in PAGE_SUFFIXES or name.startswith("."):
                        continue
                    if page.suffix.lower() == LEGACY_SUFFIX and page.with_suffix(PAGE_SUFFIX).exists():
                        continue
                    if page.parent == day_dir and page.stem == day_dir.name:
                        continue
                    relative = page.relative_to(day_dir)
                    label = path_to_colon(relative.as_posix())
                    children.append((label, "/" + page.relative_to(vault).as_posix()))
    return days, sorted(set(children), key=lambda row: row[0].casefold())


class JournalNavigator(QWidget):
    dateActivated = Signal(int, int, int)
    pageActivated = Signal(str)
    browseFoldersRequested = Signal(bool)
    dataLoaded = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("journalNavigator")
        self._root = None
        self._client = None
        self._remote = False
        self._path = None
        self._manual_open = False
        self._activation_source = None
        self._results = queue.Queue()
        self._running = False
        self._applied_key = None
        self._marked_dates = set()
        self._days = {}
        self._children_date = None
        self._generation = 0
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Maximum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.header = QFrame(self)
        self.header.setObjectName("journalNavigatorHeader")
        row = QHBoxLayout(self.header)
        row.setContentsMargins(4, 2, 4, 2)
        row.setSpacing(2)
        self.toggle = QToolButton(self)
        self.toggle.setCheckable(True)
        self.toggle.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.toggle.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.toggle.setAccessibleName("Journal date navigator")
        self.toggle.setToolTip("Show journal dates without expanding journal folders")
        self.toggle.clicked.connect(self._toggle)
        row.addWidget(self.toggle, 1)
        self.options = QToolButton(self)
        self.options.setText("⋯")
        self.options.setToolTip("Journal navigation options")
        self.options.setPopupMode(QToolButton.InstantPopup)
        self.options.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        menu = QMenu(self.options)
        self.folder_action = menu.addAction("Browse Journal Folders")
        self.folder_action.setCheckable(True)
        self.folder_action.triggered.connect(self.browseFoldersRequested)
        self.options.setMenu(menu)
        row.addWidget(self.options)
        layout.addWidget(self.header)

        self.body = QWidget(self)
        body = QVBoxLayout(self.body)
        body.setContentsMargins(4, 2, 4, 4)
        body.setSpacing(3)
        controls = QHBoxLayout()
        for label, hint, action in (
            ("‹", "Previous journal day", lambda: self._step_day(-1)),
            ("Today", "Open today's journal", lambda: self._activate_date(QDate.currentDate())),
            ("›", "Next journal day", lambda: self._step_day(1)),
        ):
            button = QToolButton(self.body)
            button.setText(label)
            button.setToolTip(hint)
            button.setAccessibleName(hint)
            button.clicked.connect(action)
            controls.addWidget(button)
        controls.addStretch()
        body.addLayout(controls)
        self.calendar = QCalendarWidget(self.body)
        self.calendar.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        self.calendar.setGridVisible(False)
        self.calendar.setDateEditEnabled(False)
        self.calendar.setMinimumSize(0, 0)
        self.calendar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.calendar.setMaximumHeight(240)
        self.calendar.clicked.connect(self._activate_date)
        self.calendar.activated.connect(self._activate_date)
        self.calendar.selectionChanged.connect(self._selection_changed)
        self.calendar.currentPageChanged.connect(lambda *_: self.refresh())
        for target in (self.calendar, *self.calendar.findChildren(QWidget)):
            target.installEventFilter(self)
        body.addWidget(self.calendar)
        self.children_panel = QWidget(self.body)
        self.children_panel.setFixedHeight(140)
        children_layout = QVBoxLayout(self.children_panel)
        children_layout.setContentsMargins(0, 0, 0, 0)
        children_layout.setSpacing(3)
        self.pages = QListWidget(self.children_panel)
        self.set_navigation_font(self.font())
        self.pages.setAccessibleName("Selected journal day's child pages")
        self.pages.setMinimumHeight(0)
        self.pages.setMouseTracking(True)
        self.pages.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.pages.itemClicked.connect(self._open_child)
        self.pages.itemActivated.connect(self._open_child)
        children_layout.addWidget(self.pages, 1)
        body.addWidget(self.children_panel)
        layout.addWidget(self.body)
        self.body.hide()
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(40)
        self._poll_timer.timeout.connect(self._poll)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(70)
        self._refresh_timer.timeout.connect(self._start_load)
        self.apply_theme()
        self.setEnabled(False)
        self._update_heading()

    def set_navigation_font(self, font):
        smaller = QFont(font)
        if smaller.pointSizeF() > 0:
            smaller.setPointSizeF(smaller.pointSizeF() * 0.9)
        elif smaller.pixelSize() > 0:
            smaller.setPixelSize(max(1, round(smaller.pixelSize() * 0.9)))
        self.pages.setFont(smaller)

    def apply_theme(self, accent=None):
        colors = chrome_colors(QApplication.instance(), accent)
        base, tint = QColor(colors['base']), QColor(colors['accent'])
        background = QColor(*(
            round(original * 0.9 + accent_channel * 0.1)
            for original, accent_channel in zip(base.getRgb()[:3], tint.getRgb()[:3])
        ))
        palette = QPalette(QApplication.palette())
        palette.setColor(QPalette.Window, background)
        palette.setColor(QPalette.Base, background)
        self.setPalette(palette)
        self.setAutoFillBackground(True)
        self.calendar.setPalette(palette)
        self.pages.setPalette(palette)
        self.header.setStyleSheet(f"""
            QFrame#journalNavigatorHeader {{
                background-color: {colors['selected']};
                border-top: 3px solid {colors['accent']};
                border-bottom: 1px solid {colors['border']};
            }}
            QFrame#journalNavigatorHeader QToolButton {{
                background: transparent;
                color: {colors['text']};
                border: none;
                padding: 6px 8px;
                font-weight: bold;
            }}
            QFrame#journalNavigatorHeader QToolButton:hover {{
                background-color: {colors['hover']};
            }}
        """)
        self.pages.setStyleSheet(f"""
            QListWidget::item {{ border: 0; border-bottom: 1px solid {colors['border']}; border-radius: 0; padding: 4px 6px; }}
            QListWidget::item:hover {{ background-color: {colors['hover']}; }}
            QListWidget::item:selected {{ background-color: {colors['selected']}; color: {colors['text']}; }}
        """)
        _apply_calendar_style(self.calendar, accent)
        self.calendar.setStyleSheet(self.calendar.styleSheet() + f"""
            QCalendarWidget QTableView {{
                background-color: {background.name()};
                alternate-background-color: {background.name()};
            }}
            QCalendarWidget QTableView::item {{ padding: 2px; border: 0px; }}
            QCalendarWidget QToolButton {{ padding: 3px 4px; }}
        """)
        apply_menu_theme(self.options.menu(), self)

    def set_context(self, root, client=None, remote=False):
        context = (str(root or ""), id(client), bool(remote))
        if context != (str(self._root or ""), id(self._client), self._remote):
            self._root, self._client, self._remote = root, client, bool(remote)
            self._generation += 1
            self._applied_key = None
            self._days = {}
            self._children_date = None
            self._path = None
            self._manual_open = False
            blocker = QSignalBlocker(self.calendar)
            self.calendar.setSelectedDate(QDate.currentDate())
            self.calendar.setCurrentPage(QDate.currentDate().year(), QDate.currentDate().month())
            del blocker
            self.set_expanded(False)
            self.pages.clear()
            self._clear_marks()
            self.refresh()
        self.setEnabled(bool(root))

    def set_current_page(self, path):
        changed = path != self._path
        self._path = path
        date = journal_date(path)
        if date.isValid():
            blocker = QSignalBlocker(self.calendar)
            self.calendar.setSelectedDate(date)
            self.calendar.setCurrentPage(date.year(), date.month())
            del blocker
            if changed:
                self.set_expanded(True)
            self._select_child()
            self.refresh()
        elif not self._manual_open:
            self.set_expanded(False)
        self._update_heading()

    def set_expanded(self, expanded):
        self.toggle.setChecked(expanded)
        self.body.setVisible(expanded)
        self._update_heading()
        if expanded:
            self.refresh()

    def _toggle(self, checked):
        self._manual_open = checked
        self.set_expanded(checked)

    def _update_heading(self):
        date = self.calendar.selectedDate()
        label = "Today" if date == QDate.currentDate() else date.toString("d MMM yyyy")
        self.toggle.setText(f"{'▾' if self.toggle.isChecked() else '▸'} Journal · {label}")

    def _selection_changed(self):
        self._update_heading()
        self.refresh()

    def _activate_date(self, date):
        self.calendar.setSelectedDate(date)
        self.dateActivated.emit(date.year(), date.month(), date.day())

    def _step_day(self, delta):
        self._activate_date(self.calendar.selectedDate().addDays(delta))

    def _open_child(self, item):
        path = item.data(Qt.UserRole)
        if path:
            self.pageActivated.emit(path)

    def consume_activation_source(self):
        source, self._activation_source = self._activation_source, None
        return source

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress):
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                event.accept()
                if event.type() == QEvent.KeyPress:
                    self._activation_source = ("keyboard_keep_panel" if event.modifiers() & Qt.ShiftModifier else "keyboard")
                    self._activate_date(self.calendar.selectedDate())
                return True
            if (event.type() == QEvent.KeyPress and event.modifiers() == Qt.NoModifier
                    and config.load_vi_mode_enabled() and event.key() in (Qt.Key_H, Qt.Key_J, Qt.Key_K, Qt.Key_L)):
                delta = {Qt.Key_H: -1, Qt.Key_L: 1, Qt.Key_J: 7, Qt.Key_K: -7}[event.key()]
                self.calendar.setSelectedDate(self.calendar.selectedDate().addDays(delta))
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def _key(self):
        selected = self.calendar.selectedDate()
        return (self._generation, self.calendar.yearShown(), self.calendar.monthShown(),
                selected.year(), selected.month(), selected.day())

    def refresh(self, force=False):
        if self._children_date != self.calendar.selectedDate():
            self.pages.clear()
            self._applied_key = None
        if force:
            self._generation += 1
            self._applied_key = None
        if self._root and self.toggle.isChecked() and self._applied_key != self._key():
            self._refresh_timer.start()

    def _start_load(self):
        if not self._root or not self.toggle.isChecked() or self._running:
            return
        key = self._key()
        if key == self._applied_key:
            return
        self._running = True
        root, client, remote, results = self._root, self._client, self._remote, self._results

        def read():
            # The worker retains no QWidget references and never invokes Qt UI.
            try:
                data = load_journal_navigation(root, client, remote, key[1], key[2], key[3:])
                results.put((key, data, None))
            except Exception as exc:
                results.put((key, None, str(exc)))

        threading.Thread(target=read, daemon=True, name="journal-navigation").start()
        self._poll_timer.start()

    def _poll(self):
        try:
            key, data, error = self._results.get_nowait()
        except queue.Empty:
            return
        self._running = False
        self._poll_timer.stop()
        if key != self._key():
            self.refresh()
            return
        self._applied_key = key
        if error:
            self.pages.setToolTip(f"Use Refresh tree to retry.\n{error}")
            self.pages.clear()
        else:
            self.pages.setToolTip("")
            self._days, children = data
            self._children_date = self.calendar.selectedDate()
            self._clear_marks()
            fmt = journal_day_text_format(self.calendar)
            for day in self._days:
                date = QDate(key[1], key[2], day)
                self.calendar.setDateTextFormat(date, fmt)
                self._marked_dates.add(date)
            self.pages.clear()
            for label, path in children:
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, path)
                item.setToolTip(path)
                self.pages.addItem(item)
            self._select_child()
        self.dataLoaded.emit()

    def _clear_marks(self):
        for date in self._marked_dates:
            self.calendar.setDateTextFormat(date, QTextCharFormat())
        self._marked_dates.clear()

    def _select_child(self):
        for index in range(self.pages.count()):
            item = self.pages.item(index)
            if item.data(Qt.UserRole) == self._path:
                self.pages.setCurrentItem(item)
                break
