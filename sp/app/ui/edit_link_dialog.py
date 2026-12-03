from __future__ import annotations

from PySide6.QtCore import QEvent, QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QFormLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QDialogButtonBox,
)

from sp.app import config
from .path_utils import path_to_colon, normalize_link_target
from .insert_link_dialog import HTMLDelegate, _forward_result_typing, _highlight_link_search, _move_link_result
from .keyboard_shortcuts import is_vi_navigation_chord


from .picker_dialog import PickerDialog


class EditLinkDialog(PickerDialog):
    """Dialog to edit a link with separate display text and target.

    - Link to: colon-notation path selected via type-ahead list (like Jump/Insert link)
    - Link text: free text to display in the editor
    """

    def _activate_current(self) -> bool:
        """Accept the dialog as if OK was pressed, for Enter key handling."""
        self._sync_to_current_list_item(force=True)
        self.accept()
        return True

    picker_width_fraction = 0.6
    picker_fixed_font = False

    def __init__(self, link_to: str = "", link_text: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Link")
        self.resize(520, 420)
        self.setModal(True)
        self.setWindowModality(Qt.ApplicationModal)
        
        # Track whether user has manually edited the link name
        self._link_name_manually_edited = bool(link_text)  # True if editing existing link with text
        self._search_query = ""

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.form_layout = form

        # Check if it's an HTTP URL - if so, don't normalize it
        if link_to.startswith(("http://", "https://")):
            normalized_link = link_to
        else:
            normalized_link = normalize_link_target(link_to)
        self.search_edit = QLineEdit(normalized_link)
        self.search_edit.setPlaceholderText("Type to filter pages or paste HTTP URL…")
        self.search_edit.textChanged.connect(self._on_search_changed)
        form.addRow("Link to:", self.search_edit)

        self.text_edit = QLineEdit(link_text or normalized_link)
        self.text_edit.setPlaceholderText("Display name (defaults to link target)")
        self.text_edit.textChanged.connect(self._on_link_name_changed)
        self.text_edit.installEventFilter(self)
        form.addRow("Link Name:", self.text_edit)

        layout.addLayout(form)

        self.list_widget = QListWidget()
        self.list_widget.installEventFilter(self)
        self.list_widget.setItemDelegate(HTMLDelegate(self.list_widget))
        self.list_widget.itemClicked.connect(lambda item: self._sync_to_current_list_item(force=True))
        self.list_widget.itemDoubleClicked.connect(self._accept_from_list)
        self.list_widget.currentItemChanged.connect(self._on_selection_changed)
        layout.addWidget(self.list_widget, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._force_list_sync = False
        self._on_search_changed()

    def showEvent(self, event):  # type: ignore[override]
        super().showEvent(event)
        QTimer.singleShot(0, self, self._focus_initial_search)

    def _focus_initial_search(self):
        if self.isVisible():
            self.search_edit.setFocus()
            self.search_edit.selectAll()

    def eventFilter(self, obj, event):  # type: ignore[override]
        if event.type() == QEvent.KeyPress and obj is getattr(self, "list_widget", None):
            if _forward_result_typing(self.search_edit, event, self._search_query):
                return True
            if event.key() in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Return, Qt.Key_Enter, Qt.Key_J, Qt.Key_K):
                self.keyPressEvent(event)
                return event.isAccepted()
        return super().eventFilter(obj, event)
    
    def _accept_from_list(self):
        item = self.list_widget.currentItem()
        if item:
            normalized = item.data(Qt.UserRole)
            self.search_edit.setText(self._apply_current_anchor(str(normalized or "")))
            self.accept()
    
    def _on_search_changed(self):
        """Called when user types in the search field."""
        self._search_query = self.search_edit.text()
        text = self.search_edit.text().strip()
        # If typing an HTTP URL, skip page search
        if text.startswith(("http://", "https://")):
            with QSignalBlocker(self.list_widget):
                self.list_widget.clear()
            # Update link name if not manually edited
            if not self._link_name_manually_edited:
                self.text_edit.blockSignals(True)
                self.text_edit.setText(text)
                self.text_edit.blockSignals(False)
            return
        # Refresh suggestions without forcing a selection
        self._refresh()
        # Update link name if not manually edited
        if not self._link_name_manually_edited:
            self.text_edit.blockSignals(True)
            self.text_edit.setText(self.search_edit.text())
            self.text_edit.blockSignals(False)
    
    def _on_link_name_changed(self):
        """Track that user has manually edited the link name."""
        self._link_name_manually_edited = True
    
    def _on_selection_changed(self, current, previous):
        """Called when user navigates through the list with arrow keys."""
        if current:
            self._sync_to_current_list_item(force=self._force_list_sync or self.list_widget.hasFocus())
        self._force_list_sync = False

    def _refresh(self) -> None:
        with QSignalBlocker(self.list_widget):
            self._populate_results()

    def _populate_results(self) -> None:
        orig_term = self.search_edit.text().strip()
        search_term, _anchor = self._split_anchor(orig_term)
        normalized_term = search_term.lstrip(":").replace(":", "/")
        pages = config.search_pages(normalized_term)
        self.list_widget.clear()
        for page in pages:
            colon = path_to_colon(page["path"]) or ""
            if not colon:
                continue
            normalized_colon = normalize_link_target(colon)
            display_text = self._display_label(page, normalized_colon)
            item = QListWidgetItem(display_text)
            item.setToolTip(display_text)
            item.setData(Qt.UserRole, normalized_colon)
            self.list_widget.addItem(item)
        # Do not auto-select an item; user can choose via arrows/double-click
        self.list_widget.setCurrentRow(-1)

    def keyPressEvent(self, event):  # type: ignore[override]
        previous_focus = self.focusWidget()
        if previous_focus is self.list_widget and _forward_result_typing(self.search_edit, event, self._search_query):
            return
        if event.key() in (Qt.Key_Up, Qt.Key_Down):
            if previous_focus in (self.search_edit, self.list_widget):
                self._force_list_sync = True
                _move_link_result(self.list_widget, 1 if event.key() == Qt.Key_Down else -1)
                self._sync_to_current_list_item(force=True)
                event.accept()
                return
        mods = event.modifiers() & ~Qt.KeypadModifier
        if event.key() in (Qt.Key_J, Qt.Key_K) and (is_vi_navigation_chord(mods) or mods == Qt.ShiftModifier):
            self._force_list_sync = True
            _move_link_result(self.list_widget, 1 if event.key() == Qt.Key_J else -1)
            self._sync_to_current_list_item(force=True)
            event.accept()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if self._activate_current():
                return
        super().keyPressEvent(event)

    def _sync_to_current_list_item(self, force: bool = False) -> None:
        item = self.list_widget.currentItem()
        if not item:
            return
        colon_path = item.data(Qt.UserRole)
        if not colon_path:
            return
        if force or self.list_widget.hasFocus():
            target = self._apply_current_anchor(str(colon_path))
            self.search_edit.blockSignals(True)
            self.search_edit.setText(target)
            self.search_edit.blockSignals(False)
            if not self._link_name_manually_edited:
                self.text_edit.blockSignals(True)
                self.text_edit.setText(target)
                self.text_edit.blockSignals(False)

    def link_to(self) -> str:
        text = self.search_edit.text().strip()
        # Clean any line breaks or paragraph separators
        text = text.replace('\u2029', ' ').replace('\n', ' ').replace('\r', ' ').strip()
        # Don't normalize HTTP URLs
        if text.startswith(("http://", "https://")):
            return text
        return normalize_link_target(text)

    def link_text(self) -> str:
        text = self.text_edit.text().strip()
        # Clean any line breaks or paragraph separators
        return text.replace('\u2029', ' ').replace('\n', ' ').replace('\r', ' ').strip()

    def _display_label(self, page: dict, colon_path: str) -> str:
        """Format like insert link dialog: title then path, with search highlighting."""
        title = page.get("title", "")
        normalized_colon = normalize_link_target(colon_path)
        display_text = f"{title} — {normalized_colon}" if title else normalized_colon
        return self._highlight_search_term(display_text)

    def _highlight_search_term(self, text: str) -> str:
        """Highlight the current search term using the same styling as insert link."""
        return _highlight_link_search(text, self.search_edit.text().strip())

    @staticmethod
    def _split_anchor(target: str) -> tuple[str, str]:
        text = (target or "").strip()
        if "#" not in text:
            return text, ""
        base, anchor = text.split("#", 1)
        anchor = anchor.strip()
        return base.strip(), f"#{anchor}" if anchor else ""

    def _current_anchor(self) -> str:
        _base, anchor = self._split_anchor(self.search_edit.text())
        return anchor

    def _apply_current_anchor(self, target: str) -> str:
        normalized = normalize_link_target(target)
        if "#" in normalized:
            return normalized
        anchor = self._current_anchor()
        return f"{normalized}{anchor}" if anchor else normalized
