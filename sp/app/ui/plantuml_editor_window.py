"""Standalone PlantUML editor window with split view and rendering."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer, Signal, QSize, QMimeData, QPointF, QRect, QRectF, QUrl, QByteArray, QBuffer, QIODevice, QObject, QRegularExpression, QEvent
from PySide6.QtGui import QKeySequence, QShortcut, QPixmap, QImage, QTextCursor, QFont, QFontDatabase, QDesktopServices, QNativeGestureEvent, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QPlainTextEdit,
    QLabel,
    QFrame,
    QScrollArea,
    QSplitter,
    QToolButton,
    QMenu,
    QApplication,
    QMessageBox,
    QFileDialog,
    QComboBox,
    QLineEdit,
    QPlainTextDocumentLayout,
    QDialog,
    QPushButton,
    QTextEdit,
)
from PySide6.QtGui import QPainter, QPen, QColor, QTextFormat
from sp.app.ui.save_changes_dialog import SaveChangesDialog
from .diagram_editor_search import DiagramEditorSearch

from sp.app.plantuml_renderer import PlantUMLRenderer, RenderResult
from .ai_chat_panel import ApiWorker, ServerManager
from sp.app import config
from sp.logging_flags import log_enabled
from .theme import apply_menu_theme, theme_color, theme_value
from .screen_positioning import fit_window_to_available_screen, popup_available_geometry
from .keyboard_shortcuts import is_vi_navigation_chord, shortcut_hint
from .canvas_navigation import wheel_action
from .diagram_recovery import load_recovery, remove_recovery, write_recovery
from .merge_conflict_dialog import MergeConflictDialog
from .diagram_file_save import read_diagram_revision, save_diagram_source

_LOGGING = log_enabled("diagrams")


def diagram_code_font(configured_family: str | None, point_size: int) -> QFont:
    """Return a crisp coding font while honoring an explicit preference."""
    if configured_family:
        font = QFont(configured_family)
    else:
        available = set(QFontDatabase.families())
        family = next(
            (
                candidate
                for candidate in (
                    "JetBrains Mono",
                    "Hack",
                    "Cascadia Code",
                    "SF Mono",
                    "Menlo",
                    "Consolas",
                    "DejaVu Sans Mono",
                    "Liberation Mono",
                )
                if candidate in available
            ),
            "",
        )
        font = (
            QFont(family)
            if family
            else QFontDatabase.systemFont(QFontDatabase.FixedFont)
        )
    font.setPointSize(max(6, int(point_size)))
    font.setFixedPitch(True)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setWeight(QFont.Weight.Medium)
    font.setKerning(False)
    return font


class DiagramSyntaxHighlighter(QSyntaxHighlighter):
    """Small, fast highlighter for the two diagram source languages."""

    def __init__(self, document, language: str, theme_prefix: str) -> None:
        super().__init__(document)
        self.language = language
        bg = theme_color(f"{theme_prefix}.editor.bg", "#10151c")
        light = bg.lightness() >= 128
        defaults = (
            {
                "keyword": "#075985",
                "directive": "#9d174d",
                "string": "#92400e",
                "comment": "#64748b",
                "operator": "#6d28d9",
            }
            if light
            else {
                "keyword": "#7dd3fc",
                "directive": "#f472b6",
                "string": "#facc15",
                "comment": "#718096",
                "operator": "#c4b5fd",
            }
        )
        self.formats = {}
        for name, default in defaults.items():
            char_format = QTextCharFormat()
            char_format.setForeground(
                theme_color(f"{theme_prefix}.editor.syntax_{name}", default)
            )
            if name in {"keyword", "directive"}:
                char_format.setFontWeight(QFont.Weight.DemiBold)
            if name == "comment":
                char_format.setFontItalic(True)
            self.formats[name] = char_format
        self.rules = self._rules(language)

    def _rules(self, language: str):
        if language == "plantuml":
            keywords = (
                "actor|participant|boundary|control|entity|database|collections|queue|"
                "class|interface|enum|annotation|component|node|cloud|rectangle|package|"
                "frame|folder|alt|else|end|loop|opt|group|note|legend|title|caption|"
                "header|footer|skinparam|left|right|top|bottom|if|then|elseif|endif|"
                "start|stop|while|endwhile|repeat|fork|split"
            )
            comment = r"(?:^|\s)'[^\n]*$"
            directive = r"@[A-Za-z][A-Za-z0-9_]*"
        else:
            keywords = (
                "flowchart|graph|sequenceDiagram|classDiagram|stateDiagram-v2|erDiagram|"
                "journey|gantt|pie|mindmap|timeline|gitGraph|quadrantChart|xychart-beta|"
                "block-beta|architecture-beta|packet-beta|kanban|radar-beta|eventModel|"
                "treemap-beta|venn|ishikawa|wardley|treeview|subgraph|end|participant|"
                "actor|autonumber|title|section|classDef|style|linkStyle|note|loop|alt|"
                "else|opt|par|and|critical|break"
            )
            comment = r"%%(?!\{)[^\n]*$"
            directive = r"%%\{.*\}%%"
        return (
            (QRegularExpression(rf"\b(?:{keywords})\b"), self.formats["keyword"]),
            (QRegularExpression(directive), self.formats["directive"]),
            (QRegularExpression(r'"(?:[^"\\]|\\.)*"'), self.formats["string"]),
            (QRegularExpression(r"<?[-.=ox*]+(?:\|[^|]*\|)?[-.=ox*>]+"), self.formats["operator"]),
            (QRegularExpression(comment), self.formats["comment"]),
        )

    def highlightBlock(self, text: str) -> None:  # type: ignore[override]
        for expression, char_format in self.rules:
            iterator = expression.globalMatch(text)
            while iterator.hasNext():
                match = iterator.next()
                self.setFormat(match.capturedStart(), match.capturedLength(), char_format)


def style_diagram_code_editor(
    editor: "PlainTextEditWithLineNumbers", theme_prefix: str, language: str
) -> None:
    """Apply the shared code-workbench treatment to a diagram editor."""
    background = theme_color(f"{theme_prefix}.editor.bg", "#10151c")
    text = theme_color(f"{theme_prefix}.editor.text", "#d7e0ea")
    border = theme_color(f"{theme_prefix}.editor.border", "#283442")
    accent = theme_color("ui.chrome.accent", "#4f8f8b")
    editor.setObjectName("diagramSourceEditor")
    editor.set_diagram_theme_prefix(theme_prefix)
    editor.setCursorWidth(2)
    if hasattr(editor, "_default_cursor_width"):
        editor._default_cursor_width = 2
        editor._apply_cursor_style()
    editor.setStyleSheet(
        "QPlainTextEdit#diagramSourceEditor {"
        f"background-color: {background.name()}; color: {text.name()};"
        f"border: 1px solid {border.name()}; border-left: 3px solid {accent.name()};"
        "padding: 10px 10px 10px 8px;"
        f"selection-background-color: {theme_value(f'{theme_prefix}.editor.selection_bg', '#264f78')};"
        f"selection-color: {theme_value(f'{theme_prefix}.editor.selection_text', '#ffffff')};"
        "}"
    )
    editor.setTabStopDistance(editor.fontMetrics().horizontalAdvance(" ") * 2)
    editor._diagram_syntax_highlighter = DiagramSyntaxHighlighter(
        editor.document(), language, theme_prefix
    )


class BackgroundRenderNotifier(QObject):
    """Thread-safe notifier used to return render results to the UI thread."""

    finished = Signal(int, object, object)


class LineNumberArea(QWidget):
    """Line number area for editor."""
    
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self):
        return QSize(self.editor.lineNumberAreaWidth(), 0)

    def paintEvent(self, event):
        painter = QPainter(self)
        prefix = self.editor.diagram_theme_prefix()
        editor_bg = theme_color(f"{prefix}.editor.bg", "#10151c")
        gutter_default = editor_bg.darker(118) if editor_bg.lightness() < 128 else editor_bg.darker(104)
        painter.fillRect(
            event.rect(),
            theme_color(f"{prefix}.line_number.bg", gutter_default),
        )
        
        block = self.editor.firstVisibleBlock()
        blockNumber = block.blockNumber()
        top = self.editor.blockBoundingGeometry(block).translated(self.editor.contentOffset()).top()
        bottom = top + self.editor.blockBoundingRect(block).height()
        
        normal_pen = theme_color(f"{prefix}.line_number.text", "#718096")
        active_pen = theme_color(
            f"{prefix}.line_number.active_text",
            theme_color("ui.chrome.accent", "#7fd4a7"),
        )
        current_block = self.editor.textCursor().blockNumber()
        normal_font = painter.font()
        active_font = QFont(normal_font)
        active_font.setWeight(QFont.Weight.DemiBold)
        
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                lineNum = blockNumber + 1
                painter.setPen(active_pen if blockNumber == current_block else normal_pen)
                painter.setFont(active_font if blockNumber == current_block else normal_font)
                painter.drawText(5, int(top), self.editor.lineNumberAreaWidth() - 10, 
                                int(self.editor.blockBoundingRect(block).height()),
                                Qt.AlignRight, str(lineNum))
            block = block.next()
            top = bottom
            bottom = top + self.editor.blockBoundingRect(block).height()
            blockNumber += 1
        painter.setPen(theme_color(f"{prefix}.line_number.border", "#26313d"))
        painter.drawLine(self.width() - 1, event.rect().top(), self.width() - 1, event.rect().bottom())


class PlainTextEditWithLineNumbers(QPlainTextEdit):
    """PlainTextEdit with integrated line number area."""

    zoomRequested = Signal(int)
    _CURRENT_LINE_EXTRA_KEY = int(QTextFormat.UserProperty) + 4099
    
    def __init__(self):
        super().__init__()
        self.line_number_area = LineNumberArea(self)
        self.blockCountChanged.connect(self._update_line_number_area_width)
        self.updateRequest.connect(self._update_line_numbers)
        self._update_line_number_area_width(0)
        self._wheel_zoom_accumulator = 0.0
        self._diagram_theme_prefix = "plantuml_editor"
        self.cursorPositionChanged.connect(self._highlight_current_line)

    def set_diagram_theme_prefix(self, prefix: str) -> None:
        self._diagram_theme_prefix = str(prefix or "plantuml_editor")
        self._highlight_current_line()
        self.line_number_area.update()

    def diagram_theme_prefix(self) -> str:
        return self._diagram_theme_prefix

    def _highlight_current_line(self) -> None:
        selections = [
            selection
            for selection in self.extraSelections()
            if selection.format.property(self._CURRENT_LINE_EXTRA_KEY) is None
        ]
        if not self.isReadOnly() and not getattr(self, "_vi_mode_active", False):
            editor_background = theme_color(
                f"{self._diagram_theme_prefix}.editor.bg", "#10151c"
            )
            default_current_line = (
                editor_background.lighter(122)
                if editor_background.lightness() < 128
                else editor_background.darker(104)
            )
            background = theme_color(
                f"{self._diagram_theme_prefix}.editor.current_line_bg",
                default_current_line,
            )
            selection = QTextEdit.ExtraSelection()
            selection.cursor = self.textCursor()
            selection.cursor.clearSelection()
            selection.format.setBackground(background)
            selection.format.setProperty(QTextFormat.FullWidthSelection, True)
            selection.format.setProperty(self._CURRENT_LINE_EXTRA_KEY, True)
            selections.append(selection)
        self.setExtraSelections(selections)
        self.line_number_area.update()

    def lineNumberAreaWidth(self):
        digits = max(3, len(str(max(1, self.blockCount()))))
        space = 3 + self.fontMetrics().horizontalAdvance('9') * digits
        return space

    def _update_line_number_area_width(self, _):
        self.setViewportMargins(self.lineNumberAreaWidth(), 0, 0, 0)

    def _update_line_numbers(self, rect, dy):
        if dy:
            self.line_number_area.scroll(0, dy)
        else:
            self.line_number_area.update(0, rect.y(), self.line_number_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_line_number_area_width(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cr = self.contentsRect()
        self.line_number_area.setGeometry(QRect(cr.left(), cr.top(), self.lineNumberAreaWidth(), cr.height()))

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and hasattr(self, "line_number_area"):
            self.line_number_area.setFont(self.font())
            self._update_line_number_area_width(0)
            self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 2)
            self.line_number_area.update()

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        """Use primary-modifier wheel/trackpad gestures to resize source text."""
        if event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            action = wheel_action(event)
            if action.is_zoom:
                self._wheel_zoom_accumulator += action.zoom_steps
                while abs(self._wheel_zoom_accumulator) >= 1.0:
                    direction = 1 if self._wheel_zoom_accumulator > 0 else -1
                    self.zoomRequested.emit(direction)
                    self._wheel_zoom_accumulator -= direction
                event.accept()
                return
        super().wheelEvent(event)

    def createStandardContextMenu(self, *args, **kwargs):  # type: ignore[override]
        menu = super().createStandardContextMenu(*args, **kwargs)
        try:
            apply_menu_theme(menu, self)
        except Exception:
            pass
        return menu


class ViPlainTextEdit(PlainTextEditWithLineNumbers):
    """PlainTextEdit with a lightweight vi-style navigation mode."""

    viInsertModeChanged = Signal(bool)
    findBarRequested = Signal(bool, bool, str)
    searchRepeatRequested = Signal(bool)
    searchWordRequested = Signal(bool)
    fullScreenRequested = Signal()
    _VI_BLOCK_EXTRA_KEY = int(QTextFormat.UserProperty) + 4100
    _VI_LINE_EXTRA_KEY = int(QTextFormat.UserProperty) + 4101

    def __init__(self):
        super().__init__()
        self._vi_feature_enabled: bool = False
        self._vi_mode_active: bool = False
        self._vi_insert_mode: bool = False
        self._vi_cursor_style: str = "line"
        self._pending_d: bool = False
        self._pending_y: bool = False
        self._pending_g: bool = False
        self._vi_clipboard: str = ""
        width = max(1, self.cursorWidth())
        self._default_cursor_width: int = width
        try:
            self._vi_block_cursor_width: int = max(2, self.fontMetrics().horizontalAdvance("M"))
        except Exception:
            self._vi_block_cursor_width = 8
        self._auto_indent_enabled: bool = True
        self.cursorPositionChanged.connect(self._update_vi_cursor_highlight)
        self.textChanged.connect(self._update_vi_cursor_highlight)

    def set_vi_mode_enabled(self, enabled: bool) -> None:
        self._vi_feature_enabled = bool(enabled)
        self._pending_d = False
        self._pending_y = False
        self._pending_g = False
        if self._vi_feature_enabled:
            self._enter_vi_navigation_mode(force_emit=True)
        else:
            self._vi_insert_mode = False
            self._vi_mode_active = False
            self._highlight_current_line()
            self._apply_cursor_style()
            self._update_vi_cursor_highlight()
            self.viInsertModeChanged.emit(False)

    def set_vi_cursor_style(self, style: str) -> None:
        normalized = str(style or "").strip().lower()
        if normalized not in {"block", "line"}:
            normalized = "line"
        self._vi_cursor_style = normalized
        self._apply_cursor_style()
        self._update_vi_cursor_highlight()

    def set_vi_block_cursor_enabled(self, enabled: bool) -> None:
        self.set_vi_cursor_style("block" if enabled else "line")

    def _apply_cursor_style(self) -> None:
        if self._vi_feature_enabled and self._vi_mode_active and self._vi_cursor_style == "block":
            self._vi_block_cursor_width = max(2, self.fontMetrics().horizontalAdvance("M"))
            self.setCursorWidth(self._vi_block_cursor_width)
        else:
            self.setCursorWidth(self._default_cursor_width)

    def _enter_vi_navigation_mode(self, force_emit: bool = False) -> None:
        if not self._vi_feature_enabled:
            return
        emit_needed = force_emit or self._vi_insert_mode
        self._vi_mode_active = True
        self._vi_insert_mode = False
        self._pending_d = False
        self._pending_y = False
        self._pending_g = False
        self._apply_cursor_style()
        self._highlight_current_line()
        self._update_vi_cursor_highlight()
        if emit_needed:
            self.viInsertModeChanged.emit(False)

    def _enter_vi_insert_mode(self) -> None:
        if not self._vi_feature_enabled:
            return
        self._vi_mode_active = False
        self._vi_insert_mode = True
        self._pending_d = False
        self._pending_y = False
        self._pending_g = False
        self._apply_cursor_style()
        self._highlight_current_line()
        self._update_vi_cursor_highlight()
        self.viInsertModeChanged.emit(True)

    def _update_vi_cursor_highlight(self) -> None:
        """Draw the active vi navigation cursor using either block or line treatment."""
        existing = [
            s for s in self.extraSelections()
            if s.format.property(self._VI_LINE_EXTRA_KEY) is None
            and s.format.property(self._VI_BLOCK_EXTRA_KEY) is None
        ]
        if not self._vi_feature_enabled or not self._vi_mode_active:
            self.setExtraSelections(existing)
            self.viewport().update()
            return
        cursor = self.textCursor()
        if cursor.hasSelection():
            self.setExtraSelections(existing)
            self.viewport().update()
            return
        bg, fg = self._vi_cursor_colors()
        extra = QTextEdit.ExtraSelection()
        if self._vi_cursor_style == "block":
            block_cursor = QTextCursor(cursor)
            if not block_cursor.atEnd():
                block_cursor.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor)
            extra.cursor = block_cursor
            extra.format.setBackground(bg)
            extra.format.setForeground(fg)
            extra.format.setProperty(QTextFormat.FullWidthSelection, False)
            extra.format.setProperty(self._VI_BLOCK_EXTRA_KEY, True)
            existing.append(extra)
        self.setExtraSelections(existing)
        self.viewport().update()

    def _vi_line_outline_rect(self) -> QRect:
        if (not self._vi_mode_active or self._vi_cursor_style != "line"
                or self.document().isEmpty() or self.textCursor().hasSelection()):
            return QRect()
        row = self.cursorRect()
        return QRect(1, row.top(), max(0, self.viewport().width() - 2), row.height())

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.FontChange and hasattr(self, "_default_cursor_width"):
            self._apply_cursor_style()
            self._update_vi_cursor_highlight()

    def paintEvent(self, event):
        super().paintEvent(event)
        outline = self._vi_line_outline_rect()
        if not outline.isEmpty():
            painter = QPainter(self.viewport())
            painter.setPen(QPen(self._vi_cursor_colors()[0], 1.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(QRectF(outline).adjusted(0.5, 0.5, -0.5, -0.5))
            painter.end()

    def _vi_cursor_colors(self) -> tuple[QColor, QColor]:
        accent_value = config.load_vault_accent_color() or theme_color("vi_navigation_line.bg", "#2a3950").name()
        accent = QColor(accent_value)
        if not accent.isValid():
            accent = QColor("#2a3950")
        luminance = (0.299 * accent.red()) + (0.587 * accent.green()) + (0.114 * accent.blue())
        foreground = QColor("#111111" if luminance >= 160 else "#ffffff")
        return accent, foreground

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        key = event.key()
        mods = event.modifiers()

        # Handle Enter key for auto-indentation (works in both vi and normal mode)
        if key in (Qt.Key_Return, Qt.Key_Enter) and self._auto_indent_enabled:
            cursor = self.textCursor()
            block = cursor.block()
            # Extract leading whitespace from current line
            line_text = block.text()
            indent = line_text[:len(line_text) - len(line_text.lstrip(" \t"))]
            # Insert newline + indent
            cursor.beginEditBlock()
            cursor.insertText("\n" + indent)
            cursor.endEditBlock()
            self.setTextCursor(cursor)
            event.accept()
            return

        if not self._vi_feature_enabled:
            return super().keyPressEvent(event)

        # Platform vi chord + J/K -> Page Down / Page Up
        if is_vi_navigation_chord(mods) and key in (Qt.Key_J, Qt.Key_K):
            bar = self.verticalScrollBar()
            step = max(1, bar.pageStep())
            bar.setValue(bar.value() + (step if key == Qt.Key_J else -step))
            event.accept()
            return

        # Insert mode: exit on Esc, otherwise behave normally
        if self._vi_insert_mode:
            if key == Qt.Key_Escape and mods in (Qt.NoModifier, Qt.ShiftModifier):
                event.accept()
                self._enter_vi_navigation_mode()
                return
            self._pending_d = False
            self._pending_y = False
            self._pending_g = False
            return super().keyPressEvent(event)

        # Navigation mode
        if key == Qt.Key_F and mods == Qt.ShiftModifier:
            self._pending_d = self._pending_y = self._pending_g = False
            if not event.isAutoRepeat():
                self.fullScreenRequested.emit()
            event.accept()
            return
        if mods & Qt.ControlModifier:
            if mods == Qt.ControlModifier and key == Qt.Key_R:
                self.redo()
                event.accept()
                return
            # Pass through other Ctrl shortcuts (copy/paste, etc.)
            self._pending_d = False
            self._pending_y = False
            self._pending_g = False
            return super().keyPressEvent(event)

        # g + g -> start of document
        if key in (Qt.Key_Slash, Qt.Key_Question, Qt.Key_Asterisk, Qt.Key_NumberSign) or (key == Qt.Key_N and not mods):
            self._pending_d = self._pending_y = self._pending_g = False
            if key in (Qt.Key_Slash, Qt.Key_Question):
                seed = self.textCursor().selectedText().replace("\u2029", "\n")
                self.findBarRequested.emit(False, key == Qt.Key_Question, seed)
            elif key == Qt.Key_N:
                self.searchRepeatRequested.emit(False)
            else:
                self.searchWordRequested.emit(key == Qt.Key_NumberSign)
            event.accept()
            return

        if key == Qt.Key_G and self._pending_g:
            self._pending_g = False
            self._move_cursor(QTextCursor.Start)
            event.accept()
            return
        if key == Qt.Key_G and (mods & Qt.ShiftModifier):
            self._pending_g = False
            self._move_cursor(QTextCursor.End)
            event.accept()
            return
        if key == Qt.Key_G:
            self._pending_g = True
            event.accept()
            return
        self._pending_g = False

        # dd / yy combos, or delete selection if one exists
        if key == Qt.Key_D:
            cursor = self.textCursor()
            if cursor.hasSelection():
                event.accept()
                self._pending_d = False
                self._pending_y = False
                self._pending_g = False
                self._cut_selection()
                return
            if self._pending_d:
                self._pending_d = False
                self._delete_current_line()
            else:
                self._pending_d = True
            event.accept()
            return
        if key == Qt.Key_Y:
            if self._pending_y:
                self._pending_y = False
                self._yank_current_line()
            else:
                self._pending_y = True
            event.accept()
            return
        self._pending_d = False
        self._pending_y = False

        if key == Qt.Key_Escape:
            cursor = self.textCursor()
            cursor.movePosition(QTextCursor.StartOfBlock)
            self.setTextCursor(cursor)
            self.ensureCursorVisible()
            event.accept()
            return
        if key == Qt.Key_I:
            event.accept()
            self._enter_vi_insert_mode()
            return
        if key == Qt.Key_A:
            event.accept()
            cursor = self.textCursor()
            if not cursor.atEnd():
                cursor.movePosition(QTextCursor.Right)
                self.setTextCursor(cursor)
            self._enter_vi_insert_mode()
            return
        if key == Qt.Key_O and (mods & Qt.ShiftModifier):
            # Shift+O comes through as Key_O with Shift modifier
            event.accept()
            self._open_line_above()
            return
        if key == Qt.Key_O:
            event.accept()
            self._open_line_below()
            return
        if key == Qt.Key_H:
            event.accept()
            self._move_cursor(QTextCursor.Left)
            return
        if key == Qt.Key_L:
            event.accept()
            self._move_cursor(QTextCursor.Right)
            return
        if key == Qt.Key_J:
            event.accept()
            self._move_cursor(QTextCursor.Down)
            return
        if key == Qt.Key_K:
            event.accept()
            self._move_cursor(QTextCursor.Up)
            return
        if key == Qt.Key_0:
            event.accept()
            self._move_cursor(QTextCursor.StartOfLine)
            return
        if key == Qt.Key_Q and not (mods & Qt.ShiftModifier):
            event.accept()
            self._move_cursor(QTextCursor.StartOfLine)
            return
        if key == Qt.Key_Dollar:
            event.accept()
            self._move_cursor(QTextCursor.EndOfLine)
            return
        if key == Qt.Key_Semicolon:
            event.accept()
            self._move_cursor(QTextCursor.EndOfLine)
            return
        if (mods & Qt.ShiftModifier) and key == Qt.Key_N:
            event.accept()
            # Select downward one line; if at last line, select to document end
            cursor = self.textCursor()
            block = cursor.block()
            if not block.isValid() or not block.next().isValid() or cursor.atEnd():
                cursor.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
                self.setTextCursor(cursor)
            else:
                cursor.movePosition(QTextCursor.Down, QTextCursor.KeepAnchor)
                self.setTextCursor(cursor)
            return
        if (mods & Qt.ShiftModifier) and key == Qt.Key_U:
            event.accept()
            # Select upward one line; if at first line, select to start
            cursor = self.textCursor()
            block = cursor.block()
            if not block.isValid() or not block.previous().isValid() or cursor.atStart():
                cursor.movePosition(QTextCursor.Start, QTextCursor.KeepAnchor)
                self.setTextCursor(cursor)
            else:
                cursor.movePosition(QTextCursor.Up, QTextCursor.KeepAnchor)
                self.setTextCursor(cursor)
            return
        if key == Qt.Key_W:
            event.accept()
            self._move_cursor(QTextCursor.WordRight)
            return
        if key == Qt.Key_B:
            event.accept()
            self._move_cursor(QTextCursor.WordLeft)
            return
        if key == Qt.Key_X:
            cursor = self.textCursor()
            event.accept()
            if cursor.hasSelection():
                self._cut_selection()
            else:
                self._delete_char()
            return
        if key == Qt.Key_P:
            event.accept()
            self._paste_after()
            return
        if key == Qt.Key_U:
            event.accept()
            self.undo()
            return

        # Allow default navigation keys (arrows, page up/down, home/end)
        if key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down, Qt.Key_PageUp, Qt.Key_PageDown, Qt.Key_Home, Qt.Key_End):
            return super().keyPressEvent(event)

        # Ignore other printable keys while in navigation mode
        event.accept()

    def _move_cursor(self, move: QTextCursor.MoveOperation) -> None:
        cursor = self.textCursor()
        cursor.movePosition(move)
        self.setTextCursor(cursor)

    def _delete_char(self) -> None:
        cursor = self.textCursor()
        if cursor.atEnd():
            return
        cursor.beginEditBlock()
        cursor.deleteChar()
        cursor.endEditBlock()
        self.setTextCursor(cursor)

    def _cut_selection(self) -> None:
        cursor = self.textCursor()
        if not cursor.hasSelection():
            return
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        try:
            full_text = self.document().toPlainText()
            selected = full_text[start:end]
        except Exception:
            selected = cursor.selectedText()
            # Qt inserts U+2029 for paragraph separators; normalize to newlines
            selected = selected.replace("\u2029", "\n")
        self._vi_clipboard = selected if selected.endswith("\n") else selected + "\n"
        cursor.beginEditBlock()
        cursor.removeSelectedText()
        cursor.endEditBlock()
        self.setTextCursor(cursor)

    def _delete_current_line(self) -> None:
        cursor = self.textCursor()
        block = cursor.block()
        line_text = block.text()
        self._vi_clipboard = f"{line_text}\n"
        start_pos = block.position()
        cursor.beginEditBlock()
        cursor.setPosition(start_pos)
        cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
        cursor.removeSelectedText()
        if block.next().isValid():
            cursor.setPosition(start_pos)
            cursor.deleteChar()
        cursor.endEditBlock()
        self.setTextCursor(cursor)

    def _yank_current_line(self) -> None:
        cursor = self.textCursor()
        block = cursor.block()
        self._vi_clipboard = f"{block.text()}\n"

    def _paste_after(self) -> None:
        if not self._vi_clipboard:
            return
        cursor = self.textCursor()
        cursor.beginEditBlock()
        cursor.movePosition(QTextCursor.EndOfBlock)
        cursor.insertBlock()
        cursor.insertText(self._vi_clipboard.rstrip("\n"))
        cursor.endEditBlock()
        self.setTextCursor(cursor)

    def _open_line_below(self) -> None:
        cursor = self.textCursor()
        block = cursor.block()
        indent = block.text()[: len(block.text()) - len(block.text().lstrip(" \t"))]
        cursor.beginEditBlock()
        cursor.movePosition(QTextCursor.EndOfBlock)
        cursor.insertBlock()
        cursor.insertText(indent)
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        self._enter_vi_insert_mode()

    def _open_line_above(self) -> None:
        cursor = self.textCursor()
        block = cursor.block()
        indent = block.text()[: len(block.text()) - len(block.text().lstrip(" \t"))]
        cursor.beginEditBlock()
        cursor.movePosition(QTextCursor.StartOfBlock)
        cursor.insertBlock()
        cursor.movePosition(QTextCursor.Up)
        cursor.movePosition(QTextCursor.StartOfLine)
        cursor.insertText(indent)
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        self._enter_vi_insert_mode()


class ChatLineEdit(QLineEdit):
    """Line edit with history navigation and Ctrl+Enter send."""

    sendRequested = Signal()

    def __init__(self, history_ref: list[str]):
        super().__init__()
        self._history = history_ref
        self._history_index: int | None = None

    def createStandardContextMenu(self):  # type: ignore[override]
        menu = super().createStandardContextMenu()
        try:
            apply_menu_theme(menu, self)
        except Exception:
            pass
        return menu

    def keyPressEvent(self, event) -> None:
        key = event.key()
        mods = event.modifiers()

        # Ctrl+Shift+Enter/Return triggers send (original behavior)
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if (mods & Qt.ControlModifier) and (mods & Qt.ShiftModifier):
                event.accept()
                self.sendRequested.emit()
                return

        # History navigation
        if key == Qt.Key_Up:
            if self._history:
                if self._history_index is None:
                    self._history_index = len(self._history) - 1
                else:
                    self._history_index = max(0, self._history_index - 1)
                self._apply_history()
            event.accept()
            return

        if key == Qt.Key_Down:
            if self._history:
                if self._history_index is None:
                    # nothing selected
                    pass
                elif self._history_index < len(self._history) - 1:
                    self._history_index += 1
                    self._apply_history()
                else:
                    # Move past last to clear
                    self._history_index = None
                    self.clear()
            event.accept()
            return

        super().keyPressEvent(event)

    def _apply_history(self) -> None:
        if self._history_index is None:
            return
        try:
            self.setText(self._history[self._history_index])
            # Move cursor to end for convenience
            self.setCursorPosition(len(self.text()))
        except Exception:
            pass


class ZoomablePreviewLabel(QLabel):
    """Preview label with map-style wheel zoom and right-click drag panning."""
    
    zoomRequested = Signal(int, object)  # direction and pointer anchor
    fullScreenRequested = Signal()
    
    def __init__(self):
        super().__init__()
        self._source_pixmap = QPixmap()
        self.display_size = QSize()
        self.pan_start_pos = None
        self.is_panning = False
        self._touchpad_zoom_accumulator = 0
        self.setFocusPolicy(Qt.StrongFocus)
        self.grabGesture(Qt.PinchGesture)

    def set_diagram(self, pixmap: QPixmap, display_size: QSize) -> None:
        if self.text():
            self.clear()
        self._source_pixmap = pixmap
        self.display_size = display_size
        self.setMinimumSize(display_size)
        self.resize(display_size)
        # Qt combines update requests between input events into one paint.
        self.update()

    def set_preview_message(self, message: str) -> None:
        self._source_pixmap = QPixmap()
        self.display_size = QSize()
        self.setText(message)

    def paintEvent(self, event) -> None:
        if self._source_pixmap.isNull():
            super().paintEvent(event)
            return
        QFrame.paintEvent(self, event)
        size = self.display_size
        canvas = QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2,
                        size.width(), size.height())
        damage = event.rect().intersected(self.contentsRect())
        visible = canvas.intersected(QRectF(damage))
        if visible.isEmpty():
            return
        sx = self._source_pixmap.width() / canvas.width()
        sy = self._source_pixmap.height() / canvas.height()
        source = QRectF((visible.x() - canvas.x()) * sx, (visible.y() - canvas.y()) * sy,
                        visible.width() * sx, visible.height() * sy)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap(visible, self._source_pixmap, source)
        painter.end()

    def keyPressEvent(self, event) -> None:
        modifiers = event.modifiers()
        key = event.key()
        if key == Qt.Key_F and modifiers == Qt.ShiftModifier:
            if not event.isAutoRepeat():
                self.fullScreenRequested.emit()
            event.accept()
            return
        if modifiers == Qt.ShiftModifier and key in (Qt.Key_Up, Qt.Key_K, Qt.Key_Down, Qt.Key_J):
            direction = 1 if key in (Qt.Key_Up, Qt.Key_J) else -1
            self.zoomRequested.emit(direction, None)
            event.accept()
            return
        directions = {
            Qt.Key_Left: (-1, 0), Qt.Key_H: (-1, 0),
            Qt.Key_Right: (1, 0), Qt.Key_L: (1, 0),
            Qt.Key_Up: (0, -1), Qt.Key_K: (0, -1),
            Qt.Key_Down: (0, 1), Qt.Key_J: (0, 1),
        }
        if modifiers == Qt.NoModifier and key in directions:
            parent = self.parent()
            while parent:
                if isinstance(parent, QScrollArea):
                    dx, dy = directions[key]
                    horizontal = parent.horizontalScrollBar()
                    vertical = parent.verticalScrollBar()
                    horizontal.setValue(horizontal.value() + dx * 40)
                    vertical.setValue(vertical.value() + dy * 40)
                    event.accept()
                    return
                parent = parent.parent()
        super().keyPressEvent(event)
    
    def wheelEvent(self, event) -> None:
        """Zoom discrete mouse wheels; pan precision touchpad gestures."""
        action = wheel_action(event)
        if action.is_zoom:
            self._touchpad_zoom_accumulator += action.zoom_steps
            while abs(self._touchpad_zoom_accumulator) >= 1.0:
                direction = 1 if self._touchpad_zoom_accumulator > 0 else -1
                self.zoomRequested.emit(direction, QPointF(event.position()))
                self._touchpad_zoom_accumulator -= direction
            event.accept()
            return
        if action.is_pan:
            parent = self.parent()
            while parent:
                if isinstance(parent, QScrollArea):
                    parent.horizontalScrollBar().setValue(
                        parent.horizontalScrollBar().value() - round(action.pan.x())
                    )
                    parent.verticalScrollBar().setValue(
                        parent.verticalScrollBar().value() - round(action.pan.y())
                    )
                    event.accept()
                    return
                parent = parent.parent()
        super().wheelEvent(event)

    def event(self, event):  # type: ignore[override]
        if isinstance(event, QNativeGestureEvent) and event.gestureType() == Qt.ZoomNativeGesture:
            value = event.value()
            if value:
                self.zoomRequested.emit(
                    1 if value > 0 else -1, QPointF(event.position())
                )
                event.accept()
                return True
        return super().event(event)
    
    def mousePressEvent(self, event) -> None:
        """Start pan operation with the standard canvas drag buttons."""
        self.setFocus(Qt.MouseFocusReason)
        if event.button() in (Qt.MiddleButton, Qt.RightButton) and not self._source_pixmap.isNull():
            self.is_panning = True
            self.pan_start_pos = event.globalPos()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)
    
    def mouseMoveEvent(self, event) -> None:
        """Handle panning when dragging."""
        if self.is_panning and self.pan_start_pos:
            delta = event.globalPos() - self.pan_start_pos
            # Find the scroll area parent and adjust scroll bars
            parent = self.parent()
            while parent:
                if isinstance(parent, QScrollArea):
                    h_bar = parent.horizontalScrollBar()
                    v_bar = parent.verticalScrollBar()
                    h_bar.setValue(h_bar.value() - delta.x())
                    v_bar.setValue(v_bar.value() - delta.y())
                    self.pan_start_pos = event.globalPos()
                    event.accept()
                    return
                parent = parent.parent()
            event.accept()
        else:
            super().mouseMoveEvent(event)
    
    def mouseReleaseEvent(self, event) -> None:
        """End pan operation."""
        if event.button() in (Qt.MiddleButton, Qt.RightButton) and self.is_panning:
            self.is_panning = False
            self.pan_start_pos = None
            self.setCursor(Qt.ArrowCursor)
            event.accept()
        else:
            super().mouseReleaseEvent(event)


def _generate_error_svg(error_msg: str, line_num: int = 0) -> str:
    """Generate a PlantUML-style error diagram SVG."""
    # Escape HTML entities in error message
    error_display = error_msg.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    
    line_info = f" (line {line_num})" if line_num > 0 else ""
    
    bg = theme_value("plantuml_editor.error.bg", "#ffeeee")
    title = theme_value("plantuml_editor.error.title", "#cc0000")
    msg = theme_value("plantuml_editor.error.message", "#333333")
    line = theme_value("plantuml_editor.error.line", "#666666")
    box_fill = theme_value("plantuml_editor.error.box_fill", "#ffe6e6")
    box_stroke = theme_value("plantuml_editor.error.box_stroke", "#ff9999")
    box_text = theme_value("plantuml_editor.error.box_text", "#333333")
    error_font = theme_value("plantuml_editor.error.font_family", "monospace")
    title_size = theme_value("plantuml_editor.error.title_size_px", 24)
    title_weight = theme_value("plantuml_editor.error.title_weight", "bold")
    message_size = theme_value("plantuml_editor.error.message_size_px", 14)
    line_size = theme_value("plantuml_editor.error.line_size_px", 12)
    box_font_size = theme_value("plantuml_editor.error.box_font_size_px", 13)
    box_line_height = theme_value("plantuml_editor.error.box_line_height", 1.4)
    svg = f"""<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" contentScriptType="application/ecmascript" contentStyleType="text/css" height="400px" preserveAspectRatio="none" style="width:800px;height:400px;background:{bg}" version="1.1" viewBox="0 0 800 400" width="800px" zoomAndPan="magnify">
    <defs>
        <style type="text/css"><![CDATA[
            * {{ margin: 0; padding: 0; }}
            .error-title {{ font-size: {title_size}px; font-weight: {title_weight}; fill: {title}; font-family: {error_font}; }}
            .error-message {{ font-size: {message_size}px; fill: {msg}; font-family: {error_font}; word-wrap: break-word; }}
            .error-line {{ font-size: {line_size}px; fill: {line}; font-family: {error_font}; }}
            .error-box {{ fill: {box_fill}; stroke: {box_stroke}; stroke-width: 2; }}
        ]]></style>
    </defs>
    <rect class="error-box" x="20" y="20" width="760" height="360" rx="5" ry="5"/>
    <text class="error-title" x="40" y="60">⚠ PlantUML Render Error{line_info}</text>
    <foreignObject x="40" y="90" width="720" height="280">
        <div xmlns="http://www.w3.org/1999/xhtml" style="font-family: {error_font}; font-size: {box_font_size}px; color: {box_text}; white-space: pre-wrap; word-break: break-word; line-height: {box_line_height};">
            {error_display}
        </div>
    </foreignObject>
</svg>"""
    return svg


class PlantUMLEditorWindow(QMainWindow):
    """Non-modal editor window for PlantUML diagrams with split editor/preview."""

    fileSaved = Signal(str)

    def __init__(self, file_path: str, parent=None, on_save=None, *, settings_scope="main") -> None:
        super().__init__(parent)
        
        # Set window icon explicitly (especially important on Windows)
        from sp.app.ui.diagram_editor_icons import get_diagram_editor_icon

        self.setWindowIcon(get_diagram_editor_icon("plantuml"))
        
        self.file_path = Path(file_path)
        self._on_save = on_save
        self.renderer = PlantUMLRenderer()
        self._ai_prompt_history: list[str] = []
        self._vi_enabled: bool = config.load_vi_mode_enabled()
        self._vi_insert_active: bool = False
        # Check if AI chat is enabled
        self._ai_chat_enabled: bool = config.load_enable_ai_chats()
        # Load auto-render setting (default: False)
        self._auto_render_enabled: bool = config.load_puml_auto_render(default=False)
        self._editor_dirty: bool = False
        self._last_saved_content: str = ""
        self._last_svg: str = ""
        self._window_shown = False
        self._splitter_layout_initialized = False
        self._pending_hsplit_state: Optional[str] = None
        self._pending_vsplit_state: Optional[str] = None
        self._startup_initialized = False
        self._startup_render_pending = True
        self._render_in_progress = False
        self._render_requeued = False
        self._render_request_token = 0
        self._closing = False
        self._editor_change_connected = False
        self._render_notifier = BackgroundRenderNotifier()
        self._render_notifier.finished.connect(self._on_background_render_finished)
        self.setWindowTitle(f"PlantUML Editor - {self.file_path.name}")
        self.setGeometry(100, 100, 1400, 800)
        
        # Create main widget and layout
        main_widget = QWidget()
        main_layout = QVBoxLayout()
        main_layout.setContentsMargins(0, 0, 0, 0)
        from .diagram_editor_header import DiagramEditorHeader
        self.header_controls = DiagramEditorHeader("plantuml", settings_scope, self)
        
        # Persistent Save action and controls belonging to the code pane.
        editor_section = QHBoxLayout()
        editor_section.setContentsMargins(5, 5, 5, 5)
        
        self.save_btn = QToolButton()
        self.save_btn.setText("Save")
        self.save_btn.setAccessibleName("Save diagram")
        self.save_btn.setToolTip(shortcut_hint("Save file (Ctrl+S or Ctrl+Enter)"))
        self.save_btn.clicked.connect(self._save_file)
        self.header_controls.add_action(self.save_btn, "save.svg")
        
        # Editor zoom controls
        editor_zoom_label = QLabel("Zoom:")
        editor_section.addWidget(editor_zoom_label)
        
        self.editor_zoom_out_btn = QToolButton()
        self.editor_zoom_out_btn.setText("−")
        self.editor_zoom_out_btn.setToolTip("Zoom out editor")
        self.editor_zoom_out_btn.clicked.connect(self._zoom_out_editor)
        editor_section.addWidget(self.editor_zoom_out_btn)
        
        self.editor_zoom_in_btn = QToolButton()
        self.editor_zoom_in_btn.setText("+")
        self.editor_zoom_in_btn.setToolTip("Zoom in editor")
        self.editor_zoom_in_btn.clicked.connect(self._zoom_in_editor)
        editor_section.addWidget(self.editor_zoom_in_btn)
        
        editor_section.addSpacing(15)
        
        # Auto-render checkbox
        from PySide6.QtWidgets import QCheckBox
        self.auto_render_checkbox = QCheckBox("Auto render?")
        self.auto_render_checkbox.setToolTip("Automatically render diagram on text changes")
        self.auto_render_checkbox.setChecked(self._auto_render_enabled)
        self.auto_render_checkbox.toggled.connect(self._on_auto_render_toggled)
        editor_section.addWidget(self.auto_render_checkbox)
        
        # Manual render status label
        self.render_status_label = QLabel()
        self.render_status_label.setStyleSheet(
            "color: "
            f"{theme_value('plantuml_editor.render_status.color', '#ffa500')}; "
            "font-style: italic; margin-left: 10px;"
        )
        editor_section.addWidget(self.render_status_label)
        self._update_render_status_label()
        
        editor_section.addStretch()
        
        # Preview controls stay at the right end of the top row.
        preview_section = QHBoxLayout()
        preview_section.setContentsMargins(5, 0, 5, 0)
        
        # Render button
        self.render_btn = QToolButton()
        self.render_btn.setText("⟲ Render")
        self.render_btn.setToolTip(shortcut_hint("Render diagram (Ctrl+S)"))
        self.render_btn.clicked.connect(self._render)
        preview_section.addWidget(self.render_btn)
        
        preview_section.addSpacing(10)
        
        # Preview zoom controls
        preview_zoom_label = QLabel("Zoom:")
        preview_section.addWidget(preview_zoom_label)
        
        self.preview_zoom_out_btn = QToolButton()
        self.preview_zoom_out_btn.setText("−")
        self.preview_zoom_out_btn.setToolTip("Zoom out preview")
        self.preview_zoom_out_btn.clicked.connect(self._zoom_out_preview)
        preview_section.addWidget(self.preview_zoom_out_btn)
        
        self.preview_zoom_in_btn = QToolButton()
        self.preview_zoom_in_btn.setText("+")
        self.preview_zoom_in_btn.setToolTip("Zoom in preview")
        self.preview_zoom_in_btn.clicked.connect(self._zoom_in_preview)
        preview_section.addWidget(self.preview_zoom_in_btn)

        self.preview_fit_btn = QToolButton()
        self.preview_fit_btn.setText("Fit")
        self.preview_fit_btn.setToolTip("Fit preview to window")
        self.preview_fit_btn.clicked.connect(self._reset_preview_view)
        preview_section.addWidget(self.preview_fit_btn)
        
        preview_section.addSpacing(10)
        
        # Export button
        self.export_btn = QToolButton()
        self.export_btn.setText("↓ Export")
        self.export_btn.setToolTip("Export diagram as SVG or PNG")
        self.export_btn.clicked.connect(self._show_export_menu)
        preview_section.addWidget(self.export_btn)
        self.header_controls.add_preview_controls(preview_section)
        
        # Create center widget with shortcuts dropdown above split view
        center_widget = QWidget()
        center_layout = QVBoxLayout()
        center_layout.setContentsMargins(0, 0, 0, 0)
        
        # Shortcuts and AI server/model selection row
        shortcuts_layout = QHBoxLayout()
        shortcuts_layout.setContentsMargins(5, 5, 5, 5)
        
        shortcuts_label = QLabel("Shortcuts:")
        self.shortcuts_category_combo = QComboBox()
        self.shortcuts_variant_combo = QComboBox()
        self.shortcuts_help_btn = QToolButton()
        self.shortcuts_help_btn.setText("?")
        self.shortcuts_help_btn.setToolTip("Open documentation for selected diagram type")
        self.shortcuts_help_btn.setEnabled(False)
        
        self._shortcuts_data: list[dict] = []
        self._load_shortcuts()
        
        self.shortcuts_category_combo.currentIndexChanged.connect(self._on_shortcuts_category_changed)
        self.shortcuts_variant_combo.currentIndexChanged.connect(self._on_shortcut_variant_selected)
        self.shortcuts_help_btn.clicked.connect(self._on_shortcuts_help_clicked)
        
        shortcuts_layout.addWidget(shortcuts_label)
        shortcuts_layout.addWidget(self.shortcuts_category_combo)
        shortcuts_layout.addWidget(self.shortcuts_variant_combo)
        shortcuts_layout.addWidget(self.shortcuts_help_btn)
        
        # Add separator
        shortcuts_layout.addSpacing(20)
        
        # Server dropdown (only if AI chat enabled)
        server_label = QLabel("Server:")
        self.ai_server_combo = QComboBox()
        self.ai_server_combo.setMaximumWidth(150)
        self.ai_server_combo.currentTextChanged.connect(self._on_ai_server_changed)
        server_label.setVisible(self._ai_chat_enabled)
        self.ai_server_combo.setVisible(self._ai_chat_enabled)
        shortcuts_layout.addWidget(server_label)
        shortcuts_layout.addWidget(self.ai_server_combo)
        
        # Model dropdown (only if AI chat enabled)
        model_label = QLabel("Model:")
        self.ai_model_combo = QComboBox()
        self.ai_model_combo.setMaximumWidth(150)
        model_label.setVisible(self._ai_chat_enabled)
        self.ai_model_combo.setVisible(self._ai_chat_enabled)
        shortcuts_layout.addWidget(model_label)
        shortcuts_layout.addWidget(self.ai_model_combo)
        
        shortcuts_layout.addStretch()
        
        # Load servers and models only if AI chat enabled
        if self._ai_chat_enabled:
            self._load_ai_servers_models()
        
        self.header_controls.add_row(shortcuts_layout)
        main_layout.addWidget(self.header_controls)
        
        # Main horizontal splitter: Editor (left) | Preview & Chat (right)
        main_h_splitter = QSplitter(Qt.Horizontal)
        
        # LEFT: PlantUML code editor
        self.editor = ViPlainTextEdit()
        self.editor.zoomRequested.connect(
            lambda direction: self._zoom_in_editor() if direction > 0 else self._zoom_out_editor()
        )
        self.editor.setPlaceholderText("Enter PlantUML diagram code here...")
        self.editor.setFont(self._get_monospace_font())
        self._editor_base_point_size = self.editor.font().pointSize()
        style_diagram_code_editor(self.editor, "plantuml_editor", "plantuml")
        editor_container = QWidget()
        editor_layout = QVBoxLayout(editor_container)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.addLayout(editor_section)
        editor_layout.addWidget(self.editor, 1)
        self._find_replace = DiagramEditorSearch(self, self.editor, editor_layout)
        main_h_splitter.addWidget(editor_container)
        
        # RIGHT: Vertical splitter with Preview (top) and Chat (bottom)
        right_v_splitter = QSplitter(Qt.Vertical)
        
        # Preview container
        preview_container = QWidget()
        preview_layout = QVBoxLayout()
        preview_layout.setContentsMargins(0, 0, 0, 0)
        
        self.preview_scroll = QScrollArea()
        self.preview_scroll.setWidgetResizable(True)
        self.preview_scroll.setStyleSheet(
            f"QScrollArea {{ background-color: {theme_value('plantuml_editor.preview.bg', '#f0f0f0')}; }}"
        )
        
        self.preview_label = ZoomablePreviewLabel()
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setStyleSheet(
            f"QLabel {{ background-color: {theme_value('plantuml_editor.preview.label_bg', '#ffffff')}; "
            f"border: 1px solid {theme_value('plantuml_editor.preview.border', '#cccccc')}; }}"
        )
        self.preview_label.zoomRequested.connect(self._on_preview_wheel_zoom)
        self.preview_label.fullScreenRequested.connect(self._toggle_full_screen)
        self.preview_label.setContextMenuPolicy(Qt.CustomContextMenu)
        self.preview_label.customContextMenuRequested.connect(self._show_preview_context_menu)
        self.preview_scroll.setWidget(self.preview_label)
        self.preview_scroll.setFocusProxy(self.preview_label)
        
        preview_surface = QWidget()
        preview_surface_layout = QVBoxLayout(preview_surface)
        preview_surface_layout.setContentsMargins(0, 0, 0, 0)
        preview_surface_layout.addWidget(self.preview_scroll)
        preview_layout.addWidget(preview_surface, 1)
        
        # Loading overlay
        self.loading_overlay = self._create_loading_overlay(preview_surface)
        self.loading_overlay.hide()
        
        preview_container.setLayout(preview_layout)
        right_v_splitter.addWidget(preview_container)
        
        # AI chat panel (only if enabled)
        if self._ai_chat_enabled:
            self.ai_panel = self._create_ai_chat_panel()
            right_v_splitter.addWidget(self.ai_panel)
            right_v_splitter.setStretchFactor(0, 1)
            right_v_splitter.setStretchFactor(1, 0)
            right_v_splitter.setSizes([640, 60])
        else:
            self.ai_panel = None
            right_v_splitter.setSizes([700])
        right_v_splitter.setCollapsible(0, False)
        right_v_splitter.setCollapsible(1, True)  # Chat can be collapsed
        
        # Add right splitter to main horizontal splitter
        main_h_splitter.addWidget(right_v_splitter)
        main_h_splitter.setStretchFactor(0, 2)
        main_h_splitter.setStretchFactor(1, 3)
        
        # Set main splitter sizes: 40% editor, 60% preview+chat
        main_h_splitter.setSizes([400, 600])
        main_h_splitter.setCollapsible(0, False)
        main_h_splitter.setCollapsible(1, False)
        
        self.editor_preview_splitter = main_h_splitter
        main_h_splitter.splitterMoved.connect(self._on_splitter_moved)
        
        center_layout.addWidget(self.header_controls.wrap_code_surface(main_h_splitter))
        center_widget.setLayout(center_layout)
        main_layout.addWidget(center_widget, 1)
        main_widget.setLayout(main_layout)
        self.setCentralWidget(main_widget)

        # Debounced geometry/save timer
        self._geom_timer = QTimer(self)
        self._geom_timer.setSingleShot(True)
        self._geom_timer.setInterval(400)
        self._geom_timer.timeout.connect(self._save_geometry_prefs)

        # Wire splitters to save state
        self._vertical_splitter = right_v_splitter
        self.header_controls.bind(main_h_splitter, self.ai_panel, right_v_splitter)
        if self._ai_chat_enabled:
            self._vertical_splitter.splitterMoved.connect(lambda *_: self._geom_timer.start())
        self.editor_preview_splitter.splitterMoved.connect(lambda *_: self._geom_timer.start())

        # Restore geometry and splitter states
        self._restore_geometry_prefs()

        # Status badge for vi insert mode (INS)
        self._badge_base_style = (
            "border: 1px solid "
            f"{theme_value('plantuml_editor.badge.border', '#666666')}; "
            "padding: 2px 6px; border-radius: 3px;"
        )
        self._vi_badge_base_style = self._badge_base_style
        self._vi_status_label = QLabel("INS")
        self._vi_status_label.setObjectName("viStatusLabel")
        self._vi_status_label.setToolTip("Vi insert mode indicator")
        self.statusBar().addPermanentWidget(self._vi_status_label, 0)
        self.editor.set_vi_cursor_style(config.load_vi_cursor_style())
        self.editor.viInsertModeChanged.connect(self._on_vi_insert_state_changed)
        self.editor.set_vi_mode_enabled(self._vi_enabled)
        self._update_vi_badge_visibility()
        
        # Setup debounce timer for rendering
        self.render_timer = QTimer()
        self.render_timer.setSingleShot(True)
        self.render_timer.setInterval(1000)  # 1 second debounce
        self.render_timer.timeout.connect(self._render)

        self._recovery_timer = QTimer(self)
        self._recovery_timer.setInterval(30_000)
        self._recovery_timer.timeout.connect(self._write_recovery_snapshot)
        self._recovery_timer.start()
        self._recovery_debounce = QTimer(self)
        self._recovery_debounce.setSingleShot(True)
        self._recovery_debounce.setInterval(2_000)
        self._recovery_debounce.timeout.connect(self._write_recovery_snapshot)
        
        # Setup Ctrl+S shortcut for save
        QShortcut(QKeySequence.Save, self, self._save_file)
        self.editor.fullScreenRequested.connect(self._toggle_full_screen)
        
        # Setup Ctrl+Enter for manual render (works when editor has focus)
        ctrl_enter_shortcut = QShortcut(QKeySequence(Qt.CTRL | Qt.Key_Return), self.editor)
        ctrl_enter_shortcut.activated.connect(self._render)
        
        # Setup Ctrl+Shift+Space to toggle focus between editor and AI chat
        QShortcut(QKeySequence(Qt.CTRL | Qt.SHIFT | Qt.Key_Space), self, self._toggle_focus_editor_ai)
        
        # Zoom levels (load persisted)
        try:
            self.editor_zoom_level = int(config.load_puml_editor_zoom(0))
        except Exception:
            self.editor_zoom_level = 0
        try:
            self.preview_zoom_level = int(config.load_puml_preview_zoom(0))
        except Exception:
            self.preview_zoom_level = 0
        self.preview_pixmap: Optional[QPixmap] = None
        # Apply editor zoom immediately
        try:
            base_pt = self._editor_base_point_size
            font = self.editor.font()
            font.setPointSize(max(6, base_pt + self.editor_zoom_level))
            self.editor.setFont(font)
        except Exception:
            pass

        self._set_preview_loading_state("Opening diagram window…")

    def _on_vi_insert_state_changed(self, insert_active: bool) -> None:
        self._vi_insert_active = bool(insert_active)
        self._update_vi_badge_style(insert_active)

    def _update_vi_badge_visibility(self) -> None:
        if not hasattr(self, "_vi_status_label"):
            return
        if self._vi_enabled:
            self._vi_status_label.show()
            self._update_vi_badge_style(self._vi_insert_active)
        else:
            self._vi_status_label.hide()

    def _update_vi_badge_style(self, insert_active: bool) -> None:
        if not hasattr(self, "_vi_status_label"):
            return
        style = self._vi_badge_base_style
        active_bg = theme_value("plantuml_editor.vi_badge.active_bg", "#ffd54d")
        active_text = theme_value("plantuml_editor.vi_badge.active_text", "#000000")
        inactive_text = theme_value("plantuml_editor.vi_badge.inactive_text", "#e0e0e0")
        if self._vi_enabled:
            if insert_active:
                style += f" background-color: {active_bg}; color: {active_text};"
            else:
                style += f" background-color: transparent; color: {inactive_text};"
        else:
            style += f" background-color: transparent; color: {inactive_text};"
        self._vi_status_label.setStyleSheet(style)

    def _on_auto_render_toggled(self, checked: bool) -> None:
        """Handle auto-render checkbox toggle."""
        self._auto_render_enabled = checked
        config.save_puml_auto_render(checked)
        self._update_render_status_label()
        # If auto-render is enabled and editor is dirty, trigger render
        if checked and self._editor_dirty:
            self.render_timer.start()

    def _update_render_status_label(self) -> None:
        """Update the render status label based on auto-render and dirty state."""
        if not hasattr(self, 'render_status_label'):
            return
        if not self._auto_render_enabled and self._editor_dirty:
            self.render_status_label.setText(shortcut_hint("Ctrl+Enter to render..."))
        else:
            self.render_status_label.setText("")

    def _create_loading_overlay(self, parent: QWidget) -> QWidget:
        """Create a loading overlay widget with spinner."""
        overlay = QWidget(parent)
        overlay.setObjectName("loadingOverlay")
        overlay_bg = theme_value("plantuml_editor.loading.overlay_bg", "rgba(15, 23, 42, 135)")
        label_color = theme_value("plantuml_editor.loading.label_text", "#ffffff")
        label_size = theme_value("plantuml_editor.loading.label_size_px", 16)
        label_weight = theme_value("plantuml_editor.loading.label_weight", "bold")
        overlay.setStyleSheet(
            f"""
            QWidget#loadingOverlay {{
                background-color: {overlay_bg};
            }}
            QLabel {{
                color: {label_color};
                font-size: {label_size}px;
                font-weight: {label_weight};
            }}
        """
        )
        
        layout = QVBoxLayout(overlay)
        layout.setAlignment(Qt.AlignCenter)
        
        # Spinner label (using Unicode spinner character)
        self.spinner_label = QLabel("⟳")
        spinner_size = theme_value("plantuml_editor.loading.spinner_size_px", 80)
        spinner_color = theme_value("plantuml_editor.loading.spinner_color", "#4CAF50")
        self.spinner_label.setStyleSheet(f"font-size: {spinner_size}px; color: {spinner_color};")
        self.spinner_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.spinner_label)
        
        # Loading text
        self.loading_text_label = QLabel("Rendering diagram...")
        self.loading_text_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.loading_text_label)
        
        # Animation timer for spinner
        self.spinner_timer = QTimer()
        self.spinner_timer.setInterval(100)
        self.spinner_angle = 0
        self.spinner_timer.timeout.connect(self._animate_spinner)
        
        return overlay

    def _animate_spinner(self) -> None:
        """Animate the spinner by rotating through Unicode spinner characters."""
        spinners = ['⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏']
        if hasattr(self, 'spinner_label'):
            self.spinner_angle = (self.spinner_angle + 1) % len(spinners)
            self.spinner_label.setText(spinners[self.spinner_angle])

    def _show_loading(self, message: str = "Rendering diagram...", *, use_overlay: bool = True) -> None:
        """Show the loading overlay with animation."""
        if not hasattr(self, 'loading_overlay'):
            return
        try:
            if hasattr(self, "spinner_label"):
                self.spinner_label.setText("⠋")
            if hasattr(self, "loading_text_label"):
                self.loading_text_label.setText(message)
            if not use_overlay:
                self.spinner_timer.start()
                return
            # Position overlay to cover the entire parent container
            parent = self.loading_overlay.parent()
            if parent:
                self.loading_overlay.setGeometry(0, 0, parent.width(), parent.height())
            self.loading_overlay.raise_()
            self.loading_overlay.show()
            self.spinner_timer.start()
        except Exception:
            pass

    def _hide_loading(self) -> None:
        """Hide the loading overlay and restore preview."""
        if not hasattr(self, 'loading_overlay'):
            return
        try:
            self.spinner_timer.stop()
            self.loading_overlay.hide()
        except Exception:
            pass

    def _set_preview_loading_state(self, message: str = "Generating preview…") -> None:
        """Show a lightweight placeholder while the preview is pending."""
        try:
            self.preview_label.set_preview_message(f"{message}\n\nThe window is ready. Rendering continues in the background.")
        except Exception:
            pass

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._window_shown:
            self._window_shown = True
            self._initialize_splitter_layout()
            QTimer.singleShot(0, self._initialize_after_show)
            QTimer.singleShot(0, self._focus_initial_preview)

    def _focus_initial_preview(self) -> None:
        if not self._closing and self.isVisible():
            self.preview_label.setFocus(Qt.OtherFocusReason)

    def _initialize_splitter_layout(self) -> None:
        """Apply splitter state after Qt has assigned the window its final size."""
        if self._splitter_layout_initialized:
            return
        self._splitter_layout_initialized = True

        h_restored = False
        if self._pending_hsplit_state:
            try:
                h_restored = self.editor_preview_splitter.restoreState(
                    QByteArray.fromBase64(self._pending_hsplit_state.encode("utf-8"))
                )
            except Exception:
                h_restored = False
        if not h_restored:
            total = max(1, self.editor_preview_splitter.width())
            self.editor_preview_splitter.setSizes([max(1, total * 2 // 5), max(1, total * 3 // 5)])

        v_restored = False
        if self._pending_vsplit_state:
            try:
                v_restored = self._vertical_splitter.restoreState(
                    QByteArray.fromBase64(self._pending_vsplit_state.encode("utf-8"))
                )
            except Exception:
                v_restored = False
        if not v_restored and self._ai_chat_enabled and self.ai_panel is not None:
            total = max(1, self._vertical_splitter.height())
            chat_hint = max(48, self.ai_panel.sizeHint().height(), self.ai_input.height())
            chat_height = min(chat_hint, max(1, total // 3))
            preview_height = max(1, total - self._vertical_splitter.handleWidth() - chat_height)
            self._vertical_splitter.setSizes([preview_height, chat_height])

        self.header_controls.restore_visibility()

    def _initialize_after_show(self) -> None:
        """Finish startup only after the window has had a chance to paint once."""
        if self._closing or self._startup_initialized:
            return
        self._startup_initialized = True
        self._load_file()
        if not self._editor_change_connected:
            self.editor.textChanged.connect(self._on_editor_changed)
            self._editor_change_connected = True
        self._set_preview_loading_state("Generating preview…")
        QTimer.singleShot(0, self._render)

    def _run_render_in_background(self, token: int, render_fn: Callable[[], object]) -> None:
        """Run the blocking renderer off the UI thread and signal completion back."""

        def _worker() -> None:
            try:
                result = render_fn()
                error = None
            except Exception as exc:  # pragma: no cover - exercised via notifier callback
                result = None
                error = exc
            try:
                self._render_notifier.finished.emit(token, result, error)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    # --- Geometry persistence -------------------------------------------------
    def _toggle_full_screen(self) -> None:
        self.setWindowState(self.windowState() ^ Qt.WindowFullScreen)

    def _restore_geometry_prefs(self) -> None:
        try:
            geom64 = config.load_puml_window_geometry()
            if geom64:
                self.restoreGeometry(QByteArray.fromBase64(geom64.encode("utf-8")))
        except Exception:
            pass
        try:
            self._pending_hsplit_state = config.load_puml_hsplit_state()
        except Exception:
            pass
        try:
            self._pending_vsplit_state = config.load_puml_vsplit_state()
        except Exception:
            pass

    def _save_geometry_prefs(self) -> None:
        try:
            g = self.saveGeometry().toBase64().data().decode("utf-8")
            config.save_puml_window_geometry(g)
            size = self.geometry().size()
            if _LOGGING:
                print(f"[PlantUML] Saved geometry: {size.width()}x{size.height()} (base64 {len(g)} chars)")
        except Exception as exc:
            if _LOGGING:
                print(f"[PlantUML] Save geometry failed: {exc}")
        try:
            h = self.editor_preview_splitter.saveState().toBase64().data().decode("utf-8")
            config.save_puml_hsplit_state(h)
            sizes = self.editor_preview_splitter.sizes()
            if _LOGGING:
                print(f"[PlantUML] Saved HSplit sizes: {sizes}")
        except Exception as exc:
            if _LOGGING:
                print(f"[PlantUML] Save HSplit failed: {exc}")
        try:
            v = self._vertical_splitter.saveState().toBase64().data().decode("utf-8")
            config.save_puml_vsplit_state(v)
            sizes = self._vertical_splitter.sizes()
            if _LOGGING:
                print(f"[PlantUML] Saved VSplit sizes: {sizes}")
        except Exception as exc:
            if _LOGGING:
                print(f"[PlantUML] Save VSplit failed: {exc}")

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if hasattr(self, "_geom_timer"):
            self._geom_timer.start()
        # Update loading overlay position if visible
        if hasattr(self, 'loading_overlay') and self.loading_overlay.isVisible():
            parent = self.loading_overlay.parent()
            if parent:
                self.loading_overlay.setGeometry(0, 0, parent.width(), parent.height())

    def moveEvent(self, event) -> None:  # type: ignore[override]
        super().moveEvent(event)
        if hasattr(self, "_geom_timer"):
            self._geom_timer.start()

    def _get_monospace_font(self):
        """Get a monospace font suitable for code editing."""
        return diagram_code_font(
            config.load_puml_editor_font(), config.load_puml_editor_font_size()
        )

    # --- AI prompt handling ----------------------------------------------------

    def _load_shortcuts(self) -> None:
        """Load PlantUML diagram templates from puml_shortcuts.json into two-level combos."""
        # Reset
        self.shortcuts_category_combo.clear()
        self.shortcuts_variant_combo.clear()
        self.shortcuts_category_combo.addItem("-- Pick a type --", None)
        self.shortcuts_variant_combo.addItem("-- Pick variant --", None)
        self.shortcuts_variant_combo.setEnabled(False)
        self.shortcuts_help_btn.setEnabled(False)
        self._shortcuts_data = []
        try:
            shortcuts = None
            loaded_from = None
            # Candidate locations
            candidates = [
                Path(__file__).resolve().parents[1] / "puml_shortcuts.json",  # sp/app/puml_shortcuts.json
                Path(__file__).resolve().parents[0] / "puml_shortcuts.json",  # sp/app/ui/puml_shortcuts.json (fallback)
                Path.cwd() / "sp" / "app" / "puml_shortcuts.json",
            ]
            for p in candidates:
                try:
                    if p.exists():
                        with open(p, 'r', encoding='utf-8') as f:
                            shortcuts = json.load(f)
                        loaded_from = str(p)
                        if _LOGGING:
                            print(f"[PlantUML] Loaded shortcuts from {p} ({len(shortcuts) if isinstance(shortcuts, list) else 'invalid'} items)")
                        break
                except Exception as exc:
                    if _LOGGING:
                        print(f"[PlantUML] Failed reading {p}: {exc}")
            # Try importlib.resources as a last resort
            if shortcuts is None:
                try:
                    import importlib.resources as ilr
                    data = ilr.files("sp.app").joinpath("puml_shortcuts.json").read_text(encoding="utf-8")
                    shortcuts = json.loads(data)
                    loaded_from = "package:sp.app/puml_shortcuts.json"
                    if _LOGGING:
                        print("[PlantUML] Loaded shortcuts via importlib.resources")
                except Exception as exc:
                    if _LOGGING:
                        print(f"[PlantUML] resources load failed: {exc}")

            if isinstance(shortcuts, list):
                self._shortcuts_data = shortcuts
                for item in shortcuts:
                    name = item.get("name", "")
                    if name:
                        self.shortcuts_category_combo.addItem(name, name)
                if _LOGGING:
                    print(f"[PlantUML] Shortcuts loaded: {len(shortcuts)} categories from {loaded_from}")
            else:
                if _LOGGING:
                    print("[PlantUML] No shortcuts loaded (not a list)")
        except Exception as exc:
            if _LOGGING:
                print(f"[PlantUML] Failed to load shortcuts: {exc}")

    def _on_shortcuts_category_changed(self, index: int) -> None:
        """When the category changes, offer Simple/Advanced variants and enable help."""
        # Reset variants
        self.shortcuts_variant_combo.blockSignals(True)
        self.shortcuts_variant_combo.clear()
        self.shortcuts_variant_combo.addItem("-- Pick variant --", None)
        self.shortcuts_variant_combo.blockSignals(False)
        self.shortcuts_variant_combo.setEnabled(False)
        self.shortcuts_help_btn.setEnabled(False)

        if index <= 0:
            return
        name = self.shortcuts_category_combo.itemData(index)
        item = next((it for it in self._shortcuts_data if it.get("name") == name), None)
        if not item:
            return
        # Add variants present in the JSON
        variants = []
        if item.get("simple_puml"):
            variants.append(("Simple", "simple_puml"))
        if item.get("advanced_puml"):
            variants.append(("Advanced", "advanced_puml"))
        for label, key in variants:
            self.shortcuts_variant_combo.addItem(label, key)
        self.shortcuts_variant_combo.setEnabled(bool(variants))
        self.shortcuts_help_btn.setEnabled(bool(item.get("help")))

    def _on_shortcut_variant_selected(self, index: int) -> None:
        """Insert the selected variant (Simple/Advanced) for the current category."""
        if index <= 0:
            return
        cat_index = self.shortcuts_category_combo.currentIndex()
        if cat_index <= 0:
            return
        name = self.shortcuts_category_combo.itemData(cat_index)
        item = next((it for it in self._shortcuts_data if it.get("name") == name), None)
        if not item:
            return
        key = self.shortcuts_variant_combo.itemData(index)
        code = item.get(key or "", "")
        if not code:
            return
        # Replace !!BR!! markers with actual newlines
        code = code.replace("!!BR!!", "\n")
        cursor = self.editor.textCursor()
        pos = cursor.position()
        text = self.editor.toPlainText()
        if pos > 0 and text and text[pos - 1] != '\n':
            cursor.insertText('\n')
        cursor.insertText(code)
        cursor.insertText('\n')
        # Reset variant to placeholder after insert so user can choose again
        try:
            self.shortcuts_variant_combo.blockSignals(True)
            self.shortcuts_variant_combo.setCurrentIndex(0)
        finally:
            self.shortcuts_variant_combo.blockSignals(False)

    def _on_shortcuts_help_clicked(self) -> None:
        cat_index = self.shortcuts_category_combo.currentIndex()
        if cat_index <= 0:
            return
        name = self.shortcuts_category_combo.itemData(cat_index)
        item = next((it for it in self._shortcuts_data if it.get("name") == name), None)
        if not item:
            return
        url = item.get("help")
        if not url:
            return
        try:
            QDesktopServices.openUrl(QUrl(url))
        except Exception as exc:
            if _LOGGING:
                print(f"[PlantUML] Failed to open help URL: {exc}")

    def _toggle_focus_editor_ai(self) -> None:
        """Toggle focus between editor and AI chat input (Ctrl+Shift+Space)."""
        if self.editor.hasFocus():
            self.ai_input.setFocus()
            self.ai_input.selectAll()
        else:
            self.editor.setFocus()

    def _on_splitter_moved(self, pos: int, index: int) -> None:
        """Handle splitter moves - update loading overlay position if visible."""
        if hasattr(self, 'loading_overlay') and self.loading_overlay.isVisible():
            # Use QTimer to defer geometry update until splitter animation completes
            def update_overlay():
                if hasattr(self, 'loading_overlay'):
                    parent = self.loading_overlay.parent()
                    if parent:
                        self.loading_overlay.setGeometry(0, 0, parent.width(), parent.height())
            QTimer.singleShot(10, update_overlay)

    def _create_ai_chat_panel(self) -> QWidget:
        """Create AI chat panel with message input and send button."""
        panel = QWidget()
        panel_bg = theme_value("plantuml_editor.chat_panel.bg", "#1e1e1e")
        panel_border = theme_value("plantuml_editor.chat_panel.border", "#444444")
        input_bg = theme_value("plantuml_editor.chat_panel.input_bg", "#2d2d2d")
        input_text = theme_value("plantuml_editor.chat_panel.input_text", "#e0e0e0")
        input_border = theme_value("plantuml_editor.chat_panel.input_border", "#444444")
        panel.setStyleSheet(
            f"QWidget {{ background-color: {panel_bg}; border-top: 1px solid {panel_border}; }} "
            f"QLineEdit {{ background-color: {input_bg}; color: {input_text}; border: 1px solid {input_border}; }}"
        )
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        
        # Chat input field with history and Ctrl+Enter
        self.ai_input = ChatLineEdit(self._ai_prompt_history)
        self.ai_input.setPlaceholderText("Describe the diagram you want to generate or update...")
        self.ai_input.sendRequested.connect(self._on_ai_send)
        # Set height to approximately 3 lines
        font_metrics = self.ai_input.fontMetrics()
        line_height = font_metrics.lineSpacing()
        self.ai_input.setFixedHeight(line_height * 3)
        layout.addWidget(self.ai_input)
        
        # Send button
        self.ai_send_btn = QToolButton()
        self.ai_send_btn.setText("📤 Send")
        self.ai_send_btn.setToolTip(shortcut_hint("Send message to AI (Ctrl+Enter)"))
        self.ai_send_btn.clicked.connect(self._on_ai_send)
        self.ai_send_btn.setFixedHeight(line_height * 3)
        layout.addWidget(self.ai_send_btn)
        
        panel.setLayout(layout)
        return panel

    def _load_ai_servers_models(self) -> None:
        """Load available servers and models from configuration."""
        try:
            from sp.app.ui.ai_chat_panel import ServerManager, get_available_models
            
            mgr = ServerManager()
            servers = mgr.load_servers()
            server_names = [srv["name"] for srv in servers]
            
            self.ai_server_combo.clear()
            self.ai_server_combo.addItems(server_names)
            
            # Set to current default or first available
            try:
                default_server = config.load_default_ai_server()
                if default_server and default_server in server_names:
                    self.ai_server_combo.setCurrentText(default_server)
                elif server_names:
                    self.ai_server_combo.setCurrentIndex(0)
            except Exception:
                if server_names:
                    self.ai_server_combo.setCurrentIndex(0)
            
            # Load models for selected server
            self._refresh_ai_models()
        except Exception as exc:
            if _LOGGING:
                print(f"[PlantUML] Failed to load AI servers: {exc}")

    def _on_ai_server_changed(self, server_name: str) -> None:
        """Refresh models when server selection changes."""
        self._refresh_ai_models()

    def _refresh_ai_models(self) -> None:
        """Refresh available models for the selected server."""
        try:
            from sp.app.ui.ai_chat_panel import ServerManager, get_available_models
            
            mgr = ServerManager()
            server_name = self.ai_server_combo.currentText()
            if not server_name:
                self.ai_model_combo.clear()
                return
            
            server = mgr.get_server(server_name)
            if not server:
                self.ai_model_combo.clear()
                return
            
            models = get_available_models(server)
            self.ai_model_combo.clear()
            self.ai_model_combo.addItems(models)
            
            # Set to current default if available
            try:
                default_model = config.load_default_ai_model()
                if default_model and default_model in models:
                    self.ai_model_combo.setCurrentText(default_model)
                elif models:
                    self.ai_model_combo.setCurrentIndex(0)
            except Exception:
                if models:
                    self.ai_model_combo.setCurrentIndex(0)
        except Exception as exc:
            if _LOGGING:
                print(f"[PlantUML] Failed to refresh AI models: {exc}")

    def _on_ai_send(self) -> None:
        """Send chat message to AI and display response."""
        user_message = self.ai_input.text().strip()
        if not user_message:
            return
        
        self.ai_input.clear()
        self.ai_input.setEnabled(False)
        self.ai_send_btn.setEnabled(False)
        
        # Show toast message and busy cursor
        self.statusBar().showMessage("🤔 AI is thinking...", 0)
        QApplication.setOverrideCursor(Qt.BusyCursor)
        
        # Save to history (no duplicates back-to-back)
        try:
            if not self._ai_prompt_history or self._ai_prompt_history[-1] != user_message:
                self._ai_prompt_history.append(user_message)
            # Reset history cursor in input
            if hasattr(self.ai_input, "_history_index"):
                self.ai_input._history_index = None
        except Exception:
            pass
        
        try:
            # Get selected server and model from dropdowns
            server_name = self.ai_server_combo.currentText()
            model_name = self.ai_model_combo.currentText()
            
            if not server_name or not model_name:
                QMessageBox.warning(self, "Error", "Please select a server and model")
                self.ai_input.setEnabled(True)
                self.ai_send_btn.setEnabled(True)
                return
            
            # Get server config
            try:
                from sp.app.ui.ai_chat_panel import ServerManager
                mgr = ServerManager()
                server_config = mgr.get_server(server_name)
                if not server_config:
                    QMessageBox.warning(self, "Error", f"Server '{server_name}' not found")
                    self.ai_input.setEnabled(True)
                    self.ai_send_btn.setEnabled(True)
                    return
            except Exception as exc:
                QMessageBox.warning(self, "Error", f"Failed to get server config: {exc}")
                self.ai_input.setEnabled(True)
                self.ai_send_btn.setEnabled(True)
                return
            
            # Load system prompt
            try:
                prompt_path = Path(__file__).resolve().parents[1] / "puml_prompt.txt"
                system_prompt = prompt_path.read_text(encoding="utf-8")
            except Exception:
                system_prompt = "You are a helpful assistant. You generate PlantUML diagrams."
            
            # Get current editor content
            editor_content = self.editor.toPlainText()
            
            # Construct messages
            user_content = f"Current diagram:\n```\n{editor_content}\n```\n\nUser request: {user_message}"
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ]
            
            # Launch streaming worker with selected model (NOT persisted)
            worker = ApiWorker(server_config, messages, model_name, stream=True, parent=self)
            self._ai_worker = worker
            self._ai_response_buffer = ""
            worker.chunk.connect(self._on_ai_response_chunk)
            worker.finished.connect(self._on_ai_response_finished)
            worker.failed.connect(self._on_ai_response_failed)
            worker.start()
            
        except Exception as exc:
            if _LOGGING:
                print(f"[PlantUML] AI send error: {exc}")
            QMessageBox.critical(self, "Error", f"AI request failed: {exc}")
            self.ai_input.setEnabled(True)
            self.ai_send_btn.setEnabled(True)

    def _on_ai_response_chunk(self, chunk: str) -> None:
        """Accumulate AI response chunks."""
        try:
            if not hasattr(self, '_ai_response_buffer'):
                self._ai_response_buffer = ""
            self._ai_response_buffer += chunk or ""
            if _LOGGING and chunk:
                print(f"[PlantUML] Received chunk: {len(chunk)} chars")
        except Exception as exc:
            if _LOGGING:
                print(f"[PlantUML] Chunk error: {exc}")

    def _on_ai_response_finished(self, content: str) -> None:
        """Display AI response with accept/decline buttons."""
        QApplication.restoreOverrideCursor()
        self.ai_input.setEnabled(True)
        self.ai_send_btn.setEnabled(True)
        self.statusBar().showMessage("✓ AI response received", 3000)  # Show for 3 seconds
        
        try:
            response = self._ai_response_buffer or content or ""
            if _LOGGING:
                print(f"[PlantUML] Response finished. Buffer len: {len(self._ai_response_buffer)}, Content len: {len(content)}, Final response len: {len(response)}")
            
            if not response:
                if _LOGGING:
                    print("[PlantUML] No response received")
                return
            
            # Extract PlantUML code from response (remove markdown code blocks if present)
            if "```plantuml" in response.lower():
                start = response.lower().find("```plantuml") + 11
                end = response.find("```", start)
                if end > start:
                    response = response[start:end].strip()
            elif "```" in response:
                start = response.find("```") + 3
                end = response.find("```", start)
                if end > start:
                    response = response[start:end].strip()
            
            if _LOGGING:
                print(f"[PlantUML] Extracted response len: {len(response)}")
                print(f"[PlantUML] First 100 chars: {response[:100]}")
            
            # Show response dialog with accept/decline
            self._show_ai_response_dialog(response)
            
        except Exception as exc:
            if _LOGGING:
                print(f"[PlantUML] Response finish error: {exc}")
            import traceback
            traceback.print_exc()
        finally:
            try:
                self._ai_worker = None
            except Exception:
                pass

    def _on_ai_response_failed(self, message: str) -> None:
        """Handle AI error."""
        QApplication.restoreOverrideCursor()
        self.ai_input.setEnabled(True)
        self.ai_send_btn.setEnabled(True)
        self.statusBar().showMessage("✗ AI request failed", 3000)  # Show for 3 seconds
        QMessageBox.warning(self, "AI Error", f"Failed to get AI response: {message}")
        try:
            self._ai_worker = None
        except Exception:
            pass

    def _show_ai_response_dialog(self, ai_text: str) -> None:
        """Show side-by-side diff of original vs AI-generated PlantUML."""
        if _LOGGING:
            print(f"[PlantUML] Showing response dialog with {len(ai_text)} chars")
        
        dialog = QDialog(self)
        dialog.setWindowTitle("Review AI Generated Diagram - Accept or Decline")
        available = popup_available_geometry(parent=self)
        stack_diff = available.width() < 760
        dialog_bg = theme_value("plantuml_editor.diff_dialog.bg", "#1e1e1e")
        dialog_label = theme_value("plantuml_editor.diff_dialog.label", "#e0e0e0")
        button_bg = theme_value("plantuml_editor.diff_dialog.button_bg", "#2d2d2d")
        button_text = theme_value("plantuml_editor.diff_dialog.button_text", "#e0e0e0")
        button_border = theme_value("plantuml_editor.diff_dialog.button_border", "#444444")
        button_hover = theme_value("plantuml_editor.diff_dialog.button_hover", "#3d3d3d")
        button_weight = theme_value("plantuml_editor.diff_dialog.button_weight", "bold")
        dialog.setStyleSheet(
            f"""
            QDialog {{
                background-color: {dialog_bg};
            }}
            QLabel {{
                color: {dialog_label};
            }}
            QPushButton {{
                background-color: {button_bg};
                color: {button_text};
                border: 1px solid {button_border};
                padding: 8px 16px;
                font-weight: {button_weight};
            }}
            QPushButton:hover {{
                background-color: {button_hover};
            }}
        """
        )
        
        layout = QVBoxLayout()
        
        # Title
        comparison_hint = "Top: Current | Bottom: AI Generated" if stack_diff else "Left: Current | Right: AI Generated"
        title = QLabel(f"Review Changes - {comparison_hint}")
        title.setWordWrap(True)
        title_color = theme_value("plantuml_editor.diff_dialog.title_color", "#e0e0e0")
        title_weight = theme_value("plantuml_editor.diff_dialog.title_weight", "bold")
        title_size = theme_value("plantuml_editor.diff_dialog.title_size_px", 12)
        title.setStyleSheet(
            f"color: {title_color}; font-weight: {title_weight}; font-size: {title_size}px; padding: 5px;"
        )
        layout.addWidget(title)
        
        # Side-by-side diff comparison
        diff_splitter = QSplitter(Qt.Vertical if stack_diff else Qt.Horizontal)
        diff_splitter.setChildrenCollapsible(False)
        
        # Left panel: Original
        left_panel = QWidget()
        left_layout = QVBoxLayout()
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_label = QLabel("Current PlantUML")
        label_weight = theme_value("plantuml_editor.diff_dialog.label_weight", "bold")
        left_label.setStyleSheet(f"color: {dialog_label}; font-weight: {label_weight};")
        left_layout.addWidget(left_label)
        
        original_text = self.editor.toPlainText()
        left_display = self._create_diff_display(original_text, ai_text, is_original=True)
        left_layout.addWidget(left_display)
        left_panel.setLayout(left_layout)
        
        # Right panel: AI Generated
        right_panel = QWidget()
        right_layout = QVBoxLayout()
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_label = QLabel("AI Generated PlantUML")
        right_label.setStyleSheet(f"color: {dialog_label}; font-weight: {label_weight};")
        right_layout.addWidget(right_label)
        
        right_display = self._create_diff_display(original_text, ai_text, is_original=False)
        right_layout.addWidget(right_display)
        right_panel.setLayout(right_layout)
        
        # Add both panels
        diff_splitter.addWidget(left_panel)
        diff_splitter.addWidget(right_panel)
        diff_splitter.setStretchFactor(0, 1)
        diff_splitter.setStretchFactor(1, 1)
        layout.addWidget(diff_splitter, stretch=1)
        
        # Accept/Decline buttons
        button_layout = QVBoxLayout() if available.width() < 380 else QHBoxLayout()
        if isinstance(button_layout, QHBoxLayout):
            button_layout.addStretch()
        
        accept_btn = QPushButton("✓ Accept Changes")
        accept_btn.setMinimumWidth(150)
        accept_bg = theme_value("plantuml_editor.diff_dialog.accept_bg", "#1e5c1e")
        accept_text = theme_value("plantuml_editor.diff_dialog.accept_text", "#90ee90")
        accept_border = theme_value("plantuml_editor.diff_dialog.accept_border", "#4caf50")
        accept_hover = theme_value("plantuml_editor.diff_dialog.accept_hover", "#2d7a2d")
        accept_btn.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {accept_bg};
                color: {accept_text};
                border: 1px solid {accept_border};
                padding: 8px 16px;
                font-weight: {button_weight};
            }}
            QPushButton:hover {{
                background-color: {accept_hover};
            }}
        """
        )
        accept_btn.clicked.connect(lambda: self._accept_ai_response(ai_text, dialog))
        button_layout.addWidget(accept_btn)
        
        decline_btn = QPushButton("✗ Decline")
        decline_btn.setMinimumWidth(150)
        decline_bg = theme_value("plantuml_editor.diff_dialog.decline_bg", "#5c1e1e")
        decline_text = theme_value("plantuml_editor.diff_dialog.decline_text", "#ff6b6b")
        decline_border = theme_value("plantuml_editor.diff_dialog.decline_border", "#f44336")
        decline_hover = theme_value("plantuml_editor.diff_dialog.decline_hover", "#7a2d2d")
        decline_btn.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {decline_bg};
                color: {decline_text};
                border: 1px solid {decline_border};
                padding: 8px 16px;
                font-weight: {button_weight};
            }}
            QPushButton:hover {{
                background-color: {decline_hover};
            }}
        """
        )
        decline_btn.clicked.connect(dialog.reject)
        button_layout.addWidget(decline_btn)
        
        layout.addLayout(button_layout)
        dialog.setLayout(layout)
        fit_window_to_available_screen(dialog, QSize(1400, 800), parent=self)
        
        if _LOGGING:
            print("[PlantUML] Displaying dialog...")
        
        # Keep a reference to prevent garbage collection
        self._active_diff_dialog = dialog
        
        # Show the dialog
        dialog.exec()

    def _create_diff_display(self, original: str, modified: str, is_original: bool) -> QTextEdit:
        """Create a text display with diff highlighting."""
        display = QTextEdit()
        display.setReadOnly(True)
        diff_bg = theme_value("plantuml_editor.diff_display.bg", "#2d2d2d")
        diff_text = theme_value("plantuml_editor.diff_display.text", "#e0e0e0")
        diff_border = theme_value("plantuml_editor.diff_display.border", "#444444")
        diff_font = theme_value("plantuml_editor.diff_display.font_family", "Courier, monospace")
        diff_size = theme_value("plantuml_editor.diff_display.font_size_px", 10)
        display.setStyleSheet(
            f"""
            QTextEdit {{
                background-color: {diff_bg};
                color: {diff_text};
                border: 1px solid {diff_border};
                padding: 5px;
                font-family: {diff_font};
                font-size: {diff_size}px;
            }}
        """
        )
        
        if is_original:
            # Show original text with removed lines highlighted in red
            display.setPlainText(original)
            self._highlight_diff_lines(display, original, modified, is_added=False)
        else:
            # Show modified text with added lines highlighted in green
            display.setPlainText(modified)
            self._highlight_diff_lines(display, original, modified, is_added=True)
        
        return display

    def _highlight_diff_lines(self, text_edit: QTextEdit, original: str, modified: str, is_added: bool) -> None:
        """Highlight added/removed/changed lines in the text edit."""
        from PySide6.QtGui import QTextCharFormat, QTextBlockFormat, QBrush
        from PySide6.QtGui import QTextCursor as QtgQTextCursor
        
        original_lines = original.splitlines()
        modified_lines = modified.splitlines()
        
        cursor = text_edit.textCursor()
        cursor.movePosition(QtgQTextCursor.MoveOperation.Start)
        
        if is_added:
            # Show modified version with additions highlighted
            for i, line in enumerate(modified_lines):
                if i < len(original_lines):
                    if line != original_lines[i]:
                        # Changed line - orange/yellow
                        fmt = QTextCharFormat()
                        fmt.setBackground(QBrush(theme_color("plantuml_editor.diff.changed_bg", "#645000")))
                        cursor.select(QtgQTextCursor.SelectionType.LineUnderCursor)
                        cursor.setCharFormat(fmt)
                else:
                    # New line - green
                    fmt = QTextCharFormat()
                    fmt.setBackground(QBrush(theme_color("plantuml_editor.diff.added_bg", "#005000")))
                    cursor.select(QtgQTextCursor.SelectionType.LineUnderCursor)
                    cursor.setCharFormat(fmt)
                
                # Move to next line
                if not cursor.movePosition(QtgQTextCursor.MoveOperation.Down):
                    break
        else:
            # Show original version with removals highlighted
            for i, line in enumerate(original_lines):
                if i < len(modified_lines):
                    if line != modified_lines[i]:
                        # Changed line - orange/yellow
                        fmt = QTextCharFormat()
                        fmt.setBackground(QBrush(theme_color("plantuml_editor.diff.changed_bg", "#645000")))
                        cursor.select(QtgQTextCursor.SelectionType.LineUnderCursor)
                        cursor.setCharFormat(fmt)
                else:
                    # Removed line - red
                    fmt = QTextCharFormat()
                    fmt.setBackground(QBrush(theme_color("plantuml_editor.diff.removed_bg", "#500000")))
                    cursor.select(QtgQTextCursor.SelectionType.LineUnderCursor)
                    cursor.setCharFormat(fmt)
                
                # Move to next line
                if not cursor.movePosition(QtgQTextCursor.MoveOperation.Down):
                    break

    def _accept_ai_response(self, ai_text: str, dialog: QDialog) -> None:
        """Accept AI response: replace buffer, save, render."""
        try:
            # Replace entire editor buffer
            self.editor.setPlainText(ai_text)
            
            # Save file
            self._save_file()
            
            # Render diagram
            self._render()
            
            dialog.accept()
        except Exception as exc:
            if _LOGGING:
                print(f"[PlantUML] Accept error: {exc}")
            QMessageBox.critical(self, "Error", f"Failed to accept response: {exc}")

    def _resolve_ai_server_and_model(self) -> Optional[tuple[dict, str]]:
        """Resolve AI server and model configuration."""
        try:
            server_mgr = ServerManager()
        except Exception:
            return None
        server_config: dict = {}
        try:
            default_server_name = config.load_default_ai_server()
        except Exception:
            default_server_name = None
        if default_server_name:
            try:
                server_config = server_mgr.get_server(default_server_name) or {}
            except Exception:
                server_config = {}
        if not server_config:
            try:
                active = server_mgr.get_active_server_name()
                if active:
                    server_config = server_mgr.get_server(active) or {}
            except Exception:
                server_config = {}
        if not server_config:
            try:
                servers = server_mgr.load_servers()
                if servers:
                    server_config = servers[0]
            except Exception:
                server_config = {}
        if not server_config:
            return None
        try:
            model = config.load_default_ai_model()
        except Exception:
            model = None
        if not model:
            model = server_config.get("default_model") or "gpt-3.5-turbo"
        return server_config, model

    def _load_file(self) -> None:
        """Load PlantUML file content into editor."""
        disk_content = ""
        self._disk_revision = None
        try:
            self._disk_revision = read_diagram_revision(self.file_path)
            disk_content = self._disk_revision.content
        except Exception as exc:
            QMessageBox.warning(self, "Error", f"Failed to load file: {exc}")
        self._last_saved_content = disk_content
        content = disk_content
        if not content.strip():
            content = self._default_puml_template()
        if not content:
            content = """@startuml
' PlantUML diagram
' https://plantuml.com/

' Add your diagram here
A -> B: message
B --> A: response
@enduml
"""
        recovered = self._offer_recovery(disk_content)
        if recovered is not None:
            content = recovered
        self.editor.setPlainText(content)
        self._editor_dirty = content != self._last_saved_content
        self.editor.document().setModified(self._editor_dirty)
        self._update_render_status_label()

    def _offer_recovery(self, disk_content: str) -> str | None:
        snapshot = load_recovery(self.file_path)
        if snapshot is None:
            return None
        if snapshot.content == disk_content:
            remove_recovery(self.file_path)
            return None
        changed_note = (
            " The saved file changed after this recovery began, so review both versions carefully."
            if not snapshot.base_matches(disk_content) else ""
        )
        dialog = MergeConflictDialog(
            disk_content,
            snapshot.content,
            str(self.file_path),
            parent=self,
            window_title="Recover Unsaved PlantUML Work",
            title=(
                f"StillPoint found autosaved work for {self.file_path.name}."
                f"{changed_note} Choose a complete version or merge individual changes."
            ),
            local_label="Current saved file",
            remote_label="Autosaved recovery",
            local_action_label="Keep Current",
            remote_action_label="Use Recovery",
        )
        if dialog.exec() != QDialog.Accepted:
            return None
        if dialog.selected_source == "local":
            remove_recovery(self.file_path)
            return None
        return dialog.merged_text()

    def _default_puml_template(self) -> str:
        """Return the first simple_puml template from shortcuts, if available."""
        if self._shortcuts_data:
            first_item = self._shortcuts_data[0]
            if isinstance(first_item, dict):
                template = first_item.get("simple_puml", "")
                if template:
                    return template
        try:
            shortcuts_path = Path(__file__).resolve().parents[1] / "puml_shortcuts.json"
            data = shortcuts_path.read_text(encoding="utf-8")
            shortcuts = json.loads(data)
            if isinstance(shortcuts, list) and shortcuts:
                first_item = shortcuts[0]
                if isinstance(first_item, dict):
                    return first_item.get("simple_puml", "") or ""
        except Exception:
            return ""
        return ""

    def _save_file(self) -> bool:
        return save_diagram_source(self)

    def _is_dirty(self) -> bool:
        return self.editor.toPlainText() != self._last_saved_content

    def _write_recovery_snapshot(self) -> None:
        if not self._is_dirty():
            return
        try:
            write_recovery(
                self.file_path,
                self.editor.toPlainText(),
                self._last_saved_content,
            )
        except OSError as exc:
            self.statusBar().showMessage(f"Could not autosave recovery: {exc}", 5000)

    def _on_editor_changed(self) -> None:
        """Debounce rendering when editor text changes."""
        self._editor_dirty = True
        self._recovery_debounce.start()
        self._update_render_status_label()
        if self._auto_render_enabled:
            self.render_timer.start()

    def _render(self) -> None:
        """Render the PlantUML diagram."""
        self.render_timer.stop()
        if self._closing:
            return
        if not self._window_shown:
            self._startup_render_pending = True
            self._set_preview_loading_state("Generating preview…")
            return
        if self._render_in_progress:
            self._render_requeued = True
            return

        try:
            if not self or not hasattr(self, 'editor'):
                return
            _ = self.editor
        except RuntimeError:
            return

        self._startup_render_pending = False
        self._render_in_progress = True
        self._render_requeued = False
        self._editor_dirty = False
        self._update_render_status_label()
        self._render_request_token += 1
        token = self._render_request_token
        self.render_btn.setText("Generating…")
        initial_render = not self._last_svg and self.preview_pixmap is None
        if initial_render:
            self._set_preview_loading_state("Generating preview…")
        self._show_loading("Rendering diagram...", use_overlay=not initial_render)
        puml_text = self.editor.toPlainText()
        self._run_render_in_background(token, lambda: self.renderer.render_svg(puml_text))

    def _on_background_render_finished(self, token: int, result: object, error: object) -> None:
        if self._closing or token != self._render_request_token:
            return

        self._render_in_progress = False

        try:
            if not self or not hasattr(self, 'preview_label'):
                return
            _ = self.preview_label
        except RuntimeError:
            return

        try:
            if error is not None:
                print(f"[PlantUML Editor] Render exception: {error}", file=__import__('sys').stdout, flush=True)
                error_svg = _generate_error_svg(f"PlantUML render error:\n{error}")
                self._last_svg = error_svg
                self.preview_pixmap = self._svg_to_pixmap(error_svg)
                if self.preview_pixmap:
                    self._update_preview_display()
                self.render_btn.setText("✗ Render")
            elif isinstance(result, RenderResult) and result.success and result.svg_content:
                self._last_svg = result.svg_content
                try:
                    self.preview_pixmap = self._svg_to_pixmap(result.svg_content)
                    if self.preview_pixmap:
                        self._update_preview_display()
                        self.render_btn.setText("✓ Render")
                    else:
                        error_svg = _generate_error_svg("Failed to convert SVG to image")
                        self._last_svg = error_svg
                        self.preview_pixmap = self._svg_to_pixmap(error_svg)
                        if self.preview_pixmap:
                            self._update_preview_display()
                        self.render_btn.setText("✗ Render")
                except Exception as svg_exc:
                    print(f"[PlantUML Editor] SVG error: {svg_exc}", file=__import__('sys').stdout, flush=True)
                    error_svg = _generate_error_svg(f"SVG rendering error:\n{str(svg_exc)}")
                    self._last_svg = error_svg
                    self.preview_pixmap = self._svg_to_pixmap(error_svg)
                    if self.preview_pixmap:
                        self._update_preview_display()
                    self.render_btn.setText("✗ Render")
            else:
                render_result = result if isinstance(result, RenderResult) else None
                error_msg = "Unknown error"
                if render_result is not None:
                    error_msg = render_result.error_message or render_result.stderr or error_msg
                line_num = 0
                try:
                    if "line" in error_msg.lower():
                        import re
                        match = re.search(r'line\s+(\d+)', error_msg.lower())
                        if match:
                            line_num = int(match.group(1))
                except Exception:
                    pass
                error_display = f"PlantUML Error\n\n{error_msg}"
                if render_result and render_result.stderr and render_result.stderr != error_msg:
                    error_display += f"\n\nDetails:\n{render_result.stderr[:500]}"
                error_svg = _generate_error_svg(error_display, line_num)
                self._last_svg = error_svg
                self.preview_pixmap = self._svg_to_pixmap(error_svg)
                if self.preview_pixmap:
                    self._update_preview_display()
                self.render_btn.setText("✗ Render")
        finally:
            self._hide_loading()
            if self._render_requeued and not self._closing:
                QTimer.singleShot(0, self._render)

    def _svg_to_pixmap(self, svg_content: str) -> Optional[QPixmap]:
        """Convert SVG string to QPixmap."""
        try:
            from PySide6.QtSvg import QSvgRenderer
            from PySide6.QtCore import QByteArray
            
            svg_bytes = QByteArray(svg_content.encode("utf-8"))
            renderer = QSvgRenderer(svg_bytes)
            
            if not renderer.isValid():
                return None
            
            size = renderer.defaultSize()
            if not size.isValid():
                size = QSize(800, 600)
            
            pixmap = QPixmap(size)
            pixmap.fill(Qt.white)
            
            from PySide6.QtGui import QPainter
            painter = QPainter(pixmap)
            renderer.render(painter)
            painter.end()
            
            return pixmap
        except Exception:
            return None

    def _update_preview_display(self) -> None:
        """Update the preview label with current pixmap and zoom level."""
        # Check if object still exists
        try:
            if not self or not hasattr(self, 'preview_label') or not self.preview_pixmap:
                return
            test_attr = self.preview_label  # Test if object is still valid
        except RuntimeError:
            return
        
        # Apply zoom
        zoom_factor = max(0.01, 1.0 + (self.preview_zoom_level * 0.1))
        zoom_factor *= getattr(self, "_preview_fit_scale", 1.0)
        size = self.preview_pixmap.size()
        new_size = QSize(max(1, int(size.width() * zoom_factor)), max(1, int(size.height() * zoom_factor)))
        
        self.preview_label.set_diagram(self.preview_pixmap, new_size)

    def _zoom_in_editor(self) -> None:
        """Zoom in editor text."""
        self.editor_zoom_level += 1
        font = self.editor.font()
        font.setPointSize(self._editor_base_point_size + self.editor_zoom_level)
        self.editor.setFont(font)
        try:
            config.save_puml_editor_zoom(self.editor_zoom_level)
        except Exception:
            pass
        if hasattr(self, "_geom_timer"):
            self._geom_timer.start()

    def _zoom_out_editor(self) -> None:
        """Zoom out editor text."""
        if self.editor_zoom_level > -5:  # Min size 6pt
            self.editor_zoom_level -= 1
            font = self.editor.font()
            font.setPointSize(self._editor_base_point_size + self.editor_zoom_level)
            self.editor.setFont(font)
            try:
                config.save_puml_editor_zoom(self.editor_zoom_level)
            except Exception:
                pass
            if hasattr(self, "_geom_timer"):
                self._geom_timer.start()

    def _reset_preview_view(self) -> None:
        """Fit the diagram inside the preview viewport."""
        if not self.preview_pixmap or self.preview_pixmap.isNull():
            return
        viewport = self.preview_scroll.viewport().size()
        image = self.preview_pixmap.size()
        self._preview_fit_scale = min(
            max(1, viewport.width() - 4) / image.width(),
            max(1, viewport.height() - 4) / image.height(),
        )
        self.preview_zoom_level = 0
        self._update_preview_display()
        self.preview_scroll.horizontalScrollBar().setValue(0)
        self.preview_scroll.verticalScrollBar().setValue(0)

    def _zoom_in_preview(self) -> None:
        """Zoom in preview image."""
        self.preview_zoom_level += 1
        try:
            self._update_preview_display()
        except RuntimeError:
            pass
        try:
            config.save_puml_preview_zoom(self.preview_zoom_level)
        except Exception:
            pass
        if hasattr(self, "_geom_timer"):
            self._geom_timer.start()

    def _zoom_out_preview(self) -> None:
        """Zoom out preview image."""
        if self.preview_zoom_level > -10:  # Min zoom
            self.preview_zoom_level -= 1
            try:
                self._update_preview_display()
            except RuntimeError:
                pass
            try:
                config.save_puml_preview_zoom(self.preview_zoom_level)
            except Exception:
                pass
            if hasattr(self, "_geom_timer"):
                self._geom_timer.start()

    def _preview_zoom_anchor_state(self, anchor):
        if not isinstance(anchor, QPointF) or not self.preview_pixmap:
            return None
        displayed = self.preview_label.display_size
        if displayed.isEmpty():
            return None
        viewport_point = QPointF(
            self.preview_label.mapTo(self.preview_scroll.viewport(), anchor.toPoint())
        )
        offset_x = (self.preview_label.width() - displayed.width()) / 2.0
        offset_y = (self.preview_label.height() - displayed.height()) / 2.0
        source = QPointF(
            (anchor.x() - offset_x) * self.preview_pixmap.width() / max(1, displayed.width()),
            (anchor.y() - offset_y) * self.preview_pixmap.height() / max(1, displayed.height()),
        )
        return viewport_point, source

    def _restore_preview_zoom_anchor(self, state) -> None:
        if state is None:
            return
        viewport_point, source = state
        displayed = self.preview_label.display_size
        if displayed.isEmpty() or not self.preview_pixmap:
            return
        offset_x = (self.preview_label.width() - displayed.width()) / 2.0
        offset_y = (self.preview_label.height() - displayed.height()) / 2.0
        target_x = offset_x + source.x() * displayed.width() / max(1, self.preview_pixmap.width())
        target_y = offset_y + source.y() * displayed.height() / max(1, self.preview_pixmap.height())
        self.preview_scroll.horizontalScrollBar().setValue(round(target_x - viewport_point.x()))
        self.preview_scroll.verticalScrollBar().setValue(round(target_y - viewport_point.y()))

    def _on_preview_wheel_zoom(self, delta: int, anchor=None) -> None:
        """Handle Ctrl+MouseWheel zoom on preview."""
        state = self._preview_zoom_anchor_state(anchor)
        if delta > 0:
            self._zoom_in_preview()
        else:
            self._zoom_out_preview()
        self._restore_preview_zoom_anchor(state)

    def _show_export_menu(self) -> None:
        """Show export options menu."""
        menu = QMenu(self)
        apply_menu_theme(menu, self)
        
        export_svg = menu.addAction("Export as SVG...")
        export_svg.triggered.connect(self._export_svg)
        
        export_png = menu.addAction("Export as PNG...")
        export_png.triggered.connect(self._export_png)
        
        menu.addSeparator()
        
        copy_svg = menu.addAction("Copy SVG")
        copy_svg.triggered.connect(self._copy_svg)
        
        copy_png = menu.addAction("Copy PNG")
        copy_png.triggered.connect(self._copy_png)
        
        menu.exec(self.export_btn.mapToGlobal(self.export_btn.rect().bottomLeft()))

    def _show_preview_context_menu(self, pos) -> None:
        """Show right-click menu on preview with copy options."""
        menu = QMenu(self)
        apply_menu_theme(menu, self)
        copy_svg = menu.addAction("Copy SVG")
        copy_svg.triggered.connect(self._copy_svg)
        copy_png = menu.addAction("Copy PNG")
        copy_png.triggered.connect(self._copy_png)
        menu.exec(self.preview_label.mapToGlobal(pos))

    def _export_svg(self) -> None:
        """Export diagram as SVG file."""
        if not hasattr(self, '_last_svg'):
            QMessageBox.warning(self, "No Diagram", "Render the diagram first.")
            return
        
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export as SVG",
            str(self.file_path.with_suffix(".svg")),
            "SVG Files (*.svg)"
        )
        
        if file_path:
            try:
                Path(file_path).write_text(self._last_svg, encoding="utf-8")
                QMessageBox.information(self, "Exported", f"Saved to {file_path}")
            except Exception as exc:
                QMessageBox.critical(self, "Error", f"Failed to export: {exc}")

    def _export_png(self) -> None:
        """Export diagram as PNG file."""
        if not self.preview_pixmap:
            QMessageBox.warning(self, "No Diagram", "Render the diagram first.")
            return
        
        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export as PNG",
            str(self.file_path.with_suffix(".png")),
            "PNG Files (*.png)"
        )
        
        if file_path:
            try:
                self.preview_pixmap.save(file_path, "PNG")
                QMessageBox.information(self, "Exported", f"Saved to {file_path}")
            except Exception as exc:
                QMessageBox.critical(self, "Error", f"Failed to export: {exc}")

    def _copy_svg(self) -> None:
        """Copy SVG to clipboard."""
        if not hasattr(self, '_last_svg'):
            QMessageBox.warning(self, "No Diagram", "Render the diagram first.")
            return
        
        clipboard = QApplication.clipboard()
        clipboard.setText(self._last_svg)
        self.statusBar().showMessage("SVG copied to clipboard", 2000)

    def _copy_png(self) -> None:
        """Copy PNG to clipboard."""
        if not self.preview_pixmap:
            QMessageBox.warning(self, "No Diagram", "Render the diagram first.")
            return
        
        clipboard = QApplication.clipboard()
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        self.preview_pixmap.save(buffer, "PNG")
        png_bytes = bytes(buffer.data())
        mime = QMimeData()
        mime.setData("image/png", png_bytes)
        mime.setImageData(self.preview_pixmap.toImage())
        clipboard.setMimeData(mime)
        self.statusBar().showMessage("PNG copied to clipboard", 2000)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        """Confirm unsaved work and preserve a recovery snapshot on cancellation."""
        if self._is_dirty():
            self._write_recovery_snapshot()
            choice = self._confirm_close_changes()
            if choice == "cancel":
                event.ignore()
                return
            if choice == "save" and not self._save_file():
                event.ignore()
                return
            if choice == "discard":
                remove_recovery(self.file_path)
        self._closing = True
        try:
            self.render_timer.stop()
        except Exception:
            pass
        try:
            if hasattr(self, "_geom_timer"):
                self._geom_timer.stop()
        except Exception:
            pass
        self._recovery_timer.stop()
        self._recovery_debounce.stop()
        self._save_geometry_prefs()
        super().closeEvent(event)

    def _confirm_close_changes(self) -> str:
        box = SaveChangesDialog(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Unsaved PlantUML Changes")
        box.setText(f"Save changes to {self.file_path.name} before closing?")
        box.setInformativeText(
            "A recovery copy has been kept until you save or discard these changes."
        )
        save_button = box.addButton("Save and Close", QMessageBox.AcceptRole)
        discard_button = box.addButton("Discard Changes", QMessageBox.DestructiveRole)
        cancel_button = box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(save_button)
        box.exec()
        if box.clickedButton() is save_button:
            return "save"
        if box.clickedButton() is discard_button:
            return "discard"
        if box.clickedButton() is cancel_button:
            return "cancel"
        return "cancel"
