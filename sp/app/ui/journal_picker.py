"""Keyboard-first journal dates and subpages, with the original folder picker."""
from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QLabel, QStackedWidget, QToolButton, QWidget

from sp.server.adapters.files import PAGE_SUFFIX
from .journal_navigator import JournalNavigator, journal_date
from .keyboard_shortcuts import shortcut_hint
from .main_window import OPEN_ROLE, PATH_ROLE, TYPE_ROLE, QuickVaultPicker
from .screen_positioning import clamp_popup_top_left, popup_available_geometry
from .theme import chrome_colors


class JournalPagePicker(QuickVaultPicker):
    def _build_ui(self):
        super()._build_ui()
        self._folders_loaded = False
        self._target_pane = "date"
        self._label.hide()
        row = QHBoxLayout()
        self.view_buttons = QButtonGroup(self)
        self.calendar_button = QToolButton(self)
        self.folders_button = QToolButton(self)
        colors = chrome_colors(self._host, getattr(self._host, "_vault_accent_color", None))
        for button, title, index in ((self.calendar_button, "Calendar", 0), (self.folders_button, "Folders", 1)):
            button.setText(title)
            button.setCheckable(True)
            button.setStyleSheet(f"""
                QToolButton {{ padding: 4px 8px; }}
                QToolButton:checked {{ background-color: {colors['selected']}; border-bottom: 2px solid {colors['accent']}; }}
            """)
            button.setToolTip(shortcut_hint("Switch picker view (v or Ctrl+Alt+V)"))
            self.view_buttons.addButton(button, index)
            row.addWidget(button)
        row.addStretch()
        self.layout().insertLayout(0, row)
        self.layout().removeWidget(self.tree)
        self.stack = QStackedWidget(self)
        self.journal = JournalNavigator(self)
        self.journal.header.hide()
        self.journal.set_navigation_font(self._host.tree_view.font())
        self.journal.apply_theme(getattr(self._host, "_vault_accent_color", None))
        self.journal.calendar.selectionChanged.connect(self._date_changed)
        self.journal.dateActivated.connect(lambda *_: self._focus_calendar())
        self.journal.calendar.activated.connect(self._choose_date)
        self.journal.pageActivated.connect(self._choose_child)
        self.journal.dataLoaded.connect(self._children_loaded)
        self.stack.addWidget(self.journal)
        self.stack.addWidget(self.tree)
        self.layout().addWidget(self.stack, 1)
        hint = QLabel("Enter opens · Shift+Enter keeps picker · Esc closes", self)
        hint.setWordWrap(True)
        hint.setToolTip(shortcut_hint(
            "HJKL / arrows: dates · Ctrl+Shift+J/K: subpages · Tab: switch pane · "
            "[ / ] or Page Up / Down (Fn+↑ / Fn+↓ on Mac): month"
        ))
        self.layout().addWidget(hint)
        self.view_buttons.idClicked.connect(self._set_view)
        self._install_filters()

    def _install_filters(self):
        for widget in (self, *self.findChildren(QWidget)):
            widget.installEventFilter(self)

    def sync_from_host(self):
        self._root_path = "/Journal"
        self._include_journal = True
        self.journal.set_context(self._host.vault_root, self._host.http, self._host._remote_mode)
        self.journal.set_current_page(self._host.current_path)
        self.journal.set_expanded(True)
        self.calendar_button.setChecked(True)
        self.stack.setCurrentIndex(0)

    def open_at(self, global_pos=None, prefer_above=False):
        super().open_at(global_pos, prefer_above)
        geometry = popup_available_geometry(anchor=global_pos, parent=self._host)
        self.resize(self.width(), min(geometry.height() - 24, max(self.height(), self.sizeHint().height())))
        self.move(clamp_popup_top_left(self.pos(), self.size(), geometry))
        self._focus_calendar()

    def toggle_view(self):
        self._set_view(1 - self.stack.currentIndex())

    def _set_view(self, index):
        if index == self.stack.currentIndex():
            return
        if index == 1:
            target = self._calendar_target() or self._date_target()
            if not self._folders_loaded:
                super().sync_from_host()
                self._folders_loaded = True
                self._expand_visible_state()
            self.stack.setCurrentIndex(1)
            self.folders_button.setChecked(True)
            self._label.show()
            self._select_current_page(target)
            candidate = target
            while not self._index_for_path(candidate).isValid() and "/" in candidate:
                candidate = candidate.rsplit("/", 1)[0]
            if candidate:
                self._select_current_page(candidate)
            self.tree.setFocus(Qt.OtherFocusReason)
        else:
            target = self.tree.currentIndex().data(OPEN_ROLE) or self.tree.currentIndex().data(PATH_ROLE)
            if journal_date(target).isValid():
                self.journal.set_current_page(target)
                self.journal.set_expanded(True)
            self.stack.setCurrentIndex(0)
            self.calendar_button.setChecked(True)
            self._label.hide()
            if target and journal_date(target).isValid() and len(target.strip("/").split("/")) > 5:
                self._move_child(0)
            else:
                self._focus_calendar()

    def _vi_enabled(self):
        if self._host._reading_view_enabled:
            return self._host.reading_view.browser.vi_enabled
        return self._host.editor._vi_feature_enabled

    def _focus_calendar(self):
        self._target_pane = "date"
        self.journal.calendar.setFocus(Qt.OtherFocusReason)

    def _date_changed(self):
        self._target_pane = "date"

    def _children_loaded(self):
        if self._target_pane == "child" and self.journal.pages.count() and self.journal.pages.currentRow() < 0:
            self.journal.pages.setCurrentRow(0)

    def _move_child(self, delta):
        self._target_pane = "child"
        pages = self.journal.pages
        if pages.count():
            current = pages.currentRow()
            row = (0 if delta >= 0 else pages.count() - 1) if current < 0 else current + delta
            pages.setCurrentRow(max(0, min(pages.count() - 1, row)))
            pages.scrollToItem(pages.currentItem())
        pages.setFocus(Qt.OtherFocusReason)

    def _move_date(self, days=0, months=0):
        current = self.journal.calendar.selectedDate()
        date = current.addMonths(months) if months else current.addDays(days)
        self.journal.calendar.setSelectedDate(date)
        self.journal.calendar.setCurrentPage(date.year(), date.month())
        self._focus_calendar()

    def _calendar_target(self):
        if self._target_pane == "child":
            item = self.journal.pages.currentItem()
            return item.data(Qt.UserRole) if item is not None else ""
        return self._date_target()

    def _date_target(self):
        date = self.journal.calendar.selectedDate()
        if self.journal._children_date == date and date.day() in self.journal._days:
            return self.journal._days[date.day()]
        return f"/Journal/{date.year()}/{date.month():02d}/{date.day():02d}/{date.day():02d}{PAGE_SUFFIX}"

    def _choose_child(self, path):
        self._open_target(path)

    def _choose_date(self, date):
        self.journal.calendar.setSelectedDate(date)
        self._focus_calendar()
        self._open_target(self._date_target(), date=date)

    def _activate_index(self, index, keep_open=False):
        if not index.isValid():
            return
        target = index.data(OPEN_ROLE) or index.data(PATH_ROLE)
        if target and not (index.data(TYPE_ROLE) and not index.data(OPEN_ROLE)):
            self._open_target(target, keep_open=keep_open)

    def _open_target(self, target, *, keep_open=False, date=None):
        if not target:
            return
        self.hide()
        if date is not None:
            self._host._open_journal_from_navigator(date.year(), date.month(), date.day())
        else:
            self._host._exit_vi_insert_on_activate()
            self._host._open_file(target, restore_history_cursor=True)
        actual = self._host.current_path or ""
        opened = (actual.rsplit(".", 1)[0] == target.rsplit(".", 1)[0])
        if keep_open or not opened:
            QTimer.singleShot(0, self._restore_picker_focus)
        else:
            QTimer.singleShot(0, self._host._refocus_editor_after_picker)

    def _restore_picker_focus(self):
        self.show()
        self.raise_()
        self.activateWindow()
        self._install_filters()
        if self._folders_loaded and not self._signals_connected:
            self.tree.expanded.connect(self._on_index_expanded)
            self.tree.collapsed.connect(self._on_index_collapsed)
            self._signals_connected = True
        if self.stack.currentIndex() == 1:
            self.tree.setFocus(Qt.OtherFocusReason)
        elif self._target_pane == "child":
            self.journal.pages.setFocus(Qt.OtherFocusReason)
        else:
            self.journal.calendar.setFocus(Qt.OtherFocusReason)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.FocusIn:
            if obj in (self.journal.pages, self.journal.pages.viewport()):
                self._target_pane = "child"
        if event.type() not in (QEvent.ShortcutOverride, QEvent.KeyPress):
            return super().eventFilter(obj, event)
        key = event.key()
        mods = event.modifiers() & ~Qt.KeypadModifier
        vi = self._vi_enabled()
        switch_view = key == Qt.Key_V and (
            mods == (Qt.ControlModifier | Qt.AltModifier) or (mods == Qt.NoModifier and vi)
        )
        calendar_view = self.stack.currentIndex() == 0
        child_move = calendar_view and key in (Qt.Key_J, Qt.Key_K) and mods in (
            Qt.ControlModifier | Qt.ShiftModifier, Qt.MetaModifier | Qt.ShiftModifier,
        )
        directions = {Qt.Key_H: -1, Qt.Key_L: 1, Qt.Key_J: 7, Qt.Key_K: -7}
        vi_date = calendar_view and vi and mods == Qt.NoModifier and key in directions
        month = calendar_view and mods == Qt.NoModifier and key in (
            Qt.Key_BracketLeft, Qt.Key_BracketRight, Qt.Key_PageUp, Qt.Key_PageDown,
        )
        pane = calendar_view and key in (Qt.Key_Tab, Qt.Key_Backtab) and mods in (Qt.NoModifier, Qt.ShiftModifier)
        enter = key in (Qt.Key_Return, Qt.Key_Enter) and mods in (Qt.NoModifier, Qt.ShiftModifier)
        escape = key == Qt.Key_Escape and mods == Qt.NoModifier
        if not (switch_view or child_move or vi_date or month or pane or enter or escape):
            return super().eventFilter(obj, event)
        event.accept()
        if event.type() == QEvent.ShortcutOverride:
            return True
        if switch_view:
            self.toggle_view()
        elif escape:
            self.hide()
            QTimer.singleShot(0, self._host._refocus_editor_after_picker)
        elif child_move:
            self._move_child(1 if key == Qt.Key_J else -1)
        elif vi_date:
            self._move_date(days=directions[key])
        elif month:
            self._move_date(months=-1 if key in (Qt.Key_BracketLeft, Qt.Key_PageUp) else 1)
        elif pane:
            if self._target_pane == "child":
                self._focus_calendar()
            else:
                self._move_child(0)
        elif enter:
            keep_open = bool(mods & Qt.ShiftModifier)
            if calendar_view:
                date = self.journal.calendar.selectedDate() if self._target_pane == "date" else None
                self._open_target(self._calendar_target(), keep_open=keep_open, date=date)
            else:
                self._activate_index(self.tree.currentIndex(), keep_open=keep_open)
        return True
