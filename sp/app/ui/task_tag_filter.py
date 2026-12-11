"""Searchable task tag filter with the shared picker presentation."""
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialogButtonBox, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout,
)

from .keyboard_shortcuts import is_vi_navigation_chord
from .picker_dialog import PickerDialog


def normalized_tags(tags) -> set[str]:
    if isinstance(tags, str):
        tags = [tags]
    return {tag.strip().lstrip("@") for tag in (tags or [])
            if isinstance(tag, str) and tag.strip().lstrip("@")}


class TaskTagFilterDialog(PickerDialog):
    picker_fixed_font = False

    def __init__(self, tags, selected=(), *, untagged=False, vi_mode=False, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Filter calendar tasks by tag")
        self._vi_mode = vi_mode
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search tags…")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.tag_list = QListWidget()
        self.tag_list.setMinimumHeight(160)
        selected = normalized_tags(selected)
        for tag in sorted(normalized_tags(tags) | selected, key=str.casefold):
            item = QListWidgetItem("@" + tag, self.tag_list)
            item.setData(Qt.UserRole, tag)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if tag in selected else Qt.Unchecked)
        layout.addWidget(self.tag_list)
        self.empty_label = QLabel("No matching tags")
        layout.addWidget(self.empty_label)
        self.untagged = QCheckBox("Untagged tasks")
        self.untagged.setChecked(untagged)
        layout.addWidget(self.untagged)
        hint = "Match any selected tag. No selection shows all tasks.\nArrows: move · Space: toggle · Enter: apply"
        if vi_mode:
            hint += " · j/k: move in list"
        help_label = QLabel(hint)
        help_label.setWordWrap(True)
        layout.addWidget(help_label)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("Apply")
        self.buttons.button(QDialogButtonBox.Ok).setDefault(True)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.clear_button = QPushButton("Clear")
        self.clear_button.setAutoDefault(False)
        self.clear_button.clicked.connect(self._clear)
        self.buttons.addButton(self.clear_button, QDialogButtonBox.ResetRole)
        layout.addWidget(self.buttons)
        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(self)
        self.tag_list.installEventFilter(self)
        self._filter("")
        self.resize(380, 390)

    def selection(self) -> tuple[set[str], bool]:
        return ({self.tag_list.item(i).data(Qt.UserRole) for i in range(self.tag_list.count())
                 if self.tag_list.item(i).checkState() == Qt.Checked}, self.untagged.isChecked())

    def _clear(self):
        for i in range(self.tag_list.count()):
            self.tag_list.item(i).setCheckState(Qt.Unchecked)
        self.untagged.setChecked(False)
        self.search.clear()

    def add_available_tags(self, tags):
        """Merge an arriving task snapshot without disturbing checkbox choices."""
        existing = {self.tag_list.item(i).data(Qt.UserRole) for i in range(self.tag_list.count())}
        for tag in normalized_tags(tags) - existing:
            item = QListWidgetItem("@" + tag, self.tag_list)
            item.setData(Qt.UserRole, tag)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked)
        self.tag_list.sortItems()
        self.empty_label.setText("No matching tags")
        self._filter(self.search.text())

    def _filter(self, text):
        query = text.strip().lstrip("@").casefold()
        visible = []
        for i in range(self.tag_list.count()):
            item = self.tag_list.item(i)
            item.setHidden(query not in item.data(Qt.UserRole).casefold())
            if not item.isHidden():
                visible.append(item)
        if self.tag_list.currentItem() not in visible:
            self.tag_list.setCurrentItem(visible[0] if visible else None)
        self.empty_label.setVisible(not visible)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.KeyPress and watched in (self.search, self.tag_list):
            key = event.key()
            modifiers = event.modifiers() & ~Qt.KeypadModifier
            vi_move = self._vi_mode and key in (Qt.Key_J, Qt.Key_K) and (
                is_vi_navigation_chord(modifiers) or (watched is self.tag_list and not modifiers))
            if (key in (Qt.Key_Up, Qt.Key_Down) and not modifiers) or vi_move:
                visible = [self.tag_list.item(i) for i in range(self.tag_list.count())
                           if not self.tag_list.item(i).isHidden()]
                if visible:
                    current = self.tag_list.currentItem()
                    index = visible.index(current) if current in visible else 0
                    step = 1 if key in (Qt.Key_Down, Qt.Key_J) else -1
                    item = visible[max(0, min(len(visible) - 1, index + step))]
                    self.tag_list.setCurrentItem(item)
                    self.tag_list.scrollToItem(item)
                return True
            if watched is self.tag_list and key == Qt.Key_Space and not modifiers:
                item = self.tag_list.currentItem()
                if item and not item.isHidden():
                    item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter) and not modifiers:
                self.accept()
                return True
        return super().eventFilter(watched, event)

    def showEvent(self, event):
        super().showEvent(event)
        self.search.setFocus(Qt.PopupFocusReason)
