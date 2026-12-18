from __future__ import annotations

import html
import re
from datetime import date, timedelta
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QModelIndex, QPoint, QRect, QStringListModel, Qt, QTimer
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QKeySequence, QPalette, QPixmap, QShortcut, QTextCursor, QTextOption
from PySide6.QtWidgets import (
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QSizePolicy,
    QToolButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from sp.app.ui.save_changes_dialog import SaveChangesDialog
from .date_insert_dialog import DateInsertDialog
from .date_input import DateInputCompletion
from .screen_positioning import clamp_popup_top_left, popup_available_geometry, fit_size_to_bounds
from .keyboard_shortcuts import is_vi_navigation_chord, vi_navigation_sequences, shortcut_hint
from .task_text_editor import TaskTextEditor
from .find_replace_bar import FindReplaceBar
from .task_inspector_style import task_inspector_colors, task_source_location, task_label_color, task_checkbox_color
from .task_style import priority_brush


def parse_date_shortcut(value: str, *, today: Optional[date] = None) -> str:
    text = str(value or "").strip().casefold()
    if not text or text in {"clear", "none", "-"}:
        return ""
    anchor = today or date.today()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text).isoformat()
    if text == "today":
        return anchor.isoformat()
    if text == "tomorrow":
        return (anchor + timedelta(days=1)).isoformat()
    if text == "yesterday":
        return (anchor - timedelta(days=1)).isoformat()
    relative = re.fullmatch(r"([+-]\d+)\s*([dw])", text)
    if relative:
        amount = int(relative.group(1))
        if relative.group(2) == "w":
            amount *= 7
        return (anchor + timedelta(days=amount)).isoformat()
    weekdays = {
        "mon": 0,
        "monday": 0,
        "tue": 1,
        "tuesday": 1,
        "wed": 2,
        "wednesday": 2,
        "thu": 3,
        "thursday": 3,
        "fri": 4,
        "friday": 4,
        "sat": 5,
        "saturday": 5,
        "sun": 6,
        "sunday": 6,
    }
    weekday_text = text.removeprefix("next ").strip()
    if weekday_text in weekdays:
        delta = (weekdays[weekday_text] - anchor.weekday()) % 7
        if delta == 0 or text.startswith("next "):
            delta += 7
        return (anchor + timedelta(days=delta)).isoformat()
    if text == "next week":
        return (anchor + timedelta(days=7)).isoformat()
    raise ValueError(f"Unrecognized date: {value}")


class _SourceLocationLabel(QLabel):
    def __init__(self, text, parent, *, clickable=False):
        super().__init__(parent)
        self._full_text = text
        self._clickable = clickable
        self.setObjectName("taskSourcePath")
        self.setTextFormat(Qt.RichText if clickable else Qt.PlainText)
        self.setTextInteractionFlags(
            Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard
            if clickable else Qt.TextSelectableByMouse
        )
        self.setFocusPolicy(Qt.StrongFocus if clickable else Qt.NoFocus)
        if clickable:
            self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setWordWrap(False)
        self.setToolTip(f"{text}\nGo to page" if clickable else f"{text}\nSource location · read only")
        self.setAccessibleName(text)
        self._set_display_text(text)

    def _set_display_text(self, text):
        self.setText(
            f'<a href="source" style="color: {self.parentWidget()._label_color};">{html.escape(text)}</a>'
            if self._clickable else text
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._set_display_text(self.fontMetrics().elidedText(self._full_text, Qt.ElideMiddle, max(1, self.contentsRect().width() - 16)))

    def keyPressEvent(self, event):
        if self._clickable and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space) and not event.modifiers():
            self.linkActivated.emit("source")
            event.accept()
            return
        super().keyPressEvent(event)


class TaskQuickEditor(QDialog):
    def __init__(
        self,
        item: dict,
        parent=None,
        *,
        triage: bool = False,
        initial_outcome: Optional[str] = None,
        focus_field: Optional[str] = None,
        known_tags: Optional[list[str]] = None,
        page_search: Optional[Callable[[str], list[str]]] = None,
        anchor_pos: Optional[QPoint] = None,
        anchor_rect: Optional[QRect] = None,
        vi_mode: bool = False,
        vault_accent_color: Optional[str] = None,
        destination_required: bool = False,
        dialog_title: Optional[str] = None,
        open_page: Optional[Callable[[dict], None]] = None,
    ) -> None:
        super().__init__(parent, Qt.Dialog | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.item = dict(item)
        self._open_page = open_page
        self.triage = bool(triage)
        self.save_and_next = False
        self._anchor_pos = anchor_pos
        self._anchor_rect = QRect(anchor_rect) if anchor_rect is not None else None
        self._positioned = False
        self._vi_mode = bool(vi_mode)
        self._page_search = page_search
        self._destination_required = bool(destination_required)
        self._has_destination = self.triage or self._destination_required
        self._focus_inputs: list[QWidget] = []
        self._combo_views: list[QWidget] = []
        self._task_vi_edit_mode = not self._vi_mode or self.triage
        self.task_mode_hint: Optional[QLabel] = None
        inspector = self._inspector_colors = task_inspector_colors(parent or self, vault_accent_color)
        self._accent_color = inspector.ACCENT
        self._label_color = task_label_color()
        self.setObjectName("taskQuickEditor")
        self.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        palette = self.palette()
        for role, color in ((QPalette.Window, inspector.BACKGROUND), (QPalette.Base, inspector.SURFACE),
                            (QPalette.Text, inspector.TEXT), (QPalette.WindowText, inspector.TEXT),
                            (QPalette.Button, inspector.SURFACE), (QPalette.ButtonText, inspector.TEXT),
                            (QPalette.PlaceholderText, inspector.MUTED),
                            (QPalette.Highlight, self._accent_color), (QPalette.HighlightedText, inspector.ON_ACCENT)):
            palette.setColor(role, QColor(color))
        self.setPalette(palette)
        self._apply_focus_style()
        self.setWindowTitle(dialog_title or ("Process Capture" if triage else "Edit Task"))
        self.setModal(True)
        self.resize(620, 590)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        header = QLabel("▸ CAPTURE // PROCESS" if triage else "▸ TASK // EDIT")
        header.setObjectName("taskInspectorHeader")
        layout.addWidget(header)
        ancestors = self.item.get("ancestors") or []
        self.ancestry_label = QLabel(self)
        self.ancestry_label.setObjectName("taskAncestryPath")
        self.ancestry_label.setAccessibleName("Parent tasks")
        self.ancestry_label.setWordWrap(True)
        self.ancestry_label.setTextFormat(Qt.RichText)
        self.ancestry_label.setToolTip(" › ".join(str(parent["text"]) for parent in ancestors))
        if open_page:
            self.ancestry_label.setText("↳ " + " › ".join(
                f'<a href="{i}" style="color:{self._label_color};">{html.escape(str(parent["text"]))}</a>'
                for i, parent in enumerate(ancestors)))
            self.ancestry_label.setTextInteractionFlags(Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard)
            self.ancestry_label.linkActivated.connect(self._open_ancestor_page)
        else:
            self.ancestry_label.setText("↳ " + html.escape(self.ancestry_label.toolTip()))
        self.ancestry_label.setVisible(bool(ancestors))
        layout.addWidget(self.ancestry_label)
        source = _SourceLocationLabel(task_source_location(item), self,
                                      clickable=bool(item.get("path") and open_page))
        source.linkActivated.connect(lambda _url: self._open_source_page())
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignTop)
        form.setRowWrapPolicy(QFormLayout.DontWrapRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        if triage:
            self.text_edit = QPlainTextEdit()
            self.text_edit.setPlainText(str(item.get("text") or ""))
            self.text_edit.setMinimumHeight(105)
            form.addRow("Capture:", self.text_edit)
            self.outcome = QComboBox()
            self.outcome.addItem("Make Task", "task")
            self.outcome.addItem("File as Note", "file")
            self.outcome.addItem("Keep as Note", "note")
            self.outcome.addItem("Delete", "delete")
            recommendation = item.get("recommendation") or {}
            if not initial_outcome:
                initial_outcome = str(recommendation.get("action") or "") or None
            if initial_outcome:
                index = self.outcome.findData(initial_outcome)
                if index >= 0:
                    self.outcome.setCurrentIndex(index)
            form.addRow("Outcome:", self.outcome)
            if recommendation:
                reason = QLabel(
                    f"Suggested: {recommendation.get('label')} — {recommendation.get('reason')}"
                )
                reason.setWordWrap(True)
                reason.setStyleSheet(f"color: {inspector.MUTED};")
                form.addRow("", reason)
        else:
            self.text_edit = TaskTextEditor(self)
            notes = str(item.get("notes") or "")
            self.text_edit.load_task_text(str(item.get("text") or "") + ("\n" + notes if notes else ""))
            self.text_edit.setLineWrapMode(QTextEdit.WidgetWidth)
            self.text_edit.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            self.text_edit.setTabChangesFocus(False)
            self.text_edit.setTabStopDistance(self.text_edit.fontMetrics().horizontalAdvance(" ") * 4)
            self.text_edit.setMinimumHeight(150)
            self.text_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.MinimumExpanding)
            self.text_edit.cursorPositionChanged.connect(self._update_task_nav_cursor)
            self.text_edit.viInsertModeChanged.connect(self._update_task_mode_hint)
            self.text_edit.insertDateRequested.connect(self._insert_note_date)
            self.task_checkbox = QToolButton(self)
            self.task_checkbox.setObjectName("taskCompletionCheckbox")
            self.task_checkbox.setCheckable(True)
            self.task_checkbox.setAccessibleName("Task complete")
            self.task_checkbox.setCursor(Qt.PointingHandCursor)
            self.task_checkbox.setFixedSize(24, 28)
            checkbox_font = self.text_edit.font()
            checkbox_font.setFamily(self.text_edit.highlighter.checkbox_format.fontFamily())
            self.task_checkbox.setFont(checkbox_font)
            task_field = QWidget(self)
            task_layout = QHBoxLayout(task_field)
            task_layout.setContentsMargins(0, 0, 0, 0)
            task_layout.setSpacing(6)
            task_layout.addWidget(self.task_checkbox, 0, Qt.AlignTop)
            task_layout.addWidget(self.text_edit, 1)
            form.addRow("Task\n+ Notes", task_field)
            self.task_text_error = QLabel("Enter a task on the first line before saving.")
            self.task_text_error.setStyleSheet(f"color: {inspector.ERROR};")
            self.task_text_error.setVisible(False)
            form.addRow("", self.task_text_error)
            self.find_bar = FindReplaceBar(self, palette_source=self.text_edit)
            self.find_bar.findNextRequested.connect(lambda query, backwards, sensitive:
                self.text_edit.search_find_next(query, backwards=backwards, case_sensitive=sensitive))
            self.find_bar.replaceRequested.connect(self.text_edit.search_replace_current)
            self.find_bar.replaceAllRequested.connect(lambda query, replacement, sensitive:
                self.text_edit.search_replace_all(query, replacement, case_sensitive=sensitive))
            self.find_bar.closed.connect(self.text_edit.setFocus)
            self.text_edit.findBarRequested.connect(lambda replace, backwards, query:
                self.find_bar.show_bar(replace=replace, backwards=backwards, query=query))
            form.addRow("", self.find_bar)
            if self._vi_mode:
                self.task_mode_hint = QLabel(self.text_edit)
                self.task_mode_hint.setAccessibleName("Task editing mode")
                self.task_mode_hint.setStyleSheet(f"color: {inspector.LABEL}; background: {inspector.SURFACE}; font-size: 11px; padding: 0 3px;")
                self.task_mode_hint.setAttribute(Qt.WA_TransparentForMouseEvents)
                self.text_edit.setViewportMargins(0, 0, 0, 18)
            self.outcome = None
        self._text_original_value = self._task_text()

        self.status = QComboBox()
        self.status.addItem("Open", "todo")
        self.status.addItem("Complete", "done")
        self.status.setCurrentIndex(1 if item.get("status") == "done" else 0)
        if not triage:
            self.task_checkbox.toggled.connect(
                lambda checked: self.status.setCurrentIndex(self.status.findData("done" if checked else "todo")))
            self.status.currentIndexChanged.connect(self._sync_task_checkbox)
            self._sync_task_checkbox()
        form.addRow("Status:", self.status)

        self.priority = QComboBox()
        self.priority.addItem("None", 0)
        for level, label in enumerate(("Low (!)", "Medium (!!)", "High (!!!)"), 1):
            swatch = QPixmap(16, 16)
            swatch.fill(priority_brush(level)["bg"])
            self.priority.addItem(QIcon(swatch), label, level)
        self.priority.setCurrentIndex(max(0, min(int(item.get("priority") or 0), 3)))
        form.addRow("Priority:", self.priority)

        self.start = QLineEdit(str(item.get("starts") or item.get("start") or ""))
        self.start.setPlaceholderText("today, fri, +3d, or clear")
        self.start_picker = self._date_field(self.start, "Choose start date")
        form.addRow("Start:", self.start_picker)
        self.due = QLineEdit(str(item.get("due") or ""))
        self.due.setPlaceholderText("tomorrow, next week, +1w, or clear")
        self.due_picker = self._date_field(self.due, "Choose due date")
        form.addRow("Due:", self.due_picker)
        self._line_original_values = {
            self.start: self.start.text(),
            self.due: self.due.text(),
        }
        self._date_completions = [DateInputCompletion(edit, parse_date_shortcut)
                                  for edit in (self.start, self.due)]
        self.tags = QLineEdit(
            " ".join(f"@{str(tag).lstrip('@')}" for tag in item.get("tags") or [])
        )
        self._tags_original_value = self.tags.text()
        self._tags_dirty = False
        self._tags_browsing = False
        self.tags.setPlaceholderText("@work @phone")
        tag_values = sorted(
            {f"@{str(tag).lstrip('@')}" for tag in (known_tags or []) if str(tag).strip()},
            key=str.casefold,
        )
        self._tag_model = QStringListModel(tag_values, self)
        self._tag_completer = QCompleter(self._tag_model, self)
        self._configure_completer(self._tag_completer)
        self._tag_completer.setWidget(self.tags)
        self._tag_completer.activated[str].connect(self._replace_tag_completion)
        self.tags.textEdited.connect(self._complete_tag)
        form.addRow("Tags:", self.tags)
        self.destination = QLineEdit(self)
        self.destination.setPlaceholderText(
            ":Projects:Launch"
            if self._destination_required
            else ":Projects:Launch (leave blank to keep in place)"
        )
        if triage:
            recommendation = item.get("recommendation") or {}
            self.destination.setText(str(recommendation.get("destination") or ""))
        self._destination_original_value = self.destination.text()
        self._destination_dirty = False
        self._destination_browsing = False
        self._destination_model = QStringListModel([], self)
        self._destination_completer = QCompleter(self._destination_model, self)
        self._configure_completer(self._destination_completer)
        # Keep this as a suggestions-only popup. Attaching via QLineEdit.setCompleter()
        # lets Qt treat the first match as an implicit completion in some styles.
        self._destination_completer.setWidget(self.destination)
        self._destination_completer.activated[str].connect(self._choose_destination_completion)
        self.destination.textEdited.connect(self._on_destination_edited)
        self._destination_search_timer = QTimer(self)
        self._destination_search_timer.setSingleShot(True)
        self._destination_search_timer.setInterval(50)
        self._destination_search_timer.timeout.connect(self._refresh_destination_completions)
        if self._has_destination:
            form.addRow("Move/File to:", self.destination)
        else:
            self.destination.hide()
        self.destination_error = QLabel("Choose a destination page.")
        self.destination_error.setStyleSheet(f"color: {inspector.ERROR};")
        self.destination_error.setVisible(False)
        if self._destination_required:
            form.addRow("", self.destination_error)
        if item.get("path") or item.get("line"):
            form.addRow("Page / Line:", source)
        else:
            source.hide()
        for row in range(form.rowCount()):
            entry = form.itemAt(row, QFormLayout.LabelRole)
            if entry is not None and isinstance(entry.widget(), QLabel):
                key = entry.widget()
                if key.text():
                    key.setText(key.text().rstrip(":").upper())
                    key.setObjectName("taskInspectorSourceKey" if key.text() == "PAGE / LINE" else "taskInspectorKey")
                    key.setFixedWidth(100)
        layout.addLayout(form)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.buttons.button(QDialogButtonBox.Save).setObjectName("taskInspectorSave")
        footer = QHBoxLayout()
        hint = QLabel(shortcut_hint("Ctrl-Enter saves"))
        hint.setObjectName("taskInspectorHint")
        footer.addWidget(hint)
        footer.addStretch()
        footer.addWidget(self.buttons)
        layout.addLayout(footer)

        self._shortcuts = []
        for sequence in ("Ctrl+Return", "Ctrl+Enter", "Meta+Return", "Meta+Enter"):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(self._save_from_shortcut)
            self._shortcuts.append(shortcut)
        if self._has_destination:
            focus_destination = QShortcut(QKeySequence("Ctrl+L"), self)
            focus_destination.activated.connect(self.destination.setFocus)
            self._shortcuts.append(focus_destination)
        if not self.triage:
            for sequence in ("Ctrl+D", "Meta+D"):
                shortcut = QShortcut(QKeySequence(sequence), self.text_edit)
                shortcut.setContext(Qt.WidgetShortcut)
                shortcut.activated.connect(self._insert_note_date)
                self._shortcuts.append(shortcut)
        for sequence, direction in (("Ctrl+Shift+J", 1), ("Ctrl+Shift+K", -1)):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(lambda step=direction: self._handle_vi_focus_or_dropdown(step)
                                       if self._vi_mode else self._cycle_editor_focus(step))
            self._shortcuts.append(shortcut)
        if self._vi_mode and vi_navigation_sequences()[0] != "Ctrl+Shift+J":
            forward_sequence, backward_sequence = vi_navigation_sequences()
            destination_next = QShortcut(QKeySequence(forward_sequence), self)
            destination_next.setContext(Qt.WidgetWithChildrenShortcut)
            destination_next.activated.connect(
                lambda: self._handle_vi_focus_or_dropdown(1)
            )
            destination_previous = QShortcut(QKeySequence(backward_sequence), self)
            destination_previous.setContext(Qt.WidgetWithChildrenShortcut)
            destination_previous.activated.connect(
                lambda: self._handle_vi_focus_or_dropdown(-1)
            )
            self._shortcuts.extend([destination_next, destination_previous])

        self._focus_inputs = [self.text_edit]
        if self.outcome is not None:
            self._focus_inputs.append(self.outcome)
        self._focus_inputs.extend(
            [self.status, self.priority, self.start, self.due, self.tags]
        )
        if self._has_destination:
            self._focus_inputs.append(self.destination)
        for widget in self._focus_inputs:
            widget.installEventFilter(self)
        self._completion_views = [self._tag_completer.popup(), self._destination_completer.popup()]
        for view in self._completion_views:
            view.installEventFilter(self)
        for combo in (self.outcome, self.status, self.priority):
            if combo is None:
                continue
            view = combo.view()
            view.installEventFilter(self)
            self._combo_views.append(view)
        self._combo_original_indices = {
            combo: combo.currentIndex()
            for combo in (self.outcome, self.status, self.priority)
            if combo is not None
        }

        if self._vi_mode and not self.triage:
            self._set_task_vi_edit_mode(False)

        focus_map = {
            "text": self.text_edit,
            "tags": self.tags,
            "destination": self.destination,
            "due": self.due,
            "start": self.start,
        }
        initial = focus_map.get(focus_field or "text", self.text_edit)
        (initial if initial in self._focus_inputs else self.text_edit).setFocus()
        self._initial_edit_state = self._edit_state()

    @staticmethod
    def _configure_completer(completer: QCompleter) -> None:
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        completer.setCompletionMode(QCompleter.PopupCompletion)
        completer.setFilterMode(Qt.MatchContains)

    def _apply_focus_style(self) -> None:
        inspector = self._inspector_colors
        accent = self._accent_color
        self.setStyleSheet(
            f"""
            QDialog#taskQuickEditor {{
                background: {inspector.BACKGROUND}; color: {inspector.TEXT};
                border: 1px solid {inspector.ACCENT};
            }}
            QDialog#taskQuickEditor QLabel {{ color: {inspector.TEXT}; background: transparent; border: none; }}
            QDialog#taskQuickEditor QLabel#taskInspectorHeader {{ color: {self._label_color}; font-size: 12px; font-weight: bold; padding: 3px 0 7px; }}
            QDialog#taskQuickEditor QLabel#taskAncestryPath {{ color: {inspector.MUTED}; font-size: 11px; padding-bottom: 3px; }}
            QDialog#taskQuickEditor QLabel#taskInspectorKey {{ color: {self._label_color}; font-size: 11px; padding-top: 7px; }}
            QDialog#taskQuickEditor QLabel#taskInspectorSourceKey {{ color: {inspector.MUTED}; font-size: 11px; padding-top: 7px; }}
            QDialog#taskQuickEditor QLabel#taskSourcePath {{
                color: {inspector.MUTED}; padding: 7px 0; border: none;
            }}
            QDialog#taskQuickEditor QLabel#taskInspectorHint {{ color: {inspector.MUTED}; font-size: 10px; }}
            QDialog#taskQuickEditor QLineEdit, QDialog#taskQuickEditor QComboBox {{
                background: {inspector.SURFACE}; color: {inspector.TEXT};
                border: 2px solid {inspector.DIVIDER}; border-radius: 4px;
                padding: 5px 8px; min-height: 20px;
                selection-background-color: {accent}; selection-color: {inspector.ON_ACCENT};
            }}
            QDialog#taskQuickEditor QComboBox {{ padding-right: 26px; }}
            QDialog#taskQuickEditor QTextEdit, QDialog#taskQuickEditor QPlainTextEdit {{
                background: {inspector.SURFACE}; color: {inspector.TEXT};
                border: 2px solid {inspector.DIVIDER}; border-radius: 4px;
                selection-background-color: {accent}; selection-color: {inspector.ON_ACCENT};
            }}
            QDialog#taskQuickEditor QPushButton, QDialog#taskQuickEditor QToolButton {{
                background: {inspector.SURFACE}; color: {inspector.TEXT};
                border: 2px solid {inspector.DIVIDER}; border-radius: 4px; padding: 6px 12px;
            }}
            QDialog#taskQuickEditor QPushButton:hover, QDialog#taskQuickEditor QToolButton:hover {{ border-color: {inspector.ACCENT}; }}
            QDialog#taskQuickEditor QToolButton#taskCompletionCheckbox {{
                background: transparent; border: 1px solid transparent; border-radius: 3px;
                padding: 0; font-size: 18px; color: {task_checkbox_color(inspector.BACKGROUND)};
            }}
            QDialog#taskQuickEditor QToolButton#taskCompletionCheckbox:hover,
            QDialog#taskQuickEditor QToolButton#taskCompletionCheckbox:focus {{ border-color: {inspector.ACCENT}; }}
            QDialog#taskQuickEditor QPushButton#taskInspectorSave {{ background: {accent}; color: {inspector.ON_ACCENT}; border-color: {accent}; font-weight: bold; }}
            QDialog#taskQuickEditor QLineEdit:focus,
            QDialog#taskQuickEditor QTextEdit:focus,
            QDialog#taskQuickEditor QPlainTextEdit:focus,
            QDialog#taskQuickEditor QComboBox:focus {{
                border: 2px solid {accent};
                border-radius: 5px;
            }}
            QDialog#taskQuickEditor QAbstractItemView::item:selected {{
                background-color: {accent};
                color: {inspector.ON_ACCENT};
            }}
            QDialog#taskQuickEditor QAbstractItemView {{
                background: {inspector.SURFACE}; color: {inspector.TEXT};
                border: 1px solid {inspector.ACCENT};
            }}
            """
        )

    def _task_text(self):
        if isinstance(self.text_edit, TaskTextEditor):
            return self.text_edit.task_text()
        return self.text_edit.toPlainText()

    def _set_task_vi_edit_mode(self, editing: bool, *, append: bool = False) -> None:
        if not self._vi_mode or self.triage:
            return
        self.text_edit.set_vi_mode_enabled(True)
        self.text_edit._vi_pending_activation = False
        if append and editing:
            cursor = self.text_edit.textCursor()
            cursor.movePosition(QTextCursor.Right)
            self.text_edit.setTextCursor(cursor)
        if editing:
            self.text_edit._enter_vi_insert_mode()
        else:
            self.text_edit._enter_vi_navigation_mode(force_emit=True)
        self.text_edit.setViewportMargins(0, 0, 0, 18)

    def _update_task_mode_hint(self, editing):
        self._task_vi_edit_mode = bool(editing)
        if self.task_mode_hint is not None:
            self.task_mode_hint.setText("INSERT" if editing else "NAV")
            self._position_task_mode_hint()

    def _position_task_mode_hint(self):
        if self.task_mode_hint is not None:
            self.task_mode_hint.adjustSize()
            self.task_mode_hint.move(self.text_edit.width() - self.task_mode_hint.width() - 7,
                                     self.text_edit.height() - self.task_mode_hint.height() - 3)
            self.task_mode_hint.raise_()

    def _update_task_nav_cursor(self) -> None:
        if isinstance(self.text_edit, TaskTextEditor):
            self.text_edit._maybe_update_vi_cursor()

    def _handle_task_vi_key(self, event) -> bool:
        if not self._vi_mode or self.triage or event.key() != Qt.Key_Escape:
            return False
        if self.text_edit._pending_task_delete:
            self.text_edit._pending_task_delete = False
        elif self.text_edit._vi_pending_prefix:
            self.text_edit._clear_vi_prefix()
        elif self.text_edit._vi_insert_mode:
            self._set_task_vi_edit_mode(False)
        elif self.text_edit.textCursor().positionInBlock() > 0:
            self.text_edit._move_to_line_start_on_escape()
        else:
            self.reject()
        event.accept()
        return True

    def _date_field(self, edit: QLineEdit, tooltip: str) -> QWidget:
        container = QWidget(self)
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        row.addWidget(edit, 1)
        button = QToolButton(container)
        button.setText("📅")
        button.setToolTip(tooltip)
        button.setFocusPolicy(Qt.NoFocus)
        button.clicked.connect(lambda _checked=False, target=edit, anchor=button: self._pick_date(target, anchor))
        row.addWidget(button)
        container.button = button  # type: ignore[attr-defined]
        return container

    def _pick_date(self, target: QLineEdit, anchor: QToolButton) -> None:
        anchor_pos = anchor.mapToGlobal(QPoint(0, anchor.height() + 4))
        picker = DateInsertDialog(
            self,
            anchor_pos=anchor_pos,
            accept_on_double_click=True,
            accept_on_enter=True,
            allow_nav_keys=False,
            use_vi_keys=self._vi_mode,
            keep_edit_focus=True,
            vault_accent_color=self._accent_color,
        )
        if picker.exec() == QDialog.Accepted:
            selected = picker.selected_date_text()
            if selected:
                target.setText(selected)
                target.setFocus()
                target.selectAll()

    def _insert_note_date(self):
        cursor = self.text_edit.textCursor()
        anchor = self.text_edit.viewport().mapToGlobal(self.text_edit.cursorRect().bottomRight())
        picker = DateInsertDialog(self, anchor_pos=anchor, accept_on_double_click=True,
            accept_on_enter=True, allow_nav_keys=True, use_vi_keys=self._vi_mode,
            keep_edit_focus=True, vault_accent_color=self._accent_color)
        if picker.exec() == QDialog.Accepted:
            text = picker.selected_date_text()
            if text:
                self._set_task_vi_edit_mode(True)
                cursor.insertText(text)
                self.text_edit.setTextCursor(cursor)
        self.text_edit.setFocus()

    def _complete_tag(self, _text: str) -> None:
        self._tags_dirty = self.tags.text() != self._tags_original_value
        prefix = self.tags.text()[: self.tags.cursorPosition()]
        match = re.search(r"(?:^|[\s,])(@?[^\s,]*)$", prefix)
        if not match:
            self._tags_browsing = False
            self._tag_completer.popup().hide()
            return
        token = match.group(1)
        if not token:
            self._tags_browsing = False
            self._tag_completer.popup().hide()
            return
        self._tag_completer.setCompletionPrefix(token)
        if token and self._tag_completer.completionCount():
            self._tags_browsing = True
            self._tag_completer.popup().setMinimumWidth(self.tags.width())
            self._tag_completer.complete(self.tags.cursorRect())
            self._tag_completer.popup().clearSelection()
            self._tag_completer.popup().setCurrentIndex(QModelIndex())
        else:
            self._tags_browsing = False
            self._tag_completer.popup().hide()

    def _replace_tag_completion(self, completion: str) -> None:
        text = self.tags.text()
        cursor = self.tags.cursorPosition()
        match = re.search(r"(?:^|[\s,])(@?[^\s,]*)$", text[:cursor])
        if not match:
            return
        start = match.start(1)
        updated = text[:start] + completion + text[cursor:]
        self.tags.setText(updated)
        self.tags.setCursorPosition(start + len(completion))
        self._tags_dirty = self.tags.text() != self._tags_original_value
        self._tags_browsing = False
        self._tag_completer.popup().hide()

    def _reset_tags(self) -> bool:
        if not (self._tags_dirty or self._tags_browsing):
            return False
        self._tag_completer.popup().hide()
        self.tags.setText(self._tags_original_value)
        self.tags.setCursorPosition(len(self.tags.text()))
        self._tags_dirty = False
        self._tags_browsing = False
        return True

    def _on_destination_edited(self, _text: str) -> None:
        self._destination_dirty = self.destination.text() != self._destination_original_value
        self._destination_browsing = bool(self.destination.text().strip())
        self._queue_destination_search()

    def _queue_destination_search(self) -> None:
        if self.destination.text().strip():
            self._destination_search_timer.start()
        else:
            self._destination_search_timer.stop()
            self._destination_model.setStringList([])
            self._destination_completer.popup().hide()

    def _refresh_destination_completions(self) -> None:
        query = self.destination.text().strip().lstrip(":")
        if not self._page_search or not query:
            self._destination_model.setStringList([])
            return
        try:
            values = list(dict.fromkeys(self._page_search(query)))
        except Exception:
            values = []
        self._destination_model.setStringList(values)
        self._destination_completer.setCompletionPrefix(self.destination.text().strip())
        if values:
            self._destination_completer.popup().setMinimumWidth(self.destination.width())
            self._destination_completer.complete(self.destination.cursorRect())
            self._destination_completer.popup().clearSelection()
            self._destination_completer.popup().setCurrentIndex(QModelIndex())
        else:
            self._destination_completer.popup().hide()

    def _choose_destination_completion(self, value: str) -> None:
        self.destination.setText(str(value or ""))
        self.destination.setCursorPosition(len(self.destination.text()))
        self._destination_dirty = self.destination.text() != self._destination_original_value
        self._destination_browsing = False
        self._destination_search_timer.stop()
        self._destination_completer.popup().hide()

    def _reset_destination(self) -> bool:
        if not (self._destination_dirty or self._destination_browsing):
            return False
        self._destination_search_timer.stop()
        self._destination_completer.popup().hide()
        self._destination_model.setStringList([])
        self.destination.setText(self._destination_original_value)
        self.destination.setCursorPosition(len(self.destination.text()))
        self._destination_dirty = False
        self._destination_browsing = False
        return True

    def _move_destination_completion_selection(self, direction: int) -> bool:
        popup = self._destination_completer.popup()
        if not (self.focusWidget() is self.destination or popup.hasFocus()):
            return False
        if not popup.isVisible():
            return False
        model = self._destination_completer.completionModel()
        row_count = model.rowCount()
        if not row_count:
            return False
        current_row = popup.currentIndex().row()
        if direction > 0:
            next_row = 0 if current_row < 0 else min(current_row + 1, row_count - 1)
        else:
            next_row = row_count - 1 if current_row < 0 else max(current_row - 1, 0)
        popup.setCurrentIndex(model.index(next_row, 0))
        return True

    def _move_tag_completion_selection(self, direction: int) -> bool:
        popup = self._tag_completer.popup()
        if not (self.tags.hasFocus() or popup.hasFocus()) or not popup.isVisible():
            return False
        model = self._tag_completer.completionModel()
        row_count = model.rowCount()
        if not row_count:
            return False
        current_row = popup.currentIndex().row()
        if direction > 0:
            next_row = 0 if current_row < 0 else min(current_row + 1, row_count - 1)
        else:
            next_row = row_count - 1 if current_row < 0 else max(current_row - 1, 0)
        popup.setCurrentIndex(model.index(next_row, 0))
        return True

    def _active_combo_popup(self) -> Optional[QComboBox]:
        for combo in (self.outcome, self.status, self.priority):
            if combo is not None and combo.view().isVisible():
                return combo
        return None

    def _move_combo_selection(self, combo: QComboBox, direction: int) -> bool:
        if combo.count() <= 0:
            return False
        combo.setCurrentIndex((combo.currentIndex() + direction) % combo.count())
        combo.view().setCurrentIndex(combo.model().index(combo.currentIndex(), combo.modelColumn(), combo.rootModelIndex()))
        return True

    def _reset_combo(self, combo: QComboBox) -> None:
        combo.hidePopup()
        combo.setCurrentIndex(self._combo_original_indices.get(combo, combo.currentIndex()))
        combo.setFocus()

    def _restore_focused_field(self, watched) -> bool:
        combo = watched if isinstance(watched, QComboBox) else next(
            (
                candidate
                for candidate in (self.outcome, self.status, self.priority)
                if candidate is not None and candidate.view() is watched
            ),
            None,
        )
        if combo is not None:
            original = self._combo_original_indices.get(combo, combo.currentIndex())
            if combo.currentIndex() != original or combo.view().isVisible():
                self._reset_combo(combo)
                return True
            return False
        if watched is self.text_edit:
            changed = self._task_text() != self._text_original_value
            if changed:
                cursor_position = min(
                    self.text_edit.textCursor().position(),
                    len(self._text_original_value),
                )
                if isinstance(self.text_edit, TaskTextEditor):
                    self.text_edit.load_task_text(self._text_original_value)
                else:
                    self.text_edit.setPlainText(self._text_original_value)
                cursor = self.text_edit.textCursor()
                cursor.setPosition(cursor_position)
                self.text_edit.setTextCursor(cursor)
                if self._vi_mode and not self.triage:
                    self._set_task_vi_edit_mode(False)
                return True
            return False
        if watched is self.tags:
            return self._reset_tags()
        if watched is self.destination:
            return self._reset_destination()
        if watched in self._line_original_values:
            original = self._line_original_values[watched]
            if watched.text() != original:
                watched.setText(original)
                watched.setCursorPosition(len(original))
                return True
        return False

    def _cycle_editor_focus(self, direction: int) -> bool:
        focused = self.focusWidget()
        if focused not in self._focus_inputs:
            focused = getattr(self, "_last_focus_input", self.text_edit)
        self._tag_completer.popup().hide()
        self._destination_completer.popup().hide()
        for combo in (self.outcome, self.status, self.priority):
            if combo is not None and combo.view().isVisible():
                combo.hidePopup()
        current = self._focus_inputs.index(focused)
        self.activateWindow()
        self._focus_inputs[(current + direction) % len(self._focus_inputs)].setFocus()
        return True

    def _handle_vi_focus_or_dropdown(self, direction: int) -> None:
        combo = self._active_combo_popup()
        if combo is not None:
            self._move_combo_selection(combo, direction)
            return
        tag_popup = self._tag_completer.popup()
        tag_active = self.tags.hasFocus() or tag_popup.hasFocus()
        if tag_active and self._tags_browsing:
            if not tag_popup.isVisible():
                self._complete_tag(self.tags.text())
            if tag_popup.isVisible():
                self._move_tag_completion_selection(direction)
            return
        popup = self._destination_completer.popup()
        destination_active = self.destination.hasFocus() or popup.hasFocus()
        if destination_active and self._destination_browsing:
            if not popup.isVisible():
                self._destination_search_timer.stop()
                self._refresh_destination_completions()
            if popup.isVisible():
                self._move_destination_completion_selection(direction)
            return
        self._cycle_editor_focus(direction)

    def eventFilter(self, watched, event) -> bool:  # type: ignore[override]
        if ((watched in self._focus_inputs or watched in self._combo_views
                or watched in getattr(self, "_completion_views", []))
                and event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress)
                and event.key() in (Qt.Key_Return, Qt.Key_Enter)
                and (event.modifiers() & ~Qt.KeypadModifier) in (Qt.ControlModifier, Qt.MetaModifier)):
            event.accept()
            if event.type() == QEvent.KeyPress and not event.isAutoRepeat():
                self._save_from_shortcut()
            return True
        if ((watched in self._focus_inputs or watched in self._combo_views
                or watched in getattr(self, "_completion_views", []))
                and event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress)
                and event.key() in (Qt.Key_J, Qt.Key_K)
                and (event.modifiers() & ~Qt.KeypadModifier) in (
                    Qt.ControlModifier | Qt.ShiftModifier, Qt.MetaModifier | Qt.ShiftModifier)):
            event.accept()
            if event.type() == QEvent.KeyPress:
                direction = 1 if event.key() == Qt.Key_J else -1
                if self._vi_mode:
                    self._handle_vi_focus_or_dropdown(direction)
                else:
                    self._cycle_editor_focus(direction)
            return True
        if watched is self.text_edit and event.type() == QEvent.Resize:
            self._position_task_mode_hint()
        if watched in self._focus_inputs and event.type() == QEvent.FocusIn:
            self._last_focus_input = watched
        if watched is self.text_edit and event.type() in (QEvent.FocusIn, QEvent.FocusOut):
            QTimer.singleShot(0, self._update_task_nav_cursor)
        if (watched in self._focus_inputs or watched in self._combo_views) and event.type() == QEvent.KeyPress:
            key = event.key()
            combo = watched if isinstance(watched, QComboBox) else next(
                (candidate for candidate in (self.outcome, self.status, self.priority)
                 if candidate is not None and candidate.view() is watched), None)
            if self._vi_mode and combo is not None and key in (Qt.Key_J, Qt.Key_K) and (
                    event.modifiers() == Qt.NoModifier or is_vi_navigation_chord(event.modifiers())):
                self._move_combo_selection(combo, 1 if key == Qt.Key_J else -1)
                event.accept()
                return True
            if combo is not None and watched in self._combo_views and key in (Qt.Key_Return, Qt.Key_Enter):
                row = combo.view().currentIndex().row()
                if row >= 0:
                    combo.setCurrentIndex(row)
                combo.hidePopup()
                combo.setFocus()
                event.accept()
                return True
            if not self.triage and key == Qt.Key_Escape:
                if combo is not None and combo.view().isVisible():
                    self._reset_combo(combo)
                elif watched is self.tags and self._tag_completer.popup().isVisible():
                    self._reset_tags()
                elif watched is self.destination and self._destination_completer.popup().isVisible():
                    self._reset_destination()
                elif watched is self.text_edit and self._handle_task_vi_key(event):
                    return True
                else:
                    self.reject()
                event.accept()
                return True
            if watched is self.text_edit and self._handle_task_vi_key(event):
                return True
            if watched in (self.start, self.due) and key in (Qt.Key_Return, Qt.Key_Enter) and not event.modifiers():
                picker = self.start_picker if watched is self.start else self.due_picker
                self._pick_date(watched, picker.button)
                event.accept()
                return True
            if key == Qt.Key_Escape and self._restore_focused_field(watched):
                event.accept()
                return True
            if watched is self.text_edit and key == Qt.Key_Escape:
                self.reject()
                event.accept()
                return True
            if watched in self._combo_views:
                combo = next(
                    (candidate for candidate in (self.outcome, self.status, self.priority) if candidate is not None and candidate.view() is watched),
                    None,
                )
                if combo is not None and key == Qt.Key_Escape:
                    self._reset_combo(combo)
                    event.accept()
                    return True
            if isinstance(watched, QComboBox) and key == Qt.Key_Escape:
                original = self._combo_original_indices.get(watched, watched.currentIndex())
                if watched.currentIndex() != original:
                    self._reset_combo(watched)
                    event.accept()
                    return True
            if watched is self.text_edit and key in (Qt.Key_Up, Qt.Key_Down) and not event.modifiers():
                return False
            completion_popup_open = (
                (watched is self.tags and self._tag_completer.popup().isVisible())
                or (
                    watched is self.destination
                    and self._destination_completer.popup().isVisible()
                )
            )
            if watched is self.tags and self._tag_completer.popup().isVisible():
                tag_popup = self._tag_completer.popup()
                modifiers = event.modifiers() & ~Qt.KeypadModifier
                vi_dropdown_key = (
                    self._vi_mode
                    and key in (Qt.Key_J, Qt.Key_K)
                    and is_vi_navigation_chord(modifiers)
                )
                if vi_dropdown_key:
                    self._move_tag_completion_selection(1 if key == Qt.Key_J else -1)
                    event.accept()
                    return True
                if key in (Qt.Key_Return, Qt.Key_Enter) and tag_popup.currentIndex().isValid():
                    self._replace_tag_completion(str(tag_popup.currentIndex().data() or ""))
                    event.accept()
                    return True
                if key == Qt.Key_Escape:
                    self._reset_tags()
                    event.accept()
                    return True
            if watched is self.tags and key == Qt.Key_Escape and self._reset_tags():
                event.accept()
                return True
            if watched is self.destination and completion_popup_open:
                popup = self._destination_completer.popup()
                model = self._destination_completer.completionModel()
                modifiers = event.modifiers() & ~Qt.KeypadModifier
                vi_dropdown_key = (
                    self._vi_mode
                    and key in (Qt.Key_J, Qt.Key_K)
                    and is_vi_navigation_chord(modifiers)
                )
                if key in (Qt.Key_Down, Qt.Key_Up) or vi_dropdown_key:
                    moving_down = key in (Qt.Key_Down, Qt.Key_J)
                    self._move_destination_completion_selection(1 if moving_down else -1)
                    event.accept()
                    return True
                if key in (Qt.Key_Return, Qt.Key_Enter) and popup.currentIndex().isValid():
                    self._choose_destination_completion(str(popup.currentIndex().data() or ""))
                    event.accept()
                    return True
                if key == Qt.Key_Escape:
                    self._reset_destination()
                    event.accept()
                    return True
            if watched is self.destination and key == Qt.Key_Escape and self._reset_destination():
                event.accept()
                return True
            modifiers = event.modifiers() & ~Qt.KeypadModifier
            destination_vi_key = (
                watched is self.destination
                and self._vi_mode
                and self._destination_browsing
                and key in (Qt.Key_J, Qt.Key_K)
                and is_vi_navigation_chord(modifiers)
            )
            if destination_vi_key:
                self._handle_vi_focus_or_dropdown(1 if key == Qt.Key_J else -1)
                event.accept()
                return True
            if completion_popup_open and key in (Qt.Key_Down, Qt.Key_Up):
                return super().eventFilter(watched, event)
            direction = 0
            if key == Qt.Key_Down:
                direction = 1
            elif key == Qt.Key_Up:
                direction = -1
            elif self._vi_mode and key in (Qt.Key_J, Qt.Key_K):
                editable = isinstance(watched, (QLineEdit, QPlainTextEdit, QTextEdit))
                if not editable or event.modifiers() & Qt.ControlModifier:
                    direction = 1 if key == Qt.Key_J else -1
            if direction:
                self._cycle_editor_focus(direction)
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if self._positioned:
            return
        self._positioned = True
        rect = self._anchor_rect
        anchor = rect.center() if rect is not None else self._anchor_pos
        bounds = popup_available_geometry(anchor=anchor, parent=self.parentWidget() or self)
        self.resize(fit_size_to_bounds(self.size().expandedTo(self.sizeHint()), bounds, margin=24))
        # Keep the editor in the upper-middle work area instead of pushing its
        # Save row against the screen edge when the selected task is near the bottom.
        y = bounds.top() + max(0, bounds.height() - self.height()) // 3
        if anchor is None:
            x = bounds.left() + (bounds.width() - self.width()) // 2
        else:
            right = rect.right() + 1 if rect is not None else anchor.x()
            left = rect.left() if rect is not None else anchor.x()
            x = right + 10
            if x + self.width() > bounds.right() + 1 - 24:
                x = left - self.width() - 10
            y = min(y, anchor.y() - self.height() // 3)
        self.move(clamp_popup_top_left(QPoint(x, y), self.size(), bounds, margin=24))

    def _save_from_shortcut(self) -> None:
        self.save_and_next = self.triage
        self.accept()

    def _sync_task_checkbox(self) -> None:
        done = self.status.currentData() == "done"
        self.task_checkbox.setChecked(done)
        self.task_checkbox.setText("☑" if done else "☐")
        self.task_checkbox.setToolTip("Reopen task" if done else "Mark task complete")

    def _open_ancestor_page(self, link) -> None:
        ancestors = self.item.get("ancestors") or []
        if link.isdigit() and int(link) < len(ancestors):
            self._open_source_page(ancestors[int(link)])

    def _open_source_page(self, target=None) -> None:
        item = dict(self.item if target is None else target)
        if self._open_page is None or not item.get("path"):
            return
        self.reject()
        if self.isVisible():
            return  # Unsaved-edits prompt or save validation kept the dialog open.
        # Let the caller finish handling the modal result (including saving edits)
        # before navigating to the source page.
        open_page = self._open_page
        QTimer.singleShot(0, lambda: open_page(item))

    def _edit_state(self):
        # Compare raw fields so incomplete dates and whitespace edits are safe
        # to check without invoking save-time parsing or validation.
        return (self._task_text(), self.status.currentData(), self.priority.currentData(),
                self.start.text(), self.due.text(), self.tags.text(), self.destination.text(),
                self.outcome.currentData() if self.outcome is not None else None)

    def reject(self) -> None:
        if (not self.triage and hasattr(self, "_initial_edit_state")
                and self._edit_state() != self._initial_edit_state):
            choice = SaveChangesDialog.question(
                self, "Unsaved task edits", "Save changes to this task?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
            if choice == QMessageBox.Save:
                self.accept()
                return
            if choice != QMessageBox.Discard:
                return
        super().reject()

    def accept(self) -> None:  # type: ignore[override]
        if not self.triage and not self._task_text().partition("\n")[0].strip():
            self.save_and_next = False
            self.task_text_error.setVisible(True)
            self.text_edit.setFocus()
            return
        if self._destination_required and not self.destination.text().strip():
            self.save_and_next = False
            self.destination_error.setVisible(True)
            self.destination.setFocus()
            return
        self.destination_error.setVisible(False)
        super().accept()

    def values(self) -> dict:
        raw_text = self._task_text()
        title, separator, notes = raw_text.partition("\n")
        tags = [value.lstrip("@") for value in re.split(r"[\s,]+", self.tags.text()) if value]
        destination = (self.destination.text().strip() or None) if self._has_destination else None
        if self._destination_required and not destination:
            raise ValueError("Choose a destination page before saving.")
        return {
            "text": raw_text.strip() if self.triage else title.strip(),
            **({"notes": notes if separator else "", "expected_notes": str(self.item.get("notes") or "")}
               if not self.triage else {}),
            "status": self.status.currentData(),
            "priority": int(self.priority.currentData() or 0),
            "start": parse_date_shortcut(self.start.text()),
            "due": parse_date_shortcut(self.due.text()),
            "tags": tags,
            "destination": destination,
            "action": self.outcome.currentData() if self.outcome else None,
        }
