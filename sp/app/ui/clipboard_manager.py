"""Process-wide clipboard history and its keyboard-driven picker."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from html import escape
import os
from pathlib import Path
import sys
from textwrap import wrap
import time
import uuid

from PySide6.QtCore import (
    QDataStream, QDir, QEvent, QFile, QIODevice, QLockFile, QMimeData, QObject,
    QPoint, QRect, QSaveFile, QSettings, QSize, Qt, QTimer,
)
from PySide6.QtGui import QColor, QCursor, QFont, QFontDatabase, QGuiApplication, QIcon, QImage, QPainter, QPalette, QPixmap, QTextDocumentFragment
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QToolButton, QToolTip, QVBoxLayout, QWidget,
)

from sp.app import config
from .application_activation import activate_application
from .recording_hotkeys import RecordingHotkeys, native_hotkey
from .screen_positioning import clamp_popup_top_left, fit_size_to_bounds, popup_available_geometry

HISTORY_SIZE = 15
MAX_ENTRIES = 2 * HISTORY_SIZE
DEFAULT_HOTKEY = "Ctrl+Shift+Z"
ENABLED_KEY = "clipboardManager/enabled"
HOTKEY_KEY = "clipboardManager/hotkey"
ASSETS = Path(__file__).resolve().parents[2] / "assets"
QT_IMAGE = "application/x-qt-image"
NAMED_CLIPBOARD_FORMATS = {
    "application/x-stillpoint-page-copy": "StillPoint page or folder",
    "application/x-stillpoint-annotation+json": "Screen capture annotation",
    "application/rtf": "Rich text",
    "text/rtf": "Rich text",
}


def clipboard_manager_enabled(settings=None):
    if settings is None:
        settings = QSettings("StillPoint", "StillPoint")
    return settings.value(ENABLED_KEY, False, type=bool)


def clipboard_manager_hotkey(settings=None):
    if settings is None:
        settings = QSettings("StillPoint", "StillPoint")
    return settings.value(HOTKEY_KEY, DEFAULT_HOTKEY, type=str)


@dataclass(eq=False)
class ClipboardEntry:
    formats: dict
    image: QImage
    text: str
    label: str
    pinned: bool = False
    thumbnail: QIcon | None = None
    storage_key: str = field(default_factory=lambda: f"{time.time_ns()}-{uuid.uuid4().hex}")

    @classmethod
    def capture(cls, mime):
        if mime is None:
            return None
        formats = {name: mime.data(name) for name in mime.formats() if name != QT_IMAGE}
        image = QImage()
        if mime.hasImage():
            native = mime.imageData()
            if isinstance(native, QPixmap):
                native = native.toImage()
            if isinstance(native, QImage):
                image = native
        text = mime.text() if mime.hasText() else ""
        if mime.hasUrls() and not text:
            text = "\n".join(url.toDisplayString() for url in mime.urls())
        markdown = formats.get("text/markdown")
        html = formats.get("text/html")
        if not text and markdown:
            text = bytes(markdown).decode("utf-8", errors="replace")
        if not text and html:
            text = QTextDocumentFragment.fromHtml(mime.html()).toPlainText()
        label = " ".join(text[:300].split())
        if not label:
            if not image.isNull() or any(data and name.startswith("image/") for name, data in formats.items()):
                label = "Image"
            elif html:
                label = "HTML"
            elif text:
                label = "Whitespace"
            else:
                label = next((name for mime_type, name in NAMED_CLIPBOARD_FORMATS.items() if formats.get(mime_type)), "")
                if not label:
                    return None
        return cls(formats, image, text, label)

    def make_mime(self):
        mime = QMimeData()
        if not self.image.isNull():
            mime.setImageData(self.image)
        for name, value in self.formats.items():
            mime.setData(name, value)
        return mime

    def preview(self):
        if self.thumbnail is None:
            image = self.image
            if image.isNull():
                for name, value in self.formats.items():
                    if name.startswith("image/"):
                        image = QImage.fromData(value)
                        if not image.isNull():
                            break
            self.thumbnail = QIcon()
            if not image.isNull():
                small = image.scaled(68, 32, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                self.thumbnail = QIcon(QPixmap.fromImage(small))
        return self.thumbnail


class ClipboardHistory:
    def __init__(self, pin_directory=None):
        self.entries = []
        self.pin_directory = pin_directory
        self._pending_pins = iter(())

    def load_pins(self):
        self._pending_pins = iter(sorted(self.pin_directory.glob("*.clip"), reverse=True))
        self._load_pending_pins()

    def _load_pending_pins(self):
        # Pins saved before the cap stay on disk until a slot is freed.
        slots = MAX_ENTRIES - sum(entry.pinned for entry in self.entries)
        while slots > 0 and (path := next(self._pending_pins, None)) is not None:
            source = QFile(str(path))
            if not source.open(QIODevice.ReadOnly):
                continue
            stream = QDataStream(source)
            stream.setVersion(QDataStream.Qt_6_0)
            formats = stream.readQVariant()
            image = QImage()
            stream >> image
            text = stream.readQString()
            label = stream.readQString()
            if stream.status() == QDataStream.Ok and isinstance(formats, dict):
                if label == "Clipboard data":
                    mime_type = next(iter(formats), "")
                    label = NAMED_CLIPBOARD_FORMATS.get(mime_type, mime_type or "Pinned clip")
                self.entries.append(ClipboardEntry(formats, image, text, label, pinned=True, storage_key=path.stem))
                slots -= 1

    def set_pinned(self, entry, pinned):
        if self.pin_directory is not None:
            path = self.pin_directory / (entry.storage_key + ".clip")
            if pinned:
                self.pin_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                target = QSaveFile(str(path))
                if not target.open(QIODevice.WriteOnly):
                    raise OSError(target.errorString())
                target.setPermissions(QFile.ReadOwner | QFile.WriteOwner)
                stream = QDataStream(target)
                stream.setVersion(QDataStream.Qt_6_0)
                stream.writeQVariant(entry.formats)
                stream << entry.image
                stream.writeQString(entry.text)
                stream.writeQString(entry.label)
                if stream.status() != QDataStream.Ok or not target.commit():
                    raise OSError(target.errorString())
            else:
                path.unlink(missing_ok=True)
        entry.pinned = pinned
        if not pinned:
            self._load_pending_pins()
        self.trim()

    def add(self, entry):
        self.entries.insert(0, entry)
        self.trim()

    def trim(self):
        recent_slots = MAX_ENTRIES - sum(entry.pinned for entry in self.entries)
        kept = []
        for index, entry in enumerate(self.entries):
            if entry.pinned:
                kept.append(entry)
            elif index < HISTORY_SIZE and recent_slots > 0:
                kept.append(entry)
                recent_slots -= 1
        self.entries[:] = kept

    @property
    def full_of_pins(self):
        return len(self.entries) == MAX_ENTRIES and all(entry.pinned for entry in self.entries)

    def clear_unpinned(self):
        self.entries[:] = [entry for entry in self.entries if entry.pinned]


_ENTRY_ROLE = Qt.UserRole
_PIN_ROLE = Qt.UserRole + 1
_NUMBER_ROLE = Qt.UserRole + 2


def _text_preview_tooltip(text, *, columns=96, max_lines=32):
    excerpt = text[:6000].expandtabs(4)
    lines = [part for line in excerpt.split("\n") for part in (
        wrap(line, width=columns, expand_tabs=False, replace_whitespace=False,
             drop_whitespace=False) or [""]
    )]
    preview = "\n".join(lines[:max_lines])
    if not preview:
        return ""
    if len(text) > 6000 or len(lines) > max_lines:
        preview = preview.rstrip() + "\n…"
    return ('<pre style="margin: 0; font-family: Menlo, Consolas, DejaVu Sans Mono, monospace; '
            'font-size: 11px">' + escape(preview) + "</pre>")


class ClipboardRows(QListWidget):
    def __init__(self, picker):
        super().__init__(picker)
        self.picker = picker
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setIconSize(QSize(68, 32))
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setItemDelegate(ClipboardRowDelegate(self))
        self._pin_press = None

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        item = self.itemAt(event.position().toPoint())
        if item is not None:
            self.viewport().update(self.pin_rect(self.visualItemRect(item)))

    @staticmethod
    def pin_rect(rect):
        return QRect(rect.right() - 32, rect.top(), 32, rect.height())

    def mousePressEvent(self, event):
        point = event.position().toPoint()
        item = self.itemAt(point)
        if (event.button() == Qt.LeftButton and item is not None
                and item.flags() & Qt.ItemIsEnabled
                and self.pin_rect(self.visualItemRect(item)).contains(point)):
            self._pin_press = item
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        point = event.position().toPoint()
        item = self.itemAt(point)
        pinned_item, self._pin_press = self._pin_press, None
        if event.button() == Qt.LeftButton and pinned_item is not None:
            if item is pinned_item and self.pin_rect(self.visualItemRect(item)).contains(point):
                self.picker.toggle_pin(item)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ClipboardRowDelegate(QStyledItemDelegate):
    def __init__(self, rows):
        super().__init__(rows)
        self._pin = QIcon(str(ASSETS / "pin.svg"))
        self._unpin = QIcon(str(ASSETS / "unpin.svg"))
        self._tinted_icons = {}

    def paint(self, painter, option, index):
        full = QStyleOptionViewItem(option)
        self.initStyleOption(full, index)
        style = full.widget.style()
        pin_rect = ClipboardRows.pin_rect(full.rect)
        enabled = bool(full.state & QStyle.State_Enabled)
        selected = bool(full.state & QStyle.State_Selected)
        style.drawPrimitive(QStyle.PE_PanelItemViewItem, full, painter, full.widget)
        number_rect = QRect(full.rect.left(), full.rect.top(), 30, full.rect.height())
        color_role = full.palette.ColorRole.HighlightedText if selected else full.palette.ColorRole.Text
        style.drawItemText(painter, number_rect, Qt.AlignCenter, full.palette,
                           enabled, str(index.data(_NUMBER_ROLE)), color_role)
        content = QStyleOptionViewItem(full)
        content.rect.setLeft(number_rect.right() + 1)
        content.rect.setRight(pin_rect.left() - 1)
        if not full.icon.isNull():
            preview_rect = QRect(content.rect.left(), full.rect.top(), 68, full.rect.height())
            full.icon.paint(painter, preview_rect, Qt.AlignCenter, QIcon.Normal if enabled else QIcon.Disabled)
            content.rect.setLeft(preview_rect.right() + 1)
            content.features &= ~QStyleOptionViewItem.HasDecoration
            content.icon = QIcon()
        style.drawControl(QStyle.CE_ItemViewItem, content, painter, full.widget)
        pinned = bool(index.data(_PIN_ROLE))
        hovered = bool(full.state & QStyle.State_MouseOver and enabled)
        if pinned or hovered:
            pointer_in_pin = hovered and pin_rect.contains(full.widget.viewport().mapFromGlobal(QCursor.pos()))
            show_unpin = pinned and pointer_in_pin
            color = full.palette.color(color_role)
            ratio = painter.device().devicePixelRatioF()
            key = (show_unpin, color.rgba(), ratio)
            if key not in self._tinted_icons:
                icon = self._unpin if show_unpin else self._pin
                pixmap = icon.pixmap(QSize(20, 20), ratio)
                tint = QPainter(pixmap)
                tint.setCompositionMode(QPainter.CompositionMode_SourceIn)
                tint.fillRect(pixmap.rect(), color)
                tint.end()
                self._tinted_icons[key] = pixmap
            icon_rect = QStyle.alignedRect(Qt.LeftToRight, Qt.AlignCenter, QSize(20, 20), pin_rect)
            painter.drawPixmap(icon_rect.topLeft(), self._tinted_icons[key])

    def helpEvent(self, event, view, option, index):
        if event.type() != QEvent.ToolTip or not index.isValid():
            return super().helpEvent(event, view, option, index)
        area = QRect(option.rect)
        pin_rect = ClipboardRows.pin_rect(area)
        if pin_rect.contains(event.pos()):
            tooltip = "Unpin" if index.data(_PIN_ROLE) else "Pin"
            area = pin_rect
        else:
            # Keep even a large buffer preview inside the pointer's screen.
            bounds = popup_available_geometry(event.globalPos())
            metrics = view.fontMetrics()
            columns = min(96, max(16, (bounds.width() - 64) // max(1, metrics.horizontalAdvance("M"))))
            max_lines = min(32, max(1, (bounds.height() - 80) // metrics.lineSpacing()))
            tooltip = _text_preview_tooltip(index.data(_ENTRY_ROLE).text,
                                            columns=columns, max_lines=max_lines)
            area.setRight(pin_rect.left() - 1)
        if not tooltip:
            return super().helpEvent(event, view, option, index)
        QToolTip.showText(event.globalPos(), tooltip, view.viewport(), area, 30000)
        return True


class ClipboardPicker(QWidget):
    def __init__(self, history, set_clipboard):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("Clipboard Manager")
        self.setAttribute(Qt.WA_TranslucentBackground)
        # The companion has its own application palette, which can differ from
        # the focused vault's theme. Keep native painting black in every state.
        palette = QPalette(self.palette())
        for role, color in (
            (QPalette.Window, "#0b0b0b"), (QPalette.Base, "#0d0d0d"),
            (QPalette.AlternateBase, "#111111"), (QPalette.Button, "#111111"),
            (QPalette.Text, "#d6f5d6"), (QPalette.WindowText, "#d6f5d6"),
            (QPalette.ButtonText, "#9fb7a9"), (QPalette.Highlight, "#292929"),
            (QPalette.HighlightedText, "#e0ffe0"), (QPalette.Mid, "#333333"),
            (QPalette.Light, "#333333"), (QPalette.Dark, "#111111"),
            (QPalette.Shadow, "#000000"), (QPalette.ToolTipBase, "#0b0b0b"),
            (QPalette.ToolTipText, "#d6f5d6"),
        ):
            palette.setColor(role, QColor(color))
        self.setPalette(palette)
        font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        font.setStyleHint(QFont.Monospace)
        font.setFixedPitch(True)
        self.setFont(font)
        self.setStyleSheet("""
            QFrame#ClipboardCard {
                background: #0b0b0b; border: 1px solid #1f1f1f; border-radius: 8px;
            }
            QWidget { color: #d6f5d6; font-size: 11px; }
            QLabel { background: transparent; color: #7b8f84; }
            QLabel#ClipboardTitle { color: #9fb7a9; font-weight: 600; }
            QLineEdit {
                background: #111111; color: #d6f5d6; padding: 6px;
                border: 1px solid #1f1f1f; border-radius: 6px; font-size: 12px;
                selection-background-color: #292929;
            }
            QLineEdit:focus { border-color: #454545; }
            QListWidget {
                background: #0d0d0d; color: #d6f5d6; padding: 4px;
                border: 1px solid #1a1a1a; border-radius: 6px; outline: none;
            }
            QListWidget::item { padding: 3px; border-radius: 4px; }
            QListWidget::item:hover { background: #1a1a1a; }
            QListWidget::item:selected { background: #292929; color: #e0ffe0; }
            QListWidget::item:disabled { color: #47554c; }
            QPushButton, QToolButton {
                background: #111111; color: #9fb7a9; padding: 4px 8px;
                border: 1px solid #292929; border-radius: 4px;
            }
            QPushButton:hover, QToolButton:hover { background: #222222; }
            QPushButton:focus, QToolButton:focus { border-color: #555555; }
            QToolButton:disabled { color: #47554c; }
            QToolTip {
                background: #0b0b0b; color: #d6f5d6; padding: 10px;
                border: 1px solid #454545; font-size: 11px;
            }
            QLabel#ClipboardHint { font-size: 10px; }
        """)
        self.history = history
        self._set_clipboard = set_clipboard
        self.page = 0
        self._vi_keys = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        card = QFrame(self)
        card.setObjectName("ClipboardCard")
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(20)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 100))
        card.setGraphicsEffect(shadow)
        outer.addWidget(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        title = QLabel("Clipboard", card)
        title.setObjectName("ClipboardTitle")
        layout.addWidget(title)
        self.query = QLineEdit()
        self.query.setPlaceholderText("Filter by text or number")
        self.query.setClearButtonEnabled(True)
        layout.addWidget(self.query)
        self.rows = ClipboardRows(self)
        layout.addWidget(self.rows)
        self.empty = QLabel("Clipboard history is empty")
        layout.addWidget(self.empty)
        self.pages = QWidget()
        pagination = QHBoxLayout(self.pages)
        pagination.setContentsMargins(0, 0, 0, 0)
        self.previous = QToolButton()
        self.previous.setArrowType(Qt.LeftArrow)
        self.previous.setAccessibleName("Previous page")
        self.previous.clicked.connect(lambda: self._change_page(-1))
        self.next = QToolButton()
        self.next.setArrowType(Qt.RightArrow)
        self.next.setAccessibleName("Next page")
        self.next.clicked.connect(lambda: self._change_page(1))
        self.page_label = QLabel()
        pagination.addWidget(self.previous)
        pagination.addWidget(self.page_label)
        pagination.addWidget(self.next)
        self.clear_button = QPushButton("Clear Clipboard")
        self.clear_button.setToolTip("Clear the system clipboard and unpinned history")
        self.clear_button.clicked.connect(self._clear)
        footer = QHBoxLayout()
        footer.addWidget(self.pages)
        footer.addStretch()
        footer.addWidget(self.clear_button)
        layout.addLayout(footer)
        hint = QLabel("↑↓ navigate · Enter copy · Hover preview · Esc dismiss", card)
        hint.setObjectName("ClipboardHint")
        layout.addWidget(hint)
        self.query.textChanged.connect(self._filter_rows)
        self.rows.itemClicked.connect(self._choose)
        for widget in (self.query, self.rows, self.previous, self.next, self.clear_button):
            widget.installEventFilter(self)

    def present(self, anchor, *, vi_keys):
        self._vi_keys = vi_keys
        self.page = 0
        self.query.clear()
        self._fill()
        bounds = popup_available_geometry(anchor)
        size = fit_size_to_bounds(QSize(480, self._preferred_height()), bounds, margin=4)
        screen = QGuiApplication.screenAt(anchor)
        if screen is not None and screen is not self.screen():
            self.setScreen(screen)
        desired = anchor + QPoint(8, 8)
        if desired.x() + size.width() > bounds.right() + 1:
            desired.setX(anchor.x() - size.width() - 8)
        if desired.y() + size.height() > bounds.bottom() + 1:
            desired.setY(anchor.y() - size.height() - 8)
        self.resize(size)
        self.move(clamp_popup_top_left(desired, size, bounds, margin=4))
        self.show()
        activate_application()
        self.raise_()
        self.activateWindow()
        self.windowHandle().requestActivate()
        self.query.setFocus(Qt.PopupFocusReason)

    def _preferred_height(self):
        return 152 + self.rows.count() * 32

    def _fill(self, selected_entry=None):
        # Keep eviction based on copy time. Only the picker groups pins first.
        entries = sorted(self.history.entries, key=lambda entry: not entry.pinned)
        page_count = max(1, (len(entries) + HISTORY_SIZE - 1) // HISTORY_SIZE)
        self.page = min(self.page, page_count - 1)
        start = self.page * HISTORY_SIZE
        self.rows.clear()
        selected_item = None
        for number, entry in enumerate(entries[start:start + HISTORY_SIZE], 1):
            item = QListWidgetItem(entry.preview(), entry.label)
            item.setData(_ENTRY_ROLE, entry)
            item.setData(_PIN_ROLE, entry.pinned)
            item.setData(_NUMBER_ROLE, number)
            item.setData(Qt.AccessibleTextRole, f"{number} {entry.label}")
            item.setSizeHint(QSize(0, 32))
            self.rows.addItem(item)
            if entry is selected_entry:
                selected_item = item
        self.rows.setVisible(self.rows.count() > 0)
        self.empty.setVisible(self.rows.count() == 0)
        self.pages.setVisible(page_count > 1)
        self.page_label.setText(f"Page {self.page + 1} of {page_count}")
        self.previous.setEnabled(self.page > 0)
        self.next.setEnabled(self.page + 1 < page_count)
        self._filter_rows(self.query.text())
        if selected_item is not None and selected_item.flags() & Qt.ItemIsEnabled:
            self.rows.setCurrentItem(selected_item)

    def _change_page(self, direction):
        page = self.page + direction
        if 0 <= page * HISTORY_SIZE < len(self.history.entries):
            self.page = page
            self._fill()
        self.query.setFocus()

    def _filter_rows(self, query):
        query = query.strip().casefold()
        matches = []
        for index in range(self.rows.count()):
            item = self.rows.item(index)
            entry = item.data(_ENTRY_ROLE)
            number = str(index + 1)
            match = number.startswith(query) if query.isdecimal() else (
                not query or query in entry.label.casefold() or query in entry.text.casefold()
            )
            item.setFlags(item.flags() | Qt.ItemIsEnabled if match else item.flags() & ~Qt.ItemIsEnabled)
            if match:
                matches.append(item)
        self.rows.setCurrentItem(matches[0] if matches else None)

    def _cycle(self, direction):
        rows = [i for i in range(self.rows.count()) if self.rows.item(i).flags() & Qt.ItemIsEnabled]
        if not rows:
            return
        current = self.rows.currentRow()
        index = rows.index(current) if current in rows else (-1 if direction > 0 else 0)
        self.rows.setCurrentRow(rows[(index + direction) % len(rows)])

    def toggle_pin(self, item):
        entry = item.data(_ENTRY_ROLE)
        try:
            self.history.set_pinned(entry, not entry.pinned)
        except OSError:
            QToolTip.showText(QCursor.pos(), "Could not save the clipboard pin change.", self)
            return
        self._fill(selected_entry=entry)
        self.query.setFocus()

    def _choose(self, item):
        if item is not None and item.flags() & Qt.ItemIsEnabled:
            self._set_clipboard(item.data(_ENTRY_ROLE))
            self.hide()

    def _clear(self):
        self._set_clipboard(None)
        self.history.clear_unpinned()
        self.page = 0
        self.query.clear()
        self._fill()
        self.resize(self.width(), min(self.height(), self._preferred_height()))
        self.query.setFocus()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.KeyPress:
            key = event.key()
            plain_vi = self._vi_keys and not event.modifiers() and (
                not self.query.text() or self.query.text().isdecimal()
            )
            if key == Qt.Key_Escape:
                self.hide()
            elif key in (Qt.Key_Enter, Qt.Key_Return):
                if watched is self.clear_button:
                    self.clear_button.click()
                else:
                    self._choose(self.rows.currentItem())
            elif key == Qt.Key_Down or (plain_vi and key == Qt.Key_J):
                self._cycle(1)
            elif key == Qt.Key_Up or (plain_vi and key == Qt.Key_K):
                self._cycle(-1)
            elif key == Qt.Key_PageDown:
                self._change_page(1)
            elif key == Qt.Key_PageUp:
                self._change_page(-1)
            else:
                return super().eventFilter(watched, event)
            return True
        return super().eventFilter(watched, event)

    def event(self, event):
        if event.type() == QEvent.WindowDeactivate:
            self.hide()
        return super().event(event)


def _mac_pasteboard_counter():
    """Qt emits external macOS clipboard changes on activation only."""
    import ctypes

    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    address = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
    send_object = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(address)
    send_counter = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(address)
    pasteboard_class = objc.objc_getClass(b"NSPasteboard")
    general_pasteboard = objc.sel_registerName(b"generalPasteboard")
    counter = objc.sel_registerName(b"changeCount")
    return lambda: send_counter(send_object(pasteboard_class, general_pasteboard), counter)


class ClipboardManager(QObject):
    def __init__(self, app):
        super().__init__(app)
        self._app = app
        self._clipboard = app.clipboard()
        self._settings = QSettings("StillPoint", "StillPoint")
        profile = str(config.GLOBAL_CONFIG.expanduser().resolve())
        self._name = "stillpoint-clipboard-" + hashlib.sha256(profile.encode()).hexdigest()[:20]
        self._lock = QLockFile(str(Path(QDir.tempPath()) / (self._name + ".lock")))
        self._lock.setStaleLockTime(0)
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.UserAccessOption)
        self._server.newConnection.connect(self._show_from_peer)
        self._history = ClipboardHistory(config.GLOBAL_CONFIG.with_name(".stillpoint_clipboard_pins"))
        self._picker = None
        self._companion = None
        self._last_entry = None
        self._restoring = False
        self._sequence = None
        self._hotkeys = RecordingHotkeys(self, bindings=(), fallback="Open Clipboard Manager from the tray.")
        self._hotkeys.activated.connect(self._activate)
        self._hotkeys.statusChanged.connect(self._shortcut_status)
        self._register = QTimer(self, interval=0, singleShot=True)
        self._register.timeout.connect(self._hotkeys.start)
        self._counter = None
        self._last_count = None
        if sys.platform == "darwin" and app.platformName() == "cocoa":
            try:
                self._counter = _mac_pasteboard_counter()
            except (OSError, AttributeError, TypeError):
                pass
        self._poll = QTimer(self, interval=250)
        self._poll.timeout.connect(self._capture)
        self._settings_timer = QTimer(self, interval=2000)
        self._settings_timer.timeout.connect(self.refresh)
        self._settings_timer.start()
        app.aboutToQuit.connect(self.close)

    def refresh(self, *, defer_registration=False):
        self._settings.sync()
        if not clipboard_manager_enabled(self._settings):
            self.close()
            return
        if not self._lock.isLocked():
            if not self._lock.tryLock(0):
                return
            QLocalServer.removeServer(self._name)
            self._server.listen(self._name)
            self._history.load_pins()
            self._clipboard.dataChanged.connect(self._capture)
            if self._counter is not None:
                self._poll.start()
            self._capture()
        sequence = clipboard_manager_hotkey(self._settings)
        if sequence != self._sequence:
            self._sequence = sequence
            self._hotkeys.set_bindings(
                (("clipboard_manager", native_hotkey(sequence), "Show clipboard history"),) if sequence else ()
            )
            if defer_registration:
                self._register.start()
            else:
                self._hotkeys.start()

    def _shortcut_status(self, status):
        if "unavailable" in status.lower() or "revoked" in status.lower():
            window = self._app.activeWindow()
            if window in getattr(self._app, "_stillpoint_windows", ()):
                window.statusBar().showMessage(status, 8000)

    def _capture(self):
        if self._restoring:
            return
        if self._history.full_of_pins:
            self._last_entry = None
            return
        if self._counter is not None:
            count = self._counter()
            if count == self._last_count:
                return
            self._last_count = count
        entry = ClipboardEntry.capture(self._clipboard.mimeData())
        last = self._last_entry
        if entry is None:
            self._last_entry = None
        elif last is None or entry.formats != last.formats or entry.image != last.image:
            self._history.add(entry)
            self._last_entry = entry

    def _set_clipboard(self, entry):
        self._restoring = True
        try:
            if entry is None:
                self._clipboard.clear()
            else:
                self._clipboard.setMimeData(entry.make_mime())
            self._last_entry = entry
            if self._counter is not None:
                self._last_count = self._counter()
        finally:
            self._restoring = False

    def show_from_tray(self, anchor):
        self.refresh()
        if self._lock.isLocked():
            self._show(anchor)
        elif clipboard_manager_enabled(self._settings):
            socket = QLocalSocket(self)
            socket.connected.connect(socket.disconnectFromServer)
            socket.disconnected.connect(socket.deleteLater)
            socket.errorOccurred.connect(lambda _error: socket.deleteLater())
            socket.connectToServer(self._name)

    def _show_from_peer(self):
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            socket.disconnectFromServer()
            socket.deleteLater()
        self._show(QCursor.pos())

    def _activate(self, _action):
        token = self._hotkeys.activation_token
        previous = os.environ.get("XDG_ACTIVATION_TOKEN")
        if token:
            os.environ["XDG_ACTIVATION_TOKEN"] = token
        try:
            self._show(QCursor.pos())
            if self._picker is not None:
                self._hotkeys.activate_window(self._picker)
        finally:
            if token and previous is None:
                os.environ.pop("XDG_ACTIVATION_TOKEN", None)
            elif token:
                os.environ["XDG_ACTIVATION_TOKEN"] = previous

    def _show(self, anchor):
        if sys.platform == "darwin" and self._app.platformName() == "cocoa":
            from sp.app.clipboard_companion import ClipboardCompanion
            if self._companion is None:
                companion = ClipboardCompanion(self, anchor)
                self._companion = companion
                companion.exited.connect(lambda: self._companion_exited(companion))
            self._companion.present()
            return
        if self._picker is None:
            self._picker = ClipboardPicker(self._history, self._set_clipboard)
        self._picker.present(anchor, vi_keys=config.load_vi_mode_enabled())

    def _companion_exited(self, companion):
        if self._companion is companion:
            self._companion = None

    def close(self):
        if self._companion is not None:
            self._companion.close()
        self._register.stop()
        if self._lock.isLocked():
            self._poll.stop()
            self._clipboard.dataChanged.disconnect(self._capture)
            self._server.close()
            self._lock.unlock()
        self._hotkeys.close()
        self._sequence = None
        self._last_entry = None
        self._last_count = None
        self._history.entries.clear()
        if self._picker is not None:
            self._picker.hide()
            self._picker.rows.clear()
