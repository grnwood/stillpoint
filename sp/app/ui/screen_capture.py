"""Frozen desktop region selection and non-destructive screenshot annotation."""
from __future__ import annotations

import re
import math
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from shiboken6 import isValid
from PySide6.QtCore import QEvent, QMimeData, QObject, QPoint, QPointF, QRect, QRectF, QSettings, QSize, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetricsF, QGuiApplication, QIcon, QKeySequence, QPainter, QPainterPath, QPainterPathStroker, QPen, QPixmap, QPolygonF, QShortcut, QTransform
from PySide6.QtWidgets import (QApplication, QButtonGroup, QColorDialog, QFormLayout,
    QGridLayout, QPlainTextEdit, QFrame, QLabel, QMessageBox, QPushButton, QWidget)

from .keyboard_shortcuts import shortcut_hint, shortcut_modifiers_label
from .global_hotkey_edit import GlobalHotkeyEdit
from .capture_focus import capture_focus_restore
from .capture_files import choose_capture_file, write_image
from .recording_hotkeys import native_hotkey
from .screen_capture_hotkeys import CAPTURE_HOTKEY_KEY, capture_hotkey
from sp.app.screen_capture_companion import ScreenCaptureCompanion


ASSETS = Path(__file__).resolve().parents[2] / "assets"
ANNOTATION_MIME = "application/x-stillpoint-annotation+json"
TOOLBAR_ICONS = {
    "Line": "line.svg", "Arrow": "arrow.svg", "Circle": "circle.svg",
    "Box": "rectangle.svg", "Highlight": "highlight.svg", "Pixelate": "pixelate.svg", "Text overlay": "text.svg", "Color": "colors.svg",
    "Rotate 90° clockwise": "rotate.svg",
    "Undo": "undo.svg", "Copy (Ctrl+C)": "clipboard.svg",
    "Attach (Ctrl+S)": "attachment-paperclip.svg",
    "Save As…": "save-as.svg",
    "Save As… (Ctrl+S)": "save-as.svg",
    "Numbering": "numbering.svg", "Cancel": "cancel.svg", "Select": "select.svg", "Draw": "draw.svg",
}

TOOL_KEYS = {"Draw": "D", "Highlight": "H", "Pixelate": "P", "Numbering": "1", "Select": "V", "Line": "L", "Arrow": "A", "Box": "S", "Circle": "O", "Text overlay": "T"}
ACTION_KEYS = {"Color": "C", "Undo": "U", "Rotate 90° clockwise": "R", "Cancel": "Esc"}


@dataclass(frozen=True)
class TextAnnotation:
    text: str
    size: int = 18


@dataclass(frozen=True)
class HighlightStroke:
    points: tuple
    width: int = 18


def _text_data(value):
    return value if isinstance(value, TextAnnotation) else TextAnnotation(value)


def _text_font(value):
    return QFont("Sans Serif", _text_data(value).size, QFont.Bold)


class ImageSaveKeyFilter(QObject):
    """Claim image editing keys before the main page's shortcuts."""
    def __init__(self, owner, callback, canvas=None, *, close_callback=None):
        super().__init__(owner)
        self.owner = owner
        self.callback = callback
        self.canvas = canvas
        self.close_callback = close_callback
        owner.destroyed.connect(self._detach)
        QApplication.instance().installEventFilter(self)

    def _detach(self):
        # A parent's C++ object is already invalid when destroyed is emitted,
        # but this child filter can still receive nested application events.
        self.owner = self.canvas = None
        self.callback = self.close_callback = None
        app = QApplication.instance()
        if app is not None and isValid(app):
            app.removeEventFilter(self)

    def eventFilter(self, watched, event):
        if self.owner is None or not isValid(self.owner):
            return False
        if (event.type() == QEvent.Quit and sys.platform == "darwin" and self.close_callback is not None
                and self.owner.isVisible() and QApplication.activeWindow() is self.owner):
            event.ignore()
            self.close_callback()
            return True
        if event.type() not in (QEvent.ShortcutOverride, QEvent.KeyPress):
            return False
        if not self.owner.isVisible() or not isinstance(watched, QWidget):
            return False
        # Separate native dialogs keep their own shortcuts. Graphics-proxy
        # canvas widgets have a separate QWidget window and need explicit scope.
        belongs = watched.window() is self.owner
        if not belongs and self.canvas is not None:
            belongs = (watched.window() is self.canvas.window()
                       and (watched is self.canvas or self.canvas.isAncestorOf(watched)))
        if not belongs:
            return False
        modifiers = event.modifiers()
        if (self.close_callback is not None
                and (event.key() == Qt.Key_W or (sys.platform == "darwin" and event.key() == Qt.Key_Q))
                and (modifiers & ~Qt.KeypadModifier) in (Qt.ControlModifier, Qt.MetaModifier)):
            event.accept()
            if event.type() == QEvent.ShortcutOverride and not event.isAutoRepeat():
                self.close_callback()
            return True
        if (event.key() not in (Qt.Key_S, Qt.Key_C, Qt.Key_V) or not modifiers & (Qt.ControlModifier | Qt.MetaModifier)
                or modifiers & (Qt.ShiftModifier | Qt.AltModifier)):
            return False
        callback = self.callback
        if event.key() != Qt.Key_S:
            canvas = self.canvas if self.canvas is not None else self.owner
            # Inline text keeps normal text-selection copy/paste behavior.
            if canvas._text_start is not None:
                return False
            callback = canvas.copy_selection_or_image if event.key() == Qt.Key_C else canvas.paste_annotation
        event.accept()
        if event.type() == QEvent.KeyPress and not event.isAutoRepeat():
            callback()
        return True


class CanvasTextEdit(QPlainTextEdit):
    def __init__(self, overlay, parent):
        super().__init__(parent)
        self.overlay = overlay
        self.setFrameShape(QFrame.NoFrame)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.document().setDocumentMargin(0)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def wheelEvent(self, event):
        if event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            self.overlay._resize_text_from_wheel(event)
        else:
            super().wheelEvent(event)

    def keyPressEvent(self, event):
        modified = event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier)
        if event.key() == Qt.Key_Escape:
            self.overlay._set_tool("Select")
            event.accept()
        elif modified and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.overlay._finish_text()
        elif modified and event.key() == Qt.Key_S:
            self.overlay.save_capture()
        else:
            super().keyPressEvent(event)


class ScreenCapturePreferences(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        form = QFormLayout(self)
        sequence = capture_hotkey(QSettings("StillPoint", "StillPoint"))
        self.hotkey = GlobalHotkeyEdit(QKeySequence.fromString(sequence, QKeySequence.PortableText))
        self.hotkey.setMaximumSequenceLength(1)
        self.hotkey.setClearButtonEnabled(True)
        form.addRow("Capture region hotkey:", self.hotkey)
        hint = QLabel(shortcut_hint("Capture a region, annotate it, then Ctrl+C to copy or Ctrl+S to save."))
        hint.setWordWrap(True)
        form.addRow(hint)

    def save(self):
        sequence = self.hotkey.keySequence().toString(QKeySequence.PortableText)
        if sequence and (not re.fullmatch(r"(?:(?:Ctrl|Alt|Shift|Meta)\+)+[A-Za-z0-9]", sequence)
                         or not any(mod in sequence for mod in ("Ctrl+", "Alt+", "Meta+"))):
            QMessageBox.warning(self, "Capture hotkey", f"Choose one letter or number with {shortcut_modifiers_label()} (and optionally Shift), or clear the shortcut to disable it.")
            return False
        QSettings("StillPoint", "StillPoint").setValue(CAPTURE_HOTKEY_KEY, native_hotkey(sequence))
        return True


class ScreenCaptureOverlay(QWidget):
    attachmentSaved = Signal(str)
    captureClosed = Signal()

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted() and not getattr(self, "_close_notified", False):
            self._close_notified = True
            self.captureClosed.emit()
        restore = getattr(self, "_restore_capture_focus", None)
        if event.isAccepted() and restore is not None:
            self._restore_capture_focus = None
            # Let Qt finish removing the overlay before handing activation back.
            QTimer.singleShot(50, restore)

    def __init__(self, desktop, geometry, save_image=None, parent=None):
        super().__init__(parent, Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setGeometry(geometry)
        self.desktop = desktop
        self._rotated_image = None
        self.save_image = save_image
        self.selection = QRect()
        self._anchor = None
        self._current = None
        self._stroke_points = []
        self._straight_stroke = False
        self._selected = False
        self.annotations = []
        self._history = []
        self._redo_history = []
        self._selected_annotation = None
        self._drag_original = None
        self._drag_snapshot = None
        self._text_size = 18
        self._highlight_width = 18
        self._pixelate_width = 36
        self._brush_position = None
        self.setMouseTracking(True)
        self._text_index = None
        self._text_before = None
        self._text_start = None
        self._text_color = None
        self.tool = "Line"
        self.settings = QSettings("StillPoint", "StillPoint")
        self.color = QColor(self.settings.value("screenCapture/color", "#ff0000"))
        if not self.color.isValid():
            self.color = QColor("#ff0000")
        self.highlight_color = QColor(self.settings.value("screenCapture/highlightColor", "#ffff00"))
        if not self.highlight_color.isValid():
            self.highlight_color = QColor("#ffff00")
        self.setCursor(Qt.CrossCursor)
        self.toolbar = QWidget(self)
        self.toolbar.setCursor(Qt.ArrowCursor)
        self.toolbar.setStyleSheet(
            "QWidget {background: #252525; color: white;} "
            "QPushButton {padding: 6px; border: 1px solid #777;} "
            "QPushButton:checked {background: #555;} "
            "QPushButton:pressed, QPushButton[captureActionFlash=true] "
            "{background: #777; border-color: #ddd;}"
        )
        row = QGridLayout(self.toolbar)
        column = 0
        self.tools = QButtonGroup(self)
        self.tool_buttons = {}
        for tool in ("Select", "Draw", "Highlight", "Pixelate", "Line", "Arrow", "Circle", "Box", "Numbering", "Text overlay"):
            button = self._toolbar_button(tool)
            button.setCheckable(True)
            button.setChecked(tool == self.tool)
            button.clicked.connect(lambda checked=False, name=tool: self._set_tool(name))
            self.tools.addButton(button)
            self.tool_buttons[tool] = button
            row.addWidget(button, column // 8, column % 8)
            column += 1
        actions = [("Color", self.choose_color), ("Undo", self.undo),
                   ("Rotate 90° clockwise", self.rotate_image), ("Copy (Ctrl+C)", self.copy_image)]
        actions.extend(self._save_actions())
        actions.append(("Cancel", self.close))
        for label, callback in actions:
            button = self._toolbar_button(label)
            button.clicked.connect(callback)
            row.addWidget(button, column // 8, column % 8)
            column += 1
        self.brush_size_label = QLabel(self.toolbar)
        self.brush_size_label.setAlignment(Qt.AlignCenter)
        self.brush_size_label.setMinimumWidth(68)
        self.brush_size_label.setAccessibleName("Brush size")
        row.addWidget(self.brush_size_label, column // 8, column % 8)
        self.brush_size_label.hide()
        self.toolbar.hide()
        self.text_frame = QWidget(self)
        self.text_frame.setStyleSheet("background: transparent; border: 1px dashed #00bfff;")
        self.text_editor = CanvasTextEdit(self, self.text_frame)
        self.text_editor.textChanged.connect(self._layout_text_editor)
        self.text_smaller = QPushButton("−", self.text_frame)
        self.text_larger = QPushButton("+", self.text_frame)
        for button, delta in ((self.text_smaller, -2), (self.text_larger, 2)):
            button.setCursor(Qt.ArrowCursor)
            button.setFixedSize(22, 22)
            button.setFocusPolicy(Qt.NoFocus)
            button.setStyleSheet("background: #252525; color: white; border: 1px solid #777;")
            button.clicked.connect(lambda checked=False, step=delta: self._change_text_size(step))
        self.text_smaller.setToolTip(shortcut_hint("Decrease text size (Ctrl+scroll)"))
        self.text_larger.setToolTip(shortcut_hint("Increase text size (Ctrl+scroll)"))
        self.text_smaller.setAccessibleName("Decrease text size")
        self.text_larger.setAccessibleName("Increase text size")
        self.text_frame.hide()
        self.setFocusPolicy(Qt.StrongFocus)
        self.hint = QLabel("Drag to select a region · Esc to cancel", self)
        self.hint.setStyleSheet("background: #252525; color: white; padding: 8px;")
        self.hint.adjustSize()
        self.hint.move(20, 20)
        for key, callback in (("Ctrl+C", self.copy_selection_or_image), ("Ctrl+V", self.paste_annotation), ("Ctrl+S", self.save_capture),
                              ("Ctrl+Z", self.undo), ("Escape", self.close),
                              ("C", self.choose_color), ("U", self.undo), ("Y", self.redo), ("R", self.rotate_image),
                              ("Ctrl+Shift+Z", self.redo), ("Ctrl+Y", self.redo)):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(callback)
            if key == "R":
                shortcut.setAutoRepeat(False)

        for tool, key in TOOL_KEYS.items():
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(lambda name=tool: self._set_tool(name))
        self._save_keys = ImageSaveKeyFilter(self, self.save_capture)

    def _save_actions(self):
        if self.save_image is not None:
            return [("Attach (Ctrl+S)", self.save_attachment), ("Save As…", self.save_as)]
        return [("Save As… (Ctrl+S)", self.save_as)]

    def _toolbar_button(self, label):
        button = QPushButton()
        button.setCursor(Qt.ArrowCursor)
        flash_timer = QTimer(button, singleShot=True, interval=180)
        def flash(active):
            button.setProperty("captureActionFlash", active)
            button.style().unpolish(button)
            button.style().polish(button)
            button.update()
        def clicked():
            if not button.isCheckable():
                flash(True)
                button.repaint()
                flash_timer.start()
        flash_timer.timeout.connect(lambda: flash(False))
        button.clicked.connect(clicked)
        key = TOOL_KEYS.get(label) or ACTION_KEYS.get(label)
        button.setToolTip(shortcut_hint(f"{label} ({key})" if key else label))
        if label in ("Highlight", "Pixelate"):
            button.setToolTip(shortcut_hint(f"{label} ({key}) · Ctrl+scroll to change size"))
        if label in ("Line", "Arrow", "Highlight", "Pixelate"):
            button.setToolTip(button.toolTip() + " · Shift+drag for horizontal/vertical")
        button.setAccessibleName(shortcut_hint(label))
        asset = TOOLBAR_ICONS.get(label)
        if asset:
            icon = QIcon(str(ASSETS / asset))
            # All assets, including the palette, need light strokes on the dark bar.
            pixmap = icon.pixmap(QSize(24, 24))
            painter = QPainter(pixmap)
            painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
            painter.fillRect(pixmap.rect(), QColor("#ffffff"))
            painter.end()
            icon = QIcon(pixmap)
            button.setIcon(icon)
            button.setIconSize(QSize(24, 24))
            button.setFixedSize(40, 40)
        else:
            button.setText(shortcut_hint(label))
            button.setMinimumHeight(40)
        return button

    def _set_tool(self, tool):
        self._finish_text()
        self._finish_move()
        self._anchor = None
        self._selected_annotation = None
        self.tool = tool
        self.setCursor(Qt.ArrowCursor if tool == "Select" else Qt.CrossCursor)
        self.tool_buttons[tool].setChecked(True)
        self._update_brush_indicator()
        self.update()

    def _update_brush_indicator(self):
        width = self._highlight_width if self.tool == "Highlight" else self._pixelate_width
        self.brush_size_label.setText(f"{width} px")
        self.brush_size_label.setToolTip(shortcut_hint("Ctrl+scroll to change brush size"))
        self.brush_size_label.setVisible(self.tool in ("Highlight", "Pixelate"))
        if self._selected:
            self._position_toolbar()
        else:
            self.toolbar.adjustSize()

    def _brush_bounds(self):
        if (self.tool not in ("Highlight", "Pixelate") or not self._selected
                or self._brush_position is None or not self.selection.contains(self._brush_position.toPoint())):
            return QRectF()
        width = self._highlight_width if self.tool == "Highlight" else self._pixelate_width
        return QRectF(self._brush_position.x() - width / 2, self._brush_position.y() - width / 2, width, width)

    def _begin_text(self, point, index=None):
        self._finish_text()
        self._finish_move()
        self._anchor = None
        self._selected_annotation = None
        self._text_before = list(self.annotations)
        self._text_index = index
        self._text_start = QPointF(point)
        self._text_color = QColor(self.color)
        payload = TextAnnotation("", self._text_size)
        if index is not None:
            _, self._text_start, _, self._text_color, value = self.annotations[index]
            payload = _text_data(value)
            self._text_size = payload.size
        for shortcut in self.findChildren(QShortcut):
            shortcut.setEnabled(False)
        self.text_editor.setPlainText(payload.text)
        self._layout_text_editor()
        self.text_frame.show()
        self.text_frame.raise_()
        self.text_editor.setFocus()
        cursor = self.text_editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.text_editor.setTextCursor(cursor)
        self.update()

    def _layout_text_editor(self):
        if self._text_start is None:
            return
        payload = TextAnnotation(self.text_editor.toPlainText(), self._text_size)
        font = _text_font(payload)
        self.text_editor.setFont(font)
        self.text_editor.setStyleSheet(f"background: transparent; color: {self._text_color.name()}; border: none;")
        metrics = QFontMetricsF(font)
        lines = payload.text.split("\n")
        width = max(90, math.ceil(max((metrics.horizontalAdvance(line) for line in lines), default=0)) + 12)
        height = math.ceil(metrics.lineSpacing() * len(lines)) + 8
        x = max(self.selection.left(), round(self._text_start.x()) - 4)
        y = max(self.selection.top(), round(self._text_start.y() - metrics.ascent()) - 26)
        width = max(50, min(width, self.selection.right() - x + 1))
        height = max(24, min(height, self.selection.bottom() - y - 26))
        self.text_frame.setGeometry(x, y, width, height + 28)
        self.text_editor.setGeometry(4, 26, max(1, width-8), height)
        self.text_smaller.move(max(0, width-48), 2)
        self.text_larger.move(max(24, width-24), 2)
        # The stored baseline matches the editor's text position after clamping.
        self._text_start = QPointF(x+4, y+26+metrics.ascent())

    def _finish_text(self):
        if self._text_start is None:
            return
        text = self.text_editor.toPlainText()
        if text:
            annotation = ("Text overlay", QPointF(self._text_start), QPointF(self._text_start),
                          QColor(self._text_color), TextAnnotation(text, self._text_size))
            if self._text_index is None:
                self.annotations.append(annotation)
            else:
                self.annotations[self._text_index] = annotation
        elif self._text_index is not None:
            self.annotations.pop(self._text_index)
        if self.annotations != self._text_before:
            self._record_history(self._text_before)
        self._text_start = None
        self._text_index = None
        self._text_before = None
        self.text_frame.hide()
        for shortcut in self.findChildren(QShortcut):
            shortcut.setEnabled(True)
        self.setFocus()
        self.update()

    def _change_text_size(self, delta):
        self._text_size = max(8, min(144, self._text_size + delta))
        self._layout_text_editor()
        if self._text_start is not None:
            self.text_editor.setFocus()

    def _resize_text_from_wheel(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta:
            self._change_text_size(2 if delta > 0 else -2)
        event.accept()

    def wheelEvent(self, event):
        if self._text_start is not None and event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            self._resize_text_from_wheel(event)
        elif self.tool == "Highlight" and event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            self._resize_highlight_from_wheel(event)
        elif self.tool == "Pixelate" and event.modifiers() & (Qt.ControlModifier | Qt.MetaModifier):
            self._resize_pixelate_from_wheel(event)
        else:
            super().wheelEvent(event)

    def _resize_highlight_from_wheel(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta:
            self._highlight_width = max(4, min(144, self._highlight_width + (2 if delta > 0 else -2)))
            self.tool_buttons["Highlight"].setToolTip(
                shortcut_hint(f"Highlight (H) · {self._highlight_width} px · Ctrl+scroll to change thickness · Shift+drag for horizontal/vertical"))
            self._update_brush_indicator()
            self.update()
        event.accept()

    def _stroke_payload(self):
        points = (self._anchor, self._current) if self._straight_stroke else tuple(self._stroke_points)
        if self.tool == "Highlight":
            return HighlightStroke(points, self._highlight_width)
        if self.tool == "Pixelate":
            return HighlightStroke(points, self._pixelate_width)
        return tuple(self._stroke_points) if self.tool == "Draw" else ""

    def _resize_pixelate_from_wheel(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta:
            self._pixelate_width = max(12, min(144, self._pixelate_width + (4 if delta > 0 else -4)))
            self.tool_buttons["Pixelate"].setToolTip(
                shortcut_hint(f"Pixelate (P) · {self._pixelate_width} px · Ctrl+scroll to change size · Shift+drag for horizontal/vertical"))
            self._update_brush_indicator()
            self.update()
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if self._selected and event.button() == Qt.LeftButton and self.selection.contains(event.position().toPoint()):
            index = self._hit_annotation(event.position())
            if index is not None and self.annotations[index][0] == "Text overlay":
                self._begin_text(event.position(), index)
                return
        super().mouseDoubleClickEvent(event)

    def _active_color(self):
        return self.highlight_color if self.tool == "Highlight" else self.color

    def choose_color(self):
        highlighting = self.tool == "Highlight"
        color = QColorDialog.getColor(self._active_color(), self,
                                      "Highlight color" if highlighting else "Annotation color")
        if color.isValid():
            if highlighting:
                self.highlight_color = color
            else:
                self.color = color
            key = "screenCapture/highlightColor" if highlighting else "screenCapture/color"
            self.settings.setValue(key, color.name(QColor.HexArgb))
            self.update()

    def _snapshot(self, annotations):
        return list(annotations), self._rotated_image, QRect(self.selection)

    def _record_history(self, annotations):
        self._history.append(self._snapshot(annotations))
        self._redo_history.clear()

    def _restore_snapshot(self, snapshot):
        annotations, image, selection = snapshot
        geometry_changed = self._rotated_image is not image or self.selection != selection
        self.annotations, self._rotated_image, self.selection = annotations, image, selection
        if geometry_changed:
            self._rotation_geometry_changed()
        self.update()

    def undo(self):
        self._finish_text()
        self._finish_move()
        self._anchor = None
        self._selected_annotation = None
        if self._history:
            self._redo_history.append(self._snapshot(self.annotations))
            self._restore_snapshot(self._history.pop())
        elif self.annotations:
            self._redo_history.append(self._snapshot(self.annotations))
            self.annotations.pop()
            self.update()

    def redo(self):
        self._finish_text()
        self._finish_move()
        self._anchor = None
        self._selected_annotation = None
        if self._redo_history:
            self._history.append(self._snapshot(self.annotations))
            self._restore_snapshot(self._redo_history.pop())

    def rotate_image(self):
        self._finish_move()
        image = self.rendered_image()
        if image is None or image.isNull():
            return
        self._record_history(self.annotations)
        self._rotated_image = image.transformed(QTransform().rotate(90))
        self.annotations = []
        self._selected_annotation = None
        self._anchor = None
        self.selection = self._rotated_selection(self._rotated_image)
        self._rotation_geometry_changed()
        self.update()

    def _rotated_selection(self, image):
        size = image.deviceIndependentSize().toSize()
        if size.width() > self.width() or size.height() > self.height():
            size.scale(self.size(), Qt.KeepAspectRatio)
        area = QRect(self.selection.topLeft(), size)
        area.moveLeft(min(area.left(), self.width() - area.width()))
        area.moveTop(min(area.top(), self.height() - area.height()))
        return area

    def _rotation_geometry_changed(self):
        self._brush_position = None
        self._position_toolbar()

    @staticmethod
    def _annotation_path(annotation):
        tool, start, end, color, text = annotation
        path = QPainterPath()
        rect = QRectF(start, end).normalized()
        if tool == "Draw":
            if len(text) > 1:
                path.moveTo(text[0])
                for point in text[1:]:
                    path.lineTo(point)
            else:
                path.addEllipse(start, 1.5, 1.5)
        elif tool in ("Line", "Arrow"):
            path.moveTo(start)
            path.lineTo(end)
            if tool == "Arrow":
                angle = math.atan2(end.y() - start.y(), end.x() - start.x())
                path.addPolygon(QPolygonF([end, end - QPointF(math.cos(angle - .5) * 16, math.sin(angle - .5) * 16),
                                                end - QPointF(math.cos(angle + .5) * 16, math.sin(angle + .5) * 16)]))
                path.closeSubpath()
        elif tool == "Circle":
            path.addEllipse(rect)
        elif tool in ("Highlight", "Pixelate"):
            if len(text.points) > 1:
                path.moveTo(text.points[0])
                for point in text.points[1:]:
                    path.lineTo(point)
                stroker = QPainterPathStroker()
                stroker.setWidth(text.width)
                stroker.setCapStyle(Qt.RoundCap)
                stroker.setJoinStyle(Qt.RoundJoin)
                path = stroker.createStroke(path)
            else:
                path.addEllipse(start, text.width / 2, text.width / 2)
        elif tool == "Box":
            path.addRect(rect)
        elif tool == "Numbering":
            path.addEllipse(start, 16, 16)
        elif tool == "Text overlay":
            data = _text_data(text)
            metrics = QFontMetricsF(_text_font(data))
            for number, line in enumerate(data.text.split("\n")):
                path.addRect(metrics.boundingRect(line).translated(start + QPointF(0, number * metrics.lineSpacing())))
        return path

    def _hit_annotation(self, point):
        stroker = QPainterPathStroker()
        stroker.setWidth(12)
        # The last drawn element is visually on top and gets picked first.
        for index in range(len(self.annotations) - 1, -1, -1):
            path = self._annotation_path(self.annotations[index])
            annotation = self.annotations[index]
            filled = annotation[0] != "Draw" or len(annotation[4]) == 1
            if ((filled and path.contains(point))
                    or stroker.createStroke(path).contains(point)):
                return index
        return None

    def _finish_move(self):
        if self._drag_snapshot is not None and self.annotations != self._drag_snapshot:
            self._record_history(self._drag_snapshot)
        self._drag_original = None
        self._drag_snapshot = None

    def _move_annotation(self, point):
        if self._drag_original is None:
            return
        delta = point - self._anchor
        bounds = self._annotation_path(self._drag_original).boundingRect().adjusted(-1.5, -1.5, 1.5, 1.5)
        region = QRectF(self.selection)
        # Keep the entire element in the screenshot where it fits. Oversized
        # text can still move, with its visible extent bounded by the region.
        def clamp(value, low, high):
            return max(min(low, high), min(max(low, high), value))
        delta = QPointF(clamp(delta.x(), region.left() - bounds.left(), region.right() - bounds.right()),
                        clamp(delta.y(), region.top() - bounds.top(), region.bottom() - bounds.bottom()))
        tool, start, end, color, text = self._drag_original
        if tool == "Draw":
            text = tuple(point + delta for point in text)
        elif tool in ("Highlight", "Pixelate"):
            text = HighlightStroke(tuple(point + delta for point in text.points), text.width)
        self.annotations[self._selected_annotation] = (tool, start + delta, end + delta, color, text)

    @staticmethod
    def draw_annotation(painter, annotation, desktop=None, source_rect=None):
        tool, start, end, color, text = annotation
        painter.setPen(QPen(color, 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.setBrush(Qt.NoBrush)
        rect = QRectF(start, end).normalized()
        if tool == "Draw":
            if len(text) > 1:
                painter.drawPath(ScreenCaptureOverlay._annotation_path(annotation))
            else:
                painter.drawPoint(start)
        elif tool in ("Line", "Arrow"):
            painter.drawLine(start, end)
            if tool == "Arrow":
                angle = math.atan2(end.y() - start.y(), end.x() - start.x())
                painter.setBrush(color)
                painter.drawPolygon(QPolygonF([end, end - QPointF(math.cos(angle - .5) * 16, math.sin(angle - .5) * 16),
                                                       end - QPointF(math.cos(angle + .5) * 16, math.sin(angle + .5) * 16)]))
        elif tool == "Circle":
            painter.drawEllipse(rect)
        elif tool == "Box":
            painter.drawRect(rect)
        elif tool == "Highlight":
            highlight = QColor(color)
            highlight.setAlphaF(highlight.alphaF() * .3)
            painter.setPen(Qt.NoPen)
            painter.setBrush(highlight)
            painter.drawPath(ScreenCaptureOverlay._annotation_path(annotation))
        elif tool == "Pixelate" and desktop is not None:
            path = ScreenCaptureOverlay._annotation_path(annotation)
            if source_rect is None:
                source_rect = QRect(QPoint(), desktop.deviceIndependentSize().toSize())
            bounds = path.boundingRect().toAlignedRect().intersected(source_rect)
            if not bounds.isEmpty():
                scale_x = desktop.width() / source_rect.width()
                scale_y = desktop.height() / source_rect.height()
                source = desktop.copy(QRect(round((bounds.x() - source_rect.x()) * scale_x),
                    round((bounds.y() - source_rect.y()) * scale_y),
                    max(1, round(bounds.width() * scale_x)), max(1, round(bounds.height() * scale_y))))
                if isinstance(source, QPixmap):
                    source = source.toImage()
                # Average away fine details, then enlarge with hard mosaic edges.
                block = max(12, text.width // 2)
                mosaic = source.scaled(max(1, math.ceil(bounds.width() / block)),
                    max(1, math.ceil(bounds.height() / block)), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
                painter.save()
                painter.setClipPath(path, Qt.IntersectClip)
                painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
                painter.drawImage(QRectF(bounds), mosaic)
                painter.restore()
        else:
            painter.setFont(QFont("Sans Serif", 18, QFont.Bold))
            if tool == "Numbering":
                painter.setBrush(color)
                painter.drawEllipse(start, 16, 16)
                painter.setPen(Qt.white)
                painter.drawText(QRectF(start.x()-16, start.y()-16, 32, 32), Qt.AlignCenter, text)
            else:
                data = _text_data(text)
                painter.setFont(_text_font(data))
                metrics = QFontMetricsF(painter.font())
                for number, line in enumerate(data.text.split("\n")):
                    painter.drawText(start + QPointF(0, number * metrics.lineSpacing()), line)

    def _draw_annotation(self, painter, annotation):
        if self._rotated_image is None:
            self.draw_annotation(painter, annotation, self.desktop)
        else:
            self.draw_annotation(painter, annotation, self._rotated_image, self.selection)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(self.rect(), self.desktop)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 145))
        if not self.selection.isEmpty():
            painter.save()
            painter.setClipRect(self.selection)
            if self._rotated_image is None:
                painter.drawPixmap(self.rect(), self.desktop)
            else:
                painter.drawImage(self.selection, self._rotated_image)
            painter.setRenderHint(QPainter.Antialiasing)
            for index, annotation in enumerate(self.annotations):
                if self._text_start is None or index != self._text_index:
                    self._draw_annotation(painter, annotation)
            if self.tool == "Select" and self._selected_annotation is not None:
                bounds = self._annotation_path(self.annotations[self._selected_annotation]).boundingRect().adjusted(-5, -5, 5, 5)
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(QColor("#00bfff"), 1, Qt.DashLine))
                painter.drawRect(bounds)
            if self._selected and self._anchor is not None and self.tool != "Select":
                payload = self._stroke_payload()
                self._draw_annotation(painter, (self.tool, self._anchor, self._current, self._active_color(), payload))
            painter.restore()
            painter.setPen(QPen(Qt.white, 1, Qt.DashLine))
            painter.drawRect(self.selection.adjusted(0, 0, -1, -1))
        bounds = self._brush_bounds()
        if not bounds.isEmpty():
            painter.save()
            painter.setClipRect(self.selection)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setBrush(Qt.NoBrush)
            # Two contrasting outlines remain visible over light and dark images.
            painter.setPen(QPen(Qt.black, 3))
            painter.drawEllipse(bounds)
            painter.setPen(QPen(Qt.white, 1))
            painter.drawEllipse(bounds)
            painter.restore()

    def leaveEvent(self, event):
        self._brush_position = None
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        if self._text_start is not None:
            self._set_tool("Select")
            return
        point = event.position().toPoint()
        if self._selected and not self.selection.contains(point):
            return
        self._anchor = QPointF(point)
        self._current = self._anchor
        self._raw_current = self._anchor
        self._straight_stroke = False
        self._stroke_points = [self._anchor]
        if self._selected and self.tool == "Select":
            self._selected_annotation = self._hit_annotation(QPointF(point))
            if self._selected_annotation is not None:
                self._drag_original = self.annotations[self._selected_annotation]
                self._drag_snapshot = list(self.annotations)
            else:
                self._anchor = None
            self.update()
            return
        if self._selected and self.tool == "Text overlay":
            index = self._hit_annotation(QPointF(point))
            if index is not None and self.annotations[index][0] != "Text overlay":
                index = None
            self._begin_text(point, index)
            return
        if self._selected and self.tool == "Numbering":
            text = str(1 + sum(a[0] == "Numbering" for a in self.annotations))
            self._record_history(list(self.annotations))
            self.annotations.append((self.tool, self._anchor, self._anchor, QColor(self.color), text))
            self._anchor = None
            self.update()

    def mouseMoveEvent(self, event):
        self._brush_position = event.position()
        if self.tool in ("Highlight", "Pixelate"):
            self.update()
        if self._anchor is None:
            return
        if self._selected and self.tool == "Select":
            self._move_annotation(event.position())
            self.update()
            return
        self._update_stroke_position(event.position(), event.modifiers())

    def _update_stroke_position(self, position, modifiers):
        point = position.toPoint()
        bounds = self.selection if self._selected else self.rect()
        point = QPoint(max(bounds.left(), min(bounds.right(), point.x())),
                       max(bounds.top(), min(bounds.bottom(), point.y())))
        self._raw_current = QPointF(point)
        self._current = QPointF(point)
        self._straight_stroke = bool(self._selected and modifiers & Qt.ShiftModifier
                                     and self.tool in ("Line", "Arrow", "Highlight", "Pixelate"))
        if self._straight_stroke:
            delta = self._raw_current - self._anchor
            if abs(delta.x()) >= abs(delta.y()):
                self._current.setY(self._anchor.y())
            else:
                self._current.setX(self._anchor.x())
        if self._selected and self.tool in ("Highlight", "Pixelate"):
            self._brush_position = self._current
        # Retain the actual path so releasing Shift restores freehand drawing.
        if self._selected and self.tool in ("Draw", "Highlight", "Pixelate") and self._stroke_points[-1] != self._raw_current:
            self._stroke_points.append(self._raw_current)
        if not self._selected:
            self.selection = QRect(self._anchor.toPoint(), point).normalized().intersected(self.rect())
        self.update()

    def keyPressEvent(self, event):
        if (event.key() == Qt.Key_Shift and self._anchor is not None and self._selected
                and self.tool in ("Line", "Arrow", "Highlight", "Pixelate")):
            self._update_stroke_position(self._raw_current, event.modifiers() | Qt.ShiftModifier)
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key_Shift and self._anchor is not None and self._straight_stroke:
            self._update_stroke_position(self._raw_current, event.modifiers() & ~Qt.ShiftModifier)
            event.accept()
            return
        super().keyReleaseEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or self._anchor is None:
            return
        self.mouseMoveEvent(event)
        if self._selected and self.tool == "Select":
            self._finish_move()
        elif self._selected:
            self._record_history(list(self.annotations))
            payload = self._stroke_payload()
            self.annotations.append((self.tool, self._anchor, self._current, QColor(self._active_color()), payload))
        elif self.selection.width() >= 3 and self.selection.height() >= 3:
            self._selected = True
            self.hint.hide()
            self._position_toolbar()
            self.toolbar.show()
        self._anchor = None
        self._straight_stroke = False
        self.update()

    def _position_toolbar(self):
        self.toolbar.adjustSize()
        selection = self.selection
        width, height = self.toolbar.width(), self.toolbar.height()
        gap = 8
        # Try the side facing away from the nearest display edge first.
        candidates = (
            (selection.top(), selection.left(), selection.bottom() + 1 + gap),
            (self.height() - selection.bottom() - 1, selection.left(), selection.top() - height - gap),
            (selection.left(), selection.right() + 1 + gap, selection.top()),
            (self.width() - selection.right() - 1, selection.left() - width - gap, selection.top()),
        )
        max_x, max_y = max(0, self.width() - width), max(0, self.height() - height)
        positions = [
            QPoint(min(max(x, 0), max_x), min(max(y, 0), max_y))
            for _, x, y in sorted(candidates, key=lambda candidate: candidate[0])
        ]

        def overlap(position):
            intersection = selection.intersected(QRect(position, self.toolbar.size()))
            return intersection.width() * intersection.height()

        self.toolbar.move(min(positions, key=overlap))

    def rendered_image(self):
        self._finish_text()
        if not self._selected:
            return None
        scale = self.desktop.devicePixelRatio()
        if self._rotated_image is None:
            image = self.desktop.toImage().copy(QRect(int(self.selection.x()*scale), int(self.selection.y()*scale),
                                                    int(self.selection.width()*scale), int(self.selection.height()*scale)))
        else:
            image = self._rotated_image.copy()
        image.setDevicePixelRatio(scale)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing)
        if self._rotated_image is not None:
            painter.scale(image.width() / (scale * self.selection.width()),
                          image.height() / (scale * self.selection.height()))
        painter.translate(-self.selection.x(), -self.selection.y())
        painter.setClipRect(self.selection)
        for annotation in self.annotations:
            self._draw_annotation(painter, annotation)
        painter.end()
        return image

    def copy_selection_or_image(self):
        index = self._selected_annotation
        if index is None or not 0 <= index < len(self.annotations):
            self.copy_image()
            return
        self._finish_move()
        tool, start, end, color, payload = self.annotations[index]
        origin = QPointF(self.selection.topLeft())
        def point(value):
            value = value - origin
            return [value.x(), value.y()]
        if tool == "Draw":
            payload = [point(value) for value in payload]
        elif tool in ("Highlight", "Pixelate"):
            payload = {"points": [point(value) for value in payload.points], "width": payload.width}
        elif tool == "Text overlay":
            data = _text_data(payload)
            payload = {"text": data.text, "size": data.size}
        mime = QMimeData()
        mime.setData(ANNOTATION_MIME, json.dumps({"tool": tool, "start": point(start),
            "end": point(end), "color": color.name(QColor.HexArgb), "payload": payload}).encode())
        QApplication.clipboard().setMimeData(mime)
        self._paste_data = None

    def paste_annotation(self):
        if not self._selected or self._text_start is not None:
            return
        raw = bytes(QApplication.clipboard().mimeData().data(ANNOTATION_MIME))
        if not raw:
            return
        try:
            data = json.loads(raw)
            tool, payload = data["tool"], data["payload"]
            if tool not in TOOL_KEYS or tool == "Select":
                return
            def point(value):
                x, y = value
                if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (x, y)):
                    raise ValueError("Invalid annotation position")
                return QPointF(x, y) + QPointF(self.selection.topLeft())
            start, end = point(data["start"]), point(data["end"])
            color = QColor(data["color"])
            if not color.isValid():
                return
            if tool == "Draw":
                payload = tuple(point(value) for value in payload)
            elif tool in ("Highlight", "Pixelate"):
                if not isinstance(payload["width"], int) or not 4 <= payload["width"] <= 144:
                    return
                payload = HighlightStroke(tuple(point(value) for value in payload["points"]), payload["width"])
            elif tool == "Text overlay":
                if not isinstance(payload["text"], str) or not 1 <= payload["size"] <= 512:
                    return
                payload = TextAnnotation(payload["text"], int(payload["size"]))
            elif not isinstance(payload, str):
                return
        except (ValueError, TypeError, KeyError, OverflowError):
            return
        self._set_tool("Select")
        count = getattr(self, "_paste_count", 0) + 1 if getattr(self, "_paste_data", None) == raw else 1
        self._paste_data, self._paste_count = raw, count
        annotation = (tool, start, end, color, payload)
        self._record_history(list(self.annotations))
        self.annotations.append(annotation)
        self._selected_annotation = len(self.annotations) - 1
        self._anchor = QPointF()
        self._drag_original = annotation
        self._move_annotation(QPointF(16 * count, 16 * count))
        self._drag_original = None
        self._anchor = None
        self.update()

    def copy_image(self):
        image = self.rendered_image()
        if image is not None:
            try:
                callback = getattr(self, "_copy_capture_image", None)
                if callback is not None:
                    callback(image)
                else:
                    QApplication.clipboard().setImage(image)
            except Exception as exc:
                QMessageBox.warning(self, "Could not copy capture", str(exc))
                return
            self.close()

    def save_capture(self):
        if self.save_image is None:
            self.save_as()
        else:
            self.save_attachment()

    def save_as(self):
        from datetime import datetime

        image = self.rendered_image()
        if image is None:
            return
        destination = choose_capture_file(self, "Save screen capture",
                                          f"capture-{datetime.now():%Y-%m-%d_%H-%M-%S}.png",
                                          "PNG image (*.png)")
        if destination is None:
            return
        try:
            write_image(image, destination, "PNG")
        except OSError as exc:
            QMessageBox.warning(self, "Could not save capture", str(exc))
            return
        # Remove the interactive layer immediately. Native save-panel cleanup
        # must not leave a live selector waiting on a queued close callback.
        self.hide()
        self.close()

    def save_attachment(self):
        image = self.rendered_image()
        if image is None:
            return
        if self.save_image is None:
            return
        try:
            name = self.save_image(image)
        except Exception as exc:
            QMessageBox.warning(self, "Could not save capture", str(exc))
            return
        self.attachmentSaved.emit(name)
        self.close()


def _mac_screen_capture_access(*, request=False):
    if sys.platform != "darwin" or QGuiApplication.platformName().lower() != "cocoa":
        return True
    import ctypes
    core_graphics = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    check = (core_graphics.CGRequestScreenCaptureAccess if request
             else core_graphics.CGPreflightScreenCaptureAccess)
    check.argtypes = []
    check.restype = ctypes.c_bool
    return bool(check())


def _show_capture_error(parent, message):
    if sys.platform != "darwin" or QGuiApplication.platformName().lower() != "cocoa":
        QMessageBox.warning(parent, "Screen capture unavailable", message)
        return
    # A parented/modal warning can activate StillPoint and raise its main
    # window over the very content the user was trying to capture.
    previous = getattr(parent, "_screenshot_error", None)
    if previous is not None:
        previous.close()
    notice = QMessageBox(QMessageBox.Warning, "Screen capture unavailable", message, QMessageBox.Close)
    notice.setWindowModality(Qt.NonModal)
    notice.setWindowFlags(Qt.Tool | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
    notice.setAttribute(Qt.WA_ShowWithoutActivating)
    notice.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
    notice.setAttribute(Qt.WA_DeleteOnClose)
    settings = notice.addButton("Screen Recording Settings…", QMessageBox.ActionRole)

    def open_settings():
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        # Only an explicit click may invoke the system's permission UI.
        if not _mac_screen_capture_access():
            _mac_screen_capture_access(request=True)
        QDesktopServices.openUrl(QUrl("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"))
        notice.close()

    settings.clicked.connect(open_settings)
    parent._screenshot_error = notice

    def clear_notice():
        if getattr(parent, "_screenshot_error", None) is notice:
            parent._screenshot_error = None

    notice.destroyed.connect(clear_notice)
    notice.show()


def capture_desktop(screen=None):
    # Cocoa can return a non-null image with just our own windows and wallpaper
    # when access is denied. Showing that image makes other apps appear hidden.
    if not _mac_screen_capture_access():
        raise RuntimeError(
            "macOS has not granted screen recording access. Allow StillPoint in "
            "System Settings → Privacy & Security → Screen & System Audio Recording, "
            "then quit and reopen StillPoint. If running from source, allow the app "
            "used to launch it. Without access, macOS omits other apps from screenshots."
        )
    screens = [screen] if screen is not None else QGuiApplication.screens()
    geometry = QRect()
    for screen in screens:
        geometry = geometry.united(screen.geometry())
    # Use the highest scale to retain detail on mixed-DPI desktops.
    scale = max((s.devicePixelRatio() for s in screens), default=1)
    desktop = QPixmap(round(geometry.width()*scale), round(geometry.height()*scale))
    desktop.setDevicePixelRatio(scale)
    desktop.fill(Qt.black)
    painter = QPainter(desktop)
    for screen in screens:
        pixmap = screen.grabWindow(0)
        if pixmap.isNull():
            painter.end()
            raise RuntimeError("The desktop did not allow screen capture. Check screen recording permissions.")
        painter.drawPixmap(screen.geometry().translated(-geometry.topLeft()), pixmap)
    painter.end()
    return desktop, geometry


class _PortalScreenshotWorker(QThread):
    ready = Signal(str)
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._loop = None
        self._task = None

    def cancel(self):
        self.requestInterruption()
        if self._loop is not None and self._task is not None:
            try:
                self._loop.call_soon_threadsafe(self._task.cancel)
            except RuntimeError:
                pass
        self.wait(3000)

    def run(self):
        import asyncio
        asyncio.run(self._capture())

    async def _capture(self):
        import asyncio
        import uuid
        from dbus_next import Message, MessageType, Variant
        from dbus_next.aio import MessageBus
        bus = None
        try:
            self._loop = asyncio.get_running_loop()
            self._task = asyncio.current_task()
            if self.isInterruptionRequested():
                return
            bus = await MessageBus().connect()
            token = "capture_" + uuid.uuid4().hex
            request_path = "/org/freedesktop/portal/desktop/request/" + bus.unique_name[1:].replace('.', '_') + "/" + token
            response = asyncio.get_running_loop().create_future()
            def received(message):
                if (message.path == request_path and message.interface == "org.freedesktop.portal.Request"
                        and message.member == "Response" and not response.done()):
                    response.set_result(message.body)
            bus.add_message_handler(received)
            reply = await bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus", member="AddMatch", signature="s",
                body=[f"type='signal',interface='org.freedesktop.portal.Request',path='{request_path}'"]))
            if reply.message_type == MessageType.ERROR:
                raise RuntimeError(reply.body[0])
            reply = await bus.call(Message(destination="org.freedesktop.portal.Desktop",
                path="/org/freedesktop/portal/desktop", interface="org.freedesktop.portal.Screenshot",
                member="Screenshot", signature="sa{sv}", body=["", {
                    "handle_token": Variant("s", token), "interactive": Variant("b", False)}]))
            if reply.message_type == MessageType.ERROR:
                raise RuntimeError(reply.body[0])
            code, result = await asyncio.wait_for(response, 120)
            if code != 0:
                raise RuntimeError("Screen capture was cancelled or denied by the desktop.")
            self.ready.emit(result["uri"].value)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.failed.emit(str(exc) or "The desktop screenshot request timed out.")
        finally:
            if bus is not None:
                bus.disconnect()


def start_capture(parent, save_image, opened):
    from PySide6.QtCore import QTimer, QUrl
    if QApplication.activeModalWidget() is not None:
        return
    restore_focus = capture_focus_restore()
    # Snapshot the pointer's display before the deferred capture or portal
    # prompt, which may move focus (or the pointer) to another display.
    target = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
    # Give command palette/popups time to disappear before freezing the desktop.
    def show(desktop, geometry):
        if QApplication.activeModalWidget() is not None:
            return
        # The desktop is already frozen. The helper owns activation so Cocoa
        # cannot bring the owner's regular StillPoint windows to the front.
        overlay = ScreenCaptureCompanion(parent, desktop, geometry, save_image, restore_focus)
        opened(overlay)
        overlay.present()
    def failed(message):
        _show_capture_error(parent, message)
    def begin():
        if QApplication.activeModalWidget() is not None:
            return
        screen = target if target in QGuiApplication.screens() else QGuiApplication.primaryScreen()
        if screen is None:
            failed("No display is available for screen capture.")
            return
        target_geometry = screen.geometry()
        if QGuiApplication.platformName().lower().startswith("wayland"):
            worker = _PortalScreenshotWorker(QApplication.instance())
            QApplication.instance().aboutToQuit.connect(worker.cancel)
            parent._screenshot_worker = worker
            def ready(uri):
                desktop = QPixmap(QUrl(uri).toLocalFile())
                if desktop.isNull():
                    failed("The desktop returned an unreadable screenshot.")
                    return
                geometry = QRect()
                for screen in QGuiApplication.screens():
                    geometry = geometry.united(screen.geometry())
                scale = desktop.width() / max(1, geometry.width())
                # The portal returns the desktop; isolate the pointer's display
                # so the region selector and toolbar share its local coordinates.
                rect = target_geometry.translated(-geometry.topLeft())
                desktop = desktop.copy(QRect(round(rect.x() * scale), round(rect.y() * scale),
                    round(rect.width() * scale), round(rect.height() * scale)))
                desktop.setDevicePixelRatio(scale)
                show(desktop, target_geometry)
            worker.ready.connect(ready)
            worker.failed.connect(failed)
            worker.finished.connect(worker.deleteLater)
            worker.finished.connect(lambda: setattr(parent, "_screenshot_worker", None))
            worker.start()
        else:
            try:
                show(*capture_desktop(screen))
            except Exception as exc:
                failed(str(exc))
    if getattr(parent, "_screenshot_pending", False):
        return
    parent._screenshot_pending = True
    def launch():
        parent._screenshot_pending = False
        if getattr(parent, "_screenshot_worker", None) is None:
            begin()
    QTimer.singleShot(200, launch)
