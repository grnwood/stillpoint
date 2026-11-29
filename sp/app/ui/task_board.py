"""Independent, vault-backed Kanban view of Markdown tasks."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QDrag, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea, QStyledItemDelegate,
    QStyle, QVBoxLayout, QWidget,
)

from sp.app import config, indexer
from sp.app.task_mutations import TAG_RE, TaskConflictError, TaskMutationTarget, mutate_task, undo_file_mutation
from sp.server.adapters import files
from .task_quick_editor import TaskQuickEditor
from .path_utils import path_to_colon
from .task_board_navigation import launch_stillpoint_page, request_open_page
from .theme import apply_qt_palette

MIME = "application/x-stillpoint-board-task"
FILTER_TAG_RE = re.compile(r"(?<![\w.+-])@([A-Za-z0-9_]+)")


def parse_filter(value: str) -> tuple[str, list[str]]:
    tags = list(dict.fromkeys(match.casefold() for match in FILTER_TAG_RE.findall(value)))
    query = " ".join(FILTER_TAG_RE.sub(" ", value).split()).casefold()
    return query, tags


def own_tags(line: str) -> list[str]:
    return list(dict.fromkeys(match.group().lstrip("@") for match in TAG_RE.finditer(line)))


def stage_for_task(task: dict, line: str, stages: list[str]) -> int:
    if task["status"] == "done":
        return len(stages) + 1
    own = {tag.casefold() for tag in own_tags(line)}
    for index, stage in enumerate(stages, 1):
        if stage.lstrip("@").casefold() in own:
            return index
    return 0


def moved_tags(line: str, stages: list[str], destination: int) -> list[str]:
    stage_names = {tag.lstrip("@").casefold() for tag in stages}
    result = [tag for tag in own_tags(line) if tag.casefold() not in stage_names]
    if 1 <= destination <= len(stages):
        result.append(stages[destination - 1].lstrip("@"))
    return result


def place_task(order: list[str], task_id: str, target_ids: list[str], index: int) -> list[str]:
    """Place a card relative to visible neighbors, retaining hidden cards' order."""
    result = [item for item in order if item != task_id]
    neighbors = [item for item in target_ids if item != task_id]
    index = max(0, min(index, len(neighbors)))
    if index < len(neighbors) and neighbors[index] in result:
        result.insert(result.index(neighbors[index]), task_id)
    elif neighbors and neighbors[-1] in result:
        result.insert(result.index(neighbors[-1]) + 1, task_id)
    else:
        result.append(task_id)
    return result


def order_key(path: str, text: str, occurrence: int) -> str:
    """Identify a task for ordering without depending on its Markdown line."""
    return json.dumps([path, text, occurrence], ensure_ascii=False, separators=(",", ":"))


class BoardCardDelegate(QStyledItemDelegate):
    """Paint raised cards and a card-sized insertion target."""

    def paint(self, painter: QPainter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        outer = option.rect.adjusted(5, 4, -5, -5)
        card = outer.adjusted(3, 1, -3, -5)
        path = QPainterPath()
        path.addRoundedRect(card, 9, 9)
        placeholder = bool(index.data(Qt.UserRole + 1))
        accent = option.palette.color(QPalette.Highlight)
        if placeholder:
            tint = QColor(accent)
            tint.setAlpha(24)
            painter.fillPath(path, tint)
            outline = QColor(accent)
            outline.setAlpha(190)
            painter.setPen(QPen(outline, 2, Qt.DashLine))
            painter.drawPath(path)
            painter.setPen(outline)
            painter.drawText(card, Qt.AlignCenter, "Drop card here")
            painter.restore()
            return

        # Several soft, offset shapes give depth without requiring a native
        # graphics effect on every task item or changing the drag surface.
        for offset, alpha in ((5, 13), (3, 20), (1, 24)):
            shadow = QPainterPath()
            shadow.addRoundedRect(card.translated(0, offset), 9, 9)
            painter.fillPath(shadow, QColor(0, 0, 0, alpha))
        background = option.palette.color(QPalette.Base)
        if option.state & QStyle.State_Selected:
            background = QColor(
                round(background.red() * 0.88 + accent.red() * 0.12),
                round(background.green() * 0.88 + accent.green() * 0.12),
                round(background.blue() * 0.88 + accent.blue() * 0.12),
            )
        elif option.state & QStyle.State_MouseOver:
            background = background.lighter(106)
        dark = background.lightness() < 128
        fill = QLinearGradient(card.topLeft(), card.bottomLeft())
        fill.setColorAt(0, background.lighter(116 if dark else 102))
        fill.setColorAt(1, background.lighter(104) if dark else background.darker(106))
        painter.fillPath(path, fill)
        border = QColor(accent if option.state & QStyle.State_Selected else option.palette.color(QPalette.Mid))
        border.setAlpha(225 if option.state & QStyle.State_Selected else 195)
        painter.setPen(QPen(border, 1.25))
        painter.drawPath(path)
        top_edge = QColor(255, 255, 255, 85 if dark else 205)
        bottom_edge = QColor(0, 0, 0, 70 if dark else 46)
        painter.setPen(QPen(top_edge, 1))
        painter.drawLine(card.left() + 12, card.top() + 2, card.right() - 12, card.top() + 2)
        painter.setPen(QPen(bottom_edge, 1))
        painter.drawLine(card.left() + 12, card.bottom() - 2, card.right() - 12, card.bottom() - 2)

        lines = str(index.data(Qt.DisplayRole) or "").split("\n")
        title = lines[0] if lines else ""
        detail = lines[1] if len(lines) > 1 else ""
        text_rect = card.adjusted(13, 10, -13, -8)
        width = text_rect.width()
        painter.setPen(option.palette.color(QPalette.Text))
        title_font = option.font
        title_font.setBold(True)
        painter.setFont(title_font)
        title_metrics = painter.fontMetrics()
        painter.drawText(text_rect.left(), text_rect.top() + title_metrics.ascent(),
                         title_metrics.elidedText(title, Qt.ElideRight, width))
        painter.setFont(option.font)
        muted = option.palette.color(QPalette.PlaceholderText)
        painter.setPen(muted)
        metrics = painter.fontMetrics()
        second_y = text_rect.top() + title_metrics.height() + 10 + metrics.ascent()
        if detail:
            painter.drawText(text_rect.left(), second_y,
                             metrics.elidedText(detail, Qt.ElideRight, width))
        painter.restore()


class BoardList(QListWidget):
    def __init__(self, board: "TaskBoardWindow", lane: int):
        super().__init__()
        self.board = board
        self.lane = lane
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setSelectionMode(QListWidget.SingleSelection)
        self.setMouseTracking(True)
        self.setItemDelegate(BoardCardDelegate(self))
        self._placeholder: QListWidgetItem | None = None
        self._drop_index: int | None = None
        self._drag_y: int | None = None
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(55)
        self._scroll_timer.timeout.connect(self._autoscroll)
        self.itemDoubleClicked.connect(lambda item: board.edit_task(item.data(Qt.UserRole)))
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_menu)

    def _show_menu(self, position):
        item = self.itemAt(position)
        if item is None:
            return
        menu = self._card_menu(item.data(Qt.UserRole))
        menu.exec(self.mapToGlobal(position))

    def _card_menu(self, task: dict) -> QMenu:
        menu = QMenu(self)
        menu.addAction("Go to page", lambda _checked=False: self.board.go_to_page(task))
        menu.addAction("Edit task", lambda _checked=False: self.board.edit_task(task))
        move_menu = menu.addMenu("Move to")
        labels = ["Unsorted"] + [tag.lstrip("@").replace("stage_", "").replace("_", " ").title()
                                 for tag in self.board.stages] + ["Done"]
        for lane, label in enumerate(labels):
            if lane != self.lane:
                move_menu.addAction(
                    label, lambda _checked=False, lane=lane: self.board.move_task(task["id"], lane)
                )
        return menu

    def startDrag(self, _actions):
        item = self.currentItem()
        if item is None or item.data(Qt.UserRole) is None:
            return
        task = item.data(Qt.UserRole)
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(MIME, json.dumps({"id": task["id"], "lane": self.lane}).encode())
        drag.setMimeData(mime)
        rect = self.visualItemRect(item)
        rendered = self.viewport().grab(rect)
        pixmap = QPixmap(rendered.width() + 20, rendered.height() + 20)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        for offset, alpha in ((10, 15), (7, 22), (4, 28)):
            painter.setBrush(QColor(0, 0, 0, alpha))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(QRect(12, 8 + offset, rendered.width() - 4,
                                          rendered.height() - 9), 10, 10)
        painter.drawPixmap(10, 6, rendered)
        painter.end()
        drag.setPixmap(pixmap)
        pointer = self.viewport().mapFromGlobal(QCursor.pos()) - rect.topLeft()
        drag.setHotSpot(pointer + QPoint(10, 6))
        drag.exec(Qt.MoveAction)
        for task_list in self.board.lists:
            task_list._clear_placeholder()

    def _clear_placeholder(self):
        self._scroll_timer.stop()
        self._drag_y = None
        self._drop_index = None
        if self._placeholder is not None:
            row = self.row(self._placeholder)
            if row >= 0:
                self.takeItem(row)
            self._placeholder = None

    def _insertion_index(self, position: QPoint) -> int:
        index = 0
        for row in range(self.count()):
            item = self.item(row)
            if item is self._placeholder:
                continue
            if position.y() < self.visualItemRect(item).center().y():
                return index
            index += 1
        return index

    def _show_placeholder(self, position: QPoint):
        if self._placeholder is not None:
            row = self.row(self._placeholder)
            if row >= 0:
                self.takeItem(row)
            self._placeholder = None
        index = self._insertion_index(position)
        placeholder = QListWidgetItem("Drop card here")
        placeholder.setData(Qt.UserRole + 1, True)
        placeholder.setFlags(Qt.ItemIsEnabled)
        placeholder.setSizeHint(QSize(200, self.fontMetrics().lineSpacing() * 2 + 38))
        self.insertItem(index, placeholder)
        self._placeholder = placeholder
        self._drop_index = index

    def _autoscroll(self):
        if self._drag_y is None:
            return
        bar = self.verticalScrollBar()
        before = bar.value()
        if self._drag_y < 28:
            bar.setValue(before - 18)
        elif self._drag_y > self.viewport().height() - 28:
            bar.setValue(before + 18)
        if bar.value() != before:
            self._show_placeholder(self.viewport().mapFromGlobal(QCursor.pos()))

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(MIME):
            event.acceptProposedAction()
            self._drag_y = event.position().toPoint().y()
            self._show_placeholder(event.position().toPoint())

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(MIME):
            event.acceptProposedAction()
            position = event.position().toPoint()
            self._drag_y = position.y()
            self._show_placeholder(position)
            if position.y() < 28 or position.y() > self.viewport().height() - 28:
                self._scroll_timer.start()
            else:
                self._scroll_timer.stop()

    def dragLeaveEvent(self, event):
        self._clear_placeholder()
        event.accept()

    def dropEvent(self, event):
        if not event.mimeData().hasFormat(MIME):
            return
        try:
            payload = json.loads(bytes(event.mimeData().data(MIME)))
            index = self._drop_index
            if index is None:
                index = self._insertion_index(event.position().toPoint())
            self._clear_placeholder()
            self.board.move_task(payload["id"], self.lane, index)
            event.acceptProposedAction()
        except (ValueError, KeyError, TypeError):
            self._clear_placeholder()
            event.ignore()


class TaskBoardWindow(QMainWindow):
    def __init__(self, vault_root: Path):
        super().__init__()
        self.vault_root = vault_root
        self.stages = config.load_task_board_stages()
        self.tasks: dict[str, dict] = {}
        self._task_lanes: dict[str, int] = {}
        self._order_keys = config.load_task_board_order()
        self._last_revision = -1
        self._undo_receipt = None
        self._undo_order: list[str] | None = None
        self.setWindowTitle(f"Task Board — {vault_root.name}")
        self.resize(1250, 720)
        content = QWidget()
        self.setCentralWidget(content)
        layout = QVBoxLayout(content)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("Filter"))
        self.filter_edit = QLineEdit(config.load_task_board_filter())
        self.filter_edit.setPlaceholderText("@projectx @phase1 — both tags required; add words to search")
        self.filter_edit.setClearButtonEnabled(True)
        toolbar.addWidget(self.filter_edit, 1)
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumWidth(150)
        self.preset_combo.setToolTip("Apply a saved task filter")
        toolbar.addWidget(self.preset_combo)
        self.save_filter_button = QPushButton("Save filter")
        self.save_filter_button.clicked.connect(self.save_filter_preset)
        toolbar.addWidget(self.save_filter_button)
        self.delete_filter_button = QPushButton("Delete preset")
        self.delete_filter_button.clicked.connect(self.delete_filter_preset)
        toolbar.addWidget(self.delete_filter_button)
        self._reload_filter_presets()
        self.preset_combo.currentIndexChanged.connect(self._preset_selected)
        refresh_button = QPushButton("Refresh")
        refresh_button.clicked.connect(self.refresh)
        toolbar.addWidget(refresh_button)
        self.undo_button = QPushButton("Undo move")
        self.undo_button.setEnabled(False)
        self.undo_button.clicked.connect(self.undo_move)
        toolbar.addWidget(self.undo_button)
        layout.addLayout(toolbar)
        self.hint = QLabel("Drag cards to place them within or between columns. Double-click to edit a task.")
        layout.addWidget(self.hint)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        layout.addWidget(self.scroll, 1)
        self.columns = QWidget()
        self.column_layout = QHBoxLayout(self.columns)
        self.column_layout.setAlignment(Qt.AlignTop)
        self.scroll.setWidget(self.columns)
        self.lists: list[BoardList] = []
        self._build_columns()
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(300)
        self._filter_timer.timeout.connect(self._filter_changed)
        self.filter_edit.textChanged.connect(self._filter_text_changed)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(2500)
        self._refresh_timer.timeout.connect(self._poll)
        self._refresh_timer.start()
        self.refresh()

    def _build_columns(self):
        while self.column_layout.count():
            item = self.column_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.lists.clear()
        labels = ["Unsorted"] + [tag.lstrip("@").replace("stage_", "").replace("_", " ").title() for tag in self.stages] + ["Done"]
        self.headers = []
        for index, label in enumerate(labels):
            column = QWidget()
            column.setMinimumWidth(230)
            column_layout = QVBoxLayout(column)
            heading = QLabel(label)
            heading.setStyleSheet("font-weight: bold; font-size: 15px;")
            column_layout.addWidget(heading)
            task_list = BoardList(self, index)
            task_list.setWordWrap(True)
            column_layout.addWidget(task_list, 1)
            self.column_layout.addWidget(column, 1)
            self.headers.append(heading)
            self.lists.append(task_list)

    def _filter_changed(self):
        config.save_task_board_filter(self.filter_edit.text())
        self.refresh()

    def closeEvent(self, event):
        self._filter_timer.stop()
        config.save_task_board_filter(self.filter_edit.text())
        super().closeEvent(event)

    def _reload_filter_presets(self, selected_name: str | None = None):
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItem("Saved filters", None)
        for name in config.load_task_board_filter_presets():
            self.preset_combo.addItem(name, name)
        if selected_name is not None:
            index = self.preset_combo.findData(selected_name)
            self.preset_combo.setCurrentIndex(max(index, 0))
        self.preset_combo.blockSignals(False)
        self.delete_filter_button.setEnabled(self.preset_combo.currentData() is not None)

    def _filter_text_changed(self, value: str):
        name = self.preset_combo.currentData()
        if name and config.load_task_board_filter_presets().get(name) != value.strip():
            self.preset_combo.blockSignals(True)
            self.preset_combo.setCurrentIndex(0)
            self.preset_combo.blockSignals(False)
            self.delete_filter_button.setEnabled(False)
        self._filter_timer.start()

    def _preset_selected(self, _index: int):
        name = self.preset_combo.currentData()
        self.delete_filter_button.setEnabled(name is not None)
        if name is None:
            return
        expression = config.load_task_board_filter_presets().get(name)
        if expression is not None:
            self.filter_edit.setText(expression)
            self._filter_timer.stop()
            self._filter_changed()

    def save_filter_preset(self):
        expression = self.filter_edit.text().strip()
        if not expression:
            QMessageBox.information(self, "Save filter", "Enter a filter before saving it.")
            return
        name, accepted = QInputDialog.getText(
            self, "Save filter", "Preset name:", text=self.preset_combo.currentData() or ""
        )
        name = name.strip()
        if not accepted or not name:
            return
        presets = config.load_task_board_filter_presets()
        existing = next((key for key in presets if key.casefold() == name.casefold()), None)
        if existing is not None and existing != self.preset_combo.currentData():
            if QMessageBox.question(self, "Replace preset", f"Replace saved filter ‘{existing}’?") != QMessageBox.Yes:
                return
            del presets[existing]
        presets[name] = expression
        config.save_task_board_filter_presets(presets)
        config.save_task_board_filter(expression)
        self._reload_filter_presets(name)

    def delete_filter_preset(self):
        name = self.preset_combo.currentData()
        if name is None:
            return
        presets = config.load_task_board_filter_presets()
        presets.pop(name, None)
        config.save_task_board_filter_presets(presets)
        self._reload_filter_presets()

    def _poll(self):
        stages = config.load_task_board_stages()
        if stages != self.stages:
            self.stages = stages
            self._build_columns()
            self.refresh()
        elif config.get_task_index_version() != self._last_revision:
            self.refresh()

    def _source_line(self, task: dict) -> str:
        content = files.read_file(self.vault_root, task["path"], create_missing=False)
        lines = content.splitlines(keepends=True)
        line_number = int(task["line"])
        if not 1 <= line_number <= len(lines):
            raise TaskConflictError("The task moved in its source page. Refresh the board.")
        line = lines[line_number - 1]
        parsed = indexer.extract_tasks(task["path"], line)
        if not parsed or parsed[0]["text"] != task["text"] or parsed[0]["status"] != task["status"]:
            raise TaskConflictError("The task changed in its source page. Refresh the board.")
        return line

    def refresh(self):
        query, tags = parse_filter(self.filter_edit.text())
        # The index preserves tag spelling; compare case-insensitively so a
        # filter behaves the same way as the Tasks search box.
        rows = config.fetch_tasks(include_done=True)
        occurrences: dict[tuple[str, str], int] = {}
        keys_by_id: dict[str, str] = {}
        for task in rows:
            identity = (task["path"], task["text"])
            ordinal = occurrences.get(identity, 0)
            occurrences[identity] = ordinal + 1
            task["board_key"] = order_key(*identity, ordinal)
            keys_by_id[task["id"]] = task["board_key"]
        all_keys = set(keys_by_id.values())
        # A board saved by the first v1 build used path:line task IDs. Read it
        # once and migrate matching cards to line-independent keys.
        migrated = [keys_by_id.get(key, key) for key in self._order_keys]
        current_order = list(dict.fromkeys(key for key in migrated if key in all_keys))
        seen = set(current_order)
        for task in rows:
            if task["board_key"] not in seen:
                current_order.append(task["board_key"])
                seen.add(task["board_key"])
        if current_order != self._order_keys:
            self._order_keys = current_order
            config.save_task_board_order(current_order)
        positions = {key: index for index, key in enumerate(self._order_keys)}
        rows.sort(key=lambda task: positions[task["board_key"]])
        self.tasks = {}
        self._task_lanes = {}
        for task_list in self.lists:
            task_list._clear_placeholder()
            task_list.clear()
        counts = [0] * len(self.lists)
        required_tags = set(tags)
        for task in rows:
            if not required_tags.issubset({str(tag).casefold() for tag in task.get("tags", [])}):
                continue
            if query and query not in str(task["text"]).casefold():
                continue
            try:
                line = self._source_line(task)
            except (OSError, ValueError, files.FileAccessError):
                continue
            lane = stage_for_task(task, line, self.stages)
            self.tasks[task["id"]] = task
            self._task_lanes[task["id"]] = lane
            counts[lane] += 1
            details = "  ·  ".join(value for value in (
                "!" * int(task.get("priority") or 0), task.get("due") or "",
            ) if value)
            page_name = path_to_colon(task["path"])
            item = QListWidgetItem(f"{task['text']}\n{details}")
            item.setData(Qt.UserRole, task)
            item.setToolTip(f"{page_name} · line {task['line']}")
            item.setSizeHint(QSize(200, self.lists[lane].fontMetrics().lineSpacing() * 2 + 38))
            self.lists[lane].addItem(item)
        for heading, count in zip(self.headers, counts):
            label = heading.text().split(" (")[0]
            heading.setText(f"{label} ({count})")
        self._last_revision = config.get_task_index_version()
        self.statusBar().showMessage(f"{len(self.tasks)} tasks · {self.vault_root.name}")

    def move_task(self, task_id: str, lane: int, position: int | None = None):
        task = self.tasks.get(task_id)
        if task is None or not 0 <= lane < len(self.lists):
            self.refresh()
            return
        source_lane = self._task_lanes[task_id]
        task_key = task["board_key"]
        target_keys = [self.lists[lane].item(row).data(Qt.UserRole)["board_key"]
                      for row in range(self.lists[lane].count())
                      if self.lists[lane].item(row).data(Qt.UserRole) is not None]
        if position is None:
            position = len(target_keys)
        if source_lane == lane and task_key in target_keys:
            original_index = target_keys.index(task_key)
            if original_index < position:
                position -= 1
            target_keys.remove(task_key)
        before_order = list(self._order_keys)
        next_order = place_task(before_order, task_key, target_keys, position)
        if source_lane == lane:
            if next_order != before_order:
                self._order_keys = next_order
                config.save_task_board_order(next_order)
                self._undo_receipt = None
                self._undo_order = before_order
                self.undo_button.setEnabled(True)
                self.refresh()
            return
        try:
            line = self._source_line(task)
            target = TaskMutationTarget(task["path"], task["line"], task["text"], task["status"])
            result = mutate_task(
                self.vault_root, target,
                status="done" if lane == len(self.stages) + 1 else "todo",
                tags=moved_tags(line, self.stages, lane),
            )
            if result.get("removed_stale"):
                raise TaskConflictError("The task changed in its source page. Refresh the board.")
            self._order_keys = next_order
            config.save_task_board_order(next_order)
            self._undo_receipt = result
            self._undo_order = before_order
            self.undo_button.setEnabled(True)
            self.refresh()
        except (OSError, ValueError, files.FileAccessError) as exc:
            self.refresh()
            QMessageBox.warning(self, "Could not move task", str(exc))

    def undo_move(self):
        if self._undo_receipt is None and self._undo_order is None:
            return
        try:
            if self._undo_receipt is not None:
                undo_file_mutation(self.vault_root, self._undo_receipt)
            if self._undo_order is not None:
                self._order_keys = self._undo_order
                config.save_task_board_order(self._order_keys)
            self._undo_receipt = None
            self._undo_order = None
            self.undo_button.setEnabled(False)
            self.refresh()
        except (OSError, ValueError, files.FileAccessError) as exc:
            QMessageBox.warning(self, "Could not undo move", str(exc))

    def edit_task(self, task: dict):
        try:
            line = self._source_line(task)
        except (OSError, ValueError, files.FileAccessError) as exc:
            QMessageBox.warning(self, "Task changed", str(exc))
            self.refresh()
            return
        editable = dict(task, tags=own_tags(line))
        dialog = TaskQuickEditor(editable, self)
        if not dialog.exec():
            return
        try:
            values = dialog.values()
            destination = values.pop("destination")
            values.pop("action", None)
            result = mutate_task(
                self.vault_root,
                TaskMutationTarget(task["path"], task["line"], task["text"], task["status"]),
                destination=destination, **values,
            )
            self._undo_receipt = result
            self._undo_order = list(self._order_keys)
            self.undo_button.setEnabled(True)
            self.refresh()
        except (OSError, ValueError, files.FileAccessError) as exc:
            QMessageBox.warning(self, "Could not edit task", str(exc))

    def go_to_page(self, task: dict):
        page_path = str(task.get("path") or "")
        if not page_path:
            return
        try:
            target = (self.vault_root / page_path.lstrip("/")).resolve()
            if not target.is_file() or not target.is_relative_to(self.vault_root.resolve()):
                raise FileNotFoundError(f"Page is unavailable: {path_to_colon(page_path)}")
            if not request_open_page(self.vault_root, page_path):
                launch_stillpoint_page(self.vault_root, page_path)
            self.statusBar().showMessage(f"Opening {path_to_colon(page_path)}", 3000)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Could not open page", str(exc))


def launch(vault_root: Path) -> subprocess.Popen:
    root = vault_root.expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Vault does not exist: {root}")
    command = ([sys.executable, "--task-board", str(root)] if getattr(sys, "frozen", False)
               else [sys.executable, "-m", "sp.app.ui.task_board", str(root)])
    env = os.environ.copy()
    if not getattr(sys, "frozen", False):
        source_root = str(Path(__file__).resolve().parents[3])
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (source_root, env.get("PYTHONPATH"))))
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "cwd": str(Path.home()), "env": env}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(command, **kwargs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="StillPoint Task Board")
    parser.add_argument("vault")
    args = parser.parse_args(argv)
    vault_root = Path(args.vault).expanduser().resolve()
    if not vault_root.is_dir():
        parser.error("Vault folder does not exist")
    config.push_active_vault_context(str(vault_root))
    app = QApplication([])
    apply_qt_palette(app)
    window = TaskBoardWindow(vault_root)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
