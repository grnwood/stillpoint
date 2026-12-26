from __future__ import annotations

import logging
import sys
import time
import os
import re
import itertools
import shlex
import hashlib
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Callable
import httpx
from html.parser import HTMLParser

from sp.app.math_evaluator import MathError, calculate_note_sum, calculate_note_text, is_total_line

from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QEvent,
    QMimeData,
    Qt,
    QRegularExpression,
    QEasingCurve,
    QPropertyAnimation,
    Signal,
    QUrl,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    QSizeF,
    QThread,
    QTimer,
    QSignalBlocker,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QImage,
    QPixmap,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QSyntaxHighlighter,
    QTextImageFormat,
    QTextLength,
    QTextFormat,
    QDesktopServices,
    QGuiApplication,
    QPainter,
    QPen,
    QKeyEvent,
    QKeySequence,
    QTextDocument,
    QShortcut,
    QAction,
    QPalette,
)
from PySide6.QtWidgets import (
    QTextEdit,
    QMenu,
    QInputDialog,
    QDialog,
    QApplication,
    QWidget,
    QVBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QLabel,
    QMessageBox,
    QPushButton,
    QProgressDialog,
    QToolButton,
    QWidgetAction,
    QSizePolicy,
    QHBoxLayout,
)
from shiboken6 import Shiboken
from markdown import markdown as render_markdown
from .editor_search import SearchEngine
from .keyboard_shortcuts import is_vi_navigation_chord
from .path_utils import (
    clean_link_target_text, colon_to_path, ensure_root_colon_link,
    is_http_link_target, path_to_colon, should_use_full_target_label,
    trace_link_decision,
)
from .heading_utils import heading_slug, HEADING_SIZE_MULTIPLIERS
from .markdown_clipboard import clipboard_from_html, clipboard_from_markdown
from sp.markdown_html import vault_link_href
from .page_load_logger import (
    PageLoadLogger,
    PERFORMANCE_LOGGING_ENABLED,
    emit_performance_span,
    measure_performance,
    performance_start,
)
from .ai_actions_data import AI_ACTION_GROUPS
from .jump_dialog import JumpToPageDialog
from .screen_positioning import popup_available_geometry, clamp_popup_top_left
from sp.app import config
from sp.app.external_launch import external_process_environment, open_path_in_system
from sp.app import indexer
from sp.app.ocr_utils import OCRImageResult, ocr_image_file
from sp.logging_flags import log_enabled
from .theme import apply_menu_theme, theme_color, theme_value


logger = logging.getLogger(__name__)
MARKDOWN_IMAGE_WIDTH_OPTIONS = (300, 600, 900, 1200, 1500)


def hr_overlay_disabled() -> bool:
    """Return whether the custom horizontal-rule overlay should be suppressed."""
    hr_overlay_env = os.getenv("SP_DISABLE_HR_OVERLAY")
    if hr_overlay_env is None:
        return sys.platform.startswith("linux") or sys.platform == "win32"
    return hr_overlay_env in ("1", "true", "True")


class InlineImageOcrWorker(QThread):
    resultReady = Signal(object)

    def __init__(self, image_path: Path, parent=None) -> None:
        super().__init__(parent)
        self._image_path = Path(image_path)

    def run(self) -> None:
        result = ocr_image_file(self._image_path)
        self.resultReady.emit(result)


@dataclass(slots=True)
class InlineImageContext:
    image_position: int
    raw_path: str
    resolved_path: Path


class InlineImageOcrDialog(QDialog):
    def __init__(self, text: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Extracted Text")
        self.setModal(True)
        self.resize(720, 520)
        self._replace_requested = False

        layout = QVBoxLayout(self)
        self._message_label = QLabel("", self)
        self._message_label.setWordWrap(True)
        self._message_label.hide()
        layout.addWidget(self._message_label)

        self._text_edit = QTextEdit(self)
        self._text_edit.setReadOnly(True)
        self._text_edit.setPlainText(text)
        layout.addWidget(self._text_edit, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.replace_button = QPushButton("Replace Image with Text", self)
        self.copy_button = QPushButton("Copy to Clipboard", self)
        self.close_button = QPushButton("Close", self)
        buttons.addWidget(self.replace_button)
        buttons.addWidget(self.copy_button)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

        self.replace_button.clicked.connect(self._request_replace)
        self.copy_button.clicked.connect(self._copy_all_text)
        self.close_button.clicked.connect(self.accept)

    def set_empty_notice(self, message: str) -> None:
        self._message_label.setText(message)
        self._message_label.show()

    def set_replace_enabled(self, enabled: bool) -> None:
        self.replace_button.setEnabled(enabled)

    def replace_requested(self) -> bool:
        return self._replace_requested

    def _request_replace(self) -> None:
        self._replace_requested = True
        self.accept()

    def _copy_all_text(self) -> None:
        QGuiApplication.clipboard().setText(self._text_edit.toPlainText())
        parent = self.parentWidget()
        try:
            if parent and hasattr(parent, "_status_message"):
                parent._status_message("OCR text copied to clipboard", 2500)
        except Exception:
            pass


TAG_PATTERN = QRegularExpression(r"(?<![\w.+-])@([A-Za-z0-9_]+)")
TASK_PATTERN = QRegularExpression(
    r"^(?P<indent>\s*)"
    r"(?:(?:[-*]\s*\[(?P<state>[ xX])\])|(?:\((?P<paren_state>[xX*]?)\)))"
    r"(?P<body>\s+.*)$"
)
TASK_LINE_PATTERN = re.compile(
    r"^([ \t]*)([-*])[ \t]*\[(?P<state>[ xX])\]([ \t]+)(?P<body>.*)$",
    re.MULTILINE,
)
PAREN_TASK_LINE_PATTERN = re.compile(
    r"^([ \t]*)\([ \t]*(?P<state>[xX*]?)[ \t]*\)([ \t]+)(?P<body>.*)$",
    re.MULTILINE,
)
SYMBOL_TASK_LINE_PATTERN = re.compile(
    r"^([ \t]*)([☐☑])([ \t]*)(?P<body>.*)$",
    re.MULTILINE,
)
TASK_TAG_RE = re.compile(r"(?<![\w.+-])@[A-Za-z0-9_]+")
TASK_PRIORITY_RE = re.compile(r"(?<!\S)!{1,3}(?!\S)")
TASK_DATE_RE = re.compile(r"(?<!\S)[<>][0-9]{4}-[0-9]{2}-[0-9]{2}(?!\S)")
# Bullet patterns for storage and display
BULLET_STORAGE_PATTERN = re.compile(r"^(\s*)\* ", re.MULTILINE)
BULLET_DISPLAY_PATTERN = re.compile(r"^(\s*)• ", re.MULTILINE)
HR_MARKDOWN_PATTERN = re.compile(r"^(\s{0,3})([-*_])\\2{2,}\\s*$", re.MULTILINE)
# Plus-prefixed link pattern: +PageName or +Projects (CamelCase style), requires surrounding whitespace
CAMEL_LINK_PATTERN = QRegularExpression(r"(?<!\\S)\\+(?P<link>[A-Za-z][\\w]*)(?=\\s|$)")

# CamelCase link pattern: +PageName (deprecated but kept for compatibility)
CAMEL_LINK_PATTERN = QRegularExpression(r"(?<!\\S)\\+(?P<link>[A-Za-z][\\w]*)(?=\\s|$)")

# File link pattern for attachments: [text](./file.ext) or [text](file.ext)
WIKI_FILE_LINK_PATTERN = QRegularExpression(
    r"\[(?P<text>[^\]]+)\]\s*\((?P<file>(?:\./)?[^)\n]+\.[A-Za-z0-9]{1,8})\)"
)
FILE_MARKDOWN_LINK_PATTERN = WIKI_FILE_LINK_PATTERN

# Unified wiki-style link format: [link|label]
# Works for both HTTP URLs and page links (colon notation)
# Plain HTTP URL pattern (for highlighting plain URLs without labels)
HTTP_URL_PATTERN = QRegularExpression(r"(?P<url>https?://[^\s<>\"{}|\\^`\[\]]+)")
# Plain colon link pattern (for highlighting plain colon links without labels)
# Require start-of-line or whitespace so times like 08:19am don't register as links.
COLON_LINK_PATTERN = QRegularExpression(r"(?<!\S)(?P<link>:[^\s\[\]]+(?:#[^\s\[\]]+)?)")

# Unified wiki-style link storage format: [link|label]
# Matches both HTTP and page links (label can be empty)
WIKI_LINK_STORAGE_PATTERN = re.compile(
    r"\[(?P<link>(?:\\.|[^\\|\]])*)\|(?P<label>(?:\\.|[^\\\]])*)\]",
    re.MULTILINE
)

# Handles a rare duplication bug where a wiki link tail is re-appended after decoding,
# e.g. [link|label]tail|label] where tail is a suffix of link.
WIKI_LINK_DUPLICATE_TAIL_PATTERN = re.compile(
    r"\[(?P<link>(?:\\.|[^\\|\]])*)\|(?P<label>(?:\\.|[^\\\]])*)\](?P<tail>[^\s\]]+)\|\s*(?P=label)\]"
)

# Use an invisible separator rather than a private-use glyph so link delimiters
# do not render as tofu boxes on platforms like macOS during selection/highlight.
LINK_SENTINEL = "\u2063"
# Display pattern for rendered links (sentinel + link + sentinel + label + sentinel)
WIKI_LINK_DISPLAY_PATTERN = re.compile(
    rf"{LINK_SENTINEL}(?P<link>[^{LINK_SENTINEL}\n]+){LINK_SENTINEL}(?P<label>[^{LINK_SENTINEL}\n]*){LINK_SENTINEL}"
)

TABLE_ROW_PATTERN = re.compile(r"^\s*\|.*\|\s*$")
TABLE_SEP_PATTERN = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*$")

HEADING_MAX_LEVEL = 5


class AIActionOverlay(QWidget):
    """Overlay widget showing AI action categories and actions."""

    actionTriggered = Signal(str, str)
    startChat = Signal()
    loadChat = Signal()
    sendSelection = Signal()
    closed = Signal()

    class Entry:
        def __init__(self, label: str, kind: str, group=None, action=None):
            self.label = label
            self.kind = kind
            self.group = group
            self.action = action

    def __init__(self, parent=None) -> None:
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._text = ""
        self._current_group = None
        self._entries: list[AIActionOverlay.Entry] = []
        self._groups = AI_ACTION_GROUPS
        self._has_chat = False
        self._chat_active = False
        self.setStyleSheet(
            "background: "
            f"{theme_value('markdown_editor.ai_overlay.bg', '#000000')}; "
            "color: "
            f"{theme_value('markdown_editor.ai_overlay.text', '#ffffff')}; "
            "border-radius: 10px; border: 1px solid "
            f"{theme_value('markdown_editor.ai_overlay.border', '#222222')};"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)
        self._selection_label = QLabel()
        self._selection_label.setStyleSheet(
            "color: "
            f"{theme_value('markdown_editor.ai_overlay.selection_label', '#dfe6fa')}; "
            "font-size: "
            f"{theme_value('markdown_editor.ai_overlay.selection_label_size_px', 16)}px;"
        )
        self._selection_label.setVisible(False)
        layout.addWidget(self._selection_label)
        self._search = QLineEdit()
        self._search.setPlaceholderText("Send Selection to AI Chat or type action…")
        self._search.setStyleSheet(
            "font-size: "
            f"{theme_value('markdown_editor.ai_overlay.search_font_size_px', 18)}px; "
            "color: "
            f"{theme_value('markdown_editor.ai_overlay.search_text', '#ffffff')}; "
            "background: "
            f"{theme_value('markdown_editor.ai_overlay.search_bg', 'rgba(255, 255, 255, 0.08)')}; "
            "border: 1px solid "
            f"{theme_value('markdown_editor.ai_overlay.search_border', 'rgba(255, 255, 255, 0.5)')}; "
            "padding: 8px; border-radius: 6px;"
        )
        self._search.textChanged.connect(self._refresh_list)
        layout.addWidget(self._search)
        self._list = QListWidget()
        self._list.setUniformItemSizes(True)
        self._list.setStyleSheet(
            "font-size: "
            f"{theme_value('markdown_editor.ai_overlay.list_font_size_px', 18)}px; "
            "color: "
            f"{theme_value('markdown_editor.ai_overlay.list_text', '#ffffff')}; "
            "background: transparent; padding: 4px;"
        )
        self._list.itemActivated.connect(self._activate_current_item)
        self._list.itemClicked.connect(lambda *_: self._activate_current_item())
        layout.addWidget(self._list)
        self._list.setMinimumHeight(220)
        self._search.installEventFilter(self)
        self._update_header()

    def text(self) -> str:
        return self._text

    def set_chat_state(self, *, has_chat: bool, chat_active: bool) -> None:
        self._has_chat = bool(has_chat)
        self._chat_active = bool(chat_active)

    def open(self, text: str, *, has_chat: Optional[bool] = None, chat_active: Optional[bool] = None, anchor: Optional[QPoint] = None) -> None:
        if not text:
            return
        if has_chat is not None:
            self._has_chat = bool(has_chat)
        if chat_active is not None:
            self._chat_active = bool(chat_active)
        self._text = text
        self._current_group = None
        self._update_entries()
        self._search.clear()
        self._search.setFocus()
        parent = self.parent()
        if parent:
            geo = parent.rect()
            width = min(max(420, geo.width() - 80), geo.width())
            height = min(280, max(200, geo.height() - 100))
            center = parent.mapToGlobal(geo.center())
            target_anchor = anchor or center
            screen_geo = popup_available_geometry(anchor=target_anchor, parent=parent)
            if anchor:
                desired = QPoint(anchor.x() - width // 2, anchor.y() - height // 2)
            else:
                desired = QPoint(center.x() - width // 2, center.y() - height // 2)
            top_left = clamp_popup_top_left(desired, QSize(width, height), screen_geo)
            left = top_left.x()
            top = top_left.y()
            self.setGeometry(left, top, width, height)
        self._update_header()
        self.show()
        self.raise_()
        self._refresh_list()
        if self._list.count():
            self._list.setCurrentRow(0)

    def _update_entries(self) -> None:
        self._entries = []
        if not self._current_group:
            self._entries.append(AIActionOverlay.Entry("Send selection to Current Chat", "send_current"))
            self._entries.append(AIActionOverlay.Entry("Send selection to New Chat", "send_new"))
            self._entries.append(AIActionOverlay.Entry("Chat: Open Current Chat", "load_chat"))
            self._entries.append(AIActionOverlay.Entry("Chat: Start New Chat", "start_chat"))
            # One-shot prompt: send selected text directly to the configured model
            # and replace the selection with the model response (does not add to chat history).
            self._entries.append(AIActionOverlay.Entry("One-Shot Prompt Selection", "one_shot"))
            for group in self._groups:
                label = f"{group.title}..."
                self._entries.append(AIActionOverlay.Entry(label, "group", group=group))
        else:
            for action in self._current_group.actions:
                self._entries.append(AIActionOverlay.Entry(action.title, "action", action=action))
        self._update_header()

    def _update_header(self) -> None:
        if self._current_group:
            self._selection_label.setText(f"{self._current_group.title}")
            self._selection_label.setVisible(True)
            self._search.setPlaceholderText(f"Type an action in {self._current_group.title}…")
        else:
            self._selection_label.setVisible(False)
            self._search.setPlaceholderText("Send selection, choose an action, or type a custom prompt…")

    def _refresh_list(self) -> None:
        raw_text = self._search.text()
        search_text = raw_text.lower().strip()
        custom_prompt = raw_text.strip()
        self._list.clear()
        matches = 0
        for entry in self._entries:
            if search_text and search_text not in entry.label.lower():
                continue
            item = QListWidgetItem(entry.label)
            item.setData(Qt.UserRole, entry)
            self._list.addItem(item)
            matches += 1
        if custom_prompt:
            custom_entry = AIActionOverlay.Entry(custom_prompt, "custom_prompt")
            custom_item = QListWidgetItem(f"Use custom prompt: {custom_prompt}")
            custom_item.setData(Qt.UserRole, custom_entry)
            self._list.addItem(custom_item)
        count = self._list.count()
        if count:
            self._list.setCurrentRow(0 if matches else count - 1)

    def eventFilter(self, obj, event):  # type: ignore[override]
        if obj == self._search and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Down, Qt.Key_Up):
                delta = 1 if event.key() == Qt.Key_Down else -1
                self._move_selection(delta)
                return True
            if is_vi_navigation_chord(event.modifiers() & ~Qt.KeypadModifier):
                if event.key() == Qt.Key_J:
                    self._move_selection(1)
                    return True
                if event.key() == Qt.Key_K:
                    self._move_selection(-1)
                    return True
            if event.key() == Qt.Key_Right:
                current = self._list.currentItem()
                if current:
                    entry = current.data(Qt.UserRole)
                    if entry and entry.kind == "group":
                        self._current_group = entry.group
                        self._update_entries()
                        self._refresh_list()
                        return True
            if event.key() in (Qt.Key_Left, Qt.Key_Backspace) and not self._search.text():
                if self._current_group:
                    self._current_group = None
                    self._update_entries()
                    self._refresh_list()
                    return True
            if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab, Qt.Key_Space):
                if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                    self._activate_current_item()
                    return True
        return super().eventFilter(obj, event)

    def _move_selection(self, delta: int) -> None:
        count = self._list.count()
        if not count:
            return
        row = self._list.currentRow()
        row = max(0, min(count - 1, row + delta))
        self._list.setCurrentRow(row)

    def _activate_current_item(self) -> None:
        item = self._list.currentItem()
        if not item:
            return
        entry = item.data(Qt.UserRole)
        if not entry:
            return
        if entry.kind == "send_current":
            self.actionTriggered.emit("Send selection to Current Chat", "")
            self.hide()
        elif entry.kind == "send_new":
            self.actionTriggered.emit("Send selection to New Chat", "")
            self.hide()
        elif entry.kind == "start_chat":
            self.actionTriggered.emit("Start New Chat", "")
            self.hide()
        elif entry.kind == "load_chat":
            self.actionTriggered.emit("Open Current Chat", "")
            self.hide()
        elif entry.kind == "group":
            self._current_group = entry.group
            self._update_entries()
            self._refresh_list()
        elif entry.kind == "action":
            self.actionTriggered.emit(entry.action.title, entry.action.prompt)
            self.hide()
        elif entry.kind == "one_shot":
            # Signal a one-shot action; main window will perform a direct API call
            self.actionTriggered.emit("One-Shot Prompt Selection", "")
            self.hide()
        elif entry.kind == "custom_prompt":
            self.actionTriggered.emit("Custom Prompt", entry.label)
            self.hide()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._activate_current_item()
            return
        if event.key() == Qt.Key_Escape:
            self.hide()
            return
        if event.key() == Qt.Key_Backspace and not self._search.text() and self._current_group:
            self._current_group = None
            self._update_entries()
            self._refresh_list()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:
        self.hide()
        super().focusOutEvent(event)

    def hide(self) -> None:  # type: ignore[override]
        super().hide()
        self.closed.emit()

    def is_visible(self) -> bool:
        """Helper so parents can detect when the overlay is open."""
        return self.isVisible()


class TagSuggestOverlay(QWidget):
    """Popup list for inserting page #tags."""

    tagAccepted = Signal(str)
    closed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._all_tags: list[str] = []
        self._filter: str = ""

        self.setStyleSheet(
            "background: "
            f"{theme_value('markdown_editor.ai_overlay.bg', '#000000')}; "
            "color: "
            f"{theme_value('markdown_editor.ai_overlay.text', '#ffffff')}; "
            "border-radius: 8px; border: 1px solid "
            f"{theme_value('markdown_editor.ai_overlay.border', '#222222')};"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)
        self._search = QLineEdit()
        self._search.setPlaceholderText("Type to filter tags…")
        self._search.setStyleSheet(
            "font-size: "
            f"{theme_value('markdown_editor.ai_overlay.search_font_size_px', 16)}px; "
            "color: "
            f"{theme_value('markdown_editor.ai_overlay.search_text', '#ffffff')}; "
            "background: "
            f"{theme_value('markdown_editor.ai_overlay.search_bg', 'rgba(255, 255, 255, 0.08)')}; "
            "border: 1px solid "
            f"{theme_value('markdown_editor.ai_overlay.search_border', 'rgba(255, 255, 255, 0.5)')}; "
            "padding: 6px; border-radius: 6px;"
        )
        self._search.textChanged.connect(self._refresh_list)
        self._search.installEventFilter(self)
        layout.addWidget(self._search)
        self._list = QListWidget()
        self._list.setUniformItemSizes(True)
        self._list.setStyleSheet(
            "font-size: "
            f"{theme_value('markdown_editor.ai_overlay.list_font_size_px', 16)}px; "
            "color: "
            f"{theme_value('markdown_editor.ai_overlay.list_text', '#ffffff')}; "
            "background: transparent; padding: 2px;"
        )
        self._list.itemActivated.connect(self._accept_current)
        self._list.itemClicked.connect(lambda *_: self._accept_current())
        layout.addWidget(self._list)

    def open(self, tags: list[str], anchor: Optional[QPoint] = None) -> None:
        self._all_tags = list(tags)
        self._search.blockSignals(True)
        self._search.clear()
        self._search.blockSignals(False)
        self._refresh_list()
        parent = self.parent()
        if parent:
            width = max(220, min(420, parent.width() // 2))
            height = min(260, max(140, parent.height() // 4))
            center = parent.mapToGlobal(parent.rect().center())
            target_anchor = anchor or center
            screen_geo = popup_available_geometry(anchor=target_anchor, parent=parent)
            if anchor:
                desired = QPoint(anchor.x(), anchor.y())
            else:
                desired = QPoint(center.x() - width // 2, center.y() - height // 2)
            top_left = clamp_popup_top_left(desired, QSize(width, height), screen_geo)
            left = top_left.x()
            top = top_left.y()
            self.setGeometry(left, top, width, height)
        self.show()
        self.raise_()
        if self._list.count():
            self._list.setCurrentRow(0)
        self._search.setFocus()

    def update_filter(self, text: str) -> None:
        self._search.setText(text or "")

    def move_selection(self, delta: int) -> None:
        count = self._list.count()
        if not count:
            return
        row = self._list.currentRow()
        row = max(0, min(count - 1, row + delta))
        self._list.setCurrentRow(row)

    def current_tag(self) -> Optional[str]:
        item = self._list.currentItem()
        return item.text() if item else None

    def search_text(self) -> str:
        return self._search.text()

    def add_tag(self, tag: str) -> None:
        cleaned = tag.strip()
        if not cleaned:
            return
        if cleaned not in self._all_tags:
            self._all_tags.append(cleaned)
            self._all_tags.sort(key=lambda t: t.lower())
            self._refresh_list()

    def _refresh_list(self) -> None:
        needle = self._search.text().lower().strip()
        self._list.clear()
        for tag in self._all_tags:
            if needle and not tag.lower().startswith(needle):
                continue
            self._list.addItem(QListWidgetItem(tag))

    def _accept_current(self) -> None:
        tag = self.current_tag()
        if tag:
            self.tagAccepted.emit(tag)
        self.hide()

    def eventFilter(self, obj, event):  # type: ignore[override]
        if obj == self._search and event.type() == QEvent.KeyPress:
            mods = event.modifiers() & ~Qt.KeypadModifier
            if event.key() == Qt.Key_Escape and mods == Qt.NoModifier:
                self.hide()
                return True
            if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab) and mods == Qt.NoModifier:
                tag = self.current_tag() or self._search.text().strip()
                if tag:
                    self.tagAccepted.emit(tag)
                self.hide()
                return True
            if event.key() in (Qt.Key_Up, Qt.Key_Down) and mods == Qt.NoModifier:
                delta = -1 if event.key() == Qt.Key_Up else 1
                self.move_selection(delta)
                return True
            if event.key() in (Qt.Key_J, Qt.Key_K) and is_vi_navigation_chord(mods):
                delta = 1 if event.key() == Qt.Key_J else -1
                self.move_selection(delta)
                return True
        return super().eventFilter(obj, event)

    def focusOutEvent(self, event) -> None:
        self.hide()
        super().focusOutEvent(event)

    def hide(self) -> None:  # type: ignore[override]
        super().hide()
        self.closed.emit()
HEADING_SENTINEL_BASE = 0xE000
HEADING_MARK_PATTERN = re.compile(r"^(\s*)(#{1,5})(\s+)(.+)$", re.MULTILINE)
HEADING_SENTINEL_CHARS = "".join(chr(HEADING_SENTINEL_BASE + lvl) for lvl in range(1, HEADING_MAX_LEVEL + 1))
HEADING_DISPLAY_PATTERN = re.compile(rf"^(\s*)([{HEADING_SENTINEL_CHARS}])(.*)$", re.MULTILINE)
# Pattern to catch ALL sentinel characters (used in _from_display to strip any remaining after decoding)
STRAY_SENTINEL_PATTERN = re.compile(rf"[{HEADING_SENTINEL_CHARS}]")
# Pattern to catch ROGUE sentinels: those NOT at line start (after optional whitespace)
# Matches sentinels that appear after any non-whitespace character (embedded in text)
ROGUE_SENTINEL_PATTERN = re.compile(rf"(?<=[^\s\n])[{HEADING_SENTINEL_CHARS}]")
IMAGE_PATTERN = re.compile(
    r"!\[(?P<alt>[^\]]*)\]\((?P<path>[^)\s]+)\)(?:\{width=(?P<width>\d+)\})?", re.MULTILINE
)

IMAGE_PROP_ALT = int(QTextFormat.UserProperty)
IMAGE_PROP_ORIGINAL = IMAGE_PROP_ALT + 1
IMAGE_PROP_WIDTH = IMAGE_PROP_ALT + 2
IMAGE_PROP_NATURAL_WIDTH = IMAGE_PROP_ALT + 3
IMAGE_PROP_NATURAL_HEIGHT = IMAGE_PROP_ALT + 4

_DETAILED_LOGGING = log_enabled("editor_markdown")

def _utf16_positions(text: str) -> list[int]:
    positions = [0]
    for ch in text:
        positions.append(positions[-1] + (2 if ord(ch) > 0xFFFF else 1))
    return positions


def heading_sentinel(level: int) -> str:
    level = max(1, min(HEADING_MAX_LEVEL, level))
    return chr(HEADING_SENTINEL_BASE + level)


def heading_level_from_char(char: str) -> int:
    if not char:
        return 0
    code = ord(char) - HEADING_SENTINEL_BASE
    if 1 <= code <= HEADING_MAX_LEVEL:
        return code
    return 0

class MarkdownHighlighter(QSyntaxHighlighter):
    CODE_BLOCK_STATE = 1
    
    # Persistent class-level cache for highlighted blocks (survives page changes)
    # Key: content_hash → format_spans
    _persistent_block_cache: dict[str, list[tuple[int, int, QTextCharFormat]]] = {}
    _persistent_cache_order: list[str] = []  # LRU tracking
    _persistent_cache_max_size: int = 500  # Can cache ~500 code blocks across all files
    _cache_hits: int = 0
    _cache_misses: int = 0

    @classmethod
    def clear_persistent_cache(cls) -> None:
        cls._persistent_block_cache.clear()
        cls._persistent_cache_order.clear()
        cls._cache_hits = 0
        cls._cache_misses = 0

    def __init__(self, parent) -> None:  # type: ignore[override]
        super().__init__(parent)
        # Precompile regex patterns (avoid per-block construction)
        self._code_pattern = QRegularExpression(r"`[^`]+`")
        self._bold_italic_pattern = QRegularExpression(r"\*\*\*([^*]+)\*\*\*")
        self._bold_pattern = QRegularExpression(r"\*\*([^*]+)\*\*")
        self._italic_pattern = QRegularExpression(r"(?<!\*)\*([^*]+)\*(?!\*)")
        self._strikethrough_pattern = QRegularExpression(r"~~([^~]+)~~")
        self._highlight_pattern = QRegularExpression(r"==([^=]+)==")
        # Timing instrumentation
        self._timing_enabled = False
        self._timing_total = 0.0
        self._timing_blocks = 0
        app = QApplication.instance()
        try:
            base_lightness = app.palette().color(QPalette.ColorRole.Base).lightness() if app else 0
        except Exception:
            base_lightness = 0
        is_light_palette = base_lightness >= 128
        self.heading_format = QTextCharFormat()
        self.heading_format.setForeground(
            theme_color("markdown_editor.syntax.heading", "#8b5cf6" if is_light_palette else "#6cb4ff")
        )
        self.heading_format.setFontWeight(
            QFont.Weight(int(theme_value("markdown_editor.syntax.heading_weight", QFont.Weight.DemiBold)))
        )
        self.hidden_format = QTextCharFormat()
        transparent = QColor(0, 0, 0, 0)
        self.hidden_format.setForeground(transparent)
        # Tiny size so hidden sentinels don't create visible gaps.
        # Note: a sub-1pt size (e.g. 0.01) alone collapses width when unselected,
        # but macOS's Cocoa/CoreText selection paint path ignores fractional
        # point sizes below 1pt and re-renders the run at full size, revealing
        # raw link markup whenever it's part of a selection or search highlight.
        # 1pt + near-zero letter-spacing collapses reliably in both states.
        self.hidden_format.setFontPointSize(1)
        self.hidden_format.setFontLetterSpacingType(QFont.SpacingType.PercentageSpacing)
        self.hidden_format.setFontLetterSpacing(1)

        self._heading_multipliers = HEADING_SIZE_MULTIPLIERS
        self.heading_styles: list[QTextCharFormat] = []
        try:
            base_font = parent.defaultFont()
            base_pt = base_font.pointSizeF() or base_font.pointSize() or 14.0
        except Exception:
            base_pt = 14.0
        self._apply_heading_sizes(base_pt)

        self.bold_format = QTextCharFormat()
        self.bold_format.setForeground(theme_color("markdown_editor.syntax.bold", "#92400e" if is_light_palette else "#ffd479"))

        self.italic_format = QTextCharFormat()
        self.italic_format.setForeground(theme_color("markdown_editor.syntax.italic", "#9d174d" if is_light_palette else "#ffa7c4"))

        mono_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        if mono_font.family():
            mono_family = mono_font.family()
        else:
            mono_family = "Courier New"
        self.code_format = QTextCharFormat()
        self.code_format.setForeground(theme_color("markdown_editor.syntax.code_text", "#166534" if is_light_palette else "#a3ffab"))
        self.code_format.setBackground(theme_color("markdown_editor.syntax.code_bg", "#ecfdf5" if is_light_palette else "#2a2a2a"))
        self.code_format.setFontFamily(mono_family)
        self.code_format.setFontFixedPitch(True)
        self.code_format.setFontStyleHint(QFont.StyleHint.Monospace)

        self.quote_format = QTextCharFormat()
        self.quote_format.setForeground(theme_color("markdown_editor.syntax.quote", "#0f766e" if is_light_palette else "#7fdbff"))
        self.quote_format.setFontItalic(True)

        self.list_format = QTextCharFormat()
        pref = (config.load_effective_theme_preference() or "").strip().lower()
        using_default_dark_theme = pref in {"", "default", "dark-theme", "dark-theme.json", "theme-config", "theme-config.json"}
        if is_light_palette and using_default_dark_theme:
            list_color = "#111827"
        else:
            list_color = theme_value("markdown_editor.syntax.list", None)
            if list_color is None:
                list_color = "#111827" if is_light_palette else "#ffffff"
        self.list_format.setForeground(QColor(str(list_color)))

        self.code_block = QTextCharFormat()
        self.code_block.setBackground(theme_color("markdown_editor.syntax.code_block_bg", "#f3f4f6" if is_light_palette else "#2a2a2a"))
        self.code_block.setForeground(theme_color("markdown_editor.syntax.code_block_text", "#166534" if is_light_palette else "#a3ffab"))
        self.code_block.setFontFamily(mono_family)
        self.code_block.setFontFixedPitch(True)
        self.code_block.setFontStyleHint(QFont.StyleHint.Monospace)
        
        self.code_fence_format = QTextCharFormat()
        self.code_fence_format.setForeground(theme_color("markdown_editor.syntax.code_fence", "#6b7280" if is_light_palette else "#555555"))

        self.tag_format = QTextCharFormat()
        self.tag_format.setForeground(theme_color("markdown_editor.syntax.tag", "#b45309" if is_light_palette else "#ffa657"))

        self.checkbox_format = QTextCharFormat()
        self.checkbox_format.setForeground(theme_color("markdown_editor.syntax.checkbox", "#374151" if is_light_palette else "#c8c8c8"))
        self.checkbox_format.setFontFamily(
            theme_value("markdown_editor.syntax.checkbox_font", "Segoe UI Symbol")
        )

        self._hr_line_color = theme_color("markdown_editor.syntax.hr_line", "#9ca3af" if is_light_palette else "#60656f")
        self._hr_block_color = theme_color("markdown_editor.syntax.hr_block", "#e5e7eb" if is_light_palette else "#1e2530")
        self.hr_format = QTextCharFormat()
        self.hr_format.setForeground(self._hr_line_color)
        self.hr_format.setBackground(QColor(0, 0, 0, 0))
        self.hr_hidden_format = QTextCharFormat()
        # Use the line color as foreground so "---" blends into the
        # full-width ExtraSelection background painted by _refresh_hr_selections.
        # The font size controls the visual thickness of the HR band.
        self._hr_line_height_pt = config.load_hr_line_height()
        self.hr_hidden_format.setForeground(self._hr_line_color)
        self.hr_hidden_format.setFontPointSize(self._hr_line_height_pt)

        self.table_format = QTextCharFormat()
        self.table_format.setFontFamily(mono_family)
        self.table_format.setFontFixedPitch(True)
        self.table_format.setFontStyleHint(QFont.StyleHint.Monospace)
        self._base_font_size = base_pt
        self._table_font_size = max(6.0, base_pt - 2.0)
        self.table_format.setFontPointSize(self._table_font_size)
        self._folder_navigator_table_style = False
        self.folder_table_row_format = QTextCharFormat(self.table_format)
        self.folder_table_header_format = QTextCharFormat(self.table_format)
        self.folder_table_separator_format = QTextCharFormat(self.table_format)
        
        # Strikethrough format
        self.strikethrough_format = QTextCharFormat()
        self.strikethrough_format.setForeground(theme_color("markdown_editor.syntax.strikethrough", "#6b7280" if is_light_palette else "#888888"))
        self.strikethrough_format.setFontStrikeOut(True)
        
        # Highlight format
        self.highlight_format = QTextCharFormat()
        self.highlight_format.setBackground(theme_color("markdown_editor.syntax.highlight_bg", "#ffff00"))
        self.highlight_format.setForeground(theme_color("markdown_editor.syntax.highlight_text", "#000000"))
        
        # Bold+Italic combined format
        self.bold_italic_format = QTextCharFormat()
        self.bold_italic_format.setForeground(theme_color("markdown_editor.syntax.bold_italic", "#7c2d12" if is_light_palette else "#ffb8d1"))
        self.bold_italic_format.setFontWeight(QFont.Weight.Bold)
        self.bold_italic_format.setFontItalic(True)

        self._reset_code_block_cache()
        self._init_pygments(config.load_pygments_style("monokai"))
        
        # Persistent block-level highlighting cache (shared across all documents)
        # Cache key: content_hash → (format_spans, access_time)
        # This persists across page loads for dramatic speedup on code-heavy pages

    def _apply_heading_sizes(self, base_pt: float) -> None:
        """Recompute heading sizes from the current base font size."""
        safe_base = max(6.0, base_pt or 14.0)
        self.heading_styles = []
        for mult in self._heading_multipliers:
            fmt = QTextCharFormat(self.heading_format)
            fmt.setFontPointSize(safe_base * mult)
            self.heading_styles.append(fmt)

    def set_base_font_size(self, base_pt: float) -> None:
        """Update heading/table sizes when the editor zoom changes."""
        self._base_font_size = max(6.0, base_pt or 14.0)
        self._apply_heading_sizes(self._base_font_size)
        self._table_font_size = max(6.0, self._base_font_size - 2.0)
        self.table_format.setFontPointSize(self._table_font_size)
        if self._folder_navigator_table_style:
            self.set_folder_navigator_table_style(True)
        else:
            self.rehighlight()

    def set_folder_navigator_table_style(self, enabled: bool) -> None:
        """Enable the richer pipe-table treatment used only by Folder Navigator."""
        self._folder_navigator_table_style = bool(enabled)
        app = QApplication.instance()
        try:
            light = app.palette().color(QPalette.ColorRole.Base).lightness() >= 128
        except Exception:
            light = False
        self.folder_table_row_format = QTextCharFormat(self.table_format)
        self.folder_table_row_format.setBackground(QColor("#f3f6fa" if light else "#20252d"))
        self.folder_table_header_format = QTextCharFormat(self.table_format)
        self.folder_table_header_format.setBackground(QColor("#dce8f7" if light else "#29384b"))
        self.folder_table_header_format.setForeground(QColor("#172033" if light else "#f2f6fb"))
        self.folder_table_header_format.setFontWeight(QFont.Weight.DemiBold)
        self.folder_table_separator_format = QTextCharFormat(self.table_format)
        self.folder_table_separator_format.setBackground(QColor("#e6edf6" if light else "#253244"))
        self.folder_table_separator_format.setForeground(QColor("#52739a" if light else "#8fb8e8"))
        self.rehighlight()

    def _reset_code_block_cache(self) -> None:
        self._code_block_spans: dict[int, list[tuple[int, int, QTextCharFormat]]] = {}
        self._active_code_lang: Optional[str] = None

    def _init_pygments(self, style_name: Optional[str] = None) -> None:
        self._pygments_enabled = False
        try:
            from pygments.formatters.html import HtmlFormatter
            from pygments.lexers import get_lexer_by_name, TextLexer
            from pygments import lex
        except Exception as exc:
            logger.warning("Pygments unavailable; code fences stay monospace only: %s", exc)
            return

        self._pygments_enabled = True
        chosen_style = style_name or "monokai"
        self._pygments_style_name = chosen_style
        self._pygments_lex = lex
        try:
            self._pygments_formatter = HtmlFormatter(style=chosen_style)
        except Exception:
            self._pygments_formatter = HtmlFormatter(style="monokai")
            self._pygments_style_name = "monokai"
        self._pygments_get_lexer = get_lexer_by_name
        self._pygments_text_lexer = TextLexer
        self._pygments_format_cache: dict[str, QTextCharFormat] = {}
        self._pygments_lexer_cache: dict[str, object] = {}

    def set_pygments_style(self, style_name: str) -> None:
        """Update the Pygments style and rehighlight."""
        self._init_pygments(style_name)
        self._reset_code_block_cache()
        type(self).clear_persistent_cache()
        try:
            self.rehighlight()
        except Exception:
            pass

    def _extract_fence_language(self, text: str) -> Optional[str]:
        if not text.startswith("```"):
            return None
        lang = text[3:].strip()
        return lang or None

    def _lexer_for_language(self, lang: Optional[str]):
        if not self._pygments_enabled:
            return None
        cache_key = (lang or "").lower()
        if cache_key in self._pygments_lexer_cache:
            return self._pygments_lexer_cache[cache_key]
        try:
            lexer = self._pygments_get_lexer(cache_key) if cache_key else self._pygments_text_lexer()
        except Exception:
            lexer = self._pygments_text_lexer()
        self._pygments_lexer_cache[cache_key] = lexer
        return lexer

    def _format_for_token(self, token) -> QTextCharFormat:
        if not self._pygments_enabled:
            return self.code_block

        key = str(token)
        fmt = self._pygments_format_cache.get(key)
        if fmt:
            return fmt

        style = None
        lookup_token = token
        while lookup_token is not None:
            try:
                style = self._pygments_formatter.style.style_for_token(lookup_token)
                break
            except KeyError:
                parent = getattr(lookup_token, "parent", None)
                if parent is None or parent == lookup_token:
                    lookup_token = None
                else:
                    lookup_token = parent
        if style is None:
            style = {}
        fmt = QTextCharFormat(self.code_block)
        base_fg = self.code_block.foreground().color()
        base_bg = self.code_block.background().color()

        # Keep plain text tokens on the theme's base code colors so `txt` fences stay readable.
        is_text_token = key == "Token.Text" or key.startswith("Token.Text.")

        if style.get("color") and not is_text_token:
            candidate_fg = QColor(f"#{style['color']}")
            if candidate_fg.isValid() and self._color_contrast_ratio(candidate_fg, base_bg) >= 3.0:
                fmt.setForeground(candidate_fg)
            else:
                fmt.setForeground(base_fg)
        else:
            fmt.setForeground(base_fg)

        # Avoid per-token background overrides from Pygments; rely on theme code block background.
        fmt.setBackground(base_bg)
        if style.get("bold"):
            fmt.setFontWeight(QFont.Weight.Bold)
        if style.get("italic"):
            fmt.setFontItalic(True)
        if style.get("underline"):
            fmt.setFontUnderline(True)
        self._pygments_format_cache[key] = fmt
        return fmt

    @staticmethod
    def _color_contrast_ratio(fg: QColor, bg: QColor) -> float:
        """Return WCAG contrast ratio between two QColor values."""
        def channel(c: float) -> float:
            c = c / 255.0
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

        def luminance(color: QColor) -> float:
            return (
                0.2126 * channel(color.red())
                + 0.7152 * channel(color.green())
                + 0.0722 * channel(color.blue())
            )

        l1 = luminance(fg)
        l2 = luminance(bg)
        lighter = max(l1, l2)
        darker = min(l1, l2)
        return (lighter + 0.05) / (darker + 0.05)

    def _cache_code_block_spans(self, start_block, lang: Optional[str]) -> None:
        if not self._pygments_enabled:
            return
        lexer = self._lexer_for_language(lang)
        if lexer is None:
            return

        blocks = []
        lines = []
        block = start_block
        while block.isValid():
            text = block.text()
            if text.startswith("```"):
                break
            blocks.append(block)
            lines.append(text)
            block = block.next()

        if not blocks:
            return

        code = "\n".join(lines)
        try:
            tokens = self._pygments_lex(code, lexer)
        except Exception as exc:
            logger.debug("Pygments lexing failed for %s: %s", lang or "plain", exc)
            return

        line_idx = 0
        col = 0
        for token_type, value in tokens:
            remaining = value
            while remaining:
                newline = remaining.find("\n")
                if newline == -1:
                    part = remaining
                    remaining = ""
                else:
                    part = remaining[:newline]
                    remaining = remaining[newline + 1 :]
                if line_idx >= len(blocks):
                    break
                if part:
                    fmt = self._format_for_token(token_type)
                    block_number = blocks[line_idx].blockNumber()
                    self._code_block_spans.setdefault(block_number, []).append((col, len(part), fmt))
                    col += len(part)
                if newline != -1:
                    line_idx += 1
                    col = 0

    def _ensure_code_block_cache(self, block) -> None:
        """If a rehighlight starts mid-block, rebuild cached spans by scanning backward to the fence."""
        if not self._pygments_enabled or block.blockNumber() in self._code_block_spans:
            return
        fence = block.previous()
        while fence.isValid():
            text = fence.text()
            if text.startswith("```"):
                lang = self._extract_fence_language(text)
                self._cache_code_block_spans(fence.next(), lang)
                break
            fence = fence.previous()

    def _scan_inline_patterns(self, text: str) -> list[tuple[int, int, str]]:
        """Single-pass scanner for all inline markdown patterns.
        
        Returns list of (start, length, pattern_name) tuples.
        Uses combined regex for efficiency - one pass instead of 10+.
        """
        # Combined pattern with named groups - matches all inline markdown in priority order
        combined = re.compile(
            r'(?P<code>`[^`]+`)|'
            r'(?P<bold_italic>\*\*\*[^*]+\*\*\*)|'
            r'(?P<bold>\*\*[^*]+\*\*)|'
            r'(?P<italic>(?<!\*)\*[^*]+\*(?!\*))|'
            r'(?P<strike>~~[^~]+~~)|'
            r'(?P<highlight>==[^=]+==)|'
            r'(?P<tag>(?<![\w.+-])@[A-Za-z0-9_]+|(?<!\S)#[A-Za-z0-9]*[A-Za-z][A-Za-z0-9]*(?=\s|$))|'
            r'(?P<wiki_link>\[(?:\\.|[^\\|\]])*\|(?:\\.|[^\\\]])*\])|'
            r'(?P<camel_link>(?<!\S)\+[A-Za-z][\w]*(?=\s|$))|'
            r'(?P<colon_link>(?<!\S):[^\s\[\]]+(?:#[^\s\[\]]+)?)|'
            r'(?P<file_link>\[[^\]]+\]\s*\((?:\./)?[^)\n]+\.[A-Za-z0-9]{1,8}\))|'
            r'(?P<http_url>https?://[^\s<>"{}|\\^`\[\]]+)'
        )
        
        tokens = []
        for match in combined.finditer(text):
            # Find which named group matched
            for name, value in match.groupdict().items():
                if value is not None:
                    tokens.append((match.start(), match.end() - match.start(), name))
                    break
        
        return tokens
    
    def _apply_inline_code_formatting(self, text: str) -> None:
        """Hide backticks and apply inline code formatting for a line."""
        iterator = self._code_pattern.globalMatch(text)
        while iterator.hasNext():
            match = iterator.next()
            start = match.capturedStart()
            length = match.capturedLength()

            # Pattern: `content`
            if length >= 2:  # At least `x`
                content_start = start + 1  # Skip opening `
                content_length = length - 2  # Exclude both ` markers

                # Hide opening `
                self.setFormat(start, 1, self.hidden_format)

                # Apply code format to content
                if content_length > 0:
                    self.setFormat(content_start, content_length, self.code_format)

                # Hide closing `
                self.setFormat(start + length - 1, 1, self.hidden_format)

    def highlightBlock(self, text: str) -> None:  # type: ignore[override]
        import time
        # Rich highlighting runs on the GUI thread. Copied HTML and minified
        # content can turn a single block into an expensive regex scan.
        if len(text) > 2_048:
            previous_state = self.previousBlockState()
            if text.startswith("```"):
                self.setCurrentBlockState(
                    0 if previous_state == self.CODE_BLOCK_STATE else self.CODE_BLOCK_STATE
                )
            else:
                self.setCurrentBlockState(previous_state)
            return
        t0 = time.perf_counter() if self._timing_enabled else 0.0
        app = QApplication.instance()
        try:
            base_lightness = app.palette().color(QPalette.ColorRole.Base).lightness() if app else 0
        except Exception:
            base_lightness = 0
        is_light_palette = base_lightness >= 128

        block = self.currentBlock()
        block_num = block.blockNumber()
        
        # Use content hash for persistent caching across page loads
        folder_table_style = bool(getattr(self, "_folder_navigator_table_style", False))
        next_is_table_separator = bool(
            folder_table_style
            and block.next().isValid()
            and TABLE_SEP_PATTERN.match(block.next().text())
        )
        cache_material = (
            f"folder-table:{block_num & 1}:{int(next_is_table_separator)}:{text}"
            if folder_table_style else text
        )
        content_hash = hashlib.md5(cache_material.encode('utf-8')).hexdigest()[:16]
        
        # Check persistent cache for this block content
        if content_hash in type(self)._persistent_block_cache:
            cached_spans = type(self)._persistent_block_cache[content_hash]
            # Cache hit - apply cached formats and return
            for start, length, fmt in cached_spans:
                self.setFormat(start, length, fmt)
            # Update LRU access order
            if content_hash in type(self)._persistent_cache_order:
                type(self)._persistent_cache_order.remove(content_hash)
            type(self)._persistent_cache_order.append(content_hash)
            type(self)._cache_hits += 1
            if self._timing_enabled:
                self._timing_blocks += 1
                self._timing_total += time.perf_counter() - t0
            return
        
        type(self)._cache_misses += 1
        # Track all format operations for caching
        self._current_format_spans: list[tuple[int, int, QTextCharFormat]] = []
        self._capturing_formats = True
        if not block.previous().isValid():
            self._reset_code_block_cache()

        prev_state = self.previousBlockState()
        in_code_block = (prev_state == self.CODE_BLOCK_STATE)
        
        # Check if this line starts or ends a code block
        if text.startswith("```"):
            if in_code_block:
                self._active_code_lang = None
            else:
                self._active_code_lang = self._extract_fence_language(text)
                self._cache_code_block_spans(block.next(), self._active_code_lang)
            in_code_block = not in_code_block
            self.setCurrentBlockState(self.CODE_BLOCK_STATE if in_code_block else 0)
            self.setFormat(0, len(text), self.code_fence_format)
            if self._timing_enabled:
                self._timing_blocks += 1
                self._timing_total += time.perf_counter() - t0
            return
        elif in_code_block:
            self.setCurrentBlockState(self.CODE_BLOCK_STATE)
            self.setFormat(0, len(text), self.code_block)
            self._ensure_code_block_cache(block)
            spans = self._code_block_spans.get(block.blockNumber())
            if spans:
                for start, length, fmt in spans:
                    if length > 0 and start < len(text):
                        self.setFormat(start, min(length, len(text) - start), fmt)
            if self._timing_enabled:
                self._timing_blocks += 1
                self._timing_total += time.perf_counter() - t0
            return
        else:
            self.setCurrentBlockState(0)

        stripped = text.lstrip()
        indent = len(text) - len(stripped)
        utf16_positions = _utf16_positions(text)

        def set_format_cp_span(start_cp: int, end_cp: int, fmt: QTextCharFormat) -> None:
            """Apply format from codepoint offsets by converting to UTF-16 units."""
            start_cp = max(0, min(start_cp, len(text)))
            end_cp = max(start_cp, min(end_cp, len(text)))
            if end_cp <= start_cp:
                return
            start_u16 = utf16_positions[start_cp]
            end_u16 = utf16_positions[end_cp]
            if end_u16 > start_u16:
                self.setFormat(start_u16, end_u16 - start_u16, fmt)

        for comment in re.finditer(r"<!--.*?-->", text):
            set_format_cp_span(comment.start(), comment.end(), self.hidden_format)

        level = heading_level_from_char(stripped[0]) if stripped else 0
        heading_applied = False
        if level:
            fmt = self.heading_styles[min(level, len(self.heading_styles)) - 1]
            set_format_cp_span(indent + 1, len(text), fmt)
            set_format_cp_span(indent, indent + 1, self.hidden_format)
            heading_applied = True
        elif stripped.startswith("#"):
            hashes = len(stripped) - len(stripped.lstrip("#"))
            if 1 <= hashes <= HEADING_MAX_LEVEL and stripped[hashes:hashes + 1] == " ":
                fmt = self.heading_styles[min(hashes, len(self.heading_styles)) - 1]
                set_format_cp_span(indent + hashes + 1, len(text), fmt)
                heading_applied = True

        # Headings keep their own typography. Process inline emphasis using
        # copies of that format rather than the body rules, which would reset
        # the heading size/color or leave Markdown delimiters visible on paste.
        if heading_applied:
            self._apply_inline_code_formatting(text)
            heading_format = QTextCharFormat(fmt)
            delimiters = {"bold": 2, "italic": 1, "bold_italic": 3, "strike": 2, "highlight": 2}
            for start, length, kind in self._scan_inline_patterns(text):
                width = delimiters.get(kind)
                if width is None:
                    continue
                inline_format = QTextCharFormat(heading_format)
                if kind in {"bold", "bold_italic"}:
                    inline_format.setFontWeight(QFont.Weight.Bold)
                if kind in {"italic", "bold_italic"}:
                    inline_format.setFontItalic(True)
                if kind == "strike":
                    inline_format.setFontStrikeOut(True)
                if kind == "highlight":
                    inline_format.setBackground(self.highlight_format.background())
                set_format_cp_span(start, start + width, self.hidden_format)
                set_format_cp_span(start + width, start + length - width, inline_format)
                set_format_cp_span(start + length - width, start + length, self.hidden_format)
            if self._timing_enabled:
                self._timing_blocks += 1
                self._timing_total += time.perf_counter() - t0
            return

        is_table_separator = bool(TABLE_SEP_PATTERN.match(text))
        folder_pipe_row = bool(
            folder_table_style and re.search(r"(?<!\\)\|", text)
        )
        is_table = bool(
            TABLE_ROW_PATTERN.match(text) or is_table_separator or folder_pipe_row
        )

        if text.strip().startswith(("- ", "* ", "+ ", "• ")):
            self.setFormat(0, len(text), self.list_format)
        
        # Blockquotes - handle > and >> (nested)
        stripped_for_quote = text.lstrip()
        if stripped_for_quote.startswith(">"):
            # Count the number of > markers
            idx = 0
            while idx < len(stripped_for_quote) and stripped_for_quote[idx] == '>':
                idx += 1
            # Skip optional space after >
            if idx < len(stripped_for_quote) and stripped_for_quote[idx] == ' ':
                idx += 1

            # Hide the > markers and optional spaces
            quote_start = len(text) - len(stripped_for_quote)
            self.setFormat(quote_start, idx, self.hidden_format)

            # Style the remaining text as quote
            remaining_length = len(text) - quote_start - idx
            if remaining_length > 0:
                self.setFormat(quote_start + idx, remaining_length, self.quote_format)
        
        stripped_hr = text.strip()
        if stripped_hr in ("---", "***", "___"):
            self.setFormat(0, len(text), self.hr_hidden_format)
        
        # Apply monospace + compact font to table rows last so pipes align
        if is_table:
            if folder_table_style:
                if is_table_separator:
                    table_line_format = self.folder_table_separator_format
                elif next_is_table_separator:
                    table_line_format = self.folder_table_header_format
                else:
                    table_line_format = QTextCharFormat(self.folder_table_row_format)
                    if block_num & 1:
                        alternate = QColor(table_line_format.background().color())
                        alternate.setAlpha(185)
                        table_line_format.setBackground(alternate)
                self.setFormat(0, len(text), table_line_format)
            else:
                table_line_format = self.table_format
                self.setFormat(0, len(text), table_line_format)
        
        # === PHASE 2: Single-pass inline pattern scanner ===
        # Scan all patterns once instead of 10+ separate passes
        tokens = self._scan_inline_patterns(text)
        
        # Track bold_italic ranges to avoid double-formatting
        bold_italic_ranges = []
        
        # Build display link exclusion zones (sentinel-delimited links)
        display_link_spans: list[tuple[int, int]] = []
        idx = 0
        while idx < len(text):
            if text[idx] == LINK_SENTINEL:
                link_start = idx + 1
                link_end = text.find(LINK_SENTINEL, link_start)
                if link_end > link_start:
                    label_start = link_end + 1
                    label_end = text.find(LINK_SENTINEL, label_start)
                    if label_end >= label_start:
                        link_fmt = QTextCharFormat()
                        link_fmt.setForeground(theme_color("markdown_editor.syntax.link", "#4fa3ff"))
                        link_fmt.setFontUnderline(True)
                        # Hide opening sentinel and link
                        self.setFormat(idx, label_start - idx, self.hidden_format)
                        # If label is empty, show the link; otherwise show the label
                        if label_end == label_start:
                            visible_end = link_end
                            if link_end > link_start and text[link_end - 1] == "|":
                                visible_end -= 1
                            if visible_end > link_start:
                                self.setFormat(link_start, visible_end - link_start, link_fmt)
                        else:
                            self.setFormat(label_start, label_end - label_start, link_fmt)
                        self.setFormat(label_end, 1, self.hidden_format)
                        display_link_spans.append((idx, label_end + 1))
                        idx = label_end + 1
                        continue
            idx += 1
        
        # Build wiki link exclusion zones
        wiki_spans: list[tuple[int, int]] = []
        
        # Apply token formats
        for start, length, token_type in tokens:
            end = start + length
            
            # Check if inside display link
            inside_display = any(ds <= start and end <= de for (ds, de) in display_link_spans)
            
            if token_type == 'code':
                # Inline code: `content`
                if length >= 2:
                    self.setFormat(start, 1, self.hidden_format)  # opening `
                    self.setFormat(start + 1, length - 2, self.code_format)  # content
                    self.setFormat(start + length - 1, 1, self.hidden_format)  # closing `
                
            elif token_type == 'bold_italic':
                # ***content***
                bold_italic_ranges.append((start, end))
                if length >= 6:
                    self.setFormat(start, 3, self.hidden_format)
                    fmt = QTextCharFormat()
                    fmt.setFontWeight(QFont.Weight.Bold)
                    fmt.setFontItalic(True)
                    fmt.setForeground(theme_color("markdown_editor.syntax.bold_italic", "#7c2d12" if is_light_palette else "#ffb8d1"))
                    self.setFormat(start + 3, length - 6, fmt)
                    self.setFormat(start + length - 3, 3, self.hidden_format)
                
            elif token_type == 'bold':
                # **content** - skip if inside bold_italic
                overlaps = any(bi_start <= start < bi_end or bi_start < end <= bi_end 
                              for bi_start, bi_end in bold_italic_ranges)
                if not overlaps and length >= 4:
                    self.setFormat(start, 2, self.hidden_format)
                    fmt = QTextCharFormat()
                    fmt.setFontWeight(QFont.Weight.Bold)
                    fmt.setForeground(theme_color("markdown_editor.syntax.bold", "#92400e" if is_light_palette else "#ffd479"))
                    self.setFormat(start + 2, length - 4, fmt)
                    self.setFormat(start + length - 2, 2, self.hidden_format)
                    
            elif token_type == 'italic':
                # *content* - skip if inside bold_italic
                overlaps = any(bi_start <= start < bi_end or bi_start < end <= bi_end 
                              for bi_start, bi_end in bold_italic_ranges)
                if not overlaps and length >= 2:
                    self.setFormat(start, 1, self.hidden_format)
                    fmt = QTextCharFormat()
                    fmt.setFontItalic(True)
                    fmt.setForeground(theme_color("markdown_editor.syntax.italic", "#9d174d" if is_light_palette else "#ffa7c4"))
                    self.setFormat(start + 1, length - 2, fmt)
                    self.setFormat(start + length - 1, 1, self.hidden_format)
                    
            elif token_type == 'strike':
                # ~~content~~
                if length >= 4:
                    self.setFormat(start, 2, self.hidden_format)
                    self.setFormat(start + 2, length - 4, self.strikethrough_format)
                    self.setFormat(start + length - 2, 2, self.hidden_format)
                
            elif token_type == 'highlight':
                # ==content==
                if length >= 4:
                    self.setFormat(start, 2, self.hidden_format)
                    self.setFormat(start + 2, length - 4, self.highlight_format)
                    self.setFormat(start + length - 2, 2, self.hidden_format)
                
            elif token_type == 'tag':
                # @tag or #tag
                self.setFormat(start, length, self.tag_format)
                
            elif token_type == 'wiki_link':
                # [link|label] - track span and format label
                wiki_spans.append((start, end))
                pipe_pos = text.find('|', start, end)
                if pipe_pos != -1:
                    label_start = pipe_pos + 1
                    label_length = end - label_start - 1  # -1 for closing ]
                    link_fmt = QTextCharFormat()
                    link_fmt.setForeground(theme_color("markdown_editor.syntax.link", "#2563eb" if is_light_palette else "#4fa3ff"))
                    link_fmt.setFontUnderline(True)
                    self.setFormat(label_start, label_length, link_fmt)
                    
            elif token_type == 'camel_link':
                # +PageName - skip if inside wiki or display link
                inside_wiki = any(ws <= start and end <= we for (ws, we) in wiki_spans)
                if not inside_wiki and not inside_display:
                    link_fmt = QTextCharFormat()
                    link_fmt.setForeground(theme_color("markdown_editor.syntax.link", "#2563eb" if is_light_palette else "#4fa3ff"))
                    link_fmt.setFontUnderline(True)
                    self.setFormat(start, length, link_fmt)
                    
            elif token_type == 'colon_link':
                # :Page:Name - skip if inside wiki or display link
                inside_wiki = any(ws <= start and end <= we for (ws, we) in wiki_spans)
                if not inside_wiki and not inside_display:
                    link_fmt = QTextCharFormat()
                    link_fmt.setForeground(theme_color("markdown_editor.syntax.link", "#2563eb" if is_light_palette else "#4fa3ff"))
                    link_fmt.setFontUnderline(True)
                    self.setFormat(start, length, link_fmt)
                    
            elif token_type == 'file_link':
                # [text](./file.ext) - skip if overlaps wiki link
                inside_wiki = any(ws <= start and end <= we for (ws, we) in wiki_spans)
                if not inside_wiki:
                    bracket_end = text.find(']', start)
                    if bracket_end != -1 and bracket_end < end:
                        label_start = start + 1
                        label_length = bracket_end - label_start
                        link_fmt = QTextCharFormat()
                        link_fmt.setForeground(theme_color("markdown_editor.syntax.link", "#2563eb" if is_light_palette else "#4fa3ff"))
                        link_fmt.setFontUnderline(True)
                        self.setFormat(start, 1, self.hidden_format)  # [
                        self.setFormat(label_start, label_length, link_fmt)
                        self.setFormat(bracket_end, end - bracket_end, self.hidden_format)  # ](...)
                        
            elif token_type == 'http_url':
                # https://... - skip if inside wiki or display link
                inside_wiki = any(ws <= start and end <= we for (ws, we) in wiki_spans)
                if not inside_display and not inside_display:
                    link_fmt = QTextCharFormat()
                    link_fmt.setForeground(theme_color("markdown_editor.syntax.link", "#2563eb" if is_light_palette else "#4fa3ff"))
                    link_fmt.setFontUnderline(True)
                    self.setFormat(start, length, link_fmt)
        
        # Checkbox symbols (☐☑) - not in scanner, handled separately
        stripped2 = text.lstrip()
        if stripped2.startswith("☐") or stripped2.startswith("☑"):
            offset = len(text) - len(stripped2)
            self.setFormat(offset, 1, self.checkbox_format)

        # Durable capture IDs remain in Markdown without becoming editor content.
        for comment in re.finditer(r"<!--.*?-->", text):
            set_format_cp_span(comment.start(), comment.end(), self.hidden_format)

        if is_table and folder_table_style:
            pipe_format = QTextCharFormat(table_line_format)
            pipe_format.setForeground(QColor("#52739a" if is_light_palette else "#8fb8e8"))
            pipe_format.setFontWeight(QFont.Weight.DemiBold)
            for pipe in re.finditer(r"(?<!\\)\|", text):
                set_format_cp_span(pipe.start(), pipe.end(), pipe_format)

        # Store computed formats in persistent cache
        self._capturing_formats = False
        type(self)._persistent_block_cache[content_hash] = self._current_format_spans
        self._current_format_spans = []
        # Update LRU access order
        if content_hash in type(self)._persistent_cache_order:
            type(self)._persistent_cache_order.remove(content_hash)
        type(self)._persistent_cache_order.append(content_hash)
        # Evict oldest if cache exceeds limit
        if len(type(self)._persistent_block_cache) > type(self)._persistent_cache_max_size:
            oldest = type(self)._persistent_cache_order.pop(0)
            type(self)._persistent_block_cache.pop(oldest, None)
        
        if self._timing_enabled:
            self._timing_total += (time.perf_counter() - t0)
            self._timing_blocks += 1

    def setFormat(self, start: int, count: int, format: QTextCharFormat) -> None:  # type: ignore[override]
        """Override setFormat to capture formatting spans for cache."""
        super().setFormat(start, count, format)
        if getattr(self, '_capturing_formats', False) and count > 0:
            # Make a copy of the format to avoid reference issues
            fmt_copy = QTextCharFormat(format)
            self._current_format_spans.append((start, count, fmt_copy))
    
    def reset_timing(self):
        self._timing_total = 0.0
        self._timing_blocks = 0

    def enable_timing(self, enabled: bool):
        self._timing_enabled = enabled


class MarkdownEditor(QTextEdit):
    TASK_HOVER_RAIL_WIDTH = 34

    def _convert_camelcase_links(self, text: str) -> str:
        """Convert +CamelCase links to colon-style links [:Path:Path:Page|+CamelCase] using current page context, but only if not already inside a [link|label]."""
        import re
        from pathlib import Path
        from sp.server.adapters.files import PAGE_SUFFIX, PAGE_SUFFIXES
        from .path_utils import path_to_colon
        current_path = self.current_relative_path() if hasattr(self, "current_relative_path") else None
        base_dir: Optional[Path] = None
        if current_path:
            try:
                current = Path(current_path)
                # When pointed at /Page/Page.md, use the containing folder as the base
                base_dir = current.parent if current.suffix in PAGE_SUFFIXES else current
            except Exception:
                base_dir = None
        # Find all [link|label] spans so we can skip +CamelCase in the label part
        link_spans = []
        for m in WIKI_LINK_STORAGE_PATTERN.finditer(text):
            # Mark the label part (after the unescaped delimiter |)
            link_start = m.start()
            label_start = link_start + 1 + len(m.group("link")) + 1
            link_spans.append((label_start, m.end() - 1))  # exclude the closing ]
        def is_in_label(pos):
            return any(start <= pos < end for start, end in link_spans)
        allowed_prefixes = {"(", "[", "{", "<", "'", '"'}
        def replacer(match):
            start = match.start()
            if is_in_label(start):
                return match.group(0)  # Don't replace if in label part
            if start > 0:
                prev = text[start - 1]
                # Only convert when +CamelCase appears after whitespace or opening punctuation.
                if not prev.isspace() and prev not in allowed_prefixes:
                    return match.group(0)
            link = match.group('link')
            label = link  # Just the page name, no plus
            if base_dir:
                target_path = (base_dir / link / f"{link}{PAGE_SUFFIX}").as_posix()
                if not target_path.startswith("/"):
                    target_path = f"/{target_path}"
                colon_path = path_to_colon(target_path)
            else:
                colon_path = path_to_colon(f"/{link}/{link}{PAGE_SUFFIX}")
            return f"[:{colon_path}|{label}]"
        # Replace +CamelCase only if not in the label part of a [link|label]
        return re.sub(r'(?<!\S)\+(?P<link>[A-Za-z][\w]*)(?=\s|$)', replacer, text)
    imageEdited = Signal(str)
    imageSaved = Signal(str)
    focusLost = Signal()
    cursorMoved = Signal(int)
    linkActivated = Signal(str)
    linkHovered = Signal(str)  # Emits link path when hovering/cursor over a link
    linkCopied = Signal(str)  # Emits link text when a link is copied via context menu
    headingsChanged = Signal(list)
    viewportResized = Signal()
    editPageSourceRequested = Signal(str)  # Emits file path when user wants to edit page source
    openFileLocationRequested = Signal(str)  # Emits file path when user wants to open file location
    locateInNavigatorRequested = Signal(str)  # Emits current page path when locator is requested
    insertDateRequested = Signal()
    attachmentDropped = Signal(str)  # Emits filename when a file is dropped into the editor
    backlinksRequested = Signal(str)  # Emits current page path when backlinks are requested
    linkRelationsPopupRequested = Signal(str)  # Emits current page path or link target for links popup
    aiChatRequested = Signal(str)  # Emits current page path when AI Chat is requested
    aiChatSendRequested = Signal(str)  # Send selected/whole text to the open chat
    aiChatPageFocusRequested = Signal(str)  # Request the chat tab focused on this page
    aiInlinePromptRequested = Signal(QPoint, int)  # QPoint(global), insert_pos
    aiActionRequested = Signal(str, str, str)  # title, prompt, text
    deletePageRequested = Signal(QPoint)  # Request deleting the current page (with global position)
    printPageRequested = Signal(str)  # Request printing the current page
    findBarRequested = Signal(bool, bool, str)  # replace_mode, backwards_first, seed_query
    viInsertModeChanged = Signal(bool)  # Emits True when editor is in insert mode
    viNavigationEscapePressed = Signal()  # Unused Esc while in vi navigation mode
    navigationEscapePressed = Signal()  # Unused Esc outside vi insert mode
    headingPickerRequested = Signal(object, bool)  # QPoint(global), prefer_above
    vaultPickerRequested = Signal(object, bool)  # QPoint(global), prefer_above
    bookmarkPickerRequested = Signal()  # Request bookmark quick picker
    pageTagInserted = Signal(str)  # Emits tag when a new page tag is inserted
    taskEditRequested = Signal(int, object)  # zero-based block number, global anchor
    LIST_INDENT_UNIT = "  "
    _VI_EXTRA_KEY = QTextFormat.UserProperty + 1
    _VI_LINE_EXTRA_KEY = QTextFormat.UserProperty + 4
    _FLASH_EXTRA_KEY = QTextFormat.UserProperty + 2
    _HR_EXTRA_KEY = QTextFormat.UserProperty + 3
    _LOAD_GUARD_DEPTH = 0  # class-level: block cursor/link work during any markdown load
    _block_count_guard: bool = False
    
    # Small LRU cache for converted display text (optimizes back/forth navigation)
    # Cache key: (file_path, content_hash) → display_text
    # Keeps ~5 recently viewed pages hot for fast re-loading
    _display_cache: dict[tuple[str, str], str] = {}
    _display_cache_order: list[tuple[str, str]] = []  # LRU tracking
    _display_cache_max_size: int = 5

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._teardown_done: bool = False
        self._current_path: Optional[str] = None
        self._last_context_menu_global_pos: Optional[QPoint] = None
        self._context_menu_selection: Optional[tuple[int, int]] = None
        # Context menus temporarily take focus (QMenu is a popup widget). That can trigger
        # focusOutEvent and upstream autosave handlers; suppress that specific focus-loss.
        self._suppress_focus_lost_once: bool = False
        # General-purpose focus loss suppression used by popup overlays/dialogs that
        # should not trigger autosave writes (e.g., one-shot prompt overlay).
        self._focus_lost_suppression_depth: int = 0
        self._inline_ocr_worker: Optional[InlineImageOcrWorker] = None
        self._inline_ocr_progress: Optional[QProgressDialog] = None
        self._inline_ocr_context: Optional[InlineImageContext] = None
        self._vault_root: Optional[Path] = None
        self._fit_inline_images = False
        self._fitted_image_resources: dict[str, tuple[QImage, int]] = {}
        self._remote_mode = False
        self._remote_cache_root: Optional[Path] = None
        self._api_base: Optional[str] = None
        self._http_client: Optional[httpx.Client] = None
        self._auth_prompt: Optional[Callable[[], bool]] = None
        self._vi_mode_active: bool = False
        self._vi_cursor_style: str = "line"
        try:
            self._vault_accent_color: Optional[str] = config.load_vault_accent_color()
        except Exception:
            self._vault_accent_color = None
        self._vi_cursor_color_cache: Optional[tuple[str, QColor, QColor]] = None
        self._vi_default_cursor_width: int = max(1, self.cursorWidth())
        try:
            self._vi_block_cursor_width: int = max(2, self.fontMetrics().horizontalAdvance("M"))
        except Exception:
            self._vi_block_cursor_width = 8
        self._vi_saved_flash_time: Optional[int] = None
        self._vi_last_cursor_pos: int = -1
        self._cursor_scroll_animation: Optional[QPropertyAnimation] = None
        self._cursor_scroll_guard: bool = False
        self._vi_feature_enabled: bool = False
        self._vi_insert_mode: bool = False
        self._vi_last_edit: Optional[Callable[[], None]] = None
        self._vi_clipboard: str = ""
        self._vi_pending_activation: bool = False
        self._vi_has_painted: bool = False
        self._vi_paint_in_progress: bool = False
        self._vi_activation_timer: Optional[QTimer] = None
        self._vi_pending_prefix: Optional[str] = None
        self._vi_prefix_timer: Optional[QTimer] = None
        self._task_hover_edit_enabled: bool = False
        self._task_hover_block_number: Optional[int] = None
        # A short cross-platform paint guard prevents rare Qt paint races
        # immediately after document replacement/reload.
        default_paint_guard_ms = 180 if sys.platform.startswith("win") else 120
        try:
            self._post_load_paint_guard_ms = max(
                0, int(os.getenv("SP_POST_LOAD_PAINT_GUARD_MS", str(default_paint_guard_ms)))
            )
        except Exception:
            self._post_load_paint_guard_ms = default_paint_guard_ms
        self._post_load_paint_guard_until: float = 0.0
        self._post_load_repaint_armed: bool = False
        self._heading_outline: list[dict] = []
        self._dialog_block_input: bool = False
        self._read_only_mode: bool = False
        self._ai_actions_enabled: bool = True
        self._ai_chat_available: bool = False
        self._ai_chat_active: bool = False
        self._page_load_logger: Optional[PageLoadLogger] = None
        self._open_in_window_callback: Optional[Callable[[str], None]] = None
        self._page_navigation_enabled = True
        self._image_enter_activation_enabled = True
        self._filter_nav_callback: Optional[Callable[[str], None]] = None
        self._move_text_callback: Optional[Callable[[str, str], bool]] = None
        self._move_page_callback: Optional[Callable[[], None]] = None
        self._persisted_undo_callback: Optional[Callable[[], bool]] = None
        self._persisted_redo_callback: Optional[Callable[[], bool]] = None
        self._suppress_link_scan: bool = False
        self._suppress_vi_cursor: bool = False
        self._overlay_transition: bool = False  # True while a mode overlay is spinning up/down
        self._overlay_active: bool = False  # True while inside a ModeWindow
        self._cursor_events_blocked: bool = False
        self._hr_block_margin_px: int = 6
        self._enforce_display_guard: bool = False
        self._last_heading_block_num: Optional[int] = None
        self._pending_keystroke_paint: Optional[tuple[float, int, int]] = None
        # CRITICAL STATE: These track headings being edited (sentinel temporarily removed)
        # MUST be cleared on file load, document clear, or any operation that changes document identity
        # If these are not cleared, stray sentinel characters can corrupt the editor display
        self._pending_heading_block_num: Optional[int] = None
        self._pending_heading_level: Optional[int] = None
        self._search_engine = SearchEngine(self)
        self.setPlaceholderText("Pick a page in your vault to view and edit…")
        self.setAcceptRichText(True)
        self.setTabStopDistance(4 * self.fontMetrics().horizontalAdvance(" "))
        self._indent_unit = " " * 4
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.document().setDocumentMargin(
            float(theme_value("ui.editor.document_margin_px", 18))
        )
        self.highlighter = MarkdownHighlighter(self.document())
        self._apply_theme_palette()
        self._hr_line_color = getattr(
            self.highlighter, "_hr_line_color", theme_color("markdown_editor.syntax.hr_line", "#60656f")
        )
        self._hr_block_color = getattr(
            self.highlighter, "_hr_block_color", theme_color("markdown_editor.syntax.hr_block", "#1e2530")
        )
        self.cursorPositionChanged.connect(self._emit_cursor)
        self.cursorPositionChanged.connect(self._maybe_update_vi_cursor)
        self._cursor_signals_connected = True
        self.cursorPositionChanged.connect(self._ensure_cursor_margin)
        self._display_guard = False
        self._hanging_indent_guard = False
        self._last_block_count: int = 0
        self.textChanged.connect(self._enforce_display_symbols)
        self.textChanged.connect(self._check_block_count_change)
        self.viewport().installEventFilter(self)
        self._heading_timer = QTimer(self)
        self._heading_timer.setInterval(250)
        self._heading_timer.setSingleShot(True)
        self._heading_timer.timeout.connect(self._emit_heading_outline)
        self._hr_timer = QTimer(self)
        self._hr_timer.setInterval(120)
        self._hr_timer.setSingleShot(True)
        self._hr_timer.timeout.connect(self._refresh_pending_hr_selections)
        self._document_scan_timer = QTimer(self)
        self._document_scan_timer.setInterval(140)
        self._document_scan_timer.setSingleShot(True)
        self._document_scan_timer.timeout.connect(self._flush_document_change_scans)
        self._pending_edit_heading_refresh = False
        self._hr_retry_timer = QTimer(self)
        self._hr_retry_timer.setInterval(75)
        self._hr_retry_timer.setSingleShot(True)
        self._hr_retry_timer.timeout.connect(self._retry_refresh_hr)
        self._hr_refresh_retry_token: Optional[int] = None
        self._hr_refresh_retry_blocks: Optional[set[int]] = None
        self._pending_hr_block_numbers: set[int] = set()
        self._hr_applying_block_formats = False
        self._hr_resize_timer = QTimer(self)
        self._hr_resize_timer.setInterval(120)
        self._hr_resize_timer.setSingleShot(True)
        self._hr_resize_timer.timeout.connect(self._refresh_hr_selections)
        self._fit_image_timer = QTimer(self)
        self._fit_image_timer.setInterval(80)
        self._fit_image_timer.setSingleShot(True)
        self._fit_image_timer.timeout.connect(self._refresh_fitted_image_resources)
        self._hr_live_refresh_enabled = os.getenv("SP_HR_LIVE_REFRESH", "0") in ("1", "true", "True")
        self._disable_inline_images = os.getenv("SP_DISABLE_INLINE_IMAGES", "0") in ("1", "true", "True")
        # Qt's SVG image plugin can crash in native paint on some Linux setups.
        # Keep raster inline images enabled and allow opting back in for SVG.
        self._enable_inline_svg = os.getenv("SP_ENABLE_INLINE_SVG", "0") in ("1", "true", "True")
        # Track exact changed blocks for outline invalidation and incremental HR
        # decoration. Programmatic page loads are guarded and explicitly issue
        # one full refresh after document population.
        self.document().contentsChange.connect(self._on_document_contents_change)
        # Timer for CamelCase link conversion; explicitly started on key triggers
        self._camel_refresh_timer = QTimer(self)
        self._camel_refresh_timer.setInterval(120)
        self._camel_refresh_timer.setSingleShot(True)
        self._camel_refresh_timer.timeout.connect(self._refresh_camel_links)
        self._last_camel_trigger: Optional[str] = None
        self._last_camel_cursor_pos: Optional[int] = None
        # Guard flag for inline trigger processing
        self._processing_inline_trigger: bool = False
        # Enable mouse tracking for hover cursor changes
        self.viewport().setMouseTracking(True)
        # Parent the button to the scroll area so it can live in the reserved
        # gutter instead of covering (or moving) document text on hover.
        self._task_hover_edit_button = QToolButton(self)
        self._task_hover_edit_button.setObjectName("taskHoverEditButton")
        self._task_hover_edit_button.setText("✎")
        self._task_hover_edit_button.setToolTip("Edit task (E)")
        self._task_hover_edit_button.setAccessibleName("Edit task")
        self._task_hover_edit_button.setCursor(Qt.PointingHandCursor)
        self._task_hover_edit_button.setAutoRaise(True)
        self._task_hover_edit_button.setFixedSize(24, 22)
        self._style_task_hover_edit_button()
        self._task_hover_edit_button.clicked.connect(self._emit_hovered_task_edit)
        self._task_hover_edit_button.hide()
        self.verticalScrollBar().valueChanged.connect(
            lambda *_: self._hide_task_hover_edit_button()
        )
        # Enable drag and drop for file attachments
        self.setAcceptDrops(True)
        # Configure scroll-past-end margin initially
        QTimer.singleShot(0, self._apply_scroll_past_end_margin)
        QTimer.singleShot(0, self._refresh_hr_selections)

        self._ai_focus_shortcut = QShortcut(QKeySequence("Ctrl+Shift+["), self)
        self._ai_focus_shortcut.activated.connect(self._emit_ai_chat_focus)

        self.evaluate_math_action = QAction("Calculate Math", self)
        self.evaluate_math_action.setShortcut(QKeySequence("Ctrl+Shift+E"))
        self.evaluate_math_action.setShortcutContext(Qt.WidgetWithChildrenShortcut)
        self.evaluate_math_action.setStatusTip("Calculate an expression or total selected math lines")
        self.evaluate_math_action.triggered.connect(lambda checked=False: self.evaluate_math_at_cursor())
        self.addAction(self.evaluate_math_action)

        self._ai_action_overlay = None
        self._tag_suggest_overlay = TagSuggestOverlay(self)
        self._tag_suggest_overlay.tagAccepted.connect(self._insert_suggested_tag)
        self._tag_suggest_overlay.closed.connect(self._clear_tag_suggest_state)
        self._tag_suggest_trigger_pos: Optional[int] = None
        self._tag_suggest_end_pos: Optional[int] = None
        self._tag_suggest_active: bool = False
        self._task_tag_suggest_overlay = TagSuggestOverlay(self)
        self._task_tag_suggest_overlay.tagAccepted.connect(self._insert_task_tag)
        self._task_tag_suggest_overlay.closed.connect(self._clear_task_tag_suggest_state)
        self._task_tag_suggest_trigger_pos: Optional[int] = None
        self._task_tag_suggest_end_pos: Optional[int] = None
        self._task_tag_suggest_active: bool = False
        self._overlay_vi_mode_before: Optional[bool] = None
        self._document_alive = True
        self._editor_alive = True
        self._layout_alive = True
        self._viewport_alive = True
        self._suppress_paint = False
        self._suppress_paint_depth = 0
        self._saved_updates_enabled: Optional[bool] = None
        self._load_generation = 0
        self._load_in_flight_token = 0
        self._post_load_repaint_token = 0
        self._last_painted_load_token = 0
        self._post_load_logger_token = 0
        self.textChanged.connect(self._update_tag_suggest)
        self.cursorPositionChanged.connect(self._maybe_close_tag_suggest)
        self.textChanged.connect(self._update_task_tag_suggest)
        self.cursorPositionChanged.connect(self._maybe_close_task_tag_suggest)
        self._scroll_margin_retry_pending = False
        self._render_images_retry_pending = False
        # Inline image hydration is deliberately held until the guarded first
        # text repaint.  The tuple contains only immutable Python data and a
        # generation token; no Qt object crosses an asynchronous boundary.
        self._pending_image_hydration: Optional[tuple[str, float, int]] = None
        self._pressed_image = None
        self._hr_refresh_retry_pending = False
        self.destroyed.connect(self._on_editor_destroyed)
        self._connect_document_signals(self.document())
        viewport = self.viewport()
        if viewport is not None:
            viewport.destroyed.connect(self._on_viewport_destroyed)

    def _teardown_editor(self) -> None:
        if getattr(self, "_teardown_done", False):
            return
        self._teardown_done = True
        self._pending_image_hydration = None
        try:
            viewport = self.viewport()
        except Exception:
            viewport = None
        try:
            if viewport is not None:
                viewport.removeEventFilter(self)
        except Exception:
            pass
        for timer_name in (
            "_heading_timer",
            "_hr_timer",
            "_document_scan_timer",
            "_hr_retry_timer",
            "_hr_resize_timer",
            "_fit_image_timer",
            "_camel_refresh_timer",
            "_vi_activation_timer",
            "_vi_prefix_timer",
        ):
            timer = getattr(self, timer_name, None)
            try:
                if timer is not None:
                    timer.stop()
            except Exception:
                pass
        for overlay_name in ("_tag_suggest_overlay", "_task_tag_suggest_overlay", "_ai_action_overlay"):
            overlay = getattr(self, overlay_name, None)
            try:
                if overlay is not None:
                    overlay.hide()
            except Exception:
                pass
            try:
                if overlay is not None and hasattr(overlay, "deleteLater"):
                    overlay.deleteLater()
            except Exception:
                pass
            setattr(self, overlay_name, None)
        shortcut = getattr(self, "_ai_focus_shortcut", None)
        try:
            if shortcut is not None:
                shortcut.setParent(None)
                shortcut.deleteLater()
        except Exception:
            pass
        self._ai_focus_shortcut = None
        highlighter = getattr(self, "highlighter", None)
        try:
            if highlighter is not None:
                highlighter.setDocument(None)
        except Exception:
            pass

    def prepare_for_shutdown(self) -> None:
        """Stop native painting before the host window begins its close sequence.

        Cocoa can dispatch a final expose/paint while top-level windows are being
        closed for Command-Q.  QTextEdit painting during document/highlighter
        teardown can fault below Python, so make the editor non-paintable before
        the host performs saves, network cleanup, or native window destruction.
        """
        self._suppress_paint = True
        self._editor_alive = False
        self._pending_image_hydration = None
        self._load_generation += 1
        self._load_in_flight_token = 0
        try:
            self.setUpdatesEnabled(False)
        except Exception:
            pass
        try:
            viewport = self.viewport()
            if viewport is not None:
                viewport.setUpdatesEnabled(False)
        except Exception:
            pass
        self._teardown_editor()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        # Mark the editor as no longer alive *before* calling Qt's close/destroy
        # chain.  On Windows, QTextEdit::paintEvent can be dispatched during the
        # close sequence (while the document and viewport are in a partially-freed
        # state), which causes an access violation (fatal crash).  Setting these
        # flags here ensures paintEvent bails out early for the entire close cycle,
        # complementing the _on_editor_destroyed signal handler which fires later.
        self.prepare_for_shutdown()
        super().closeEvent(event)

    def _apply_theme_palette(self) -> None:
        bg = theme_value("markdown_editor.base.bg", None)
        text = theme_value("markdown_editor.base.text", None)
        selection_bg = theme_value("markdown_editor.base.selection_bg", None)
        selection_text = theme_value("markdown_editor.base.selection_text", None)
        if bg is None and text is None and selection_bg is None and selection_text is None:
            return
        pal = self.palette()
        base_color = pal.color(QPalette.Base)
        text_color = pal.color(QPalette.Text)
        if bg is not None:
            base_color = theme_color("markdown_editor.base.bg", bg)
            pal.setColor(QPalette.Window, base_color)
            pal.setColor(QPalette.Base, base_color)
            pal.setColor(QPalette.AlternateBase, base_color.lighter(112) if base_color.lightness() < 128 else base_color.darker(104))
            pal.setColor(QPalette.Button, base_color)
        if text is not None:
            text_color = theme_color("markdown_editor.base.text", text)
            pal.setColor(QPalette.WindowText, text_color)
            pal.setColor(QPalette.Text, text_color)
            pal.setColor(QPalette.ButtonText, text_color)
        if selection_bg is not None:
            pal.setColor(QPalette.Highlight, theme_color("markdown_editor.base.selection_bg", selection_bg))
        if selection_text is not None:
            pal.setColor(QPalette.HighlightedText, theme_color("markdown_editor.base.selection_text", selection_text))
        border_color = QColor(base_color)
        border_color = border_color.lighter(170) if border_color.lightness() < 128 else border_color.darker(135)
        pal.setColor(QPalette.Mid, border_color)
        self.setPalette(pal)
        self._style_task_hover_edit_button()

    def _style_task_hover_edit_button(self) -> None:
        """Keep the pencil legible against both light and dark editor themes."""
        button = getattr(self, "_task_hover_edit_button", None)
        if button is None:
            return
        base_color = self.palette().color(QPalette.Base)
        light_theme = base_color.lightness() >= 128
        ink = QColor("#181818" if light_theme else "#f2f2f2")
        hover_bg = "rgba(0, 0, 0, 28)" if light_theme else "rgba(255, 255, 255, 35)"
        pressed_bg = "rgba(0, 0, 0, 45)" if light_theme else "rgba(255, 255, 255, 55)"
        button_palette = button.palette()
        button_palette.setColor(QPalette.ButtonText, ink)
        button_palette.setColor(QPalette.WindowText, ink)
        button.setPalette(button_palette)
        button.setStyleSheet(
            f"""
            QToolButton#taskHoverEditButton {{
                color: {ink.name()};
                background: transparent;
                border: none;
                border-radius: 4px;
                font-size: 16px;
            }}
            QToolButton#taskHoverEditButton:hover {{
                color: {ink.name()};
                background: {hover_bg};
            }}
            QToolButton#taskHoverEditButton:pressed {{
                color: {ink.name()};
                background: {pressed_bg};
            }}
            """
        )

    def find_replace_bar_palette(self) -> QPalette:
        return QPalette(self.palette())

    def refresh_theme_styling(self) -> None:
        self._apply_theme_palette()
        try:
            current_doc = self.document()
            current_highlighter = getattr(self, "highlighter", None)
            pygments_style = getattr(current_highlighter, "_pygments_style_name", None) or config.load_pygments_style("monokai")
            if current_highlighter is not None:
                try:
                    current_highlighter.setDocument(None)
                except Exception:
                    pass
            MarkdownHighlighter.clear_persistent_cache()
            self.highlighter = MarkdownHighlighter(current_doc)
            try:
                self.highlighter.set_pygments_style(pygments_style)
            except Exception:
                pass
            self._hr_line_color = getattr(
                self.highlighter, "_hr_line_color", theme_color("markdown_editor.syntax.hr_line", "#60656f")
            )
            self._hr_block_color = getattr(
                self.highlighter, "_hr_block_color", theme_color("markdown_editor.syntax.hr_block", "#1e2530")
            )
            self.highlighter.rehighlight()
        except Exception:
            pass

    def _status_message(self, msg: str, duration: int = 2000) -> None:
        # Dialogs and mode overlays can sit between this editor and the window
        # with a status bar. Walk past them instead of silently losing feedback.
        owner = self.parentWidget()
        while owner is not None:
            try:
                if hasattr(owner, "statusBar"):
                    owner.statusBar().showMessage(msg, duration)
                    return
            except Exception:
                pass
            owner = owner.parentWidget()

    def _search_seed_query(self) -> str:
        cursor = self.textCursor()
        if cursor.hasSelection():
            return cursor.selectedText().replace("\u2029", "\n")
        return ""

    def set_read_only_mode(self, read_only: bool) -> None:
        """Enable or disable user edits while keeping navigation intact."""
        self._read_only_mode = bool(read_only)
        self.setReadOnly(self._read_only_mode)
        if self._read_only_mode and self._vi_feature_enabled:
            # Exit insert state so vi navigation keys keep working
            self._vi_insert_mode = False
            try:
                self._enter_vi_navigation_mode()
            except Exception:
                pass

    def search_find_next(self, query: str, *, backwards: bool = False, wrap: bool = True, case_sensitive: bool = False) -> bool:
        found, wrapped = self._search_engine.find_next(
            query,
            backwards=backwards,
            wrap=wrap,
            case_sensitive=case_sensitive,
        )
        if not found:
            self._status_message("No match found.")
            return False
        if wrapped:
            self._status_message(f"Wrapped to {'end' if backwards else 'beginning'} of document.")
        return True

    def search_replace_current(self, replacement: str) -> bool:
        if not self._search_engine.last_query:
            self._status_message("Find text before replacing.")
            return False
        replaced = self._search_engine.replace_current(replacement)
        if not replaced:
            self._status_message("No current match to replace.")
        return replaced

    def search_replace_all(self, query: str, replacement: str, *, case_sensitive: bool = False) -> int:
        count = self._search_engine.replace_all(query, replacement, case_sensitive=case_sensitive)
        if count == 0:
            self._status_message("No matches replaced.")
        else:
            plural = "occurrence" if count == 1 else "occurrences"
            self._status_message(f"Replaced {count} {plural}.", 2500)
        return count

    def search_repeat_last(self, reverse: bool = False) -> bool:
        found, wrapped, backwards = self._search_engine.repeat_last(reverse=reverse)
        if not found:
            self._status_message("No previous search.")
            return False
        if wrapped:
            self._status_message(f"Wrapped to {'end' if backwards else 'beginning'} of document.")
        return True

    def search_word_under_cursor(self, *, backwards: bool = False) -> bool:
        cursor = self.textCursor()
        cursor.select(QTextCursor.WordUnderCursor)
        word = cursor.selectedText().replace("\u2029", "\n").strip()
        if not word:
            self._status_message("No word under cursor.")
            return False
        return self.search_find_next(word, backwards=backwards, wrap=True, case_sensitive=False)

    def last_search_query(self) -> str:
        return self._search_engine.last_query

    def request_find_bar(self, *, replace: bool, backwards: bool = False, seed: Optional[str] = None) -> None:
        query = seed if seed is not None else self._search_seed_query()
        self.findBarRequested.emit(replace, backwards, query)

    def set_pygments_style(self, style: str) -> None:
        """Update the code-fence highlighting style."""
        try:
            self.highlighter.set_pygments_style(style)
        except Exception:
            pass

    def is_ai_overlay_visible(self) -> bool:
        return False

    def _connect_document_signals(self, document: Optional[QTextDocument]) -> None:
        if document is None:
            self._document_alive = False
            return
        if not self._is_alive(document):
            self._document_alive = False
            return
        document.destroyed.connect(self._on_document_destroyed)
        self._document_alive = True
        layout = document.documentLayout()
        if layout is not None:
            try:
                layout.destroyed.connect(self._on_layout_destroyed)
                self._layout_alive = True
            except Exception:
                pass

    def _on_layout_destroyed(self) -> None:
        self._layout_alive = False

    def _on_document_destroyed(self) -> None:
        self._document_alive = False
        self._push_paint_block()

    def _on_editor_destroyed(self) -> None:
        self._teardown_editor()
        self._editor_alive = False
        self._push_paint_block()

    def _on_viewport_destroyed(self) -> None:
        self._viewport_alive = False
        self._push_paint_block()

    def _is_alive(self, obj) -> bool:
        return bool(obj) and Shiboken.isValid(obj)

    def _mutations_blocked(self, *, ignore_hidden_paint: bool = False) -> bool:
        return (
            self._display_guard
            or self._cursor_events_blocked
            or self._vi_paint_in_progress
            or (self._suppress_paint and (not ignore_hidden_paint or self.isVisible()))
            or self._suppress_paint_depth > 0
            or type(self)._LOAD_GUARD_DEPTH > 0
            or self._in_mode_window_transition()
        )

    def is_ready_for_page_switch(self) -> bool:
        if not self._editor_alive or not self._document_alive or not self._viewport_alive:
            return False
        if self._load_in_flight_token != 0:
            return False
        # Reading View hides this editor, which suppresses painting but must
        # not prevent loading the next page into its backing document.
        if self._mutations_blocked(ignore_hidden_paint=True):
            return False
        until = self._post_load_paint_guard_until
        if until > 0.0 and time.perf_counter() < until:
            return False
        return True

    def current_load_token(self) -> int:
        return int(self._load_generation)

    def _is_current_load_token(self, load_token: Optional[int]) -> bool:
        if load_token is None:
            return True
        return int(load_token) == int(self._load_generation)

    def _begin_page_load(self) -> int:
        self._load_generation += 1
        load_token = int(self._load_generation)
        self._load_in_flight_token = load_token
        self._post_load_repaint_token = 0
        if self._page_load_logger:
            self._post_load_logger_token = load_token
        else:
            self._post_load_logger_token = 0
        self._post_load_paint_guard_until = 0.0
        self._post_load_repaint_armed = False
        return load_token

    def _finish_page_load(self, load_token: int, *, fast_initial_load: bool = False) -> None:
        if not self._is_current_load_token(load_token):
            return
        self._load_in_flight_token = 0
        if fast_initial_load:
            # A new, hidden editor has no previously painted document to race
            # with. Still wait for the deferred repaint token before painting.
            self._queue_post_load_repaint(load_token)
        else:
            self._arm_post_load_paint_guard(load_token)

    def _queue_post_load_repaint(self, load_token: Optional[int]) -> None:
        if not self._is_current_load_token(load_token):
            return
        if self._post_load_repaint_armed:
            return
        remaining_ms = 16
        until = self._post_load_paint_guard_until
        if until > 0.0:
            remaining_ms = max(16, int((until - time.perf_counter()) * 1000.0))
        self._post_load_repaint_armed = True
        QTimer.singleShot(
            remaining_ms,
            lambda tok=load_token: self._deferred_post_load_repaint(tok),
        )

    def _arm_post_load_paint_guard(self, load_token: Optional[int] = None) -> None:
        if not self._is_current_load_token(load_token):
            return
        if self._post_load_paint_guard_ms <= 0:
            # Even when the time-based guard is disabled, schedule an explicit
            # deferred repaint so that _post_load_repaint_token is set before
            # the first paint is allowed.  This mirrors the Linux behaviour and
            # prevents spurious OS-level paint events (e.g. from a DPI change or
            # window-expose on Windows) from calling super().paintEvent() before
            # the document layout has fully settled after a load.
            self._queue_post_load_repaint(load_token)
            return
        self._post_load_paint_guard_until = time.perf_counter() + (self._post_load_paint_guard_ms / 1000.0)
        self._post_load_repaint_armed = False

    def _post_load_paint_guard_active(self) -> bool:
        load_token = self.current_load_token()
        # Block painting on all platforms while a document load is in flight.
        # The document is in an inconsistent (partially cleared/repopulated) state
        # between _begin_page_load() and _finish_page_load(), and calling
        # super().paintEvent() against that state can cause an access violation on
        # Windows (and similar instability on other platforms).
        if self._load_in_flight_token != 0 and self._load_in_flight_token == load_token:
            self._queue_post_load_repaint(load_token)
            return True
        until = self._post_load_paint_guard_until
        if until <= 0.0:
            # Block painting on all platforms until _deferred_post_load_repaint
            # has fired and set _post_load_repaint_token.  This ensures that the
            # first post-load paint is always triggered by an explicitly-scheduled
            # viewport.update(), not by a spurious OS or Qt paint event that can
            # arrive (on Windows especially) right as the time guard expires and
            # before the document layout has fully settled.
            if self._post_load_repaint_token != load_token:
                self._queue_post_load_repaint(load_token)
                return True
            return False
        now = time.perf_counter()
        if now >= until:
            self._post_load_paint_guard_until = 0.0
            if self._post_load_repaint_token != load_token:
                self._queue_post_load_repaint(load_token)
                return True
            self._post_load_repaint_armed = False
            return False
        self._queue_post_load_repaint(load_token)
        return True

    def _deferred_post_load_repaint(self, load_token: Optional[int] = None) -> None:
        self._post_load_repaint_armed = False
        if not self._is_current_load_token(load_token):
            return
        # If a new load has started before this deferred repaint fires, re-queue
        # so the repaint happens after the current load completes.  Apply this
        # guard on all platforms (the previous Linux-only restriction left Windows
        # exposed to painting against a partially-loaded document).
        if self._load_in_flight_token != 0 and self._load_in_flight_token == self.current_load_token():
            self._post_load_repaint_armed = True
            QTimer.singleShot(
                50,
                lambda tok=load_token: self._deferred_post_load_repaint(tok),
            )
            return
        if not self._is_alive(self) or not self._editor_alive:
            return
        try:
            viewport = self.viewport()
        except Exception:
            return
        if not self._is_alive(viewport):
            return
        self._post_load_repaint_token = self.current_load_token()
        if not self._vi_has_painted:
            self._vi_has_painted = True
        try:
            viewport.update()
        except Exception:
            pass
        pending_images = self._pending_image_hydration
        if pending_images is not None:
            display_text, scheduled_at, image_token = pending_images
            self._pending_image_hydration = None
            if self._is_current_load_token(image_token):
                # A second event-loop turn lets the text update requested above
                # reach the window system before document image mutations begin.
                QTimer.singleShot(
                    0,
                    lambda text=display_text, at=scheduled_at, tok=image_token: self._retry_render_images(
                        text, at, tok
                    ),
                )
        if self._vi_pending_activation:
            self._schedule_vi_activation()

    def _block_has_hr_object(self, block) -> bool:
        if not block or not block.isValid():
            return False
        it = block.begin()
        while not it.atEnd():
            fragment = it.fragment()
            if fragment.isValid():
                fmt = fragment.charFormat()
                try:
                    if fmt.objectType() == HR_OBJECT_TYPE:
                        return True
                except Exception:
                    pass
            it += 1
        return False

    def _push_paint_block(self) -> None:
        """Disable painting (and updates) with nesting support."""
        self._suppress_paint_depth += 1
        if self._suppress_paint_depth == 1:
            self._saved_updates_enabled = self.updatesEnabled()
            try:
                self.setUpdatesEnabled(False)
            except Exception:
                pass
        self._suppress_paint = True

    def _pop_paint_block(self) -> None:
        if self._suppress_paint_depth == 0:
            self._suppress_paint = False
            return
        self._suppress_paint_depth -= 1
        if self._suppress_paint_depth == 0:
            self._suppress_paint = False
            if self._saved_updates_enabled is not None:
                try:
                    self.setUpdatesEnabled(self._saved_updates_enabled)
                except Exception:
                    pass
                self._saved_updates_enabled = None

    def paintEvent(self, event):  # type: ignore[override]
        """Custom paint with safety guards for cross-platform stability.

        Horizontal rules are rendered via QTextBlockFormat (FixedHeight line
        height + FullWidthSelection background) set in _refresh_hr_selections(),
        so no secondary QPainter overlay is needed here.
        """
        if self._vi_paint_in_progress:
            return
        if self._post_load_paint_guard_active():
            return
        if self._suppress_paint or self._suppress_paint_depth:
            return
        if self._mutations_blocked():
            return
        # Avoid painting during parent-window shutdown/focus handoff.
        # On Windows, Qt can dispatch a late paint while the window is closing
        # and child text/layout objects are mid-teardown.
        try:
            host_window = self.window()
            if host_window is not None:
                if bool(host_window.property("_sp_closing")):
                    return
                if not host_window.isVisible():
                    return
            if not self.isVisible():
                return
        except Exception:
            return
        # Guard against paint events firing while underlying Qt objects are
        # being replaced/torn down. Calling into QTextEdit paint in this state
        # can segfault on some platforms.
        if (
            not self._editor_alive
            or not self._document_alive
            or not self._layout_alive
            or not self._viewport_alive
            or not self._is_alive(self)
        ):
            return
        try:
            document = self.document()
            if not self._is_alive(document):
                return
            layout = document.documentLayout()
            if not self._layout_alive or not self._is_alive(layout):
                return
            viewport = self.viewport()
            if not self._is_alive(viewport):
                return
            # Extra check: verify that the document layout is in a paintable
            # state by probing document size.  A corrupted or partially-torn-down
            # layout can raise RuntimeError here, which we treat as a signal to
            # skip the paint rather than crash.
            _ = layout.documentSize()
        except Exception:
            return

        self._vi_paint_in_progress = True
        load_token = self.current_load_token()
        try:
            super().paintEvent(event)
            outline = self._vi_line_outline_rect()
            if not outline.isEmpty():
                painter = QPainter(viewport)
                painter.setPen(QPen(self._vi_cursor_colors()[0], 1.0))
                painter.setBrush(Qt.NoBrush)
                painter.drawRect(QRectF(outline).adjusted(0.5, 0.5, -0.5, -0.5))
                painter.end()
            if not self._vi_has_painted:
                self._vi_has_painted = True
            if self._last_painted_load_token != load_token:
                self._last_painted_load_token = load_token
                self._mark_page_load("first document paint", load_token)
        finally:
            self._vi_paint_in_progress = False

    def showEvent(self, event):  # type: ignore[override]
        self._suppress_paint = False
        super().showEvent(event)
        if not self._is_alive(self) or not self._editor_alive:
            return
        try:
            viewport = self.viewport()
        except Exception:
            viewport = None
        if self._is_alive(viewport):
            try:
                viewport.update()
            except Exception:
                pass
        if self._vi_pending_activation and not self._vi_has_painted:
            # Offscreen/backends under test do not always deliver a real paint event
            # after show(), but vi activation still needs a visible, settled widget.
            self._vi_has_painted = True
            self._schedule_vi_activation()
        # Hidden editors leave visibility-dependent layout work dormant. Run
        # it once when Edit View is actually exposed, rather than polling it.
        QTimer.singleShot(0, self, self._apply_scroll_past_end_margin)
        QTimer.singleShot(0, self, self._refresh_hr_selections)

    def hideEvent(self, event):  # type: ignore[override]
        self._suppress_paint = True
        super().hideEvent(event)

    def set_context(self, vault_root: Optional[str], relative_path: Optional[str]) -> None:
        self._vault_root = Path(vault_root) if vault_root else None
        self._current_path = relative_path

    def set_remote_context(
        self,
        remote_mode: bool,
        api_base: Optional[str],
        cache_root: Optional[Path],
        http_client: Optional[httpx.Client],
        auth_prompt: Optional[Callable[[], bool]],
    ) -> None:
        self._remote_mode = bool(remote_mode)
        self._api_base = api_base.rstrip("/") if api_base else None
        self._remote_cache_root = cache_root
        self._http_client = http_client
        self._auth_prompt = auth_prompt

    def setDocument(self, document: QTextDocument) -> None:  # type: ignore[override]
        self._push_paint_block()
        old_document = self.document()
        if old_document is not None:
            try:
                old_document.destroyed.disconnect(self._on_document_destroyed)
            except (TypeError, RuntimeError):
                pass
            old_layout = old_document.documentLayout()
            if old_layout is not None:
                try:
                    old_layout.destroyed.disconnect(self._on_layout_destroyed)
                except (TypeError, RuntimeError):
                    pass
        try:
            super().setDocument(document)
            self._connect_document_signals(document)
        finally:
            self._pop_paint_block()

    def current_relative_path(self) -> Optional[str]:
        return self._current_path

    def set_page_load_logger(self, logger: Optional[PageLoadLogger]) -> None:
        """Attach a page load logger for the next render cycle."""
        # The logger itself knows whether logging is enabled.
        self._page_load_logger = logger

    def set_open_in_window_callback(self, callback: Optional[Callable[[str], None]]) -> None:
        """Provide a handler to open the current page in a separate window (main editor only)."""
        self._open_in_window_callback = callback

    def set_filter_nav_callback(self, callback: Optional[Callable[[str], None]]) -> None:
        """Provide a handler to filter the navigation tree by the current page's subtree."""
        self._filter_nav_callback = callback

    def set_move_text_callback(self, callback: Optional[Callable[[str, str], bool]]) -> None:
        """Provide a handler that appends markdown text to a target page path."""
        self._move_text_callback = callback

    def set_move_page_callback(self, callback: Optional[Callable[[], None]]) -> None:
        """Provide a handler that moves the current page."""
        self._move_page_callback = callback

    def set_persisted_undo_callback(self, callback: Optional[Callable[[], bool]]) -> None:
        """Provide a fallback undo handler when the in-memory Qt undo stack is empty."""
        self._persisted_undo_callback = callback

    def set_persisted_redo_callback(self, callback: Optional[Callable[[], bool]]) -> None:
        """Provide a fallback redo handler when the in-memory Qt redo stack is empty."""
        self._persisted_redo_callback = callback

    @classmethod
    def clear_display_cache(cls, path: Optional[str] = None) -> None:
        """Clear page display cache - either specific path or entire cache.
        
        Call this when:
        - A file is modified externally (invalidate that specific path)
        - Vault settings change that affect rendering (clear all)
        - Memory pressure (clear all)
        """
        if path:
            # Remove all entries for this path (any content hash)
            keys_to_remove = [key for key in cls._display_cache_order if key[0] == path]
            for key in keys_to_remove:
                cls._display_cache.pop(key, None)
                cls._display_cache_order.remove(key)
        else:
            # Clear entire cache
            cls._display_cache.clear()
            cls._display_cache_order.clear()

    def _selected_display_text(self) -> str:
        cursor = self.textCursor()
        if not cursor.hasSelection():
            return ""
        text = self._vi_selection_as_markdown(cursor)
        if text is None:
            text = cursor.selectedText()
        return (text or "").replace("\u2029", "\n")

    def _move_selected_text_to_page(self, dest_page_path: str, *, insert_link: bool = True) -> bool:
        """Append selection to dest page (via callback) and replace selection with a link."""
        if not dest_page_path:
            return False
        if self._current_path and dest_page_path == self._current_path:
            return False
        if not self._move_text_callback:
            return False
        display_text = self._selected_display_text()
        if not display_text.strip():
            return False
        markdown_text = self._from_display(display_text)
        try:
            ok = bool(self._move_text_callback(dest_page_path, markdown_text))
        except Exception:
            ok = False
        if not ok:
            return False
        if insert_link:
            colon = path_to_colon(dest_page_path) or ""
            if not colon:
                return False
            self.insert_link(colon)
            self._strip_heading_on_current_block()
        else:
            cursor = self.textCursor()
            if cursor.hasSelection():
                cursor.beginEditBlock()
                cursor.removeSelectedText()
                cursor.endEditBlock()
        return True

    def _strip_heading_on_current_block(self) -> None:
        """If current line is a heading, remove the heading marker."""
        cursor = self.textCursor()
        block = cursor.block()
        if not block.isValid():
            return
        text = block.text()
        indent, content = self._strip_heading(text)
        new_line = indent + content
        if new_line == text:
            return
        rel_pos = cursor.position() - block.position()
        line_cursor = QTextCursor(block)
        line_cursor.select(QTextCursor.LineUnderCursor)
        line_cursor.insertText(new_line)
        new_pos = block.position() + min(rel_pos, len(new_line))
        cursor.setPosition(new_pos)
        self.setTextCursor(cursor)
        self._pending_heading_block_num = None
        self._pending_heading_level = None
        self._schedule_heading_outline()

    def _open_terminal_here(self) -> None:
        """Open OS-specific terminal at the directory of the current page."""
        import subprocess
        import platform
        
        if not self._vault_root or not self._current_path:
            return
        
        try:
            # Get the directory of the current page
            page_file_path = self._vault_root / self._current_path.lstrip("/")
            if page_file_path.is_file():
                terminal_dir = page_file_path.parent
            else:
                terminal_dir = page_file_path
            
            # Make sure the directory exists
            if not terminal_dir.exists():
                terminal_dir = self._vault_root
            
            system = platform.system()
            launch_env = external_process_environment()
            
            if system == "Windows":
                # Open Windows Terminal or cmd.exe
                subprocess.Popen(["cmd.exe", "/K", "cd", "/D", str(terminal_dir)], 
                               creationflags=subprocess.CREATE_NEW_CONSOLE, env=launch_env)
            elif system == "Darwin":  # macOS
                # Use AppleScript to open Terminal.app
                script = f'tell application "Terminal" to do script "cd {shlex.quote(str(terminal_dir))}"'
                subprocess.Popen(["osascript", "-e", script], env=launch_env)
            else:  # Linux and others
                # Try common Linux terminals in order of preference
                terminals = [
                    ["gnome-terminal", "--working-directory", str(terminal_dir)],
                    ["konsole", "--workdir", str(terminal_dir)],
                    ["xfce4-terminal", "--working-directory", str(terminal_dir)],
                    ["xterm", "-e", f"cd {shlex.quote(str(terminal_dir))} && $SHELL"],
                ]
                
                for term_cmd in terminals:
                    try:
                        subprocess.Popen(term_cmd, env=launch_env)
                        break
                    except FileNotFoundError:
                        continue
        except Exception as e:
            logger.warning(f"Failed to open terminal: {e}")

    def _move_text_via_jump_dialog(self) -> None:
        cursor = self.textCursor()
        if not cursor.hasSelection():
            return
        anchor = self._last_context_menu_global_pos
        
        # Get filter state from parent (main_window) to honor filtered navigation
        filter_prefix = None
        filter_label = None
        clear_filter_cb = None
        try:
            parent_window = self.window()
            if hasattr(parent_window, '_nav_filter_path'):
                filter_prefix = parent_window._nav_filter_path
                if filter_prefix and filter_prefix != "/":
                    from .path_utils import path_to_colon
                    filter_label = path_to_colon(filter_prefix) or filter_prefix
                    if hasattr(parent_window, '_clear_nav_filter'):
                        clear_filter_cb = parent_window._clear_nav_filter
        except Exception:
            pass
        
        dialog = JumpToPageDialog(
            self,
            filter_prefix=filter_prefix,
            filter_label=filter_label,
            clear_filter_cb=clear_filter_cb,
            compact=True,
            geometry_key=None,
            anchor_global_pos=anchor,
            launch_mode="move_text",
            current_page_path=self._current_path,
        )
        # Opening a modal dialog steals focus from the editor; suppress focusLost so
        # upstream autosave handlers don't write just for showing the dialog.
        self._suppress_focus_lost_once = True
        try:
            result = dialog.exec()
        finally:
            self._suppress_focus_lost_once = False
        if result != QDialog.Accepted:
            return
        dest = dialog.selected_path()
        if not dest:
            return
        insert_link = True
        try:
            insert_link = dialog.should_insert_link()
        except Exception:
            insert_link = True
        self._move_selected_text_to_page(dest, insert_link=insert_link)

    def _mark_page_load(self, label: str, load_token: Optional[int] = None) -> None:
        if self._page_load_logger and (load_token is None or load_token == self._post_load_logger_token):
            self._page_load_logger.mark(label)

    def _complete_page_load_logging(self, label: str, load_token: Optional[int] = None) -> None:
        if self._page_load_logger and (load_token is None or load_token == self._post_load_logger_token):
            self._page_load_logger.complete_phase("images", label)
            self._page_load_logger = None
            self._post_load_logger_token = 0

    def set_markdown(self, content: str, *, fast_initial_load: bool = False) -> None:
        # This shorter handoff is only safe for a pristine, hidden editor.
        # Reloads and visible document replacements retain the normal delay.
        fast_initial_load = (fast_initial_load and self.current_load_token() == 0
                             and self.document().isEmpty() and not self.isVisible())
        self._push_paint_block()
        # Show busy cursor during page load/rendering
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            load_token = self._begin_page_load()
            # CRITICAL: Clear any pending heading state from previous file/edits
            # This prevents sentinel characters from the previous file from corrupting this load
            self._pending_heading_block_num = None
            self._pending_heading_level = None
            
            import time
            from os import getenv
            t0 = time.perf_counter()
            self._mark_page_load("render start", load_token)
            if content.endswith('\\n'):
                stripped = content.rstrip('\\n')
                trailing_count = len(content) - len(stripped)
                if trailing_count > 10:
                    content = stripped + '\\n' * 10
            # Strip any stray sentinel characters that may have been saved to disk
            content = self._sanitize_input_markdown(content)
            normalized = self._normalize_markdown_images(content)
            t1 = time.perf_counter()
            self._mark_page_load("normalize images", load_token)
            
            # Check page cache for converted display text (speeds up back/forth navigation)
            cache_key = None
            cache_hit = False
            if self._current_path:
                # Hash content for cache key (fast, invalidates on any edit)
                content_hash = hashlib.md5(normalized.encode('utf-8')).hexdigest()[:16]
                cache_key = (self._current_path, content_hash)
                if cache_key in type(self)._display_cache:
                    display = type(self)._display_cache[cache_key]
                    # Update LRU order
                    type(self)._display_cache_order.remove(cache_key)
                    type(self)._display_cache_order.append(cache_key)
                    cache_hit = True
                    if log_enabled("editor_render"):
                        print(f"[MD_CACHE] HIT: {self._current_path} (cached display text)")
            
            if not cache_hit:
                display = self._to_display(normalized)
                if not display:
                    display = "\n"
                elif not display.endswith("\n"):
                    display += "\n"
                
                # Store in cache for fast re-loading
                if cache_key:
                    type(self)._display_cache[cache_key] = display
                    type(self)._display_cache_order.append(cache_key)
                    # Evict oldest if cache is full
                    if len(type(self)._display_cache_order) > type(self)._display_cache_max_size:
                        oldest = type(self)._display_cache_order.pop(0)
                        type(self)._display_cache.pop(oldest, None)
                    if log_enabled("editor_render"):
                        print(
                            f"[MD_CACHE] MISS: {self._current_path} (converted and cached, cache size: {len(type(self)._display_cache)})"
                        )
            t2 = time.perf_counter()
            self._mark_page_load("convert to display text", load_token)
            self.highlighter.enable_timing(True)
            self.highlighter.reset_timing()
            type(self)._LOAD_GUARD_DEPTH += 1
            self._display_guard = True
            self.setUpdatesEnabled(False)
            self._suppress_vi_cursor = True
            self._suppress_link_scan = True
            self._cursor_events_blocked = True
            cursor_signals_were_connected = getattr(self, "_cursor_signals_connected", False)
            if cursor_signals_were_connected:
                try:
                    self.cursorPositionChanged.disconnect(self._emit_cursor)
                    self.cursorPositionChanged.disconnect(self._maybe_update_vi_cursor)
                    self._cursor_signals_connected = False
                except Exception:
                    pass
            # Remember cursor position so we can restore it after repopulating
            cur = self.textCursor()
            orig_block_num = cur.blockNumber()
            orig_col = cur.position() - cur.block().position()
            def restore_cursor_after_load(display_len: int) -> None:
                try:
                    block_count = self.document().blockCount()
                    if block_count <= 0:
                        return
                    restore_block_num = min(orig_block_num, max(0, block_count - 1))
                    restored_block = self.document().findBlockByNumber(restore_block_num)
                    if not restored_block.isValid():
                        restored_block = self.document().lastBlock()
                    target_pos = restored_block.position() + min(orig_col, max(0, restored_block.length() - 1))
                    new_cursor = self.textCursor()
                    new_cursor.setPosition(min(max(0, target_pos), max(0, display_len)))
                    self.setTextCursor(new_cursor)
                except Exception:
                    pass
            blocker = QSignalBlocker(self)
            try:
                self.document().clear()
                self.textChanged.disconnect(self._enforce_display_symbols)
                # Always defer highlighting during load for better performance
                highlighter_disabled = True
                self.highlighter.setDocument(None)
                incremental = False
                batch_ms_total = 0.0
                batches = 0
                if getenv("SP_INCREMENTAL_LOAD") == "1":
                    incremental = True
                    lines = display.splitlines(keepends=True)
                    batch_size = 50
                    buf = []
                    import time as _time
                    for i, line in enumerate(lines):
                        buf.append(line)
                        if len(buf) >= batch_size or i == len(lines) - 1:
                            b0 = _time.perf_counter()
                            self.insertPlainText("".join(buf))
                            b1 = _time.perf_counter()
                            batch_ms_total += (b1 - b0) * 1000.0
                            batches += 1
                            buf = []
                    t3 = time.perf_counter()
                    # Restore cursor after incremental insertion
                    restore_cursor_after_load(len(display))
                else:
                    self.setPlainText(display)
                    t3 = time.perf_counter()
                    # Restore cursor after full setPlainText
                    restore_cursor_after_load(len(display))
                self._mark_page_load("document populated", load_token)
                self.textChanged.connect(self._enforce_display_symbols)
                if highlighter_disabled:
                    self.highlighter.setDocument(self.document())
                    # Attaching schedules Qt's normal rehighlight pass.  Do not
                    # force a second synchronous full-document pass here: on
                    # heading-heavy pages that kept first paint on the hot path.
                    # The highlighter is detached before every subsequent load,
                    # so Qt cannot retain a callback against an old document.
                    self._mark_page_load("syntax highlighting queued", load_token)
                self.setUpdatesEnabled(True)
                # Do not decode or insert images on the text-to-editable path.
                # _deferred_post_load_repaint hydrates them only after the first
                # guarded repaint and drops this work if another page wins.
                self._pending_image_hydration = (display, time.perf_counter(), load_token)
                t4 = time.perf_counter()
                self._mark_page_load("image hydration queued", load_token)
                self._display_guard = False
                self._schedule_heading_outline()
                self._refresh_hr_selections(load_token=load_token)
                self._apply_scroll_past_end_margin(load_token=load_token)
            finally:
                del blocker
                self._suppress_vi_cursor = False
                self._suppress_link_scan = False
                QTimer.singleShot(0, lambda: setattr(self, "_cursor_events_blocked", False))
                type(self)._LOAD_GUARD_DEPTH = max(0, type(self)._LOAD_GUARD_DEPTH - 1)
                if cursor_signals_were_connected and not getattr(self, "_cursor_signals_connected", False):
                    try:
                        self.cursorPositionChanged.connect(self._emit_cursor)
                        self.cursorPositionChanged.connect(self._maybe_update_vi_cursor)
                        self._cursor_signals_connected = True
                    except Exception:
                        pass
                self._finish_page_load(load_token, fast_initial_load=fast_initial_load)
                self._pop_paint_block()
            t5 = time.perf_counter()
            self._mark_page_load("outline + margin scheduled", load_token)
            if _DETAILED_LOGGING:
                print(f"[MD_TIMING] set_markdown breakdown:")
                print(f"  normalize_images: {(t1-t0)*1000:.1f}ms")
                if cache_hit:
                    print(f"  to_display: CACHE HIT (saved ~{(t2-t1)*1000:.1f}ms)")
                else:
                    print(f"  to_display: {(t2-t1)*1000:.1f}ms")
                print(f"  setPlainText: {(t3-t2)*1000:.1f}ms")
                print(f"  render_images: {(t4-t3)*1000:.1f}ms (lazy - deferred)")
                print(f"  schedule_outline+margin: {(t5-t4)*1000:.1f}ms")
                print(f"  TOTAL: {(t5-t0)*1000:.1f}ms")
                setPlainText_time_ms = (t3-t2)*1000
                if setPlainText_time_ms > 1000:
                    print(f"[MD_PERF_WARNING] setPlainText took {setPlainText_time_ms:.1f}ms - unusually slow!")
                    print(f"[MD_PERF_WARNING] This may indicate signal cascade issues (highlighter is deferred by default).")
                if incremental:
                    print(
                        f"[MD_TIMING] Incremental batches={batches} cumulative_insert={batch_ms_total:.1f}ms "
                        f"avg_batch={(batch_ms_total/max(batches,1)):.1f}ms"
                    )
                # Always print syntax cache stats (even without timing) for diagnostics
                total_cache_ops = type(self.highlighter)._cache_hits + type(self.highlighter)._cache_misses
                print(f"[MD_DEBUG] Highlighter check: timing_blocks={self.highlighter._timing_blocks} cache_ops={total_cache_ops}")
                if total_cache_ops > 0:
                    hit_rate = (type(self.highlighter)._cache_hits / total_cache_ops) * 100
                    print(f"[MD_CACHE] Syntax cache: hits={type(self.highlighter)._cache_hits} misses={type(self.highlighter)._cache_misses} hit_rate={hit_rate:.1f}% size={len(type(self.highlighter)._persistent_block_cache)}")
                else:
                    print(f"[MD_DEBUG] No highlighting occurred - highlighter may not have run")
                if self.highlighter._timing_blocks:
                    avg = (self.highlighter._timing_total / self.highlighter._timing_blocks) * 1000.0
                    total = self.highlighter._timing_total * 1000.0
                    print(f"[MD_TIMING] Highlighter: blocks={self.highlighter._timing_blocks} total={total:.1f}ms avg={avg:.2f}ms")
            self.highlighter.enable_timing(False)
            # Loading content must not decide which pane owns keyboard focus.
            # Navigation callers already apply their Enter/Shift+Enter focus
            # policy explicitly, and an editor that already owns focus keeps it.
            self._mark_page_load("editor render complete", load_token)
        finally:
            # Restore normal cursor after page load
            QGuiApplication.restoreOverrideCursor()
            if self._suppress_paint_depth:
                self._pop_paint_block()

    def replace_markdown_in_place(self, content: str) -> None:
        """Replace the full document from markdown without clearing undo history."""
        # CRITICAL: Clear any pending heading state - document is being replaced
        self._pending_heading_block_num = None
        self._pending_heading_level = None
        
        # Show busy cursor during document replacement
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        
        # Don't clear syntax cache - it persists across documents for speedup
        if content.endswith("\n"):
            stripped = content.rstrip("\n")
            trailing_count = len(content) - len(stripped)
            if trailing_count > 10:
                content = stripped + "\n" * 10
        # Strip any stray sentinel characters from input
        content = self._sanitize_input_markdown(content)
        normalized = self._normalize_markdown_images(content)
        display = self._to_display(normalized)
        if display and not display.endswith("\n"):
            display += "\n"
        cur = self.textCursor()
        orig_block_num = cur.blockNumber()
        orig_col = cur.position() - cur.block().position()
        self._display_guard = True
        try:
            doc = self.document()
            replace_cursor = QTextCursor(doc)
            replace_cursor.beginEditBlock()
            replace_cursor.select(QTextCursor.Document)
            replace_cursor.insertText(display)
            replace_cursor.endEditBlock()
            try:
                restored_block = self.document().findBlockByNumber(
                    min(orig_block_num, max(0, self.document().blockCount() - 1))
                )
                if restored_block.isValid():
                    target_pos = restored_block.position() + min(
                        orig_col, max(0, restored_block.length() - 1)
                    )
                    new_cursor = self.textCursor()
                    new_cursor.setPosition(min(max(0, target_pos), max(0, len(display))))
                    self.setTextCursor(new_cursor)
            except Exception:
                pass
            self._render_images(display)
        finally:
            self._display_guard = False
            # Restore normal cursor after replacement
            QGuiApplication.restoreOverrideCursor()
        self._schedule_heading_outline()
        self._refresh_hr_selections()
        self._apply_scroll_past_end_margin()

    def apply_title_heading(self, heading_text: str) -> None:
        """Insert or replace the first heading line using display formatting."""
        if not heading_text:
            return
        display_heading = self._to_display(f"# {heading_text}").rstrip("\n")
        doc = self.document()
        block = doc.firstBlock()
        while block.isValid() and not block.text().strip():
            block = block.next()
        self._display_guard = True
        try:
            cursor = QTextCursor(doc)
            cursor.beginEditBlock()
            if not block.isValid():
                cursor.setPosition(0)
                cursor.insertText(f"{display_heading}\n")
            else:
                stripped = block.text().lstrip()
                if stripped and heading_level_from_char(stripped[0]):
                    start = block.position()
                    end = start + max(0, block.length() - 1)
                    cursor.setPosition(start)
                    cursor.setPosition(end, QTextCursor.KeepAnchor)
                    cursor.insertText(display_heading)
                else:
                    cursor.setPosition(block.position())
                    cursor.insertText(f"{display_heading}\n")
            cursor.endEditBlock()
        finally:
            self._display_guard = False
        self._schedule_heading_outline()

    def unload_for_delete(self) -> None:
        """Clear the document safely when the current page is being deleted."""
        blocker = QSignalBlocker(self)
        doc_blocker = QSignalBlocker(self.document())
        try:
            self.setUpdatesEnabled(False)
            try:
                self.textChanged.disconnect(self._enforce_display_symbols)
            except Exception:
                pass
            self.document().clear()
            self.clear()
        finally:
            self.setUpdatesEnabled(True)
            try:
                self.textChanged.connect(self._enforce_display_symbols)
            except Exception:
                pass
            del doc_blocker
            del blocker

    def to_markdown(self) -> str:
        markdown = self._doc_to_markdown()
        markdown = self._normalize_markdown_images(markdown)
        # Convert +CamelCase links to colon-style links before saving
        markdown = self._convert_camelcase_links(markdown)
        result = self._from_display(markdown)
        # Guard against QTextDocument fragment drift: if the doc-derived markdown
        # doesn't match the display-derived markdown, prefer the display path,
        # but never drop image markdown that only exists in the document.
        baseline = self._from_display(self.toPlainText())
        if result != baseline:
            result_images = len(IMAGE_PATTERN.findall(result))
            baseline_images = len(IMAGE_PATTERN.findall(baseline))
            if result_images < baseline_images:
                result = baseline
            elif result_images == baseline_images and len(result) < len(baseline):
                result = baseline
        if sys.platform == "win32" and log_enabled("editor_render"):
            display_text = self.toPlainText()
            def _tail(text: str) -> str:
                tail = text.replace("\u2029", "\n")
                return tail[-200:] if len(tail) > 200 else tail
            mismatch = None
            for idx, (a, b) in enumerate(zip(baseline, result)):
                if a != b:
                    mismatch = idx
                    break
            if mismatch is None and len(baseline) != len(result):
                mismatch = min(len(baseline), len(result))
            print(
                "[StillPoint][WIN_TRUNC_DEBUG] "
                f"display_len={len(display_text)} baseline_len={len(baseline)} result_len={len(result)} "
                f"mismatch_at={mismatch}"
            )
            print(f"[StillPoint][WIN_TRUNC_DEBUG] baseline_tail={_tail(baseline)!r}")
            print(f"[StillPoint][WIN_TRUNC_DEBUG] result_tail={_tail(result)!r}")
        if sys.platform == "win32" and log_enabled("editor_render"):
            doc = self.document()
            cursor = QTextCursor(doc)
            cursor.setPosition(0)
            doc_end = max(0, doc.characterCount() - 1)
            doc_images: list[str] = []
            while cursor.position() < doc_end:
                cursor.setPosition(cursor.position() + 1, QTextCursor.KeepAnchor)
                fmt = cursor.charFormat()
                if fmt.isImageFormat():
                    img_fmt = fmt.toImageFormat()
                    name = img_fmt.property(IMAGE_PROP_ORIGINAL) or img_fmt.name()
                    doc_images.append(str(name))
                cursor.setPosition(cursor.position())
            result_images = IMAGE_PATTERN.findall(result)
            baseline_images = IMAGE_PATTERN.findall(baseline)
            def _img_sample(images: list[tuple[str, str, str]]) -> list[str]:
                sample: list[str] = []
                for alt, path, width in images[:5]:
                    suffix = f"{{width={width}}}" if width else ""
                    sample.append(f"![{alt}]({path}){suffix}")
                return sample
            print(
                "[StillPoint][WIN_IMAGE_SAVE_DEBUG] "
                f"doc_images={len(doc_images)} result_images={len(result_images)} baseline_images={len(baseline_images)}"
            )
            if doc_images:
                print(f"[StillPoint][WIN_IMAGE_SAVE_DEBUG] doc_image_sample={doc_images[:5]}")
            if result_images:
                print(f"[StillPoint][WIN_IMAGE_SAVE_DEBUG] result_image_sample={_img_sample(result_images)}")
            if baseline_images:
                print(f"[StillPoint][WIN_IMAGE_SAVE_DEBUG] baseline_image_sample={_img_sample(baseline_images)}")
        return result

    def _schedule_camel_refresh(self) -> None:
        """DEPRECATED: +CamelCase auto-conversion disabled in Phase 3."""
        # No-op: Phase 3 removed auto-conversion
        pass
    
    def _check_inline_link_trigger(self) -> None:
        """Check inline slash triggers and launch the corresponding popup."""
        if self._processing_inline_trigger or self._display_guard:
            return
        cursor = self.textCursor()
        pos = cursor.position()

        if pos < 3:
            return

        four_char_trigger = ""
        if pos >= 4:
            trigger_cursor = QTextCursor(cursor)
            trigger_cursor.setPosition(pos - 4)
            trigger_cursor.setPosition(pos, QTextCursor.KeepAnchor)
            four_char_trigger = trigger_cursor.selectedText()

        if four_char_trigger == "/ai ":
            if not config.load_enable_ai_chats():
                return
            self._processing_inline_trigger = True
            try:
                cursor_rect = self.cursorRect()
                anchor_pos = self.mapToGlobal(cursor_rect.bottomLeft())
            finally:
                self._processing_inline_trigger = False
            self.aiInlinePromptRequested.emit(anchor_pos, pos - 4)
            return

        cursor.setPosition(pos - 3)
        cursor.setPosition(pos, QTextCursor.KeepAnchor)
        trigger_text = cursor.selectedText()

        if trigger_text != "// ":
            return

        # Retain bracket-context suppression so we don't trigger mid-link edit.
        line_start = cursor.block().position()
        line_text = cursor.block().text()
        pos_in_line = pos - line_start

        # Don't trigger if we just completed a link (] followed by space)
        if pos_in_line >= 2 and line_text[pos_in_line - 2:pos_in_line] == "] ":
            return

        # Look for unclosed [ before cursor position
        open_bracket = line_text.rfind('[', 0, pos_in_line)
        if open_bracket != -1:
            # Check if there's a matching ] after the [
            close_bracket = line_text.find(']', open_bracket, pos_in_line)
            if close_bracket == -1:
                # We're inside an unclosed [link|label] - don't trigger
                return

        trigger_start = pos - 3
        trigger_end = pos

        self._processing_inline_trigger = True
        try:
            cursor_rect = self.cursorRect()
            anchor_pos = self.mapToGlobal(cursor_rect.bottomLeft())
        finally:
            self._processing_inline_trigger = False

        self._trigger_inline_link_insert(
            anchor_pos,
            trigger_start=trigger_start,
            trigger_end=trigger_end,
        )
        return

    def _replace_trigger_and_insert_link(
        self,
        trigger_start: int,
        trigger_end: int,
        colon_path: str,
        *,
        surround_with_spaces: bool = True,
        ensure_trailing_space: bool = False,
    ) -> None:
        doc_len = len(self.toPlainText())
        start = max(0, min(trigger_start, doc_len))
        end = max(0, min(trigger_end, doc_len))
        cursor = QTextCursor(self.document())
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.KeepAnchor)
        cursor.removeSelectedText()
        self.setTextCursor(cursor)
        self.insert_link(colon_path, None, surround_with_spaces=surround_with_spaces)
        if ensure_trailing_space:
            post_cursor = self.textCursor()
            text = self.toPlainText()
            pos = post_cursor.position()
            if pos >= len(text) or text[pos] != " ":
                post_cursor.insertText(" ")
                self.setTextCursor(post_cursor)

    def _ensure_overlay_visible_on_screen(self, anchor: QPoint) -> QPoint:
        try:
            geo = popup_available_geometry(anchor=anchor, parent=self)
            return clamp_popup_top_left(anchor, QSize(1, 1), geo, margin=8)
        except Exception:
            return anchor

    def _insert_inline_created_page_link(self, colon_path: str, template_name: str) -> tuple[str, bool]:
        target = colon_path
        created = False
        window = self.window()
        ensure_fn = getattr(window, "_ensure_inline_link_target_page", None)
        if callable(ensure_fn):
            try:
                resolved_target, created = ensure_fn(colon_path, template_name=template_name)
                if resolved_target:
                    target = resolved_target
            except Exception:
                pass
        return target, created

    def _trigger_inline_link_insert(
        self,
        anchor_pos: QPoint,
        *,
        trigger_start: int,
        trigger_end: int,
    ) -> None:
        """Show compact inline popup and insert at the trigger position."""
        try:
            from .inline_link_picker import InlineLinkPickerOverlay

            # Check if vi mode is enabled
            vi_mode_enabled = getattr(self, '_vi_mode_enabled', False)

            # Get filter state from parent (main_window)
            filter_prefix = None
            filter_label = None
            clear_filter_cb = None
            try:
                parent_window = self.window()
                if hasattr(parent_window, '_nav_filter_path'):
                    filter_prefix = parent_window._nav_filter_path
                    if filter_prefix and filter_prefix != "/":
                        from .path_utils import path_to_colon
                        filter_label = path_to_colon(filter_prefix) or filter_prefix
                        if hasattr(parent_window, '_clear_nav_filter'):
                            clear_filter_cb = parent_window._clear_nav_filter
            except Exception:
                pass

            anchor_for_overlay = self._ensure_overlay_visible_on_screen(anchor_pos)
            overlay = InlineLinkPickerOverlay(
                parent=self,
                anchor=anchor_for_overlay,
                vi_mode_enabled=vi_mode_enabled,
                filter_prefix=filter_prefix,
                filter_label=filter_label,
                clear_filter_cb=clear_filter_cb,
                current_page_path=self._current_path,
            )

            # Use focus suppression to prevent editor autosave
            self.push_focus_lost_suppression()
            try:
                overlay.show()
                overlay.raise_()
                overlay.activateWindow()
                result = overlay.exec()
            finally:
                self.pop_focus_lost_suppression()
                QTimer.singleShot(0, self.setFocus)

            if result != QDialog.Accepted:
                return
            colon_path = overlay.selected_path()
            if not colon_path:
                return
            final_target = colon_path
            if overlay.is_new_page():
                final_target, _ = self._insert_inline_created_page_link(colon_path, "")
            self._replace_trigger_and_insert_link(
                trigger_start,
                trigger_end,
                final_target,
                surround_with_spaces=True,
                ensure_trailing_space=overlay.is_new_page(),
            )
        except Exception as e:
            logger.warning(f"Failed to show inline link picker: {e}")
            return

    def _refresh_camel_links(self) -> None:
        """Convert any +CamelCase links in the document and re-render display."""
        if self._mutations_blocked():
            return
        current_text = self.toPlainText()
        # Remember current cursor location (block + column) to restore precisely
        cur = self.textCursor()
        orig_block_num = cur.blockNumber()
        orig_col = cur.position() - cur.block().position()
        storage_text = self._from_display(current_text)
        converted = self._convert_camelcase_links(storage_text)
        if converted == storage_text:
            self._last_camel_trigger = None
            self._last_camel_cursor_pos = None
            return
        # Re-render only the changed blocks instead of resetting the whole document
        display_text = self._to_display(converted)
        current_lines = current_text.splitlines()
        new_lines = display_text.splitlines()
        # If line counts diverge, fall back to full render as a safety net
        if len(current_lines) != len(new_lines):
            self._display_guard = True
            doc = self.document()
            replace_cursor = QTextCursor(doc)
            replace_cursor.beginEditBlock()
            replace_cursor.select(QTextCursor.Document)
            replace_cursor.insertText(display_text)
            replace_cursor.endEditBlock()
            restored_block = self.document().findBlockByNumber(orig_block_num)
            target_pos = restored_block.position() + min(orig_col, max(0, restored_block.length() - 1))
            new_cursor = self.textCursor()
            new_cursor.setPosition(min(target_pos, len(display_text)))
            self.setTextCursor(new_cursor)
            self._position_cursor_after_camel(new_cursor, display_text, orig_block_num, orig_col)
            self._render_images(display_text)
            self._display_guard = False
            self._schedule_heading_outline()
            self._apply_scroll_past_end_margin()
            return

        # Replace only the blocks that changed
        changed_indices = [i for i, (old, new) in enumerate(zip(current_lines, new_lines)) if old != new]
        if not changed_indices:
            self._last_camel_trigger = None
            self._last_camel_cursor_pos = None
            return

        self._display_guard = True
        # Collect blocks once to avoid repeated iteration
        blocks = []
        block = self.document().begin()
        while block.isValid():
            blocks.append(block)
            block = block.next()

        for idx in changed_indices:
            if idx >= len(blocks):
                continue
            block = blocks[idx]
            start = block.position()
            text_len = len(block.text())
            tc = QTextCursor(self.document())
            tc.setPosition(start)
            tc.setPosition(start + text_len, QTextCursor.KeepAnchor)
            tc.insertText(new_lines[idx])

        # Restore cursor to original line/column, clamped to new line length
        restored_block = self.document().findBlockByNumber(orig_block_num)
        target_pos = restored_block.position() + min(orig_col, max(0, restored_block.length() - 1))
        new_cursor = self.textCursor()
        new_cursor.setPosition(min(target_pos, len(display_text)))
        self.setTextCursor(new_cursor)
        self._position_cursor_after_camel(new_cursor, display_text, orig_block_num, orig_col)
        self._render_images(display_text)
        self._display_guard = False
        self._schedule_heading_outline()
        self._apply_scroll_past_end_margin()

    def _position_cursor_after_camel(
        self,
        cursor: QTextCursor,
        display_text: str,
        orig_block_num: int | None = None,
        orig_col: int | None = None,
    ) -> None:
        """Place cursor after the converted link, keeping typing flow natural."""
        trigger = self._last_camel_trigger
        origin_pos = self._last_camel_cursor_pos
        self._last_camel_trigger = None
        self._last_camel_cursor_pos = None

        # Resolve an absolute origin position
        abs_origin = None
        if orig_block_num is not None and orig_col is not None:
            block = self.document().findBlockByNumber(orig_block_num)
            abs_origin = block.position() + max(0, min(orig_col, len(block.text())))
        elif origin_pos is not None:
            abs_origin = origin_pos
        if abs_origin is None:
            return

        # Pick the appropriate link based on trigger type
        chosen = None
        if trigger == "enter":
            # For Enter key: cursor is on new line, find the link ending just before the newline
            # (the link on the previous line that was just typed)
            best_before = None
            for m in WIKI_LINK_DISPLAY_PATTERN.finditer(display_text):
                if m.end() < abs_origin:
                    best_before = m
                elif m.start() >= abs_origin:
                    break
            chosen = best_before
        else:
            # For Space key: find the link at/after the origin
            fallback_before = None
            for m in WIKI_LINK_DISPLAY_PATTERN.finditer(display_text):
                if m.start() <= abs_origin <= m.end():
                    chosen = m
                    break
                if m.start() > abs_origin and chosen is None:
                    chosen = m
                    break
                fallback_before = m
            if chosen is None and fallback_before is not None:
                chosen = fallback_before
        if not chosen:
            return

        target_pos = chosen.end()
        if trigger == "space":
            if target_pos < len(display_text) and display_text[target_pos] == " ":
                target_pos += 1
            else:
                cursor.beginEditBlock()
                cursor.setPosition(target_pos)
                cursor.insertText(" ")
                cursor.endEditBlock()
                target_pos += 1
        elif trigger == "enter":
            if target_pos < len(display_text) and display_text[target_pos] == "\n":
                target_pos += 1
            else:
                cursor.beginEditBlock()
                cursor.setPosition(target_pos)
                cursor.insertText("\n")
                cursor.endEditBlock()
                target_pos += 1
            
            # When Enter is pressed after +CamelCase, activate the link immediately
            # The chosen match has 'link' and 'label' groups from WIKI_LINK_DISPLAY_PATTERN
            link_target = chosen.group('link')
            if link_target and self._page_navigation_enabled:
                print(f"[CamelCase] Activating link after Enter: {link_target}")
                # Schedule link activation after the cursor is positioned
                QTimer.singleShot(0, lambda target=link_target: self._activate_link(target))

        cursor.setPosition(min(target_pos, len(display_text)))
        self.setTextCursor(cursor)
        # Ensure we are not left inside hidden link sentinels for vi/arrow navigation
        try:
            self._handle_link_boundary_navigation(Qt.Key_Right)
        except Exception:
            pass

    def set_font_point_size(self, size: int) -> None:
        if not self._editor_alive:
            return
        # Clamp to a sensible, positive point size to avoid Qt warnings
        try:
            safe_size = max(6, int(size))
        except Exception:
            safe_size = 13
        # Reading View can flush a queued zoom just before revealing this
        # editor. Font changes and rehighlighting invalidate QTextDocument's
        # layout just like a page load; do not let an expose paint consume the
        # intermediate layout. Keep the load token so queued images stay valid.
        self._push_paint_block()
        was_cursor_blocked = self._cursor_events_blocked
        self._cursor_events_blocked = True
        try:
            font = self.font()
            font.setPointSize(safe_size)
            self.setFont(font)
            try:
                self.setTabStopDistance(4 * self.fontMetrics().horizontalAdvance(" "))
            except Exception:
                pass
            if hasattr(self, "highlighter"):
                self.highlighter.set_base_font_size(float(safe_size))
        finally:
            self._cursor_events_blocked = was_cursor_blocked
            token = self.current_load_token()
            self._post_load_repaint_token = -1
            self._arm_post_load_paint_guard(token)
            self._pop_paint_block()
            self._queue_post_load_repaint(token)

    def set_page_navigation_enabled(self, enabled: bool) -> None:
        """Allow hosts that edit one fixed page to keep links as editable text."""
        self._page_navigation_enabled = bool(enabled)
        if not enabled:
            self.viewport().setCursor(Qt.IBeamCursor)

    def set_image_enter_activation_enabled(self, enabled: bool) -> None:
        self._image_enter_activation_enabled = bool(enabled)

    def _activate_link(self, target: str) -> bool:
        if not self._page_navigation_enabled:
            return False
        self.linkActivated.emit(target)
        return True

    def begin_dialog_block(self) -> None:
        """Completely freeze editor input and interaction while a modal dialog is open."""
        if not self._dialog_block_input:
            self._dialog_context_menu_policy = self.contextMenuPolicy()
        self._dialog_block_input = True
        self.setReadOnly(True)
        self.setEnabled(False)
        self.setContextMenuPolicy(Qt.NoContextMenu)
        self.viewport().setCursor(Qt.ArrowCursor)
        # Optionally, clear selection to avoid visual confusion
        cursor = self.textCursor()
        cursor.clearSelection()
        self.setTextCursor(cursor)

    def end_dialog_block(self) -> None:
        """Re-enable editor input and interaction after a modal dialog closes."""
        self._dialog_block_input = False
        self.setReadOnly(self._read_only_mode)
        self.setEnabled(True)
        self.setContextMenuPolicy(getattr(self, "_dialog_context_menu_policy", Qt.DefaultContextMenu))
        self.viewport().unsetCursor()

    def insert_link(self, colon_path: str, link_name: str | None = None, *, surround_with_spaces: bool = False) -> None:
        """Insert a link at the current cursor position in display format.
        
        CRITICAL: If the cursor is already inside an existing link, this will REPLACE
        that link instead of nesting links (which would corrupt the display).
        
        Inserts directly as sentinel+target+sentinel+label+sentinel (display format).
        When surround_with_spaces is True, adds missing spaces around the link to avoid
        embedding sentinels in the middle of a word.
        """
        if not colon_path:
            return
        
        clean_target = clean_link_target_text(colon_path)
        is_http_url = is_http_link_target(clean_target)
        target = self._normalize_external_link(clean_target) if is_http_url else ensure_root_colon_link(clean_target)
        trace_link_decision(
            "sp/app/ui/markdown_editor.py:insert_link:start",
            colon_path=colon_path,
            link_name=link_name,
            surround_with_spaces=surround_with_spaces,
            is_http_url=is_http_url,
            target=target,
            current_path=self._current_path,
        )
        
        # Determine the display label
        label = ""
        explicit_target_label = False
        if link_name and link_name.strip():
            candidate = link_name.strip()
            match_left = candidate.lstrip(":/")
            target_left = target.lstrip(":/")
            if match_left == target_left:
                explicit_target_label = True
                label = target
            else:
                label = candidate
            trace_link_decision(
                "sp/app/ui/markdown_editor.py:insert_link:candidate_label",
                candidate=candidate,
                match_left=match_left,
                target_left=target_left,
                explicit_target_label=explicit_target_label,
                label=label,
            )
        
        # If no custom label:
        # - external URLs: keep empty label so storage is [url|] (avoids noisy [url|url])
        # - internal links: use short/full label based on preference.
        if not label and not explicit_target_label:
            if is_http_url:
                label = ""
            elif "#" in target:
                label = target
            elif config.load_prefer_short_links():
                trimmed = target.lstrip(":")
                label = (trimmed.split(":")[-1] if trimmed else target)
            else:
                label = target
        trace_link_decision(
            "sp/app/ui/markdown_editor.py:insert_link:final_label",
            target=target,
            link_name=link_name,
            explicit_target_label=explicit_target_label,
            final_label=label,
            prefer_short_links=(False if is_http_url else config.load_prefer_short_links()),
        )
        
        # Insert directly in display format: sentinel + target + sentinel + label + sentinel
        display_link = f"{LINK_SENTINEL}{target}{LINK_SENTINEL}{label}{LINK_SENTINEL}"
        
        cursor = self.textCursor()
        
        # CRITICAL: Check if cursor is inside an existing link - if so, REPLACE the entire link
        # to avoid nesting links which would corrupt the display format
        md_link = self._markdown_link_at_cursor(cursor)
        if md_link:
            # Cursor is inside an existing link - replace it entirely
            start, end, _, _ = md_link
            block = cursor.block()
            cursor = QTextCursor(block)
            cursor.setPosition(block.position() + start)
            cursor.setPosition(block.position() + end, QTextCursor.KeepAnchor)
            # Remove the old link and continue with insertion
            cursor.removeSelectedText()
            self.setTextCursor(cursor)
            cursor = self.textCursor()  # Get updated cursor position
        prefix = ""
        suffix = ""
        if surround_with_spaces and not cursor.hasSelection():
            text = self.toPlainText()
            pos = cursor.position()
            prev_char = text[pos - 1] if pos > 0 else ""
            next_char = text[pos] if pos < len(text) else ""
            if prev_char and not prev_char.isspace():
                prefix = " "
            if next_char and not next_char.isspace() and next_char not in ".,;:!?)]}":
                suffix = " "

        cursor.beginEditBlock()
        cursor.insertText(prefix + display_link + suffix)
        cursor.endEditBlock()
        
        # Cursor is now positioned right after the link (after the closing sentinel)
        # No need to reposition - insertText leaves cursor at the right place
        
        # Mark document as modified and trigger rehighlighting
        self.document().setModified(True)
        
        # Force rehighlight of the affected block to apply sentinel formatting
        if self.highlighter:
            block = cursor.block()
            if block.isValid():
                self.highlighter.rehighlightBlock(block)

    def _is_on_checkbox(self, cursor) -> bool:
        """Check if the cursor is positioned on a checkbox character."""
        block = cursor.block()
        text = block.text()
        rel_pos = cursor.position() - block.position()
        
        # Check for symbol checkboxes (☐ ☑)
        symbol_match = re.match(r"^(?P<indent>\s*)(?P<box>[☐☑])", text)
        if symbol_match:
            indent_len = len(symbol_match.group("indent") or "")
            # Cursor must be on or immediately after the checkbox symbol
            return rel_pos <= indent_len + 1
        
        # Check for markdown checkboxes - [ ] / - [x] / ()
        md_match = re.match(r"^(?P<indent>\s*)(?P<bullet>[-*])\s*\[(?P<state>[ xX])\]", text)
        if md_match:
            # Cursor must be within the checkbox portion: [ ] or [x]
            return md_match.start("state") <= rel_pos <= md_match.end("state")
        paren_match = re.match(r"^(?P<indent>\s*)\(\s*(?P<state>[xX*]?)\s*\)", text)
        if paren_match:
            return paren_match.start() <= rel_pos <= paren_match.end()
        
        return False

    def _toggle_task_marker(self, block, rel_pos: int | None = None) -> bool:
        text = block.text()
        symbol_match = re.match(r"^(?P<indent>\s*)(?P<box>[☐☑])", text)
        if symbol_match:
            indent = symbol_match.group("indent") or ""
            if rel_pos is not None and rel_pos > len(indent) + 1:
                return False
            pos = block.position() + len(indent)
            new_symbol = "☑" if symbol_match.group("box") == "☐" else "☐"
            line_cursor = QTextCursor(self.document())
            line_cursor.setPosition(pos)
            line_cursor.setPosition(pos + 1, QTextCursor.KeepAnchor)
            line_cursor.insertText(new_symbol)
            return True

        md_match = re.match(r"^(?P<indent>\s*)(?P<bullet>[-*])\s*\[(?P<state>[ xX])\]", text)
        if md_match:
            if rel_pos is not None and rel_pos > md_match.end():
                return False
            state = md_match.group("state") or " "
            new_state = "x" if state.strip().lower() != "x" else " "
            pos = block.position() + md_match.start("state")
            line_cursor = QTextCursor(self.document())
            line_cursor.setPosition(pos)
            line_cursor.setPosition(pos + 1, QTextCursor.KeepAnchor)
            line_cursor.insertText(new_state)
            return True

        paren_match = re.match(r"^(?P<indent>\s*)\(\s*(?P<state>[xX*]?)\s*\)", text)
        if not paren_match:
            return False
        if rel_pos is not None and rel_pos > paren_match.end():
            return False
        line_cursor = QTextCursor(self.document())
        line_cursor.setPosition(block.position())
        line_cursor.select(QTextCursor.LineUnderCursor)
        body = text[paren_match.end():].lstrip()
        state = paren_match.group("state") or " "
        new_state = "x" if state.strip().lower() != "x" else " "
        line_cursor.insertText(f"- [{new_state}] {body}".rstrip())
        return True

    def toggle_task_state(self) -> None:
        cursor = self.textCursor()
        initial_position = cursor.position()
        block = cursor.block()
        if self._toggle_task_marker(block):
            self._restore_cursor_position(initial_position)

    def apply_task_status(self, block_number: int, status: str) -> bool:
        """Reflect a persisted task change without replacing the document."""
        from sp.app.task_mutations import rewrite_task_line

        block = self.document().findBlockByNumber(block_number)
        if not block.isValid() or not self._is_task_line(block.text())[0]:
            return False
        updated = self._to_display(rewrite_task_line(block.text(), status=status))
        if updated == block.text():
            return True
        original = block.text()
        start = 0
        while start < min(len(original), len(updated)) and original[start] == updated[start]:
            start += 1
        end = 0
        while end < min(len(original), len(updated)) - start and original[-end - 1] == updated[-end - 1]:
            end += 1
        selected = QTextCursor(self.textCursor())
        scroll = self.verticalScrollBar().value()
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + start)
        cursor.setPosition(block.position() + len(original) - end, QTextCursor.KeepAnchor)
        cursor.insertText(updated[start:len(updated) - end])
        self.setTextCursor(selected)
        self.verticalScrollBar().setValue(scroll)
        return True

    def insertFromMimeData(self, source: QMimeData) -> None:  # type: ignore[override]
        if self._read_only_mode or self.isReadOnly():
            return
        # 0) Internal markdown payload from StillPoint clipboard copy.
        if source.hasFormat("application/x-stillpoint-markdown"):
            try:
                payload = bytes(source.data("application/x-stillpoint-markdown")).decode("utf-8")
            except Exception:
                payload = ""
            if payload:
                self._insert_markdown_text(payload)
                return

        # 1) Images → save and embed
        if self._vault_root and self._current_path:
            image = self._image_from_mime_data(source)
            if image is not None:
                if self._paste_image(image):
                    return

        # 2) Explicit markdown MIME should bypass HTML flattening.
        if source.hasFormat("text/markdown"):
            try:
                markdown_payload = bytes(source.data("text/markdown")).decode("utf-8")
            except Exception:
                markdown_payload = ""
            if markdown_payload:
                self._insert_markdown_text(markdown_payload)
                return

        # 3) If clipboard has both HTML and plain text, preserve plain markdown syntax.
        #    But if plain text doesn't carry the actual URL while HTML does, prefer HTML parsing.
        if source.hasHtml() and source.hasText():
            plain_text = source.text()
            if plain_text and self._has_markdown_syntax(plain_text):
                has_plain_http = ("http://" in plain_text or "https://" in plain_text)
                if not has_plain_http:
                    html_preview = self._html_to_plaintext_with_links(source.html())
                    if html_preview and ("http://" in html_preview or "https://" in html_preview):
                        self._insert_markdown_text(html_preview)
                        return
                self._insert_markdown_text(plain_text)
                return

        # 2) Rich HTML → convert to plain markdown-friendly text.
        if source.hasHtml():
            html = source.html()
            plain_from_html = self._html_to_plaintext_with_links(html)
            if plain_from_html:
                self._insert_markdown_text(plain_from_html)
                return
            if source.hasText():
                self._insert_markdown_text(source.text())
                return

        # 4) Default paste - also sanitize to prevent sentinel character injection
        if source.hasText():
            self._insert_markdown_text(source.text())
            return
        super().insertFromMimeData(source)

    def _paste_image(self, image: QImage) -> bool:
        insert_width = self._clamped_image_insert_width(image)
        self._prepare_image_paste_target()
        if self._remote_mode:
            filename = self._next_remote_paste_image_name()
            payload = self._encode_image_png(image)
            if filename and payload and self._upload_remote_bytes(filename, payload):
                self._cache_remote_bytes(filename, payload)
                self._insert_image_from_path(filename, alt=Path(filename).stem, width=insert_width)
                self.imageSaved.emit(filename)
                return True
        saved = self._save_image(image)
        if saved:
            self._insert_image_from_path(saved.name, alt=saved.stem, width=insert_width)
            self.imageSaved.emit(saved.name)
            return True
        return False

    def _add_paste_image_action(self, menu: QMenu) -> None:
        if self.isReadOnly() or self._read_only_mode or not (self._vault_root and self._current_path):
            return
        mime = QGuiApplication.clipboard().mimeData()
        if mime is None:
            return
        if not (mime.hasImage() or any(
                fmt.lower().startswith(("image/", "public.png", "public.jpeg", "public.tiff"))
                or fmt.lower() == "application/x-qt-image" for fmt in mime.formats())):
            return
        action = menu.addAction("Paste image…", self._paste_clipboard_image)
        action.setObjectName("pasteImageAction")

    def _paste_clipboard_image(self):
        if self.isReadOnly() or self._read_only_mode:
            return
        image = self._image_from_mime_data(QGuiApplication.clipboard().mimeData())
        if image is not None:
            self._paste_image(image)

    def _image_from_mime_data(self, source: Optional[QMimeData]) -> Optional[QImage]:
        if source is None:
            return None
        image_from_urls = self._image_from_local_urls(source)
        if image_from_urls is not None:
            return image_from_urls
        if source.hasImage():
            try:
                image = source.imageData()
            except Exception:
                image = None
            if isinstance(image, QPixmap):
                image = image.toImage()
            if isinstance(image, QImage) and not image.isNull():
                return image
        image_formats = {
            "application/x-qt-image",
            "image/png",
            "image/jpeg",
            "image/jpg",
            "image/gif",
            "image/bmp",
            "image/webp",
            "image/tiff",
            "image/x-tiff",
            "public.png",
            "public.jpeg",
            "public.tiff",
        }
        try:
            formats = [str(fmt).lower() for fmt in source.formats()]
        except Exception:
            formats = []
        for fmt in formats:
            if fmt not in image_formats and not fmt.startswith("image/") and "tiff" not in fmt:
                continue
            try:
                raw = source.data(fmt)
            except Exception:
                raw = None
            if not raw:
                continue
            image = QImage()
            try:
                if image.loadFromData(bytes(raw)) and not image.isNull():
                    return image
            except Exception:
                continue
        return self._image_from_local_urls(source)

    def _image_from_local_urls(self, source: Optional[QMimeData]) -> Optional[QImage]:
        if source is None or not source.hasUrls():
            return None
        if source.hasUrls():
            try:
                for url in source.urls():
                    if not url.isLocalFile():
                        continue
                    path = Path(url.toLocalFile())
                    if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"}:
                        continue
                    image = QImage(str(path))
                    if not image.isNull():
                        return image
            except Exception:
                pass
        return None

    def _insert_markdown_text(self, text: str) -> None:
        """Insert pasted markdown/plain text and refresh display when link syntax exists."""
        if not text:
            return
        clean_text = self._sanitize_input_markdown(text)
        clean_text = self._normalize_pasted_link_artifacts(clean_text)
        if not clean_text:
            return
        try:
            has_wiki = bool(WIKI_LINK_STORAGE_PATTERN.search(clean_text))
            has_colon = any(COLON_LINK_PATTERN.match(line).hasMatch() for line in clean_text.splitlines())
            has_camel = any(CAMEL_LINK_PATTERN.match(line).hasMatch() for line in clean_text.splitlines())
            has_http = "http://" in clean_text or "https://" in clean_text
        except Exception:
            has_wiki = False
            has_colon = False
            has_camel = False
            has_http = False
        has_linkish = has_wiki or has_colon or has_camel or has_http
        if has_http:
            clean_text = self._wrap_plain_http_links(clean_text)

        scroll_bar = self.verticalScrollBar()
        h_scroll_bar = self.horizontalScrollBar()
        old_v_scroll = scroll_bar.value() if has_linkish and self._is_alive(scroll_bar) else 0
        old_h_scroll = h_scroll_bar.value() if has_linkish and self._is_alive(h_scroll_bar) else 0

        insert_text = self._to_display(clean_text) if has_linkish else clean_text
        cursor = self.textCursor()
        cursor.beginEditBlock()
        cursor.insertText(insert_text)
        cursor.endEditBlock()
        self.setTextCursor(cursor)

        if has_linkish:
            # Keep caret out of hidden sentinel boundaries after link rendering.
            try:
                self._move_cursor_to_link_end_on_enter(self.textCursor())
            except Exception:
                pass
            try:
                if self._is_alive(scroll_bar):
                    scroll_bar.setValue(old_v_scroll)
            except Exception:
                pass
            try:
                if self._is_alive(h_scroll_bar):
                    h_scroll_bar.setValue(old_h_scroll)
            except Exception:
                pass
        if "![" in clean_text:
            self._render_images(self.toPlainText())
        # Paste can occasionally leave the trailing character with stale/default
        # formatting until another edit. Rehighlight now so styles are consistent.
        try:
            if self._is_alive(self.highlighter):
                self.highlighter.rehighlight()
        except Exception:
            pass

    def _prepare_image_paste_target(self) -> None:
        """If pasting on a list/task line, move the cursor to a new plain line."""
        cursor = self.textCursor()
        block = cursor.block()
        kind, _, _ = self._list_line_info(block.text())
        if kind not in {"task", "bullet", "dash"}:
            return
        cursor.beginEditBlock()
        cursor.movePosition(QTextCursor.EndOfBlock)
        cursor.insertBlock()
        cursor.endEditBlock()
        self.setTextCursor(cursor)

    def _html_to_plaintext_with_links(self, html: str) -> str:
        """Strip HTML to plain text, converting anchors to [url|label] links."""
        if not html:
            return ""

        # Capture outer scope reference for link normalization
        normalize_link = self._normalize_external_link
        clean_label = self._clean_pasted_link_label

        class _PlainLinkParser(HTMLParser):
            block_tags = {
                "p", "div", "section", "article", "header", "footer",
                "blockquote", "pre", "li", "ul", "ol",
                "table", "tr", "td", "th",
                "h1", "h2", "h3", "h4", "h5", "h6",
            }

            def __init__(self) -> None:
                super().__init__()
                self.parts: list[str] = []
                self._link_href: Optional[str] = None
                self._link_text: list[str] = []
                self._ignored_depth = 0

            def _last_char(self) -> str:
                return self.parts[-1][-1] if self.parts else ""

            def _ensure_newline(self) -> None:
                if self._last_char() != "\n":
                    self.parts.append("\n")

            def handle_starttag(self, tag: str, attrs) -> None:
                tag = tag.lower()
                if tag in {"style", "script"}:
                    self._ignored_depth += 1
                    return
                if tag == "a":
                    self._link_href = dict(attrs).get("href", "")
                    self._link_text = []
                    return
                if tag == "br":
                    self._ensure_newline()
                    return
                if tag in self.block_tags:
                    self._ensure_newline()
                    if tag == "li":
                        self.parts.append("- ")

            def handle_endtag(self, tag: str) -> None:
                tag = tag.lower()
                if tag in {"style", "script"}:
                    if self._ignored_depth > 0:
                        self._ignored_depth -= 1
                    return
                if tag == "a":
                    label = clean_label("".join(self._link_text))
                    href = self._link_href or ""
                    if href:
                        link_target = normalize_link(href)
                        # Keep href authoritative; avoid malformed wiki labels from rich-app text.
                        display = (label or "").replace("|", " ").replace("]", " ").strip()
                        self.parts.append(f"[{link_target}|{display}]")
                    else:
                        self.parts.append(label)
                    self._link_href = None
                    self._link_text = []
                    return
                if tag in self.block_tags:
                    self._ensure_newline()

            def handle_data(self, data: str) -> None:
                if self._ignored_depth > 0:
                    return
                if self._link_href is not None:
                    self._link_text.append(data)
                else:
                    self.parts.append(data)

        parser = _PlainLinkParser()
        try:
            parser.feed(html)
            parser.close()
        except Exception:
            return ""

        text = "".join(parser.parts)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip("\n")

    def _normalize_external_link(self, link: str) -> str:
        """Preserve full external links while stripping whitespace and hidden sentinels."""
        text = (link or "").strip()
        if LINK_SENTINEL in text:
            text = text.split(LINK_SENTINEL, 1)[0]
        text = clean_link_target_text(text)
        # Guard against leaked wiki delimiter when copying/pasting displayed [url|] links.
        if re.match(r"(?i)^https?://", text) and text.endswith("|"):
            text = text.rstrip("|")
        return text

    def _strip_problematic_control_chars(self, text: str) -> str:
        """Remove clipboard control/format characters while preserving normal whitespace."""
        if not text:
            return ""
        cleaned_chars: list[str] = []
        for ch in text:
            if ch == "\u2029":
                cleaned_chars.append("\n")
                continue
            if ch in ("\n", "\r", "\t"):
                cleaned_chars.append(ch)
                continue
            if ch == "\uFFFC":
                continue
            cat = unicodedata.category(ch)
            if cat in {"Cc", "Cf", "Cs"}:
                continue
            cleaned_chars.append(ch)
        return "".join(cleaned_chars)

    def _normalize_pasted_link_artifacts(self, text: str) -> str:
        """Repair malformed pasted links and normalize markdown HTTP links for clean rendering."""
        text = self._strip_problematic_control_chars(text)
        if not text:
            return text

        # Normalize standard markdown HTTP links to storage format so pasted content
        # renders as clean clickable labels in the editor.
        # Example: [Label](https://example.com) -> [https://example.com|Label]
        markdown_http_link_pattern = re.compile(
            r"(?<!!)\[(?P<label>(?:\\.|[^\]\\])*)\]\((?P<url>https?://[^\s)]+)\)"
        )

        def _markdown_http_to_wiki(match: re.Match[str]) -> str:
            raw_label = match.group("label") or ""
            unescaped_label = re.sub(r"\\([\\\[\]\|()])", r"\1", raw_label)
            label = self._clean_pasted_link_label(unescaped_label)
            url = self._normalize_external_link(match.group("url") or "")
            return f"[{url}|{label}]"

        text = markdown_http_link_pattern.sub(_markdown_http_to_wiki, text)

        if "[" not in text or "|" not in text:
            return text

        # Merge split Jira-style artifacts:
        # [url|][label|url] -> [url|label]
        text = re.sub(
            r"\[(?P<url>https?://[^\]|]+)\|\]\[\s*(?P<label>[^\]|][^\]]*?)\s*\|\s*(?P=url)\]",
            lambda m: f"[{m.group('url')}|{(m.group('label') or '').strip()}]",
            text,
        )
        # [url|]url -> [url|url]
        text = re.sub(
            r"\[(?P<url>https?://[^\]|]+)\|\](?P=url)",
            lambda m: f"[{m.group('url')}|{m.group('url')}]",
            text,
        )
        # [url|[url|]] -> [url|]
        text = re.sub(
            r"\[(?P<url>https?://[^\]|]+)\|\[(?P=url)\|\]\]",
            lambda m: f"[{m.group('url')}|]",
            text,
        )
        # [url|label][url|] -> [url|label]
        text = re.sub(
            r"\[(?P<url>https?://[^\]|]+)\|(?P<label>[^\]]*)\]\[(?P=url)\|\]",
            lambda m: f"[{m.group('url')}|{m.group('label')}]",
            text,
        )

        link_re = re.compile(r"^https?://[^\s\[\]<>]+$")

        def _clean_url(value: str) -> str:
            return self._normalize_external_link((value or "").strip().strip("[]()"))

        def _clean_label(value: str) -> str:
            return self._clean_pasted_link_label(value)

        def _rewrite(match: re.Match[str]) -> str:
            raw = match.group(0)
            left = _clean_label(match.group("left"))
            right = _clean_label(match.group("right"))
            left_url = _clean_url(left)
            right_url = _clean_url(right)
            is_left_url = bool(link_re.match(left_url))
            is_right_url = bool(link_re.match(right_url))
            if not (is_left_url or is_right_url):
                return raw
            if is_left_url and not is_right_url:
                return f"[{left_url}|{right}]"
            if is_right_url and not is_left_url:
                return f"[{right_url}|{left}]"
            # Both sides look like URLs; preserve left as target and right as label.
            label = right_url
            return f"[{left_url}|{label}]"

        return re.sub(
            r"\[(?P<left>(?:\\.|[^\[\]\n|]){0,600})\|(?P<right>(?:\\.|[^\[\]\n]){0,600})\]",
            _rewrite,
            text,
        )

    def _clean_pasted_link_label(self, value: str) -> str:
        out = self._strip_problematic_control_chars(value or "")
        out = out.replace(LINK_SENTINEL, "").strip()
        out = out.strip("[]")
        out = re.sub(r"\s+", " ", out)
        return out

    def _wrap_plain_http_links(self, text: str) -> str:
        """Convert bare HTTP(S) URLs into wiki format [url|] to enable sentinel rendering."""
        if not text or "http" not in text.lower():
            return text

        pattern = re.compile(
            rf"(?<!\[)(?<!\()(?<!\|)(https?://[^\s<>\[\]\(\){LINK_SENTINEL}]+)",
            re.IGNORECASE,
        )
        protected_spans = sorted(
            [match.span() for match in WIKI_LINK_STORAGE_PATTERN.finditer(text)]
            + [match.span() for match in WIKI_LINK_DISPLAY_PATTERN.finditer(text)]
        )
        protected_index = 0

        def repl(match: re.Match[str]) -> str:
            nonlocal protected_index
            while (
                protected_index < len(protected_spans)
                and protected_spans[protected_index][1] <= match.start()
            ):
                protected_index += 1
            if (
                protected_index < len(protected_spans)
                and protected_spans[protected_index][0] <= match.start() < protected_spans[protected_index][1]
            ):
                return match.group(0)
            url = match.group(1)
            normalized = self._normalize_external_link(url)
            return f"[{normalized}|]"

        return pattern.sub(repl, text)

    def _has_markdown_syntax(self, text: str) -> bool:
        """Heuristic to decide if text is markdown (headings, lists, code, etc.)."""
        if not text:
            return False
        patterns = [
            r"^\s{0,3}#{1,6}\s+\S",           # headings
            r"^\s{0,3}[-*+]\s+\S",            # bullets
            r"^\s{0,3}\d+\.\s+\S",            # ordered list
            r"^\s{0,3}>\s?\S",                # blockquote
            r"```",                           # fenced code
            r"~~",                            # strikethrough markers
            r"`[^`]+`",                       # inline code
            r"\*\*[^*]+\*\*",                 # bold
            r"\*[^\s][^*]*\*",                # italic
            r"\[([^\]]+)\]\([^)]+\)",         # link
            r"^\s{0,3}[-*_]{3,}\s*$",         # horizontal rule
        ]
        for pat in patterns:
            if re.search(pat, text, re.MULTILINE):
                return True
        return False

    def _save_image(self, image: QImage) -> Optional[Path]:
        """Save a pasted image next to the current page and return its absolute Path.

        Images are stored in the same folder as the current page
        using sequential names like paste_image_001.png, paste_image_002.png, etc.
        """
        if not (self._vault_root and self._current_path):
            return None
        rel_file_path = self._current_path.lstrip("/")
        folder = (self._vault_root / rel_file_path).resolve().parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        index = 1
        while True:
            candidate = folder / f"paste_image_{index:03d}.png"
            if not candidate.exists():
                break
            index += 1
        if image.save(str(candidate), "PNG"):
            return candidate
        return None

    def _encode_image_png(self, image: QImage) -> Optional[bytes]:
        data = QByteArray()
        buffer = QBuffer(data)
        if not buffer.open(QBuffer.WriteOnly):
            return None
        try:
            if not image.save(buffer, "PNG"):
                return None
        finally:
            buffer.close()
        return bytes(data)

    def _remote_page_key(self) -> Optional[str]:
        if not self._current_path:
            return None
        if self._current_path.startswith("/"):
            return self._current_path
        return f"/{self._current_path}"

    def _list_remote_attachment_names(self) -> set[str]:
        if not self._http_client:
            return set()
        page_key = self._remote_page_key()
        if not page_key:
            return set()
        try:
            resp = self._http_client.get("/files/", params={"page_path": page_key})
            if resp.status_code == 401 and self._auth_prompt:
                if self._auth_prompt():
                    resp = self._http_client.get("/files/", params={"page_path": page_key})
            resp.raise_for_status()
            payload = resp.json()
            attachments = payload.get("attachments", [])
        except httpx.HTTPError:
            return set()
        names: set[str] = set()
        if isinstance(attachments, list):
            for entry in attachments:
                if not isinstance(entry, dict):
                    continue
                attachment_path = entry.get("attachment_path") or entry.get("stored_path")
                if attachment_path:
                    names.add(Path(str(attachment_path)).name)
        return names

    def _unique_remote_name(self, desired: str) -> str:
        existing = self._list_remote_attachment_names()
        if desired not in existing:
            return desired
        base = Path(desired)
        for idx in itertools.count(1):
            candidate = f"{base.stem} ({idx}){base.suffix}"
            if candidate not in existing:
                return candidate
        return desired

    def _next_remote_paste_image_name(self) -> Optional[str]:
        existing = self._list_remote_attachment_names()
        pattern = re.compile(r"^paste_image_(\d{3})\.png$", re.IGNORECASE)
        highest = 0
        for name in existing:
            match = pattern.match(name)
            if match:
                try:
                    highest = max(highest, int(match.group(1)))
                except ValueError:
                    continue
        return f"paste_image_{highest + 1:03d}.png"

    def _upload_remote_bytes(self, filename: str, payload: bytes) -> bool:
        if not self._http_client:
            return False
        page_key = self._remote_page_key()
        if not page_key:
            return False
        try:
            resp = self._http_client.post(
                "/files/attach",
                data={"page_path": page_key},
                files={"files": (filename, payload, "application/octet-stream")},
            )
            if resp.status_code == 401 and self._auth_prompt:
                if self._auth_prompt():
                    resp = self._http_client.post(
                        "/files/attach",
                        data={"page_path": page_key},
                        files={"files": (filename, payload, "application/octet-stream")},
                    )
            resp.raise_for_status()
            return True
        except httpx.HTTPError:
            return False

    def _upload_remote_file(self, filename: str, file_path: Path) -> bool:
        if not self._http_client:
            return False
        page_key = self._remote_page_key()
        if not page_key:
            return False
        try:
            with file_path.open("rb") as handle:
                resp = self._http_client.post(
                    "/files/attach",
                    data={"page_path": page_key},
                    files={"files": (filename, handle, "application/octet-stream")},
                )
                if resp.status_code == 401 and self._auth_prompt:
                    if self._auth_prompt():
                        try:
                            handle.seek(0)
                        except OSError:
                            pass
                        resp = self._http_client.post(
                            "/files/attach",
                            data={"page_path": page_key},
                            files={"files": (filename, handle, "application/octet-stream")},
                        )
                resp.raise_for_status()
            return True
        except httpx.HTTPError:
            return False
        except OSError:
            return False

    def _cache_remote_bytes(self, raw_path: str, payload: bytes) -> None:
        if not self._remote_cache_root:
            return
        virtual_path = self._virtual_image_path(raw_path)
        if not virtual_path:
            return
        cache_path = (self._remote_cache_root / "attachments" / virtual_path.lstrip("/")).resolve()
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_bytes(payload)
        except OSError:
            return
    
    
    # (Removed old _copy_link_to_location; newer implementation exists later in file)

    def evaluate_math_at_cursor(self) -> bool:
        """Calculate in one undo step, preserving the expression's formatting."""
        if self._dialog_block_input:
            return False
        if self._read_only_mode or self.isReadOnly():
            self._status_message("Editing is disabled; math was not inserted.")
            return False
        cursor = QTextCursor(self.textCursor())
        selected = cursor.hasSelection()
        multiline = selected and any(separator in cursor.selectedText() for separator in ("\n", "\u2029"))
        if multiline:
            # Sum whole source lines. A selection ending at the next line's
            # start does not include that next line.
            start = self.document().findBlock(cursor.selectionStart()).position()
            last = self.document().findBlock(cursor.selectionEnd() - 1)
            cursor.setPosition(start)
            cursor.setPosition(last.position() + last.length() - 1, QTextCursor.KeepAnchor)
        elif not selected:
            cursor.movePosition(QTextCursor.StartOfBlock)
            cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            if is_total_line(cursor.selectedText()):
                multiline = True
                first = cursor.block()
                previous = first.previous()
                count = 0
                while previous.isValid() and previous.text().strip():
                    if is_total_line(previous.text()) or self._block_is_heading_text(previous.text()):
                        break
                    first = previous
                    count += 1
                    if count > 500:
                        self._status_message("Math: Select at most 500 math lines.", 5000)
                        return False
                    previous = previous.previous()
                end = cursor.selectionEnd()
                cursor.setPosition(first.position())
                cursor.setPosition(end, QTextCursor.KeepAnchor)
        text = cursor.selectedText()
        try:
            calculated = calculate_note_sum(text) if multiline else calculate_note_text(text, markdown_line=not selected)
        except MathError as exc:
            self._status_message(f"Math: {exc}", 5000)
            return False
        if calculated == text:
            self._status_message("Math answer is already up to date.")
            return True
        common = 0
        for before, after in zip(text, calculated):
            if before != after:
                break
            common += 1
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        # QTextCursor positions count UTF-16 code units, rather than Python chars.
        offset = len(text[:common].encode("utf-16-le")) // 2
        cursor.setPosition(start + offset)
        cursor.setPosition(end, QTextCursor.KeepAnchor)
        cursor.beginEditBlock()
        cursor.insertText(calculated[common:])
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        self.ensureCursorVisible()
        return True

    def style_operations(self) -> list[tuple[str, QKeySequence, Callable[[], None], str]]:
        """Return available inline style operations and their handlers."""
        return [
            ("Bold", QKeySequence("Ctrl+B"), self._toggle_bold, "Toggle bold (**text**)"),
            ("Italic", QKeySequence("Ctrl+I"), self._toggle_italic, "Toggle italic (*text*)"),
            ("Strikethrough", QKeySequence("Ctrl+K"), self._toggle_strikethrough, "Toggle strikethrough (~~text~~)"),
            ("Highlight", QKeySequence("Ctrl+U"), self._toggle_highlight, "Toggle highlight (==text==)"),
            ("Verbatim", QKeySequence("Ctrl+T"), self._toggle_verbatim, "Wrap selection in backticks"),
            ("Heading 1", QKeySequence("Ctrl+1"), lambda *_args: self._apply_heading_level(1), "Convert line to H1 (#)"),
            ("Heading 2", QKeySequence("Ctrl+2"), lambda *_args: self._apply_heading_level(2), "Convert line to H2 (##)"),
            ("Heading 3", QKeySequence("Ctrl+3"), lambda *_args: self._apply_heading_level(3), "Convert line to H3 (###)"),
            ("Heading 4", QKeySequence("Ctrl+4"), lambda *_args: self._apply_heading_level(4), "Convert line to H4 (####)"),
            ("Heading 5", QKeySequence("Ctrl+5"), lambda *_args: self._apply_heading_level(5), "Convert line to H5 (#####)"),
            ("Remove Heading", QKeySequence("Ctrl+7"), self._remove_heading, "Strip heading markers on this line"),
            ("Bullet List", QKeySequence(), lambda *_args: self._apply_list_style("bullet"), "Turn selection into bullet list"),
            ("Dash List", QKeySequence(), lambda *_args: self._apply_list_style("dash"), "Turn selection into dash list"),
            ("Checkbox List", QKeySequence(), lambda *_args: self._apply_list_style("task"), "Turn selection into checkbox list"),
            ("Clear List", QKeySequence(), lambda *_args: self._apply_list_style("clear"), "Remove list markers from selection"),
            ("Blockquote", QKeySequence(), self._apply_blockquote_style, "Prefix selection with > blockquote"),
            ("Clear Formatting", QKeySequence("Ctrl+9"), self._clear_inline_formatting, "Restore selection to plain text"),
        ]

    def _blocks_for_cursor(self, cursor: QTextCursor) -> list:
        """Return the blocks touched by the provided cursor selection."""
        if not cursor.hasSelection():
            block = cursor.block()
            return [block] if block.isValid() else []
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        doc = self.document()
        start_block = doc.findBlock(start)
        end_block = doc.findBlock(max(start, end - 1))
        if not start_block.isValid() or not end_block.isValid():
            return []
        blocks = []
        block = start_block
        while block.isValid():
            blocks.append(block)
            if block == end_block:
                break
            block = block.next()
        return blocks

    def _block_is_heading_text(self, text: str) -> bool:
        stripped = text.lstrip(" \t")
        if not stripped:
            return False
        if heading_level_from_char(stripped[0]):
            return True
        return bool(HEADING_MARK_PATTERN.match(text))

    def _selection_contains_heading(self, cursor: QTextCursor) -> bool:
        """Return True when any touched block is a heading line."""
        for block in self._blocks_for_cursor(cursor):
            if block.isValid() and self._block_is_heading_text(block.text()):
                return True
        return False

    def _selection_contains_rendered_link(self, cursor: QTextCursor) -> bool:
        """Return True when the selection overlaps any rendered link."""
        if not cursor.hasSelection():
            return False
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        if end <= start:
            return False
        for match in WIKI_LINK_DISPLAY_PATTERN.finditer(self.toPlainText()):
            if end <= match.start() or start >= match.end():
                continue
            return True
        return False

    def _selection_covers_full_blocks(self, cursor: QTextCursor, blocks: list) -> bool:
        """Return True when the selection spans complete block text for all touched blocks."""
        if not cursor.hasSelection() or not blocks:
            return False
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        first_block = blocks[0]
        last_block = blocks[-1]
        expected_start = first_block.position()
        expected_end = last_block.position() + len(last_block.text())
        if len(blocks) == 1 and start == expected_start and LINK_SENTINEL in first_block.text():
            return True
        return start == expected_start and max(expected_start, expected_end - 1) <= end <= expected_end

    def _storage_links_to_plain_text(self, text: str) -> str:
        """Replace stored links with their visible text."""
        if not text:
            return ""

        def _wiki_repl(match: re.Match[str]) -> str:
            link = (match.group("link") or "").strip()
            label = (match.group("label") or "").strip()
            return label or link

        text = WIKI_LINK_STORAGE_PATTERN.sub(_wiki_repl, text)
        text = re.sub(
            r"(?<!!)\[(?P<label>(?:\\.|[^\]\\])*)\]\((?P<link>[^)]+)\)",
            lambda m: (m.group("label") or "").strip() or (m.group("link") or "").strip(),
            text,
        )
        return text

    def _strip_inline_markdown_wrappers(self, text: str) -> str:
        """Remove common inline markdown markers while preserving visible text."""
        if not text:
            return ""
        cleaned = text
        patterns = [
            (r"\*\*\*(.+?)\*\*\*", r"\1"),
            (r"\*\*(.+?)\*\*", r"\1"),
            (r"(?<!\*)\*(.+?)\*(?!\*)", r"\1"),
            (r"~~(.+?)~~", r"\1"),
            (r"==(.+?)==", r"\1"),
            (r"`(.+?)`", r"\1"),
        ]
        changed = True
        while changed:
            changed = False
            for pattern, replacement in patterns:
                updated = re.sub(pattern, replacement, cleaned, flags=re.DOTALL)
                if updated != cleaned:
                    cleaned = updated
                    changed = True
        return cleaned

    def _plain_text_from_storage(self, text: str) -> str:
        """Return visible plain text from markdown storage text."""
        cleaned = self._storage_links_to_plain_text(text)
        cleaned = self._strip_inline_markdown_wrappers(cleaned)
        return cleaned

    def _transform_markdown_selection_text(
        self, text: str, prefix: str, suffix: str, *, protected_lines: set[int] | None = None
    ) -> str:
        """Toggle inline wrappers without changing Markdown block structure."""
        prefix_len = len(prefix)
        suffix_len = len(suffix)
        lines = text.split("\n")

        def split_block_prefix(line: str) -> tuple[str, str]:
            # Inline emphasis must begin after indentation and structural
            # markers.  Otherwise an indented italic line such as
            # ``*    text*`` is validly interpreted as a Markdown bullet.
            match = re.match(
                r"^(?P<block>\s*(?:(?:>\s*)+)?"
                r"(?:(?:[-+*]|\d+[.)])\s+(?:\[[ xX]\]\s*)?)?)"
                r"(?P<body>.*)$",
                line,
            )
            if not match:
                return "", line
            return match.group("block"), match.group("body")

        # Structural rows and rendered links have their own display treatment.
        # Keep them intact without vetoing formatting elsewhere in a selection.
        protected: list[bool] = []
        in_fence = False
        fence_marker = ""
        for index, line in enumerate(lines):
            stripped = line.lstrip()
            fence = re.match(r"(`{3,}|~{3,})", stripped)
            is_protected = in_fence or bool(fence) or index in (protected_lines or ())
            if fence:
                marker = fence.group(1)
                if not in_fence:
                    in_fence = True
                    fence_marker = marker
                elif marker[0] == fence_marker[0] and len(marker) >= len(fence_marker):
                    in_fence = False
            is_protected = is_protected or bool(
                re.match(r"#{1,6}(?:\s|$)", stripped)
                or re.fullmatch(r"(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})", stripped)
                or WIKI_LINK_STORAGE_PATTERN.search(line)
            )
            protected.append(is_protected)
        parts = [split_block_prefix(line) for line in lines]

        def body_wrapped(body: str) -> bool:
            return (
                len(body) >= prefix_len + suffix_len
                and body.startswith(prefix)
                and body.endswith(suffix)
            )

        meaningful_bodies = [
            body for (_block, body), keep in zip(parts, protected)
            if body.strip() and not keep
        ]
        all_wrapped = bool(meaningful_bodies) and all(
            body_wrapped(body) for body in meaningful_bodies
        )
        transformed: list[str] = []
        for (block, body), keep in zip(parts, protected):
            if keep or not body.strip():
                transformed.append(block + body)
            elif all_wrapped and body_wrapped(body):
                transformed.append(block + body[prefix_len : len(body) - suffix_len])
            else:
                transformed.append(f"{block}{prefix}{body}{suffix}")
        return "\n".join(transformed)

    def _toggle_markdown_format(self, prefix: str, suffix: str = None) -> None:
        """Toggle markdown formatting around selected text or word at cursor.
        
        Args:
            prefix: The markdown prefix (e.g., '**' for bold)
            suffix: The markdown suffix (defaults to prefix if None)
        """
        if suffix is None:
            suffix = prefix
        
        cursor = self.textCursor()
        
        # If no selection, select the word under cursor
        if not cursor.hasSelection():
            cursor.select(QTextCursor.WordUnderCursor)
        
        selected_text = cursor.selectedText()
        if not selected_text:
            return
        adjusted_cursor = self._expanded_selection_for_overlapping_links(cursor)
        blocks = self._blocks_for_cursor(adjusted_cursor)
        if len(blocks) == 1 and self._selection_contains_heading(adjusted_cursor):
            return
        if len(blocks) == 1 and self._selection_contains_rendered_link(adjusted_cursor):
            return
        full_block_selection = self._selection_covers_full_blocks(adjusted_cursor, blocks)
        if full_block_selection:
            markdown_lines = self.to_markdown().replace("\r\n", "\n").split("\n")
            selected_storage = "\n".join(
                markdown_lines[block.blockNumber()]
                if block.blockNumber() < len(markdown_lines)
                else self._from_display(block.text())
                for block in blocks
            )
        else:
            selected_display = adjusted_cursor.selectedText().replace("\u2029", "\n")
            selected_storage = self._from_display(selected_display)
        if not selected_storage:
            return
        protected_lines = {
            index for index, block in enumerate(blocks)
            if self._block_is_heading_text(block.text())
            or WIKI_LINK_DISPLAY_PATTERN.search(block.text())
        }
        new_storage = self._transform_markdown_selection_text(
            selected_storage, prefix, suffix, protected_lines=protected_lines
        )
        new_display = self._to_display(new_storage)
        if full_block_selection:
            replace_start = blocks[0].position()
            last_block = blocks[-1]
            replace_end = last_block.position() + last_block.length() - 1
            replace_cursor = QTextCursor(self.document())
            replace_cursor.setPosition(replace_start)
            replace_cursor.setPosition(replace_end, QTextCursor.KeepAnchor)
            start = replace_start
        else:
            replace_cursor = adjusted_cursor
            start = adjusted_cursor.selectionStart()
        removed_length = replace_cursor.selectionEnd() - replace_cursor.selectionStart()
        # Replacing several blocks invalidates their QTextLayouts. Keep native
        # painting, cursor geometry callbacks, and display normalization out of
        # the edit until both the replacement and its selection are complete.
        self._push_paint_block()
        cursor_blocked = self._cursor_events_blocked
        enforcing = self._enforce_display_guard
        self._cursor_events_blocked = True
        self._enforce_display_guard = True
        try:
            replace_cursor.beginEditBlock()
            try:
                replace_cursor.insertText(new_display)
                # QTextCursor positions are UTF-16 offsets, not Python lengths.
                end = replace_cursor.position()
                new_cursor = QTextCursor(self.document())
                new_cursor.setPosition(start)
                new_cursor.setPosition(end, QTextCursor.KeepAnchor)
                for block in self._blocks_for_cursor(new_cursor):
                    self._refresh_hanging_indent(block, block.text())
            finally:
                replace_cursor.endEditBlock()
            self.setTextCursor(new_cursor)
        finally:
            self._cursor_events_blocked = cursor_blocked
            self._enforce_display_guard = enforcing
            token = self.current_load_token()
            self._post_load_repaint_token = -1
            self._arm_post_load_paint_guard(token)
            self._pop_paint_block()
            self._queue_post_load_repaint(token)
        # Document-derived scans were suppressed during the transaction.
        self._last_block_count = self.document().blockCount()
        self._on_document_contents_change(start, removed_length, end - start)
        self._emit_cursor()
        self._maybe_update_vi_cursor()

    def _toggle_bold(self) -> None:
        """Toggle bold formatting (**text**)."""
        self._toggle_markdown_format('**')
    
    def _toggle_italic(self) -> None:
        """Toggle italic formatting (*text*)."""
        self._toggle_markdown_format('*')
    
    def _toggle_strikethrough(self) -> None:
        """Toggle strikethrough formatting (~~text~~)."""
        self._toggle_markdown_format('~~')
    
    def _toggle_highlight(self) -> None:
        """Toggle highlight formatting (==text==)."""
        self._toggle_markdown_format('==')

    def _toggle_verbatim(self) -> None:
        """Wrap selection in backticks for inline code."""
        self._toggle_markdown_format('`')

    def _strip_heading(self, text: str) -> tuple[str, str]:
        """Return (indent, content) without any heading markers/sentinels."""
        stripped = text.lstrip(" \t")
        indent = text[: len(text) - len(stripped)]
        if not stripped:
            return indent, ""
        level = heading_level_from_char(stripped[0])
        if level:
            return indent, stripped[1:].lstrip()
        if stripped.startswith("#"):
            hashes = len(stripped) - len(stripped.lstrip("#"))
            return indent, stripped[hashes:].lstrip()
        return indent, stripped

    def _apply_heading_level(self, level: int) -> None:
        """Set current line to heading level (1-5)."""
        level = max(1, min(level, HEADING_MAX_LEVEL))
        cursor = self.textCursor()
        block = cursor.block()
        if not block.isValid():
            return
        storage_text = self._from_display(block.text())
        indent, content = self._strip_heading(storage_text)
        content = self._plain_text_from_storage(content)
        sentinel = heading_sentinel(level)
        new_line = f"{indent}{sentinel}{content}"
        cursor.beginEditBlock()
        line_cursor = QTextCursor(block)
        line_cursor.select(QTextCursor.LineUnderCursor)
        line_cursor.insertText(new_line)
        new_pos = block.position() + len(indent) + len(sentinel)
        cursor.setPosition(min(new_pos, block.position() + len(new_line)))
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        self._pending_heading_block_num = None
        self._pending_heading_level = None
        self._schedule_heading_outline()

    def _remove_heading(self) -> None:
        """Remove heading markers from the current line."""
        cursor = self.textCursor()
        block = cursor.block()
        if not block.isValid():
            return
        text = block.text()
        indent, content = self._strip_heading(text)
        new_line = indent + content
        cursor.beginEditBlock()
        line_cursor = QTextCursor(block)
        line_cursor.select(QTextCursor.LineUnderCursor)
        line_cursor.insertText(new_line)
        cursor.setPosition(block.position() + len(indent))
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        self._pending_heading_block_num = None
        self._pending_heading_level = None
        self._schedule_heading_outline()

    def _prepare_heading_edit_on_input(self, cursor: QTextCursor) -> bool:
        """Switch rendered heading sentinel to markdown form for stable in-line editing."""
        block = cursor.block()
        if not block.isValid():
            return False
        text = block.text()
        stripped = text.lstrip(" \t")
        if not stripped:
            return False
        indent = text[: len(text) - len(stripped)]
        level = heading_level_from_char(stripped[0])
        if not level:
            return False
        post_sentinel = stripped[1:]
        space_count = len(post_sentinel) - len(post_sentinel.lstrip())
        content = post_sentinel.lstrip()
        marker = "#" * level
        new_line = f"{indent}{marker} {content}"
        if new_line == text:
            return False

        line_start = block.position()
        old_content_start = len(indent) + 1 + space_count
        new_content_start = len(indent) + len(marker) + 1

        def _adjust_rel(rel: int) -> int:
            if rel <= len(indent):
                return rel
            if rel <= old_content_start:
                return new_content_start
            return new_content_start + (rel - old_content_start)

        if cursor.hasSelection():
            sel_start = cursor.selectionStart()
            sel_end = cursor.selectionEnd()
            rel_start = max(0, sel_start - line_start)
            rel_end = max(0, sel_end - line_start)
            new_rel_start = _adjust_rel(rel_start)
            new_rel_end = _adjust_rel(rel_end)
        else:
            rel_pos = max(0, cursor.position() - line_start)
            new_rel_pos = _adjust_rel(rel_pos)

        cursor.beginEditBlock()
        line_cursor = QTextCursor(block)
        line_cursor.select(QTextCursor.LineUnderCursor)
        line_cursor.insertText(new_line)
        new_block = self.document().findBlock(line_start)
        new_len = max(0, new_block.length() - 1)
        new_cursor = self.textCursor()
        if cursor.hasSelection():
            new_abs_start = line_start + min(new_rel_start, new_len)
            new_abs_end = line_start + min(new_rel_end, new_len)
            new_cursor.setPosition(new_abs_start)
            new_cursor.setPosition(new_abs_end, QTextCursor.KeepAnchor)
        else:
            new_abs = line_start + min(new_rel_pos, new_len)
            new_cursor.setPosition(new_abs)
        self.setTextCursor(new_cursor)
        self._pending_heading_block_num = new_block.blockNumber()
        self._pending_heading_level = level
        cursor.endEditBlock()
        self._schedule_heading_outline()
        return True

    def _selected_blocks(self) -> list:
        """Return all blocks touched by the selection (or current line)."""
        cursor = self.textCursor()
        if not cursor.hasSelection():
            block = cursor.block()
            return [block] if block.isValid() else []
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        doc = self.document()
        start_block = doc.findBlock(start)
        end_block = doc.findBlock(max(start, end - 1))
        if not start_block.isValid() or not end_block.isValid():
            return []
        blocks = []
        block = start_block
        while block.isValid():
            blocks.append(block)
            if block == end_block:
                break
            block = block.next()
        return blocks

    def _split_list_content(self, text: str) -> tuple[str, str]:
        """Return indent and content stripped of list markers."""
        indent = text[: len(text) - len(text.lstrip(" \t"))]
        kind, _, remainder = self._list_line_info(text)
        content = remainder
        if kind == "bullet":
            if content.startswith(("• ", "* ")):
                content = content[2:]
        elif kind == "dash":
            if content.startswith("- "):
                content = content[2:]
        elif kind == "task":
            if content.startswith(("☐ ", "☑ ")):
                content = content[2:]
            else:
                m = re.match(r"[-*]\s*\[[ xX]\]\s*(.*)", content)
                if m:
                    content = m.group(1)
        content = content.lstrip()
        return indent, content

    def _apply_list_style(self, list_type: str) -> None:
        """Apply list style to selection: bullet, dash, task, or clear."""
        blocks = self._selected_blocks()
        if not blocks:
            return
        cursor = self.textCursor()
        first_pos = blocks[0].position()
        last_block = blocks[-1]
        cursor.beginEditBlock()
        for block in blocks:
            text = block.text()
            indent, content = self._split_list_content(text)
            if list_type == "clear":
                new_line = indent + content
            elif list_type == "bullet":
                new_line = f"{indent}• {content}"
            elif list_type == "dash":
                new_line = f"{indent}- {content}"
            else:
                new_line = f"{indent}☐ {content}"
            line_cursor = QTextCursor(block)
            line_cursor.select(QTextCursor.LineUnderCursor)
            line_cursor.insertText(new_line)
            self._refresh_hanging_indent(block, new_line)
        cursor.endEditBlock()
        end_pos = last_block.position() + max(0, last_block.length() - 1)
        new_cursor = self.textCursor()
        new_cursor.setPosition(first_pos)
        new_cursor.setPosition(end_pos, QTextCursor.KeepAnchor)
        self.setTextCursor(new_cursor)
        self._schedule_heading_outline()

    def _apply_blockquote_style(self) -> None:
        """Apply blockquote style to the selected lines."""
        blocks = self._selected_blocks()
        if not blocks:
            return
        cursor = self.textCursor()
        first_pos = blocks[0].position()
        last_block = blocks[-1]
        cursor.beginEditBlock()
        for block in blocks:
            text = block.text()
            indent = text[: len(text) - len(text.lstrip(" \t"))]
            content = text[len(indent):]
            if content.startswith(">"):
                new_line = indent + content
            else:
                new_line = f"{indent}> {content}" if content else f"{indent}>"
            line_cursor = QTextCursor(block)
            line_cursor.select(QTextCursor.LineUnderCursor)
            line_cursor.insertText(new_line)
        cursor.endEditBlock()
        end_pos = last_block.position() + max(0, last_block.length() - 1)
        new_cursor = self.textCursor()
        new_cursor.setPosition(first_pos)
        new_cursor.setPosition(end_pos, QTextCursor.KeepAnchor)
        self.setTextCursor(new_cursor)
        self._schedule_heading_outline()

    def _strip_task_tags(self, text: str) -> str:
        """Remove @tags from the given text."""
        cleaned = TASK_TAG_RE.sub(" ", text)
        return re.sub(r"\s{2,}", " ", cleaned).strip()

    def _strip_task_metadata(self, text: str) -> str:
        """Remove task-only tags, priority markers, and start/due dates."""
        cleaned = TASK_TAG_RE.sub(" ", text)
        cleaned = TASK_PRIORITY_RE.sub(" ", cleaned)
        cleaned = TASK_DATE_RE.sub(" ", cleaned)
        return re.sub(r"\s{2,}", " ", cleaned).strip()

    def remove_task_indicators(self) -> bool:
        """Turn task lines at the cursor or in the selection into plain dash items."""
        cursor = QTextCursor(self.textCursor())
        blocks = self._selected_blocks() if cursor.hasSelection() else [cursor.block()]
        tasks = [
            (block, *self._is_task_line(block.text()))
            for block in blocks
            if block.isValid() and self._is_task_line(block.text())[0]
        ]
        if not tasks:
            self._status_message("Cursor or selection contains no tasks.")
            return False

        first_pos = tasks[0][0].position()
        last_block = tasks[-1][0]
        cursor.beginEditBlock()
        for block, _is_task, indent, _state, content in tasks:
            new_line = f"{indent}- {self._strip_task_metadata(content)}"
            line_cursor = QTextCursor(block)
            line_cursor.select(QTextCursor.LineUnderCursor)
            line_cursor.insertText(new_line)
            self._refresh_hanging_indent(block, new_line)
        cursor.endEditBlock()
        if cursor.hasSelection():
            selected = self.textCursor()
            selected.setPosition(first_pos)
            selected.setPosition(
                last_block.position() + max(0, last_block.length() - 1),
                QTextCursor.KeepAnchor,
            )
            self.setTextCursor(selected)
        else:
            cursor.setPosition(
                first_pos + min(
                    cursor.position() - first_pos,
                    max(0, last_block.length() - 1),
                )
            )
            self.setTextCursor(cursor)
        self._hide_task_hover_edit_button()
        self._schedule_heading_outline()
        count = len(tasks)
        self._status_message(
            f"Removed task indicators from {count} task{'s' if count != 1 else ''}."
        )
        return True

    def _vi_remove_task_indicators_at_cursor(self) -> bool:
        return self.remove_task_indicators()

    def _apply_escape_selection_transform(self) -> bool:
        """Apply Esc behavior for a selection in vi mode."""
        blocks = self._selected_blocks()
        if not blocks:
            return False
        cursor = self.textCursor()
        first_pos = blocks[0].position()
        last_block = blocks[-1]
        has_task = False
        has_bullet = False
        has_dash = False
        has_heading = False
        for block in blocks:
            text = block.text()
            kind, _, _ = self._list_line_info(text)
            if kind == "task":
                has_task = True
            elif kind == "bullet":
                has_bullet = True
            elif kind == "dash":
                has_dash = True
            if self._block_is_heading_text(text):
                has_heading = True
        if not (has_task or has_bullet or has_dash or has_heading):
            return False

        if has_task:
            target = "bullet"
            strip_tags = True
        elif has_heading:
            target = "heading_clear"
            strip_tags = False
        else:
            target = "clear"
            strip_tags = False

        changed = False
        cursor.beginEditBlock()
        for block in blocks:
            text = block.text()
            if target == "heading_clear":
                storage_text = self._from_display(text)
                indent, content = self._strip_heading(storage_text)
                content = self._plain_text_from_storage(content)
                new_line = indent + content
            else:
                indent, content = self._split_list_content(text)
                if strip_tags:
                    content = self._strip_task_tags(content)
                if target == "bullet":
                    new_line = f"{indent}• {content}" if content else f"{indent}• "
                else:
                    new_line = indent + content
            line_cursor = QTextCursor(block)
            line_cursor.select(QTextCursor.LineUnderCursor)
            line_cursor.insertText(new_line)
            changed = True
        cursor.endEditBlock()
        if not changed:
            return False
        end_pos = last_block.position() + max(0, last_block.length() - 1)
        new_cursor = self.textCursor()
        new_cursor.setPosition(first_pos)
        new_cursor.setPosition(end_pos, QTextCursor.KeepAnchor)
        self.setTextCursor(new_cursor)
        self._schedule_heading_outline()
        return True

    def _clear_inline_formatting(self) -> None:
        """Remove common markdown markers from the selection."""
        cursor = self.textCursor()
        if not cursor.hasSelection():
            cursor.select(QTextCursor.WordUnderCursor)
        if not cursor.hasSelection():
            return
        text = cursor.selectedText().replace("\u2029", "\n")
        # Strip common wrappers
        patterns = [
            (r"\*\*\*(.+?)\*\*\*", r"\1"),
            (r"\*\*(.+?)\*\*", r"\1"),
            (r"\*(.+?)\*", r"\1"),
            (r"~~(.+?)~~", r"\1"),
            (r"==(.+?)==", r"\1"),
            (r"`(.+?)`", r"\1"),
        ]
        for pat, repl in patterns:
            text = re.sub(pat, repl, text, flags=re.DOTALL)
        cursor.beginEditBlock()
        cursor.insertText(text)
        cursor.endEditBlock()
        self.setTextCursor(cursor)

    def focusOutEvent(self, event):  # type: ignore[override]
        super().focusOutEvent(event)
        if self._suppress_focus_lost_once or self._focus_lost_suppression_depth > 0:
            self._suppress_focus_lost_once = False
            return
        self.focusLost.emit()

    def push_focus_lost_suppression(self) -> None:
        self._focus_lost_suppression_depth += 1

    def pop_focus_lost_suppression(self) -> None:
        self._focus_lost_suppression_depth = max(0, self._focus_lost_suppression_depth - 1)

    def _handle_read_only_keypress(self, event: QKeyEvent) -> bool:
        """Allow navigation/copy but block mutations when read-only."""
        mods = event.modifiers() & ~Qt.KeypadModifier
        key = event.key()
        # Allow common non-mutating shortcuts (copy/find/select-all)
        for seq in (
            QKeySequence.Copy,
            QKeySequence.Find,
            QKeySequence.FindNext,
            QKeySequence.FindPrevious,
            QKeySequence.SelectAll,
        ):
            if event.matches(seq):
                super().keyPressEvent(event)
                return True
        # Let vi navigation continue to work; editing commands are guarded inside handler
        if self._vi_feature_enabled and self._handle_vi_keypress(event):
            return True
        # An otherwise-unused Escape is handled by keyPressEvent so the host
        # window can return focus to navigation even when the vault is read-only.
        if key == Qt.Key_Escape:
            return False
        nav_keys = {
            Qt.Key_Left,
            Qt.Key_Right,
            Qt.Key_Up,
            Qt.Key_Down,
            Qt.Key_Home,
            Qt.Key_End,
            Qt.Key_PageUp,
            Qt.Key_PageDown,
        }
        if key in nav_keys or (mods & Qt.ShiftModifier and key in nav_keys):
            if key in (Qt.Key_Up, Qt.Key_Down):
                self._move_cursor_vertically(
                    QTextCursor.Up if key == Qt.Key_Up else QTextCursor.Down,
                    select=bool(mods & Qt.ShiftModifier),
                )
                return True
            super().keyPressEvent(event)
            return True
        if key in (Qt.Key_Return, Qt.Key_Enter):
            cursor = self.textCursor()
            if self._is_cursor_at_link_activation_point(cursor):
                link = self._link_under_cursor(cursor)
                if link and self._page_navigation_enabled:
                    self._activate_link(link)
            return True
        # Allow other modifier combos (e.g., Ctrl+something) to propagate for non-editing shortcuts
        if mods & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            super().keyPressEvent(event)
            return True
        # Swallow everything else (typing) to keep buffer unchanged
        if event.text():
            self._status_message("Vault is read-only; editing is disabled.")
        return True

    def keyPressEvent(self, event):  # type: ignore[override]
        if PERFORMANCE_LOGGING_ENABLED and not event.isAutoRepeat():
            self._pending_keystroke_paint = (
                time.perf_counter(),
                int(event.key()),
                int(self.document().revision()),
            )
        if self._dialog_block_input:
            event.ignore()
            return
        navigation_modifiers = event.modifiers() & ~Qt.KeypadModifier
        if (
            navigation_modifiers == Qt.AltModifier
            and event.key() in (Qt.Key_Left, Qt.Key_Right)
        ):
            # On macOS, Option+Arrow is also a native QTextEdit word-navigation
            # binding. Handle page history before Qt can move the caret. This is
            # intentionally uniform across normal, insert, and vi navigation modes.
            self._trigger_history_navigation(event.key())
            event.accept()
            return
        if (
            navigation_modifiers == (Qt.ControlModifier | Qt.AltModifier)
            and event.key() == Qt.Key_R
        ):
            if self._read_only_mode:
                self._status_message("Vault is read-only; editing is disabled.")
            else:
                self.remove_task_indicators()
            event.accept()
            return
        if (event.key() in (Qt.Key_Return, Qt.Key_Enter)
                and navigation_modifiers == Qt.NoModifier
                and self._image_enter_activation_enabled
                and self._open_cursor_image()):
            event.accept()
            return
        if self._read_only_mode:
            if self._handle_read_only_keypress(event):
                return
        if self._task_tag_suggest_active and self._task_tag_suggest_overlay.isVisible():
            mods = event.modifiers() & ~Qt.KeypadModifier
            if event.key() == Qt.Key_Escape:
                self._close_task_tag_suggest()
                event.accept()
                return
            if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab) and not mods:
                tag = self._task_tag_suggest_overlay.current_tag()
                if tag:
                    self._insert_task_tag(tag)
                else:
                    token = (self._task_tag_suggest_overlay.search_text() or "").strip()
                    if token:
                        self._insert_task_tag(token)
                    else:
                        self._close_task_tag_suggest()
                event.accept()
                return
            if event.key() in (Qt.Key_Up, Qt.Key_Down) and not mods:
                delta = -1 if event.key() == Qt.Key_Up else 1
                self._task_tag_suggest_overlay.move_selection(delta)
                event.accept()
                return
            if is_vi_navigation_chord(mods) and event.key() in (Qt.Key_J, Qt.Key_K):
                delta = 1 if event.key() == Qt.Key_J else -1
                self._task_tag_suggest_overlay.move_selection(delta)
                event.accept()
                return
        if self._tag_suggest_active and self._tag_suggest_overlay.isVisible():
            mods = event.modifiers() & ~Qt.KeypadModifier
            if event.key() == Qt.Key_Escape:
                self._close_tag_suggest()
                event.accept()
                return
            if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab) and not mods:
                tag = self._tag_suggest_overlay.current_tag()
                if tag:
                    self._insert_suggested_tag(tag)
                else:
                    token = (self._tag_suggest_overlay.search_text() or "").strip()
                    if token:
                        self._insert_suggested_tag(token)
                    else:
                        self._close_tag_suggest()
                event.accept()
                return
            if event.key() in (Qt.Key_Up, Qt.Key_Down) and not mods:
                delta = -1 if event.key() == Qt.Key_Up else 1
                self._tag_suggest_overlay.move_selection(delta)
                event.accept()
                return
            if is_vi_navigation_chord(mods) and event.key() in (Qt.Key_J, Qt.Key_K):
                delta = 1 if event.key() == Qt.Key_J else -1
                self._tag_suggest_overlay.move_selection(delta)
                event.accept()
                return
        if self._vi_feature_enabled:
            mods = event.modifiers() & ~Qt.KeypadModifier
            if mods == Qt.AltModifier:
                key = event.key()
                if key == Qt.Key_B:
                    self._request_link_relations_popup()
                    event.accept()
                    return
                if key == Qt.Key_H:
                    self._trigger_history_navigation(Qt.Key_Left)
                    event.accept()
                    return
                if key == Qt.Key_L:
                    self._trigger_history_navigation(Qt.Key_Right)
                    event.accept()
                    return
                if key == Qt.Key_J:
                    self._trigger_history_navigation(Qt.Key_Down)
                    event.accept()
                    return
                if key == Qt.Key_K:
                    self._trigger_history_navigation(Qt.Key_Up)
                    event.accept()
                    return
        # Reserve Ctrl+\ and Ctrl+Backslash for application shortcuts (task panel focus)
        if event.modifiers() == Qt.ControlModifier and event.key() in (Qt.Key_Backslash, 0x5C):
            event.ignore()
            return
        if event.modifiers() == Qt.AltModifier and event.key() == Qt.Key_B:
            if self._request_link_relations_popup():
                event.accept()
                return
        # Non-vi shortcut for heading picker (same popup vi mode uses for `t`)
        if event.modifiers() == (Qt.ControlModifier | Qt.AltModifier) and event.key() == Qt.Key_T:
            cursor_rect = self.cursorRect()
            viewport = self.viewport()
            prefer_above = False
            try:
                prefer_above = cursor_rect.center().y() > (viewport.height() // 2)
            except Exception:
                prefer_above = False
            global_point = viewport.mapToGlobal(cursor_rect.bottomLeft())
            self.headingPickerRequested.emit(global_point, prefer_above)
            event.accept()
            return
        if event.modifiers() == (Qt.ControlModifier | Qt.AltModifier) and event.key() == Qt.Key_V:
            if not self._page_navigation_enabled:
                event.accept()
                return
            cursor_rect = self.cursorRect()
            viewport = self.viewport()
            prefer_above = False
            try:
                prefer_above = cursor_rect.center().y() > (viewport.height() // 2)
            except Exception:
                prefer_above = False
            global_point = viewport.mapToGlobal(cursor_rect.bottomLeft())
            self.vaultPickerRequested.emit(global_point, prefer_above)
            event.accept()
            return
        # Universal task-editor shortcut. A bare `e` is reserved for vi navigation
        # mode because it would interfere with normal typing outside vi mode.
        if event.modifiers() == (Qt.ControlModifier | Qt.AltModifier) and event.key() == Qt.Key_E:
            self._request_task_edit_at_cursor()
            event.accept()
            return
        # Markdown formatting shortcuts and undo/redo (Ctrl+Z/Ctrl+Y)
        if event.modifiers() == Qt.ControlModifier:
            if event.key() == Qt.Key_B:
                self._toggle_bold()
                event.accept()
                return
            elif event.key() == Qt.Key_I:
                self._toggle_italic()
                event.accept()
                return
            elif event.key() == Qt.Key_K:
                self._toggle_strikethrough()
                event.accept()
                return
            elif event.key() == Qt.Key_U:
                self._toggle_highlight()
                event.accept()
                return
            elif event.key() == Qt.Key_T:
                self._toggle_verbatim()
                event.accept()
                return
            elif event.key() in (Qt.Key_1, Qt.Key_2, Qt.Key_3, Qt.Key_4, Qt.Key_5):
                self._apply_heading_level(event.key() - Qt.Key_0)
                event.accept()
                return
            elif event.key() == Qt.Key_7:
                self._remove_heading()
                event.accept()
                return
            elif event.key() == Qt.Key_9:
                self._clear_inline_formatting()
                event.accept()
                return
            elif event.key() == Qt.Key_Z:
                self._undo_or_status()
                event.accept()
                return
            elif event.key() == Qt.Key_Y:
                self._redo_or_status()
                event.accept()
                return
        if self._vi_feature_enabled and self._handle_vi_keypress(event):
            event.accept()
            return

        if is_vi_navigation_chord(event.modifiers() & ~Qt.KeypadModifier):
            if event.key() == Qt.Key_K:
                self._vi_page_up()
                event.accept()
                return
            if event.key() == Qt.Key_J:
                self._vi_page_down()
                event.accept()
                return
        # Check for meaningful modifiers (ignore KeypadModifier which Qt may add on some platforms)
        # This is used throughout the keyPressEvent for cross-platform compatibility
        meaningful_modifiers = event.modifiers() & ~Qt.KeypadModifier
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and meaningful_modifiers == Qt.ControlModifier:
            vi_insert = self._vi_feature_enabled and self._vi_insert_mode
            if vi_insert and self._page_navigation_enabled:
                link = self._link_under_cursor(self.textCursor())
                if link and self._page_navigation_enabled:
                    self._activate_link(link)
                    event.accept()
                    return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not meaningful_modifiers:
            cursor = self.textCursor()
            vi_insert = self._vi_feature_enabled and self._vi_insert_mode
            # Non-vi: Enter on a link should activate it immediately.
            if not vi_insert:
                link = self._link_under_cursor(cursor)
                if link and self._page_navigation_enabled:
                    self._activate_link(link)
                    event.accept()
                    return
            # Vi insert: keep link intact by moving past sentinels before newline handling.
            if vi_insert or not self._page_navigation_enabled:
                self._move_cursor_to_link_end_on_enter(cursor)

        # Bullet/task mode key handling
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()
        is_bullet, indent, content = self._is_bullet_line(text)
        is_dash, dash_indent, dash_content = self._is_dash_line(text)
        is_task, task_indent, task_state, task_content = self._is_task_line(text)
        if not (meaningful_modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)) and (
            event.text() or event.key() in (Qt.Key_Backspace, Qt.Key_Delete)
        ):
            if event.key() not in (Qt.Key_Return, Qt.Key_Enter) and not cursor.hasSelection():
                self._prepare_heading_edit_on_input(cursor)
        # Ctrl+E: edit link under cursor
        if event.key() == Qt.Key_E and event.modifiers() == Qt.ControlModifier:
            self._edit_link_at_cursor(cursor)
            event.accept()
            return
        # If the user just completed an HR line, refresh the display immediately.
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not meaningful_modifiers:
            line_text = block.text().strip()
            if line_text in ("---", "***", "___"):
                QTimer.singleShot(0, self._refresh_hr_selections)
        # Tab: indent current line or selection
        if event.key() == Qt.Key_Tab and not meaningful_modifiers:
            if cursor.hasSelection() and self._apply_indent_to_selection(dedent=False):
                event.accept()
                return
            if is_bullet and self._handle_bullet_indent():
                event.accept()
                return
            if is_dash and self._handle_dash_indent():
                event.accept()
                return
            if is_task and self._handle_task_indent(task_indent):
                event.accept()
                return
        # Shift-Tab / Ctrl+Shift+Tab: dedent
        if event.key() == Qt.Key_Backtab and not (meaningful_modifiers & ~(Qt.ControlModifier | Qt.ShiftModifier)):
            if cursor.hasSelection() and self._apply_indent_to_selection(dedent=True):
                event.accept()
                return
            if meaningful_modifiers & Qt.ControlModifier:
                # Ctrl+Shift+Tab without a selection is reserved for navigation elsewhere
                pass
            else:
                if is_bullet and self._handle_bullet_dedent():
                    event.accept()
                    return
                if is_dash and self._handle_dash_dedent():
                    event.accept()
                    return
                if is_task and self._handle_task_dedent(task_indent):
                    event.accept()
                    return
                if self._handle_generic_dedent():
                    event.accept()
                    return
        # Enter: continue bullet or terminate if empty
        if is_bullet and event.key() in (Qt.Key_Return, Qt.Key_Enter) and not meaningful_modifiers:
            if self._handle_bullet_enter():
                event.accept()
                return
        # Enter: continue dash list or terminate if empty
        if is_dash and event.key() in (Qt.Key_Return, Qt.Key_Enter) and not meaningful_modifiers:
            if self._handle_dash_enter():
                event.accept()
                return
        # Enter: continue task checkbox lines
        if is_task and event.key() in (Qt.Key_Return, Qt.Key_Enter) and not meaningful_modifiers:
            vi_insert = self._vi_feature_enabled and self._vi_insert_mode
            # In non-vi or vi navigation mode, Enter on a link should activate it.
            if not vi_insert:
                link = self._link_under_cursor(cursor)
                if link and self._page_navigation_enabled:
                    self._activate_link(link)
                    event.accept()
                    return
            if self._handle_task_enter(task_indent, task_content):
                event.accept()
                return
        # Backspace on an empty task line should remove the checkbox marker.
        if is_task and event.key() == Qt.Key_Backspace and not meaningful_modifiers:
            if self._handle_task_backspace(task_indent, task_content):
                event.accept()
                return
        # Esc: vi-mode exit or terminate bullet mode when vi is disabled
        if event.key() == Qt.Key_Escape:
            if self._handle_vi_escape():
                event.accept()
                return
            if self.textCursor().hasSelection() and not self._read_only_mode:
                if self._apply_escape_selection_transform():
                    event.accept()
                    return
            if self._handle_escape_clear_empty_line():
                event.accept()
                return
            self._move_to_line_start_on_escape()
            self.navigationEscapePressed.emit()
            event.accept()
            return
        # ...existing code...
        # When at end-of-buffer, Down should still scroll the viewport
        if event.key() == Qt.Key_Down and not meaningful_modifiers:
            if self.textCursor().atEnd():
                self._scroll_one_line_down()
                event.accept()
                return
        if (
            event.key() in (Qt.Key_Up, Qt.Key_Down)
            and not (meaningful_modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier))
        ):
            self._move_cursor_vertically(
                QTextCursor.Up if event.key() == Qt.Key_Up else QTextCursor.Down,
                select=bool(meaningful_modifiers & Qt.ShiftModifier),
            )
            event.accept()
            return
        # Handle Left/Right arrow keys for proper link boundary navigation
        if event.key() in (Qt.Key_Left, Qt.Key_Right) and not meaningful_modifiers:
            if self._handle_link_boundary_navigation(event.key()):
                event.accept()
                return
        
        # Protect link sentinels from deletion
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace) and not meaningful_modifiers:
            if self._protect_sentinel_deletion(event.key()):
                event.accept()
                return
        
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not meaningful_modifiers:
            cursor = self.textCursor()
            vi_insert = self._vi_feature_enabled and self._vi_insert_mode
            # In non-vi or vi navigation mode, Enter on a link should activate it.
            if not vi_insert:
                link = self._link_under_cursor(cursor)
                if link and self._page_navigation_enabled:
                    self._activate_link(link)
                    return
            # In vi insert mode, Enter should insert a newline without activating links.
            # Handle bullet list continuation (non-bullet lines)
            if self._handle_bullet_enter():
                event.accept()
                return
            # Handle dash list continuation (non-dash lines)
            if self._handle_dash_enter():
                event.accept()
                return
            # For non-bullets: carry over leading indentation on new line
            if self._handle_enter_indent_same_level():
                event.accept()
                return
        # ...existing code...
        super().keyPressEvent(event)

    def _vi_page_up(self):
        # Simulate PageUp: move cursor up by visible lines
        lines = max(1, self.viewport().height() // self.fontMetrics().lineSpacing())
        self._move_cursor_vertically(QTextCursor.Up, count=lines)

    def _vi_page_down(self):
        # Simulate PageDown: move cursor down by visible lines
        lines = max(1, self.viewport().height() // self.fontMetrics().lineSpacing())
        self._move_cursor_vertically(QTextCursor.Down, count=lines)

    def keyReleaseEvent(self, event):  # type: ignore[override]
        super().keyReleaseEvent(event)
        # Phase 3: +CamelCase auto-conversion removed - use // and /ai triggers instead
        if event.key() == Qt.Key_Space and not (event.modifiers() & ~Qt.KeypadModifier):
            # Only trigger in insert mode (or when vi mode is disabled)
            if not self._vi_feature_enabled or self._vi_insert_mode:
                # Prevent duplicate processing
                if not self._processing_inline_trigger:
                    self._check_inline_link_trigger()
            self._maybe_trigger_task_tag_suggest()
            self._maybe_trigger_tag_suggest()
        
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            block = self.textCursor().block().previous()
            if block.isValid():
                self._finalize_heading_block(block)

    def _maybe_trigger_tag_suggest(self) -> None:
        if not config.has_active_vault():
            return
        cursor = self.textCursor()
        block = cursor.block()
        if not block.isValid():
            return
        text = block.text()
        col = cursor.positionInBlock()
        if col < 3 or text[col - 3:col] != "/# ":
            return
        if col > 3 and not text[col - 4].isspace():
            return
        is_task, *_ = self._is_task_line(text)
        if is_task:
            return
        trigger_pos = cursor.position() - 3
        self._open_tag_suggest(trigger_pos, cursor.position())

    def _available_page_tags(self) -> list[str]:
        try:
            rows = config.fetch_tag_summary()
        except Exception:
            rows = []
        tags = [tag for tag, _ in rows]
        return tags

    def _open_tag_suggest(self, trigger_pos: int, end_pos: int) -> None:
        tags = self._available_page_tags()
        if not tags:
            return
        cursor_rect = self.cursorRect()
        anchor = self.mapToGlobal(cursor_rect.bottomRight())
        self._tag_suggest_trigger_pos = trigger_pos
        self._tag_suggest_end_pos = end_pos
        self._tag_suggest_active = True
        self._tag_suggest_overlay.open(tags, anchor=anchor)
        self._update_tag_suggest()

    def _update_tag_suggest(self) -> None:
        if not self._tag_suggest_active or not self._tag_suggest_overlay.isVisible():
            return
        if not self._tag_suggest_trigger_valid():
            self._close_tag_suggest()
            return

    def _maybe_close_tag_suggest(self) -> None:
        if not self._tag_suggest_active:
            return
        if not self._tag_suggest_trigger_valid():
            self._close_tag_suggest()

    def _tag_suggest_trigger_valid(self) -> bool:
        if self._tag_suggest_trigger_pos is None:
            return False
        doc = self.document()
        if self._tag_suggest_trigger_pos + 3 > doc.characterCount():
            return False
        cursor = QTextCursor(doc)
        cursor.setPosition(self._tag_suggest_trigger_pos)
        cursor.setPosition(self._tag_suggest_trigger_pos + 3, QTextCursor.KeepAnchor)
        return cursor.selectedText() == "/# "

    def _insert_suggested_tag(self, tag: str) -> None:
        if self._tag_suggest_trigger_pos is None:
            return
        tag = tag.lstrip("#").strip()
        if not tag:
            self._close_tag_suggest()
            return
        was_known = tag in self._available_page_tags()
        cursor = self.textCursor()
        end_pos = self._tag_suggest_end_pos or cursor.position()
        cursor.beginEditBlock()
        cursor.setPosition(self._tag_suggest_trigger_pos)
        cursor.setPosition(end_pos, QTextCursor.KeepAnchor)
        cursor.insertText(f"#{tag} ")
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        self._tag_suggest_overlay.add_tag(tag)
        if not was_known and self._current_path and not self._read_only_mode:
            try:
                indexer.index_page(self._current_path, self.to_markdown())
            except Exception:
                pass
            self.pageTagInserted.emit(tag)
        self._close_tag_suggest()

    def _clear_tag_suggest_state(self) -> None:
        self._tag_suggest_trigger_pos = None
        self._tag_suggest_end_pos = None
        self._tag_suggest_active = False

    def _close_tag_suggest(self) -> None:
        if self._tag_suggest_overlay.isVisible():
            self._tag_suggest_overlay.hide()
        else:
            self._clear_tag_suggest_state()

    def _maybe_trigger_task_tag_suggest(self) -> None:
        if not config.has_active_vault():
            return
        cursor = self.textCursor()
        block = cursor.block()
        if not block.isValid():
            return
        text = block.text()
        col = cursor.positionInBlock()
        if col < 3 or text[col - 3:col] != "/@ ":
            return
        if col > 3 and not text[col - 4].isspace():
            return
        is_task, *_ = self._is_task_line(text)
        if not is_task:
            return
        trigger_pos = cursor.position() - 3
        self._open_task_tag_suggest(trigger_pos, cursor.position())

    def _available_task_tags(self) -> list[str]:
        try:
            rows = config.fetch_task_tags()
        except Exception:
            rows = []
        tags = [tag for tag, _ in rows]
        return tags

    def _open_task_tag_suggest(self, trigger_pos: int, end_pos: int) -> None:
        tags = self._available_task_tags()
        if not tags:
            return
        cursor_rect = self.cursorRect()
        anchor = self.mapToGlobal(cursor_rect.bottomRight())
        self._task_tag_suggest_trigger_pos = trigger_pos
        self._task_tag_suggest_end_pos = end_pos
        self._task_tag_suggest_active = True
        self._task_tag_suggest_overlay.open(tags, anchor=anchor)
        self._update_task_tag_suggest()

    def _update_task_tag_suggest(self) -> None:
        if not self._task_tag_suggest_active or not self._task_tag_suggest_overlay.isVisible():
            return
        if not self._task_tag_suggest_trigger_valid():
            self._close_task_tag_suggest()

    def _maybe_close_task_tag_suggest(self) -> None:
        if not self._task_tag_suggest_active:
            return
        if not self._task_tag_suggest_trigger_valid():
            self._close_task_tag_suggest()

    def _task_tag_suggest_trigger_valid(self) -> bool:
        if self._task_tag_suggest_trigger_pos is None:
            return False
        doc = self.document()
        if self._task_tag_suggest_trigger_pos + 3 > doc.characterCount():
            return False
        cursor = QTextCursor(doc)
        cursor.setPosition(self._task_tag_suggest_trigger_pos)
        cursor.setPosition(self._task_tag_suggest_trigger_pos + 3, QTextCursor.KeepAnchor)
        return cursor.selectedText() == "/@ "

    def _insert_task_tag(self, tag: str) -> None:
        if self._task_tag_suggest_trigger_pos is None:
            return
        tag = tag.lstrip("@").strip()
        if not tag:
            self._close_task_tag_suggest()
            return
        cursor = self.textCursor()
        end_pos = self._task_tag_suggest_end_pos or cursor.position()
        cursor.beginEditBlock()
        cursor.setPosition(self._task_tag_suggest_trigger_pos)
        cursor.setPosition(end_pos, QTextCursor.KeepAnchor)
        cursor.insertText(f"@{tag} ")
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        self._task_tag_suggest_overlay.add_tag(tag)
        if self._current_path and not self._read_only_mode:
            try:
                indexer.index_page(self._current_path, self.to_markdown())
            except Exception:
                pass
        self._close_task_tag_suggest()

    def _clear_task_tag_suggest_state(self) -> None:
        self._task_tag_suggest_trigger_pos = None
        self._task_tag_suggest_end_pos = None
        self._task_tag_suggest_active = False

    def _close_task_tag_suggest(self) -> None:
        if self._task_tag_suggest_overlay.isVisible():
            self._task_tag_suggest_overlay.hide()
        else:
            self._clear_task_tag_suggest_state()

    def createStandardContextMenu(self, *args, **kwargs):  # type: ignore[override]
        menu = super().createStandardContextMenu(*args, **kwargs)
        self._add_copy_plain_action(menu)
        self._add_paste_image_action(menu)
        if self._current_path and not self.property("folderNavigatorMarkdown"):
            from .page_location_dialog import add_where_am_i_action
            add_where_am_i_action(menu, self)
        try:
            apply_menu_theme(menu, self)
        except Exception:
            pass
        return menu

    def _add_move_page_action(self, menu: QMenu) -> Optional[QAction]:
        """Expose the host page-move workflow directly in editor context menus."""
        if not self._move_page_callback or not self._current_path:
            return None
        action = menu.addAction("Move Page…")
        action.triggered.connect(self._move_page_callback)
        return action

    def _add_move_text_action(self, menu: QMenu) -> Optional[QAction]:
        """Expose Move Text directly when the editor has a selection."""
        if not self.textCursor().hasSelection():
            return None
        action = menu.addAction("Move Text…")
        action.triggered.connect(self._move_text_via_jump_dialog)
        return action

    def _add_direct_move_actions(self, menu: QMenu) -> bool:
        move_text = self._add_move_text_action(menu)
        move_page = self._add_move_page_action(menu)
        return move_text is not None or move_page is not None

    def _add_task_actions_menu(self, menu: QMenu, cursor: QTextCursor, anchor) -> None:
        provider = getattr(self, "task_context_menu_provider", None)
        if self.isReadOnly() or not provider or not self._is_task_line(cursor.block().text())[0]:
            return
        task_menu = provider(cursor.blockNumber(), anchor)
        if task_menu is not None:
            task_menu.setTitle("Task actions")
            menu.addMenu(task_menu)

    def contextMenuEvent(self, event):  # type: ignore[override]
        self._last_context_menu_global_pos = event.globalPos()
        if self._context_menu_selection:
            try:
                sel_start, sel_end = self._context_menu_selection
                restore = QTextCursor(self.document())
                restore.setPosition(sel_start)
                restore.setPosition(sel_end, QTextCursor.MoveMode.KeepAnchor)
                self.setTextCursor(restore)
            except Exception:
                pass
        if _DETAILED_LOGGING:
            print(
                f"[AI Menu Debug] contextMenuEvent path={self._current_path!r} "
                f"ai_actions_enabled={self._ai_actions_enabled} "
                f"ai_chat_available={self._ai_chat_available} "
                f"text_len={len(self.toPlainText())}"
            )

        click_cursor = self.cursorForPosition(event.pos())
        heading_text = self._heading_text_for_cursor(click_cursor)
        heading_action = None
        if heading_text:
            heading_action = QAction("Copy link to clipboard", self)
            heading_action.setEnabled(bool(self._current_path))
            heading_action.triggered.connect(
                lambda checked=False, text=heading_text: self._copy_link_to_location(
                    link_text=None,
                    anchor_text=text,
                )
            )

        image_hit = self._image_at_position(event.pos())
        if image_hit:
            _, fmt = image_hit
            image_name = fmt.name()
            menu = QMenu(self)
            apply_menu_theme(menu, self)
            # Nav arrows first
            nav_action = self._build_nav_context_row(menu)
            if nav_action:
                menu.addAction(nav_action)
                menu.addSeparator()
            # Then copy/paste actions
            self._add_copy_actions_header(menu)
            self._add_cut_action(menu)
            self._add_paste_action_header(menu)
            # Then image-specific actions
            self._add_ai_actions_entry(menu, as_submenu=True)
            self._add_view_mode_actions(menu)
            if self._add_direct_move_actions(menu):
                menu.addSeparator()
            for width in MARKDOWN_IMAGE_WIDTH_OPTIONS:
                action = menu.addAction(f"{width}px")
                action.triggered.connect(
                    lambda checked=False, w=width, name=image_name: self._resize_image_by_name(name, w)
                )
            menu.addSeparator()
            reset_action = menu.addAction("Original Size")
            reset_action.triggered.connect(
                lambda checked=False, name=image_name: self._resize_image_by_name(name, None)
            )
            menu.addSeparator()
            custom_action = menu.addAction("Custom…")
            custom_action.triggered.connect(
                lambda checked=False, name=image_name: self._prompt_image_width_by_name(name)
            )
            menu.addSeparator()
            ocr_action = menu.addAction("OCR Text Extract...")
            ocr_action.triggered.connect(
                lambda checked=False, image_pos=image_hit[0].position(): self.request_inline_image_ocr_at_position(image_pos)
            )
            self._add_task_actions_menu(menu, click_cursor, event.globalPos())
            self._suppress_focus_lost_once = True
            menu.exec(event.globalPos())
            self._suppress_focus_lost_once = False
            self._context_menu_selection = None
            return

        md_link = self._markdown_link_at_cursor(click_cursor)
        plain_link = self._link_under_cursor(click_cursor)
        if md_link or plain_link:
            menu = QMenu(self)
            apply_menu_theme(menu, self)
            # Nav arrows first
            nav_action = self._build_nav_context_row(menu)
            if nav_action:
                menu.addAction(nav_action)
                menu.addSeparator()
            # Then copy/paste actions
            self._add_copy_actions_header(menu)
            self._add_cut_action(menu)
            self._add_paste_action_header(menu)
            # Then link-specific actions
            link_for_copy = md_link[3] if md_link else plain_link
            copy_action = menu.addAction("Copy Link Target")
            copy_action.setShortcut(QKeySequence("Ctrl+Shift+L"))
            copy_action.triggered.connect(lambda: self._copy_link_to_location(link_for_copy))
            menu.addSeparator()
            if heading_action:
                menu.addAction(heading_action)
            self._add_ai_actions_entry(menu, as_submenu=True)
            self._add_view_mode_actions(menu)
            if self._add_direct_move_actions(menu):
                menu.addSeparator()

            base_menu = self.createStandardContextMenu()
            try:
                self._install_copy_actions(base_menu)
            except Exception:
                pass
            edit_sub = menu.addMenu("Edit")
            for act in base_menu.actions():
                if act.objectName() in ("whereAmIAction", "pasteImageAction"):
                    continue
                edit_sub.addAction(act)
            insert_link_action = menu.addAction("Insert Link…")
            insert_link_action.triggered.connect(self._request_insert_link)
            insert_date_action = menu.addAction("Insert Date…")
            insert_date_action.triggered.connect(self._request_insert_date)

            link_sub = menu.addMenu("Link")
            edit_action = link_sub.addAction("Edit Link…")
            edit_action.triggered.connect(lambda: self._edit_link_at_cursor(click_cursor))
            remove_action = link_sub.addAction("Remove Link")
            remove_action.triggered.connect(lambda: self._remove_link_at_cursor(click_cursor))
            link_sub.addSeparator()
            copy_action = link_sub.addAction("Copy Link Target")
            copy_action.setShortcut(QKeySequence("Ctrl+Shift+L"))
            copy_action.triggered.connect(lambda: self._copy_link_to_location(link_for_copy))

            if self._current_path:
                page_sub = menu.addMenu("Page")
                copy_page_action = page_sub.addAction("Copy link to this Page")
                copy_page_action.triggered.connect(
                    lambda: self._copy_link_to_location(link_text=None, anchor_text=None)
                )
                print_page_action = page_sub.addAction("Print Page…")
                print_page_action.triggered.connect(
                    lambda: self.printPageRequested.emit(self._current_path or "")
                )
                if not self._remote_mode:
                    edit_src_action = page_sub.addAction("Edit Page Source")
                    edit_src_action.triggered.connect(
                        lambda: self.editPageSourceRequested.emit(self._current_path or "")
                    )
                    open_loc_action = page_sub.addAction("Open Page Location")
                    open_loc_action.triggered.connect(
                        lambda: self.openFileLocationRequested.emit(self._current_path or "")
                    )
                open_popup_action = page_sub.addAction("Open Page in New Editor")
                open_popup_action.setEnabled(bool(self._open_in_window_callback))
                if self._open_in_window_callback:
                    open_popup_action.triggered.connect(
                        lambda checked=False, target=link_for_copy: self._open_page_in_new_editor(target)
                    )
                delete_page_action = page_sub.addAction("Delete Page")
                delete_page_action.triggered.connect(
                    lambda pos=event.globalPos(): self.deletePageRequested.emit(pos)
                )

                nav_sub = menu.addMenu("Navigate")
                filter_action = nav_sub.addAction("Filter Nav From Here")
                filter_action.setEnabled(bool(self._filter_nav_callback))
                if self._filter_nav_callback:
                    filter_action.triggered.connect(
                        lambda: self._filter_nav_callback(self._current_path or "")
                    )
                locate_tree_action = nav_sub.addAction("Locate in Page Tree")
                locate_tree_action.triggered.connect(
                    lambda: self.locateInNavigatorRequested.emit(self._current_path or "")
                )
                backlinks_action = nav_sub.addAction("Link Graph / Navigator")
                backlinks_action.triggered.connect(
                    lambda: self.backlinksRequested.emit(self._current_path or "")
                )
                terminal_action = nav_sub.addAction("Open Terminal Here")
                terminal_action.triggered.connect(self._open_terminal_here)

            self._add_task_actions_menu(menu, click_cursor, event.globalPos())
            self._suppress_focus_lost_once = True
            menu.exec(event.globalPos())
            self._suppress_focus_lost_once = False
            self._context_menu_selection = None
            return

        if self._current_path:
            base_menu = self.createStandardContextMenu()
            try:
                self._install_copy_actions(base_menu)
            except Exception:
                pass
            menu = QMenu(self)
            apply_menu_theme(menu, self)
            # Nav arrows first
            nav_action = self._build_nav_context_row(menu)
            if nav_action:
                menu.addAction(nav_action)
                menu.addSeparator()
            # Then copy/paste actions
            self._add_copy_actions_header(menu)
            self._add_cut_action(menu)
            self._add_paste_action_header(menu)
            if heading_action:
                menu.addAction(heading_action)
            self._add_ai_actions_entry(menu, as_submenu=True)
            self._add_view_mode_actions(menu)
            if self._add_direct_move_actions(menu):
                menu.addSeparator()

            edit_sub = menu.addMenu("Edit")
            for act in base_menu.actions():
                if act.objectName() in ("whereAmIAction", "pasteImageAction"):
                    continue
                edit_sub.addAction(act)
            insert_link_action = menu.addAction("Insert Link…")
            insert_link_action.triggered.connect(self._request_insert_link)
            insert_date_action = menu.addAction("Insert Date…")
            insert_date_action.triggered.connect(self._request_insert_date)

            page_sub = menu.addMenu("Page")
            new_page_action = page_sub.addAction("New Page...")
            new_page_action.triggered.connect(self._request_new_page)
            page_sub.addSeparator()
            copy_page_action = page_sub.addAction("Copy link to this Page")
            copy_page_action.triggered.connect(
                lambda: self._copy_link_to_location(link_text=None, anchor_text=None)
            )
            print_page_action = page_sub.addAction("Print Page…")
            print_page_action.triggered.connect(
                lambda: self.printPageRequested.emit(self._current_path or "")
            )
            if not self._remote_mode:
                edit_src_action = page_sub.addAction("Edit Page Source")
                edit_src_action.triggered.connect(
                    lambda: self.editPageSourceRequested.emit(self._current_path or "")
                )
                open_loc_action = page_sub.addAction("Open Page Location")
                open_loc_action.triggered.connect(
                    lambda: self.openFileLocationRequested.emit(self._current_path or "")
                )
            open_popup_action = page_sub.addAction("Open Page in New Editor")
            open_popup_action.setEnabled(bool(self._open_in_window_callback))
            if self._open_in_window_callback:
                open_popup_action.triggered.connect(self._open_page_in_new_editor)
            delete_page_action = page_sub.addAction("Delete Page")
            delete_page_action.triggered.connect(lambda pos=event.globalPos(): self.deletePageRequested.emit(pos))

            nav_sub = menu.addMenu("Navigate")
            filter_action = nav_sub.addAction("Filter Nav From Here")
            filter_action.setEnabled(bool(self._filter_nav_callback))
            if self._filter_nav_callback:
                filter_action.triggered.connect(lambda: self._filter_nav_callback(self._current_path or ""))
            locate_tree_action = nav_sub.addAction("Locate in Page Tree")
            locate_tree_action.triggered.connect(
                lambda: self.locateInNavigatorRequested.emit(self._current_path or "")
            )
            backlinks_action = nav_sub.addAction("Link Graph / Navigator")
            backlinks_action.triggered.connect(lambda: self.backlinksRequested.emit(self._current_path or ""))
            terminal_action = nav_sub.addAction("Open Terminal Here")
            terminal_action.triggered.connect(self._open_terminal_here)

            self._add_task_actions_menu(menu, click_cursor, event.globalPos())
            self._suppress_focus_lost_once = True
            menu.exec(event.globalPos())
            self._suppress_focus_lost_once = False
            self._context_menu_selection = None
            return
       
        self._context_menu_selection = None
        super().contextMenuEvent(event)

    def _add_copy_actions_header(self, menu: QMenu) -> None:
        if not menu:
            return
        cursor = self.textCursor()
        if not cursor.hasSelection():
            return
        copy_action, md_action = self._build_copy_actions(menu)
        menu.addAction(copy_action)
        menu.addAction(md_action)
        self._add_copy_plain_action(menu)
        menu.addSeparator()

    def _add_cut_action(self, menu: QMenu) -> None:
        if not menu:
            return
        cursor = self.textCursor()
        if not cursor.hasSelection():
            return
        cut_action = QAction("Cut", menu)
        cut_action.setShortcut(QKeySequence.Cut)
        cut_action.triggered.connect(self.cut)
        menu.addAction(cut_action)
        menu.addSeparator()

    def _add_paste_action_header(self, menu: QMenu) -> None:
        if not menu:
            return
        self._add_paste_image_action(menu)
        cursor = self.textCursor()
        if cursor.hasSelection():
            return
        
        # Check if clipboard has content
        if not self.canPaste():
            return
        
        # Check if clipboard has HTML
        clipboard = QGuiApplication.clipboard()
        mime_data = clipboard.mimeData()
        has_html = mime_data and mime_data.hasHtml()
        
        if has_html:
            # Show both plain text and regular paste options
            paste_plain_action = QAction("Paste as Plain Text", menu)
            paste_plain_action.setShortcut(QKeySequence.Paste)
            paste_plain_action.triggered.connect(lambda: self._paste_as_plain_text())
            menu.addAction(paste_plain_action)
            
            paste_action = QAction("Paste", menu)
            paste_action.triggered.connect(self.paste)
            menu.addAction(paste_action)
        else:
            # Just show regular paste
            paste_action = QAction("Paste", menu)
            paste_action.setShortcut(QKeySequence.Paste)
            paste_action.triggered.connect(self.paste)
            menu.addAction(paste_action)
        
        menu.addSeparator()

    def _paste_as_plain_text(self) -> None:
        """Paste only plain text from clipboard, ignoring HTML formatting."""
        clipboard = QGuiApplication.clipboard()
        mime_data = clipboard.mimeData()
        if mime_data and mime_data.hasText():
            plain_text = mime_data.text()
            # Create a clean mime data with only plain text
            clean_mime = QMimeData()
            clean_mime.setText(plain_text)
            self.insertFromMimeData(clean_mime)

    def _build_nav_context_row(self, menu: QMenu) -> Optional[QWidgetAction]:
        window = self.window()
        if not window:
            return None
        icon_loader = getattr(window, "_load_icon", None)
        asset_finder = getattr(window, "_find_asset", None)
        if not callable(icon_loader) or not callable(asset_finder):
            return None
        icon_color_getter = getattr(window, "_main_icon_color", None)
        if callable(icon_color_getter):
            icon_color = icon_color_getter()
        else:
            palette = QApplication.palette()
            icon_color = QColor(0, 0, 0) if palette.color(QPalette.Window).lightness() > 128 else QColor(255, 255, 255)
        left_icon = icon_loader(asset_finder("left.svg"), icon_color, size=18)
        right_icon = icon_loader(asset_finder("right.svg"), icon_color, size=18)
        up_icon = icon_loader(asset_finder("up.svg"), icon_color, size=18)
        down_icon = icon_loader(asset_finder("down.svg"), icon_color, size=18)
        if not any((left_icon, right_icon, up_icon, down_icon)):
            return None
        from .navigation_context_menu import build_navigation_context_row
        return build_navigation_context_row(menu, [
            (left_icon, "Back", getattr(window, "_navigate_history_back", None)),
            (right_icon, "Forward", getattr(window, "_navigate_history_forward", None)),
            (up_icon, "Up", getattr(window, "_navigate_hierarchy_up", None)),
            (down_icon, "Down", getattr(window, "_navigate_hierarchy_down", None)),
        ])

    def _request_insert_link(self) -> None:
        window = self.window()
        if window and hasattr(window, "_insert_link"):
            try:
                window._insert_link()
            except Exception:
                pass

    def _request_insert_date(self) -> None:
        window = self.window()
        if window and hasattr(window, "_insert_date"):
            try:
                window._insert_date()
            except Exception:
                pass

    def _request_new_page(self) -> None:
        window = self.window()
        if window and hasattr(window, "_show_new_page_dialog"):
            try:
                window._show_new_page_dialog()
            except Exception:
                pass

    def _open_page_in_new_editor(self, target: Optional[str] = None) -> None:
        """Open a link target, or the current page when invoked away from a link."""
        if self._open_in_window_callback:
            self._open_in_window_callback(target or self._current_path or "")

    def _request_mode_overlay(self, mode: str) -> None:
        window = self.window()
        if window and hasattr(window, "_toggle_mode_overlay"):
            try:
                window._toggle_mode_overlay(mode)
            except Exception:
                pass

    def _request_map_mode(self) -> None:
        window = self.window()
        if window and hasattr(window, "_open_map_panel_window"):
            try:
                window._open_map_panel_window()
            except Exception:
                pass

    def _add_view_mode_actions(self, menu: QMenu) -> None:
        if not menu:
            return
        from .page_location_dialog import add_where_am_i_action
        add_where_am_i_action(menu, self)
        menu.addAction(self.evaluate_math_action)
        view_sub = menu.addMenu("View...")
        if config.load_feature_map_enabled():
            map_action = view_sub.addAction("View in Map Mode")
            map_action.setToolTip("Open in Mindmap mode")
            map_action.triggered.connect(lambda checked=False: self._request_map_mode())
        focus_action = view_sub.addAction("Focus Mode")
        focus_action.setToolTip("Open in Focus Mode")
        focus_action.triggered.connect(lambda checked=False: self._request_mode_overlay("focus"))
        audience_action = view_sub.addAction("Audience Mode")
        audience_action.setToolTip("Open in Audience Mode")
        audience_action.triggered.connect(lambda checked=False: self._request_mode_overlay("audience"))

    def _ai_chat_payload_text(self) -> str:
        cursor = self.textCursor()
        selected = cursor.selection().toPlainText()
        text = selected if selected.strip() else self.toPlainText()
        normalized = text.replace("\u2029", "\n").strip()
        return normalized

    def _sanitize_for_clipboard(self, text: str) -> str:
        """Normalize text for copying to the system clipboard.

        - Replace Unicode paragraph separators with newlines.
        - Remove non-printable control characters except tab/newline/carriage return.
        - Trim trailing/leading whitespace.
        """
        if text is None:
            return ""
        text = text.replace("\u2029", "\n")
        # Remove low-control characters but keep common whitespace (\n,\r,\t)
        text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]+", "", text)
        # Remove BOM, object-replacement, zero-width and bidi control characters,
        # and private-use-area glyphs that can appear as weird symbols when pasted.
        try:
            text = re.sub(
                r"[\u200B-\u200F\u2028\u202A-\u202E\uFEFF\uFFFC\uE000-\uF8FF]",
                "",
                text,
            )
        except Exception:
            pass
        return text.strip()

    def _clipboard_markdown_payload(self) -> str:
        """Read preferred markdown-ish payload from clipboard.

        Priority:
        1) internal StillPoint markdown mime
        2) explicit text/markdown mime
        3) plain text
        """
        try:
            clipboard = QGuiApplication.clipboard()
            mime = clipboard.mimeData()
        except Exception:
            return ""
        if not mime:
            return ""

        if mime.hasFormat("application/x-stillpoint-markdown"):
            try:
                payload = bytes(mime.data("application/x-stillpoint-markdown")).decode("utf-8")
            except Exception:
                payload = ""
            if payload:
                return payload

        if mime.hasFormat("text/markdown"):
            try:
                payload = bytes(mime.data("text/markdown")).decode("utf-8")
            except Exception:
                payload = ""
            if payload:
                return payload

        try:
            return mime.text() or ""
        except Exception:
            return ""

    def _set_clipboard_markdown(
        self,
        markdown_text: str,
        *,
        include_internal_payload: bool,
        include_text_markdown: bool = False,
        html: Optional[str] = None,
    ) -> None:
        """Write markdown payload to clipboard with optional MIME variants."""
        markdown_text = (markdown_text or "").replace(LINK_SENTINEL, "")
        plain_text = self._sanitize_for_clipboard(markdown_text)
        mime_data = QMimeData()
        mime_data.setText(plain_text)
        if html:
            mime_data.setHtml(html)
        if include_text_markdown:
            try:
                mime_data.setData("text/markdown", markdown_text.encode("utf-8"))
            except Exception:
                pass
        if include_internal_payload:
            try:
                mime_data.setData("application/x-stillpoint-markdown", markdown_text.encode("utf-8"))
            except Exception:
                pass
        QApplication.clipboard().setMimeData(mime_data)

    def _selection_storage_markdown(self, cursor: QTextCursor) -> Optional[str]:
        """Return selected content normalized to storage markdown format."""
        if not cursor.hasSelection():
            return None
        blocks = self._blocks_for_cursor(cursor)
        if self._selection_covers_full_blocks(cursor, blocks):
            markdown_lines = self.to_markdown().replace("\r\n", "\n").split("\n")
            selected = "\n".join(
                markdown_lines[block.blockNumber()]
                if block.blockNumber() < len(markdown_lines)
                else self._from_display(block.text())
                for block in blocks
            )
            return selected or None
        adjusted_cursor = self._expanded_selection_for_overlapping_links(cursor)
        selected_link_markdown = self._selected_display_link_markdown(adjusted_cursor)
        if selected_link_markdown:
            return selected_link_markdown
        text = self._vi_selection_as_markdown(adjusted_cursor)
        if text is None:
            text = adjusted_cursor.selection().toPlainText()
        if not text:
            return None
        normalized = text.replace("\u2029", "\n")
        try:
            normalized = self._from_display(normalized)
        except Exception:
            pass
        normalized = normalized.replace(LINK_SENTINEL, "")
        return normalized or None

    def _selection_as_markdown_for_clipboard(self) -> str:
        cursor = self.textCursor()
        text = self._selection_storage_markdown(cursor)
        # Syntax highlighting is not stored in QTextDocument's character
        # formats. Preserve emphasis when only the visible word is selected.
        if text and cursor.hasSelection() and "\n" not in text:
            block = self.document().findBlock(cursor.selectionStart())
            start = cursor.selectionStart() - block.position()
            end = cursor.selectionEnd() - block.position()
            if not re.fullmatch(r"\[[^\]]*\|[^\]]*\]", text):
                for item in block.layout().formats():
                    if item.start <= start and item.start + item.length >= end:
                        fmt = item.format
                        if fmt.fontFixedPitch():
                            fence = "`" * (max((len(value) for value in re.findall(r"`+", text)), default=0) + 1)
                            text = fence + text + fence
                        else:
                            if fmt.fontWeight() >= 600:
                                text = "**" + text + "**"
                            if fmt.fontItalic():
                                text = "*" + text + "*"
                            if fmt.fontStrikeOut():
                                text = "~~" + text + "~~"
                        break
        return text or ""

    def _storage_links_to_markdown_links(self, text: str) -> str:
        """Convert storage links [target|label] to markdown links [label](target)."""
        if not text or "[" not in text or "|" not in text:
            return text

        def _rewrite(match: re.Match[str]) -> str:
            target = (match.group("link") or "").strip()
            if not target:
                return match.group(0)
            label = (match.group("label") or "").strip()
            display = label or target
            return f"[{display}]({target})"

        return WIKI_LINK_STORAGE_PATTERN.sub(_rewrite, text)

    def _selected_display_link_markdown(self, cursor: QTextCursor) -> Optional[str]:
        """Return storage markdown for a selected rendered link label, if selection matches one."""
        if not cursor.hasSelection():
            return None
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        if end <= start:
            return None
        text = self.toPlainText()
        for m in WIKI_LINK_DISPLAY_PATTERN.finditer(text):
            raw_link = m.group("link")
            label = m.group("label")
            link_start = m.start()
            link_end = m.end()
            link_part_start = m.start("link")
            link_part_end = m.end("link")
            label_part_start = m.start("label")
            label_part_end = m.end("label")
            if label:
                visible_start = label_part_start
                visible_end = label_part_end
            else:
                visible_start = link_part_start
                visible_end = link_part_end
                if raw_link.endswith("|") and visible_end > visible_start:
                    visible_end -= 1

            # Match either exact full rendered link selection or exact visible label selection.
            # IMPORTANT: Do not collapse larger selections that merely contain a link.
            is_full_link = start == link_start and end == link_end
            is_visible_only = start == visible_start and end == visible_end
            # Also treat mixed target+label selections confined to one rendered link as a full link copy.
            # This preserves link semantics when users select across hidden+visible portions of a link,
            # but avoids truncating multi-line or multi-paragraph selections that include surrounding text.
            spans_link_and_label = False
            if label:
                overlap_link = start < link_part_end and end > link_part_start
                overlap_label = start < label_part_end and end > label_part_start
                within_link_content = start >= link_part_start and end <= label_part_end
                spans_link_and_label = within_link_content and overlap_link and overlap_label

            if not (is_full_link or is_visible_only or spans_link_and_label):
                continue

            link = raw_link[:-1] if (not label and raw_link.endswith("|")) else raw_link
            return f"[{link}|{label}]"
        return None

    def _expanded_selection_for_overlapping_links(self, cursor: QTextCursor) -> QTextCursor:
        """Expand a surrounding-text selection to include full rendered links it overlaps."""
        if not cursor.hasSelection():
            return QTextCursor(cursor)
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        if end <= start:
            return QTextCursor(cursor)
        text = self.toPlainText()
        adjusted_start = start
        adjusted_end = end
        expanded = False
        for match in WIKI_LINK_DISPLAY_PATTERN.finditer(text):
            raw_link = match.group("link")
            label = match.group("label")
            link_start = match.start()
            link_end = match.end()
            if end <= link_start or start >= link_end:
                continue
            link_part_start = match.start("link")
            link_part_end = match.end("link")
            label_part_start = match.start("label")
            label_part_end = match.end("label")
            if label:
                visible_start = label_part_start
                visible_end = label_part_end
            else:
                visible_start = link_part_start
                visible_end = link_part_end
                if raw_link.endswith("|") and visible_end > visible_start:
                    visible_end -= 1
            if start < visible_start or end > visible_end:
                adjusted_start = min(adjusted_start, link_start)
                adjusted_end = max(adjusted_end, link_end)
                expanded = True
        if not expanded:
            return QTextCursor(cursor)
        adjusted_cursor = QTextCursor(self.document())
        adjusted_cursor.setPosition(adjusted_start)
        adjusted_cursor.setPosition(adjusted_end, QTextCursor.KeepAnchor)
        return adjusted_cursor

    def _copy_selection_to_clipboard(self) -> None:
        if self.textCursor().hasSelection():
            QApplication.clipboard().setMimeData(self.createMimeDataFromSelection())

    def _partial_selection_html(self):
        """Project a partial paragraph's visible syntax formats into rich text.

        QTextDocumentFragment omits QSyntaxHighlighter formats. Copy those
        formats into a temporary document, removing hidden Markdown markers
        only there, so a selection crossing emphasis boundaries stays valid.
        """
        cursor = self.textCursor()
        block = self.document().findBlock(cursor.selectionStart())
        if not cursor.hasSelection() or cursor.selectionEnd() > block.position() + block.length() - 1:
            return None
        if cursor.selectionStart() == block.position() and cursor.selectionEnd() == block.position() + block.length() - 1:
            return None
        formats = block.layout().formats()
        if not formats:
            return None
        fragment = QTextDocument()
        QTextCursor(fragment).insertFragment(cursor.selection())
        removed = []
        for item in formats:
            start = max(cursor.selectionStart(), block.position() + item.start)
            end = min(cursor.selectionEnd(), block.position() + item.start + item.length)
            if end <= start:
                continue
            start, end = start - cursor.selectionStart(), end - cursor.selectionStart()
            if 0 < item.format.fontPointSize() <= 1:
                removed.append((start, end))
            else:
                rich = QTextCursor(fragment)
                rich.setPosition(start)
                rich.setPosition(end, QTextCursor.KeepAnchor)
                rich.mergeCharFormat(item.format)
        for match in WIKI_LINK_DISPLAY_PATTERN.finditer(block.text()):
            group = "label" if match.group("label") else "link"
            start, end = match.span(group)
            if group == "link" and match.group("link").endswith("|"):
                end -= 1
            start = block.position() + len(block.text()[:start].encode("utf-16-le")) // 2
            end = block.position() + len(block.text()[:end].encode("utf-16-le")) // 2
            start, end = max(cursor.selectionStart(), start), min(cursor.selectionEnd(), end)
            if end > start:
                rich = QTextCursor(fragment)
                rich.setPosition(start - cursor.selectionStart())
                rich.setPosition(end - cursor.selectionStart(), QTextCursor.KeepAnchor)
                fmt = QTextCharFormat()
                fmt.setAnchor(True)
                fmt.setAnchorHref(vault_link_href(match.group("link").rstrip("|")))
                rich.mergeCharFormat(fmt)
        for start, end in sorted(removed, reverse=True):
            rich = QTextCursor(fragment)
            rich.setPosition(start)
            rich.setPosition(end, QTextCursor.KeepAnchor)
            rich.removeSelectedText()
        return fragment.toHtml()

    def _selection_clipboard_mime(self, mode="formatted"):
        html = self._partial_selection_html()
        if html is not None:
            return clipboard_from_html(html, mode=mode)
        return clipboard_from_markdown(self._selection_as_markdown_for_clipboard(), mode=mode)

    def createMimeDataFromSelection(self):  # type: ignore[override]
        """Also cover native Qt Copy/Cut actions and selection dragging."""
        return self._selection_clipboard_mime()

    def copy(self) -> None:  # type: ignore[override]
        """Copy clean HTML, readable plain text, and internal Markdown."""
        self._copy_selection_to_clipboard()

    def _copy_selection_as_html(self) -> None:
        """Compatibility entry point for the shared formatted Copy action."""
        self._copy_selection_to_clipboard()

    def _copy_selection_as_plain_text(self):
        if self.textCursor().hasSelection():
            QApplication.clipboard().setMimeData(self._selection_clipboard_mime("plain"))

    def _add_copy_plain_action(self, menu):
        action = menu.addAction("Copy as Plain Text", self._copy_selection_as_plain_text)
        action.setEnabled(self.textCursor().hasSelection())

    def _install_copy_actions(self, menu: QMenu) -> None:
        """Replace the default Copy action with sanitized versions and add 'Copy As Markdown'."""
        if not menu:
            return
        copy_action, md_action = self._build_copy_actions(menu)
        menu.addAction(copy_action)
        menu.addAction(md_action)
        self._add_copy_plain_action(menu)

    def _build_copy_actions(self, parent) -> tuple[QAction, QAction]:
        def do_copy():
            self._copy_selection_to_clipboard()

        def do_copy_md():
            cursor = self.textCursor()
            if cursor.hasSelection():
                txt = self._selection_as_markdown_for_clipboard()
            else:
                txt = self.to_markdown()
            txt = self._storage_links_to_markdown_links(txt)
            self._set_clipboard_markdown(
                txt,
                include_internal_payload=False,
                include_text_markdown=True,
            )

        copy_action = QAction("Copy", parent)
        copy_action.triggered.connect(lambda checked=False: do_copy())
        md_action = QAction("Copy As Markdown", parent)
        md_action.triggered.connect(lambda checked=False: do_copy_md())
        return copy_action, md_action

    def _emit_ai_chat_send(self) -> None:
        payload = self._ai_chat_payload_text()
        if not payload:
            return
        self.aiChatSendRequested.emit(payload)

    def _emit_ai_chat_start(self) -> None:
        if not self._current_path:
            return
        self.aiChatRequested.emit(self._current_path)

    def _emit_ai_chat_focus(self) -> None:
        if not self._current_path:
            return
        self.aiChatPageFocusRequested.emit(self._current_path)

    def _emit_one_shot_selection(self) -> None:
        """Trigger a one-shot prompt using the current selection (or document)."""
        text = self._ai_chat_payload_text()
        if not text:
            return
        self.aiActionRequested.emit("One-Shot Prompt Selection", "", text)

    def _show_ai_action_overlay(
        self,
        *,
        anchor: Optional[QPoint] = None,
        text_override: Optional[str] = None,
        has_chat: Optional[bool] = None,
        chat_active: Optional[bool] = None,
    ) -> None:
        window = self.window()
        if window and hasattr(window, "_show_command_bar"):
            try:
                window._show_command_bar(query="AI / ", ai_text_override=text_override or self._ai_chat_payload_text())
            except Exception:
                pass
        return

    def show_ai_overlay_with_text(
        self, text: str, *, anchor: Optional[QPoint] = None, has_chat: bool = True, chat_active: bool = True
    ) -> None:
        """Expose AI actions via command bar for external callers."""
        window = self.window()
        if window and hasattr(window, "_show_command_bar"):
            try:
                window._show_command_bar(query="AI / ", ai_text_override=text)
                return
            except Exception:
                pass

    def _handle_ai_action_overlay(self, title: str, prompt: str) -> None:
        return

    def _suspend_vi_for_overlay(self) -> None:
        if self._overlay_vi_mode_before is not None:
            return
        self._overlay_vi_mode_before = self._vi_mode_active
        if self._vi_mode_active:
            self.set_vi_mode(False)

    def _restore_vi_after_overlay(self) -> None:
        if self._overlay_vi_mode_before is None:
            return
        self.set_vi_mode(self._overlay_vi_mode_before)
        self._overlay_vi_mode_before = None

    def _add_ai_actions_entry(self, menu: QMenu, *, as_submenu: bool = False) -> None:
        """Insert a single AI Actions entry that opens the AI actions panel.

        `as_submenu` is ignored (kept for call-site compatibility).
        """
        return None
    
    def dragEnterEvent(self, event):  # type: ignore[override]
        """Accept drag events with file URLs."""
        if self._read_only_mode or self.isReadOnly():
            event.ignore()
            return
        mime = event.mimeData()
        print(f"[DragEnter] hasUrls: {mime.hasUrls()}, hasText: {mime.hasText()}")
        # Check for custom stillpoint-path format first (from tree drag)
        if mime.hasFormat("application/x-stillpoint-path"):
            print(f"[DragEnter] Has stillpoint-path format")
            event.acceptProposedAction()
        elif mime.hasUrls():
            print(f"[DragEnter] URLs: {[url.toLocalFile() for url in mime.urls()]}")
            event.acceptProposedAction()
        elif mime.hasText():
            print(f"[DragEnter] Text: {mime.text()}")
            event.acceptProposedAction()
        else:
            print(f"[DragEnter] Formats: {mime.formats()}")
            super().dragEnterEvent(event)
    
    def dragMoveEvent(self, event):  # type: ignore[override]
        """Accept drag move events with file URLs."""
        if self._read_only_mode or self.isReadOnly():
            event.ignore()
            return
        mime = event.mimeData()
        if mime.hasFormat("application/x-stillpoint-path") or mime.hasUrls() or mime.hasText():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)
    
    def dropEvent(self, event):  # type: ignore[override]
        """Handle dropped files - insert as image or file link."""
        if self._read_only_mode or self.isReadOnly():
            event.ignore()
            return
        from pathlib import Path
        
        mime = event.mimeData()
        print(f"[Drop] hasUrls: {mime.hasUrls()}, hasText: {mime.hasText()}")
        print(f"[Drop] Formats: {mime.formats()}")
        print(f"[Drop] Has stillpoint-path: {mime.hasFormat('application/x-stillpoint-path')}")
        label_override: str | None = None
        if mime.hasFormat("application/x-stillpoint-label"):
            try:
                raw_label = mime.data("application/x-stillpoint-label")
                label_override = bytes(raw_label).decode("utf-8").strip()
            except Exception:
                label_override = None
        
        file_path = None
        dropped_path_text: str | None = None
        
        if mime.hasUrls():
            urls = mime.urls()
            print(f"[Drop] URLs: {[url.toLocalFile() for url in urls]}")
            if urls:
                file_path = Path(urls[0].toLocalFile())
        elif mime.hasText():
            # Try to parse text as file path
            text = mime.text().strip()
            print(f"[Drop] Text: {text}")
            dropped_path_text = text
            if text.startswith('file://'):
                file_path = Path(text[7:])
            else:
                file_path = Path(text)
        # Tree drop to create vault link (use custom mime to avoid clobbering file drops)
        if mime.hasFormat("application/x-stillpoint-path"):
            try:
                raw = mime.data("application/x-stillpoint-path")
                dropped_path_text = bytes(raw).decode("utf-8")
            except Exception:
                dropped_path_text = None
        if dropped_path_text and dropped_path_text.startswith("/"):
            try:
                from .path_utils import path_to_colon, ensure_root_colon_link
            except Exception:
                return super().dropEvent(event)

            # Always insert as a colon-style link to keep undo intact and avoid mangled labels.
            colon = path_to_colon(dropped_path_text) or dropped_path_text
            link_target = ensure_root_colon_link(colon)
            label = label_override or Path(dropped_path_text).stem or link_target

            cursor = self.cursorForPosition(event.pos())
            self.setTextCursor(cursor)
            self.insert_link(link_target, label)
            event.acceptProposedAction()
            return
        
        if file_path and file_path.exists() and file_path.is_file():
            print(f"[Drop] Processing file: {file_path}")
            if self._remote_mode:
                upload_name = self._unique_remote_name(file_path.name)
                if file_path.suffix.lower() in ['.png', '.jpg', '.jpeg', '.gif', '.bmp', '.svg']:
                    payload = file_path.read_bytes()
                    if self._upload_remote_bytes(upload_name, payload):
                        self._cache_remote_bytes(upload_name, payload)
                        self._insert_image_from_path(upload_name, alt=Path(upload_name).stem)
                        event.acceptProposedAction()
                        if not dropped_path_text:
                            self.attachmentDropped.emit(upload_name)
                        return
                else:
                    if self._upload_remote_file(upload_name, file_path):
                        cursor = self.cursorForPosition(event.pos())
                        self.setTextCursor(cursor)
                        link_text = f"[{upload_name}](./{upload_name})"
                        cursor.insertText(link_text)
                        event.acceptProposedAction()
                        if not dropped_path_text:
                            self.attachmentDropped.emit(upload_name)
                        return
            # Check if it's an image
            if file_path.suffix.lower() in ['.png', '.jpg', '.jpeg', '.gif', '.bmp', '.svg']:
                # Insert as image
                print(f"[Drop] Inserting as image")
                self._insert_image_from_path(file_path.name, alt=file_path.stem)
            else:
                # Insert as file link
                print(f"[Drop] Inserting as file link")
                cursor = self.cursorForPosition(event.pos())
                self.setTextCursor(cursor)
                link_text = f"[{file_path.name}](./{file_path.name})"
                cursor.insertText(link_text)
            
            event.acceptProposedAction()
            # For vault link drops (text path), do not emit attachmentDropped to avoid duplicate indexing
            try:
                if not dropped_path_text:
                    self.attachmentDropped.emit(file_path.name)
            except Exception:
                pass
            return
        else:
            print(f"[Drop] File not found or not valid: {file_path}")
        
        super().dropEvent(event)

    def mouseMoveEvent(self, event):  # type: ignore[override]
        # Show pointing hand cursor when hovering over a link
        cursor = self.cursorForPosition(event.pos())
        self._update_task_hover_edit_button(event.pos(), cursor)
        link = self._link_under_cursor(cursor)
        if link and self._page_navigation_enabled:
            self.viewport().setCursor(Qt.PointingHandCursor)
            self.linkHovered.emit(link)
        else:
            self.viewport().setCursor(Qt.IBeamCursor)
            self.linkHovered.emit("")  # Empty string to clear status bar
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):  # type: ignore[override]
        button = getattr(self, "_task_hover_edit_button", None)
        if button is None or not button.underMouse():
            self._hide_task_hover_edit_button()
        super().leaveEvent(event)

    def mousePressEvent(self, event):  # type: ignore[override]
        self._stop_cursor_scroll_animation()
        scrollbar = self.verticalScrollBar()
        start_scroll_value = scrollbar.value() if scrollbar is not None else 0
        # Preserve selection on right-click (opening context menu should not unselect buffer).
        if event.button() == Qt.RightButton:
            cursor = self.textCursor()
            if cursor.hasSelection():
                self._context_menu_selection = (cursor.selectionStart(), cursor.selectionEnd())
                event.accept()
                return
            self._context_menu_selection = None

        # Single click on links to activate them
        if event.button() == Qt.LeftButton:
            image_hit = self._image_at_position(event.pos())
            self._pressed_image = (
                QTextImageFormat(image_hit[1]), QPoint(event.pos()), time.monotonic(),
                self.document().revision(), self.current_load_token(),
            ) if image_hit else None
            cursor = self.cursorForPosition(event.pos())
            md_info = self._markdown_link_at_cursor(cursor)
            link = md_info[3] if md_info else self._link_under_cursor(cursor)
            if not image_hit and link and self._page_navigation_enabled:
                self._activate_link(link)
                event.accept()
                return
        super().mousePressEvent(event)
        if scrollbar is not None and self._cursor_block_has_image(self.textCursor()):
            # Qt may already have jumped while placing the cursor. Derive the
            # row's document position from that state, restore the pre-click
            # viewport, then smoothly center the clicked image row.
            after_value = scrollbar.value()
            row_rect = self._image_row_cursor_rect(self.textCursor())
            row_center = after_value + row_rect.center().y()
            target = row_center - (self.viewport().height() / 2)
            target = max(scrollbar.minimum(), min(scrollbar.maximum(), int(round(target))))
            scrollbar.setValue(start_scroll_value)
            self._animate_cursor_scroll(start_scroll_value, target)

    def mouseDoubleClickEvent(self, event):  # type: ignore[override]
        if event.button() != Qt.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        hit = self._image_at_position(event.pos())
        pressed = self._pressed_image
        self._pressed_image = None
        if pressed is not None:
            fmt, point, started, revision, load_token = pressed
            # The first click smoothly centers an image row. Keep its target
            # even when that animation moves the image before the second click.
            if (time.monotonic() - started <= QApplication.doubleClickInterval() / 1000
                    and (event.pos() - point).manhattanLength() <= QApplication.startDragDistance()
                    and revision == self.document().revision()
                    and load_token == self.current_load_token()):
                hit = (None, fmt)
        if hit:
            self._stop_cursor_scroll_animation()
            _, fmt = hit
            original = fmt.property(IMAGE_PROP_ORIGINAL) or fmt.name()
            resolved = self._resolve_image_path(str(original))
            if resolved and resolved.exists():
                self._open_image_editor(resolved, str(original))
            else:
                self._status_message("Image file is unavailable.")
            event.accept()
            return
        
        # Check if double-clicking on a checkbox and toggle it
        cursor = self.cursorForPosition(event.pos())
        if self._is_on_checkbox(cursor):
            self._toggle_task_at_cursor(event.pos())
            return
        
        # Double-click on links also activates them
        md_info = self._markdown_link_at_cursor(cursor)
        link = md_info[3] if md_info else self._link_under_cursor(cursor)
        if link and self._page_navigation_enabled:
            self._activate_link(link)
            return
        super().mouseDoubleClickEvent(event)

    def _open_cursor_image(self) -> bool:
        """Activate an image on the cursor's block, just like double-clicking."""
        cursor = self.textCursor()
        if cursor.hasSelection():
            return False
        images = []
        iterator = cursor.block().begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.isValid() and fragment.charFormat().isImageFormat():
                images.append((fragment.position(), fragment.charFormat().toImageFormat()))
            iterator += 1
        if not images:
            return False
        # Prefer the image at the caret, then the closest image on the row.
        _, fmt = min(images, key=lambda image: abs(image[0] - cursor.position()))
        original = str(fmt.property(IMAGE_PROP_ORIGINAL) or fmt.name())
        resolved = self._resolve_image_path(original)
        if resolved and resolved.exists():
            self._open_image_editor(resolved, original)
        else:
            self._status_message("Image file is unavailable.")
        return True

    def _open_image_editor(self, resolved, original):
        from .image_editor_window import open_image_editor, remote_image_saver
        callback = None
        virtual_path = None
        if self._remote_mode:
            virtual_path = self._virtual_image_path(original)
            if not virtual_path or self._http_client is None:
                return
            # The image may be linked from another page's attachment directory.
            page_path = self._current_path
            if not page_path or Path(page_path).parent != Path(virtual_path).parent:
                page_path = str(Path(virtual_path).parent / "_image_edit.md")
            callback = remote_image_saver(self._http_client, virtual_path, page_path, self._auth_prompt)
        open_image_editor(resolved, self, read_only=self._read_only_mode,
                          save_callback=callback, on_saved=self.imageEdited.emit,
                          vault_root=self._vault_root, source_path=virtual_path)

    def _toggle_task_at_cursor(self, pos=None) -> bool:
        cursor = self.cursorForPosition(pos) if pos is not None else self.textCursor()
        block = cursor.block()
        rel = cursor.position() - block.position()
        return self._toggle_task_marker(block, rel_pos=rel)

    def _handle_link_boundary_navigation(self, key: int) -> bool:
        """Handle Left/Right arrow navigation over link boundaries. Returns True if handled."""
        cursor = self.textCursor()
        block = cursor.block()
        rel_pos = cursor.position() - block.position()
        text = block.text()
        
        # Find link boundaries in display format: sentinel + link + sentinel + label + sentinel
        idx = 0
        while idx < len(text):
            if text[idx] == LINK_SENTINEL:
                link_start = idx + 1
                link_end = text.find(LINK_SENTINEL, link_start)
                if link_end > link_start:
                    label_start = link_end + 1
                    label_end = text.find(LINK_SENTINEL, label_start)
                    if label_end >= label_start:  # >= to handle empty labels
                        # Determine visible region: if label empty, show link; otherwise show label
                        if label_end == label_start:  # Empty label - link is visible
                            visible_start = link_start
                            visible_end = link_end
                        else:  # Non-empty label - label is visible
                            visible_start = label_start
                            visible_end = label_end
                        
                        if key == Qt.Key_Right:
                            # If caret is immediately before the link structure,
                            # jump straight to visible text.
                            if idx > 0 and rel_pos == idx - 1:
                                new_cursor = QTextCursor(cursor)
                                new_cursor.setPosition(block.position() + visible_start)
                                self.setTextCursor(new_cursor)
                                return True
                            # Moving right: if cursor is in the hidden part, jump to visible start
                            if idx <= rel_pos < visible_start:
                                new_cursor = QTextCursor(cursor)
                                new_cursor.setPosition(block.position() + visible_start)
                                self.setTextCursor(new_cursor)
                                return True
                            # If at the end of visible part, move past the closing sentinel
                            elif rel_pos == visible_end:
                                new_cursor = QTextCursor(cursor)
                                new_cursor.setPosition(block.position() + label_end + 1)
                                self.setTextCursor(new_cursor)
                                return True
                        
                        elif key == Qt.Key_Left:
                            # If caret is immediately after the full link structure,
                            # jump straight to the end of visible text.
                            if rel_pos == label_end + 1:
                                new_cursor = QTextCursor(cursor)
                                new_cursor.setPosition(block.position() + visible_end)
                                self.setTextCursor(new_cursor)
                                return True
                            # If at start of visible part, jump before the link.
                            if rel_pos == visible_start:
                                new_cursor = QTextCursor(cursor)
                                new_cursor.setPosition(block.position() + idx)
                                self.setTextCursor(new_cursor)
                                return True
                            # If cursor is in hidden sentinel area to the left, jump before link.
                            if idx < rel_pos < visible_start:
                                new_cursor = QTextCursor(cursor)
                                new_cursor.setPosition(block.position() + idx)
                                self.setTextCursor(new_cursor)
                                return True
                            # If cursor is in hidden sentinel area on the right edge,
                            # jump to end of visible text.
                            if visible_end < rel_pos <= label_end:
                                new_cursor = QTextCursor(cursor)
                                new_cursor.setPosition(block.position() + visible_end)
                                self.setTextCursor(new_cursor)
                                return True
                        
                        idx = label_end + 1
                        continue
            idx += 1
        
        return False

    def _protect_sentinel_deletion(self, key: int) -> bool:
        """Prevent deletion of link sentinels that would corrupt link display. Returns True if deletion should be blocked."""
        cursor = self.textCursor()
        
        # If there's a selection, check if it contains any sentinels
        if cursor.hasSelection():
            selected_text = cursor.selectedText()
            if LINK_SENTINEL in selected_text:
                # Delete the entire link(s) instead of partial sentinels
                self._delete_selection_with_links(cursor)
                return True
        else:
            # Single character deletion
            block = cursor.block()
            rel_pos = cursor.position() - block.position()
            text = block.text()
            
            if key == Qt.Key_Delete:
                # Check if we're about to delete a sentinel
                if rel_pos < len(text) and text[rel_pos] == LINK_SENTINEL:
                    # Find the complete link structure and delete it
                    self._delete_link_at_position(cursor, rel_pos)
                    return True
                # Check if we're right after a link's closing sentinel
                if rel_pos > 0 and text[rel_pos - 1] == LINK_SENTINEL:
                    self._delete_link_at_position(cursor, rel_pos - 1)
                    return True
            elif key == Qt.Key_Backspace:
                # Check if we're about to delete a sentinel
                if rel_pos > 0 and text[rel_pos - 1] == LINK_SENTINEL:
                    # Find the complete link structure and delete it
                    self._delete_link_at_position(cursor, rel_pos - 1)
                    return True
                # Also check if we're at the start of a visible part of a link
                # by checking if there's a sentinel anywhere behind us
                if rel_pos > 0:
                    idx = 0
                    while idx < len(text):
                        if text[idx] == LINK_SENTINEL:
                            link_start_pos = idx
                            link_content_start = idx + 1
                            link_content_end = text.find(LINK_SENTINEL, link_content_start)
                            if link_content_end > link_content_start:
                                label_start = link_content_end + 1
                                label_end = text.find(LINK_SENTINEL, label_start)
                                if label_end >= label_start:
                                    link_end_pos = label_end + 1
                                    # Check if cursor is inside this link's visible region
                                    if label_end == label_start:  # Empty label - link is visible
                                        visible_start = link_content_start
                                        visible_end = link_content_end
                                    else:  # Non-empty label - label is visible
                                        visible_start = label_start
                                        visible_end = label_end
                                    
                                    # If cursor is at start of visible part, backspace would hit sentinel
                                    if rel_pos == visible_start:
                                        self._delete_link_at_position(cursor, link_start_pos)
                                        return True
                                    
                                    idx = link_end_pos
                                    continue
                        idx += 1
        
        return False

    def _delete_selection_with_links(self, cursor: QTextCursor) -> None:
        """Delete selection, removing complete links if any sentinels are selected."""
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        
        # Get the full text to analyze
        full_text = self.toPlainText()
        
        # Find all link boundaries
        link_ranges = []
        for match in WIKI_LINK_DISPLAY_PATTERN.finditer(full_text):
            link_ranges.append((match.start(), match.end()))
        
        # Determine which links overlap with the selection
        adjusted_start = start
        adjusted_end = end
        
        for link_start, link_end in link_ranges:
            # If selection overlaps with link, expand to include the entire link
            if not (end <= link_start or start >= link_end):
                adjusted_start = min(adjusted_start, link_start)
                adjusted_end = max(adjusted_end, link_end)
        
        # Delete the adjusted range
        new_cursor = QTextCursor(self.document())
        new_cursor.setPosition(adjusted_start)
        new_cursor.setPosition(adjusted_end, QTextCursor.KeepAnchor)
        new_cursor.removeSelectedText()
        self.setTextCursor(new_cursor)

    def _delete_link_at_position(self, cursor: QTextCursor, sentinel_pos: int) -> None:
        """Delete the complete link structure at the given sentinel position."""
        block = cursor.block()
        text = block.text()
        link_range = self._link_range_in_block(text, sentinel_pos)
        if not link_range:
            return
        link_start_pos, link_end_pos = link_range
        new_cursor = QTextCursor(block)
        new_cursor.setPosition(block.position() + link_start_pos)
        new_cursor.setPosition(block.position() + link_end_pos, QTextCursor.KeepAnchor)
        new_cursor.removeSelectedText()
        self.setTextCursor(new_cursor)

    def _link_range_in_block(self, text: str, sentinel_pos: int) -> Optional[tuple[int, int]]:
        """Return (start, end) range for the link containing sentinel_pos in a block."""
        idx = 0
        while idx < len(text):
            if text[idx] == LINK_SENTINEL:
                link_start_pos = idx
                link_content_start = idx + 1
                link_content_end = text.find(LINK_SENTINEL, link_content_start)
                if link_content_end > link_content_start:
                    label_start = link_content_end + 1
                    label_end = text.find(LINK_SENTINEL, label_start)
                    if label_end >= label_start:
                        link_end_pos = label_end + 1
                        if link_start_pos <= sentinel_pos < link_end_pos:
                            return (link_start_pos, link_end_pos)
                        idx = link_end_pos
                        continue
            idx += 1
        return None

    def _trigger_history_navigation(self, qt_key: int) -> None:
        """Forward Alt-based navigation keys to the host window when enabled."""
        # Guard: Don't navigate if no file is loaded (prevents crash on empty editor)
        if not self._current_path or not self._page_navigation_enabled:
            return
        
        window = self.window()
        if not window:
            return
        # Prefer calling the navigation helpers directly to avoid focus edge cases
        try:
            if qt_key == Qt.Key_Left and hasattr(window, "_navigate_history_back"):
                window._navigate_history_back()
                return
            if qt_key == Qt.Key_Right and hasattr(window, "_navigate_history_forward"):
                window._navigate_history_forward()
                return
            if qt_key == Qt.Key_Up and hasattr(window, "_navigate_hierarchy_up"):
                window._navigate_hierarchy_up()
                return
            if qt_key == Qt.Key_Down and hasattr(window, "_navigate_hierarchy_down"):
                window._navigate_hierarchy_down()
                return
        except Exception:
            pass
        press = QKeyEvent(QEvent.KeyPress, qt_key, Qt.AltModifier)
        release = QKeyEvent(QEvent.KeyRelease, qt_key, Qt.AltModifier)
        QApplication.sendEvent(window, press)
        QApplication.sendEvent(window, release)
    
    def _link_region_at_cursor(self, cursor: QTextCursor | None = None) -> Optional[tuple[str, int, int]]:
        """Return (link_text, start_pos, end_pos) for the link under the cursor, if any."""
        if self._cursor_events_blocked or self._display_guard or self._suppress_link_scan or self._overlay_transition:
            return None
        if self._in_mode_window_transition():
            return None
        cursor = cursor or self.textCursor()
        block = cursor.block()
        try:
            if not block.isValid():
                return None
            doc = block.document()
            if doc is None or doc.isEmpty():
                return None
        except Exception:
            return None
        rel = cursor.position() - block.position()
        try:
            text = block.text()
        except Exception:
            return None
        if not text:
            return None
        # Prefer markdown-style links first (handles display + storage formats)
        md_link = self._markdown_link_at_cursor(cursor)
        if md_link:
            start, end, _label, link_target = md_link
            return link_target, start, end

        # Plain HTTP URLs
        http_iter = HTTP_URL_PATTERN.globalMatch(text)
        while http_iter.hasNext():
            match = http_iter.next()
            start = match.capturedStart()
            end = start + match.capturedLength()
            if start <= rel < end:
                return match.captured("url"), start, end

        # Colon links (e.g., :Page:Child or :Page#anchor)
        colon_iter = COLON_LINK_PATTERN.globalMatch(text)
        while colon_iter.hasNext():
            match = colon_iter.next()
            start = match.capturedStart()
            end = start + match.capturedLength()
            if start <= rel < end:
                link = ensure_root_colon_link(match.captured("link"))
                return link, start, end

        # CamelCase links with + prefix
        camel_iter = CAMEL_LINK_PATTERN.globalMatch(text)
        while camel_iter.hasNext():
            match = camel_iter.next()
            start = match.capturedStart()
            end = start + match.capturedLength()
            if start <= rel < end:
                return match.captured("link"), start, end
        return None

    def _is_cursor_at_link_activation_point(self, cursor: QTextCursor) -> bool:
        """Check if cursor is positioned where Enter should activate a link vs insert newline."""
        region = self._link_region_at_cursor(cursor)
        if not region:
            return False
        _, start, end = region
        rel_pos = cursor.position() - cursor.block().position()
        # Only treat as activation when cursor is strictly inside the link (not touching the ends)
        return start < rel_pos < end

    def _move_cursor_to_link_end_on_enter(self, cursor: QTextCursor) -> bool:
        """If cursor is inside or at the end of a link, move it past the link to avoid splitting sentinels."""
        region = self._link_region_at_cursor(cursor)
        if region:
            _, start, end = region
            rel_pos = cursor.position() - cursor.block().position()
            if start <= rel_pos <= end:
                new_cursor = QTextCursor(cursor)
                new_cursor.setPosition(cursor.block().position() + end)
                self.setTextCursor(new_cursor)
                return True

        # Handle boundary case for display-format wiki links where cursor is at end of visible text.
        block = cursor.block()
        rel_pos = cursor.position() - block.position()
        text = block.text()
        idx = 0
        while idx < len(text):
            if text[idx] == LINK_SENTINEL:
                link_start = idx + 1
                link_end = text.find(LINK_SENTINEL, link_start)
                if link_end > link_start:
                    label_start = link_end + 1
                    label_end = text.find(LINK_SENTINEL, label_start)
                    if label_end >= label_start:
                        if label_end == label_start:  # Empty label - link is visible
                            visible_end = link_end
                        else:  # Non-empty label - label is visible
                            visible_end = label_end
                        if rel_pos == visible_end:
                            new_cursor = QTextCursor(cursor)
                            new_cursor.setPosition(block.position() + label_end + 1)
                            self.setTextCursor(new_cursor)
                            return True
                        idx = label_end + 1
                        continue
            idx += 1
        return False

    def _link_under_cursor(self, cursor: QTextCursor | None = None) -> Optional[str]:
        if self._cursor_events_blocked or self._display_guard or self._suppress_link_scan or self._overlay_transition:
            return None
        if self._in_mode_window_transition():
            return None
        region = self._link_region_at_cursor(cursor)
        if not region:
            return None
        link, _, _ = region
        if not link:
            return None
        link = link.strip()
        if link.startswith(("http://", "https://")):
            return self._normalize_external_link(link)
        if ":" in link or link.startswith(":"):
            return ensure_root_colon_link(link)
        return link

    def _markdown_link_at_cursor(self, cursor: QTextCursor) -> Optional[tuple[int,int,str,str]]:
        """Return (start, end, text, link) for a wiki-style link under cursor, or None."""
        block = cursor.block()
        rel = cursor.position() - block.position()
        text = block.text()
        
        # Check display-format: sentinel + link + sentinel + label + sentinel
        idx = 0
        while idx < len(text):
            if text[idx] == LINK_SENTINEL:
                link_start = idx + 1
                link_end = text.find(LINK_SENTINEL, link_start)
                if link_end > link_start:
                    label_start = link_end + 1
                    label_end = text.find(LINK_SENTINEL, label_start)
                    if label_end >= label_start:  # >= to handle empty labels
                        raw_link = text[link_start:link_end]
                        visible_label = text[label_start:label_end]
                        if label_end == label_start:  # Empty label - link is visible
                            visible_start = link_start
                            visible_end = link_end
                            if visible_end > visible_start and text[visible_end - 1] == "|":
                                visible_end -= 1
                            visible_text = text[link_start:visible_end]
                            clean_link = raw_link[:-1] if raw_link.endswith("|") else raw_link
                        else:  # Non-empty label - label is visible
                            visible_start = label_start
                            visible_end = label_end
                            visible_text = visible_label
                            clean_link = raw_link

                        # Check if cursor is in the visible portion
                        if visible_start <= rel < visible_end:
                            display_text = visible_text or clean_link
                            return (idx, label_end + 1, display_text, clean_link)

                        idx = label_end + 1
                        continue
            idx += 1
        
        # Check storage-format wiki-style links: [link|label]
        wiki_pattern = r"\[(?:\\.|[^\\|\]])*\|(?:\\.|[^\\\]])*\]"
        import re as regex_module
        for match in regex_module.finditer(wiki_pattern, text):
            start = match.start()
            end = match.end()
            full = match.group(0)
            split = WIKI_LINK_STORAGE_PATTERN.fullmatch(full)
            if not split:
                continue
            link = split.group("link")
            label = split.group("label")
            # Determine visible part (label if non-empty, otherwise link)
            if label:
                visible_start = start + 1 + len(link) + 1  # After '[link|'
                visible_end = visible_start + len(label)
                visible_text = label
            else:
                visible_start = start + 1  # After '['
                visible_end = start + 1 + len(link)
                visible_text = link
            
            if visible_start <= rel < visible_end:
                return (start, end, visible_text, link)
        
        # Check file links: [text](./file.ext) or [text](file.ext)
        fit = WIKI_FILE_LINK_PATTERN.globalMatch(text)
        while fit.hasNext():
            fm = fit.next()
            start = fm.capturedStart()
            end = start + fm.capturedLength()
            text_val = fm.captured("text")
            text_start = start + 1
            text_end = text_start + len(text_val)
            if text_start <= rel < text_end:
                return (start, end, text_val, fm.captured("file"))
        return None

    def _remove_link_at_cursor(self, cursor: QTextCursor) -> None:
        """Remove a link at the cursor position (remove the + prefix or convert colon notation to plain text)."""
        block = cursor.block()
        rel = cursor.position() - block.position()
        block_text = block.text()
        # If a markdown link, unwrap to just the display text
        md = self._markdown_link_at_cursor(cursor)
        if md:
            start, end, text_val, _ = md
            tc = QTextCursor(block)
            tc.setPosition(block.position() + start)
            tc.setPosition(block.position() + end, QTextCursor.KeepAnchor)
            tc.insertText(text_val)
            return
        
        # Check for CamelCase/plus-prefixed links (+PageName or +Projects)
        iterator = CAMEL_LINK_PATTERN.globalMatch(block_text)
        while iterator.hasNext():
            match = iterator.next()
            start = match.capturedStart()
            end = start + match.capturedLength()
            if start <= rel < end:
                # Remove the + prefix
                text_cursor = QTextCursor(block)
                text_cursor.setPosition(block.position() + start)
                text_cursor.setPosition(block.position() + end, QTextCursor.KeepAnchor)
                # Replace with just the link text (without +)
                text_cursor.insertText(match.captured("link"))
                return
        
        # Check for colon notation links (PageA:PageB:PageC)
        colon_iterator = COLON_LINK_PATTERN.globalMatch(block_text)
        while colon_iterator.hasNext():
            match = colon_iterator.next()
            start = match.capturedStart()
            end = start + match.capturedLength()
            if start <= rel < end:
                # Convert colon notation to forward slash notation to break the link pattern
                text_cursor = QTextCursor(block)
                text_cursor.setPosition(block.position() + start)
                text_cursor.setPosition(block.position() + end, QTextCursor.KeepAnchor)
                link_text = match.captured("link")
                text_cursor.insertText(link_text.replace(":", "/"))
                return

    def _edit_link_at_cursor(self, cursor: QTextCursor) -> None:
        """Open edit link dialog (reuse insert link UI) and replace link under cursor."""
        from .insert_link_dialog import InsertLinkDialog
        from PySide6.QtWidgets import QApplication
        # Find the main window to use as parent
        main_window = None
        widget = self
        while widget is not None:
            if widget.metaObject().className().endswith("MainWindow"):
                main_window = widget
                break
            widget = widget.parent()
        parent = main_window if main_window is not None else self.window()

        # Suspend Vi mode while dialog is open
        vi_was_active = self._vi_mode_active
        if vi_was_active:
            self.set_vi_mode(False)

        block = cursor.block()
        md = self._markdown_link_at_cursor(cursor)
        if md:
            start, end, text_val, link_val = md
        else:
            # Fallback: plain colon, CamelCase, or HTTP link
            link_val = self._link_under_cursor(cursor)
            if not link_val:
                return
            text_val = link_val
            # determine start/end of the match to replace
            rel = cursor.position() - block.position()
            # Check HTTP URL first
            http_it = HTTP_URL_PATTERN.globalMatch(block.text())
            rng = None
            while http_it.hasNext():
                m = http_it.next()
                s = m.capturedStart(); e = s + m.capturedLength()
                if s <= rel < e:
                    rng = (s,e)
                    break
            # Check colon notation
            if rng is None:
                it = COLON_LINK_PATTERN.globalMatch(block.text())
                while it.hasNext():
                    m = it.next()
                    s = m.capturedStart(); e = s + m.capturedLength()
                    if s <= rel < e:
                        rng = (s,e)
                        break
            # Check CamelCase
            if rng is None:
                it = CAMEL_LINK_PATTERN.globalMatch(block.text())
                while it.hasNext():
                    m = it.next()
                    s = m.capturedStart(); e = s + m.capturedLength()
                    if s <= rel < e:
                        rng = (s,e)
                        break
            if rng is None:
                return
            start, end = rng
        dlg = InsertLinkDialog(
            parent=parent,
            selected_text="",
            editing=True,
            initial_link_target=link_val,
            initial_link_label=text_val,
        )
        dlg.setWindowModality(Qt.ApplicationModal)
        dlg.activateWindow()
        dlg.raise_()
        dlg.search.setFocus()
        self.begin_dialog_block()
        try:
            self._suppress_focus_lost_once = True
            try:
                result = dlg.exec()
            finally:
                self._suppress_focus_lost_once = False
            if result == QDialog.Accepted:
                new_to = dlg.selected_colon_path() or link_val
                raw_label = dlg.selected_link_name() or ""
                if new_to and new_to.startswith(("http://", "https://")):
                    new_to = self._normalize_external_link(new_to)
                elif new_to:
                    new_to = ensure_root_colon_link(new_to)

                link_label = ""
                if raw_label:
                    if new_to and new_to.startswith(("http://", "https://")):
                        match_left = raw_label.lstrip(":/")
                        target_left = new_to.lstrip(":/")
                        if match_left != target_left:
                            link_label = raw_label
                    else:
                        link_label = raw_label
                if new_to and should_use_full_target_label(new_to, link_label):
                    link_label = new_to
                trace_link_decision(
                    "sp/app/ui/markdown_editor.py:_edit_link_at_cursor:before_insert",
                    original_link=link_val,
                    new_to=new_to,
                    raw_label=raw_label,
                    final_link_label=link_label,
                )
                tc = QTextCursor(block)
                tc.setPosition(block.position() + start)
                tc.setPosition(block.position() + end, QTextCursor.KeepAnchor)
                tc.removeSelectedText()
                self.setTextCursor(tc)
                self.insert_link(new_to, link_label)
        finally:
            self.end_dialog_block()
            # Always restore focus to the editor after dialog closes
            QTimer.singleShot(0, self.setFocus)
            # Restore Vi mode if it was active
            if vi_was_active:
                self.set_vi_mode(True)
    
    def _copy_link_to_location(self, link_text: str | None = None, anchor_text: Optional[str] = None) -> Optional[str]:
        """Copy a link location as colon-notation to clipboard.

        Args:
            link_text: The link text (e.g., 'PageName' from +PageName, or 'PageA:PageB:PageC' from colon link).
                      If None, copies the current page's location.
            anchor_text: Optional heading text to append as anchor when copying current page.
        """
        if link_text:
            normalized_external = self._normalize_external_link(link_text)
            if normalized_external.startswith(("http://", "https://")):
                self._set_clipboard_markdown(normalized_external, include_internal_payload=True, include_text_markdown=True)
                self.linkCopied.emit(normalized_external)
                # Keep vi clipboard in sync so 'p' in vi mode pastes this link
                self._vi_clipboard = normalized_external
                trace_link_decision(
                    "sp/app/ui/markdown_editor.py:_copy_link_to_location",
                    link_text=link_text,
                    anchor_text=anchor_text,
                    copied=normalized_external,
                    mode="external",
                )
                return normalized_external
            # If it's a colon notation link, use it as-is
            if ":" in link_text:
                colon_path = link_text
            else:
                # It's a relative link (+PageName), resolve it relative to current page
                if not self._current_path:
                    return None
                # Get current page's colon path
                current_colon = path_to_colon(self._current_path)
                if not current_colon:
                    # We're at root, just use the link text
                    colon_path = link_text
                else:
                    # Append the link to current page's path
                    colon_path = f"{current_colon}:{link_text}"
        else:
            # Copy current page's location
            if not self._current_path:
                return None
            colon_path = path_to_colon(self._current_path)

        if colon_path:
            colon_path = ensure_root_colon_link(colon_path)
            if anchor_text and "#" not in colon_path:
                # Slugify the anchor text (convert spaces to dashes, lowercase)
                slugified_anchor = heading_slug(anchor_text)
                colon_path = f"{colon_path}#{slugified_anchor}"
            clipboard = QGuiApplication.clipboard()
            self._set_clipboard_markdown(colon_path, include_internal_payload=True, include_text_markdown=True)
            self.linkCopied.emit(colon_path)
            # Keep vi clipboard in sync so 'p' in vi mode pastes this link
            self._vi_clipboard = colon_path
            trace_link_decision(
                "sp/app/ui/markdown_editor.py:_copy_link_to_location",
                link_text=link_text,
                anchor_text=anchor_text,
                current_path=self._current_path,
                copied=colon_path,
                mode="internal",
            )
            return colon_path
        return None

    def _copy_link_or_heading(self) -> Optional[str]:
        """Copy link under cursor, otherwise current heading slugged link."""
        cursor = self.textCursor()
        # Prefer the raw link under cursor (preserves anchors)
        plain_link = self._link_under_cursor(cursor)
        if plain_link:
            return self._copy_link_to_location(link_text=plain_link)
        md_link = self._markdown_link_at_cursor(cursor)
        if md_link:
            # md_link = (start, end, text, link_target)
            target = md_link[3]
            return self._copy_link_to_location(link_text=target)
        heading_text = self.current_heading_text()
        if heading_text:
            return self._copy_link_to_location(link_text=None, anchor_text=heading_text)
        return None

    def copy_current_page_link(self) -> Optional[str]:
        """Copy current page (or heading) link and return the copied text."""
        heading_text = self.current_heading_text()
        return self._copy_link_to_location(link_text=None, anchor_text=heading_text)

    def _is_code_block_line(self, block) -> bool:
        """Return True if the block is a fenced code line or inside a code block."""
        try:
            if block.userState() == MarkdownHighlighter.CODE_BLOCK_STATE:
                return True
        except Exception:
            pass
        try:
            if block.text().lstrip().startswith("```"):
                return True
        except Exception:
            return False
        return False

    def _should_finalize_heading_block(self, block) -> bool:
        if not block or not block.isValid():
            return False
        if self._is_code_block_line(block):
            return False
        text = block.text()
        stripped = text.lstrip()
        if stripped and heading_level_from_char(stripped[0]):
            return False
        if (
            self._pending_heading_block_num is not None
            and self._pending_heading_level is not None
            and block.blockNumber() == self._pending_heading_block_num
        ):
            return True
        if HEADING_MARK_PATTERN.match(text):
            return True
        return False

    def _emit_cursor(self) -> None:
        if (
            self._cursor_events_blocked
            or self._display_guard
            or self._suppress_link_scan
            or self._overlay_transition
            or type(self)._LOAD_GUARD_DEPTH > 0
            or not getattr(self, "_cursor_signals_connected", True)
        ):
            return
        if self._in_mode_window_transition():
            return
        cursor = self.textCursor()
        current_block_num = cursor.blockNumber()
        prev_block_num = self._last_heading_block_num
        if prev_block_num is None:
            self._last_heading_block_num = current_block_num
        elif prev_block_num != current_block_num:
            prev_block = self.document().findBlockByNumber(prev_block_num)
            if prev_block.isValid() and self._should_finalize_heading_block(prev_block):
                self._finalize_heading_block(prev_block)
            self._last_heading_block_num = current_block_num
        self.cursorMoved.emit(cursor.position())
        # Check if cursor is over a link and emit link path
        link = self._link_under_cursor(cursor)
        if link:
            self.linkHovered.emit(link)
        else:
            self.linkHovered.emit("")  # Empty string to clear status bar

    # --- Vi-mode cursor -------------------------------------------------
    def _vi_line_outline_rect(self) -> QRect:
        """Frame the active visual row without changing its text or background."""
        if (
            not self._vi_mode_active
            or self._vi_cursor_style != "line"
            or self._suppress_vi_cursor
            or self._in_mode_window_transition()
            or self.document().isEmpty()
            or self.textCursor().hasSelection()
        ):
            return QRect()
        row = self.cursorRect()
        return QRect(1, row.top(), max(0, self.viewport().width() - 2), row.height())

    def set_vi_cursor_style(self, style: str) -> None:
        """Set vi navigation cursor style: 'block' or 'line'."""
        normalized = str(style or "").strip().lower()
        if normalized not in {"block", "line"}:
            normalized = "line"
        self._vi_cursor_style = normalized
        if self._vi_mode_active:
            self._update_vi_cursor()

    def set_vi_block_cursor_enabled(self, enabled: bool) -> None:
        """Backward-compatible wrapper for old boolean vi cursor preference."""
        self.set_vi_cursor_style("block" if enabled else "line")

    def set_vi_mode_enabled(self, enabled: bool) -> None:
        """Globally enable or disable vi-style navigation."""
        if self._vi_feature_enabled == enabled:
            return
        self._vi_feature_enabled = enabled
        self._update_task_hover_rail()
        self._vi_pending_activation = False
        if enabled:
            if self.isVisible() and self._vi_has_painted:
                self._enter_vi_navigation_mode(force_emit=True)
            else:
                self._vi_pending_activation = True
                self._schedule_vi_activation()
        else:
            self._vi_insert_mode = False
            self.set_vi_mode(False)
            self.viInsertModeChanged.emit(False)
            self._hide_task_hover_edit_button()

    def set_task_hover_edit_enabled(self, enabled: bool) -> None:
        """Enable the single task edit affordance used by the main editor."""
        self._task_hover_edit_enabled = bool(enabled)
        self._update_task_hover_rail()
        if not enabled:
            self._hide_task_hover_edit_button()

    def _update_task_hover_rail(self) -> None:
        """Reserve a stable gutter while the vi task affordance is available."""
        enabled = self._task_hover_edit_enabled and self._vi_feature_enabled
        left = self.TASK_HOVER_RAIL_WIDTH if enabled else 0
        self.setViewportMargins(left, 0, 0, 0)

    def _hide_task_hover_edit_button(self) -> None:
        self._task_hover_block_number = None
        button = getattr(self, "_task_hover_edit_button", None)
        if button is not None:
            button.hide()

    def _update_task_hover_edit_button(
        self,
        pos: QPoint,
        cursor: Optional[QTextCursor] = None,
    ) -> None:
        if (
            not self._task_hover_edit_enabled
            or not self._vi_feature_enabled
            or self._vi_insert_mode
            or self._overlay_active
        ):
            self._hide_task_hover_edit_button()
            return
        cursor = cursor or self.cursorForPosition(pos)
        block = cursor.block()
        is_task, _indent, _state, _content = self._is_task_line(block.text())
        if not is_task:
            self._hide_task_hover_edit_button()
            return
        line_cursor = QTextCursor(block)
        line_rect = self.cursorRect(line_cursor)
        button = self._task_hover_edit_button
        viewport_rect = self.viewport().geometry()
        x = max(2, viewport_rect.left() - button.width() - 4)
        y = max(
            0,
            viewport_rect.top()
            + line_rect.top()
            + (line_rect.height() - button.height()) // 2,
        )
        button.move(x, y)
        self._task_hover_block_number = block.blockNumber()
        button.show()
        button.raise_()

    def _emit_hovered_task_edit(self) -> None:
        block_number = self._task_hover_block_number
        if block_number is None:
            return
        anchor = self._task_hover_edit_button.mapToGlobal(
            QPoint(0, self._task_hover_edit_button.height() + 4)
        )
        self._request_task_edit(block_number, anchor)

    def _request_task_edit(self, block_number: int, anchor: QPoint) -> None:
        """Request editing for one source task line."""
        self._hide_task_hover_edit_button()
        self.taskEditRequested.emit(int(block_number), anchor)

    def _request_task_edit_at_cursor(self) -> bool:
        """Request the task editor for the cursor line when it is a task."""
        cursor = self.textCursor()
        is_task, _indent, _state, _content = self._is_task_line(cursor.block().text())
        if not is_task:
            self._status_message("Cursor is not on a task.")
            return False
        if self._read_only_mode:
            self._status_message("Vault is read-only; editing is disabled.")
            return False
        anchor = self.viewport().mapToGlobal(self.cursorRect(cursor).bottomRight())
        self._request_task_edit(cursor.blockNumber(), anchor)
        return True

    def _schedule_vi_activation(self) -> None:
        if not self._vi_pending_activation or not self._vi_feature_enabled:
            return
        if self._vi_activation_timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._activate_pending_vi)
            self._vi_activation_timer = timer
        if not self._vi_activation_timer.isActive():
            self._vi_activation_timer.start(0)

    def _activate_pending_vi(self) -> None:
        if not self._vi_feature_enabled or not self._vi_pending_activation:
            return
        if self._vi_paint_in_progress:
            if self._vi_activation_timer is not None:
                self._vi_activation_timer.start(10)
            return
        if not self._vi_has_painted or not self.isVisible():
            if self._vi_activation_timer is not None:
                self._vi_activation_timer.start(10)
            return
        self._vi_pending_activation = False
        self._enter_vi_navigation_mode(force_emit=True)

    def _clear_vi_prefix(self) -> None:
        self._vi_pending_prefix = None
        if self._vi_prefix_timer is not None:
            try:
                self._vi_prefix_timer.stop()
            except Exception:
                pass

    def _start_vi_prefix(self, prefix: str) -> None:
        self._vi_pending_prefix = prefix
        if self._vi_prefix_timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._clear_vi_prefix)
            self._vi_prefix_timer = timer
        self._vi_prefix_timer.start(750)

    def _request_link_relations_popup(self) -> bool:
        target = self._current_path or ""
        link = self._link_under_cursor(self.textCursor())
        if link:
            target = link
        if not target:
            return False
        self.linkRelationsPopupRequested.emit(target)
        return True

    def _enter_vi_navigation_mode(self, force_emit: bool = False) -> None:
        if not self._vi_feature_enabled:
            return
        emit_needed = force_emit or self._vi_insert_mode
        self._vi_insert_mode = False
        self.set_vi_mode(True)
        if emit_needed:
            self.viInsertModeChanged.emit(False)

    def _enter_vi_insert_mode(self) -> None:
        if not self._vi_feature_enabled:
            return
        # An explicit insert request takes precedence over navigation mode
        # queued while a newly opened editor is waiting for its first paint.
        self._vi_pending_activation = False
        if self._vi_activation_timer is not None:
            self._vi_activation_timer.stop()
        if self._vi_insert_mode:
            return
        self._vi_insert_mode = True
        self._hide_task_hover_edit_button()
        self.set_vi_mode(False)
        self.viInsertModeChanged.emit(True)

    def _handle_vi_escape(self) -> bool:
        if not self._vi_feature_enabled:
            return False
        if self._vi_insert_mode:
            self._enter_vi_navigation_mode()
            return True
        return False

    def _move_to_line_start_on_escape(self) -> None:
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.StartOfBlock)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()

    def current_heading_status(self) -> str:
        """Describe the heading on the cursor's line, including rendered headings."""
        block = self.textCursor().block()
        if self._is_code_block_line(block):
            return ""
        text = block.text().lstrip()
        level = heading_level_from_char(text[:1])
        if not level:
            match = re.match(r"^\s*(#{1,6})(?:\s+|$)", block.text())
            if match:
                level = len(match.group(1))
        return f"(Heading {level} - {'#' * level})" if level else ""

    def _handle_escape_clear_empty_line(self) -> bool:
        if self._read_only_mode:
            return False
        cursor = self.textCursor()
        block = cursor.block()
        if not block.isValid():
            return False
        text = block.text()
        # A genuinely blank line has nothing to clear. Returning True here
        # used to consume every Escape forever and prevented pane navigation.
        if not text.strip():
            return False
        is_task, _, _, task_content = self._is_task_line(text)
        if is_task and not task_content.strip():
            pass
        else:
            is_bullet, _, bullet_content = self._is_bullet_line(text)
            if is_bullet and not bullet_content.strip():
                pass
            else:
                is_dash, _, dash_content = self._is_dash_line(text)
                if is_dash and not dash_content.strip():
                    pass
                else:
                    return False
        cursor.beginEditBlock()
        cursor.select(QTextCursor.LineUnderCursor)
        cursor.removeSelectedText()
        cursor.insertText("")
        cursor.setPosition(block.position())
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        return True

    def _handle_vi_keypress(self, event: QKeyEvent) -> bool:
        if not self._vi_feature_enabled:
            return False
        mods = event.modifiers() & ~Qt.KeypadModifier
        # Copy link/heading (Ctrl+Shift+L) even in vi navigation mode
        key = event.key()
        text_char = event.text() or ""
        read_only = self._read_only_mode
        if self._vi_pending_prefix:
            prefix = self._vi_pending_prefix
            self._clear_vi_prefix()
            if prefix == "z":
                if key == Qt.Key_B:
                    return self._request_link_relations_popup()
                return True
        cursor = self.textCursor()

        def _block_vi_edit() -> bool:
            self._status_message("Vault is read-only; editing is disabled.")
            return True
        if mods == (Qt.ControlModifier | Qt.ShiftModifier) and key == Qt.Key_L:
            copied = self._copy_link_or_heading()
            if not copied:
                # Match the application shortcut: ordinary body text has no
                # link/heading under the cursor, so copy the current page.
                copied = self.copy_current_page_link()
            if copied:
                self._vi_clipboard = copied
            return True
        # Allow Alt+H/J/K/L navigation even in vi mode
        if mods == Qt.AltModifier:
            if key == Qt.Key_H:
                self._trigger_history_navigation(Qt.Key_Left)
                return True
            if key == Qt.Key_L:
                self._trigger_history_navigation(Qt.Key_Right)
                return True
            if key == Qt.Key_J:
                self._trigger_history_navigation(Qt.Key_Down)
                return True
            if key == Qt.Key_K:
                self._trigger_history_navigation(Qt.Key_Up)
                return True
            return False
        if mods & Qt.ControlModifier:
            return False
        shift = bool(mods & Qt.ShiftModifier)
        other_mods = mods & ~(Qt.ShiftModifier)
        if other_mods:
            return False

        if self._vi_insert_mode:
            if key == Qt.Key_Escape and not shift:
                return self._handle_vi_escape()
            if read_only:
                return _block_vi_edit()
            return False

        if cursor.hasSelection() and text_char in ("-", "*", ">"):
            if read_only:
                return _block_vi_edit()
            if text_char == "-":
                self._apply_list_style("dash")
                self._vi_last_edit = lambda: self._apply_list_style("dash")
            elif text_char == "*":
                self._apply_list_style("bullet")
                self._vi_last_edit = lambda: self._apply_list_style("bullet")
            else:
                self._apply_blockquote_style()
                self._vi_last_edit = self._apply_blockquote_style
            return True

        # Navigation mode commands
        if key == Qt.Key_Escape:
            if cursor.hasSelection():
                if read_only:
                    return _block_vi_edit()
                if self._apply_escape_selection_transform():
                    self._vi_last_edit = self._apply_escape_selection_transform
                    return True
            if self._handle_escape_clear_empty_line():
                return True
            self._move_to_line_start_on_escape()
            self.viNavigationEscapePressed.emit()
            self.navigationEscapePressed.emit()
            return True
        if key == Qt.Key_G:
            if shift:
                self._vi_move_to_file_end()
            else:
                self._vi_move_to_file_start()
            return True

        if shift and key == Qt.Key_N:
            # If we're at the last line of the document, move the selection
            # to the end of the current line instead of attempting to move down.
            cursor = self.textCursor()
            block = cursor.block()
            if not block.isValid() or not block.next().isValid() or cursor.atEnd():
                # We're at the last line: select to the absolute end of document
                self._vi_move_cursor(QTextCursor.End, select=True)
            else:
                self._vi_move_cursor(QTextCursor.Down, select=True)
            return True

        if key == Qt.Key_Slash:
            self.request_find_bar(replace=False, backwards=False, seed=self._search_seed_query())
            return True
        if key == Qt.Key_Question:
            self.request_find_bar(replace=False, backwards=True, seed=self._search_seed_query())
            return True
        if key == Qt.Key_T and not shift:
            cursor_rect = self.cursorRect()
            viewport = self.viewport()
            prefer_above = False
            try:
                prefer_above = cursor_rect.center().y() > (viewport.height() // 2)
            except Exception:
                prefer_above = False
            global_point = viewport.mapToGlobal(cursor_rect.bottomLeft())
            self.headingPickerRequested.emit(global_point, prefer_above)
            return True
        if key == Qt.Key_V and shift:
            from .page_location_dialog import show_editor_location
            show_editor_location(self)
            return True
        if key == Qt.Key_V and not shift:
            if not self._page_navigation_enabled:
                return True
            cursor_rect = self.cursorRect()
            viewport = self.viewport()
            prefer_above = False
            try:
                prefer_above = cursor_rect.center().y() > (viewport.height() // 2)
            except Exception:
                prefer_above = False
            global_point = viewport.mapToGlobal(cursor_rect.bottomLeft())
            self.vaultPickerRequested.emit(global_point, prefer_above)
            return True
        if key == Qt.Key_Z and not shift:
            self._start_vi_prefix("z")
            return True
        if key == Qt.Key_F and not shift:
            self.bookmarkPickerRequested.emit()
            return True
        if key == Qt.Key_R and not shift:
            if read_only:
                return _block_vi_edit()
            if self._vi_remove_task_indicators_at_cursor():
                self._vi_last_edit = self._vi_remove_task_indicators_at_cursor
            return True
        if key == Qt.Key_Space and not shift:
            is_task, _indent, _state, _content = self._is_task_line(cursor.block().text())
            if is_task:
                if read_only:
                    return _block_vi_edit()
                self.toggle_task_state()
            else:
                self._status_message("Cursor is not on a task.")
            return True
        if key == Qt.Key_E and not shift and self._task_hover_edit_enabled:
            if read_only:
                return _block_vi_edit()
            self._request_task_edit_at_cursor()
            return True
        if key == Qt.Key_N:
            self.search_repeat_last(reverse=False)
            return True
        if key == Qt.Key_Asterisk:
            self.search_word_under_cursor(backwards=False)
            return True
        if key == Qt.Key_NumberSign:
            self.search_word_under_cursor(backwards=True)
            return True

        if shift and key == Qt.Key_U:
            # If we're at the first line of the document, select to the absolute
            # start of the document (match Shift+Up behavior at top-of-file).
            cursor = self.textCursor()
            block = cursor.block()
            if not block.isValid() or not block.previous().isValid() or cursor.atStart():
                self._vi_move_cursor(QTextCursor.Start, select=True)
            else:
                self._vi_move_cursor(QTextCursor.Up, select=True)
            return True

        if key in (Qt.Key_Semicolon, Qt.Key_Colon):
            # ';' moves to EOL; with Shift (':') we select to EOL.
            self._vi_move_to_line_end(select=shift or key == Qt.Key_Colon)
            return True

        if key == Qt.Key_J and not shift:
            self._vi_move_cursor(QTextCursor.Down)
            return True
        if key == Qt.Key_K and not shift:
            self._vi_move_cursor(QTextCursor.Up)
            return True
        if key == Qt.Key_H:
            self._vi_move_cursor(QTextCursor.Left, select=shift)
            return True
        if key == Qt.Key_L:
            self._vi_move_cursor(QTextCursor.Right, select=shift)
            return True

        if key == Qt.Key_0 and not shift:
            self._vi_move_to_line_start()
            return True
        if key == Qt.Key_Q and not shift:
            self._vi_move_to_line_start()
            return True
        if key == Qt.Key_AsciiCircum and not shift:
            self._vi_move_to_first_nonblank()
            return True
        if key == Qt.Key_Dollar:
            self._vi_move_to_line_end(select=False)
            return True

        if key == Qt.Key_W and not shift:
            self._vi_move_word(forward=True)
            return True
        if key == Qt.Key_B and not shift:
            self._vi_move_word(forward=False)
            return True
        if key == Qt.Key_C and not shift:
            self._vi_copy_to_buffer()
            return True
        if key == Qt.Key_M and not shift:
            if read_only:
                return _block_vi_edit()
            if cursor.hasSelection():
                self._move_text_via_jump_dialog()
            elif self._move_page_callback and self._current_path:
                self._move_page_callback()
            else:
                self._status_message("No page move available.")
            return True

        if key == Qt.Key_I and not shift:
            if read_only:
                return _block_vi_edit()
            self._vi_insert_before_cursor()
            return True
        if key == Qt.Key_A and not shift:
            if read_only:
                return _block_vi_edit()
            self._vi_insert_after_cursor()
            return True
        if key == Qt.Key_O:
            if read_only:
                return _block_vi_edit()
            if shift:
                self._vi_open_line_above()
            else:
                self._vi_open_line_below()
            return True

        if (key == Qt.Key_P or text_char.lower() == "p") and not shift:
            if read_only:
                return _block_vi_edit()
            inserted = self._vi_paste_buffer()
            if inserted:
                self._vi_last_edit = lambda text=inserted: self._vi_insert_text(text)
            return True

        if key == Qt.Key_X and not shift:
            if read_only:
                return _block_vi_edit()
            self._vi_cut_selection_or_char()
            self._vi_last_edit = self._vi_cut_selection_or_char
            return True
        if key == Qt.Key_D and not shift:
            if read_only:
                return _block_vi_edit()
            self._vi_delete_selection_or_line()
            self._vi_last_edit = self._vi_delete_selection_or_line
            return True
        if key == Qt.Key_U and not shift:
            if read_only:
                return _block_vi_edit()
            self._undo_or_status()
            return True
        if key == Qt.Key_Y and not shift:
            if read_only:
                return _block_vi_edit()
            self._redo_or_status()
            return True
        if key == Qt.Key_Period and not shift:
            if read_only:
                return _block_vi_edit()
            self._vi_repeat_last_edit()
            return True

        if key == Qt.Key_Minus and not shift:
            if read_only:
                return _block_vi_edit()
            block = cursor.block()
            rel_pos = cursor.position() - block.position()
            if rel_pos == 0 and block.text().strip() == "":
                cursor.movePosition(QTextCursor.StartOfLine)
                cursor.movePosition(QTextCursor.EndOfLine, QTextCursor.KeepAnchor)
                cursor.insertText("---")
                self.setTextCursor(cursor)
                self._vi_last_edit = lambda: self._vi_insert_hr()
                return True
            return True

        if key in (Qt.Key_Backspace, Qt.Key_Delete, Qt.Key_Return, Qt.Key_Enter):
            if key in (Qt.Key_Return, Qt.Key_Enter):
                cursor = self.textCursor()
                if self._is_cursor_at_link_activation_point(cursor):
                    link = self._link_under_cursor(cursor)
                    if link and self._page_navigation_enabled:
                        self._activate_link(link)
            if read_only and key in (Qt.Key_Backspace, Qt.Key_Delete):
                return _block_vi_edit()
            return True

        if key in (Qt.Key_Tab, Qt.Key_Backtab):
            return False

        text = event.text()
        if text:
            if read_only:
                return _block_vi_edit()
            return True
        return False

    def _vi_move_cursor(self, op: QTextCursor.MoveOperation, select: bool = False, count: int = 1) -> None:
        if op in (QTextCursor.Up, QTextCursor.Down):
            self._move_cursor_vertically(op, select=select, count=count)
            return
        cursor = self.textCursor()
        mode = QTextCursor.KeepAnchor if select else QTextCursor.MoveAnchor
        cursor.movePosition(op, mode, max(1, count))
        cursor = self._clamp_cursor(cursor)
        self.setTextCursor(cursor)
        if not select and op in (QTextCursor.Left, QTextCursor.Right):
            # Skip hidden link sentinels so vi-mode can enter/exit links cleanly
            self._handle_link_boundary_navigation(Qt.Key_Left if op == QTextCursor.Left else Qt.Key_Right)

    def _vi_move_to_line_start(self) -> None:
        self._vi_move_cursor(QTextCursor.StartOfLine)

    def _vi_move_to_line_end(self, select: bool) -> None:
        self._vi_move_cursor(QTextCursor.EndOfLine, select=select)

    def _vi_move_to_first_nonblank(self) -> None:
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()
        stripped = text.lstrip(" \t")
        offset = len(text) - len(stripped)
        cursor.setPosition(block.position() + offset)
        cursor = self._clamp_cursor(cursor)
        self.setTextCursor(cursor)

    def _vi_move_to_file_start(self) -> None:
        self._vi_move_cursor(QTextCursor.Start)

    def _vi_move_to_file_end(self) -> None:
        self._vi_move_cursor(QTextCursor.End)

    def _open_vi_command_prompt(self) -> None:
        """Handle minimal vi-style command input (:%s/old/new/g)."""
        try:
            cmd, ok = QInputDialog.getText(self, "Command", ":")
        except Exception:
            return
        if not ok:
            return
        cmd_str = (cmd or "").strip()
        if cmd_str.startswith("%s/") and cmd_str.endswith("/g"):
            body = cmd_str[3:-2]
            if "/" not in body:
                self._status_message("Invalid substitution command.")
                return
            old, new = body.split("/", 1)
            if not old:
                self._status_message("Empty search pattern.")
                return
            self.search_replace_all(old, new)
            return
        self._status_message("Unknown command.")

    def _vi_move_word(self, forward: bool) -> None:
        op = QTextCursor.WordRight if forward else QTextCursor.WordLeft
        self._vi_move_cursor(op)

    def _system_clipboard_set(self, text: str) -> None:
        try:
            QGuiApplication.clipboard().setMimeData(clipboard_from_markdown(text))
        except Exception:
            pass

    def _undo_or_status(self) -> None:
        try:
            doc = self.document()
            if not doc or not doc.isUndoAvailable():
                if self._persisted_undo_callback and self._persisted_undo_callback():
                    return
                self._status_message("Nothing to undo.")
                return
            cursor_before = QTextCursor(self.textCursor())
            # Perform the normal undo first
            self.undo()
            # If a one-shot placeholder remains (it was inserted outside the undo stack),
            # replace it with the original prompt so Undo fully restores the prior state.
            try:
                ph_start = getattr(self, "_one_shot_placeholder_start", None)
                ph_len = getattr(self, "_one_shot_placeholder_len", None)
                orig = getattr(self, "_one_shot_original_text", None)
                if ph_start is not None and ph_len is not None:
                    full = self.toPlainText()
                    # Ensure indices are within range
                    if ph_start >= 0 and ph_start + ph_len <= len(full):
                        snippet = full[ph_start: ph_start + ph_len]
                        if snippet == "Executing one shot prompt...":
                            # Replace placeholder with original text without adding to undo stack
                            try:
                                doc.setUndoRedoEnabled(False)
                            except Exception:
                                pass
                            try:
                                sel = QTextCursor(doc)
                                sel.setPosition(ph_start)
                                sel.setPosition(ph_start + ph_len, QTextCursor.KeepAnchor)
                                sel.beginEditBlock()
                                sel.removeSelectedText()
                                if orig:
                                    sel.insertText(orig)
                                sel.endEditBlock()
                            except Exception:
                                pass
                            try:
                                # restore undo state
                                doc.setUndoRedoEnabled(True)
                            except Exception:
                                pass
                            # Clear one-shot markers
                            try:
                                del self._one_shot_placeholder_start
                            except Exception:
                                pass
                            try:
                                del self._one_shot_placeholder_len
                            except Exception:
                                pass
                            try:
                                del self._one_shot_original_text
                            except Exception:
                                pass
                            return
            except Exception:
                pass
            if not doc.isUndoAvailable():
                # Reached the start of the stack; keep cursor stable to avoid jumps.
                self.setTextCursor(cursor_before)
        except Exception:
            pass

    def _redo_or_status(self) -> None:
        try:
            doc = self.document()
            if not doc or not doc.isRedoAvailable():
                if self._persisted_redo_callback and self._persisted_redo_callback():
                    return
                self._status_message("Nothing to redo.")
                return
            cursor_before = QTextCursor(self.textCursor())
            self.redo()
            if not doc.isRedoAvailable():
                # Reached the end of the stack; keep cursor stable to avoid jumps.
                self.setTextCursor(cursor_before)
        except Exception:
            pass

    def _vi_copy_to_buffer(self) -> bool:
        text = self._vi_selected_text_or_line()
        if text is None:
            return False
        self._vi_clipboard = text
        self._system_clipboard_set(text)
        return True

    def _vi_selected_text_or_line(self) -> Optional[str]:
        cursor = QTextCursor(self.textCursor())
        if cursor.hasSelection():
            text = self._vi_selection_text(cursor)
        else:
            block = cursor.block()
            if not block.isValid():
                return None
            cursor.select(QTextCursor.LineUnderCursor)
            text = self._vi_selection_text(cursor)
        if text is None:
            return None
        normalized = text.replace("\u2029", "\n")
        return normalized if normalized else None

    def _vi_selection_as_markdown(self, cursor: QTextCursor) -> Optional[str]:
        """Return selected content as markdown, preserving images."""
        if not cursor.hasSelection():
            return None
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        doc_cursor = QTextCursor(self.document())
        doc_cursor.setPosition(start)
        parts: list[str] = []
        last_image: Optional[str] = None
        last_was_image = False
        while doc_cursor.position() < end:
            doc_cursor.setPosition(doc_cursor.position() + 1, QTextCursor.KeepAnchor)
            fmt = doc_cursor.charFormat()
            if fmt.isImageFormat():
                image_md = self._markdown_from_image_format(fmt.toImageFormat())
                if not (last_was_image and last_image == image_md):
                    parts.append(image_md)
                last_image = image_md
                last_was_image = True
            else:
                part = doc_cursor.selectedText()
                if part:
                    parts.append(part)
                last_was_image = False
            doc_cursor.setPosition(doc_cursor.position())
        if not parts:
            return None
        return "".join(parts)

    def _vi_selection_text(self, cursor: QTextCursor) -> Optional[str]:
        text = self._selection_storage_markdown(cursor)
        return text if text else None

    def _vi_cut_selection_or_char(self) -> None:
        cursor = self.textCursor()
        
        # Check for sentinel deletion before proceeding
        if cursor.hasSelection():
            selected_text = cursor.selectedText()
            if LINK_SENTINEL in selected_text:
                start = cursor.selectionStart()
                end = cursor.selectionEnd()
                full_text = self.toPlainText()
                link_ranges = [(m.start(), m.end()) for m in WIKI_LINK_DISPLAY_PATTERN.finditer(full_text)]
                adjusted_start = start
                adjusted_end = end
                for link_start, link_end in link_ranges:
                    if not (end <= link_start or start >= link_end):
                        adjusted_start = min(adjusted_start, link_start)
                        adjusted_end = max(adjusted_end, link_end)
                yank_cursor = QTextCursor(self.document())
                yank_cursor.setPosition(adjusted_start)
                yank_cursor.setPosition(adjusted_end, QTextCursor.KeepAnchor)
                normalized = self._vi_selection_text(yank_cursor)
                # Use the safe deletion method
                self._delete_selection_with_links(cursor)
                if normalized:
                    self._vi_clipboard = normalized
                    self._system_clipboard_set(normalized)
                return
        else:
            # Check if next character is a sentinel, or if cursor is right after a link's closing sentinel
            block = cursor.block()
            rel_pos = cursor.position() - block.position()
            text = block.text()
            if rel_pos < len(text) and text[rel_pos] == LINK_SENTINEL:
                link_range = self._link_range_in_block(text, rel_pos)
                if link_range:
                    link_start, link_end = link_range
                    yank_cursor = QTextCursor(block)
                    yank_cursor.setPosition(block.position() + link_start)
                    yank_cursor.setPosition(block.position() + link_end, QTextCursor.KeepAnchor)
                    normalized = self._vi_selection_text(yank_cursor)
                    yank_cursor.removeSelectedText()
                    self.setTextCursor(yank_cursor)
                    if normalized:
                        self._vi_clipboard = normalized
                        self._system_clipboard_set(normalized)
                return
            # Check if we're right after a link's closing sentinel
            if rel_pos > 0 and (rel_pos - 1) < len(text) and text[rel_pos - 1] == LINK_SENTINEL:
                # Find if this is a closing sentinel of a link
                link_range = self._link_range_in_block(text, rel_pos - 1)
                if link_range:
                    link_start, link_end = link_range
                    yank_cursor = QTextCursor(block)
                    yank_cursor.setPosition(block.position() + link_start)
                    yank_cursor.setPosition(block.position() + link_end, QTextCursor.KeepAnchor)
                    normalized = self._vi_selection_text(yank_cursor)
                    yank_cursor.removeSelectedText()
                    self.setTextCursor(yank_cursor)
                    if normalized:
                        self._vi_clipboard = normalized
                        self._system_clipboard_set(normalized)
                return
        
        cursor.beginEditBlock()
        text = ""
        if cursor.hasSelection():
            text = self._vi_selection_as_markdown(cursor) or ""
            cursor.removeSelectedText()
        else:
            cursor.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor)
            sel_text = self._vi_selection_as_markdown(cursor)
            text = sel_text if sel_text is not None else cursor.selectedText()
            if text:
                cursor.removeSelectedText()
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        normalized = text.replace("\u2029", "\n") if text else ""
        if normalized:
            self._vi_clipboard = normalized
            self._system_clipboard_set(normalized)

    def _vi_insert_text(self, text: str) -> None:
        if not text:
            return
        # Keep vi-mode paste aligned with Ctrl+V behavior.
        self._insert_markdown_text(text)

    def _vi_insert_hr(self) -> None:
        """Insert a horizontal rule on the current line (vi '-' command)."""
        cursor = self.textCursor()
        block = cursor.block()
        rel_pos = cursor.position() - block.position()
        if rel_pos == 0 and block.text().strip() == "":
            cursor.movePosition(QTextCursor.StartOfLine)
            cursor.movePosition(QTextCursor.EndOfLine, QTextCursor.KeepAnchor)
            cursor.insertText("---")
            self.setTextCursor(cursor)

    def _vi_paste_buffer(self) -> Optional[str]:
        sys_clip = self._clipboard_markdown_payload()
        if sys_clip:
            self._vi_clipboard = sys_clip
        if not self._vi_clipboard:
            return None
        self._vi_insert_text(self._vi_clipboard)
        return self._vi_clipboard

    def _vi_delete_line(self) -> None:
        cursor = self.textCursor()
        cursor.beginEditBlock()
        cursor.select(QTextCursor.LineUnderCursor)
        cursor.removeSelectedText()
        if not cursor.atEnd():
            cursor.deleteChar()
        cursor.endEditBlock()
        self.setTextCursor(cursor)
    
    def _vi_delete_selection_or_line(self) -> None:
        """Delete current selection; if none, delete the current line. Does not yank."""
        cursor = self.textCursor()
        cursor.beginEditBlock()
        if cursor.hasSelection():
            cursor.removeSelectedText()
        else:
            cursor.select(QTextCursor.LineUnderCursor)
            cursor.removeSelectedText()
            if not cursor.atEnd():
                cursor.deleteChar()
        cursor.endEditBlock()
        self.setTextCursor(cursor)

    def _vi_open_line_below(self) -> None:
        cursor = self.textCursor()
        was_hr = cursor.block().text().strip() in ("---", "***", "___")
        cursor.movePosition(QTextCursor.EndOfLine)
        self.setTextCursor(cursor)
        if not self._handle_enter_indent_same_level():
            cursor = self.textCursor()
            cursor.insertBlock()
            self.setTextCursor(cursor)
        if was_hr:
            cursor = self.textCursor()
            self._reset_insert_format(cursor)
            # Clear block-level margins inherited from the HR block
            block_fmt = cursor.blockFormat()
            block_fmt.setTopMargin(0)
            block_fmt.setBottomMargin(0)
            cursor.setBlockFormat(block_fmt)
            self.setTextCursor(cursor)
            QTimer.singleShot(0, self._refresh_hr_selections)
        self._enter_vi_insert_mode()

    def _vi_open_line_above(self) -> None:
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()
        was_hr = text.strip() in ("---", "***", "___")
        indent = text[: len(text) - len(text.lstrip(" \t"))]
        cursor.beginEditBlock()
        cursor.movePosition(QTextCursor.StartOfLine)
        cursor.insertText(f"{indent}\n")
        cursor.movePosition(QTextCursor.Up)
        cursor.movePosition(QTextCursor.StartOfLine)
        cursor.movePosition(QTextCursor.Right, QTextCursor.MoveAnchor, len(indent))
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        if was_hr:
            cursor = self.textCursor()
            self._reset_insert_format(cursor)
            # Clear block-level margins inherited from the HR block
            block_fmt = cursor.blockFormat()
            block_fmt.setTopMargin(0)
            block_fmt.setBottomMargin(0)
            cursor.setBlockFormat(block_fmt)
            self.setTextCursor(cursor)
            QTimer.singleShot(0, self._refresh_hr_selections)
        self._enter_vi_insert_mode()

    def _vi_insert_before_cursor(self) -> None:
        self._enter_vi_insert_mode()

    def _vi_insert_after_cursor(self) -> None:
        cursor = self.textCursor()
        if not cursor.atEnd():
            cursor.movePosition(QTextCursor.Right)
            self.setTextCursor(cursor)
        self._enter_vi_insert_mode()

    def _vi_repeat_last_edit(self) -> None:
        if self._vi_last_edit:
            self._vi_last_edit()

    def set_vi_mode(self, active: bool) -> None:
        """Enable or disable vi-mode cursor styling."""
        if active and not self._vi_feature_enabled:
            active = False
        if self._vi_mode_active == active:
            return
        self._vi_mode_active = active
        if active:
            if self._vi_saved_flash_time is None:
                try:
                    self._vi_saved_flash_time = QGuiApplication.cursorFlashTime()
                except Exception:
                    self._vi_saved_flash_time = 1000
            try:
                QGuiApplication.setCursorFlashTime(0)
            except Exception:
                pass
        else:
            if self._vi_saved_flash_time is not None:
                try:
                    QGuiApplication.setCursorFlashTime(self._vi_saved_flash_time)
                except Exception:
                    pass
            self._vi_saved_flash_time = None
            self._vi_last_cursor_pos = -1
        self.setCursorWidth(self._vi_block_cursor_width if active and self._vi_cursor_style == "block" else self._vi_default_cursor_width)
        self._update_vi_cursor()
        # Ensure editor focus when vi mode is toggled and no dialog is open
        if not self._dialog_block_input and not self.property("suppressViFocus"):
            self.setFocus()

    def set_vault_accent_color(self, accent: Optional[str]) -> None:
        """Update editor visuals that derive from the active vault accent."""
        normalized = (accent or "").strip() or None
        # Clear even when the literal accent is unchanged: a theme reload can
        # change the fallback color while no vault-specific accent is selected.
        self._vault_accent_color = normalized
        self._vi_cursor_color_cache = None
        if self._vi_mode_active:
            self._update_vi_cursor()

    def _maybe_update_vi_cursor(self) -> None:
        if (
            self._cursor_events_blocked
            or self._display_guard
            or self._suppress_vi_cursor
            or type(self)._LOAD_GUARD_DEPTH > 0
            or self._in_mode_window_transition()
        ):
            return
        if not self._vi_mode_active:
            return
        pos = self.textCursor().position()
        if pos == self._vi_last_cursor_pos:
            return
        self._vi_last_cursor_pos = pos
        self._update_vi_cursor()

    def _clamp_cursor(self, cursor: QTextCursor) -> QTextCursor:
        """Clamp cursor position to the document length to avoid out-of-range warnings."""
        try:
            length = len(self.toPlainText())
        except Exception:
            length = cursor.document().characterCount()
        safe = max(0, min(cursor.position(), max(0, length)))
        if safe != cursor.position():
            cursor.setPosition(safe)
        return cursor

    def _ensure_cursor_margin(self) -> None:
        """Keep the caret visible without treating a tall image as one giant caret."""
        if self._cursor_scroll_guard or self._cursor_events_blocked:
            return
        sb = self.verticalScrollBar()
        if not sb:
            return
        rect = self.cursorRect()
        viewport = self.viewport()
        if not viewport:
            return
        view_h = viewport.height()
        margin = 48
        # Image rows need centering rather than ordinary caret margins. Detect
        # them from document fragments: a 364 px image is still an image row on
        # a viewport tall enough that a height heuristic would miss it.
        if self._cursor_block_has_image(self.textCursor()):
            return
        lower_bound = max(margin, view_h - margin)
        if rect.bottom() > lower_bound:
            sb.setValue(min(sb.maximum(), sb.value() + rect.bottom() - lower_bound))

    def _stop_cursor_scroll_animation(self) -> None:
        animation = self._cursor_scroll_animation
        if animation is None:
            return
        if animation.state() == QPropertyAnimation.Running:
            animation.stop()
        self._cursor_scroll_animation = None
        animation.deleteLater()

    @staticmethod
    def _cursor_block_has_image(cursor: QTextCursor) -> bool:
        block = cursor.block()
        if not block.isValid():
            return False
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.isValid() and fragment.charFormat().isImageFormat():
                return True
            iterator += 1
        return False

    def _image_row_cursor_rect(self, cursor: QTextCursor) -> QRect:
        """Return the full visual-line rectangle for the cursor's image row."""
        row_cursor = QTextCursor(cursor.block())
        return self.cursorRect(row_cursor)

    def _animate_cursor_scroll(self, start_value: int, target: int) -> None:
        scrollbar = self.verticalScrollBar()
        target = max(scrollbar.minimum(), min(scrollbar.maximum(), int(target)))
        scrollbar.setValue(start_value)
        distance = abs(target - start_value)
        if distance <= 2 or not self.isVisible():
            scrollbar.setValue(target)
            return

        animation = QPropertyAnimation(scrollbar, b"value", self)
        animation.setStartValue(start_value)
        animation.setEndValue(target)
        animation.setDuration(min(240, max(100, int(distance * 0.5))))
        animation.setEasingCurve(QEasingCurve.OutCubic)
        animation.finished.connect(lambda: self._clear_cursor_scroll_animation(animation))
        self._cursor_scroll_animation = animation
        animation.start()

    def _move_cursor_vertically(
        self,
        operation: QTextCursor.MoveOperation,
        *,
        select: bool = False,
        count: int = 1,
    ) -> None:
        """Move vertically and smoothly reveal text or center an image row."""
        scrollbar = self.verticalScrollBar()
        viewport = self.viewport()
        if scrollbar is None or viewport is None:
            return

        self._stop_cursor_scroll_animation()
        start_value = scrollbar.value()
        cursor = self.textCursor()
        mode = QTextCursor.KeepAnchor if select else QTextCursor.MoveAnchor
        moved = False
        # QTextCursor.movePosition(op, mode, n) returns False unless all n
        # moves complete.  A page-wise vi command can request more logical
        # lines than exist on a visually tall, image-heavy page; keep the
        # valid partial movement instead of dropping the command entirely.
        for _ in range(max(1, count)):
            if not cursor.movePosition(operation, mode):
                break
            moved = True
        if not moved:
            return
        cursor = self._clamp_cursor(cursor)

        self._cursor_scroll_guard = True
        try:
            self.setTextCursor(cursor)
        finally:
            self._cursor_scroll_guard = False
        # setTextCursor() invokes Qt's built-in ensureCursorVisible(), which can
        # jump to the far side of a tall inline image. Convert the resulting
        # rectangle to document coordinates, restore the old viewport, and
        # calculate our own direction-aware destination.
        after_value = scrollbar.value()
        rect = self.cursorRect(cursor)
        view_h = max(1, viewport.height())
        margin = min(48, max(8, view_h // 4))
        if self._cursor_block_has_image(cursor):
            row_rect = self._image_row_cursor_rect(cursor)
            row_center_in_document = after_value + row_rect.center().y()
            target = row_center_in_document - (view_h / 2)
        elif operation == QTextCursor.Up:
            edge_in_view = rect.top()
            edge_in_document = after_value + edge_in_view
            target = min(start_value, edge_in_document - margin)
        else:
            edge_in_view = rect.bottom()
            edge_in_document = after_value + edge_in_view
            target = max(start_value, edge_in_document - (view_h - margin))
        target = max(scrollbar.minimum(), min(scrollbar.maximum(), int(round(target))))
        self._animate_cursor_scroll(start_value, target)

    def _clear_cursor_scroll_animation(self, animation: QPropertyAnimation) -> None:
        if self._cursor_scroll_animation is animation:
            self._cursor_scroll_animation = None
        animation.deleteLater()

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        # Direct manipulation always wins over a caret-follow animation.
        self._stop_cursor_scroll_animation()
        super().wheelEvent(event)

    def _in_mode_window_transition(self) -> bool:
        """Return True if the editor lives in a ModeWindow that isn't settled yet."""
        if getattr(self, "_suppress_link_scan", False):
            return True
        if getattr(self, "_overlay_transition", False):
            return True
        try:
            win = self.window()
        except Exception:
            return False
        if not win:
            return False
        try:
            if getattr(win.__class__, "__name__", "") == "ModeWindow":
                if not getattr(win, "_ready", True) or getattr(win, "_pending_close", False):
                    return True
            if hasattr(win, "_mode_window_pending") and getattr(win, "_mode_window_pending"):
                return True
        except Exception:
            return False
        return False

    def _update_vi_cursor(self) -> None:
        if (
            self._cursor_events_blocked
            or self._display_guard
            or self._suppress_vi_cursor
            or type(self)._LOAD_GUARD_DEPTH > 0
            or self._in_mode_window_transition()
        ):
            return
        self.setCursorWidth(
            self._vi_block_cursor_width
            if self._vi_mode_active and self._vi_cursor_style == "block"
            else self._vi_default_cursor_width
        )
        if not self._vi_mode_active:
            remaining = [
                s for s in self.extraSelections()
                if s.format.property(self._VI_EXTRA_KEY) is None
                and s.format.property(self._VI_LINE_EXTRA_KEY) is None
            ]
            self.setExtraSelections(remaining)
            self.viewport().update()
            return
        doc = self.document()
        if doc is None or doc.isEmpty():
            return
        cursor = self.textCursor()
        if cursor.hasSelection():
            remaining = [
                s for s in self.extraSelections()
                if s.format.property(self._VI_EXTRA_KEY) is None
                and s.format.property(self._VI_LINE_EXTRA_KEY) is None
            ]
            self.setExtraSelections(remaining)
            self.viewport().update()
            return
        accent_bg, accent_fg = self._vi_cursor_colors()
        existing = [
            s for s in self.extraSelections()
            if s.format.property(self._VI_EXTRA_KEY) is None
            and s.format.property(self._VI_LINE_EXTRA_KEY) is None
        ]
        extra = QTextEdit.ExtraSelection()
        if self._vi_cursor_style == "block":
            block_cursor = QTextCursor(cursor)
            if not block_cursor.atEnd():
                block_cursor.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor)
            extra.cursor = block_cursor
            fmt = extra.format
            fmt.setBackground(accent_bg)
            fmt.setForeground(accent_fg)
            fmt.setProperty(QTextFormat.FullWidthSelection, False)
            fmt.setProperty(self._VI_EXTRA_KEY, True)
            existing.append(extra)
        self.setExtraSelections(existing)
        self.viewport().update()

    def _vi_cursor_colors(self) -> tuple[QColor, QColor]:
        accent_value = (
            getattr(self, "_folder_navigator_vi_cursor_color", None)
            or self._vault_accent_color
            or theme_color("markdown_editor.vi_block_cursor.bg", "#b259ff").name()
        )
        cached = self._vi_cursor_color_cache
        if cached is not None and cached[0] == accent_value:
            return QColor(cached[1]), QColor(cached[2])
        accent = QColor(accent_value)
        if not accent.isValid():
            accent = QColor("#b259ff")
        luminance = (0.299 * accent.red()) + (0.587 * accent.green()) + (0.114 * accent.blue())
        foreground = QColor("#111111" if luminance >= 160 else "#ffffff")
        self._vi_cursor_color_cache = (accent_value, QColor(accent), QColor(foreground))
        return accent, foreground

    def set_folder_navigator_vi_cursor_color(self, color: str | None) -> None:
        candidate = QColor(str(color or ""))
        self._folder_navigator_vi_cursor_color = (
            candidate.name() if candidate.isValid() else None
        )
        self._vi_cursor_color_cache = None
        self._maybe_update_vi_cursor()

    def eventFilter(self, obj, event):  # type: ignore[override]
        if getattr(self, "_teardown_done", False):
            return False
        try:
            viewport = self.viewport()
        except Exception:
            viewport = None
        if viewport is not None and obj is viewport:
            if event.type() == QEvent.Paint and self._pending_keystroke_paint is not None:
                started_at, key, revision = self._pending_keystroke_paint
                self._pending_keystroke_paint = None
                ended_at = time.perf_counter()
                path = self._current_path
                fields = {
                    "key": key,
                    "revision_before": revision,
                    "revision_at_paint": int(self.document().revision()),
                    "document_blocks": int(self.document().blockCount()),
                }
                # Capture the timestamp now, but defer JSON/file I/O until this
                # paint event has been dispatched so profiling does not add to
                # the latency it is measuring.
                QTimer.singleShot(
                    0,
                    lambda start=started_at, end=ended_at, page=path, data=fields: emit_performance_span(
                        "editor.keystroke_to_paint_start",
                        start,
                        path=page,
                        fields=data,
                        ended_at=end,
                    ),
                )
            if self._cursor_events_blocked or self._display_guard or self._suppress_vi_cursor or self._in_mode_window_transition():
                return super().eventFilter(obj, event)
            # Cursor movement and mode/accent changes already update the extra
            # selection. Rebuilding it from Paint/UpdateRequest can recursively
            # schedule more viewport work on every frame.
            if event.type() in (QEvent.FocusIn, QEvent.FocusOut):
                if self._vi_mode_active:
                    self._update_vi_cursor()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):  # type: ignore[override]
        super().resizeEvent(event)
        self._hide_task_hover_edit_button()
        self.viewportResized.emit()
        # Reapply scroll-past-end margin on resize
        self._apply_scroll_past_end_margin()
        # Rebuild HR display lines for new viewport width (debounced)
        self._hr_resize_timer.start()
        if self._fit_inline_images and self._fitted_image_resources:
            self._fit_image_timer.start()

    def _to_display(self, text: str) -> str:
        def _symbol_for(state: str) -> str:
            return "☑" if state.strip().lower() == "x" else "☐"

        def _format_task_symbol(indent: str, symbol: str, body: str) -> str:
            body = (body or "").lstrip()
            spacer = "  " if not body else " "
            return f"{indent}{symbol}{spacer}{body}"

        def _md_repl(match: re.Match[str]) -> str:
            symbol = _symbol_for(match.group("state"))
            return _format_task_symbol(match.group(1), symbol, match.group("body"))

        def _symbol_repl(match: re.Match[str]) -> str:
            symbol = _symbol_for("x" if match.group(2) == "☑" else " ")
            return _format_task_symbol(match.group(1), symbol, match.group("body"))

        converted = TASK_LINE_PATTERN.sub(_md_repl, text)
        converted = PAREN_TASK_LINE_PATTERN.sub(_md_repl, converted)
        converted = SYMBOL_TASK_LINE_PATTERN.sub(_symbol_repl, converted)
        converted = HEADING_MARK_PATTERN.sub(self._encode_heading, converted)
        # Transform wiki-style links: [link|label] → sentinel + link + sentinel + label + sentinel
        converted = WIKI_LINK_STORAGE_PATTERN.sub(self._encode_wiki_link, converted)
        # Transform bullets: * → •
        converted = BULLET_STORAGE_PATTERN.sub(r"\1• ", converted)
        return converted

    def _from_display(self, text: str) -> str:
        # Restore wiki-style links: sentinel + link + sentinel + label + sentinel → [link|label]
        restored = WIKI_LINK_DISPLAY_PATTERN.sub(self._decode_wiki_link, text)
        # Drop duplicated link tails that sometimes get re-appended after decoding.
        def _dedupe_tail(m: re.Match[str]) -> str:
            link = m.group("link")
            label = m.group("label")
            tail = m.group("tail")
            if tail and link.endswith(tail):
                return f"[{link}|{label}]"
            return m.group(0)

        restored = WIKI_LINK_DUPLICATE_TAIL_PATTERN.sub(_dedupe_tail, restored)
        restored = HEADING_DISPLAY_PATTERN.sub(self._decode_heading, restored)
        # Compact parenthesized tasks are recognized by the editing UI too.
        # Normalize them for task lookup even before a space expands the marker.
        restored = re.sub(
            r"^([ \t]*)\([ \t]*([xX*]?)[ \t]*\)[ \t]*(.*)$",
            lambda m: f"{m.group(1)}- [{'x' if m.group(2).lower() in ('x', '*') else ' '}] {m.group(3)}",
            restored, flags=re.MULTILINE,
        )
        restored = SYMBOL_TASK_LINE_PATTERN.sub(
            lambda m: f"{m.group(1)}- [{'x' if m.group(2) == '☑' else ' '}] {m.group('body')}",
            restored,
        )
        # Restore bullets: • → *
        restored = BULLET_DISPLAY_PATTERN.sub(r"\1* ", restored)
        # SAFETY: Remove any remaining stray sentinel characters that weren't at line start
        # This prevents corrupted sentinels from being saved to disk
        restored = STRAY_SENTINEL_PATTERN.sub("", restored)
        return restored

    def _sanitize_input_markdown(self, text: str) -> str:
        """Remove rogue sentinel characters from input markdown while preserving valid heading sentinels.
        
        When pasting text copied from within the editor, we want to preserve heading sentinels
        that are at the start of lines (legitimate heading structure). However, sentinel
        characters embedded in the middle of text (corrupted/rogue) should be stripped.
        
        This allows copying blocks with headings to work correctly while still protecting
        against sentinel corruption from other sources.
        """
        # Normalize clipboard control/format characters early.
        cleaned = self._strip_problematic_control_chars(text)
        # Remove invisible characters that can destabilize parsing.
        cleaned = re.sub(r"[\u2028]", "", cleaned)
        # Strip link sentinels from pasted input; those should only exist in display text.
        cleaned = cleaned.replace(LINK_SENTINEL, "")
        # Preserve heading sentinels only at line start; drop rogue embedded ones.
        cleaned = ROGUE_SENTINEL_PATTERN.sub("", cleaned)
        # Remove any other private-use glyphs while preserving valid heading sentinels.
        heading_set = set(HEADING_SENTINEL_CHARS)
        cleaned = "".join(
            ch
            for ch in cleaned
            if not (0xE000 <= ord(ch) <= 0xF8FF and ch not in heading_set)
        )
        return cleaned
    
    def _encode_heading(self, match: re.Match[str]) -> str:
        indent, hashes, _, body = match.groups()
        level = min(len(hashes), HEADING_MAX_LEVEL)
        sentinel = heading_sentinel(level)
        return f"{indent}{sentinel}{body}"

    def _decode_heading(self, match: re.Match[str]) -> str:
        indent, marker, body = match.groups()
        level = heading_level_from_char(marker)
        if not level:
            return match.group(0)
        clean_body = body.lstrip()
        spacer = " " if clean_body else ""
        hashes = "#" * level
        return f"{indent}{hashes}{spacer}{clean_body}"

    def _encode_wiki_link(self, match: re.Match[str]) -> str:
        """Convert [link|label] to hidden format, preserving empty-label marker."""
        link = match.group("link")
        label = match.group("label")
        if not label:
            # Inject a trailing pipe so plain-text round trips keep the wiki delimiter.
            return f"{LINK_SENTINEL}{link}|{LINK_SENTINEL}{LINK_SENTINEL}"
        return f"{LINK_SENTINEL}{link}{LINK_SENTINEL}{label}{LINK_SENTINEL}"

    def _decode_wiki_link(self, match: re.Match[str]) -> str:
        """Convert hidden format sentinel+link+sentinel+label+sentinel back to [link|label]"""
        link = match.group("link")
        label = match.group("label")
        if not label and link.endswith("|"):
            link = link[:-1]
        return f"[{link}|{label}]"

    def refresh_heading_outline(self) -> None:
        """Force computation of heading outline immediately."""
        self._emit_heading_outline()

    def _schedule_heading_outline(self) -> None:
        if self._display_guard:
            return
        self._heading_timer.start()

    @staticmethod
    def _block_can_affect_outline(text: str) -> bool:
        stripped = (text or "").lstrip()
        if not stripped:
            return False
        if stripped.strip() in ("---", "***", "___"):
            return True
        return bool(heading_level_from_char(stripped[0]) or HEADING_MARK_PATTERN.match(text))

    def _changed_block_numbers(
        self,
        position: int,
        chars_added: int,
        *,
        include_neighbors: bool = True,
    ) -> set[int]:
        doc = self.document()
        if doc is None or doc.blockCount() <= 0:
            return set()
        max_position = max(0, doc.characterCount() - 1)
        start = doc.findBlock(min(max(0, position), max_position))
        end_position = min(max_position, max(0, position) + max(1, chars_added))
        end = doc.findBlock(end_position)
        if not start.isValid():
            start = doc.firstBlock()
        if not end.isValid():
            end = start
        neighbor = 1 if include_neighbors else 0
        first_number = max(0, start.blockNumber() - neighbor)
        last_number = min(doc.blockCount() - 1, end.blockNumber() + neighbor)
        return set(range(first_number, last_number + 1))

    def _on_document_contents_change(self, position: int, chars_removed: int, chars_added: int) -> None:
        """Invalidate only document-derived UI state affected by an edit."""
        if (
            self._display_guard
            or self._hanging_indent_guard
            or self._hr_applying_block_formats
            or self._mutations_blocked()
        ):
            return
        changed_blocks = self._changed_block_numbers(position, chars_added)
        if not changed_blocks:
            return
        self._pending_hr_block_numbers.update(changed_blocks)

        doc = self.document()
        exact_changed_blocks = self._changed_block_numbers(
            position,
            chars_added,
            include_neighbors=False,
        )
        cached_outline_blocks = {
            max(0, int(entry.get("line", 1)) - 1)
            for entry in self._heading_outline
        }
        changed_can_create_outline = any(
            self._block_can_affect_outline(doc.findBlockByNumber(number).text())
            for number in exact_changed_blocks
            if doc.findBlockByNumber(number).isValid()
        )
        block_structure_changed = int(doc.blockCount()) != int(self._last_block_count)
        cached_outline_touched = bool(cached_outline_blocks.intersection(exact_changed_blocks))
        later_outline_shifted = chars_added != chars_removed and any(
            int(entry.get("position", 0)) >= position for entry in self._heading_outline
        )
        if (
            block_structure_changed
            or cached_outline_touched
            or changed_can_create_outline
            or later_outline_shifted
        ):
            self._pending_edit_heading_refresh = True
        # One trailing-edge callback handles both derived views after a typing
        # burst instead of waking separate HR and outline timers.
        self._document_scan_timer.start()

    def _flush_document_change_scans(self) -> None:
        refresh_heading = self._pending_edit_heading_refresh
        self._pending_edit_heading_refresh = False
        self._refresh_pending_hr_selections()
        if refresh_heading:
            self._emit_heading_outline()

    def _schedule_hr_selections(self) -> None:
        if self._mutations_blocked():
            return
        if not self._pending_hr_block_numbers:
            self._pending_hr_block_numbers.update(
                self._changed_block_numbers(self.textCursor().position(), 0)
            )
        # Restarting makes this a trailing-edge debounce for rapid typing.
        self._hr_timer.start()

    def _refresh_pending_hr_selections(self) -> None:
        block_numbers = set(self._pending_hr_block_numbers)
        self._pending_hr_block_numbers.clear()
        if block_numbers:
            self._refresh_hr_selections(block_numbers=block_numbers)

    def _refresh_hr_selections(
        self,
        load_token: Optional[int] = None,
        *,
        block_numbers: Optional[set[int]] = None,
    ) -> None:
        if not self._editor_alive:
            return
        if self._suppress_paint and not self.isVisible() and not self._suppress_paint_depth:
            self._hr_retry_timer.stop()
            self._hr_refresh_retry_pending = False
            return
        if not self._is_current_load_token(load_token):
            self._hr_refresh_retry_pending = False
            self._hr_refresh_retry_token = None
            self._hr_refresh_retry_blocks = None
            return
        if self._mutations_blocked():
            self._schedule_hr_retry(load_token, block_numbers)
            return
        if self._post_load_paint_guard_active():
            self._schedule_hr_retry(load_token, block_numbers)
            return
        self._hr_refresh_retry_pending = False
        self._hr_refresh_retry_token = None
        self._hr_refresh_retry_blocks = None
        doc = self.document()
        if doc is None:
            return
        scan_started_at = performance_start()
        selections: list[QTextEdit.ExtraSelection] = []
        if block_numbers is None:
            scan_numbers = list(range(doc.blockCount()))
            self._pending_hr_block_numbers.clear()
        else:
            scan_numbers = sorted(
                number for number in block_numbers if 0 <= number < doc.blockCount()
            )
        self._hr_applying_block_formats = True
        try:
            for number in scan_numbers:
                block = doc.findBlockByNumber(number)
                if not block.isValid():
                    continue
                is_hr = block.text().strip() in ("---", "***", "___")
                if is_hr:
                    cursor = QTextCursor(block)
                    # Do NOT select text — FullWidthSelection only paints across
                    # the entire viewport when the cursor has no active selection.
                    sel = QTextEdit.ExtraSelection()
                    sel.cursor = cursor
                    fmt = sel.format
                    fmt.setBackground(self._hr_line_color)
                    fmt.setProperty(QTextFormat.FullWidthSelection, True)
                    fmt.setProperty(self._HR_EXTRA_KEY, True)
                    selections.append(sel)
                    block_fmt = block.blockFormat()
                    needs_update = (
                        int(block_fmt.topMargin()) != self._hr_block_margin_px
                        or int(block_fmt.bottomMargin()) != self._hr_block_margin_px
                    )
                    if needs_update:
                        block_fmt.setTopMargin(self._hr_block_margin_px)
                        block_fmt.setBottomMargin(self._hr_block_margin_px)
                        cursor.setBlockFormat(block_fmt)
                else:
                    block_fmt = block.blockFormat()
                    if block_fmt.topMargin() or block_fmt.bottomMargin():
                        cursor = QTextCursor(block)
                        block_fmt.setTopMargin(0)
                        block_fmt.setBottomMargin(0)
                        cursor.setBlockFormat(block_fmt)

            existing: list[QTextEdit.ExtraSelection] = []
            for selection in self.extraSelections():
                if selection.format.property(self._HR_EXTRA_KEY) is None:
                    existing.append(selection)
                    continue
                if block_numbers is not None:
                    selection_block = selection.cursor.block()
                    if selection_block.isValid() and selection_block.blockNumber() not in block_numbers:
                        existing.append(selection)
            existing.extend(selections)
            self.setExtraSelections(existing)
        finally:
            self._hr_applying_block_formats = False
        if scan_started_at is not None:
            emit_performance_span(
                "editor.horizontal_rule_scan",
                scan_started_at,
                path=self._current_path,
                fields={
                    "document_blocks": int(doc.blockCount()),
                    "horizontal_rules": len(selections),
                    "scanned_blocks": len(scan_numbers),
                    "incremental": block_numbers is not None,
                },
            )

    def _schedule_hr_retry(
        self,
        load_token: Optional[int] = None,
        block_numbers: Optional[set[int]] = None,
    ) -> None:
        if self._hr_refresh_retry_pending:
            if self._hr_refresh_retry_blocks is not None and block_numbers is not None:
                self._hr_refresh_retry_blocks.update(block_numbers)
            else:
                self._hr_refresh_retry_blocks = None
            return
        self._hr_refresh_retry_pending = True
        self._hr_refresh_retry_token = load_token
        self._hr_refresh_retry_blocks = None if block_numbers is None else set(block_numbers)
        self._hr_retry_timer.start()

    def _retry_refresh_hr(self, load_token: Optional[int] = None) -> None:
        if not Shiboken.isValid(self):
            return
        retry_token = self._hr_refresh_retry_token if load_token is None else load_token
        if not self._is_current_load_token(retry_token):
            self._hr_refresh_retry_pending = False
            self._hr_refresh_retry_token = None
            return
        self._hr_refresh_retry_pending = False
        self._hr_refresh_retry_token = None
        retry_blocks = self._hr_refresh_retry_blocks
        self._hr_refresh_retry_blocks = None
        self._refresh_hr_selections(load_token=retry_token, block_numbers=retry_blocks)

    def apply_hr_line_height(self) -> None:
        """Reload HR line height from preferences and refresh the display."""
        pt = config.load_hr_line_height()
        self.highlighter._hr_line_height_pt = pt
        self.highlighter.hr_hidden_format.setFontPointSize(pt)
        self.highlighter.rehighlight()
        self._refresh_hr_selections()

    def _reset_insert_format(self, cursor: QTextCursor) -> None:
        fmt = QTextCharFormat()
        cursor.setCharFormat(fmt)
        cursor.setBlockCharFormat(fmt)
        self.setCurrentCharFormat(fmt)

    @measure_performance("editor.heading_outline_scan")
    def _emit_heading_outline(self) -> None:
        self._pending_edit_heading_refresh = False
        outline: list[dict] = []
        block = self.document().firstBlock()
        while block.isValid():
            text = block.text()
            stripped = text.lstrip()
            if stripped.strip() in ("---", "***", "___"):
                outline.append(
                    {
                        "level": 1,
                        "title": "---",
                        "line": block.blockNumber() + 1,
                        "position": block.position(),
                        "type": "hr",
                    }
                )
                block = block.next()
                continue
            if stripped:
                level = heading_level_from_char(stripped[0])
                title = None
                if not level:
                    match = HEADING_MARK_PATTERN.match(text)
                    if match:
                        hashes = match.group(2)
                        title = match.group(4).strip()
                        level = min(len(hashes), HEADING_MAX_LEVEL)
                else:
                    title = stripped[1:].strip()
                if level:
                    cursor = QTextCursor(block)
                    outline.append(
                        {
                            "level": level,
                            "title": title,
                            "line": block.blockNumber() + 1,
                            "position": cursor.position(),
                        }
                    )
            block = block.next()
        self._heading_outline = outline
        self._last_block_count = self.document().blockCount()
        self.headingsChanged.emit(outline)

    def jump_to_anchor(self, anchor: str) -> bool:
        slug = heading_slug(anchor)
        if not slug:
            return False
        # Page loads and edits refresh the outline on a timer. A link can be
        # followed before that scan, when cached positions still describe the
        # previous document (even if it has a heading with the same title).
        self.refresh_heading_outline()
        for entry in self._heading_outline:
            if heading_slug(entry.get("title", "")) == slug:
                cursor = self.textCursor()
                cursor.setPosition(int(entry.get("position", 0)))
                self.setTextCursor(cursor)
                self.ensureCursorVisible()
                return True
        return False

    def current_heading_slug(self) -> Optional[str]:
        """Return slug of heading on current line, if any."""
        if not self._heading_outline:
            return None
        line_no = self.textCursor().blockNumber() + 1
        for entry in self._heading_outline:
            if int(entry.get("line", 0)) == line_no:
                slug = heading_slug(entry.get("title", ""))
                return slug or None
        return None

    def current_heading_text(self) -> Optional[str]:
        """Return original text of heading on current line, if any."""
        if not self._heading_outline:
            return None
        line_no = self.textCursor().blockNumber() + 1
        for entry in self._heading_outline:
            if int(entry.get("line", 0)) == line_no:
                return entry.get("title", "") or None
        return None

    def _heading_text_for_cursor(self, cursor: QTextCursor) -> Optional[str]:
        if not cursor:
            return None
        block = cursor.block()
        if not block.isValid():
            return None
        text = block.text()
        stripped = text.lstrip()
        if not stripped:
            return None
        if stripped.strip() in ("---", "***", "___"):
            return None
        level = heading_level_from_char(stripped[0])
        title = None
        if not level:
            match = HEADING_MARK_PATTERN.match(text)
            if match:
                hashes = match.group(2)
                title = match.group(4).strip()
                level = min(len(hashes), HEADING_MAX_LEVEL)
        else:
            title = stripped[1:].strip()
        if level and title:
            return title
        return None

    def _refresh_display(self) -> None:
        """Force full document re-render to apply display transformations.
        
        This converts storage format (markdown syntax) to display format (with hidden syntax).
        Used after inserting/editing links or pasting content that may contain links.
        """
        scroll_bar = self.verticalScrollBar()
        h_scroll_bar = self.horizontalScrollBar()
        old_v_scroll = scroll_bar.value() if self._is_alive(scroll_bar) else 0
        old_h_scroll = h_scroll_bar.value() if self._is_alive(h_scroll_bar) else 0
        old_cursor = QTextCursor(self.textCursor())
        try:
            old_cursor_y = self.cursorRect(old_cursor).top()
        except Exception:
            old_cursor_y = 0

        self._display_guard = True
        current_text = self.toPlainText()
        # Preserve inline image fragments when rebuilding display after paste/link edits.
        # QTextEdit plain text contains object-replacement chars for images, so we need
        # the document-aware markdown conversion path in that case.
        if "\ufffc" in current_text:
            storage_text = self._doc_to_markdown()
            storage_text = self._normalize_markdown_images(storage_text)
            storage_text = self._from_display(storage_text)
        else:
            # First convert FROM display back to storage (in case text is already
            # partially in display format)
            storage_text = self._from_display(current_text)
        # Convert +CamelCase links immediately so display is updated without waiting for save
        storage_text = self._convert_camelcase_links(storage_text)
        storage_text = self._wrap_plain_http_links(storage_text)
        # Then convert to display format
        display_text = self._to_display(storage_text)
        old_cursor_pos = self.textCursor().position()
        doc = self.document()
        replace_cursor = QTextCursor(doc)
        replace_cursor.beginEditBlock()
        replace_cursor.select(QTextCursor.Document)
        replace_cursor.insertText(display_text)
        replace_cursor.endEditBlock()
        # Restore cursor position (approximately)
        new_cursor = self.textCursor()
        new_cursor.setPosition(min(old_cursor_pos, len(display_text)))
        self.setTextCursor(new_cursor)
        # Keep viewport stable after whole-document replacement (prevents jumpy paste UX).
        if self._is_alive(scroll_bar):
            try:
                new_cursor_y = self.cursorRect(new_cursor).top()
                target_scroll = old_v_scroll + (new_cursor_y - old_cursor_y)
                target_scroll = max(scroll_bar.minimum(), min(scroll_bar.maximum(), target_scroll))
                scroll_bar.setValue(target_scroll)
            except Exception:
                scroll_bar.setValue(old_v_scroll)
        if self._is_alive(h_scroll_bar):
            try:
                h_scroll_bar.setValue(old_h_scroll)
            except Exception:
                pass
        # If caret somehow ended up outside view, bring it back so user sees pasted link location.
        try:
            cursor_rect = self.cursorRect(new_cursor)
            if not self.viewport().rect().intersects(cursor_rect):
                self.ensureCursorVisible()
        except Exception:
            pass
        self._render_images(display_text)
        self._display_guard = False
        self._schedule_heading_outline()
        self._apply_scroll_past_end_margin()
        self._apply_scroll_past_end_margin()

    def _enforce_display_symbols(self) -> None:
        """Normalize display formatting on the current line only.

        Avoid full-document rewrites to preserve inline image fragments and
        prevent cursor jumps or spurious newlines when typing.
        """
        if self._display_guard or self._enforce_display_guard:
            return
        self._enforce_display_guard = True
        try:
            cursor = self.textCursor()
            block = cursor.block()
            if not block.isValid():
                return

            original = block.text()

            # 1) Normalize checkbox syntax to display symbols.
            def _symbol_for(state: str) -> str:
                normalized = state.strip().lower()
                return "☑" if normalized in ("x", "*") else "☐"

            def _format_task_symbol(indent: str, symbol: str, body: str) -> str:
                body = (body or "").lstrip()
                spacer = "  " if not body else " "
                return f"{indent}{symbol}{spacer}{body}"

            def md_repl(match: re.Match[str]) -> str:
                symbol = _symbol_for(match.group("state") or " ")
                return _format_task_symbol(match.group(1), symbol, match.group("body"))

            def symbol_repl(match: re.Match[str]) -> str:
                symbol = _symbol_for("x" if match.group(2) == "☑" else " ")
                # Keep spaces the user is typing after a checkbox. Only repair
                # a missing separator so storage and task lookup agree.
                return f"{match.group(1)}{symbol}{match.group(3) or ' '}{match.group('body')}"

            line = original
            shortcut_match = PAREN_TASK_LINE_PATTERN.match(line)
            if shortcut_match:
                symbol = _symbol_for(shortcut_match.group("state") or " ")
                line = _format_task_symbol(
                    shortcut_match.group(1) or "",
                    symbol,
                    shortcut_match.group("body") or "",
                )

            line = TASK_LINE_PATTERN.sub(md_repl, line)
            line = PAREN_TASK_LINE_PATTERN.sub(md_repl, line)
            line = SYMBOL_TASK_LINE_PATTERN.sub(symbol_repl, line)

            # 2) Heading marks: #'s → sentinel on this line only (unless actively editing)
            delay_heading_render = False
            if HEADING_MARK_PATTERN.match(line):
                if self._is_code_block_line(block):
                    delay_heading_render = True
                else:
                    stripped = line.lstrip()
                    # Keep hashes visible while the cursor is on this line; render after Enter.
                    if not (stripped and heading_level_from_char(stripped[0])):
                        delay_heading_render = True
            if not delay_heading_render:
                line = HEADING_MARK_PATTERN.sub(self._encode_heading, line)

            # 3) Wiki-style links: [link|label] → sentinel + link + sentinel + label + sentinel
            line = WIKI_LINK_STORAGE_PATTERN.sub(self._encode_wiki_link, line)
            
            # 4) Bullet conversion: Convert "* " at start of line (after whitespace) to bullet
            # Only convert when user types "* " followed by space
            stripped = line.lstrip()
            if stripped.startswith("* ") and len(stripped) > 2:
                # Check if this is a new bullet being typed (cursor should be after "* ")
                abs_pos = cursor.position()
                line_start = block.position()
                rel_pos = abs_pos - line_start
                indent = line[:len(line) - len(stripped)]
                bullet_pos = len(indent) + 2  # Position after "* "
                
                # Only convert if cursor is near the bullet marker position
                # This prevents conversion when just navigating through existing bullets
                if abs(rel_pos - bullet_pos) <= 2:
                    # Convert the * to a bullet point (•)
                    line = indent + "• " + stripped[2:]

            if line == original:
                # Even if text is unchanged, ensure hanging indent matches current line type
                is_bullet, bullet_indent, _ = self._is_bullet_line(line)
                is_dash, dash_indent, _ = self._is_dash_line(line)
                is_task, task_indent, _, _ = self._is_task_line(line)
                if is_bullet:
                    self._apply_hanging_indent(block, bullet_indent, "• ")
                elif is_dash:
                    self._apply_hanging_indent(block, dash_indent, "- ")
                elif is_task:
                    marker = "☑ " if line.strip().startswith("☑") else "☐ "
                    self._apply_hanging_indent(block, task_indent, marker)
                else:
                    self._clear_hanging_indent(block)
                
                # Force rehighlight to ensure sentinels stay hidden
                # This is especially important after deletions where formatting may be lost
                if LINK_SENTINEL in line:
                    self.highlighter.rehighlightBlock(block)
                return

            # Preserve caret relative to line start when updating display line.
            abs_pos = cursor.position()
            line_start = block.position()
            rel_pos = max(0, abs_pos - line_start)
            delta = len(line) - len(original)

            self._display_guard = True
            try:
                line_cursor = QTextCursor(block)
                line_cursor.select(QTextCursor.LineUnderCursor)
                line_cursor.insertText(line)

                new_block = self.document().findBlock(line_start)
                new_len = max(0, new_block.length() - 1)
                new_rel = min(max(0, rel_pos + delta), new_len)
                new_abs = line_start + new_rel
                c = self.textCursor()
                c.setPosition(new_abs)
                self.setTextCursor(c)

                is_bullet, bullet_indent, _ = self._is_bullet_line(line)
                is_dash, dash_indent, _ = self._is_dash_line(line)
                is_task, task_indent, _, _ = self._is_task_line(line)
                if is_bullet:
                    self._apply_hanging_indent(block, bullet_indent, "• ")
                elif is_dash:
                    self._apply_hanging_indent(block, dash_indent, "- ")
                elif is_task:
                    marker = "☑ " if line.strip().startswith("☑") else "☐ "
                    self._apply_hanging_indent(block, task_indent, marker)
                else:
                    self._clear_hanging_indent(block)
            finally:
                self._display_guard = False
            self._schedule_heading_outline()
        finally:
            self._enforce_display_guard = False
    
    def _check_block_count_change(self) -> None:
        """Check for block count changes (lines added/deleted)."""
        if self._block_count_guard or self._processing_inline_trigger or self._display_guard:
            return
        self._block_count_guard = True
        try:
            # QSyntaxHighlighter automatically invalidates the changed blocks.
            # Calling rehighlight() here adds a second, whole-document pass to a
            # common typing operation whenever Enter/Backspace changes line count.
            self._last_block_count = self.document().blockCount()
        finally:
            self._block_count_guard = False

    def _restore_cursor_position(self, position: int) -> None:
        cursor = self.textCursor()
        cursor.setPosition(min(position, len(self.toPlainText())))
        self.setTextCursor(cursor)

    def _apply_hanging_indent(self, block, indent: str, marker: str) -> None:
        """Indent wrapped lines to start after bullet/task markers."""
        if not block or not block.isValid():
            return
        # Prevent recursion - setBlockFormat can trigger events on Windows
        # that may call back into formatting code
        if self._display_guard or self._hanging_indent_guard:
            return
        fm = self.fontMetrics()
        # Calculate tab width properly for hanging indent
        # Replace tabs with equivalent spaces for consistent rendering
        tab_width = self.tabStopDistance()
        char_width = fm.horizontalAdvance(" ")
        spaces_per_tab = int(tab_width / char_width) if char_width > 0 else 4
        indent_visual = indent.replace("\t", " " * spaces_per_tab)
        
        left_margin = fm.horizontalAdvance(indent_visual + marker)
        text_indent = -left_margin
        fmt = block.blockFormat()
        if fmt.leftMargin() == left_margin and fmt.textIndent() == text_indent:
            return
        fmt.setLeftMargin(left_margin)
        fmt.setTextIndent(text_indent)
        self._hanging_indent_guard = True
        try:
            cursor = QTextCursor(block)
            cursor.setBlockFormat(fmt)
        finally:
            self._hanging_indent_guard = False

    def _clear_hanging_indent(self, block) -> None:
        if not block or not block.isValid():
            return
        # Prevent recursion - setBlockFormat can trigger events on Windows
        # that may call back into formatting code
        if self._display_guard or self._hanging_indent_guard:
            return
        fmt = block.blockFormat()
        if fmt.leftMargin() == 0 and fmt.textIndent() == 0:
            return
        fmt.setLeftMargin(0)
        fmt.setTextIndent(0)
        self._hanging_indent_guard = True
        try:
            cursor = QTextCursor(block)
            cursor.setBlockFormat(fmt)
        finally:
            self._hanging_indent_guard = False

    def _finalize_heading_block(self, block) -> None:
        """Render a plain '# ' heading line into display form once editing is done.
        
        CRITICAL: This function converts markdown headings (# Text) back to internal
        sentinel format (SENTINEL+Text) after editing. If this fails or is interrupted,
        sentinel characters can leak into the visible text and corrupt the editor.
        
        We protect against this by:
        1. Always clearing _pending_heading_* state before returning
        2. Wrapping the conversion in try/except to ensure state cleanup
        3. Clearing state on file load (set_markdown) and document replacement
        """
        if self._display_guard or not block or not block.isValid():
            return
        
        try:
            if self._is_code_block_line(block):
                self._pending_heading_block_num = None
                self._pending_heading_level = None
                return
            text = block.text()
            if not text:
                return
            stripped = text.lstrip()
            # Skip if already rendered (sentinel present)
            if stripped and heading_level_from_char(stripped[0]):
                self._pending_heading_block_num = None
                self._pending_heading_level = None
                return
            converted = HEADING_MARK_PATTERN.sub(self._encode_heading, text)
            if converted == text:
                if (
                    self._pending_heading_block_num is None
                    or self._pending_heading_level is None
                    or block.blockNumber() != self._pending_heading_block_num
                ):
                    return
                if not stripped:
                    self._pending_heading_block_num = None
                    self._pending_heading_level = None
                    return
                if stripped.startswith("```"):
                    self._pending_heading_block_num = None
                    self._pending_heading_level = None
                    return
                indent = text[: len(text) - len(stripped)]
                if stripped.startswith("#"):
                    hashes = len(stripped) - len(stripped.lstrip("#"))
                    body = stripped[hashes:].lstrip()
                    if 1 <= hashes <= HEADING_MAX_LEVEL:
                        level = hashes
                    else:
                        level = self._pending_heading_level
                    converted = f"{indent}{heading_sentinel(level)}{body}"
                else:
                    converted = f"{indent}{heading_sentinel(self._pending_heading_level)}{stripped}"

            current = self.textCursor()
            current_pos = current.position()
            block_start = block.position()
            delta = len(converted) - len(text)

            self._display_guard = True
            try:
                line_cursor = QTextCursor(block)
                line_cursor.select(QTextCursor.LineUnderCursor)
                line_cursor.insertText(converted)
            finally:
                self._display_guard = False
                # CRITICAL: Always clear state even if insertion fails
                self._pending_heading_block_num = None
                self._pending_heading_level = None

            if delta and current_pos > block_start + len(text):
                new_cursor = self.textCursor()
                new_cursor.setPosition(max(block_start, current_pos + delta))
                self.setTextCursor(new_cursor)
            self._schedule_heading_outline()
        except Exception as e:
            # SAFETY: If anything goes wrong, clear the state to prevent corruption
            logger.error(f"Error finalizing heading block: {e}", exc_info=True)
            self._pending_heading_block_num = None
            self._pending_heading_level = None
    
    # --- Bullet list handling ---
    
    def _is_bullet_line(self, text: str) -> tuple[bool, str, str]:
        """Check if line is a bullet and return (is_bullet, indent, content_after_bullet).
        
        Returns:
            (True, indent_str, content) if bullet line
            (False, "", "") otherwise
        """
        stripped = text.lstrip()
        indent = text[:len(text) - len(stripped)]
        
        # Check for bullet patterns: "• " or "* " only (exclude -/+ to avoid false bullets)
        if stripped.startswith(("• ", "* ")):
            content = stripped[2:]
            return (True, indent, content)
        
        return (False, "", "")

    def _is_dash_line(self, text: str) -> tuple[bool, str, str]:
        """Check if line is a dash list entry: leading '-' plus a space."""
        stripped = text.lstrip()
        indent = text[:len(text) - len(stripped)]
        if stripped.startswith("- ") and not stripped.startswith("--") and not stripped.startswith("- ["):
            return True, indent, stripped[2:]
        return False, "", ""

    def _list_line_info(self, text: str) -> tuple[str, str, str]:
        """Return (kind, indent, remainder) where kind is bullet/dash/task/other."""
        is_task, indent, _, _ = self._is_task_line(text)
        if is_task:
            return "task", indent, text[len(indent):]
        is_bullet, indent, _ = self._is_bullet_line(text)
        if is_bullet:
            return "bullet", indent, text[len(indent):]
        is_dash, indent, _ = self._is_dash_line(text)
        if is_dash:
            return "dash", indent, text[len(indent):]
        return "other", "", text

    def _list_children_blocks(self, block, current_indent_len: int):
        """Collect immediately following list blocks that are more indented than current.

        Non-list lines with greater indent are skipped but allow traversal to continue,
        so grandchildren separated by blank/indented lines still move with the parent.
        """
        children = []
        next_block = block.next()
        while next_block.isValid():
            text = next_block.text()
            leading_ws = len(text) - len(text.lstrip(" \t"))
            kind, next_indent, remainder = self._list_line_info(text)
            if kind == "other":
                if leading_ws > current_indent_len:
                    next_block = next_block.next()
                    continue
                break
            if len(next_indent) > current_indent_len:
                children.append((next_block, kind, next_indent, remainder))
                next_block = next_block.next()
                continue
            break
        return children

    def _rewrite_block_indent(self, block, new_indent: str, remainder: Optional[str] = None) -> str:
        """Replace block text with new_indent + remainder (defaults to existing remainder)."""
        text = block.text()
        if remainder is None:
            remainder = text[len(text) - len(text.lstrip(" \t")):]
        new_line = new_indent + remainder
        line_cursor = QTextCursor(block)
        line_cursor.select(QTextCursor.LineUnderCursor)
        line_cursor.insertText(new_line)
        self._refresh_hanging_indent(block, new_line)
        return new_line

    def _refresh_hanging_indent(self, block, line: str) -> None:
        """Reapply hanging indent based on the updated line text."""
        is_bullet, bullet_indent, _ = self._is_bullet_line(line)
        if is_bullet:
            self._apply_hanging_indent(block, bullet_indent, "• ")
            return
        is_dash, dash_indent, _ = self._is_dash_line(line)
        if is_dash:
            self._apply_hanging_indent(block, dash_indent, "- ")
            return
        is_task, task_indent, task_state, _ = self._is_task_line(line)
        if is_task:
            stripped = line.lstrip()
            if stripped.startswith(("☐", "☑")):
                marker = "☑ " if stripped.startswith("☑") else "☐ "
            else:
                m = re.match(r"^(\s*)([-*])\s*\[(?P<state>[ xX])\]\s*", line)
                if m:
                    marker = f"{m.group(2)} [{'x' if m.group('state').lower() == 'x' else ' '}] "
                else:
                    marker = "☑ " if task_state.lower() == "x" else "☐ "
            self._apply_hanging_indent(block, task_indent, marker)
            return
        self._clear_hanging_indent(block)
    
    def _handle_bullet_enter(self) -> bool:
        """Handle Enter key in bullet mode. Returns True if handled."""
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()
        
        is_bullet, indent, content = self._is_bullet_line(text)
        if not is_bullet:
            return False
        
        # If bullet line is empty (just the bullet), exit bullet mode
        if not content.strip():
            cursor.beginEditBlock()
            cursor.select(QTextCursor.LineUnderCursor)
            cursor.removeSelectedText()
            if indent:
                new_indent, removed = self._dedent_line_text(indent, self.LIST_INDENT_UNIT)
                if removed == 0:
                    new_indent = ""
                cursor.insertText(new_indent + "• ")
                cursor.setPosition(cursor.block().position() + len(new_indent) + 2)
            else:
                cursor.insertText("")
                cursor.setPosition(cursor.block().position())
            cursor.endEditBlock()
            self.setTextCursor(cursor)
            return True
        
        # Insert new line with bullet (use • for visual consistency)
        cursor.beginEditBlock()
        cursor.insertText("\n" + indent + "• ")
        cursor.endEditBlock()
        return True
    
    def _handle_dash_enter(self) -> bool:
        """Handle Enter key in dash-list mode. Returns True if handled."""
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()

        is_dash, indent, content = self._is_dash_line(text)
        if not is_dash:
            return False

        if not content.strip():
            cursor.beginEditBlock()
            cursor.select(QTextCursor.LineUnderCursor)
            cursor.removeSelectedText()
            if indent:
                new_indent, removed = self._dedent_line_text(indent, self.LIST_INDENT_UNIT)
                if removed == 0:
                    new_indent = ""
                cursor.insertText(new_indent + "- ")
                cursor.setPosition(cursor.block().position() + len(new_indent) + 2)
            else:
                cursor.insertText("")
                cursor.setPosition(cursor.block().position())
            cursor.endEditBlock()
            self.setTextCursor(cursor)
            return True

        cursor.beginEditBlock()
        cursor.insertText("\n" + indent + "- ")
        cursor.endEditBlock()
        return True

    def _is_task_line(self, text: str) -> tuple[bool, str, str, str]:
        """Return whether the line is a task and its components (indent, state, content)."""
        m = re.match(r"^(\s*)([☐☑])\s*(.*)$", text)
        if m:
            indent = m.group(1) or ""
            state = "x" if m.group(2) == "☑" else " "
            content = m.group(3) or ""
            return True, indent, state, content
        m = re.match(r"^(\s*)([-*])\s*\[(?P<state>[ xX])\]\s*(.*)$", text)
        if m:
            indent = m.group(1) or ""
            state = m.group("state") or " "
            content = m.group(4) or ""
            return True, indent, state, content
        m = re.match(r"^(\s*)\(\s*(?P<state>[xX*]?)\s*\)\s*(.*)$", text)
        if m:
            indent = m.group(1) or ""
            state = m.group("state") or " "
            content = m.group(3) or ""
            return True, indent, state, content
        return False, "", "", ""

    def _handle_task_enter(self, indent: str, content: str) -> bool:
        cursor = self.textCursor()
        if not cursor.hasSelection() and cursor.positionInBlock() <= len(indent):
            # Before the marker, Enter adds space above the existing task.
            # Continuing the task list is reserved for positions after it.
            cursor.beginEditBlock()
            cursor.movePosition(QTextCursor.StartOfBlock)
            cursor.insertBlock()
            cursor.endEditBlock()
            self.setTextCursor(cursor)
            return True
        cursor.beginEditBlock()
        if not content.strip():
            cursor.select(QTextCursor.LineUnderCursor)
            cursor.removeSelectedText()
            if indent:
                new_indent, removed = self._dedent_line_text(indent, self.LIST_INDENT_UNIT)
                if removed == 0:
                    new_indent = ""
                marker = "☐ "
                cursor.insertText(new_indent + marker)
                cursor.setPosition(cursor.block().position() + len(new_indent) + len(marker))
            else:
                cursor.insertText("")
                cursor.setPosition(cursor.block().position())
            cursor.endEditBlock()
            self.setTextCursor(cursor)
            return True
        cursor.movePosition(QTextCursor.EndOfBlock)
        cursor.insertBlock()
        marker = "☐ "
        cursor.insertText(indent + marker)
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        return True

    def _handle_task_backspace(self, indent: str, content: str) -> bool:
        cursor = self.textCursor()
        if cursor.hasSelection():
            return False
        if content.strip():
            return False

        block = cursor.block()
        if not block.isValid():
            return False
        text = block.text()
        pos_in_block = cursor.position() - block.position()

        marker_match = re.match(r"^(\s*)(?:[☐☑]\s*|[-*]\s*\[[ xX]\]\s*|\(\s*[xX*]?\s*\)\s*)(.*)$", text)
        if not marker_match:
            return False
        if (marker_match.group(2) or "").strip():
            return False

        marker_end = len(text) - len(marker_match.group(2) or "")
        if pos_in_block < marker_end:
            return False

        line_cursor = QTextCursor(block)
        line_cursor.beginEditBlock()
        line_cursor.select(QTextCursor.LineUnderCursor)
        line_cursor.insertText(indent)
        line_cursor.endEditBlock()

        new_cursor = self.textCursor()
        new_cursor.setPosition(block.position() + len(indent))
        self.setTextCursor(new_cursor)
        return True

    def _maybe_expand_checkbox(self) -> bool:
        return False

    def _handle_task_indent(self, indent: str) -> bool:
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()

        # Collect child list items with greater indent
        current_indent_len = len(indent)
        children_blocks = self._list_children_blocks(block, current_indent_len)

        rel_from_end = len(text) - (cursor.position() - block.position())

        cursor.beginEditBlock()
        new_indent = indent + self.LIST_INDENT_UNIT
        remainder = text[len(indent):]
        new_line = self._rewrite_block_indent(block, new_indent, remainder)
        # Indent children (any list type)
        for child_block, _, child_indent, child_remainder in children_blocks:
            new_child_indent = child_indent + self.LIST_INDENT_UNIT
            self._rewrite_block_indent(child_block, new_child_indent, child_remainder)

        marker_len = 3 if remainder.startswith(("☐  ", "☑  ")) else 2
        new_pos = block.position() + len(new_line) - rel_from_end
        cursor.setPosition(max(block.position() + len(new_indent) + marker_len, new_pos))
        self.setTextCursor(cursor)
        cursor.endEditBlock()
        return True

    def _handle_task_dedent(self, indent: str) -> bool:
        if len(indent) < len(self.LIST_INDENT_UNIT):
            return False
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()

        current_indent_len = len(indent)
        indent_unit_len = len(self.LIST_INDENT_UNIT)
        children_blocks = self._list_children_blocks(block, current_indent_len)

        rel_from_end = len(text) - (cursor.position() - block.position())

        cursor.beginEditBlock()
        dedent = indent[:-indent_unit_len]
        remainder = text[len(indent):]
        new_line = self._rewrite_block_indent(block, dedent, remainder)

        for child_block, _, child_indent, child_remainder in children_blocks:
            if len(child_indent) >= indent_unit_len:
                new_child_indent = child_indent[:-indent_unit_len]
                self._rewrite_block_indent(child_block, new_child_indent, child_remainder)

        marker_len = 3 if remainder.startswith(("☐  ", "☑  ")) else 2
        new_pos = block.position() + len(new_line) - rel_from_end
        cursor.setPosition(max(block.position() + len(dedent) + marker_len, new_pos))
        self.setTextCursor(cursor)
        cursor.endEditBlock()
        return True
    
    def _handle_bullet_indent(self) -> bool:
        """Handle Tab key for bullet indentation. Returns True if handled.
        
        If the bullet has child bullets (more indented bullets following it),
        they will be indented along with the parent.
        """
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()
        
        is_bullet, indent, content = self._is_bullet_line(text)
        if not is_bullet:
            return False
        
        # Get current indent level
        current_indent_len = len(indent)
        
        # Find all child list items (bullets/dashes/tasks) that are more indented
        children_blocks = self._list_children_blocks(block, current_indent_len)
        
        # Save cursor position relative to end of line
        rel_from_end = len(text) - (cursor.position() - block.position())
        
        # Begin edit block to make all changes atomic
        cursor.beginEditBlock()
        
        # Indent the current line
        new_indent = indent + self.LIST_INDENT_UNIT
        remainder = text[len(indent):]
        new_line = self._rewrite_block_indent(block, new_indent, remainder)
        
        # Indent all child list items
        for child_block, _, child_indent, child_remainder in children_blocks:
            new_child_indent = child_indent + self.LIST_INDENT_UNIT
            self._rewrite_block_indent(child_block, new_child_indent, child_remainder)
        
        # Restore cursor position (adjusted for new indent)
        new_pos = block.position() + len(new_line) - rel_from_end
        cursor.setPosition(max(block.position() + len(new_indent) + 2, new_pos))
        self.setTextCursor(cursor)
        cursor.endEditBlock()
        return True
    
    def _handle_bullet_dedent(self) -> bool:
        """Handle Shift+Tab key for bullet dedentation. Returns True if handled.
        
        If the bullet has child bullets (more indented bullets following it),
        they will be dedented along with the parent.
        """
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()
        
        is_bullet, indent, content = self._is_bullet_line(text)
        if not is_bullet:
            return False
        
        # Can't dedent if already at zero indent
        if len(indent) == 0:
            return True  # Still consume the event
        
        # Get current indent level
        current_indent_len = len(indent)
        
        # Find all child list items (bullets/dashes/tasks) that are more indented
        children_blocks = self._list_children_blocks(block, current_indent_len)
        
        # Remove up to one indent unit from indent
        indent_unit_len = len(self.LIST_INDENT_UNIT)
        if len(indent) >= indent_unit_len:
            new_indent = indent[:-indent_unit_len]
        else:
            new_indent = ""
        
        # Save cursor position relative to end of line
        rel_from_end = len(text) - (cursor.position() - block.position())
        
        # Begin edit block to make all changes atomic
        cursor.beginEditBlock()
        
        # Dedent the current line
        remainder = text[len(indent):]
        new_line = self._rewrite_block_indent(block, new_indent, remainder)
        
        # Dedent all child list items (if they have enough indent)
        for child_block, _, child_indent, child_remainder in children_blocks:
            if len(child_indent) >= indent_unit_len:
                new_child_indent = child_indent[:-indent_unit_len]
                self._rewrite_block_indent(child_block, new_child_indent, child_remainder)
        
        # Restore cursor position (adjusted for new indent)
        new_pos = block.position() + len(new_line) - rel_from_end
        cursor.setPosition(max(block.position() + len(new_indent) + 2, new_pos))
        self.setTextCursor(cursor)
        cursor.endEditBlock()
        return True

    def _handle_dash_indent(self) -> bool:
        """Handle Tab key for dash lists, carrying child dashes along."""
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()

        is_dash, indent, content = self._is_dash_line(text)
        if not is_dash:
            return False

        current_indent_len = len(indent)
        children_blocks = self._list_children_blocks(block, current_indent_len)

        rel_from_end = len(text) - (cursor.position() - block.position())

        cursor.beginEditBlock()
        new_indent = indent + self.LIST_INDENT_UNIT
        remainder = text[len(indent):]
        new_line = self._rewrite_block_indent(block, new_indent, remainder)

        for child_block, _, child_indent, child_remainder in children_blocks:
            new_child_indent = child_indent + self.LIST_INDENT_UNIT
            self._rewrite_block_indent(child_block, new_child_indent, child_remainder)

        new_pos = block.position() + len(new_line) - rel_from_end
        cursor.setPosition(max(block.position() + len(new_indent) + 2, new_pos))
        self.setTextCursor(cursor)
        cursor.endEditBlock()
        return True

    def _handle_dash_dedent(self) -> bool:
        """Handle Shift+Tab for dash lists, carrying child dashes along."""
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()

        is_dash, indent, content = self._is_dash_line(text)
        if not is_dash:
            return False
        indent_unit_len = len(self.LIST_INDENT_UNIT)
        if len(indent) == 0:
            return True

        current_indent_len = len(indent)
        children_blocks = self._list_children_blocks(block, current_indent_len)

        rel_from_end = len(text) - (cursor.position() - block.position())

        cursor.beginEditBlock()
        new_indent = indent[:-indent_unit_len] if len(indent) >= indent_unit_len else ""
        remainder = text[len(indent):]
        new_line = self._rewrite_block_indent(block, new_indent, remainder)

        for child_block, _, child_indent, child_remainder in children_blocks:
            if len(child_indent) >= indent_unit_len:
                new_child_indent = child_indent[:-indent_unit_len]
                self._rewrite_block_indent(child_block, new_child_indent, child_remainder)

        new_pos = block.position() + len(new_line) - rel_from_end
        cursor.setPosition(max(block.position() + len(new_indent) + 2, new_pos))
        self.setTextCursor(cursor)
        cursor.endEditBlock()
        return True

    # --- Generic indentation helpers (non-bullet) ---

    def _handle_enter_indent_same_level(self) -> bool:
        """On Enter, continue the next line at the same leading indentation as the current line.

        Applies only when not in a bullet context. Returns True if handled.
        """
        cursor = self.textCursor()
        block = cursor.block()
        if not block.isValid():
            return False
        text = block.text()
        was_hr = text.strip() in ("---", "***", "___")
        # Determine leading whitespace (tabs and/or spaces)
        stripped = text.lstrip(" \t")
        indent = text[: len(text) - len(stripped)]
        # Simply insert a newline plus the indent
        cursor.beginEditBlock()
        cursor.insertText("\n" + indent)
        cursor.endEditBlock()
        if was_hr:
            cursor = self.textCursor()
            self._reset_insert_format(cursor)
            # Clear block-level margins inherited from the HR block
            block_fmt = cursor.blockFormat()
            block_fmt.setTopMargin(0)
            block_fmt.setBottomMargin(0)
            cursor.setBlockFormat(block_fmt)
            self.setTextCursor(cursor)
            QTimer.singleShot(0, self._refresh_hr_selections)
        return True

    def _dedent_line_text(self, text: str, indent_unit: Optional[str] = None) -> tuple[str, int]:
        """Return (new_text, removed_chars) after removing one indent unit from the start."""
        indent_unit = indent_unit or self._indent_unit or "    "
        if not text:
            return text, 0
        if text.startswith("\t"):
            return text[1:], 1
        if indent_unit and text.startswith(indent_unit):
            return text[len(indent_unit) :], len(indent_unit)
        removed = 0
        max_remove = len(indent_unit) if indent_unit else 4
        while removed < max_remove and removed < len(text) and text[removed] == " ":
            removed += 1
        if removed:
            return text[removed:], removed
        return text, 0

    def _apply_indent_to_selection(self, dedent: bool) -> bool:
        """Indent or dedent all blocks touched by the current selection."""
        cursor = self.textCursor()
        if not cursor.hasSelection():
            return False
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        doc = self.document()
        start_block = doc.findBlock(start)
        end_block = doc.findBlock(max(start, end - 1))
        if not start_block.isValid() or not end_block.isValid():
            return False
        blocks: list = []
        block = start_block
        while block.isValid():
            blocks.append(block)
            if block == end_block:
                break
            block = block.next()
        if not blocks:
            return False
        indent_unit = self._indent_unit or "    "
        cursor.beginEditBlock()
        start_delta = 0
        end_delta = 0
        modified = False
        for idx, blk in enumerate(blocks):
            line_cursor = QTextCursor(self.document())
            line_start = blk.position()
            text = blk.text()
            if dedent:
                new_line, removed = self._dedent_line_text(text, indent_unit)
                if removed == 0:
                    continue
                line_cursor.setPosition(line_start)
                line_cursor.setPosition(line_start + removed, QTextCursor.KeepAnchor)
                line_cursor.removeSelectedText()
                modified = True
                end_delta -= removed
                if idx == 0:
                    start_delta -= removed
            else:
                line_cursor.setPosition(line_start)
                line_cursor.insertText(indent_unit)
                modified = True
                end_delta += len(indent_unit)
                if idx == 0:
                    start_delta += len(indent_unit)
        cursor.endEditBlock()
        if not modified:
            return True
        new_start = max(0, start + start_delta)
        new_end = max(new_start, end + end_delta)
        new_cursor = self.textCursor()
        new_cursor.setPosition(new_start)
        new_cursor.setPosition(new_end, QTextCursor.KeepAnchor)
        self.setTextCursor(new_cursor)
        return True

    def _handle_generic_dedent(self) -> bool:
        """Handle Shift+Tab on non-bullet lines by removing one leading indent unit.

        Dedent strategy:
        - If line starts with a tab (\t), remove one tab.
        - Else if starts with two spaces, remove two spaces.
        - Else if starts with one space, remove that single space.
        Always consumes the event even if nothing to dedent to prevent focus shifts.
        Returns True when the event should be consumed.
        """
        cursor = self.textCursor()
        block = cursor.block()
        if not block.isValid():
            return True  # consume to avoid focus change

        text = block.text()
        # If it's a bullet, let bullet handler manage it
        is_bullet, _, _ = self._is_bullet_line(text)
        if is_bullet:
            return False

        new_line, removed = self._dedent_line_text(text)
        if removed == 0:
            return True

        # Preserve caret relative position
        rel = cursor.position() - block.position()
        cursor.beginEditBlock()
        line_cursor = QTextCursor(block)
        line_cursor.select(QTextCursor.LineUnderCursor)
        line_cursor.insertText(new_line)
        # Restore cursor position moved left by 'removed', not going before line start
        new_block = self.document().findBlock(block.position())
        new_pos = max(new_block.position(), block.position() + rel - removed)
        c = self.textCursor()
        c.setPosition(new_pos)
        self.setTextCursor(c)
        cursor.endEditBlock()
        return True

    # --- Scrolling helpers ---

    def _apply_scroll_past_end_margin(self, load_token: Optional[int] = None) -> None:
        """Add bottom margin to the document so the view can scroll past the last line."""
        from sp.app.qt_runtime import needs_text_frame_workaround
        if needs_text_frame_workaround():
            # Optional scroll padding must not enter the 6.12 Shiboken parent
            # cycle traversal. A Python exception handler cannot stop that loop.
            self._scroll_margin_retry_pending = False
            return
        if not self._editor_alive:
            self._scroll_margin_retry_pending = False
            return
        if not self._is_current_load_token(load_token):
            self._scroll_margin_retry_pending = False
            return
        if self._mutations_blocked() or self._suppress_vi_cursor:
            if self._suppress_paint and not self.isVisible() and not self._suppress_paint_depth:
                self._scroll_margin_retry_pending = False
                return
            if not self._scroll_margin_retry_pending:
                self._scroll_margin_retry_pending = True
                QTimer.singleShot(50, self, lambda tok=load_token: self._retry_scroll_margin(tok))
            return
        self._scroll_margin_retry_pending = False
        try:
            root = self.document().rootFrame()
            fmt = root.frameFormat()
            # Use a fraction of the viewport height for a comfortable cushion
            margin = max(0, int(self.viewport().height() * 0.4))
            if fmt.bottomMargin() != margin:
                fmt.setBottomMargin(margin)
                root.setFrameFormat(fmt)
        except Exception:
            # Be defensive—failure to set margin shouldn't break editing
            pass

    def _retry_scroll_margin(self, load_token: Optional[int] = None) -> None:
        if not Shiboken.isValid(self):
            return
        if not self._is_current_load_token(load_token):
            self._scroll_margin_retry_pending = False
            return
        self._scroll_margin_retry_pending = False
        self._apply_scroll_past_end_margin(load_token=load_token)

    def _scroll_one_line_down(self) -> None:
        """Scroll the viewport down by roughly one line height."""
        sb = self.verticalScrollBar()
        step = max(1, int(self.fontMetrics().lineSpacing()))
        sb.setValue(sb.value() + step)

    def _doc_to_markdown(self) -> str:
        """Convert document to markdown.

        Uses QTextDocument blocks/fragments so inline images can be round-tripped
        back into markdown. Trailing newlines are normalized to avoid file bloat
        from accidental or repeated saves.
        """
        parts: list[str] = []
        doc = self.document()
        text = doc.toPlainText()
        end = len(text)
        cursor = QTextCursor(doc)
        image_formats: dict[int, QTextImageFormat] = {}
        block = doc.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                if fragment.isValid():
                    fmt = fragment.charFormat()
                    if fmt.isImageFormat():
                        image_formats[fragment.position()] = fmt.toImageFormat()
                it += 1
            block = block.next()
        utf16_positions = _utf16_positions(text) if image_formats else None
        pos = 0
        while pos < end:
            ch = text[pos]
            if ch == "\ufffc":
                document_pos = utf16_positions[pos] if utf16_positions is not None else pos
                cursor.setPosition(document_pos)
                fmt = cursor.charFormat()
                img_fmt = image_formats.get(document_pos)
                if img_fmt is None:
                    if fmt.isImageFormat():
                        img_fmt = fmt.toImageFormat()
                if img_fmt is not None:
                    img_md = self._markdown_from_image_format(img_fmt)
                    # If the markdown tag is still in the document right after the image
                    # object, skip the duplicate text to keep saves stable.
                    if text.startswith(img_md, pos + 1):
                        parts.append(img_md)
                        pos += 1 + len(img_md)
                        continue
                    parts.append(img_md)
                pos += 1
                continue
            parts.append(ch)
            pos += 1

        result = "".join(parts).replace("\u2029", "\n")

        # Limit trailing newlines to keep saves stable and prevent runaway growth.
        max_trailing = 3
        stripped = result.rstrip("\n")
        trailing = len(result) - len(stripped)
        if trailing > max_trailing:
            result = stripped + ("\n" * max_trailing)

        # Ensure a single trailing newline for non-empty documents.
        if result and not result.endswith("\n"):
            result += "\n"

        return result

    def _markdown_from_image_format(self, img_fmt: QTextImageFormat) -> str:
        """Return markdown representation for an inline image fragment.

        Reconstructs the original (possibly relative) path, preserving an
        optional stored width attribute as `{width=NNN}` so round-trips from
        markdown → display → markdown are stable.
        """
        alt = img_fmt.property(IMAGE_PROP_ALT) or ""
        original = img_fmt.property(IMAGE_PROP_ORIGINAL) or img_fmt.name()
        if not isinstance(original, str):  # defensive
            original = str(original)
        original = self._make_image_path_relative(original)
        original = self._normalize_image_path(original)
        width_prop = int(img_fmt.property(IMAGE_PROP_WIDTH) or 0)
        suffix = f"{{width={width_prop}}}" if width_prop else ""
        return f"![{alt}]({original}){suffix}"

    def _render_images(
        self,
        display_text: str,
        scheduled_at: Optional[float] = None,
        load_token: Optional[int] = None,
    ) -> None:
        """Replace markdown image patterns in the given display text with inline images.

        This operates on the current document by selecting each pattern range
        and inserting a QTextImageFormat created from the resolved path.
        """
        if not self._is_current_load_token(load_token):
            self._render_images_retry_pending = False
            return
        if self._disable_inline_images:
            self._complete_page_load_logging("inline images disabled", load_token)
            return
        if self._mutations_blocked():
            if not self._render_images_retry_pending:
                self._render_images_retry_pending = True
                QTimer.singleShot(
                    0,
                    lambda *_args, text=display_text, at=scheduled_at, tok=load_token: self._retry_render_images(text, at, tok),
                )
            return
        self._render_images_retry_pending = False
        import time
        delay_ms = (time.perf_counter() - scheduled_at) * 1000.0 if scheduled_at else 0.0
        matches: list[tuple[int, int, str, str, Optional[str], str, str]] = []
        qt_pattern = QRegularExpression(r"!\[[^\]]*\]\([^\)\s]+\)(?:\{width=\d+\})?")
        doc = self.document()
        cursor = QTextCursor(doc)
        cursor.movePosition(QTextCursor.Start)
        while True:
            cursor = doc.find(qt_pattern, cursor)
            if cursor.isNull():
                break
            selected = cursor.selectedText().replace("\u2029", "\n")
            match = IMAGE_PATTERN.search(selected)
            if match:
                utf16_sel = _utf16_positions(selected)
                start_pos = cursor.selectionStart() + utf16_sel[match.start()]
                end_pos = cursor.selectionStart() + utf16_sel[match.end()]
                matches.append(
                    (
                        start_pos,
                        end_pos,
                        match.group("path"),
                        match.group("alt") or "",
                        match.group("width"),
                        selected,
                        match.group(0),
                    )
                )
            cursor.setPosition(cursor.selectionEnd())
        if sys.platform == "win32" and log_enabled("editor_render"):
            sample = matches[:5]
            print(f"[StillPoint][WIN_IMAGE_DEBUG] matches={len(matches)} sample_count={len(sample)}")
            for idx, (start_pos, end_pos, path, alt, width, selected, match_text) in enumerate(sample, start=1):
                snippet = selected.replace("\u2029", "\\n")
                if len(snippet) > 120:
                    snippet = snippet[:120] + "..."
                print(
                    f"[StillPoint][WIN_IMAGE_DEBUG] #{idx} range=({start_pos},{end_pos}) "
                    f"path={path} alt_len={len(alt)} width={width or ''} snippet={snippet!r} match={match_text!r}"
                )
        if not matches:
            self._mark_page_load(f"render images skipped (0) delay={delay_ms:.1f}ms", load_token)
            QTimer.singleShot(
                0,
                lambda tok=load_token: self._complete_page_load_logging(
                    f"qt idle after images delay={(time.perf_counter() - (scheduled_at or time.perf_counter()))*1000:.1f}ms",
                    tok,
                ),
            )
            return
        if _DETAILED_LOGGING:
            print(f"[TIMING] Rendering {len(matches)} images...")
        self._mark_page_load(f"render images start count={len(matches)} delay={delay_ms:.1f}ms", load_token)
        cursor = self.textCursor()
        cursor.beginEditBlock()
        try:
            for idx, (start_pos, end_pos, path, alt, width, selected, match_text) in enumerate(reversed(matches)):
                if not self._is_current_load_token(load_token):
                    break
                t_img_start = time.perf_counter()
                cursor.setPosition(start_pos)
                cursor.setPosition(end_pos, QTextCursor.KeepAnchor)
                if log_enabled("editor_render"):
                    picked = cursor.selectedText().replace("\u2029", "\n")
                    print(
                        f"[StillPoint][IMAGE_RENDER_DEBUG] idx={idx+1}/{len(matches)} "
                        f"range=({start_pos},{end_pos}) picked={picked!r} match={match_text!r}"
                    )
                picked = cursor.selectedText().replace("\u2029", "\n")
                if picked != match_text:
                    picked_norm = picked.strip()
                    match_norm = match_text.strip()
                    if picked_norm != match_norm:
                        if log_enabled("editor_render"):
                            print(
                                f"[StillPoint][IMAGE_RENDER_DEBUG] skip idx={idx+1} "
                                f"range=({start_pos},{end_pos}) picked_mismatch"
                            )
                        continue

                fmt = self._create_image_format(
                    path,
                    alt,
                    width,
                )
                t_img_end = time.perf_counter()

                if fmt is None:
                    # If the image can't be resolved, leave the markdown text as-is
                    if log_enabled("editor_render"):
                        print(f"  Image {idx+1}/{len(matches)} ({path}): FAILED")
                    continue

                cursor.removeSelectedText()
                cursor.insertImage(fmt)
                if log_enabled("editor_render"):
                    print(f"  Image {idx+1}/{len(matches)} ({path}): {(t_img_end - t_img_start)*1000:.1f}ms")
        finally:
            cursor.endEditBlock()
        if not self._is_current_load_token(load_token):
            return
        self._mark_page_load(f"render images done count={len(matches)}", load_token)
        end_at = time.perf_counter()
        QTimer.singleShot(
            0,
            lambda tok=load_token: self._complete_page_load_logging(
                f"qt idle after images delay={(time.perf_counter() - end_at)*1000:.1f}ms",
                tok,
            ),
        )

    def _retry_render_images(
        self,
        display_text: str,
        scheduled_at: Optional[float],
        load_token: Optional[int] = None,
    ) -> None:
        if not Shiboken.isValid(self):
            return
        if not self._is_current_load_token(load_token):
            self._render_images_retry_pending = False
            return
        self._render_images_retry_pending = False
        self._render_images(display_text, scheduled_at, load_token=load_token)

    def _insert_image_from_path(self, raw_path: str, alt: str = "", width: Optional[int] = None) -> None:
        fmt = self._create_image_format(raw_path, alt, str(width) if width else None)
        cursor = self.textCursor()
        cursor.beginEditBlock()
        try:
            if fmt is None:
                suffix = f"{{width={width}}}" if width else ""
                cursor.insertText(f"![{alt}]({raw_path}){suffix}")
            else:
                cursor.insertImage(fmt)
            cursor.insertBlock()
            self.setTextCursor(cursor)
            self.ensureCursorVisible()
        finally:
            cursor.endEditBlock()

    def _markdown_image_max_width(self) -> int:
        try:
            return config.load_markdown_image_max_width()
        except Exception:
            return 900

    def _clamped_image_insert_width(self, image: QImage) -> Optional[int]:
        if image.isNull():
            return None
        # Retina/HiDPI captures retain all source pixels in the attachment but
        # should occupy their original logical size in the document. PNG does
        # not preserve DPR on reload, so persist the display width in Markdown.
        natural_width = image.width()
        display_width = min(natural_width, max(1, round(image.deviceIndependentSize().width())))
        max_width = self._markdown_image_max_width()
        if max_width > 0:
            display_width = min(display_width, max_width)
        if self.isVisible():
            available = int(self.viewport().width() - 2 * self.document().documentMargin())
            if available > 0:
                display_width = min(display_width, available)
        return display_width if display_width < natural_width else None

    def _create_image_format(self, raw_path: str, alt: str, width: Optional[str]) -> Optional[QTextImageFormat]:
        resolved = self._resolve_image_path(raw_path)
        if resolved is None or not resolved.exists():
            return None
        if resolved.suffix.lower() == ".svg" and sys.platform.startswith("linux") and not self._enable_inline_svg:
            return None
        image = QImage(str(resolved))
        if image.isNull():
            return None
        fmt = QTextImageFormat()
        fmt.setName(str(resolved))
        fmt.setProperty(IMAGE_PROP_ALT, alt)
        fmt.setProperty(IMAGE_PROP_ORIGINAL, raw_path)
        fmt.setProperty(IMAGE_PROP_NATURAL_WIDTH, image.width())
        fmt.setProperty(IMAGE_PROP_NATURAL_HEIGHT, image.height())
        width_val = int(width) if width else 0
        if width_val:
            fmt.setWidth(width_val)
            if image.width():
                ratio = image.height() / image.width()
                fmt.setHeight(width_val * ratio)
            fmt.setProperty(IMAGE_PROP_WIDTH, width_val)
        else:
            fmt.setProperty(IMAGE_PROP_WIDTH, 0)
        if self._fit_inline_images:
            # Store the original width in the format, and use a dedicated
            # image resource for each requested width. Updating resources on
            # resize affects layout without adding document edits to undo.
            resource_url = QUrl.fromLocalFile(str(resolved))
            resource_url.setScheme("sp-map-image")
            resource_url.setQuery(f"map-width={width_val}")
            fmt.setName(resource_url.toString())
            fmt.clearProperty(QTextFormat.ImageWidth)
            fmt.clearProperty(QTextFormat.ImageHeight)
            fmt.setMaximumWidth(QTextLength(QTextLength.PercentageLength, 100))
            self._fitted_image_resources[fmt.name()] = (image, width_val)
            self._update_fitted_image_resource(fmt.name(), image, width_val)
        return fmt

    def _update_fitted_image_resource(self, name: str, image: QImage, requested_width: int) -> None:
        document = self.document()
        margin = 2 * document.documentMargin()
        available_width = max(1, int(self.viewport().width() - margin))
        available_height = max(1, int(self.viewport().height() - margin))
        width = min(
            requested_width or image.width(),
            available_width,
            available_height * image.width() / image.height(),
        )
        scaled = image.scaledToWidth(max(1, int(width)), Qt.SmoothTransformation)
        document.addResource(QTextDocument.ImageResource, QUrl(name), scaled)

    def _refresh_fitted_image_resources(self) -> None:
        if not self._fitted_image_resources or not self.isVisible():
            return
        if self._mutations_blocked():
            self._fit_image_timer.start()
            return
        for name, (image, requested_width) in self._fitted_image_resources.items():
            self._update_fitted_image_resource(name, image, requested_width)
        document = self.document()
        document.markContentsDirty(0, document.characterCount())

    def _resolve_image_path(self, raw_path: str) -> Optional[Path]:
        if not raw_path:
            return None
        raw_path = raw_path.strip()
        raw_path = raw_path.replace("\\", "/")
        while "/./" in raw_path:
            raw_path = raw_path.replace("/./", "/")
        if raw_path.startswith("http://") or raw_path.startswith("https://"):
            return None
        if self._remote_mode:
            return self._resolve_remote_image_path(raw_path)
        base_dir: Optional[Path] = None
        if self._vault_root and self._current_path:
            base_dir = (self._vault_root / self._current_path.lstrip("/")).parent
        elif self._vault_root:
            base_dir = self._vault_root
        path_obj = Path(raw_path)
        if path_obj.is_absolute():
            return path_obj.resolve()
        if raw_path.startswith("/"):
            if self._vault_root:
                return (self._vault_root / raw_path.lstrip("/")).resolve()
            return Path(raw_path).resolve()
        if raw_path.startswith("./"):
            raw_path = raw_path[2:]
        if base_dir:
            return (base_dir / raw_path).resolve()
        return Path(raw_path).resolve()

    def _resolve_remote_image_path(self, raw_path: str) -> Optional[Path]:
        if not self._current_path or not self._api_base or not self._remote_cache_root:
            return None
        virtual_path = self._virtual_image_path(raw_path)
        if not virtual_path:
            return None
        cache_path = (self._remote_cache_root / "attachments" / virtual_path.lstrip("/")).resolve()
        if cache_path.exists():
            return cache_path
        if not self._http_client:
            return None
        try:
            resp = self._http_client.get("/api/file/raw", params={"path": virtual_path})
            if resp.status_code == 401 and self._auth_prompt:
                if self._auth_prompt():
                    resp = self._http_client.get("/api/file/raw", params={"path": virtual_path})
            resp.raise_for_status()
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_bytes(resp.content)
            return cache_path
        except httpx.HTTPError:
            return None

    def _virtual_image_path(self, raw_path: str) -> Optional[str]:
        raw_path = raw_path.strip()
        raw_path = raw_path.replace("\\", "/")
        while "/./" in raw_path:
            raw_path = raw_path.replace("/./", "/")
        if not raw_path or raw_path.startswith("http://") or raw_path.startswith("https://"):
            return None
        if raw_path.startswith("/"):
            return raw_path
        base_dir = Path(self._current_path).parent if self._current_path else Path("/")
        rel_path = raw_path
        if rel_path.startswith("./"):
            rel_path = rel_path[2:]
        return f"/{(base_dir / rel_path).as_posix()}"

    def _make_image_path_relative(self, path: str) -> str:
        """Convert an absolute image path to a relative one when possible.

        When Qt loses the IMAGE_PROP_ORIGINAL user property (which stores the
        original relative path), the fallback is the absolute resolved path
        stored in QTextImageFormat.name().  Writing that absolute path into
        the markdown makes images non-portable across devices.  This method
        converts it back to a filename relative to the current page's folder.
        """
        if not path:
            return path
        path = path.replace("\\", "/")
        # Already relative — nothing to do.
        if not (path.startswith("/") or (len(path) >= 3 and path[0].isalpha() and path[1] == ":" and path[2] == "/")):
            return path
        # Need the current page's folder to compute a relative path.
        if not (self._vault_root and self._current_path):
            return path
        try:
            abs_image = Path(path).resolve()
            page_dir = (self._vault_root / self._current_path.lstrip("/")).resolve().parent
            rel = abs_image.relative_to(page_dir)
            return rel.as_posix()
        except (ValueError, OSError):
            # Image lives outside the page folder — try vault-relative.
            try:
                abs_image = Path(path).resolve()
                vault = Path(self._vault_root).resolve()
                rel = abs_image.relative_to(vault)
                page_rel = Path(self._current_path.lstrip("/")).parent
                final = os.path.relpath(rel.as_posix(), page_rel.as_posix())
                return final.replace("\\", "/")
            except (ValueError, OSError):
                return path

    def _normalize_image_path(self, path: str) -> str:
        path = (path or "").strip()
        path = path.replace("\\", "/")
        while "/./" in path:
            path = path.replace("/./", "/")
        if not path or path.startswith(("http://", "https://", "/", "./", "../")):
            return path
        # Detect Windows absolute paths (e.g. "C:/...") so we don't
        # blindly prepend "./" and create an invalid hybrid path.
        if len(path) >= 3 and path[0].isalpha() and path[1] == ":" and path[2] == "/":
            return path
        return f"./{path}"

    def _normalize_markdown_images(self, markdown: str) -> str:
        if not markdown:
            return markdown

        def repl(match: re.Match[str]) -> str:
            alt = match.group("alt") or ""
            path = self._make_image_path_relative(match.group("path") or "")
            path = self._normalize_image_path(path)
            width = match.group("width") or ""
            suffix = f"{{width={width}}}" if width else ""
            return f"![{alt}]({path}){suffix}"

        normalized = IMAGE_PATTERN.sub(repl, markdown)
        return normalized

    def _image_at_position(self, pos: Optional[QPoint]) -> Optional[tuple[QTextCursor, QTextImageFormat]]:
        """Return the image under the given viewport position, if any."""
        document = self.document()
        if pos is not None:
            # cursorForPosition() snaps to nearby text, including the image
            # when the pointer is in blank space beside it. Ask the layout for
            # an exact hit, using document coordinates only once.
            layout = document.documentLayout()
            if layout is None:
                return None
            position = QPointF(pos) + QPointF(
                self.horizontalScrollBar().value(), self.verticalScrollBar().value()
            )
            hit = layout.hitTest(position, Qt.ExactHit)
            if hit < 0:
                return None
            cursor = QTextCursor(document)
            cursor.setPosition(hit)
            cursor.movePosition(QTextCursor.NextCharacter, QTextCursor.KeepAnchor)
            fmt = cursor.charFormat()
            cursor.setPosition(hit)
            return (cursor, fmt.toImageFormat()) if fmt.isImageFormat() else None

        cursor = self.textCursor()
        iterator = cursor.block().begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.isValid() and fragment.charFormat().isImageFormat():
                image_cursor = QTextCursor(document)
                image_cursor.setPosition(fragment.position())
                return image_cursor, fragment.charFormat().toImageFormat()
            iterator += 1
        return None

    def _find_image_by_name(self, image_name: str) -> Optional[tuple[QTextCursor, QTextImageFormat]]:
        """Find an image in the document by its filename."""
        block = self.document().begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                if fragment.isValid():
                    fmt = fragment.charFormat()
                    if fmt.isImageFormat():
                        img_fmt = fmt.toImageFormat()
                        if img_fmt.name() == image_name:
                            # Create cursor at this fragment
                            cursor = QTextCursor(self.document())
                            cursor.setPosition(fragment.position())
                            return cursor, img_fmt
                it += 1
            block = block.next()
        return None

    def _resize_image_by_name(self, image_name: str, width: Optional[int]) -> None:
        """Find and resize an image by its filename."""
        result = self._find_image_by_name(image_name)
        if not result:
            return
        
        cursor, img_fmt = result
        
        # Compute new size properties
        natural_w = float(img_fmt.property(IMAGE_PROP_NATURAL_WIDTH) or 0)
        natural_h = float(img_fmt.property(IMAGE_PROP_NATURAL_HEIGHT) or 0)
        if width:
            img_fmt.setProperty(IMAGE_PROP_WIDTH, int(width))
            img_fmt.setWidth(int(width))
            if natural_w:
                ratio = natural_h / natural_w if natural_w else 0
                img_fmt.setHeight(int(width) * ratio if ratio else int(width))
        else:
            # Reset to natural size - clear the width property and use natural dimensions
            img_fmt.setProperty(IMAGE_PROP_WIDTH, 0)
            # For display, use the natural dimensions
            if natural_w and natural_h:
                img_fmt.setWidth(int(natural_w))
                img_fmt.setHeight(int(natural_h))
            else:
                img_fmt.setWidth(0)
                img_fmt.setHeight(0)
        
        if self._fit_inline_images:
            fitted = self._create_image_format(
                str(img_fmt.property(IMAGE_PROP_ORIGINAL) or image_name),
                str(img_fmt.property(IMAGE_PROP_ALT) or ""),
                str(width) if width else None,
            )
            if fitted is None:
                return
            img_fmt = fitted

        # Replace the image at cursor position
        img_pos = cursor.position()
        cursor.beginEditBlock()
        cursor.setPosition(img_pos)
        cursor.setPosition(img_pos + 1, QTextCursor.KeepAnchor)
        cursor.insertImage(img_fmt)
        cursor.endEditBlock()

    def _prompt_image_width_by_name(self, image_name: str) -> None:
        """Prompt for custom width for an image identified by name."""
        result = self._find_image_by_name(image_name)
        if not result:
            return
        _, fmt = result
        current = int(fmt.property(IMAGE_PROP_WIDTH) or 0)
        if not current:
            current = int(fmt.property(IMAGE_PROP_NATURAL_WIDTH) or 300)
        width, ok = QInputDialog.getInt(self, "Image Width", "Width (px):", current, 50, 4096)
        if not ok:
            return
        self._resize_image_by_name(image_name, width)

    def _show_ocr_error(self, message: str) -> None:
        self._status_message(message, 4000)
        self.push_focus_lost_suppression()
        try:
            QMessageBox.warning(self.window() or self, "OCR", message)
        except Exception:
            pass
        finally:
            self.pop_focus_lost_suppression()

    def _resolve_image_path_for_ocr(self, image_name: str) -> Optional[Path]:
        result = self._find_image_by_name(image_name)
        if not result:
            return None
        _, fmt = result
        original = fmt.property(IMAGE_PROP_ORIGINAL) or fmt.name()
        try:
            resolved = self._resolve_image_path(str(original))
        except Exception:
            resolved = None
        if resolved is None or not resolved.exists():
            return None
        return resolved

    def _find_image_by_position(self, image_position: int) -> Optional[tuple[QTextCursor, QTextImageFormat]]:
        if image_position < 0:
            return None
        cursor = QTextCursor(self.document())
        cursor.setPosition(image_position)
        fmt = cursor.charFormat()
        if fmt.isImageFormat():
            return cursor, fmt.toImageFormat()
        return None

    def _image_context_for_position(self, image_position: int) -> Optional[InlineImageContext]:
        result = self._find_image_by_position(image_position)
        if not result:
            return None
        cursor, fmt = result
        original = fmt.property(IMAGE_PROP_ORIGINAL) or fmt.name()
        try:
            resolved = self._resolve_image_path(str(original))
        except Exception:
            resolved = None
        if resolved is None or not resolved.exists():
            return None
        return InlineImageContext(
            image_position=cursor.position(),
            raw_path=str(original),
            resolved_path=resolved,
        )

    def _delete_inline_image_file(self, context: InlineImageContext) -> bool:
        if self._remote_mode:
            if not self._http_client:
                self._show_ocr_error("Could not locate the image file for OCR.")
                return False
            virtual_path = self._virtual_image_path(context.raw_path)
            if not virtual_path:
                self._show_ocr_error("Could not locate the image file for OCR.")
                return False
            try:
                resp = self._http_client.post("/files/delete", json={"paths": [virtual_path]})
                if resp.status_code == 401 and self._auth_prompt:
                    if self._auth_prompt():
                        resp = self._http_client.post("/files/delete", json={"paths": [virtual_path]})
                resp.raise_for_status()
            except httpx.HTTPError:
                self._show_ocr_error("Failed to delete the image file.")
                return False
            try:
                if context.resolved_path.exists():
                    context.resolved_path.unlink()
            except OSError:
                pass
            return True
        try:
            if context.resolved_path.exists():
                context.resolved_path.unlink()
        except OSError:
            self._show_ocr_error("Failed to delete the image file.")
            return False
        if self._vault_root:
            try:
                rel = context.resolved_path.resolve().relative_to(self._vault_root.resolve())
                config.delete_attachment_entry(f"/{rel.as_posix()}")
            except Exception:
                pass
        return True

    def _replace_image_fragment_with_text(self, image_position: int, replacement_text: str) -> bool:
        result = self._find_image_by_position(image_position)
        if not result:
            self._show_ocr_error("Could not find the image in the editor.")
            return False
        cursor, _ = result
        image_pos = cursor.position()
        edit_cursor = QTextCursor(self.document())
        edit_cursor.beginEditBlock()
        edit_cursor.setPosition(image_pos)
        edit_cursor.setPosition(image_pos + 1, QTextCursor.KeepAnchor)
        edit_cursor.insertText(replacement_text)
        edit_cursor.endEditBlock()
        self.setTextCursor(edit_cursor)
        self._status_message("Replaced image with OCR text", 3000)
        return True

    def _replace_inline_image_with_ocr_text(self, result: OCRImageResult) -> None:
        context = self._inline_ocr_context
        if context is None:
            self._show_ocr_error("Could not find the image in the editor.")
            return
        if not result.text:
            self._show_ocr_error("No readable text was detected in this image.")
            return
        if not self._delete_inline_image_file(context):
            return
        if self._replace_image_fragment_with_text(context.image_position, result.text):
            self._inline_ocr_context = None

    def _show_inline_image_ocr_result(self, result: OCRImageResult) -> None:
        dialog = InlineImageOcrDialog(result.text, self)
        if not result.text:
            dialog.set_empty_notice("No readable text was detected in this image.")
        dialog.set_replace_enabled(bool(result.text.strip()) and not self.isReadOnly())
        self.push_focus_lost_suppression()
        try:
            dialog.exec()
        finally:
            self.pop_focus_lost_suppression()
        if dialog.replace_requested():
            self._replace_inline_image_with_ocr_text(result)

    def _finish_inline_image_ocr(self) -> None:
        progress = self._inline_ocr_progress
        self._inline_ocr_progress = None
        if progress is not None:
            try:
                progress.close()
                progress.deleteLater()
            except Exception:
                pass
            self.pop_focus_lost_suppression()
        worker = self._inline_ocr_worker
        self._inline_ocr_worker = None
        if worker is not None:
            try:
                if worker.isRunning():
                    worker.finished.connect(worker.deleteLater)
                else:
                    worker.deleteLater()
            except Exception:
                pass

    def _handle_inline_image_ocr_result(self, result: object) -> None:
        self._finish_inline_image_ocr()
        if not isinstance(result, OCRImageResult):
            self._inline_ocr_context = None
            self._show_ocr_error("OCR failed.")
            return
        if result.error_code and result.error_code != "ocr_failed":
            if result.error_code in {"missing_file", "unsupported_format", "tesseract_missing"}:
                self._inline_ocr_context = None
                self._show_ocr_error(result.message or "OCR failed.")
                return
        if result.error_code == "ocr_failed":
            self._inline_ocr_context = None
            self._show_ocr_error(result.message or "OCR failed.")
            return
        self._show_inline_image_ocr_result(result)

    def request_inline_image_ocr_by_name(self, image_name: str) -> None:
        result = self._find_image_by_name(image_name)
        if not result:
            self._show_ocr_error("Could not locate the image file for OCR.")
            return
        self.request_inline_image_ocr_at_position(result[0].position())

    def request_inline_image_ocr_at_position(self, image_position: int) -> None:
        if self._inline_ocr_worker is not None and self._inline_ocr_worker.isRunning():
            self._status_message("OCR is already running...", 3000)
            return
        context = self._image_context_for_position(image_position)
        if context is None:
            self._inline_ocr_context = None
            self._show_ocr_error("Could not locate the image file for OCR.")
            return
        self._inline_ocr_context = context
        progress_parent = self.window() if isinstance(self.window(), QWidget) else self
        progress = QProgressDialog("Extracting text from image...", None, 0, 0, progress_parent)
        progress.setWindowTitle("OCR")
        progress.setWindowModality(Qt.WindowModal)
        progress.setCancelButton(None)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        self.push_focus_lost_suppression()
        progress.show()
        self._inline_ocr_progress = progress
        worker = InlineImageOcrWorker(context.resolved_path, self)
        worker.resultReady.connect(self._handle_inline_image_ocr_result)
        self._inline_ocr_worker = worker
        worker.start()

    def set_ai_actions_enabled(self, enabled: bool) -> None:
        """Enable/disable AI actions menu entries."""
        self._ai_actions_enabled = bool(enabled)

    def set_ai_shortcuts_enabled(self, enabled: bool) -> None:
        """Enable/disable AI keyboard shortcuts (handled by the main window)."""
        return

    def set_ai_chat_available(self, available: bool, *, active: Optional[bool] = None) -> None:
        """Toggle whether a chat already exists for the current page."""
        self._ai_chat_available = bool(available)
        if active is not None:
            self._ai_chat_active = bool(active)

    def _prompt_custom_translation(self, text: str) -> None:
        lang, ok = QInputDialog.getText(self, "Custom Language", "Translate to which language?")
        if not ok or not lang.strip():
            return
        self.aiActionRequested.emit("Custom Translation", f"Translate to {lang.strip()}.", text)

    def _prompt_compare_note(self, text: str) -> None:
        other, ok = QInputDialog.getText(self, "Compare Against", "Paste or type the other note to compare against:")
        if not ok or not other.strip():
            return
        combined = f"Compare this note to the following note:\n\nOTHER NOTE:\n{other.strip()}\n\nORIGINAL NOTE:\n{text}"
        self.aiActionRequested.emit("Compare Against Another Note", "Compare against the provided note.", combined)

    def _looks_like_code(self, text: str) -> bool:
        """Heuristic to decide if text is code-like."""
        if not text:
            return False
        indicators = ("def ", "class ", "import ", "{", "}", ";", "=>", "#include", "function ")
        if any(tok in text for tok in indicators):
            return True
        # many short lines with symbols
        lines = text.splitlines()
        symbol_lines = sum(1 for ln in lines if any(ch in ln for ch in "{}();<>"))
        return symbol_lines >= max(3, len(lines) // 4)
