"""Task editing commands and keyboard behavior shared by task-list surfaces."""
from __future__ import annotations

import html
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QEvent, Qt, QPoint, QRect
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QMenu, QMessageBox

from sp.app import config
from sp.app.task_mutations import TaskMutationTarget, task_editor_notes, undo_file_mutation, reverse_file_mutation
from sp.app.task_history import TaskEdit, TaskEditHistory
from sp.app.task_hierarchy import task_ancestors_from_content
from sp.logging_flags import log_enabled
from .keyboard_shortcuts import shortcut_hint, vi_navigation_sequences, is_vi_navigation_chord
from .shortcut_reference import shortcut_table_html
from .task_quick_editor import TaskQuickEditor
from .new_task_dialog import open_new_task_dialog
from .task_history_dialog import show_task_history
from .path_utils import path_to_colon

TASK_MUTATION_GRACE_MS = 650

def _shortcut_table_html(title: str, rows: list[tuple[str, str]], *, show_context: bool = True) -> str:
    """Build compact rich text for the task-list shortcut popup."""
    return (
        f"<h3>{html.escape(title)}</h3>"
        + ("<p>These keys apply while the task list has focus.</p>" if show_context else "")
        + shortcut_table_html(QApplication.palette(), ("Action", "Key"),
                              [(action, shortcut_hint(key)) for key, action in rows])
    )


class TaskDateQuickMenu(QMenu):
    """Date-choice menu with optional vi navigation."""

    def __init__(self, parent=None, *, use_vi_keys: bool = False) -> None:
        super().__init__(parent)
        self._use_vi_keys = bool(use_vi_keys)
        self._vi_shortcuts: list[QShortcut] = []
        if self._use_vi_keys:
            for sequence, direction in zip(vi_navigation_sequences(), (1, -1)):
                shortcut = QShortcut(QKeySequence(sequence), self)
                shortcut.setContext(Qt.WidgetWithChildrenShortcut)
                shortcut.activated.connect(lambda step=direction: self._move_active(step))
                self._vi_shortcuts.append(shortcut)

    def _move_active(self, direction: int) -> None:
        choices = [action for action in self.actions() if action.isEnabled() and not action.isSeparator()]
        if not choices:
            return
        active = self.activeAction()
        current = choices.index(active) if active in choices else (-1 if direction > 0 else 0)
        self.setActiveAction(choices[(current + direction) % len(choices)])

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        key = event.key()
        modifiers = event.modifiers() & ~Qt.KeypadModifier
        plain_vi = self._use_vi_keys and not modifiers and key in (Qt.Key_J, Qt.Key_K)
        chord_vi = (
            self._use_vi_keys
            and key in (Qt.Key_J, Qt.Key_K)
            and is_vi_navigation_chord(modifiers)
        )
        if plain_vi or chord_vi:
            self._move_active(1 if key == Qt.Key_J else -1)
            event.accept()
            return
        super().keyPressEvent(event)


class TaskListActionsMixin:
    def _claim_task_history_shortcut(self, watched, event):
        view = getattr(self, "task_tree", None)
        if event.type() != QEvent.ShortcutOverride or view is None or watched not in (view, view.viewport()):
            return False
        modifiers = event.modifiers() & ~Qt.KeypadModifier
        if ((event.key() in (Qt.Key_Z, Qt.Key_Y) and modifiers in (Qt.ControlModifier, Qt.MetaModifier))
                or (event.key() == Qt.Key_Z and modifiers in (
                    Qt.ControlModifier | Qt.ShiftModifier, Qt.MetaModifier | Qt.ShiftModifier))):
            event.accept()
            return True
        return False

    def _task_edit_history(self):
        scope = (str(self.vault_root or config.get_active_vault() or ""),
                 str(config.get_active_vault() or ""))
        if getattr(self, "_task_history_scope", None) != scope:
            if hasattr(self, "_task_history_scope"):
                self._last_undo_id = self._last_undo_receipt = None
            self._task_history_scope = scope
            self._task_history = TaskEditHistory()
        return self._task_history

    def _sync_task_undo_fields(self):
        entry = self._task_edit_history().pending()
        self._last_undo_id = entry.undo_id if entry else None
        self._last_undo_receipt = entry.receipt if entry else None
        dialog = getattr(self, "_task_history_dialog", None)
        if dialog is not None:
            dialog.update_history(self._task_edit_history())

    def _record_task_edit(self, tasks, changes, *, paths=None, description=None):
        if not self._last_undo_id and not self._last_undo_receipt:
            self._sync_task_undo_fields()
            return
        if description is None:
            if changes.get("delete"):
                action = "Delete task"
            elif changes.get("remove_indicators"):
                action = "Remove task indicators"
            elif changes.get("status") and any(task.get("status") != changes["status"] for task in tasks):
                action = "Complete" if changes["status"] == "done" else "Reopen"
            else:
                fields = [name for key, name in (("text", "task"), ("notes", "notes"), ("priority", "priority"),
                          ("tags", "tags"), ("start", "start date"), ("due", "due date"),
                          ("destination", "destination")) if key in changes]
                action = "Edit " + ", ".join(fields) if fields else "Task change"
            title = str(changes.get("text") or (tasks[0] if tasks else {}).get("text") or "Task")
            description = action + " · " + title + (f" (+{len(tasks)-1} more)" if len(tasks) > 1 else "")
        receipt = self._last_undo_receipt
        entry = TaskEdit(description, list(paths or (receipt or {}).get("after") or
                                          dict.fromkeys(task.get("path", "") for task in tasks)),
                         undo_id=self._last_undo_id, receipt=receipt)
        self._task_edit_history().record(entry)
        self._sync_task_undo_fields()

    def _navigate_task_history(self, redo=False):
        history = self._task_edit_history()
        if not history.entries and (self._last_undo_id or self._last_undo_receipt):
            self._record_task_edit([], {}, description="Task change")
        entry = history.pending(redo)
        if entry is None:
            return
        try:
            self.taskDatesWillApply.emit(entry.paths)
            if hasattr(self, "_prepare_list_focus_restore"):
                self._prepare_list_focus_restore()
            else:
                self._pending_task_position = self._capture_task_position()
            if entry.undo_id and self._http_client:
                action = "redo" if redo else "undo"
                response = self._http_client.post(f"/api/tasks/{action}/{entry.undo_id}")
                response.raise_for_status()
                result = response.json()
            else:
                vault = self.vault_root or config.get_active_vault()
                if not vault or entry.receipt is None:
                    return
                receipt = reverse_file_mutation(entry.receipt) if redo else entry.receipt
                result = undo_file_mutation(Path(vault), receipt)
                from sp.app.capture_triage import invalidate_triage_cache
                invalidate_triage_cache(Path(vault))
            history.moved(redo)
            self._sync_task_undo_fields()
            self._mutation_refresh_timer.stop()
            self._mutation_grace_active = False
            self.taskDatesApplied.emit(list(result.get("paths") or entry.paths))
            if hasattr(self, "_invalidate_api_task_requests"):
                self._invalidate_api_task_requests()
                self._last_refresh_signature = None
                self._refresh_tasks()
            else:
                self.refresh_tasks()
                self.tasksUpdated.emit()
            if hasattr(self, "statusRequested"):
                self.statusRequested.emit("Task change redone." if redo else "Task change undone.", 4000)
        except Exception as exc:
            if hasattr(self, "_restore_list_focus_after_mutation"):
                self._restore_list_focus_after_mutation = False
                self._mutation_focus_task_id = None
            self._show_mutation_error(exc)

    def _undo_last_mutation(self):
        self._navigate_task_history()

    def _redo_last_mutation(self):
        self._navigate_task_history(redo=True)

    def _show_task_history(self, *, parent=None):
        show_task_history(self, self._task_edit_history(), parent=parent)

    def _handle_task_command_key(self, event) -> bool:
        key = event.key()
        mods = event.modifiers() & ~Qt.KeypadModifier
        if key == Qt.Key_Z and mods in (Qt.ControlModifier, Qt.MetaModifier):
            self._undo_last_mutation()
        elif ((key == Qt.Key_Y and mods in (Qt.ControlModifier, Qt.MetaModifier)) or
              (key == Qt.Key_Z and mods in (Qt.ControlModifier | Qt.ShiftModifier, Qt.MetaModifier | Qt.ShiftModifier))):
            self._redo_last_mutation()
        elif not mods and key in (Qt.Key_U, Qt.Key_Y) and self._is_vi_mode():
            self._undo_last_mutation() if key == Qt.Key_U else self._redo_last_mutation()
        elif not mods and key == Qt.Key_H and not self._triage_mode:
            self._show_task_history()
        elif key == Qt.Key_G and mods == Qt.NoModifier and self._is_vi_mode() and not self._triage_mode:
            current = self._current_row_data()
            if current and current.get("path") and not event.isAutoRepeat():
                self._open_task_source_page(current)
        elif mods in (Qt.NoModifier, Qt.ShiftModifier):
            if key == Qt.Key_Space:
                current = self._current_row_data()
                if current:
                    self._apply_task_mutation(self._selected_task_data(),
                                              status="todo" if current.get("status") == "done" else "done")
            elif key in (Qt.Key_E, Qt.Key_F2):
                self._open_task_editor()
            elif key in (Qt.Key_D, Qt.Key_S):
                targets = self._collect_task_targets()
                if targets:
                    self._open_task_date_quick_menu("due" if key == Qt.Key_D else "start",
                                                   targets, self._task_date_anchor())
            elif key == Qt.Key_P:
                self._cycle_selected_priority()
            elif key == Qt.Key_T:
                self._edit_selected_tags()
            elif key == Qt.Key_R:
                self._remove_selected_task_indicators()
            elif event.text() in ("[", "]", "{", "}"):
                self._shift_selected_due((-1 if event.text() in ("[", "{") else 1)
                                         * (7 if mods & Qt.ShiftModifier else 1))
            elif key == Qt.Key_Delete:
                self._delete_selected_tasks()
            else:
                return False
        else:
            return False
        event.accept()
        return True

    def _current_row_data(self) -> Optional[dict]:
        item = self.task_tree.currentItem()
        if not item:
            return None
        value = item.data(0, Qt.UserRole)
        return dict(value) if isinstance(value, dict) else None

    @staticmethod
    def _mutation_target_payload(task: dict) -> dict:
        return {
            "path": str(task.get("path") or ""),
            "line": int(task.get("line") or 1),
            "expected_text": str(task.get("text") or ""),
            "expected_status": str(task.get("status") or "todo"),
        }

    def _open_task_editor(self, *, focus_field: Optional[str] = None) -> None:
        task = self._current_row_data()
        if not task:
            return
        if self._triage_mode:
            self._open_triage_editor()
            return
        self.edit_task(task, focus_field=focus_field)

    def edit_task(
        self,
        task: dict,
        *,
        focus_field: Optional[str] = None,
        parent=None,
        anchor_pos: Optional[QPoint] = None,
    ) -> bool:
        """Open the shared task editor for an explicit task record."""
        try:
            self.taskDatesWillApply.emit([str(task.get("path") or "")])
            if self._http_client:
                response = self._http_client.get("/api/file/raw", params={"path": task["path"]})
                response.raise_for_status()
                content = response.content.decode("utf-8")
            else:
                from sp.server.adapters import files
                content = files.read_file(Path(self.vault_root or config.get_active_vault()), task["path"], create_missing=False)
            notes = task_editor_notes(content, TaskMutationTarget(**self._mutation_target_payload(task)))
        except Exception as exc:
            self._show_mutation_error(exc)
            return False
        dialog = TaskQuickEditor(
            dict(task, notes=notes, ancestors=task_ancestors_from_content(content, task)),
            parent or self,
            focus_field=focus_field,
            known_tags=self._known_tags_for_editor(),
            anchor_pos=anchor_pos or self._task_date_anchor(),
            anchor_rect=self._task_editor_anchor_rect() if parent is None and anchor_pos is None else None,
            vi_mode=self._is_vi_mode(),
            vault_accent_color=self._vault_accent_color,
            open_page=self._open_task_source_page,
        )
        if dialog.exec() != QDialog.Accepted:
            return False
        try:
            values = dialog.values()
        except ValueError as exc:
            self._show_mutation_error(exc)
            return False
        self._advance_after_refresh = dialog.save_and_next
        return self._apply_task_mutation(
            [task],
            restore_list_focus=parent is None,
            text=values["text"],
            status=values["status"],
            priority=values["priority"],
            tags=values["tags"],
            start=values["start"],
            due=values["due"],
            notes=values["notes"],
            expected_notes=values["expected_notes"],
        )

    def _open_task_source_page(self, task: dict) -> None:
        self._mark_activation_source("keyboard")
        self.taskActivated.emit(str(task["path"]), int(task.get("line") or 1))

    def create_task(self, task=None, *, parent=None):
        client = self._http_client
        result = open_new_task_dialog(parent or self, root=self.vault_root or config.get_active_vault(),
            tags=(task or {}).get("tags") or [], known_tags=self._known_tags_for_editor(),
            vi_mode=self._is_vi_mode(), vault_accent_color=self._vault_accent_color,
            prepare=lambda path: self.taskDatesWillApply.emit([path]),
            api_get=client.get if client else None,
            api_post=(lambda path, payload: client.post(path, json=payload)) if client else None)
        if result is None:
            return False
        self._last_undo_id = result.get("undo_id")
        self._last_undo_receipt = None if client else result
        self._record_task_edit([result["task"]], {}, paths=result["paths"],
                               description="New task · " + result["task"]["text"])
        self.taskDatesApplied.emit(result["paths"])
        if hasattr(self, "_invalidate_api_task_requests"):
            self._invalidate_api_task_requests(preserve_cached=True)
            self._last_refresh_signature = None
            self._refresh_tasks()
        else:
            self.refresh_tasks()
            self.tasksUpdated.emit()
        if hasattr(self, "statusRequested"):
            self.statusRequested.emit(f"Task created in {path_to_colon(result['task']['path'])}", 5000)
        return True

    def _known_tags_for_editor(self) -> list[str]:
        """Return vault-wide known tags rather than only tags visible in the Tasks filter."""
        tags = {str(tag).lstrip("@").strip() for tag in self._available_tags if str(tag).strip()}
        try:
            if self._http_client:
                response = self._http_client.get("/tags")
                response.raise_for_status()
                entries = response.json().get("tags", [])
                for entry in entries:
                    value = entry.get("tag") if isinstance(entry, dict) else entry
                    if str(value or "").strip():
                        tags.add(str(value).lstrip("@").strip())
            else:
                for source in (config.fetch_task_tags(), config.fetch_tag_summary()):
                    for value, _count in source:
                        if str(value or "").strip():
                            tags.add(str(value).lstrip("@").strip())
        except Exception as exc:
            if log_enabled("tasks_calendar"):
                print(f"[TASKS] Known-tag lookup failed: {exc}")
        return sorted(tags, key=str.casefold)

    def _selected_task_data(self) -> list[dict]:
        result: list[dict] = []
        for item in self.task_tree.selectedItems():
            value = item.data(0, Qt.UserRole)
            if isinstance(value, dict):
                result.append(dict(value))
        current = self._current_row_data()
        if not result and current:
            result.append(current)
        return result

    def _cycle_selected_priority(self) -> None:
        tasks = self._selected_task_data()
        if not tasks or self._triage_mode:
            return
        current = self._current_row_data() or tasks[0]
        priority = (int(current.get("priority") or 0) + 1) % 4
        self._apply_task_mutation(tasks, priority=priority)

    def _delete_selected_tasks(self) -> None:
        tasks = self._selected_task_data()
        if not tasks or self._triage_mode:
            return
        count = len(tasks)
        answer = QMessageBox.question(
            self,
            "Delete task?" if count == 1 else f"Delete {count} tasks?",
            "Delete the selected task?" if count == 1 else f"Delete {count} selected tasks?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self._apply_task_mutation(tasks, delete=True)

    def _remove_selected_task_indicators(self) -> None:
        """Turn selected tasks into plain dash items and remove task metadata."""
        tasks = self._selected_task_data()
        if not tasks or self._triage_mode:
            return
        removed_ids = {str(task.get("id") or "") for task in tasks}
        ordered = self._visible_items()
        current = self.task_tree.currentItem()
        next_task: dict = {}
        if current in ordered:
            current_index = ordered.index(current)
            candidates = ordered[current_index + 1 :] + list(reversed(ordered[:current_index]))
            for candidate in candidates:
                task = candidate.data(0, Qt.UserRole) or {}
                if str(task.get("id") or "") not in removed_ids:
                    next_task = dict(task)
                    break
        self._focus_after_removed_task = next_task
        if not self._apply_task_mutation(tasks, remove_indicators=True):
            self._focus_after_removed_task = None

    def _edit_selected_tags(self) -> None:
        tasks = self._selected_task_data()
        if not tasks or self._triage_mode:
            return
        if len(tasks) == 1:
            self._open_task_editor(focus_field="tags")
            return
        current_tags = " ".join(
            "@" + str(tag).lstrip("@") for tag in tasks[0].get("tags") or []
        )
        value, accepted = QInputDialog.getText(
            self,
            f"Edit tags for {len(tasks)} tasks",
            "Tags:",
            text=current_tags,
        )
        if not accepted:
            return
        tags = [part.lstrip("@") for part in re.split(r"[\s,]+", value) if part]
        self._apply_task_mutation(tasks, tags=tags)

    def _shift_selected_due(self, days: int) -> None:
        tasks = self._selected_task_data()
        if not tasks or self._triage_mode:
            return
        for task in tasks:
            raw = str(task.get("due") or "")
            try:
                base = date.fromisoformat(raw) if raw else date.today()
            except ValueError:
                base = date.today()
            self._apply_task_mutation([task], due=(base + timedelta(days=days)).isoformat())

    def _show_task_shortcuts(self) -> None:
        if self._triage_mode:
            groups = {
                "Process captures": [
                    ("E / F2", "Edit capture"),
                    ("A", "Make task"),
                    ("F", "File as note"),
                    ("N", "Keep as note"),
                    ("Delete", "Delete capture"),
                ],
                "Navigate and undo": [
                    ("Ctrl+Enter", "Process and advance"),
                    ("Ctrl+Z", "Undo last change"),
                    ("Esc", "Return to Tasks"),
                ],
            }
        else:
            groups = {
                "Edit tasks": [
                    ("Space", "Complete or reopen"),
                    ("E / F2", "Edit task"),
                    ("P", "Cycle priority"),
                    ("T", "Edit tags"),
                    ("R", "Remove task indicators"),
                    ("Delete", "Delete after confirmation"),
                    ("Ctrl+Z / u in vi mode", "Undo task edits (up to 10)"),
                    ("Ctrl+Y / Ctrl+Shift+Z / y in vi mode", "Redo task edits"),
                    ("h", "View task edit history (read only)"),
                ],
                "Schedule tasks": [
                    ("D / S", "Edit due date / start date"),
                    ("[ / ]", "Move due date back / forward one day"),
                    ("Shift+[ / ]", "Move due date back / forward one week"),
                ],
                "Navigate the list": [
                    *([
                        ("Enter from search", "Apply search and focus first matching task"),
                        ("@", "Start a tag search"),
                        ("Esc", "Clear filters and focus the first task"),
                    ] if hasattr(self, "search") else []),
                    ("Enter", "Open source and focus editor"),
                    ("g (vi mode)", "Go to the task's source page and line"),
                    ("Shift+Enter", "Open source and keep list focus"),
                    ("/", "Focus task search" if hasattr(self, "search") else "Filter calendar task tags"),
                    ("?", "Show this reference"),
                ],
            }
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("Tasks keyboard shortcuts")
        box.setTextFormat(Qt.RichText)
        box.setText("".join(
            _shortcut_table_html(title, rows, show_context=index == 0)
            for index, (title, rows) in enumerate(groups.items())
        ))
        box.setStandardButtons(QMessageBox.Ok)
        box.exec()

    def _handle_task_nav_key(self, event) -> bool:
        """Handle up/down navigation (including vi j/k) within the task list."""
        key = event.key()
        if key == Qt.Key_J and not self._is_vi_mode():
            return False
        if key in (Qt.Key_J, Qt.Key_Down):
            self._cycle_task_selection(1)
            event.accept()
            return True
        if key == Qt.Key_K and not self._is_vi_mode():
            return False
        if key in (Qt.Key_K, Qt.Key_Up):
            self._cycle_task_selection(-1)
            event.accept()
            return True
        return False

    def _cycle_task_selection(self, direction: int) -> None:
        """Move selection up/down with wrap-around in the task list."""
        items = self._visible_items()
        if not items:
            return
        current_item = self.task_tree.currentItem()
        if current_item not in items:
            target_index = 0 if direction > 0 else len(items) - 1
        else:
            current_index = items.index(current_item)
            target_index = (current_index + direction) % len(items)
        target_item = items[target_index]
        if target_item:
            self.task_tree.setCurrentItem(target_item)
            self.task_tree.scrollToItem(target_item)
            self.task_tree.setFocus(Qt.OtherFocusReason)

    def _task_editor_anchor_rect(self) -> QRect:
        viewport = self.task_tree.viewport()
        rect = viewport.rect()
        items = self.task_tree.selectedItems()
        if items:
            row = self.task_tree.visualItemRect(items[0]).intersected(rect)
            if not row.isEmpty():
                rect = row
        return QRect(viewport.mapToGlobal(rect.topLeft()), rect.size())

    def _build_task_context_menu(self, targets: list[dict], *, dispatch=None, source_task=None) -> QMenu:
        """Build shared task actions; editor callers dispatch against their source line."""
        from .task_context_menu import build_task_context_menu

        seed = source_task if source_task is not None else (targets[0].get("task") or {}) if targets else None
        callbacks = {
            "new": lambda: self.create_task(seed),
            "complete": lambda: self._set_tasks_completed(targets, True),
            "reopen": lambda: self._set_tasks_completed(targets, False),
            "edit": self._open_task_editor,
            "due": lambda: self._open_task_date_quick_menu("due", targets, self._task_date_anchor()),
            "start": lambda: self._open_task_date_quick_menu("start", targets, self._task_date_anchor()),
            "tags": self._edit_selected_tags,
            "remove_indicators": self._remove_selected_task_indicators,
            "delete": self._delete_selected_tasks,
            "undo": self._undo_last_mutation,
            "redo": self._redo_last_mutation,
            "history": self._show_task_history,
        }
        history = self._task_edit_history()
        return build_task_context_menu(
            self, targets, dispatch if dispatch is not None else lambda command: callbacks[command](),
            undo_available=bool(self._last_undo_id or self._last_undo_receipt), theme_anchor=self.task_tree,
            redo_available=history.pending(redo=True) is not None, history_available=True,
        )
