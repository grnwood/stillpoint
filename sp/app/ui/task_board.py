"""Independent, vault-backed Kanban view of Markdown tasks."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from PySide6.QtCore import QByteArray, QDate, QEvent, QItemSelectionModel, QMimeData, QPoint, QRect, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QActionGroup, QColor, QCursor, QFont, QIcon, QKeySequence, QShortcut, QDrag, QLinearGradient, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea, QStyledItemDelegate,
    QStyle, QStyleOptionViewItem, QToolButton, QVBoxLayout, QWidget,
)

from .keyboard_shortcuts import shortcut_hint
from sp.app import config, indexer
from sp.app.task_mutations import TAG_RE, TaskConflictError, TaskMutationTarget, mutate_task, undo_file_mutation, reverse_file_mutation, task_editor_notes
from sp.app.task_history import TaskEdit, TaskEditHistory
from sp.app.task_hierarchy import add_task_hierarchy, task_ancestors_from_content
from sp.server.adapters import files
from .task_quick_editor import TaskQuickEditor
from .new_task_dialog import open_new_task_dialog
from .task_hover_preview import TaskHoverPreview, read_task_details
from .task_context_menu import build_task_context_menu
from .task_done_feedback import TaskDoneFeedback
from .task_history_dialog import show_task_history
from .task_board_shortcuts import BOARD_SHORTCUT_GROUPS
from .keyboard_shortcuts_dialog import KeyboardShortcutsDialog
from .task_style import priority_time_label, task_semantic_colors
from .task_inspector_style import task_source_location, task_label_color
from .path_utils import path_to_colon
from .task_board_navigation import launch_stillpoint_page, request_open_page
from .task_board_instance import TaskBoardInstance, activate_running_board, surface_board
from .diagram_editor_icons import configure_diagram_editor_application, configure_diagram_editor_process, get_diagram_editor_icon
from .theme import apply_qt_palette, reload_theme

MIME = "application/x-stillpoint-board-task"
ASSET_DIR = Path(__file__).resolve().parents[2] / "assets"
FILTER_TAG_RE = re.compile(r"(?<![\w.+-])@([A-Za-z0-9_]+)")
DATE_PRESETS = (
    ("today", "Today"),
    ("week", "This Week"),
    ("next7", "Next 7"),
    ("overdue", "Overdue"),
    ("unscheduled", "Unscheduled"),
)
COLUMN_SORTS = (("priority", "!!", "Priority", "Shift+P"),
                ("start", "Start", "Start date", "Shift+S"),
                ("due", "Due", "Due date", "Shift+D"))
COLUMN_CONTROL_STYLE = """
    QToolButton:checked {
        background: palette(highlight);
        color: palette(highlighted-text);
        border: 2px solid palette(highlighted-text);
        border-radius: 4px;
    }
    QToolButton:checked:focus {
        border-style: dashed;
    }
"""


@dataclass
class BoardTaskEdit(TaskEdit):
    order_before: list[str] = field(default_factory=list)
    order_after: list[str] = field(default_factory=list)


def board_history_action(event):
    modifiers = event.modifiers() & ~Qt.KeypadModifier
    if event.key() == Qt.Key_H and modifiers == Qt.ShiftModifier:
        return "history"
    if ((event.key() == Qt.Key_Z and modifiers in (Qt.ControlModifier, Qt.MetaModifier))
            or (event.key() == Qt.Key_U and modifiers == Qt.NoModifier)):
        return "undo"
    if ((event.key() == Qt.Key_Y and modifiers in (Qt.NoModifier, Qt.ControlModifier, Qt.MetaModifier))
            or (event.key() == Qt.Key_Z and modifiers in (
                Qt.ControlModifier | Qt.ShiftModifier, Qt.MetaModifier | Qt.ShiftModifier))):
        return "redo"
    return None


def date_preset_range(preset: str, today: date) -> tuple[date | None, date | None]:
    week = today - timedelta(days=today.weekday())
    return {
        "today": (today, today),
        "week": (week, week + timedelta(days=6)),
        "next7": (today, today + timedelta(days=6)),
        "overdue": (None, today - timedelta(days=1)),
    }.get(preset, (None, None))


def card_date(value) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def task_date(task: dict, field: config.TaskBoardDateField) -> date | None:
    value = (task.get("starts") or task.get("start")) if field == "start" else task.get("due")
    return card_date(value)


def tinted_board_pixmap(asset: str, size: int, color: QColor) -> QPixmap:
    pixmap = QIcon(str(ASSET_DIR / asset)).pixmap(QSize(size, size))
    painter = QPainter(pixmap)
    painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
    painter.fillRect(pixmap.rect(), color)
    painter.end()
    return pixmap


def board_icon() -> QIcon:
    return get_diagram_editor_icon("kanban")


def is_card_move_key(event) -> bool:
    modifiers = event.modifiers() & ~Qt.KeypadModifier
    return (event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_H, Qt.Key_L)
            and bool(modifiers & Qt.ShiftModifier)
            and bool(modifiers & (Qt.ControlModifier | Qt.MetaModifier))
            and not bool(modifiers & Qt.AltModifier))


def is_card_selection_key(event) -> bool:
    return ((event.modifiers() & ~Qt.KeypadModifier) == Qt.ShiftModifier
            and event.key() in (Qt.Key_Down, Qt.Key_Up, Qt.Key_J, Qt.Key_K, Qt.Key_N, Qt.Key_U))


def is_card_sort_key(event) -> bool:
    return ((event.modifiers() & ~Qt.KeypadModifier) == Qt.ShiftModifier
            and event.key() in (Qt.Key_S, Qt.Key_D, Qt.Key_P))


class SavedFilterChoices(QListWidget):
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_J, Qt.Key_K, Qt.Key_Down, Qt.Key_Up):
            delta = 1 if event.key() in (Qt.Key_J, Qt.Key_Down) else -1
            self.setCurrentRow(max(0, min(self.count()-1, self.currentRow()+delta)))
            event.accept()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            item = self.currentItem()
            if item is not None:
                self.itemActivated.emit(item)
            return
        super().keyPressEvent(event)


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

    parentRequested = Signal(dict)
    sourceRequested = Signal(dict)

    @staticmethod
    def source_rect(option):
        text = option.rect.adjusted(21, 15, -21, -18)
        metrics = option.fontMetrics
        return QRect(text.left(), text.bottom() - metrics.height() + 1 - metrics.lineSpacing(),
                     text.width(), metrics.height())

    @staticmethod
    def semantic_colors(task):
        return task_semantic_colors(task)

    @staticmethod
    def parent_rect(option):
        return option.rect.adjusted(21, 15, -21, 0).intersected(
            QRect(option.rect.left(), option.rect.top() + 15, option.rect.width(), option.fontMetrics.height() + 4))

    def editorEvent(self, event, model, option, index):
        task = index.data(Qt.UserRole) or {}
        if (event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton
                and task.get("ancestors") and self.parent_rect(option).contains(event.position().toPoint())):
            self.parentRequested.emit(dict(task["ancestors"][-1]))
            event.accept()
            return True
        if (event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton
                and task.get("path") and self.source_rect(option).contains(event.position().toPoint())):
            self.sourceRequested.emit(dict(task))
            event.accept()
            return True
        return super().editorEvent(event, model, option, index)

    def paint(self, painter: QPainter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        outer = option.rect.adjusted(5, 4, -5, -5)
        card = outer.adjusted(3, 1, -3, -5)
        path = QPainterPath()
        path.addRoundedRect(card, 9, 9)
        placeholder = bool(index.data(Qt.UserRole + 1))
        accent = option.palette.color(QPalette.Active, QPalette.Highlight)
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
        for offset, alpha in ((6, 28), (4, 25), (2, 30)):
            shadow = QPainterPath()
            shadow.addRoundedRect(card.translated(0, offset), 9, 9)
            painter.fillPath(shadow, QColor(0, 0, 0, alpha))
        task = index.data(Qt.UserRole) or {}
        colors = self.semantic_colors(task)
        background = QColor(colors["bg"]) if colors else option.palette.color(QPalette.Base)
        selected = bool(option.state & QStyle.State_Selected)
        focused = bool(option.state & QStyle.State_HasFocus)
        if selected and not colors:
            background = QColor(
                round(background.red() * 0.72 + accent.red() * 0.28),
                round(background.green() * 0.72 + accent.green() * 0.28),
                round(background.blue() * 0.72 + accent.blue() * 0.28),
            )
        elif not colors and option.state & QStyle.State_MouseOver:
            background = background.lighter(106)
        dark = background.lightness() < 128
        fill = QLinearGradient(card.topLeft(), card.bottomLeft())
        fill.setColorAt(0, background.lighter(140 if dark else 104))
        fill.setColorAt(1, background.lighter(108) if dark else background.darker(108))
        painter.fillPath(path, background if colors else fill)
        selection_outline = QColor.fromRgbF(accent.redF() * .35 + .65,
                                             accent.greenF() * .35 + .65,
                                             accent.blueF() * .35 + .65)
        ink = QColor(colors["fg"]) if colors else option.palette.color(QPalette.Text)
        rim = QColor(*(round(ink.getRgb()[i] * .32 + background.getRgb()[i] * .68) for i in range(3)))
        border = selection_outline if selected or focused else rim
        if selected or focused:
            if focused:
                glow = QColor(selection_outline)
                glow.setAlpha(80)
                painter.setPen(QPen(glow, 10))
                painter.drawPath(path)
            # A dark outer edge keeps the bright accent distinct even on
            # yellow, orange, or red task backgrounds.
            painter.setPen(QPen(QColor(12, 12, 16, 235), 7 if focused else 5))
            painter.drawPath(path)
        painter.setPen(QPen(border, 4 if focused else 3 if selected else 1.5))
        painter.drawPath(path)
        painter.save()
        painter.setClipPath(path)
        chrome_top = card.bottom() - option.fontMetrics.lineSpacing() * 2 - 12
        painter.fillRect(QRect(card.left(), chrome_top, card.width(), card.bottom() - chrome_top + 1),
                         QColor(0, 0, 0, 22 if dark else 9))
        painter.setPen(QColor(255, 255, 255, 16 if dark else 100))
        painter.drawLine(card.left() + 1, chrome_top, card.right() - 1, chrome_top)
        painter.restore()
        top_edge = QColor(255, 255, 255, 110 if dark else 235)
        bottom_edge = QColor(0, 0, 0, 115 if dark else 65)
        painter.setPen(QPen(top_edge, 1))
        painter.drawLine(card.left() + 12, card.top() + 2, card.right() - 12, card.top() + 2)
        painter.setPen(QPen(bottom_edge, 1))
        painter.drawLine(card.left() + 12, card.bottom() - 2, card.right() - 12, card.bottom() - 2)

        title = str(index.data(Qt.DisplayRole) or "").split("\n", 1)[0]
        text_rect = card.adjusted(13, 10, -13, -8)
        width = text_rect.width()
        small_font = QFont(option.font)
        small_font.setPointSizeF(max(8, small_font.pointSizeF() - 1))
        ancestors = task.get("ancestors") or []
        if ancestors:
            painter.setFont(small_font)
            muted = QColor(*(round(ink.getRgb()[i] * .7 + background.getRgb()[i] * .3) for i in range(3)))
            painter.setPen(muted)
            parent_label = "↳ " + str(ancestors[-1]["text"])
            painter.drawText(self.parent_rect(option), Qt.AlignLeft | Qt.AlignVCenter,
                             painter.fontMetrics().elidedText(parent_label, Qt.ElideRight, width))
            text_rect.setTop(text_rect.top() + option.fontMetrics.height() + 5)
        painter.setPen(ink)
        title_font = QFont(option.font)
        title_font.setBold(True)
        painter.setFont(title_font)
        title_metrics = painter.fontMetrics()
        painter.drawText(text_rect.left(), text_rect.top() + title_metrics.ascent(),
                         title_metrics.elidedText(title, Qt.ElideRight, width))
        count = int(task.get("open_subtasks") or 0)
        if count:
            painter.setFont(small_font)
            label = f"{count} open subtask" + ("s" if count != 1 else "")
            badge_metrics = painter.fontMetrics()
            badge = QRect(text_rect.left(), text_rect.top() + title_metrics.height() + 7,
                          min(width, badge_metrics.horizontalAdvance(label) + 20), badge_metrics.height() + 6)
            tint = QColor(accent)
            tint.setAlpha(35 if dark else 22)
            painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 95), 1))
            painter.setBrush(tint)
            painter.drawRoundedRect(badge, 5, 5)
            painter.setPen(ink)
            painter.drawText(badge.adjusted(7, 0, -7, 0), Qt.AlignVCenter | Qt.AlignLeft,
                             badge_metrics.elidedText(label, Qt.ElideRight, max(1, badge.width() - 14)))
        painter.setFont(option.font)
        metrics = painter.fontMetrics()
        footer = QRect(text_rect.left(), text_rect.bottom() - metrics.height() + 1, width, metrics.height())
        label, overdue = priority_time_label(task)
        if label:
            badge_width = metrics.horizontalAdvance(label) + 12
            badge = QRect(footer.right() - badge_width + 1, footer.top(), badge_width, footer.height())
            painter.setPen(Qt.NoPen)
            painter.setBrush(colors["bg"] if colors else option.palette.color(QPalette.AlternateBase))
            painter.drawRoundedRect(badge, 4, 4)
            painter.setPen(ink)
            badge_font = QFont(option.font)
            badge_font.setUnderline(overdue)
            painter.setFont(badge_font)
            painter.drawText(badge, Qt.AlignCenter, label)
            painter.setFont(option.font)
            footer.setRight(badge.left() - 7)

        if task.get("path"):
            source = self.source_rect(option)
            source_font = QFont(option.font)
            source_font.setUnderline(True)
            view = self.parent()
            source_focused = ((selected or focused) and view is not None and view.hasFocus()
                              and getattr(view, "_source_focused", False)
                              and view.currentIndex() == index)
            if source_focused:
                painter.setPen(QPen(ink, 1, Qt.DashLine))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(source.adjusted(-3, -1, 3, 1), 3, 3)
                source_font.setBold(True)
            painter.setFont(source_font)
            painter.setPen(ink if colors else QColor(task_label_color()))
            painter.drawText(source, Qt.AlignLeft | Qt.AlignVCenter,
                             painter.fontMetrics().elidedText(task_source_location(task), Qt.ElideMiddle, source.width()))
            painter.setFont(option.font)
        due = task.get("due")
        start = task.get("starts") or task.get("start")
        painter.setPen(ink)
        if start or due:
            dates = " · ".join(value for value in (f"d:{due}" if due else "", f"s:{start}" if start else "") if value)
            painter.drawText(footer, Qt.AlignLeft | Qt.AlignVCenter,
                             metrics.elidedText(dates, Qt.ElideRight, max(0, footer.width())))
        painter.restore()


class BoardList(QListWidget):
    def __init__(self, board: "TaskBoardWindow", lane: int):
        super().__init__()
        self.board = board
        self.lane = lane
        self._source_focused = False
        self.currentItemChanged.connect(self._reset_source_focus)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setSelectionMode(QListWidget.ExtendedSelection)
        self.setStyleSheet("QListWidget { border: 2px solid transparent; border-radius: 4px; }"
                           "QListWidget:focus { border-color: palette(highlight); }")
        self.itemSelectionChanged.connect(self._selection_changed)
        self.setMouseTracking(True)
        delegate = BoardCardDelegate(self)
        delegate.parentRequested.connect(lambda task: board.go_to_page(task))
        delegate.sourceRequested.connect(lambda task: board.go_to_page(task))
        self.setItemDelegate(delegate)
        self._placeholder: QListWidgetItem | None = None
        self._drop_index: int | None = None
        self._drag_y: int | None = None
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(55)
        self._scroll_timer.timeout.connect(self._autoscroll)
        self.itemDoubleClicked.connect(lambda item: board.edit_task(item.data(Qt.UserRole)))
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_menu)
        self.task_preview = TaskHoverPreview(self,
            lambda task: read_task_details(task, root=self.board.vault_root),
            lambda task: self.board.headers[self.lane].text().rsplit(" (", 1)[0])
        self.task_preview.pageRequested.connect(lambda task: self.board.go_to_page(task))
        self.task_preview.completionRequested.connect(
            lambda task: self.board.task_command(task, "reopen" if task.get("status") == "done" else "complete"))

    def event(self, event):
        if event.type() == QEvent.ShortcutOverride and board_history_action(event):
            event.accept()
            return True
        return super().event(event)

    def _current_card(self):
        item = self.currentItem()
        if item is not None and item.data(Qt.UserRole):
            return item
        # A refresh can leave a selected card without a current model index.
        item = next((item for item in self.selectedItems() if item.data(Qt.UserRole)), None)
        if item is None and self.count() == 1 and self.item(0).data(Qt.UserRole):
            item = self.item(0)
        if item is not None:
            self.setCurrentItem(item)
        return item

    def focusInEvent(self, event):
        self.board._last_board_lane = self.lane
        if not self.count():
            for cards in self.board.lists:
                if cards is not self:
                    cards.clearSelection()
        super().focusInEvent(event)

    def _reset_source_focus(self, *_args):
        self._source_focused = False
        self.viewport().update()

    def focusOutEvent(self, event):
        self._reset_source_focus()
        super().focusOutEvent(event)

    def focusNextPrevChild(self, forward):
        item = self._current_card()
        if item is not None and item.data(Qt.UserRole).get("path"):
            if forward and not self._source_focused:
                self._source_focused = True
                self.viewport().update()
                return True
            if not forward and self._source_focused:
                self._reset_source_focus()
                return True
        self._reset_source_focus()
        return super().focusNextPrevChild(forward)

    def mouseMoveEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        task = index.data(Qt.UserRole) or {}
        option = QStyleOptionViewItem()
        option.rect = self.visualRect(index)
        option.fontMetrics = self.fontMetrics()
        point = event.position().toPoint()
        if ((task.get("ancestors") and BoardCardDelegate.parent_rect(option).contains(point))
                or (task.get("path") and BoardCardDelegate.source_rect(option).contains(point))):
            self.viewport().setCursor(Qt.PointingHandCursor)
        else:
            self.viewport().unsetCursor()
        super().mouseMoveEvent(event)

    def mouseDoubleClickEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        task = index.data(Qt.UserRole) or {}
        option = QStyleOptionViewItem()
        option.rect = self.visualRect(index)
        option.fontMetrics = self.fontMetrics()
        if task.get("path") and BoardCardDelegate.source_rect(option).contains(event.position().toPoint()):
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        # Cocoa marks physical arrow keys as keypad keys too.
        modifiers = event.modifiers() & ~Qt.KeypadModifier
        if hasattr(self.board, "_handle_history_key") and self.board._handle_history_key(event):
            return
        if is_card_sort_key(event):
            if not event.isAutoRepeat():
                field = {Qt.Key_S: "start", Qt.Key_D: "due", Qt.Key_P: "priority"}[key]
                self.board._cycle_column_sort(self.lane, field)
            event.accept()
            return
        if key == Qt.Key_N and modifiers == Qt.NoModifier:
            if not event.isAutoRepeat():
                self.board.new_task(self.lane)
            event.accept()
            return
        if key == Qt.Key_G and modifiers == Qt.NoModifier:
            item = self._current_card()
            if item is not None and not event.isAutoRepeat():
                self.board.go_to_page(item.data(Qt.UserRole))
            event.accept()
            return
        commands = {Qt.Key_E: "edit", Qt.Key_O: "new_note", Qt.Key_D: "due", Qt.Key_S: "start", Qt.Key_T: "tags",
                    Qt.Key_R: "remove_indicators", Qt.Key_Delete: "delete"}
        if modifiers == Qt.NoModifier and key in commands:
            item = self._current_card()
            if item is not None and item.data(Qt.UserRole):
                self.board.task_command(item.data(Qt.UserRole), commands[key])
            event.accept()
            return
        if is_card_move_key(event):
            event.accept()
            if event.isAutoRepeat():
                return
            destination = self.lane + (1 if key in (Qt.Key_Right, Qt.Key_L) else -1)
            done_lane = len(self.board.lists) - 1
            if 0 <= destination < len(self.board.lists) and (not self.board.lists[destination].isHidden()
                                                           or destination == done_lane):
                items = sorted(self.selectedItems(), key=self.row)
                if len(items) <= 1:
                    focused = self._current_card()
                    if focused is not None:
                        items = [focused]
                task_ids = [item.data(Qt.UserRole)["id"] for item in items if item.data(Qt.UserRole)]
                if task_ids:
                    if destination == done_lane and hasattr(self.board, "complete_from_keyboard"):
                        self.board.complete_from_keyboard(task_ids, self)
                    else:
                        self.board.move_tasks(task_ids, destination)
            return
        if key in (Qt.Key_J, Qt.Key_K) or is_card_selection_key(event):
            # Keep Qt's range anchor for all selection aliases, including
            # reversing direction to shrink the selection or cross its anchor.
            from PySide6.QtGui import QKeyEvent
            mapped = QKeyEvent(event.type(), Qt.Key_Down if key in (Qt.Key_Down, Qt.Key_J, Qt.Key_N) else Qt.Key_Up,
                               modifiers)
            super().keyPressEvent(mapped)
            event.accept()
            return
        if key in (Qt.Key_H, Qt.Key_L, Qt.Key_Left, Qt.Key_Right) and modifiers == Qt.NoModifier:
            direction = 1 if key in (Qt.Key_L, Qt.Key_Right) else -1
            lane = self.lane + direction
            while 0 <= lane < len(self.board.lists) and self.board.lists[lane].isHidden():
                lane += direction
            event.accept()
            if not 0 <= lane < len(self.board.lists):
                return
            target = self.board.lists[lane]
            row = max(0, min(target.count()-1, self.currentRow()))
            target.setFocus(Qt.ShortcutFocusReason)
            if target.count():
                target.setCurrentRow(row, QItemSelectionModel.ClearAndSelect)
                target.scrollToItem(target.currentItem())
            scroll = getattr(self.board, "scroll", None)
            if isinstance(scroll, QScrollArea):
                scroll.ensureWidgetVisible(target)
            target.viewport().update()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            item = self._current_card()
            if item is not None:
                if self._source_focused:
                    self.board.go_to_page(item.data(Qt.UserRole))
                else:
                    self.board.edit_task(item.data(Qt.UserRole))
            event.accept()
            return
        if key == Qt.Key_F and event.modifiers() == Qt.NoModifier:
            self.board.open_saved_filters()
            return
        type_filter = getattr(self.board, "_type_filter_text", None)
        if type_filter is not None and type_filter(event):
            return
        super().keyPressEvent(event)

    def _selection_changed(self):
        if not getattr(self.board, "_refreshing", False) and self.selectedItems():
            self.board._last_board_lane = self.lane
            for other in self.board.lists:
                if other is not self:
                    other.clearSelection()

    def _show_menu(self, position):
        item = self.itemAt(position)
        if item is None or not item.data(Qt.UserRole):
            menu = QMenu(self)
            menu.addAction("New task", lambda _checked=False: self.board.new_task(self.lane))
            self.board._add_history_menu(menu)
        else:
            menu = self._card_menu(item.data(Qt.UserRole))
        menu.exec(self.viewport().mapToGlobal(position))

    def _card_menu(self, task: dict) -> QMenu:
        menu = build_task_context_menu(self, [{"task": task}],
            lambda command: self.board.new_task(self.lane) if command == "new" else self.board.task_command(task, command),
            undo_available=self.board._history.pending() is not None,
            redo_available=self.board._history.pending(redo=True) is not None,
            history_available=True, history_shortcut="Shift+H")
        menu.addAction("Go to task (G)", lambda _checked=False: self.board.go_to_page(task))
        move_menu = menu.addMenu("Move to column")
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
        items = sorted((selected for selected in self.selectedItems() if selected.data(Qt.UserRole)), key=self.row)
        if not items:
            items = [item]
        tasks = [selected.data(Qt.UserRole) for selected in items]
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(MIME, json.dumps({"ids": [task["id"] for task in tasks], "lane": self.lane}).encode())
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
        if len(tasks) > 1:
            badge = QRect(pixmap.width()-56, 2, 52, 25)
            painter.setBrush(self.palette().color(QPalette.Highlight))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(badge, 8, 8)
            painter.setPen(self.palette().color(QPalette.HighlightedText))
            painter.drawText(badge, Qt.AlignCenter, str(len(tasks)))
        painter.end()
        drag.setPixmap(pixmap)
        pointer = self.viewport().mapFromGlobal(QCursor.pos()) - rect.topLeft()
        drag.setHotSpot(pointer + QPoint(10, 6))
        self.board.done_drop_target.present(len(tasks))
        try:
            drag.exec(Qt.MoveAction)
        finally:
            self.board.done_drop_target.hide()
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
        placeholder.setSizeHint(self.card_size())
        self.insertItem(index, placeholder)
        self._placeholder = placeholder
        self._drop_index = index

    def card_size(self, task=None):
        height = self.fontMetrics().lineSpacing() * 4 + 34
        if task and task.get("ancestors"):
            height += self.fontMetrics().height() + 5
        if task and task.get("open_subtasks"):
            height += self.fontMetrics().height() + 13
        return QSize(200, height)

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
            if "ids" in payload:
                self.board.move_tasks(payload["ids"], self.lane, index)
            else:
                self.board.move_task(payload["id"], self.lane, index)
            event.acceptProposedAction()
        except (ValueError, KeyError, TypeError):
            self._clear_placeholder()
            event.ignore()


class DoneDropTarget(QFrame):
    """A temporary completion target that never loads the Done column."""

    def __init__(self, board):
        super().__init__(board.scroll.viewport())
        self.board = board
        self._idle_text = "Drop to mark complete"
        self.setObjectName("doneDropTarget")
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAccessibleName("Move dragged tasks to Done")
        layout = QVBoxLayout(self)
        layout.addStretch()
        self.title = QLabel("✓\nMove to Done")
        self.title.setAlignment(Qt.AlignCenter)
        self.title.setWordWrap(True)
        self.title.setStyleSheet("font-size: 16px; font-weight: bold;")
        self.detail = QLabel("Drop to mark complete")
        self.detail.setAlignment(Qt.AlignCenter)
        self.detail.setWordWrap(True)
        for label in (self.title, self.detail):
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            layout.addWidget(label)
        layout.addStretch()
        self.hide()

    def _highlight(self, active):
        palette = self.board.palette()
        accent = palette.color(QPalette.Highlight)
        background = palette.color(QPalette.Base)
        text = palette.color(QPalette.Text)
        if active:
            background = background.lighter(120) if background.lightness() < 128 else background.darker(105)
        self.setStyleSheet(
            f"QFrame#doneDropTarget {{ background:{background.name()}; border: {3 if active else 2}px "
            f"{'solid' if active else 'dashed'} {accent.name()}; border-radius:10px; }}"
            f"QFrame#doneDropTarget QLabel {{ background:transparent; color:{text.name()}; border:none; }}"
        )
        self.detail.setText("Release to mark complete" if active else self._idle_text)

    def present(self, count):
        if self.board.show_done.isChecked():
            return
        self._idle_text = "Drop to mark complete" if count == 1 else f"Drop to complete {count} tasks"
        bounds = self.parentWidget().rect().adjusted(8, 8, -8, -8)
        width = min(176, bounds.width())
        self.setGeometry(bounds.right() - width + 1, bounds.top(), width, bounds.height())
        self._highlight(False)
        self.show()
        self.raise_()

    def _task_ids(self, event):
        if self.board.show_done.isChecked() or not event.mimeData().hasFormat(MIME):
            return []
        try:
            payload = json.loads(bytes(event.mimeData().data(MIME)))
            ids = payload.get("ids", [payload.get("id")])
            if not isinstance(ids, list) or not ids or not all(isinstance(task_id, str) and task_id in self.board.tasks for task_id in ids):
                return []
            return list(dict.fromkeys(ids))
        except (ValueError, TypeError, AttributeError):
            return []

    def dragEnterEvent(self, event):
        if self._task_ids(event):
            for cards in self.board.lists:
                cards._clear_placeholder()
            self._highlight(True)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dragLeaveEvent(self, event):
        self._highlight(False)
        event.accept()

    def dropEvent(self, event):
        ids = self._task_ids(event)
        self.hide()
        if ids:
            self.board.move_tasks(ids, len(self.board.lists) - 1)
            event.acceptProposedAction()
        else:
            event.ignore()


class TaskBoardWindow(QMainWindow):
    def __init__(self, vault_root: Path, *, initial_filter: str | None = None):
        super().__init__()
        self.vault_root = vault_root
        self._appearance_signature = None
        self._sync_appearance()
        self._base_card_font_size = max(6, self.font().pointSize() if self.font().pointSize() > 0 else 12)
        self.card_font_size = config.load_panel_font_size("task_board_card_font_size", self._base_card_font_size)
        self.stages = config.load_task_board_stages()
        self.tasks: dict[str, dict] = {}
        self._task_lanes: dict[str, int] = {}
        self._order_keys = config.load_task_board_order()
        self._last_revision = -1
        self._history = TaskEditHistory()
        self._undo_receipt = None
        self._undo_order: list[str] | None = None
        self._refreshing = False
        self._column_sorts: dict[str, tuple[str, int]] = {}
        self._column_dates: dict[str, config.TaskBoardDateField] = {}
        self._saved_filter: config.TaskBoardFilter | None = None
        self.date_start = None
        self.date_end = None
        self.date_preset = None
        self.setWindowIcon(board_icon())
        self.setWindowTitle(f"Task Board — {vault_root.name}")
        self.resize(1250, 720)
        content = QWidget()
        self.setCentralWidget(content)
        layout = QVBoxLayout(content)
        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("Filter"))
        self.filter_edit = QLineEdit(config.load_task_board_filter() if initial_filter is None else initial_filter)
        self.filter_edit.setPlaceholderText("@projectx @phase1 — both tags required; add words to search")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.installEventFilter(self)
        toolbar.addWidget(self.filter_edit, 1)
        self.date_filter_button = QToolButton()
        self._update_date_filter_icon()
        self.date_filter_button.setCheckable(True)
        self.date_filter_button.setStyleSheet("""
            QToolButton:checked {
                background-color: #a52232;
                border: 1px solid #ed6b77;
                border-radius: 3px;
            }
            QToolButton:checked:hover, QToolButton:checked:focus {
                background-color: #b52b3e;
                border-color: #ffa7ae;
            }
        """)
        self.date_filter_button.setAccessibleName("Filter tasks by date")
        self.date_filter_button.setToolTip("Filter tasks by start or due date")
        self.date_filter_button.clicked.connect(self.open_date_filter)
        self.date_filter_button.setContextMenuPolicy(Qt.CustomContextMenu)
        self.date_filter_button.customContextMenuRequested.connect(self._date_filter_menu)
        toolbar.addWidget(self.date_filter_button)
        self._clear_filter_shortcut = QShortcut(QKeySequence("Escape"), self)
        self._clear_filter_shortcut.activated.connect(self.clear_filters)
        self._saved_filters_shortcut = QShortcut(QKeySequence("F"), self)
        self._saved_filters_shortcut.activated.connect(self.open_saved_filters)
        self._find_filter_shortcut = QShortcut(QKeySequence(QKeySequence.Find), self)
        self._find_filter_shortcut.activated.connect(self._focus_filter)
        self._shortcut_help = QShortcut(self)
        self._shortcut_help.setKeys([QKeySequence("?"), QKeySequence("Shift+?")])
        self._shortcut_help.setAutoRepeat(False)
        self._shortcut_help.activated.connect(self.open_shortcut_help)
        self._fullscreen_shortcut = QShortcut(QKeySequence("Shift+F"), self)
        self._fullscreen_shortcut.setAutoRepeat(False)
        self._fullscreen_shortcut.activated.connect(self.toggle_fullscreen)
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumWidth(140)
        self.preset_combo.setToolTip("Apply a saved task filter")
        toolbar.addWidget(self.preset_combo)
        self.unsaved_filter_label = QLabel("Unsaved changes")
        self.unsaved_filter_label.setStyleSheet("""
            QLabel {
                background: #ffd88a;
                color: #3d2400;
                border: 1px solid #9b6000;
                border-radius: 4px;
                padding: 2px 6px;
                font-weight: bold;
            }
        """)
        self.unsaved_filter_label.setToolTip("Use Save filter to keep these changes in the selected preset.")
        self.unsaved_filter_label.hide()
        toolbar.addWidget(self.unsaved_filter_label)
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
        self.card_zoom_out = QToolButton()
        self.card_zoom_in = QToolButton()
        for button, text, step, name in (
            (self.card_zoom_out, "−", -1, "Decrease card font size"),
            (self.card_zoom_in, "+", 1, "Increase card font size"),
        ):
            button.setText(text)
            button.setAccessibleName(name)
            button.setFocusPolicy(Qt.NoFocus)
            button.clicked.connect(lambda _checked=False, delta=step: self._zoom_cards(delta))
        self.show_done = QCheckBox("Show done")
        self.show_done.setChecked(config.load_task_board_show_done())
        self.show_done.setToolTip("Load and show completed tasks")
        self.show_done.toggled.connect(self._show_done_changed)
        self.undo_button = QToolButton()
        self.undo_button.setText("Undo")
        self.undo_button.setEnabled(False)
        self.undo_button.clicked.connect(self.undo_move)
        toolbar.addWidget(self.undo_button)
        self.redo_button = QToolButton()
        self.redo_button.setText("Redo")
        self.redo_button.setEnabled(False)
        self.redo_button.clicked.connect(self.redo_move)
        toolbar.addWidget(self.redo_button)
        self.history_button = QToolButton()
        self.history_button.setText("History")
        self.history_button.setToolTip("Task edit history and undo/redo state (Shift+H)")
        self.history_button.clicked.connect(self.show_history)
        toolbar.addWidget(self.history_button)
        self.fullscreen_button = QToolButton()
        self.fullscreen_button.clicked.connect(self.toggle_fullscreen)
        self._update_fullscreen_button()
        toolbar.addWidget(self.fullscreen_button)
        layout.addLayout(toolbar)
        self.hint = QLabel(shortcut_hint("←/→ or h/l columns, including empty · ↑/↓ or j/k cards · Shift+Up/Down or Shift+U/N selects · Ctrl+Shift+←/→ or H/L moves selected · Shift+S/D/P sorts start/due/priority · Enter edits · n new task · u/y undo/redo · Shift+H history · g goes to task · Tab selects page/line; Enter opens · Type @tag to filter · Ctrl+F search · f saved filters · Esc clears filters and selects first card · ? shortcuts"))
        self.hint.setWordWrap(True)
        hint_row = QHBoxLayout()
        hint_row.addWidget(self.hint, 1)
        hint_row.addWidget(QLabel("Cards"))
        hint_row.addWidget(self.card_zoom_out)
        hint_row.addWidget(self.card_zoom_in)
        hint_row.addWidget(self.show_done)
        layout.addLayout(hint_row)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        layout.addWidget(self.scroll, 1)
        self.columns = QWidget()
        self.column_layout = QHBoxLayout(self.columns)
        self.column_layout.setAlignment(Qt.AlignTop)
        self.scroll.setWidget(self.columns)
        self.lists: list[BoardList] = []
        self._build_columns()
        self.done_drop_target = DoneDropTarget(self)
        self._done_feedback = None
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
        self._sync_history_actions()
        for button in self.findChildren(QPushButton) + self.findChildren(QToolButton) + self.findChildren(QCheckBox):
            button.installEventFilter(self)
        first_lane = next((cards for cards in self.lists if cards.count()), self.lists[0])
        if first_lane.count():
            first_lane.setCurrentRow(0)
        first_lane.setFocus()
        geometry = config.load_dialog_geometry("task_board")
        if geometry:
            self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))

    def eventFilter(self, watched, event):
        if event.type() == QEvent.FocusIn and watched.property("boardLane") is not None:
            self._last_board_lane = int(watched.property("boardLane"))
        if watched is self.filter_edit:
            if event.type() == QEvent.ShortcutOverride:
                is_question = event.key() == Qt.Key_Question or event.text() == "?"
                is_shift_f = event.key() == Qt.Key_F and event.modifiers() == Qt.ShiftModifier
                if is_question or is_shift_f:
                    event.accept()
                    return True
            if (event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Tab, Qt.Key_Return, Qt.Key_Enter)
                    and (event.modifiers() & ~Qt.KeypadModifier) == Qt.NoModifier):
                if self._filter_timer.isActive():
                    self._filter_changed()
                reason = Qt.TabFocusReason if event.key() == Qt.Key_Tab else Qt.ShortcutFocusReason
                if self._focus_first_card(reason):
                    return True
                if event.key() != Qt.Key_Tab:
                    event.accept()
                    return True
            return super().eventFilter(watched, event)
        if event.type() == QEvent.ShortcutOverride and board_history_action(event):
            event.accept()
            return True
        if event.type() == QEvent.KeyPress and self._handle_history_key(event):
            return True
        if event.type() == QEvent.KeyPress and event.key() == Qt.Key_Space and isinstance(watched, (QToolButton, QCheckBox)):
            return super().eventFilter(watched, event)
        if (event.type() == QEvent.KeyPress and watched.window() is self
                and ((event.key() in (Qt.Key_H, Qt.Key_J, Qt.Key_K, Qt.Key_L,
                                     Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down, Qt.Key_G, Qt.Key_N)
                      and (event.modifiers() & ~Qt.KeypadModifier) == Qt.NoModifier)
                     or is_card_move_key(event) or is_card_selection_key(event) or is_card_sort_key(event))):
            # Buttons otherwise consume arrows for their own focus traversal.
            self.keyPressEvent(event)
            return True
        if (event.type() == QEvent.KeyPress and watched.window() is self
                and self._type_filter_text(event)):
            return True
        return super().eventFilter(watched, event)

    def _focus_filter(self):
        self.filter_edit.setFocus(Qt.ShortcutFocusReason)
        self.filter_edit.selectAll()

    def apply_launch_filter(self, filter_text: str):
        self.preset_combo.setCurrentIndex(0)
        self.filter_edit.setText(filter_text)
        self._filter_changed()

    def _type_filter_text(self, event):
        modifiers = event.modifiers() & ~Qt.KeypadModifier
        if event.key() == Qt.Key_Slash and modifiers == Qt.NoModifier:
            self._focus_filter()
            event.accept()
            return True
        text = event.text()
        if modifiers not in (Qt.NoModifier, Qt.ShiftModifier) or not text or not text.isprintable():
            return False
        self.filter_edit.setFocus(Qt.ShortcutFocusReason)
        self.filter_edit.deselect()
        self.filter_edit.setCursorPosition(len(self.filter_edit.text()))
        self.filter_edit.insert(text)
        event.accept()
        return True

    def keyPressEvent(self, event):
        modifiers = event.modifiers() & ~Qt.KeypadModifier
        if self._handle_history_key(event):
            return
        if event.key() == Qt.Key_F and modifiers == Qt.NoModifier:
            self.open_saved_filters()
            event.accept()
            return
        if ((event.key() in (Qt.Key_H, Qt.Key_J, Qt.Key_K, Qt.Key_L,
                            Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down, Qt.Key_G, Qt.Key_N)
             and modifiers == Qt.NoModifier) or is_card_move_key(event) or is_card_selection_key(event)
                or is_card_sort_key(event)):
            # Toolbar/window focus must resume at the user's last column,
            # rather than consuming a key to jump back through column zero.
            lane = getattr(self, "_last_board_lane", 0)
            target = self.lists[max(0, min(lane, len(self.lists) - 1))]
            target.setFocus(Qt.ShortcutFocusReason)
            target.keyPressEvent(event)
            event.accept()
            return
        if self._type_filter_text(event):
            return
        super().keyPressEvent(event)

    def open_shortcut_help(self):
        dialog = KeyboardShortcutsDialog(self, groups=BOARD_SHORTCUT_GROUPS, title="Task Board Shortcuts",
            description="Task commands apply to the focused card. Navigation and undo/redo/history also work "
                        "from board controls and empty columns, with or without vi mode. In search, type normally; "
                        "other printable keys start filtering from the board.")
        dialog.open()

    def open_saved_filters(self):
        names = list(config.load_task_board_filter_presets())
        if not names:
            self.statusBar().showMessage("Save a filter first to choose it with f", 4000)
            return
        dialog = QDialog(self, Qt.Popup)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self._saved_filter_popup = dialog
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Saved filters · j/k or arrows · Enter to apply"))
        choices = SavedFilterChoices()
        choices.setAccessibleName("Saved filters")
        self._saved_filter_choices = choices
        choices.addItems(names)
        name = self.preset_combo.currentData()
        choices.setCurrentRow(names.index(name) if name in names else 0)
        layout.addWidget(choices)
        def choose(item):
            index = self.preset_combo.findData(item.text())
            if index >= 0:
                if index == self.preset_combo.currentIndex():
                    self._preset_selected(index)
                else:
                    self.preset_combo.setCurrentIndex(index)
            dialog.accept()
            target = next((cards for cards in self.lists if cards.count()), self.lists[0])
            target.setFocus()
            if target.count() and target.currentRow() < 0:
                target.setCurrentRow(0)
        choices.itemActivated.connect(choose)
        dialog.resize(380, min(350, 80+len(names)*32))
        dialog.move(self.preset_combo.mapToGlobal(QPoint(0, self.preset_combo.height())))
        dialog.show()
        choices.setFocus()

    def clear_filters(self):
        self.preset_combo.setCurrentIndex(0)
        self.filter_edit.clear()
        self._column_dates.clear()
        self._sync_column_date_buttons()
        self.set_date_filter()
        if not self._focus_first_card(Qt.ShortcutFocusReason):
            self.lists[0].setFocus(Qt.ShortcutFocusReason)
            self.scroll.ensureWidgetVisible(self.lists[0])

    def _sync_done_column(self):
        visible = self.show_done.isChecked()
        self.lists[-1].setVisible(visible)
        self.lists[-1].parentWidget().setVisible(visible)

    def _show_done_changed(self, visible):
        config.save_task_board_show_done(visible)
        self.done_drop_target.hide()
        done = self.lists[-1]
        had_focus = done.hasFocus()
        done.task_preview.hide()
        done.task_preview.browser.clear()
        done.task_preview._task = {}
        if not visible and getattr(self, "_last_board_lane", 0) == done.lane:
            self._last_board_lane = 0
        self._sync_done_column()
        self.refresh()
        if not visible and had_focus:
            self._focus_first_card(Qt.OtherFocusReason)

    def _focus_first_card(self, reason: Qt.FocusReason) -> bool:
        first = next((cards for cards in self.lists if not cards.isHidden() and cards.count()), None)
        if first is None:
            return False
        first._reset_source_focus()
        first.setFocus(reason)
        first.setCurrentRow(0, QItemSelectionModel.ClearAndSelect)
        self.scroll.ensureWidgetVisible(first)
        first.scrollToItem(first.currentItem())
        return True

    def _update_date_filter_icon(self):
        icon = QIcon()
        for state, color in ((QIcon.Off, self.palette().color(QPalette.ButtonText)), (QIcon.On, QColor("#ffffff"))):
            icon.addPixmap(tinted_board_pixmap("calendar-days.svg", 20, color), QIcon.Normal, state)
        self.date_filter_button.setIcon(icon)

    def toggle_fullscreen(self):
        self.setWindowState(self.windowState() ^ Qt.WindowFullScreen)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange and hasattr(self, "fullscreen_button"):
            self._update_fullscreen_button()

    def _update_fullscreen_button(self):
        fullscreen = self.isFullScreen()
        asset = "minimize.svg" if fullscreen else "maximize.svg"
        label = "Exit fullscreen" if fullscreen else "Enter fullscreen"
        self.fullscreen_button.setIcon(QIcon(tinted_board_pixmap(asset, 18, self.palette().color(QPalette.ButtonText))))
        self.fullscreen_button.setAccessibleName(label)
        self.fullscreen_button.setToolTip(f"{label} (Shift+F)")

    def _date_filter_menu(self, position: QPoint):
        if not self.date_filter_button.isChecked():
            return
        menu = QMenu(self.date_filter_button)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        menu.addAction("Clear date filter", lambda: self.set_date_filter())
        menu.popup(self.date_filter_button.mapToGlobal(position))

    def set_date_filter(self, start=None, end=None, preset=None):
        if start and end and start > end:
            return
        self.date_start, self.date_end, self.date_preset = start, end, preset
        active = bool(start or end or preset)
        self.date_filter_button.setChecked(active)
        label = dict(DATE_PRESETS).get(preset, f"{start or 'Any'} → {end or 'Any'}")
        self.date_filter_button.setToolTip(
            f"Date filter: {label}. Right-click to clear." if active else "Filter tasks by start or due date"
        )
        self._filter_changed()

    def _matches_date(self, task, field: config.TaskBoardDateField | None = None):
        if not (self.date_start or self.date_end or self.date_preset):
            return field is None or task_date(task, field) is not None
        start = task_date(task, "start")
        due = task_date(task, "due")
        if (field == "start" and start is None) or (field == "due" and due is None):
            return False
        if self.date_preset == "unscheduled":
            return not (start or due)
        if self.date_preset == "overdue":
            return bool(due and due < date.today() and task.get("status") != "done")
        dates = {"start": (start,), "due": (due,)}.get(field, (start, due))
        return any((not self.date_start or value >= self.date_start)
                   and (not self.date_end or value <= self.date_end) for value in dates if value)

    def open_date_filter(self):
        self.date_filter_button.setChecked(bool(self.date_start or self.date_end or self.date_preset))
        dialog = QDialog(self, Qt.Popup)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self._date_dialog = dialog
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Filter by start or due date"))
        presets = QHBoxLayout()
        today = date.today()
        for preset, label in DATE_PRESETS:
            start, end = date_preset_range(preset, today)
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, a=start, b=end, p=preset: (self.set_date_filter(a, b, p), dialog.accept()))
            presets.addWidget(button)
        layout.addLayout(presets)
        form = QFormLayout()
        edits = []
        for label, value in (("From", self.date_start), ("Through", self.date_end)):
            enabled = QCheckBox(label)
            enabled.setChecked(value is not None)
            edit = QDateEdit()
            edit.setCalendarPopup(True)
            edit.setDisplayFormat("yyyy-MM-dd")
            initial = value or today
            edit.setDate(QDate(initial.year, initial.month, initial.day))
            edit.setEnabled(enabled.isChecked())
            enabled.toggled.connect(edit.setEnabled)
            form.addRow(enabled, edit)
            edits.append((enabled, edit))
        layout.addLayout(form)
        actions = QHBoxLayout()
        clear = QPushButton("Clear date filter")
        clear.clicked.connect(lambda: (self.set_date_filter(), dialog.accept()))
        apply = QPushButton("Apply")
        def apply_range():
            start, end = (edit.date().toPython() if enabled.isChecked() else None for enabled, edit in edits)
            if start and end and start > end:
                QMessageBox.information(dialog, "Date range", "The From date must be on or before the Through date.")
                return
            self.set_date_filter(start, end)
            dialog.accept()
        apply.clicked.connect(apply_range)
        actions.addWidget(clear)
        actions.addWidget(apply)
        layout.addLayout(actions)
        dialog.move(self.date_filter_button.mapToGlobal(QPoint(0, self.date_filter_button.height())))
        dialog.show()

    def _build_columns(self):
        while self.column_layout.count():
            item = self.column_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.lists.clear()
        self._column_keys = ["unsorted", *(f"stage:{tag.casefold()}" for tag in self.stages), "done"]
        self._column_date_buttons: dict[str, QToolButton] = {}
        self._column_add_buttons: dict[str, QToolButton] = {}
        self._column_sort_buttons: dict[str, dict[str, QToolButton]] = {}
        labels = ["Unsorted"] + [tag.lstrip("@").replace("stage_", "").replace("_", " ").title() for tag in self.stages] + ["Done"]
        self.headers = []
        for index, label in enumerate(labels):
            key = self._column_keys[index]
            column = QWidget()
            column.setMinimumWidth(230)
            column_layout = QVBoxLayout(column)
            heading = QLabel(label)
            heading.setStyleSheet("font-weight: bold; font-size: 15px;")
            column_layout.addWidget(heading)
            header = QHBoxLayout()
            sort_buttons = self._column_sort_buttons[key] = {}
            for field, _caption, _name, _shortcut in COLUMN_SORTS:
                button = QToolButton()
                button.setCheckable(True)
                button.setCursor(Qt.PointingHandCursor)
                button.clicked.connect(lambda _checked=False, lane=index, field=field: self._cycle_column_sort(lane, field))
                sort_buttons[field] = button
            date_filter = self._column_date_filter_button(key, label)
            add_button = QToolButton()
            add_button.setText("+")
            add_button.setToolTip(f"New task in {label}")
            add_button.setAccessibleName(f"{label} — New task")
            add_button.setCursor(Qt.PointingHandCursor)
            add_button.clicked.connect(lambda _checked=False, lane=index: self.new_task(lane))
            self._column_add_buttons[key] = add_button
            for button in (*sort_buttons.values(), date_filter, add_button):
                button.setStyleSheet(COLUMN_CONTROL_STYLE)
                button.setProperty("boardLane", index)
                button.installEventFilter(self)
                header.addWidget(button)
            header.addStretch(1)
            column_layout.addLayout(header)
            task_list = BoardList(self, index)
            task_list.setWordWrap(True)
            column_layout.addWidget(task_list, 1)
            self.column_layout.addWidget(column, 1)
            self.headers.append(heading)
            self.lists.append(task_list)
        self._sync_column_date_buttons()
        self._sync_column_sort_buttons()
        self._sync_done_column()
        self._apply_card_font_size()

    def _zoom_cards(self, delta):
        self.card_font_size = max(6, min(32, self.card_font_size + delta))
        config.save_panel_font_size("task_board_card_font_size", self.card_font_size)
        self._apply_card_font_size()

    def _apply_card_font_size(self):
        font = QFont(self.font())
        font.setPointSize(self.card_font_size)
        width = max(180, round(230 * self.card_font_size / self._base_card_font_size))
        for cards in self.lists:
            cards.setFont(font)
            cards.parentWidget().setMinimumWidth(width)
            for row in range(cards.count()):
                item = cards.item(row)
                item.setSizeHint(cards.card_size(item.data(Qt.UserRole)))
            cards.updateGeometry()
            cards.viewport().update()
        self.card_zoom_out.setEnabled(self.card_font_size > 6)
        self.card_zoom_in.setEnabled(self.card_font_size < 32)
        self.card_zoom_out.setToolTip(f"Decrease card font size ({self.card_font_size} pt)")
        self.card_zoom_in.setToolTip(f"Increase card font size ({self.card_font_size} pt)")

    def _column_date_filter_button(self, key: str, label: str) -> QToolButton:
        button = QToolButton()
        button.setCheckable(True)
        button.setAccessibleName(f"{label} — Filter by date field")
        button.setIconSize(QSize(14, 14))
        button.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(button)
        options = QActionGroup(menu)
        for field, caption in ((None, "Any date or undated"), ("start", "Start date"), ("due", "Due date")):
            action = menu.addAction(caption)
            action.setCheckable(True)
            action.setData(field)
            options.addAction(action)
        options.triggered.connect(lambda action: self._set_column_date(key, action.data()))
        button.setMenu(menu)
        self._column_date_buttons[key] = button
        return button

    def _set_column_date(self, key: str, field: config.TaskBoardDateField | None):
        if field is None:
            self._column_dates.pop(key, None)
        else:
            self._column_dates[key] = field
        self._sync_column_date_buttons()
        self._filter_changed()

    def _sync_column_date_buttons(self):
        icon = QIcon()
        for state, role in ((QIcon.Off, QPalette.ButtonText), (QIcon.On, QPalette.HighlightedText)):
            icon.addPixmap(tinted_board_pixmap("filter.svg", 14, self.palette().color(role)), QIcon.Normal, state)
        for key, button in self._column_date_buttons.items():
            field = self._column_dates.get(key)
            button.setIcon(icon)
            button.setChecked(bool(field))
            button.setText(field.title() if field else "")
            button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if field else Qt.ToolButtonIconOnly)
            button.setToolTip(f"Filtering by {field} date" if field else "Filter by start or due date")
            for action in button.menu().actions():
                action.setChecked(action.data() == field)

    def _cycle_column_sort(self, lane: int, field: str):
        key = self._column_keys[lane]
        current_field, direction = self._column_sorts.get(key, (None, 0))
        first_direction = -1 if field == "priority" else 1
        if current_field != field:
            self._column_sorts[key] = (field, first_direction)
        elif direction == first_direction:
            self._column_sorts[key] = (field, -first_direction)
        else:
            self._column_sorts.pop(key, None)
        self._last_board_lane = lane
        self._sync_column_sort_buttons()
        self.refresh()

    def _sync_column_sort_buttons(self):
        for lane, key in enumerate(self._column_keys):
            active_field, direction = self._column_sorts.get(key, (None, 0))
            column = self.headers[lane].text().split(" (")[0]
            for field, caption, name, shortcut in COLUMN_SORTS:
                button = self._column_sort_buttons[key][field]
                active = active_field == field
                arrow = "↑" if direction > 0 else "↓"
                button.setText(f"{caption} {arrow if active else 'off'}")
                button.setChecked(active)
                if not active:
                    state = "off"
                elif field == "priority":
                    state = "highest first" if direction < 0 else "lowest first"
                else:
                    state = "earliest first" if direction > 0 else "latest first"
                description = f"Sort by {name.lower()}: {state}"
                button.setAccessibleName(f"{column} — {description}")
                cycle = "highest → lowest → off" if field == "priority" else "earliest → latest → off"
                button.setToolTip(f"{description}. {shortcut} or click cycles {cycle}. Off restores manual order."
                                  + (" Undated cards go last." if field != "priority" else ""))

    def _filter_changed(self):
        self._filter_timer.stop()
        self._update_unsaved_filter_indicator()
        config.save_task_board_filter(self.filter_edit.text())
        self.refresh()

    def closeEvent(self, event):
        self._clear_done_feedback()
        self._filter_timer.stop()
        config.save_task_board_show_done(self.show_done.isChecked())
        config.save_task_board_filter(self.filter_edit.text())
        config.save_dialog_geometry("task_board", self.saveGeometry().toBase64().data().decode("ascii"))
        super().closeEvent(event)

    def _reload_filter_presets(self, selected_name: str | None = None):
        presets = config.load_task_board_filter_presets()
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItem("Saved filters", None)
        for name in presets:
            self.preset_combo.addItem(name, name)
        if selected_name is not None:
            index = self.preset_combo.findData(selected_name)
            self.preset_combo.setCurrentIndex(max(index, 0))
        self.preset_combo.blockSignals(False)
        name = self.preset_combo.currentData()
        self._saved_filter = presets.get(name)
        self._update_preset_controls(name)
        self._update_unsaved_filter_indicator()

    def _update_preset_controls(self, name: str | None):
        self.delete_filter_button.setEnabled(name is not None)
        self.save_filter_button.setToolTip(f"Update saved filter “{name}”" if name else "Save a new filter preset")

    def _update_unsaved_filter_indicator(self):
        self.unsaved_filter_label.setVisible(
            self._saved_filter is not None and self._current_filter() != self._saved_filter
        )

    def _current_filter(self) -> config.TaskBoardFilter:
        expression = self.filter_edit.text().strip()
        if not (self.date_preset or self.date_start or self.date_end or self._column_dates):
            return expression
        current: config.TaskBoardFilterOptions = {"text": expression}
        if self.date_preset:
            current["date_preset"] = self.date_preset
        elif self.date_start or self.date_end:
            current["start"] = self.date_start.isoformat() if self.date_start else ""
            current["end"] = self.date_end.isoformat() if self.date_end else ""
        if self._column_dates:
            current["column_dates"] = dict(self._column_dates)
        return current

    def _filter_text_changed(self, _value: str):
        self._update_unsaved_filter_indicator()
        self._filter_timer.start()

    def _preset_selected(self, _index: int):
        name = self.preset_combo.currentData()
        self._update_preset_controls(name)
        self._saved_filter = None
        self._update_unsaved_filter_indicator()
        if name is None:
            return
        saved = config.load_task_board_filter_presets().get(name)
        if saved is None:
            return
        if isinstance(saved, str):
            saved = {"text": saved}
        preset = saved.get("date_preset")
        if preset in dict(DATE_PRESETS):
            start, end = date_preset_range(preset, date.today())
        else:
            preset = None
            start, end = card_date(saved.get("start")), card_date(saved.get("end"))
            if start and end and start > end:
                start = end = None
        with QSignalBlocker(self.filter_edit):
            self.filter_edit.setText(saved.get("text", ""))
        self._column_dates = dict(saved.get("column_dates", {}))
        self._sync_column_date_buttons()
        self.set_date_filter(start, end, preset)
        self._saved_filter = self._current_filter()

    def save_filter_preset(self):
        current_filter = self._current_filter()
        if not current_filter:
            QMessageBox.information(self, "Save filter", "Enter a filter before saving it.")
            return
        name = self.preset_combo.currentData()
        creating = name is None
        if creating:
            name, accepted = QInputDialog.getText(self, "Save filter", "Preset name:")
            name = name.strip()
            if not accepted or not name:
                return
        presets = config.load_task_board_filter_presets()
        if creating:
            existing = next((key for key in presets if key.casefold() == name.casefold()), None)
            if existing is not None:
                if QMessageBox.question(self, "Replace preset", f"Replace saved filter ‘{existing}’?") != QMessageBox.Yes:
                    return
                del presets[existing]
        presets[name] = current_filter
        config.save_task_board_filter_presets(presets)
        self._reload_filter_presets(name)
        self._filter_changed()

    def delete_filter_preset(self):
        name = self.preset_combo.currentData()
        if name is None:
            return
        presets = config.load_task_board_filter_presets()
        presets.pop(name, None)
        config.save_task_board_filter_presets(presets)
        self._reload_filter_presets()

    def _sync_appearance(self, *, force=False):
        accent = config.load_vault_accent_color()
        family = config.load_application_font()
        size = config.load_application_font_size()
        signature = (config.load_effective_theme_preference(), accent, family, size)
        changed = signature != self._appearance_signature
        if changed:
            reload_theme()
        if changed or force:
            app = QApplication.instance()
            apply_qt_palette(app)
            # The detached process bypasses the main window's font setup.
            # Apply the same preferences before constructing the shared editor.
            font = app.font()
            if family:
                font.setFamily(family)
            if size is not None:
                font.setPointSize(max(6, size))
            app.setFont(font)
            self.setPalette(app.palette())
            if hasattr(self, "date_filter_button"):
                self._update_date_filter_icon()
                self._update_fullscreen_button()
                self._sync_column_date_buttons()
            self._vault_accent_color = accent
            self._appearance_signature = signature
            if hasattr(self, "lists"):
                self._apply_card_font_size()

    def _poll(self):
        self._sync_appearance()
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
        source_focused = {cards.lane for cards in self.lists if cards._source_focused}
        selected = {item.data(Qt.UserRole)["board_key"] for task_list in self.lists
                    for item in task_list.selectedItems() if item.data(Qt.UserRole)}
        focused = next((task_list.lane for task_list in self.lists if task_list.hasFocus()), None)
        current = {task_list.lane: task_list.currentItem().data(Qt.UserRole)["board_key"]
                   for task_list in self.lists if task_list.currentItem() is not None
                   and task_list.currentItem().data(Qt.UserRole)}
        self._refreshing = True
        query, tags = parse_filter(self.filter_edit.text())
        # The index preserves tag spelling; compare case-insensitively so a
        # filter behaves the same way as the Tasks search box.
        show_done = self.show_done.isChecked()
        # Do not retain a second copy of completed tasks in the shared cache.
        rows = config.fetch_tasks(include_done=show_done, use_cache=False)
        add_task_hierarchy(rows, source_loader=lambda path: files.read_file(self.vault_root, path, create_missing=False))
        occurrences: dict[tuple[str, str], int] = {}
        keys_by_id: dict[str, str] = {}
        # Open-card identities stay stable when the Done column is toggled.
        for task in sorted(rows, key=lambda task: task["status"] == "done"):
            identity = (task["path"], task["text"])
            ordinal = occurrences.get(identity, 0)
            occurrences[identity] = ordinal + 1
            task["board_key"] = order_key(*identity, ordinal)
            keys_by_id[task["id"]] = task["board_key"]
        all_keys = set(keys_by_id.values())
        # A board saved by the first v1 build used path:line task IDs. Read it
        # once and migrate matching cards to line-independent keys.
        migrated = [keys_by_id.get(key, key) for key in self._order_keys]
        # Hidden completed cards still have saved positions, without loading them.
        current_order = list(dict.fromkeys(key for key in migrated if not show_done or key in all_keys))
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
        columns: list[list[dict]] = [[] for _ in self.lists]
        required_tags = set(tags)
        for task in rows:
            if not self._matches_date(task):
                continue
            if not required_tags.issubset({str(tag).casefold() for tag in task.get("tags", [])}):
                continue
            if query and query not in str(task["text"]).casefold():
                continue
            try:
                line = self._source_line(task)
            except (OSError, ValueError, files.FileAccessError):
                continue
            lane = stage_for_task(task, line, self.stages)
            field = self._column_dates.get(self._column_keys[lane])
            if field and not self._matches_date(task, field):
                continue
            self.tasks[task["id"]] = task
            self._task_lanes[task["id"]] = lane
            columns[lane].append(task)
        for lane, (task_list, tasks_in_lane) in enumerate(zip(self.lists, columns)):
            key = self._column_keys[lane]
            field, direction = self._column_sorts.get(key, (None, 0))
            if field in ("start", "due"):
                def date_key(task):
                    target = task_date(task, field)
                    return (target is None, direction * target.toordinal() if target else 0)
                tasks_in_lane.sort(key=date_key)
            elif field == "priority":
                tasks_in_lane.sort(key=lambda task: int(task.get("priority") or 0), reverse=direction < 0)
            for task in tasks_in_lane:
                page_name = path_to_colon(task["path"])
                item = QListWidgetItem(task["text"])
                item.setData(Qt.UserRole, task)
                tooltip = f"{page_name} · line {task['line']}"
                if task.get("ancestors"):
                    tooltip += "\nParent: " + " › ".join(parent["text"] for parent in task["ancestors"])
                if task.get("open_subtasks"):
                    tooltip += f"\n{task['open_subtasks']} open subtasks"
                item.setToolTip(tooltip)
                item.setSizeHint(task_list.card_size(task))
                task_list.addItem(item)
                if task["board_key"] in selected:
                    item.setSelected(True)
                if task["board_key"] == current.get(lane):
                    task_list.setCurrentItem(item, QItemSelectionModel.NoUpdate)
            if lane in source_focused and task_list.currentItem() is not None:
                task_list._source_focused = True
        self._refreshing = False
        if focused is not None:
            self.lists[focused].setFocus()
        for heading, tasks_in_lane in zip(self.headers, columns):
            label = heading.text().split(" (")[0]
            heading.setText(f"{label} ({len(tasks_in_lane)})")
        self._last_revision = config.get_task_index_version()
        self.statusBar().showMessage(f"{len(self.tasks)} tasks · {self.vault_root.name}")

    def move_task(self, task_id: str, lane: int, position: int | None = None):
        return self.move_tasks([task_id], lane, position)

    def _clear_done_feedback(self):
        if self._done_feedback is not None:
            self._done_feedback.finish()

    def complete_from_keyboard(self, task_ids, source):
        if not task_ids or any(task_id not in self.tasks for task_id in task_ids):
            return
        pixmap, position = None, None
        candidates = [source.currentItem(), *source.selectedItems()]
        for item in candidates:
            if item is None or not item.data(Qt.UserRole) or item.data(Qt.UserRole)["id"] not in task_ids:
                continue
            rect = source.visualItemRect(item).intersected(source.viewport().rect())
            if not rect.isEmpty():
                pixmap = source.viewport().grab(rect)
                position = self.scroll.viewport().mapFromGlobal(source.viewport().mapToGlobal(rect.topLeft()))
                break
        text = str(self.tasks[task_ids[0]]["text"]) if len(task_ids) == 1 else "Selected cards completed"
        if not self.move_tasks(task_ids, len(self.lists) - 1):
            return
        self._clear_done_feedback()
        feedback = self._done_feedback = TaskDoneFeedback(self.scroll.viewport(), count=len(task_ids), text=text,
                                                          pixmap=pixmap, source_position=position)
        def finished():
            if self._done_feedback is feedback:
                self._done_feedback = None
        feedback.finished.connect(finished)
        feedback.start()
        self.statusBar().showMessage("Moved to Done" if len(task_ids) == 1 else f"Moved {len(task_ids)} tasks to Done", 4000)

    def move_tasks(self, task_ids: list[str], lane: int, position: int | None = None):
        if not isinstance(task_ids, list) or not task_ids or not all(isinstance(value, str) for value in task_ids):
            return False
        task_ids = list(dict.fromkeys(task_ids))
        if not 0 <= lane < len(self.lists) or any(task_id not in self.tasks for task_id in task_ids):
            self.refresh()
            return False
        tasks = [self.tasks[task_id] for task_id in task_ids]
        focused_lane = next((cards.lane for cards in self.lists if cards.hasFocus()), self._task_lanes[task_ids[0]])
        focused_row = self.lists[focused_lane].currentRow()
        keys = [task["board_key"] for task in tasks]
        moving = set(keys)
        target_keys = [self.lists[lane].item(row).data(Qt.UserRole)["board_key"]
                       for row in range(self.lists[lane].count()) if self.lists[lane].item(row).data(Qt.UserRole)]
        if position is None:
            position = len(target_keys)
        position = max(0, min(position, len(target_keys)))
        position -= sum(key in moving for key in target_keys[:position])
        neighbors = [key for key in target_keys if key not in moving]
        before_order = list(self._order_keys)
        next_order = [key for key in before_order if key not in moving]
        if position < len(neighbors):
            insertion = next_order.index(neighbors[position])
        elif neighbors:
            insertion = next_order.index(neighbors[-1]) + 1
        else:
            insertion = len(next_order)
        next_order[insertion:insertion] = keys
        receipt = {"before": {}, "after": {}}
        try:
            # Validate every card before writing; multiple cards in one page
            # retain their line numbers because a lane move rewrites one line.
            changes = [(task, self._source_line(task)) for task in tasks if self._task_lanes[task["id"]] != lane]
            for task, line in changes:
                result = mutate_task(self.vault_root,
                    TaskMutationTarget(task["path"], task["line"], task["text"], task["status"]),
                    status="done" if lane == len(self.stages)+1 else "todo",
                    tags=moved_tags(line, self.stages, lane))
                if result.get("removed_stale"):
                    raise TaskConflictError("A selected task changed in its source page. Refresh the board.")
                for path, content in result["before"].items():
                    receipt["before"].setdefault(path, content)
                receipt["after"].update(result["after"])
            if next_order != before_order or changes:
                config.save_task_board_order(next_order)
                self._order_keys = next_order
                self.refresh()
                label = self.headers[lane].text().rsplit(" (", 1)[0]
                self._record_board_edit(receipt, f"Move {len(tasks)} task(s) to {label}", before_order)
                self._refreshing = True
                for task_list in self.lists:
                    task_list.clearSelection()
                for row in range(self.lists[lane].count()):
                    item = self.lists[lane].item(row)
                    if item.data(Qt.UserRole)["board_key"] in moving:
                        item.setSelected(True)
                        self.lists[lane].setCurrentItem(item, QItemSelectionModel.NoUpdate)
                self._refreshing = False
                target = self.lists[focused_lane] if self.lists[lane].isHidden() else self.lists[lane]
                target.setFocus()
                if self.lists[lane].isHidden() and target.count():
                    target.setCurrentRow(max(0, min(focused_row, target.count() - 1)), QItemSelectionModel.ClearAndSelect)
                return True
            return False
        except (OSError, ValueError, files.FileAccessError) as exc:
            if receipt["before"]:
                try:
                    undo_file_mutation(self.vault_root, receipt)
                except (OSError, ValueError, files.FileAccessError) as rollback_error:
                    exc = TaskConflictError(f"{exc}\nCould not restore the partial move: {rollback_error}")
            self.refresh()
            QMessageBox.warning(self, "Could not move tasks", str(exc))
            return False

    def _sync_history_actions(self):
        undo, redo = self._history.pending(), self._history.pending(redo=True)
        self.undo_button.setEnabled(undo is not None)
        self.redo_button.setEnabled(redo is not None)
        self.undo_button.setToolTip(shortcut_hint(f"Undo: {undo.description}" if undo else "Undo (Ctrl+Z / u)"))
        self.redo_button.setToolTip(shortcut_hint(f"Redo: {redo.description}" if redo else "Redo (Ctrl+Y / y)"))
        # Keep the previous single-action attributes available to integrations.
        self._undo_receipt = undo.receipt if undo and undo.receipt.get("before") else None
        self._undo_order = undo.order_before if undo else None
        dialog = getattr(self, "_task_history_dialog", None)
        if dialog is not None:
            dialog.update_history(self._history)

    def _record_board_edit(self, receipt, description, before_order):
        if receipt.get("removed_stale") or (receipt.get("before") == receipt.get("after")
                                            and before_order == self._order_keys):
            return
        self._history.record(BoardTaskEdit(description, list(receipt.get("after") or {}), receipt=receipt,
                                           order_before=list(before_order), order_after=list(self._order_keys)))
        self._sync_history_actions()

    def _handle_history_key(self, event):
        action = board_history_action(event)
        if action is None:
            return False
        if not event.isAutoRepeat():
            if action == "history":
                self.show_history()
            else:
                self._navigate_board_history(redo=action == "redo")
        event.accept()
        return True

    def _add_history_menu(self, menu):
        menu.addSeparator()
        undo = menu.addAction(shortcut_hint("Undo Last Change (Ctrl+Z / u)"), self.undo_move)
        redo = menu.addAction(shortcut_hint("Redo Last Change (Ctrl+Y / y)"), self.redo_move)
        undo.setEnabled(self._history.pending() is not None)
        redo.setEnabled(self._history.pending(redo=True) is not None)
        menu.addAction("Task Edit History (Shift+H)", self.show_history)

    def show_history(self):
        show_task_history(self, self._history, scope="this board session", title="Task Board History")

    def undo_move(self):
        self._navigate_board_history()

    def redo_move(self):
        self._navigate_board_history(redo=True)

    def _navigate_board_history(self, *, redo=False):
        entry = self._history.pending(redo)
        if entry is None:
            return
        action = "redo" if redo else "undo"
        self._clear_done_feedback()
        try:
            if entry.receipt.get("before"):
                receipt = reverse_file_mutation(entry.receipt) if redo else entry.receipt
                undo_file_mutation(self.vault_root, receipt)
            self._order_keys = list(entry.order_after if redo else entry.order_before)
            config.save_task_board_order(self._order_keys)
            self._history.moved(redo)
            self._sync_history_actions()
            self.refresh()
            self.statusBar().showMessage(f"{'Redone' if redo else 'Undone'}: {entry.description}", 4000)
        except (OSError, ValueError, files.FileAccessError) as exc:
            QMessageBox.warning(self, f"Could not {action} task change", str(exc))

    def task_command(self, task: dict, command: str):
        if command == "history":
            self.show_history()
            return
        if command in ("undo", "redo"):
            self._navigate_board_history(redo=command == "redo")
            return
        if command in ("edit", "new_note", "due", "start", "tags"):
            self.edit_task(task, focus_field={"edit": "text"}.get(command, command))
            return
        if command == "delete" and QMessageBox.question(self, "Delete task", "Delete this task?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        changes = {"complete": {"status": "done"}, "reopen": {"status": "todo"},
                   "remove_indicators": {"remove_indicators": True}, "delete": {"delete": True}}.get(command)
        if changes is None:
            return
        try:
            before_order = list(self._order_keys)
            result = mutate_task(self.vault_root,
                TaskMutationTarget(task["path"], task["line"], task["text"], task["status"]), **changes)
            self.refresh()
            self._record_board_edit(result, f"{command.replace('_', ' ').capitalize()} · {task['text']}", before_order)
        except (OSError, ValueError, files.FileAccessError) as exc:
            QMessageBox.warning(self, "Could not edit task", str(exc))

    def new_task(self, lane: int):
        if not 0 <= lane < len(self.lists):
            return
        self._sync_appearance(force=True)
        stage_names = {tag.lstrip("@").casefold() for tag in self.stages}
        tags = [tag for tag in own_tags(self.filter_edit.text()) if tag.casefold() not in stage_names]
        if 1 <= lane <= len(self.stages):
            tags.append(self.stages[lane - 1].lstrip("@"))
        before_order = list(self._order_keys)
        result = open_new_task_dialog(self, root=self.vault_root, tags=tags,
            status="done" if lane == len(self.stages) + 1 else "todo",
            vault_accent_color=self._vault_accent_color,
            known_tags=sorted({tag for tag, _count in config.fetch_task_tags()} |
                              {tag for tag, _count in config.fetch_tag_summary()}))
        if result is None:
            return
        self.refresh()
        task = result["task"]
        self._record_board_edit(result, f"New task · {task['text']}", before_order)
        path = task["path"]
        for cards in self.lists:
            for row in range(cards.count()):
                item = cards.item(row)
                if item.data(Qt.UserRole)["id"] == task["id"]:
                    cards.setCurrentItem(item, QItemSelectionModel.ClearAndSelect)
                    cards.setFocus()
                    cards.scrollToItem(item)
                    self.scroll.ensureWidgetVisible(cards)
                    self.statusBar().showMessage(f"Task created in {path_to_colon(path)}", 5000)
                    return
        self.statusBar().showMessage(
            f"Task created in {path_to_colon(path)} · hidden by the current board filters", 6000)

    def edit_task(self, task: dict, *, focus_field=None):
        self._sync_appearance(force=True)
        try:
            line = self._source_line(task)
            content = files.read_file(self.vault_root, task["path"], create_missing=False)
            notes = task_editor_notes(content,
                TaskMutationTarget(task["path"], task["line"], task["text"], task["status"]))
        except (OSError, ValueError, files.FileAccessError) as exc:
            QMessageBox.warning(self, "Task changed", str(exc))
            self.refresh()
            return
        editable = dict(task, tags=own_tags(line), notes=notes,
                        ancestors=task_ancestors_from_content(content, task))
        dialog = TaskQuickEditor(editable, self, focus_field=focus_field,
            open_page=self.go_to_page,
            vi_mode=config.load_vi_mode_enabled(),
            vault_accent_color=self._vault_accent_color,
            known_tags=sorted({tag for tag, _count in config.fetch_task_tags()} |
                              {tag for tag, _count in config.fetch_tag_summary()}))
        if not dialog.exec():
            return
        try:
            before_order = list(self._order_keys)
            values = dialog.values()
            values.pop("destination", None)
            values.pop("action", None)
            result = mutate_task(
                self.vault_root,
                TaskMutationTarget(task["path"], task["line"], task["text"], task["status"]),
                **values,
            )
            self.refresh()
            self._record_board_edit(result, f"Edit task · {values.get('text', task['text'])}", before_order)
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
            line = max(1, int(task.get("line") or 1))
            if not request_open_page(self.vault_root, page_path, line=line):
                launch_stillpoint_page(self.vault_root, page_path, line=line)
            self.statusBar().showMessage(f"Opening {path_to_colon(page_path)}", 3000)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Could not open page", str(exc))


def launch(vault_root: Path, *, filter_text: str | None = None) -> subprocess.Popen | None:
    root = vault_root.expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Vault does not exist: {root}")
    activated = (activate_running_board() if filter_text is None else
                 activate_running_board(filter_text=filter_text))
    if activated:
        return None
    command = ([sys.executable, "--task-board", str(root)] if getattr(sys, "frozen", False)
               else [sys.executable, "-m", "sp.app.ui.task_board", str(root)])
    if filter_text is not None:
        command.extend(["--filter", filter_text])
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
    parser.add_argument("--filter", default=None, help="Initial tag or text filter")
    args = parser.parse_args(argv)
    vault_root = Path(args.vault).expanduser().resolve()
    if not vault_root.is_dir():
        parser.error("Vault folder does not exist")
    configure_diagram_editor_process("kanban")
    app = QApplication([])
    configure_diagram_editor_application(app, "kanban")
    from sp.app.gui_gc import install_gui_gc
    install_gui_gc(app)
    instance = TaskBoardInstance(app)
    if not instance.claim(filter_text=args.filter):
        return 0
    app.aboutToQuit.connect(instance.close)
    config.push_active_vault_context(str(vault_root))
    window = TaskBoardWindow(vault_root, initial_filter=args.filter)
    instance.activated.connect(lambda: surface_board(window))
    instance.filterRequested.connect(window.apply_launch_filter)
    window.show()
    try:
        return app.exec()
    finally:
        instance.close()


if __name__ == "__main__":
    raise SystemExit(main())
