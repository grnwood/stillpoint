from __future__ import annotations

import html
import re
from datetime import date, timedelta
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QModelIndex, QPoint, QRect, QStringListModel, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPalette, QPixmap, QShortcut, QTextCursor, QTextOption
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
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

from sp.app import config
from sp.app.task_notes import flat_note_text
from sp.app.ui.save_changes_dialog import TaskSaveChangesDialog
from .date_insert_dialog import DateInsertDialog
from .date_input import DateInputCompletion
from .screen_positioning import clamp_popup_top_left, popup_available_geometry, fit_size_to_bounds
from .keyboard_shortcuts import is_vi_navigation_chord, vi_navigation_sequences, shortcut_hint
from .task_text_editor import TaskTextEditor
from .find_replace_bar import FindReplaceBar
from .task_inspector_style import task_inspector_colors, task_source_location, task_label_color, task_checkbox_color
from .task_style import priority_brush, priority_time_label, due_colors_from_task, task_semantic_colors
from .theme import theme_value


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
        if (self._clickable and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space)
                and not (event.modifiers() & ~Qt.KeypadModifier)):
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
        new_task: bool = False,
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
        self.notes_edit = None
        self._draft_note_block = None
        inspector = self._inspector_colors = task_inspector_colors(parent or self, vault_accent_color)
        self._accent_color = inspector.ACCENT
        self._label_color = task_label_color()
        self.setObjectName("taskQuickEditor")
        self.setFont(QApplication.font())
        palette = self.palette()
        for role, color in ((QPalette.Window, inspector.BACKGROUND), (QPalette.Base, inspector.SURFACE),
                            (QPalette.Text, inspector.TEXT), (QPalette.WindowText, inspector.TEXT),
                            (QPalette.Button, inspector.SURFACE), (QPalette.ButtonText, inspector.TEXT),
                            (QPalette.PlaceholderText, inspector.MUTED),
                            (QPalette.Highlight, self._accent_color), (QPalette.HighlightedText, inspector.ON_ACCENT)):
            palette.setColor(role, QColor(color))
        self.setPalette(palette)
        self._apply_focus_style()
        self.setWindowTitle(dialog_title or ("Process Capture" if triage else "New Task" if new_task else "Edit Task"))
        self.setModal(True)
        self.resize(620, 590)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        header = QLabel("▸ CAPTURE // PROCESS" if triage else "▸ TASK // NEW" if new_task else "▸ TASK // EDIT")
        header.setObjectName("taskInspectorHeader")
        header_row = QHBoxLayout()
        header_row.addWidget(header)
        header_row.addStretch()
        self.urgency_badge = QLabel(self)
        self.urgency_badge.setObjectName("taskUrgencyBadge")
        self.urgency_badge.setAccessibleName("Task urgency and priority")
        header_row.addWidget(self.urgency_badge)
        self.close_button = QToolButton(self)
        self.close_button.setObjectName("taskEditorClose")
        self.close_button.setText("×")
        self.close_button.setAccessibleName("Close task editor")
        self.close_button.setToolTip("Close task editor")
        self.close_button.setCursor(Qt.PointingHandCursor)
        self.close_button.setFocusPolicy(Qt.NoFocus)
        self.close_button.setFixedSize(28, 24)
        self.close_button.clicked.connect(self.reject)
        header_row.addWidget(self.close_button)
        layout.addLayout(header_row)
        self.font_zoom_out = QToolButton(self)
        self.font_zoom_in = QToolButton(self)
        for button, text, step, name in (
            (self.font_zoom_out, "−", -1, "Decrease task editor font size"),
            (self.font_zoom_in, "+", 1, "Increase task editor font size"),
        ):
            button.setText(text)
            button.setAccessibleName(name)
            button.setFocusPolicy(Qt.NoFocus)
            button.clicked.connect(lambda _checked=False, delta=step: self._zoom_editor(delta))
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
        source = self.source_link = _SourceLocationLabel(task_source_location(item), self,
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
            self.text_edit = TaskTextEditor(self, role="title")
            self.text_edit.setAccessibleName("Task title")
            self.text_edit.setPlaceholderText("What needs to be done?")
            self.text_edit.load_task_text(str(item.get("text") or ""))
            self.text_edit.setLineWrapMode(QTextEdit.WidgetWidth)
            self.text_edit.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            self.text_edit.setTabChangesFocus(True)
            self.text_edit.setTabStopDistance(self.text_edit.fontMetrics().horizontalAdvance(" ") * 4)
            self.text_edit.setMinimumHeight(64)
            self.text_edit.setMaximumHeight(100)
            self.text_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            self.text_edit.cursorPositionChanged.connect(self._update_task_nav_cursor)
            self.text_edit.viInsertModeChanged.connect(self._update_vi_badge)
            self.text_edit.insertDateRequested.connect(lambda: self._insert_note_date(self.text_edit))
            self.text_edit.notesRequested.connect(self._focus_notes)
            self.text_edit.newNoteRequested.connect(self._start_note)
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
            form.addRow("Task", task_field)
            self.notes_edit = TaskTextEditor(self, role="notes")
            self.notes_edit.setAccessibleName("Task notes")
            self.notes_edit.setPlaceholderText("Add a comment or more context…")
            self.notes_edit.setLineWrapMode(QTextEdit.WidgetWidth)
            self.notes_edit.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            self.notes_edit.setTabChangesFocus(True)
            self._original_notes = str(item.get("notes") or "")
            self._notes_display_original = self._notes_for_display(self._original_notes)
            self.notes_edit.load_task_text(self._notes_display_original)
            self._notes_display_original = self.notes_edit.task_text()
            self.notes_edit.setMinimumHeight(115)
            self.notes_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.MinimumExpanding)
            self.notes_edit.cursorPositionChanged.connect(self._update_task_nav_cursor)
            self.notes_edit.insertDateRequested.connect(lambda: self._insert_note_date(self.notes_edit))
            notes_panel = QFrame(self)
            notes_panel.setObjectName("taskNotesPanel")
            notes_layout = QVBoxLayout(notes_panel)
            notes_layout.setContentsMargins(48, 3, 0, 3)
            notes_layout.addWidget(self.notes_edit)
            form.addRow("Notes", notes_panel)
            self.task_text_error = QLabel("Enter a task on the first line before saving.")
            self.task_text_error.setStyleSheet(f"color: {inspector.ERROR};")
            self.task_text_error.setVisible(False)
            form.addRow("", self.task_text_error)
            self.find_bar = FindReplaceBar(self, palette_source=self.text_edit)
            self._search_editor = self.text_edit
            self.find_bar.findNextRequested.connect(lambda query, backwards, sensitive:
                self._search_editor.search_find_next(query, backwards=backwards, case_sensitive=sensitive))
            self.find_bar.replaceRequested.connect(lambda replacement: self._search_editor.search_replace_current(replacement))
            self.find_bar.replaceAllRequested.connect(lambda query, replacement, sensitive:
                self._search_editor.search_replace_all(query, replacement, case_sensitive=sensitive))
            self.find_bar.closed.connect(lambda: self._search_editor.setFocus())
            for field in (self.text_edit, self.notes_edit):
                field.findBarRequested.connect(lambda replace, backwards, query, target=field:
                    self._show_field_search(target, replace, backwards, query))
            form.addRow("", self.find_bar)
            self.notes_edit.viInsertModeChanged.connect(self._update_vi_badge)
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
        self.status_bar = QFrame(self)
        self.status_bar.setObjectName("taskEditorStatusBar")
        footer = QHBoxLayout(self.status_bar)
        footer.setContentsMargins(0, 6, 0, 0)
        hint = QLabel(shortcut_hint("Ctrl-Enter saves"))
        hint.setObjectName("taskInspectorHint")
        footer.addWidget(hint)
        footer.addStretch()
        self._vi_status_label = QLabel("INS", self.status_bar)
        self._vi_status_label.setObjectName("viStatusLabel")
        self._vi_status_label.setAccessibleName("Vi insert mode indicator")
        self._vi_status_label.setToolTip("Shows when vi insert mode is active")
        footer.addWidget(self._vi_status_label)
        footer.addWidget(self.font_zoom_out)
        footer.addWidget(self.font_zoom_in)
        footer.addWidget(self.buttons)
        layout.addWidget(self.status_bar)
        self._update_vi_badge()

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
            for field in (self.text_edit, self.notes_edit):
                for sequence in ("Ctrl+D", "Meta+D"):
                    shortcut = QShortcut(QKeySequence(sequence), field)
                    shortcut.setContext(Qt.WidgetShortcut)
                    shortcut.activated.connect(lambda target=field: self._insert_note_date(target))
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
        if self.notes_edit is not None:
            self._focus_inputs.append(self.notes_edit)
        if self.outcome is not None:
            self._focus_inputs.append(self.outcome)
        self._focus_inputs.extend(
            [self.status, self.priority, self.start, self.due, self.tags]
        )
        if self._has_destination:
            self._focus_inputs.append(self.destination)
        if source._clickable:
            self._focus_inputs.append(source)
        for previous, following in zip(self._focus_inputs, self._focus_inputs[1:]):
            self.setTabOrder(previous, following)
        if source._clickable:
            self.setTabOrder(source, self.buttons.button(QDialogButtonBox.Save))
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
            self._set_task_vi_edit_mode(bool(new_task))
            self._set_task_vi_edit_mode(False, editor=self.notes_edit)

        focus_map = {
            "text": self.text_edit,
            "notes": self.notes_edit,
            "new_note": self.notes_edit,
            "tags": self.tags,
            "destination": self.destination,
            "due": self.due,
            "start": self.start,
        }
        initial = focus_map.get(focus_field or "text", self.text_edit)
        default_size = self.text_edit.font().pointSize()
        self.editor_font_size = config.load_panel_font_size("task_editor_font_size", max(6, default_size))
        self._apply_editor_font_size()
        (initial if initial in self._focus_inputs else self.text_edit).setFocus()
        self._update_vi_badge()
        self._initial_edit_state = self._edit_state()
        if focus_field == "new_note" and not self.triage:
            self._start_note()
        for field in (self.start, self.due):
            field.textChanged.connect(self._update_semantic_colors)
        self.priority.currentIndexChanged.connect(self._update_semantic_colors)
        self._update_semantic_colors()

    def _update_semantic_colors(self):
        task = {"priority": int(self.priority.currentData() or 0)}
        for key, field in (("start", self.start), ("due", self.due)):
            try:
                task[key] = parse_date_shortcut(field.text())
            except ValueError:
                task[key] = ""
        label, overdue = priority_time_label(task)
        colors = task_semantic_colors(task)
        self.urgency_badge.setText(label)
        self.urgency_badge.setVisible(bool(label))
        self.urgency_badge.setStyleSheet(
            "QLabel#taskUrgencyBadge { padding: 4px 9px; border-radius: 4px; font-weight: bold;"
            + (f"background: {colors['bg'].name()}; color: {colors['fg'].name()};" if colors else
               f"background: {self._inspector_colors.SURFACE}; color: {self._inspector_colors.TEXT};")
            + ("text-decoration: underline;" if overdue else "") + "}")
        due = due_colors_from_task(task)
        for field, colors in ((self.due, {"fg": due[0], "bg": due[1]} if due else None),
                              (self.priority, priority_brush(task["priority"]))):
            field.setStyleSheet(
                f"{type(field).__name__} {{ background: {colors['bg'].name()}; color: {colors['fg'].name()}; }}"
                if colors else "")

    def _zoom_editor(self, delta):
        self.editor_font_size = max(6, min(32, self.editor_font_size + delta))
        config.save_panel_font_size("task_editor_font_size", self.editor_font_size)
        self._apply_editor_font_size()

    def _apply_editor_font_size(self):
        for field in (self.text_edit, self.notes_edit):
            if field is None:
                continue
            if isinstance(field, TaskTextEditor):
                if field.font().pointSize() != self.editor_font_size:
                    field.set_font_point_size(self.editor_font_size)
            else:
                font = field.font()
                font.setPointSize(self.editor_font_size)
                field.setFont(font)
            field.setTabStopDistance(field.fontMetrics().horizontalAdvance(" ") * 4)
        if not self.triage:
            self.text_edit.setMaximumHeight(max(64, self.text_edit.fontMetrics().lineSpacing() * 2 + 22))
        self.font_zoom_out.setEnabled(self.editor_font_size > 6)
        self.font_zoom_in.setEnabled(self.editor_font_size < 32)
        self.font_zoom_out.setToolTip(f"Decrease task editor font size ({self.editor_font_size} pt)")
        self.font_zoom_in.setToolTip(f"Increase task editor font size ({self.editor_font_size} pt)")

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
            QFrame#taskNotesPanel {{ border: none; border-left: 2px solid {inspector.DIVIDER}; }}
            QFrame#taskEditorStatusBar {{ border: none; border-top: 1px solid {inspector.DIVIDER}; }}
            QDialog#taskQuickEditor QLabel#taskInspectorHeader {{ color: {self._label_color}; font-size: 12px; font-weight: bold; padding: 3px 0 7px; }}
            QDialog#taskQuickEditor QLabel#taskAncestryPath {{ color: {inspector.MUTED}; font-size: 11px; padding-bottom: 3px; }}
            QDialog#taskQuickEditor QLabel#taskInspectorKey {{ color: {self._label_color}; font-size: 11px; padding-top: 7px; }}
            QDialog#taskQuickEditor QLabel#taskInspectorSourceKey {{ color: {inspector.MUTED}; font-size: 11px; padding-top: 7px; }}
            QDialog#taskQuickEditor QLabel#taskSourcePath {{
                color: {inspector.MUTED}; padding: 7px 0; border: 2px solid transparent; border-radius: 4px;
            }}
            QDialog#taskQuickEditor QLabel#taskSourcePath:focus {{ border-color: {accent}; }}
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
            QDialog#taskQuickEditor QToolButton#taskEditorClose {{
                color: {inspector.ERROR}; background: transparent; border: 1px solid transparent;
                font-size: 22px; font-weight: bold; padding: 0 5px;
            }}
            QDialog#taskQuickEditor QToolButton#taskEditorClose:hover {{ border-color: {inspector.ERROR}; }}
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
            title = self.text_edit.task_text()
            notes = self._notes_text()
            return title + ("\n" + notes if notes else "")
        return self.text_edit.toPlainText()

    @staticmethod
    def _notes_for_display(notes):
        return flat_note_text(notes)

    def _notes_text(self):
        display = self.notes_edit.task_text()
        block = self._draft_note_block
        if (block is not None and block.isValid() and block == self.notes_edit.document().firstBlock()
                and not block.text().strip()):
            display = display.partition("\n")[2]
        if display == self._notes_display_original:
            return self._original_notes
        return "\n".join("\t" + line if line.strip() else "" for line in flat_note_text(display).split("\n"))

    def _start_note(self):
        cursor = self.notes_edit.textCursor()
        cursor.movePosition(QTextCursor.Start)
        block = self._draft_note_block
        reuse_blank = (block is not None and block.isValid() and block == cursor.block()
                       and not block.text().strip())
        if self.notes_edit.task_text().strip() and not reuse_blank:
            cursor.insertBlock()
            cursor.movePosition(QTextCursor.Start)
            self._draft_note_block = cursor.block()
        self.notes_edit.setTextCursor(cursor)
        self.notes_edit.setFocus()
        self._set_task_vi_edit_mode(True, editor=self.notes_edit)
        self.notes_edit.ensureCursorVisible()

    def _focus_notes(self, pasted=""):
        if pasted:
            cursor = self.notes_edit.textCursor()
            cursor.movePosition(QTextCursor.End)
            cursor.insertText(("\n" if self.notes_edit.task_text() else "") + self._notes_for_display(pasted))
            self.notes_edit.setTextCursor(cursor)
        self.notes_edit.setFocus()
        self._set_task_vi_edit_mode(bool(pasted) or not self.notes_edit.task_text().strip(), editor=self.notes_edit)

    def _show_field_search(self, field, replace, backwards, query):
        self._search_editor = field
        self.find_bar.show_bar(replace=replace, backwards=backwards, query=query)

    def _set_task_vi_edit_mode(self, editing: bool, *, append: bool = False, editor=None) -> None:
        if not self._vi_mode or self.triage:
            return
        editor = editor or self.text_edit
        editor.set_vi_mode_enabled(True)
        editor._vi_pending_activation = False
        if append and editing:
            cursor = editor.textCursor()
            cursor.movePosition(QTextCursor.Right)
            editor.setTextCursor(cursor)
        if editing:
            editor._enter_vi_insert_mode()
        else:
            editor._enter_vi_navigation_mode(force_emit=True)

    def _update_vi_badge(self, *_args):
        if not hasattr(self, "_vi_status_label"):
            return
        self._vi_status_label.setVisible(self._vi_mode and not self.triage)
        field = self.focusWidget()
        editing = field in (self.text_edit, self.notes_edit) and bool(getattr(field, "_vi_insert_mode", False))
        style = (
            f"border: 1px solid {theme_value('main_window.badge.border', '#666666')}; "
            "padding: 2px 6px; border-radius: 3px;"
        )
        if editing:
            style += (
                f"background-color: {theme_value('main_window.vi_badge.active_bg', '#ffd54d')}; "
                f"color: {theme_value('main_window.vi_badge.active_text', '#000000')};"
            )
        else:
            style += "background-color: transparent;"
        self._vi_status_label.setStyleSheet(style)

    def _update_task_nav_cursor(self) -> None:
        for field in (self.text_edit, self.notes_edit):
            if isinstance(field, TaskTextEditor):
                field._maybe_update_vi_cursor()

    def _handle_task_vi_key(self, event, editor=None) -> bool:
        if not self._vi_mode or self.triage or event.key() != Qt.Key_Escape:
            return False
        editor = editor or self.text_edit
        if editor._pending_task_delete:
            editor._pending_task_delete = False
        elif editor._vi_pending_prefix:
            editor._clear_vi_prefix()
        elif editor._vi_insert_mode:
            self._set_task_vi_edit_mode(False, editor=editor)
        elif editor.textCursor().positionInBlock() > 0:
            editor._move_to_line_start_on_escape()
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

    def _insert_note_date(self, field=None):
        field = field or self.text_edit
        cursor = field.textCursor()
        anchor = field.viewport().mapToGlobal(field.cursorRect().bottomRight())
        picker = DateInsertDialog(self, anchor_pos=anchor, accept_on_double_click=True,
            accept_on_enter=True, allow_nav_keys=True, use_vi_keys=self._vi_mode,
            keep_edit_focus=True, vault_accent_color=self._accent_color)
        if picker.exec() == QDialog.Accepted:
            text = picker.selected_date_text()
            if text:
                self._set_task_vi_edit_mode(True, editor=field)
                cursor.insertText(text)
                field.setTextCursor(cursor)
        self.activateWindow()
        field.setFocus()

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
        if watched in (self.text_edit, self.notes_edit):
            original = (self._notes_display_original if watched is self.notes_edit else
                        str(self.item.get("text") or ""))
            current = watched.task_text() if isinstance(watched, TaskTextEditor) else watched.toPlainText()
            changed = current != original
            if changed:
                cursor_position = min(watched.textCursor().position(), len(original))
                if isinstance(watched, TaskTextEditor):
                    watched.load_task_text(original)
                else:
                    watched.setPlainText(original)
                cursor = watched.textCursor()
                cursor.setPosition(cursor_position)
                watched.setTextCursor(cursor)
                if self._vi_mode and not self.triage:
                    self._set_task_vi_edit_mode(False, editor=watched)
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
        if (watched is self.text_edit and self._vi_mode and not self.triage
                and not self.text_edit._vi_insert_mode
                and event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress)
                and event.key() == Qt.Key_Space and not (event.modifiers() & ~Qt.KeypadModifier)):
            event.accept()
            if event.type() == QEvent.KeyPress and not event.isAutoRepeat():
                self.task_checkbox.toggle()
            return True
        if (event.type() == QEvent.KeyPress and event.key() == Qt.Key_G
                and not (event.modifiers() & ~Qt.KeypadModifier) and self._vi_mode
                and not self.triage and self._open_page is not None
                and ((watched in (self.text_edit, self.notes_edit) and not watched._vi_insert_mode)
                     or watched is self.source_link)):
            if not event.isAutoRepeat():
                self._open_source_page()
            event.accept()
            return True
        if (event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Tab, Qt.Key_Backtab)):
            backwards = event.key() == Qt.Key_Backtab or bool(event.modifiers() & Qt.ShiftModifier)
            if (watched is self.notes_edit or (not self.triage and (
                    (watched is self.text_edit and not backwards) or (watched is self.status and backwards)))):
                self._cycle_editor_focus(-1 if backwards else 1)
                event.accept()
                return True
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
        if watched in self._focus_inputs and event.type() == QEvent.FocusIn:
            self._last_focus_input = watched
            if not self.triage and watched in (self.text_edit, self.notes_edit):
                self._search_editor = watched
            self._update_vi_badge()
        if watched in self._focus_inputs and event.type() == QEvent.FocusOut:
            QTimer.singleShot(0, self._update_vi_badge)
        if watched in (self.text_edit, self.notes_edit) and event.type() in (QEvent.FocusIn, QEvent.FocusOut):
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
                elif watched in (self.text_edit, self.notes_edit) and self._handle_task_vi_key(event, watched):
                    return True
                else:
                    self.reject()
                event.accept()
                return True
            if watched in (self.text_edit, self.notes_edit) and self._handle_task_vi_key(event, watched):
                return True
            if watched in (self.start, self.due) and key in (Qt.Key_Return, Qt.Key_Enter) and not event.modifiers():
                picker = self.start_picker if watched is self.start else self.due_picker
                self._pick_date(watched, picker.button)
                event.accept()
                return True
            if key == Qt.Key_Escape and self._restore_focused_field(watched):
                event.accept()
                return True
            if watched in (self.text_edit, self.notes_edit) and key == Qt.Key_Escape:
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
            if watched in (self.text_edit, self.notes_edit) and key in (Qt.Key_Up, Qt.Key_Down) and not event.modifiers():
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
            choice = TaskSaveChangesDialog.question(
                self, "Unsaved task edits", "Save changes to this task?",
                QMessageBox.Save | QMessageBox.Discard, QMessageBox.Save)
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
