
from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections import Counter
import copy
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import html
import re
import traceback
import threading
from typing import Callable, Dict, List, Optional, Tuple

import httpx
from PySide6 import QtCore, QtWidgets
from PySide6.QtCore import QUrl, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDesktopServices,
    QFocusEvent,
    QIcon,
    QKeyEvent,
    QPalette,
    QPixmap,
    QPainter,
    QTextCursor,
    QShortcut,
    QKeySequence,
)
from PySide6.QtWidgets import QFrame, QLineEdit, QListWidget, QStyle, QLabel, QSizePolicy
from PySide6.QtSvg import QSvgRenderer
from sp.rag.attachment_text import MAX_OFFICE_CONTEXT_CHARS, extract_attachment_text
from markdown import markdown
from sp.markdown_html import vault_link_href, decode_vault_link_href
import html

# Use stillpoint_config for global config storage
from .keyboard_shortcuts import shortcut_hint
from sp.app import config, config as stillpoint_config
from .theme import apply_menu_theme, theme_color, theme_value
from .canvas_navigation import install_primary_wheel_zoom
from sp.ai.manager import AIManager, ContextItem
from sp.ai.agent_modes import normalize_mode
from sp.ai.context import (
    MAX_VISION_IMAGES_PER_REQUEST, MAX_VISION_PAYLOAD_CHARS,
    VISION_IMAGE_SUFFIXES, build_context_prompt, image_data_url,
)
from .agent_tool_loop import (
    AgentLoopConfig,
    AgentToolChatWorker,
    DEFAULT_AGENT_SYSTEM_PROMPT,
    build_vault_key,
)
from .ai_api import (
    build_api_request, build_auth_headers, build_httpx_timeout, compose_url, format_api_error,
    is_unsupported_vision_response, with_vision_images,
)
from .path_utils import path_to_colon, ensure_root_colon_link
from .screen_positioning import popup_available_geometry, clamp_popup_top_left
from sp.server.adapters.files import LEGACY_SUFFIX, PAGE_SUFFIX, PAGE_SUFFIXES
from sp.logging_flags import log_enabled

AI_CHAT_COLOR = "\033[34m"
CONTEXT_COLOR = "\033[33m"
LLM_RESPONSE_COLOR = "\033[32m"
LOG_RESET = "\033[0m"
AI_TIMEOUT_SECONDS = 5.0
CHAT_SUMMARY_TITLE_PROMPT = (
    "Generate a chat title in 5 or 6 words. Weight the latest messages most heavily. "
    "Return only the title text with no quotes, no markdown, and no trailing punctuation."
)

def _color_text(text: str, color: str) -> str:
    return f"{color}{text}{LOG_RESET}"

def _log_ai_chat(message: str) -> None:
    if log_enabled("ai_chat"):
        print(_color_text(message, AI_CHAT_COLOR))

def _log_context(message: str) -> None:
    if log_enabled("ai_chat"):
        print(_color_text(f"[Context] {message}", CONTEXT_COLOR))


def _load_tinted_icon(path: Path, size: QSize | None = None, tint: QColor | None = None) -> QIcon:
    tint = tint if tint is not None else _icon_tint_color()
    if not path.exists():
        return QIcon()
    target_size = size or QSize(24, 24)
    if path.suffix.casefold() == ".svg":
        renderer = QSvgRenderer(str(path))
        if not renderer.isValid():
            return QIcon()
        pixmap = QPixmap(target_size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
        painter.fillRect(pixmap.rect(), tint)
        painter.end()
        return QIcon(pixmap)
    pixmap = QPixmap(str(path))
    if pixmap.isNull():
        return QIcon()
    pixmap = pixmap.scaled(target_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    painter = QPainter(pixmap)
    painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
    painter.fillRect(pixmap.rect(), tint)
    painter.end()
    return QIcon(pixmap)

def _log_llm_response(message: str) -> None:
    if log_enabled("ai_chat"):
        print(_color_text(message, LLM_RESPONSE_COLOR))


# Shared config (aligns with slipstream/ask-server/ask-client.py defaults)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ASSETS_DIR = PROJECT_ROOT / "assets"
SERVER_CONFIG_FILE = PROJECT_ROOT / "slipstream" / "server_configs.json"
# Default local model endpoint (LM Studio OpenAI-compatible API)
DEFAULT_LM_STUDIO_URL = os.getenv("LM_STUDIO_URL", "http://localhost:1234")

@lru_cache(maxsize=1)
def _get_asset_directory() -> Path:
    """Return the first available assets directory from likely candidate locations."""
    rel_paths = (Path("assets"), Path("sp") / "assets")
    candidates: list[Path] = []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        base_path = Path(base)
        candidates.extend(base_path / rel for rel in rel_paths)
        candidates.extend(base_path / "_internal" / rel for rel in rel_paths)
    try:
        exe_dir = Path(sys.argv[0]).resolve().parent
    except Exception:
        exe_dir = None
    if exe_dir:
        candidates.extend(exe_dir / rel for rel in rel_paths)
        candidates.extend(exe_dir / "_internal" / rel for rel in rel_paths)
    candidates.append(ASSETS_DIR)
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return ASSETS_DIR


def _resolve_asset_path(name: str) -> Optional[Path]:
    """Return a usable Path to an asset, or None if it does not exist."""
    asset_dir = _get_asset_directory()
    path = asset_dir / name
    return path if path.exists() else None


def _asset_uri(name: str) -> str:
    path = _resolve_asset_path(name)
    if not path:
        return ""
    try:
        return path.resolve().as_uri()
    except Exception:
        return ""

def _load_icon(name: str, size: QSize = QSize(24, 24)) -> QIcon:
    tint = _icon_tint_color()
    path = _resolve_asset_path(name)
    if not path:
        return QIcon()
    ext = path.suffix.lower()
    if ext == ".svg":
        renderer = QSvgRenderer(str(path))
        pixmap = QPixmap(size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        # Tint non-transparent pixels for current palette contrast.
        painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
        painter.fillRect(pixmap.rect(), tint)
        painter.end()
        return QIcon(pixmap)
    else:
        pixmap = QPixmap()
        if pixmap.load(str(path)):
            return QIcon(pixmap.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        return QIcon()

def _icon_tag(name: str, tooltip: str, size: int = 10) -> str:
    """
    For HTML in QTextBrowser: convert SVG to PNG at runtime and use PNG path.
    PNGs are cached in /tmp/stillpoint_icons/.
    """
    import tempfile
    from pathlib import Path
    from PySide6.QtGui import QPixmap
    from PySide6.QtSvg import QSvgRenderer
    from PySide6.QtCore import QSize, Qt
    import hashlib

    asset_path = _resolve_asset_path(name)
    ext = asset_path.suffix.lower() if asset_path else ""
    ICON_SIZE = size
    if not asset_path:
        # Fallback: return a blank or placeholder icon
        return f"<span title='{tooltip}' style='display:inline-block;width:{ICON_SIZE}px;height:{ICON_SIZE}px;vertical-align:middle;margin:0 4px;'></span>"
    tint = _icon_tint_color()
    tint_hex = tint.name()
    if ext == ".svg":
        # Cache PNG in /tmp/stillpoint_icons/
        cache_dir = Path(tempfile.gettempdir()) / "stillpoint_icons"
        cache_dir.mkdir(parents=True, exist_ok=True)
        hashval = hashlib.md5((str(asset_path) + "_" + tint_hex + "_" + str(ICON_SIZE)).encode()).hexdigest()
        png_path = cache_dir / f"{asset_path.stem}_{hashval}.png"
        if not png_path.exists() or png_path.stat().st_mtime < asset_path.stat().st_mtime:
            renderer = QSvgRenderer(str(asset_path))
            pixmap = QPixmap(QSize(ICON_SIZE, ICON_SIZE))
            pixmap.fill(Qt.transparent)
            painter = QPainter(pixmap)
            renderer.render(painter)
            # Tint non-transparent pixels for current palette contrast.
            painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
            painter.fillRect(pixmap.rect(), tint)
            painter.end()
            pixmap.save(str(png_path), "PNG")
        img_uri = png_path.as_uri()
    else:
        img_uri = _asset_uri(name)
    return (
        f"<img src='{img_uri}' title='{tooltip}' "
        f"style='width:{ICON_SIZE}px;height:{ICON_SIZE}px;vertical-align:middle;margin:0 4px;'/>"
    )


def _icon_tint_color() -> QColor:
    app = QtWidgets.QApplication.instance()
    if app is None:
        return QColor(255, 255, 255)
    palette = app.palette()
    bg = palette.color(QPalette.Window)
    if bg.lightness() > 128:
        return QColor(0, 0, 0)
    return QColor(255, 255, 255)


def _resolved_palette(source: Optional[QtWidgets.QWidget] = None) -> QPalette:
    if source is not None:
        try:
            return QPalette(source.palette())
        except Exception:
            pass
    app = QtWidgets.QApplication.instance()
    if app is not None:
        return QPalette(app.palette())
    return QPalette()


def _palette_hex(role: QPalette.ColorRole, source: Optional[QtWidgets.QWidget] = None) -> str:
    return _resolved_palette(source).color(role).name()


def _chat_surface_defaults(source: Optional[QtWidgets.QWidget] = None) -> dict[str, str]:
    # Widget palettes may still contain colors explicitly applied by the previous
    # theme. Resolve effective theme values before using application fallbacks.
    palette = _resolved_palette()
    background = theme_value("markdown_editor.base.bg", palette.color(QPalette.Window).name())
    foreground = theme_value("markdown_editor.base.text", palette.color(QPalette.Text).name())
    values = {
        "window": ("bg", background),
        "base": ("surface_bg", background),
        "alt": ("alt_bg", palette.color(QPalette.AlternateBase).name()),
        "text": ("text", foreground),
        "window_text": ("text", foreground),
        "mid": ("border", theme_value("ui.chrome.border", palette.color(QPalette.Mid).name())),
        "highlight": ("selected_bg", palette.color(QPalette.Highlight).name()),
        "highlighted_text": ("selected_text", palette.color(QPalette.HighlightedText).name()),
        "disabled_text": ("muted_text", palette.color(QPalette.Disabled, QPalette.Text).name()),
        "link": ("link", palette.color(QPalette.Link).name()),
        "input_bg": ("input_bg", background),
        "input_text": ("input_text", foreground),
    }
    colors = {}
    for key, (setting, fallback) in values.items():
        color = QColor(theme_value(f"ai_chat_panel.panel.{setting}", fallback))
        colors[key] = color.name() if color.isValid() else QColor(fallback).name()
    return colors


@dataclass
class ContextCandidate:
    page_ref: str
    label: str
    attachment_name: Optional[str] = None
    display_label: Optional[str] = None


class ClickableLabel(QtWidgets.QLabel):
    clicked = QtCore.Signal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.setCursor(QtCore.Qt.PointingHandCursor)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        self.clicked.emit()


class QuickChoiceOverlay(QtWidgets.QDialog):
    chosen = QtCore.Signal(str)

    def __init__(self, *, parent: QtWidgets.QWidget, title: str, placeholder: str) -> None:
        super().__init__(parent, QtCore.Qt.Popup | QtCore.Qt.FramelessWindowHint | QtCore.Qt.WindowStaysOnTopHint)
        self.setModal(False)
        self._title_text = title
        self._items: list[str] = []
        colors = _chat_surface_defaults(parent)
        card_bg = theme_value("ai_chat_panel.quick_choice.bg", colors["window"])
        card_border = theme_value("ai_chat_panel.quick_choice.border", colors["mid"])
        title_color = theme_value("ai_chat_panel.quick_choice.title", colors["text"])
        input_bg = theme_value("ai_chat_panel.quick_choice.input_bg", colors["base"])
        input_text = theme_value("ai_chat_panel.quick_choice.input_text", colors["text"])
        input_border = theme_value("ai_chat_panel.quick_choice.input_border", colors["mid"])
        list_bg = theme_value("ai_chat_panel.quick_choice.list_bg", colors["base"])
        list_text = theme_value("ai_chat_panel.quick_choice.list_text", colors["text"])
        list_border = theme_value("ai_chat_panel.quick_choice.list_border", colors["mid"])
        selected_bg = theme_value("ai_chat_panel.quick_choice.selected_bg", colors["highlight"])
        selected_text = theme_value("ai_chat_panel.quick_choice.selected_text", colors["highlighted_text"])
        hint_color = theme_value("ai_chat_panel.quick_choice.hint", colors["disabled_text"])
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        card = QtWidgets.QFrame(self)
        card.setObjectName("QuickChoiceCard")
        card.setStyleSheet(
            "QFrame#QuickChoiceCard {"
            f"  background: {card_bg};"
            f"  border: 1px solid {card_border};"
            "  border-radius: 8px;"
            "}"
        )
        outer.addWidget(card)
        layout = QtWidgets.QVBoxLayout(card)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        title_label = QtWidgets.QLabel(title, card)
        title_label.setStyleSheet(f"font-weight: 600; font-size: 11px; color: {title_color};")
        layout.addWidget(title_label)
        self.search = QtWidgets.QLineEdit(card)
        self.search.setPlaceholderText(placeholder)
        self.search.setStyleSheet(
            "padding: 6px;"
            f"background: {input_bg};"
            f"color: {input_text};"
            f"border: 1px solid {input_border};"
            "border-radius: 6px;"
            "font-size: 12px;"
        )
        self.search.textChanged.connect(self._refresh)
        self.search.returnPressed.connect(self._accept_current)
        layout.addWidget(self.search)
        self.list_widget = QtWidgets.QListWidget(card)
        self.list_widget.setFocusPolicy(Qt.NoFocus)
        self.list_widget.setStyleSheet(
            "QListWidget {"
            f"  background: {list_bg};"
            f"  color: {list_text};"
            f"  border: 1px solid {list_border};"
            "  border-radius: 6px;"
            "  padding: 4px;"
            "  font-size: 11px;"
            "}"
            "QListWidget::item { padding: 4px; border-radius: 4px; }"
            f"QListWidget::item:selected {{ background: {selected_bg}; color: {selected_text}; }}"
        )
        self.list_widget.itemActivated.connect(self._accept_current)
        self.list_widget.itemDoubleClicked.connect(self._accept_current)
        layout.addWidget(self.list_widget)
        hint = QtWidgets.QLabel("↑↓ to navigate, Enter to select, Esc to cancel", card)
        hint.setStyleSheet(f"color: {hint_color}; font-size: 10px;")
        layout.addWidget(hint)
        self.resize(420, 300)

    def set_items(self, items: list[str]) -> None:
        self._items = list(items)
        self._refresh()

    def popup_at(self, anchor: QtCore.QPoint) -> None:
        parent = self.parentWidget()
        if parent:
            width = max(260, min(420, max(300, parent.width() // 2)))
            height = min(300, max(180, parent.height() // 3))
            self.resize(width, height)
        try:
            geo = popup_available_geometry(anchor=anchor, parent=parent or self)
            desired = QtCore.QPoint(anchor.x() - self.width() // 2, anchor.y() - self.height() // 2)
            self.move(clamp_popup_top_left(desired, self.size(), geo))
        except Exception:
            pass
        self.show()
        self.raise_()
        self.search.setFocus(QtCore.Qt.PopupFocusReason)
        self.search.selectAll()

    def _refresh(self) -> None:
        term = self.search.text().strip().lower()
        self.list_widget.clear()
        matches = [item for item in self._items if not term or term in item.lower()]
        for item in matches:
            self.list_widget.addItem(item)
        if self.list_widget.count():
            self.list_widget.setCurrentRow(0)

    def _accept_current(self) -> None:
        current = self.list_widget.currentItem()
        if not current:
            return
        self.chosen.emit(current.text())
        self.accept()

    def keyPressEvent(self, event):  # type: ignore[override]
        if event.key() == QtCore.Qt.Key_Down:
            row = min(self.list_widget.currentRow() + 1, self.list_widget.count() - 1)
            self.list_widget.setCurrentRow(max(0, row))
            return
        if event.key() == QtCore.Qt.Key_Up:
            row = max(0, self.list_widget.currentRow() - 1)
            self.list_widget.setCurrentRow(row)
            return
        super().keyPressEvent(event)


class ChatTreeWidget(QtWidgets.QTreeWidget):
    itemMoveRequested = QtCore.Signal(int, int, int, str)
    deleteRequested = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._accent_color = QColor(theme_value("ai_chat_panel.chat_html.accent", "#7fd4a7"))
        self._drag_session_id: Optional[int] = None
        self._drag_item_type: str = ""
        self._drop_target: Optional[tuple[QtWidgets.QTreeWidgetItem, int, str]] = None
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDefaultDropAction(Qt.MoveAction)

    def set_vault_accent_color(self, color_hex: Optional[str]) -> None:
        color = QColor((color_hex or "").strip()) if color_hex else QColor()
        if not color.isValid():
            color = QColor(theme_value("ai_chat_panel.chat_html.accent", "#7fd4a7"))
        self._accent_color = color
        self.viewport().update()

    def startDrag(self, supportedActions):  # type: ignore[override]
        item = self.currentItem()
        data = item.data(0, QtCore.Qt.UserRole) if item else None
        if not isinstance(data, dict) or data.get("type") not in {"chat", "folder"}:
            return
        if data.get("type") == "folder" and data.get("path") == "/":
            return
        try:
            self._drag_session_id = int(data.get("id"))
            self._drag_item_type = str(data.get("type") or "")
        except Exception:
            self._drag_session_id = None
            self._drag_item_type = ""
            return
        super().startDrag(supportedActions)
        self._drag_session_id = None
        self._drag_item_type = ""
        self._drop_target = None
        self.viewport().update()

    def dragEnterEvent(self, event):  # type: ignore[override]
        if self._drag_session_id is None:
            event.ignore()
            return
        event.acceptProposedAction()

    def dragMoveEvent(self, event):  # type: ignore[override]
        if self._drag_session_id is None:
            event.ignore()
            return
        target = self._resolve_drop_target(event.position().toPoint())
        self._drop_target = target
        if target is None:
            event.ignore()
        else:
            event.acceptProposedAction()
        self.viewport().update()

    def dragLeaveEvent(self, event):  # type: ignore[override]
        self._drop_target = None
        self.viewport().update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):  # type: ignore[override]
        if self._drag_session_id is None:
            event.ignore()
            return
        target = self._resolve_drop_target(event.position().toPoint())
        self._drop_target = None
        self.viewport().update()
        if target is None:
            event.ignore()
            return
        folder_item, insert_index, _mode = target
        data = folder_item.data(0, QtCore.Qt.UserRole) or {}
        try:
            folder_id = int(data.get("id"))
            session_id = int(self._drag_session_id)
            dragged_type = self._drag_item_type
        except Exception:
            event.ignore()
            return
        self.itemMoveRequested.emit(session_id, folder_id, insert_index, dragged_type)
        event.acceptProposedAction()

    def keyPressEvent(self, event):  # type: ignore[override]
        if event.key() == QtCore.Qt.Key_Delete and not event.modifiers():
            self.deleteRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):  # type: ignore[override]
        super().paintEvent(event)
        if not self._drop_target:
            return
        item, insert_index, mode = self._drop_target
        painter = QPainter(self.viewport())
        color = QColor(self._accent_color)
        if mode == "inside":
            rect = self.visualItemRect(item).adjusted(4, 2, -4, -2)
            fill = QColor(color)
            fill.setAlpha(40)
            painter.fillRect(rect, fill)
            pen = QtCore.Qt.PenStyle.SolidLine
            painter.setPen(QColor(color))
            painter.drawRoundedRect(rect, 4, 4)
        else:
            rect = self.visualItemRect(item)
            parent = item.parent()
            if parent:
                x = self.visualItemRect(parent).left() + 18
            else:
                x = rect.left() + 8
            y = rect.top() if insert_index <= self._row_for_item(item) else rect.bottom()
            line_color = QColor(color)
            line_color.setAlpha(230)
            pen = painter.pen()
            pen.setColor(line_color)
            pen.setWidth(3)
            painter.setPen(pen)
            painter.drawLine(x, y, self.viewport().width() - 8, y)
            painter.setBrush(line_color)
            painter.drawEllipse(QtCore.QPoint(x, y), 4, 4)
        painter.end()

    def _row_for_item(self, item: QtWidgets.QTreeWidgetItem) -> int:
        parent = item.parent()
        if parent is None:
            return self.indexOfTopLevelItem(item)
        return parent.indexOfChild(item)

    def _typed_insert_index_for_parent(
        self, parent: QtWidgets.QTreeWidgetItem, before_item: Optional[QtWidgets.QTreeWidgetItem] = None
        , item_type: str = "chat"
    ) -> int:
        count = 0
        for idx in range(parent.childCount()):
            child = parent.child(idx)
            if child is before_item:
                break
            data = child.data(0, QtCore.Qt.UserRole) or {}
            if data.get("type") == item_type:
                count += 1
        return count

    def _root_folder_item(self) -> Optional[QtWidgets.QTreeWidgetItem]:
        for i in range(self.topLevelItemCount()):
            item = self.topLevelItem(i)
            data = item.data(0, QtCore.Qt.UserRole) or {}
            if data.get("type") == "folder" and data.get("path") == "/":
                return item
        return self.topLevelItem(0) if self.topLevelItemCount() else None

    def _resolve_drop_target(
        self, pos: QtCore.QPoint
    ) -> Optional[tuple[QtWidgets.QTreeWidgetItem, int, str]]:
        item = self.itemAt(pos)
        if item is None:
            root_item = self._root_folder_item()
            if root_item is None:
                return None
            dragged_type = self._dragged_type()
            if dragged_type == "folder":
                return root_item, self._typed_insert_index_for_parent(root_item, item_type="folder"), "inside"
            return root_item, self._typed_insert_index_for_parent(root_item, item_type="chat"), "inside"
        data = item.data(0, QtCore.Qt.UserRole) or {}
        item_type = data.get("type")
        dragged_type = self._dragged_type()
        if item_type == "folder":
            if dragged_type == "folder":
                rect = self.visualItemRect(item)
                parent = item.parent() or self._root_folder_item()
                if parent is None:
                    return None
                if pos.y() < rect.top() + max(6, rect.height() // 4):
                    return parent, self._typed_insert_index_for_parent(parent, before_item=item, item_type="folder"), "between"
                if pos.y() > rect.bottom() - max(6, rect.height() // 4):
                    return parent, self._typed_insert_index_for_parent(parent, before_item=item, item_type="folder") + 1, "between"
                dragged_id = self._drag_session_id
                target_id = data.get("id")
                if dragged_id is not None and int(target_id or -1) == int(dragged_id):
                    return None
                return item, self._typed_insert_index_for_parent(item, item_type="folder"), "inside"
            return item, self._typed_insert_index_for_parent(item, item_type="chat"), "inside"
        if item_type != "chat" or dragged_type == "folder":
            return None
        parent = item.parent() or self._root_folder_item()
        if parent is None:
            return None
        rect = self.visualItemRect(item)
        insert_index = self._typed_insert_index_for_parent(parent, before_item=item, item_type="chat")
        if pos.y() >= rect.center().y():
            insert_index += 1
        return parent, insert_index, "between"

    def _dragged_type(self) -> str:
        return self._drag_item_type

def fetch_and_cache_models(server_config: dict) -> List[str]:
    """Fetch models from the server and cache them in the config file under 'server_models'."""
    server = server_config or {}
    fallback_model = server.get("default_model") or "gpt-3.5-turbo"
    base_url = server.get("base_url", "")
    if not base_url or not server.get("name"):
        return [fallback_model]
    models_path = server.get("models_path") or ("/mods" if server.get("auth_mode") == "proxy" else "/v1/models")
    url = compose_url(base_url, models_path)
    headers = build_auth_headers(server)
    verify = bool(server.get("verify_ssl", True))
    try:
        _log_ai_chat(f"[AIChat][models request] url={url}")
        with httpx.Client(timeout=build_httpx_timeout(server), verify=verify) as client:
            resp = client.get(url, headers=headers)
            resp.raise_for_status()
            _log_ai_chat(f"[AIChat][models response] {resp.status_code} {resp.text[:500]}")
            payload = resp.json()
    except Exception as exc:
        print(f"Error fetching models from {url}: {exc}")
        payload = None
    model_ids: List[str] = []
    if isinstance(payload, dict):
        if "data" in payload and isinstance(payload["data"], list):
            data_list = payload["data"]
            if data_list and isinstance(data_list[0], dict):
                model_ids = [item.get("id") for item in data_list if item.get("id")]
            else:
                model_ids = [str(item) for item in data_list if item]
        elif "models" in payload and isinstance(payload["models"], list):
            model_ids = [str(item) for item in payload["models"] if item]
    elif isinstance(payload, list):
        if payload and isinstance(payload[0], dict):
            model_ids = [item.get("id") for item in payload if item.get("id")]
        else:
            model_ids = [str(item) for item in payload if item]
    cleaned = sorted({m for m in model_ids if m})
    if not cleaned:
        cleaned = [fallback_model]
    # Cache in config
    payload = stillpoint_config._read_global_config()
    server_models = payload.get("server_models", {})
    server_models[server["name"]] = cleaned
    stillpoint_config._update_global_config({"server_models": server_models})
    return cleaned


def normalize_base_url(url: str) -> str:
    if not url:
        return ""
    return url.rstrip("/")



def to_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "y", "on")
    return bool(value)


def build_default_server_configs():
    servers = [
        {
            "name": "LM Studio",
            "base_url": normalize_base_url(DEFAULT_LM_STUDIO_URL),
            "auth_mode": "proxy",
            "api_secret": "",
            "api_key": "",
            "custom_header_name": "",
            "custom_header_value": "",
            "models_path": "/v1/models",
            "chat_path": "/v1/chat/completions",
            "verify_ssl": True,
            "default_model": "gpt-3.5-turbo",
            "auto_summarize": True,
        },
        {
            "name": "OpenAI Compatible (8000)",
            "base_url": "http://localhost:8000",
            "auth_mode": "proxy",
            "api_secret": "",
            "api_key": "",
            "custom_header_name": "",
            "custom_header_value": "",
            "models_path": "/v1/models",
            "chat_path": "/v1/chat/completions",
            "verify_ssl": True,
            "default_model": "gpt-3.5-turbo",
            "auto_summarize": True,
        },
        {
            "name": "OpenAI Compatible (8080)",
            "base_url": "http://localhost:8080",
            "auth_mode": "proxy",
            "api_secret": "",
            "api_key": "",
            "custom_header_name": "",
            "custom_header_value": "",
            "models_path": "/v1/models",
            "chat_path": "/v1/chat/completions",
            "verify_ssl": True,
            "default_model": "gpt-3.5-turbo",
            "auto_summarize": True,
        },
    ]
    return servers


class ServerManager:
    SERVERS_KEY = "servers"
    ACTIVE_SERVER_KEY = "active_server"

    def __init__(self, config_path: Optional[Path] = None):
        self._servers_cache: Optional[List[dict]] = None

    # No longer needed: _load_file and _save_file

    def _normalize_server(self, entry: dict) -> dict:
        entry = entry or {}
        auth_mode = entry.get("auth_mode") or ("proxy" if entry.get("api_secret") else "openai")
        base_url = normalize_base_url(entry.get("base_url", ""))
        models_path = entry.get("models_path") or ("/mods" if auth_mode == "proxy" else "/v1/models")
        chat_path = entry.get("chat_path") or "/v1/chat/completions"
        name = entry.get("name") or (base_url or "Server")
        default_model = entry.get("default_model") or "gpt-3.5-turbo"
        return {
            "name": name,
            "base_url": base_url,
            "auth_mode": auth_mode,
            "api_secret": entry.get("api_secret", ""),
            "api_key": entry.get("api_key", ""),
            "custom_header_name": entry.get("custom_header_name", ""),
            "custom_header_value": entry.get("custom_header_value", ""),
            "models_path": models_path,
            "chat_path": chat_path,
            "verify_ssl": bool(entry.get("verify_ssl", True)),
            "default_model": default_model,
            "auto_summarize": to_bool(entry.get("auto_summarize"), default=True),
        }

    def load_servers(self) -> List[dict]:
        if self._servers_cache is not None:
            return list(self._servers_cache)
        payload = stillpoint_config._read_global_config()
        servers = payload.get(self.SERVERS_KEY, [])
        if not servers:
            servers = build_default_server_configs()
        normalized = [self._normalize_server(entry) for entry in servers if entry]
        self._servers_cache = normalized
        if not payload.get(self.SERVERS_KEY):
            stillpoint_config._update_global_config({self.SERVERS_KEY: normalized})
        return list(normalized)

    def list_server_names(self) -> List[str]:
        return [server["name"] for server in self.load_servers()]

    def get_server(self, name: Optional[str]) -> Optional[dict]:
        if not name:
            return None
        for server in self.load_servers():
            if server["name"] == name:
                return server
        return None

    def set_active_server(self, name: str) -> None:
        if name and self.get_server(name):
            stillpoint_config._update_global_config({self.ACTIVE_SERVER_KEY: name})
            self._servers_cache = None

    def get_active_server_name(self) -> Optional[str]:
        payload = stillpoint_config._read_global_config()
        active = payload.get(self.ACTIVE_SERVER_KEY)
        names = self.list_server_names()
        if active in names:
            return active
        if names:
            self.set_active_server(names[0])
            return names[0]
        return None

    def add_or_update_server(self, server: dict) -> dict:
        servers = self.load_servers()
        target_name = server.get("name")
        original_name = server.get("original_name")
        updated = False
        for idx, existing in enumerate(servers):
            if existing["name"] == target_name or (original_name and existing["name"] == original_name):
                servers[idx] = self._normalize_server(server)
                updated = True
                break
        if not updated:
            if any(existing["name"] == target_name for existing in servers):
                raise ValueError(f"A server named '{target_name}' already exists.")
            servers.append(self._normalize_server(server))
        payload = stillpoint_config._read_global_config()
        if original_name and payload.get(self.ACTIVE_SERVER_KEY) == original_name:
            stillpoint_config._update_global_config({self.ACTIVE_SERVER_KEY: target_name})
        stillpoint_config._update_global_config({self.SERVERS_KEY: servers})
        self._servers_cache = None
        return self.get_server(target_name) or self._normalize_server(server)

    def delete_server(self, name: str) -> List[dict]:
        servers = [srv for srv in self.load_servers() if srv["name"] != name]
        if not servers:
            servers = build_default_server_configs()
        stillpoint_config._update_global_config({self.SERVERS_KEY: servers})
        active_name = self.get_active_server_name()
        if active_name == name and servers:
            stillpoint_config._update_global_config({self.ACTIVE_SERVER_KEY: servers[0]["name"]})
        self._servers_cache = None
        return self.load_servers()


class AIChatStore:
    """Persist chats and messages in a per-vault .stillpoint/ai-chats.db."""

    def __init__(self, db_path: Optional[Path] = None, vault_root: Optional[str] = None):
        if db_path:
            self.db_path = Path(db_path)
        elif vault_root:
            self.db_path = config.vault_state_dir(vault_root) / "ai-chats.db"
        else:
            self.db_path = Path.home() / ".stillpoint" / "ai-chats.db"
        self._ensure_db()

    def _ensure_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                parent_id INTEGER,
                path TEXT,
                type TEXT DEFAULT 'chat',
                auto_title INTEGER DEFAULT 1,
                sort_order INTEGER DEFAULT 0,
                last_model TEXT,
                last_server TEXT,
                system_prompt TEXT,
                ai_conversation_id INTEGER,
                agent_mode TEXT NOT NULL DEFAULT 'chat'
            )
            """
        )
        cur.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_path_type
            ON sessions(path, type)
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                session_id INTEGER,
                role TEXT,
                content TEXT
            )
            """
        )
        conn.commit()
        # Backfill missing columns for existing DBs
        try:
            cur.execute("PRAGMA table_info(sessions)")
            cols = [row[1] for row in cur.fetchall()]
            schema_updated = False
            if "last_model" not in cols:
                cur.execute("ALTER TABLE sessions ADD COLUMN last_model TEXT")
                schema_updated = True
            if "auto_title" not in cols:
                cur.execute("ALTER TABLE sessions ADD COLUMN auto_title INTEGER DEFAULT 1")
                schema_updated = True
            if "sort_order" not in cols:
                cur.execute("ALTER TABLE sessions ADD COLUMN sort_order INTEGER DEFAULT 0")
                schema_updated = True
            if "last_server" not in cols:
                cur.execute("ALTER TABLE sessions ADD COLUMN last_server TEXT")
                schema_updated = True
            if "system_prompt" not in cols:
                cur.execute("ALTER TABLE sessions ADD COLUMN system_prompt TEXT")
                schema_updated = True
            if "ai_conversation_id" not in cols:
                cur.execute("ALTER TABLE sessions ADD COLUMN ai_conversation_id INTEGER")
                schema_updated = True
            if "agent_mode" not in cols:
                cur.execute("ALTER TABLE sessions ADD COLUMN agent_mode TEXT NOT NULL DEFAULT 'chat'")
                schema_updated = True
            if schema_updated:
                conn.commit()
            if "sort_order" not in cols:
                cur.execute(
                    """
                    WITH ranked AS (
                        SELECT id, ROW_NUMBER() OVER (
                            PARTITION BY COALESCE(parent_id, -1)
                            ORDER BY id
                        ) AS seq
                        FROM sessions
                    )
                    UPDATE sessions
                    SET sort_order = (
                        SELECT seq FROM ranked WHERE ranked.id = sessions.id
                    )
                    """
                )
                conn.commit()
            if "ai_conversation_id" in cols:
                cur.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_sessions_ai_conversation
                    ON sessions(ai_conversation_id)
                    """
                )
        except Exception:
            pass
        conn.close()
        self._ensure_root_folder()

    def _ensure_root_folder(self) -> int:
        root = self.get_session_by_path("/", "folder")
        if root:
            return root["id"]
        return self._create_session("Chats", None, "/", "folder")

    def get_session_by_id(self, session_id: int) -> Optional[Dict]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM sessions WHERE id = ?",
            (session_id,),
        )
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else None

    def _create_session(self, name: str, parent_id: Optional[int], path: str, type_: str) -> int:
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        sort_order = self._next_sort_order(conn, parent_id)
        cur.execute(
            "INSERT OR REPLACE INTO sessions (name, parent_id, path, type, auto_title, sort_order, last_model, last_server, system_prompt) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, parent_id, path, type_, 1 if type_ == "chat" else 0, sort_order, None, None, None),
        )
        conn.commit()
        new_id = cur.lastrowid
        conn.close()
        return new_id

    def get_session_by_path(self, path: str, type_: str) -> Optional[Dict]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            "SELECT id, name, parent_id, path, type, auto_title, sort_order, last_model, last_server, system_prompt, ai_conversation_id FROM sessions WHERE path = ? AND type = ?",
            (path, type_),
        )
        row = cur.fetchone()
        conn.close()
        return dict(row) if row else None

    def get_sessions(self) -> List[Dict]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, name, parent_id, path, type, auto_title, sort_order, last_model, last_server, system_prompt, ai_conversation_id
            FROM sessions
            ORDER BY COALESCE(parent_id, -1), sort_order, id
            """
        )
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

    def _next_sort_order(self, conn: sqlite3.Connection, parent_id: Optional[int]) -> int:
        cur = conn.cursor()
        if parent_id is None:
            cur.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM sessions WHERE parent_id IS NULL")
        else:
            cur.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM sessions WHERE parent_id = ?", (parent_id,))
        row = cur.fetchone()
        return int(row[0] or 1)

    def _normalize_folder_path(self, folder_path: Optional[str]) -> str:
        if not folder_path:
            return "/"
        cleaned = folder_path.strip()
        if not cleaned or cleaned == "/":
            return "/"
        return "/" + Path(cleaned.lstrip("/")).as_posix()

    def _ensure_folder_chain(self, folder_path: str) -> Tuple[int, str]:
        folder_path = self._normalize_folder_path(folder_path)
        parts = [part for part in Path(folder_path.lstrip("/")).parts]
        parent_id = self._ensure_root_folder()
        current_path = "/"
        for part in parts:
            current_path = f"{current_path.rstrip('/')}/{part}"
            existing = self.get_session_by_path(current_path, "folder")
            if existing:
                parent_id = existing["id"]
                continue
            parent_id = self._create_session(part, parent_id, current_path, "folder")
        return parent_id, folder_path

    def _unique_chat_path(self, folder_path: str, base_name: str) -> str:
        base_path = self._normalize_folder_path(folder_path).rstrip("/")
        candidate = f"{base_path}/{base_name}".replace("//", "/")
        idx = 2
        while self.get_session_by_path(candidate, "chat"):
            candidate = f"{base_path}/{base_name}-{idx}"
            idx += 1
        return candidate

    def create_named_chat(self, folder_path: str, name: str) -> Dict:
        parent_id, folder_path = self._ensure_folder_chain(folder_path)
        chat_path = self._unique_chat_path(folder_path, name or "Chat")
        chat_id = self._create_session(name or "Chat", parent_id, chat_path, "chat")
        return {"id": chat_id, "name": name or "Chat", "parent_id": parent_id, "path": chat_path, "type": "chat"}

    def get_or_create_named_chat(self, folder_path: str, name: str) -> Dict:
        """Return a stable named chat for a folder, creating it if needed."""
        folder_path = self._normalize_folder_path(folder_path)
        parent_id, folder_path = self._ensure_folder_chain(folder_path)
        base_name = name or "Chat"
        if folder_path == "/":
            chat_path = f"/{base_name}"
        else:
            chat_path = f"{folder_path.rstrip('/')}/{base_name}".replace("//", "/")
        existing = self.get_session_by_path(chat_path, "chat")
        if existing:
            return existing
        chat_id = self._create_session(base_name, parent_id, chat_path, "chat")
        return {"id": chat_id, "name": base_name, "parent_id": parent_id, "path": chat_path, "type": "chat"}

    def get_or_create_chat_for_page(self, rel_path: Optional[str]) -> Optional[Dict]:
        if not rel_path:
            return self.get_session_by_path("/", "chat") or self._create_root_chat()
        path_obj = Path(rel_path.lstrip("/"))
        folder_path = self._normalize_folder_path("/" + path_obj.parent.as_posix())
        parent_id, folder_path = self._ensure_folder_chain(folder_path)
        chat_name = path_obj.stem or Path(folder_path).name or "Chat"
        existing_chat = self.get_session_by_path(folder_path, "chat")
        if existing_chat:
            return existing_chat
        chat_id = self._create_session(chat_name, parent_id, folder_path, "chat")
        return {"id": chat_id, "name": chat_name, "parent_id": parent_id, "path": folder_path, "type": "chat"}

    def _create_root_chat(self) -> Dict:
        root_id = self._ensure_root_folder()
        chat_id = self._create_session("New Chat", root_id, "/new-chat", "chat")
        return {"id": chat_id, "name": "New Chat", "parent_id": root_id, "path": "/new-chat", "type": "chat", "auto_title": 1}

    def get_messages(self, session_id: int) -> List[Tuple[str, str]]:
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("SELECT role, content FROM messages WHERE session_id = ?", (session_id,))
        rows = cur.fetchall()
        conn.close()
        return [(row[0], row[1]) for row in rows]

    def save_message(self, session_id: int, role: str, content: str) -> None:
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("INSERT INTO messages (session_id, role, content) VALUES (?, ?, ?)", (session_id, role, content))
        conn.commit()
        conn.close()

    def update_session_last_model(self, session_id: int, model: str) -> None:
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("UPDATE sessions SET last_model = ? WHERE id = ?", (model, session_id))
        conn.commit()
        conn.close()

    def update_session_agent_mode(self, session_id: int, mode: str) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("UPDATE sessions SET agent_mode = ? WHERE id = ?", (normalize_mode(mode), session_id))

    def update_session_last_server(self, session_id: int, server_name: str) -> None:
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("UPDATE sessions SET last_server = ? WHERE id = ?", (server_name, session_id))
        conn.commit()
        conn.close()

    def update_session_system_prompt(self, session_id: int, prompt: Optional[str]) -> None:
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("UPDATE sessions SET system_prompt = ? WHERE id = ?", (prompt, session_id))
        conn.commit()
        conn.close()

    def update_session_ai_conversation(self, session_id: int, conv_id: Optional[int]) -> None:
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("UPDATE sessions SET ai_conversation_id = ? WHERE id = ?", (conv_id, session_id))
        conn.commit()
        conn.close()

    def rename_session(self, session_id: int, new_name: str, *, manual: bool = False) -> None:
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        if manual:
            cur.execute("UPDATE sessions SET name = ?, auto_title = 0 WHERE id = ?", (new_name, session_id))
        else:
            cur.execute("UPDATE sessions SET name = ? WHERE id = ?", (new_name, session_id))
        conn.commit()
        conn.close()

    def _unique_chat_path_for_parent(
        self,
        conn: sqlite3.Connection,
        folder_path: str,
        base_name: str,
        *,
        exclude_session_id: Optional[int] = None,
    ) -> str:
        base_path = self._normalize_folder_path(folder_path).rstrip("/")
        slug = base_name or "Chat"
        candidate = f"{base_path}/{slug}".replace("//", "/")
        idx = 2
        cur = conn.cursor()
        while True:
            if exclude_session_id is None:
                cur.execute("SELECT 1 FROM sessions WHERE path = ? AND type = 'chat' LIMIT 1", (candidate,))
            else:
                cur.execute(
                    "SELECT 1 FROM sessions WHERE path = ? AND type = 'chat' AND id != ? LIMIT 1",
                    (candidate, exclude_session_id),
                )
            if not cur.fetchone():
                return candidate
            candidate = f"{base_path}/{slug}-{idx}"
            idx += 1

    def _unique_folder_path_for_parent(
        self,
        conn: sqlite3.Connection,
        parent_folder_path: str,
        base_name: str,
        *,
        exclude_session_id: Optional[int] = None,
    ) -> str:
        parent_path = self._normalize_folder_path(parent_folder_path).rstrip("/")
        slug = base_name or "Folder"
        candidate = f"{parent_path}/{slug}".replace("//", "/")
        idx = 2
        cur = conn.cursor()
        while True:
            if exclude_session_id is None:
                cur.execute("SELECT 1 FROM sessions WHERE path = ? AND type = 'folder' LIMIT 1", (candidate,))
            else:
                cur.execute(
                    "SELECT 1 FROM sessions WHERE path = ? AND type = 'folder' AND id != ? LIMIT 1",
                    (candidate, exclude_session_id),
                )
            if not cur.fetchone():
                return candidate
            candidate = f"{parent_path}/{slug}-{idx}"
            idx += 1

    def move_chat(self, session_id: int, folder_id: int, insert_index: int) -> Optional[Dict]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT id, name, parent_id, path, type FROM sessions WHERE id = ?", (session_id,))
        session = cur.fetchone()
        cur.execute("SELECT id, path, type FROM sessions WHERE id = ?", (folder_id,))
        folder = cur.fetchone()
        if not session or not folder or session["type"] != "chat" or folder["type"] != "folder":
            conn.close()
            return None
        new_parent_id = int(folder["id"])
        folder_path = str(folder["path"] or "/")
        cur.execute(
            "SELECT id FROM sessions WHERE type = 'chat' AND parent_id = ? ORDER BY sort_order, id",
            (new_parent_id,),
        )
        sibling_ids = [int(row[0]) for row in cur.fetchall() if int(row[0]) != session_id]
        insert_at = max(0, min(int(insert_index), len(sibling_ids)))
        sibling_ids.insert(insert_at, session_id)
        new_path = self._unique_chat_path_for_parent(
            conn, folder_path, str(session["name"] or "Chat"), exclude_session_id=session_id
        )
        cur.execute(
            "UPDATE sessions SET parent_id = ?, path = ? WHERE id = ?",
            (new_parent_id, new_path, session_id),
        )
        for idx, sibling_id in enumerate(sibling_ids, start=1):
            cur.execute("UPDATE sessions SET sort_order = ? WHERE id = ?", (idx, sibling_id))
        conn.commit()
        cur.execute(
            "SELECT id, name, parent_id, path, type, auto_title, sort_order, last_model, last_server, system_prompt, ai_conversation_id FROM sessions WHERE id = ?",
            (session_id,),
        )
        moved = cur.fetchone()
        conn.close()
        return dict(moved) if moved else None

    def move_folder(self, session_id: int, target_parent_id: int, insert_index: int) -> Optional[Dict]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("SELECT id, name, parent_id, path, type FROM sessions WHERE id = ?", (session_id,))
        session = cur.fetchone()
        cur.execute("SELECT id, path, type FROM sessions WHERE id = ?", (target_parent_id,))
        target_parent = cur.fetchone()
        if (
            not session
            or not target_parent
            or session["type"] != "folder"
            or target_parent["type"] != "folder"
            or str(session["path"] or "/") == "/"
        ):
            conn.close()
            return None
        old_path = str(session["path"] or "/")
        target_parent_path = str(target_parent["path"] or "/")
        if target_parent_path == old_path or target_parent_path.startswith(f"{old_path.rstrip('/')}/"):
            conn.close()
            return None
        new_parent_id = int(target_parent["id"])
        cur.execute(
            "SELECT id FROM sessions WHERE type = 'folder' AND parent_id = ? ORDER BY sort_order, id",
            (new_parent_id,),
        )
        sibling_ids = [int(row[0]) for row in cur.fetchall() if int(row[0]) != session_id]
        insert_at = max(0, min(int(insert_index), len(sibling_ids)))
        sibling_ids.insert(insert_at, session_id)
        new_path = self._unique_folder_path_for_parent(
            conn, target_parent_path, str(session["name"] or "Folder"), exclude_session_id=session_id
        )
        cur.execute(
            "UPDATE sessions SET parent_id = ?, path = ? WHERE id = ?",
            (new_parent_id, new_path, session_id),
        )
        old_prefix = f"{old_path.rstrip('/')}/"
        new_prefix = f"{new_path.rstrip('/')}/"
        cur.execute("SELECT id, path FROM sessions WHERE path LIKE ?", (f"{old_prefix}%",))
        descendants = cur.fetchall()
        for row in descendants:
            descendant_path = str(row["path"] or "")
            updated_path = f"{new_prefix}{descendant_path[len(old_prefix):]}"
            cur.execute("UPDATE sessions SET path = ? WHERE id = ?", (updated_path, int(row["id"])))
        for idx, sibling_id in enumerate(sibling_ids, start=1):
            cur.execute("UPDATE sessions SET sort_order = ? WHERE id = ?", (idx, sibling_id))
        conn.commit()
        cur.execute(
            "SELECT id, name, parent_id, path, type, auto_title, sort_order, last_model, last_server, system_prompt, ai_conversation_id FROM sessions WHERE id = ?",
            (session_id,),
        )
        moved = cur.fetchone()
        conn.close()
        return dict(moved) if moved else None

    def can_auto_title(self, session_id: int) -> bool:
        session = self.get_session_by_id(session_id)
        if not session:
            return False
        return bool(session.get("auto_title", 1))

    def clear_chat(self, session_id: int) -> None:
        """Delete all messages for a chat and reset last-used metadata."""
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        conn.commit()
        conn.close()

    def delete_session(self, session_id: int) -> None:
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        cur.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        conn.commit()
        conn.close()

    def delete_message(self, session_id: int, role: str, content: str) -> None:
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute("DELETE FROM messages WHERE session_id = ? AND role = ? AND content = ?", (session_id, role, content))
        conn.commit()
        conn.close()

    def has_chat_for_path(self, rel_path: Optional[str]) -> bool:
        """Return True if a chat exists for the given page path."""
        if not rel_path:
            return bool(self.get_session_by_path("/", "chat"))
        path_obj = Path(rel_path.lstrip("/"))
        folder_path = self._normalize_folder_path("/" + path_obj.parent.as_posix())
        return bool(self.get_session_by_path(folder_path, "chat"))

    def has_chats_under(self, folder_path: Optional[str]) -> bool:
        """Return True if any chat exists at or under the given folder path."""
        if not folder_path:
            return False
        normalized = self._normalize_folder_path(folder_path)
        like_pattern = f"{normalized.rstrip('/')}/%"
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute(
            "SELECT 1 FROM sessions WHERE type = 'chat' AND (path = ? OR path LIKE ?) LIMIT 1",
            (normalized, like_pattern),
        )
        row = cur.fetchone()
        conn.close()
        return bool(row)

    def count_chats_under(self, folder_path: Optional[str]) -> int:
        """Return the number of chats at or under the given folder path."""
        if not folder_path:
            return 0
        normalized = self._normalize_folder_path(folder_path)
        like_pattern = f"{normalized.rstrip('/')}/%"
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) FROM sessions WHERE type = 'chat' AND (path = ? OR path LIKE ?)",
            (normalized, like_pattern),
        )
        row = cur.fetchone()
        conn.close()
        return int(row[0] or 0) if row else 0

    def get_chats_under(self, folder_path: Optional[str]) -> list[Dict]:
        """Return chat sessions at or under the given folder path."""
        if not folder_path:
            return []
        normalized = self._normalize_folder_path(folder_path)
        like_pattern = f"{normalized.rstrip('/')}/%"
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(
            """
            SELECT id, name, parent_id, path, type, auto_title, sort_order, last_model, last_server, system_prompt, ai_conversation_id
            FROM sessions
            WHERE type = 'chat' AND (path = ? OR path LIKE ?)
            ORDER BY sort_order, id
            """,
            (normalized, like_pattern),
        )
        rows = [dict(row) for row in cur.fetchall()]
        conn.close()
        return rows

    def delete_chats_under(self, folder_path: Optional[str]) -> None:
        """Delete chats and their messages at or under the given folder path."""
        if not folder_path:
            return
        normalized = self._normalize_folder_path(folder_path)
        like_pattern = f"{normalized.rstrip('/')}/%"
        conn = sqlite3.connect(self.db_path)
        cur = conn.cursor()
        cur.execute(
            "SELECT id FROM sessions WHERE type = 'chat' AND (path = ? OR path LIKE ?)",
            (normalized, like_pattern),
        )
        ids = [row[0] for row in cur.fetchall()]
        if ids:
            cur.execute(f"DELETE FROM messages WHERE session_id IN ({','.join('?' for _ in ids)})", ids)
            cur.execute(f"DELETE FROM sessions WHERE id IN ({','.join('?' for _ in ids)})", ids)
            conn.commit()
        conn.close()


def get_available_models(server_config: Optional[dict]) -> List[str]:
    server = server_config or {}
    fallback_model = server.get("default_model") or "gpt-3.5-turbo"
    if not server.get("name"):
        return [fallback_model]
    payload = stillpoint_config._read_global_config()
    server_models = payload.get("server_models", {})
    models = server_models.get(server["name"], [])
    if not models:
        return [fallback_model]
    return sorted(set(models))


def resolve_operations_server_and_model(
    server_manager: Optional["ServerManager"] = None,
) -> Optional[tuple[dict, str]]:
    """Resolve the configured server/model for bounded StillPoint operations."""
    try:
        manager = server_manager or ServerManager()
    except Exception:
        return None

    server: dict = {}
    try:
        configured_server = (stillpoint_config.load_default_ai_server() or "").strip()
    except Exception:
        configured_server = ""
    if configured_server:
        try:
            server = manager.get_server(configured_server) or {}
        except Exception:
            server = {}
    if not server:
        try:
            servers = manager.load_servers()
            if servers:
                server = servers[0] or {}
        except Exception:
            server = {}
    if not server:
        return None

    try:
        operations_model = (stillpoint_config.load_default_ai_operations_model() or "").strip()
    except Exception:
        operations_model = ""
    try:
        general_model = (stillpoint_config.load_default_ai_model() or "").strip()
    except Exception:
        general_model = ""
    server_default = str(server.get("default_model") or "").strip()

    cached_models: list[str] = []
    try:
        payload = stillpoint_config._read_global_config()
        model_map = payload.get("server_models", {}) if isinstance(payload, dict) else {}
        raw_models = model_map.get(server.get("name"), []) if isinstance(model_map, dict) else []
        cached_models = [str(model).strip() for model in raw_models if str(model).strip()]
    except Exception:
        cached_models = []

    if cached_models:
        for candidate in (operations_model, general_model):
            if candidate and candidate in cached_models:
                return server, candidate
        if server_default:
            return server, server_default
        return server, cached_models[0]

    for candidate in (operations_model, general_model, server_default):
        if candidate:
            return server, candidate
    return None


class ApiWorker(QtCore.QThread):
    chunk = QtCore.Signal(str)
    finished = QtCore.Signal(str)
    failed = QtCore.Signal(str)
    visionFallback = QtCore.Signal()

    def __init__(
        self, server_config: dict, messages: List[dict], model: str, stream: bool = True,
        parent=None, *, vision_images: Optional[list[str]] = None,
        ocr_fallback_messages: Optional[List[dict]] = None,
    ):
        super().__init__(parent)
        self.server_config = server_config
        self.messages = messages
        self.model = model
        self.stream = stream
        self.vision_images = vision_images or []
        self.ocr_fallback_messages = ocr_fallback_messages
        self._cancel_requested = False

    def request_cancel(self) -> None:
        """Ask the worker to stop streaming as soon as possible."""
        self._cancel_requested = True

    def run(self) -> None:
        try:
            attempts = [(with_vision_images(self.messages, self.vision_images), bool(self.vision_images))]
            if self.vision_images and self.ocr_fallback_messages:
                attempts.append((self.ocr_fallback_messages, False))
            for messages, using_vision in attempts:
                url, headers, verify, timeout, payload = build_api_request(
                    self.server_config, messages, self.model, stream=self.stream
                )
                _log_ai_chat(
                    f"[AIChat][request] url={url} model={self.model} "
                    f"messages={len(messages)} vision_images={len(self.vision_images) if using_vision else 0}"
                )
                try:
                    if self.stream:
                        with httpx.stream(
                            "POST", url, json=payload, headers=headers, timeout=timeout, verify=verify
                        ) as resp:
                            if resp.is_error:
                                resp.read()
                            resp.raise_for_status()
                            full = ""
                            for line in resp.iter_lines():
                                if self._cancel_requested:
                                    self.failed.emit("Cancelled")
                                    return
                                if not line:
                                    continue
                                decoded = line.decode("utf-8") if isinstance(line, (bytes, bytearray)) else str(line)
                                if decoded.startswith("data: "):
                                    json_data = decoded[len("data: ") :]
                                    if json_data.strip() == "[DONE]":
                                        break
                                    try:
                                        data = json.loads(json_data)
                                        if "choices" in data and data["choices"]:
                                            delta = data["choices"][0].get("delta", {})
                                            if "content" in delta:
                                                chunk = delta["content"]
                                                full += chunk
                                                self.chunk.emit(chunk)
                                    except Exception:
                                        continue
                            if full:
                                self.finished.emit(full)
                                return
                        # Some compatible servers do not stream; retry without streaming.
                    with httpx.Client(timeout=timeout, verify=verify) as client:
                        resp = client.post(url, json=payload, headers=headers)
                        resp.raise_for_status()
                        data = resp.json()
                        choice = (data.get("choices") or [{}])[0]
                        content = ""
                        if isinstance(choice, dict):
                            message = choice.get("message") or {}
                            if isinstance(message, dict):
                                content = message.get("content", "")
                        self.finished.emit(content or str(data))
                        return
                except httpx.HTTPStatusError as exc:
                    if using_vision and len(attempts) > 1 and is_unsupported_vision_response(exc.response):
                        _log_context("Model server rejected image input; retrying with OCR text.")
                        self.visionFallback.emit()
                        continue
                    raise
        except Exception as exc:
            self.failed.emit(format_api_error(exc, self.model))


class ServerConfigDialog(QtWidgets.QDialog):
    def __init__(self, parent=None, server: Optional[dict] = None, existing_names: Optional[List[str]] = None):
        super().__init__(parent)
        self.setWindowTitle("Server Configuration")
        # If adding a new server, set default paths
        if server is None:
            self.server = {
                "models_path": "/v1/models",
                "chat_path": "/v1/chat/completions"
            }
        else:
            self.server = server
        self.original_name = self.server.get("name")
        self.result: Optional[dict] = None
        self.existing_names = existing_names or []
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QtWidgets.QFormLayout(self)
        self.name_edit = QtWidgets.QLineEdit(self.server.get("name", ""))
        self.base_edit = QtWidgets.QLineEdit(self.server.get("base_url", ""))
        self.auth_combo = QtWidgets.QComboBox()
        self.auth_combo.addItems(["proxy", "openai", "custom"])
        self.auth_combo.setCurrentText(self.server.get("auth_mode", "proxy"))
        self.api_secret_edit = QtWidgets.QLineEdit(self.server.get("api_secret", ""))
        self.api_key_edit = QtWidgets.QLineEdit(self.server.get("api_key", ""))
        self.custom_header_name_edit = QtWidgets.QLineEdit(self.server.get("custom_header_name", ""))
        self.custom_header_value_edit = QtWidgets.QLineEdit(self.server.get("custom_header_value", ""))
        self.models_path_edit = QtWidgets.QLineEdit(self.server.get("models_path", ""))
        self.chat_path_edit = QtWidgets.QLineEdit(self.server.get("chat_path", ""))
        self.default_model_combo = QtWidgets.QComboBox()
        self.default_model_combo.setEnabled(False)
        self.default_model_combo.addItem(self.server.get("default_model", "gpt-3.5-turbo"))
        self.verify_ssl_check = QtWidgets.QCheckBox("Verify SSL certificates")
        self.verify_ssl_check.setChecked(bool(self.server.get("verify_ssl", True)))
        self.verify_button = QtWidgets.QPushButton("Verify")
        self.verify_button.clicked.connect(self._verify_server)
        self.verify_status_label = QtWidgets.QLabel("")
        self.verify_status_label.setWordWrap(True)
        self.duplicate_label = QtWidgets.QLabel("")
        self.duplicate_label.setStyleSheet(
            "color: "
            f"{theme_value('ai_chat_panel.duplicate.color', '#ff0000')}; "
            "font-weight: "
            f"{theme_value('ai_chat_panel.duplicate.weight', 'bold')};"
        )
        self.duplicate_label.hide()
        layout.addRow("Name", self.name_edit)
        layout.addRow("Base URL", self.base_edit)
        layout.addRow("Auth Mode", self.auth_combo)
        layout.addRow("API Secret (proxy)", self.api_secret_edit)
        layout.addRow("API Key (OpenAI)", self.api_key_edit)
        layout.addRow("Custom Header Name", self.custom_header_name_edit)
        layout.addRow("Custom Header Value", self.custom_header_value_edit)
        layout.addRow("Models Path", self.models_path_edit)
        layout.addRow("Chat Path", self.chat_path_edit)
        layout.addRow("Default Model", self.default_model_combo)
        layout.addRow("Verify Server", self.verify_button)
        layout.addRow(self.verify_ssl_check)
        layout.addRow(self.duplicate_label)
        layout.addRow(self.verify_status_label)

        self.button_box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        self.button_box.accepted.connect(self._handle_accept)
        self.button_box.rejected.connect(self.reject)
        layout.addRow(self.button_box)
        self.ok_button = self.button_box.button(QtWidgets.QDialogButtonBox.Ok)
        if not self.original_name:
            self.ok_button.setText("Add")
        self.name_edit.textChanged.connect(self._validate_name)
        self._validate_name()

    def _verify_server(self) -> None:
        base_url = self.base_edit.text().strip()
        if not base_url:
            self._set_verify_status("Network error: Base URL is required.", success=False)
            self._set_models([])
            return
        auth_mode = self.auth_combo.currentText()
        models_path = self.models_path_edit.text().strip() or ("/mods" if auth_mode == "proxy" else "/v1/models")
        url = compose_url(base_url, models_path)
        headers = build_auth_headers(
            {
                "auth_mode": auth_mode,
                "api_secret": self.api_secret_edit.text().strip(),
                "api_key": self.api_key_edit.text().strip(),
                "custom_header_name": self.custom_header_name_edit.text().strip(),
                "custom_header_value": self.custom_header_value_edit.text().strip(),
            }
        )
        verify_ssl = self.verify_ssl_check.isChecked()
        try:
            with httpx.Client(timeout=build_httpx_timeout(), verify=verify_ssl) as client:
                resp = client.get(url, headers=headers)
                resp.raise_for_status()
                payload = resp.json()
        except Exception as exc:
            self._set_verify_status(f"Network error: {exc}", success=False)
            self._set_models([])
            return
        fallback_model = self.server.get("default_model", "gpt-3.5-turbo")
        models = self._parse_models(payload, fallback_model)
        self._set_models(models)
        self._set_verify_status("server is accessible.", success=True)

    def _set_verify_status(self, text: str, success: bool) -> None:
        self.verify_status_label.setText(text)
        color = "green" if success else "red"
        self.verify_status_label.setStyleSheet(f"color: {color}; font-weight: bold;")

    def _set_models(self, models: list[str]) -> None:
        self.default_model_combo.setEnabled(bool(models))
        current_default = self.server.get("default_model", "gpt-3.5-turbo")
        self.default_model_combo.blockSignals(True)
        self.default_model_combo.clear()
        if not models:
            self.default_model_combo.addItem(current_default)
            self.default_model_combo.setEnabled(False)
        else:
            self.default_model_combo.addItems(models)
            if current_default in models:
                self.default_model_combo.setCurrentText(current_default)
            else:
                self.default_model_combo.setCurrentIndex(0)
        self.default_model_combo.blockSignals(False)

    def _parse_models(self, payload: object, fallback_model: str) -> list[str]:
        model_ids: list[str] = []
        if isinstance(payload, dict):
            if "data" in payload and isinstance(payload["data"], list):
                data_list = payload["data"]
                if data_list and isinstance(data_list[0], dict):
                    model_ids = [item.get("id") for item in data_list if item.get("id")]
                else:
                    model_ids = [str(item) for item in data_list if item]
            elif "models" in payload and isinstance(payload["models"], list):
                model_ids = [str(item) for item in payload["models"] if item]
        elif isinstance(payload, list):
            if payload and isinstance(payload[0], dict):
                model_ids = [item.get("id") for item in payload if item.get("id")]
            else:
                model_ids = [str(item) for item in payload if item]
        cleaned = sorted({m for m in model_ids if m})
        return cleaned or [fallback_model]

    def _handle_accept(self):
        name = self.name_edit.text().strip()
        base = self.base_edit.text().strip()
        if not name or not base:
            QtWidgets.QMessageBox.warning(self, "Validation", "Name and Base URL are required.")
            return
        if self._is_duplicate(name):
            self.duplicate_label.setText(f"Server name {name} already exists, choose a new name")
            self.duplicate_label.show()
            if self.ok_button:
                self.ok_button.setEnabled(False)
            return
        auth_mode = self.auth_combo.currentText()
        models_path = self.models_path_edit.text().strip() or ("/mods" if auth_mode == "proxy" else "/v1/models")
        chat_path = self.chat_path_edit.text().strip() or "/v1/chat/completions"

        self.result = {
            "name": name,
            "base_url": base,
            "auth_mode": auth_mode,
            "api_secret": self.api_secret_edit.text().strip(),
            "api_key": self.api_key_edit.text().strip(),
            "custom_header_name": self.custom_header_name_edit.text().strip(),
            "custom_header_value": self.custom_header_value_edit.text().strip(),
            "models_path": models_path,
            "chat_path": chat_path,
            "default_model": self.default_model_combo.currentText().strip() or "gpt-3.5-turbo",
            "verify_ssl": self.verify_ssl_check.isChecked(),
            "original_name": self.original_name,
        }
        super().accept()

    def accept(self) -> None:
        name = self.name_edit.text().strip()
        base = self.base_edit.text().strip()
        if not name or not base:
            QtWidgets.QMessageBox.warning(self, "Validation", "Name and Base URL are required.")
            return
        if self._is_duplicate(name):
            self.duplicate_label.setText(f"Server name {name} already exists, choose a new name")
            self.duplicate_label.show()
            if self.ok_button:
                self.ok_button.setEnabled(False)
            return
        auth_mode = self.auth_combo.currentText()
        models_path = self.models_path_edit.text().strip() or ("/mods" if auth_mode == "proxy" else "/v1/models")
        chat_path = self.chat_path_edit.text().strip() or "/v1/chat/completions"

        self.result = {
            "name": name,
            "base_url": base,
            "auth_mode": auth_mode,
            "api_secret": self.api_secret_edit.text().strip(),
            "api_key": self.api_key_edit.text().strip(),
            "custom_header_name": self.custom_header_name_edit.text().strip(),
            "custom_header_value": self.custom_header_value_edit.text().strip(),
            "models_path": models_path,
            "chat_path": chat_path,
            "default_model": self.default_model_combo.currentText().strip() or "gpt-3.5-turbo",
            "verify_ssl": self.verify_ssl_check.isChecked(),
            "original_name": self.original_name,
        }
        super().accept()

    def _is_duplicate(self, name: str) -> bool:
        name_clean = name.strip()
        if not name_clean:
            return False
        if name_clean == self.original_name:
            return False
        return name_clean in self.existing_names

    def _validate_name(self) -> None:
        name = self.name_edit.text().strip()
        if self._is_duplicate(name):
            self.duplicate_label.setText(f"Server name {name} already exists, choose a new name")
            self.duplicate_label.show()
            if self.ok_button:
                self.ok_button.setEnabled(False)
        else:
            self.duplicate_label.hide()
            if self.ok_button:
                self.ok_button.setEnabled(True)


class AIChatPanel(QtWidgets.QWidget):
    """Lightweight AI chat panel embedded in the right rail."""

    chatNavigateRequested = QtCore.Signal(str)
    responseCopied = QtCore.Signal(str)
    aiOverlayRequested = QtCore.Signal(str, object)
    pageWritten = QtCore.Signal(str)
    chatListChanged = QtCore.Signal(str)

    def eventFilter(self, obj, event):  # type: ignore[override]
        if not hasattr(self, "input_edit"):
            return super().eventFilter(obj, event)
        if event.type() == QtCore.QEvent.KeyPress and event.key() == QtCore.Qt.Key_P:
            mods = event.modifiers()
            if mods & QtCore.Qt.ControlModifier and mods & QtCore.Qt.ShiftModifier:
                self._trigger_ai_overlay_from_chat()
                return True
        if obj is self.input_edit and event.type() == QtCore.QEvent.KeyPress:
            key_event = event  # type: ignore[assignment]
            if key_event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
                modifiers = key_event.modifiers()
                if not (modifiers & (QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier)):
                    if self._maybe_open_slash_command():
                        return True
                if modifiers & QtCore.Qt.ControlModifier:
                    self._send_message()
                    return True
                if modifiers & QtCore.Qt.AltModifier:
                    self.input_edit.insertPlainText("\n")
                    return True
            if key_event.key() in (QtCore.Qt.Key_Up, QtCore.Qt.Key_Down) and not (
                key_event.modifiers() & ~(QtCore.Qt.KeypadModifier)
            ):
                cursor = self.input_edit.textCursor()
                doc = self.input_edit.document()
                if key_event.key() == QtCore.Qt.Key_Up and cursor.position() == 0:
                    if self._navigate_chat_history(-1):
                        return True
                if key_event.key() == QtCore.Qt.Key_Down and cursor.position() >= doc.characterCount() - 1:
                    if self._navigate_chat_history(1):
                        return True
            if key_event.key() == QtCore.Qt.Key_Space and not (key_event.modifiers() & ~QtCore.Qt.KeypadModifier):
                if self._maybe_open_slash_command():
                    return True
                QtCore.QTimer.singleShot(0, self._maybe_open_context_picker)
        return super().eventFilter(obj, event)

    def _maybe_open_slash_command(self) -> bool:
        raw = self.input_edit.toPlainText().strip()
        if raw == "/server":
            self.input_edit.clear()
            self._show_server_command_picker()
            return True
        if raw == "/model":
            self.input_edit.clear()
            self._show_model_command_picker()
            return True
        if raw == "/system":
            self.input_edit.clear()
            self._open_prompt_dialog()
            return True
        return False

    def __init__(
        self, parent=None, font_size=13, api_client: Optional[httpx.Client] = None,
        store: Optional[AIChatStore] = None,
    ):
        super().__init__(parent)
        self.vault_root = None
        self.store = store if store is not None else AIChatStore()
        self.server_manager = ServerManager()
        self.current_server = self.server_manager.get_server(self.server_manager.get_active_server_name())
        self.messages = []
        self._api_worker = None
        self._condense_worker = None
        self._title_worker = None
        self._title_target_session_id: Optional[int] = None
        self._agent_tool_worker = None
        self._agent_placeholder_index: Optional[int] = None
        self._pending_agent_prompt: Optional[str] = None
        try:
            self._agent_tools_enabled = config.load_global_enable_ai_agents()
        except Exception:
            self._agent_tools_enabled = True
        self._last_agent_read_path: Optional[str] = None
        self._last_user_prompt: Optional[str] = None
        self._agent_progress_lines: list[str] = []
        self._current_editor_path: Optional[str] = None
        self._debug_entries: list[dict] = []
        self._active_think_debug: dict[int, int] = {}
        self._active_tool_debug: Optional[int] = None
        self.current_session_id = None
        self.current_page_path = None
        self.ai_manager: Optional[AIManager] = None
        self._current_ai_conversation_id: Optional[int] = None
        self._context_items: list[ContextItem] = []
        self._page_candidates: List[ContextCandidate] = []
        self._tree_candidates: List[ContextCandidate] = []
        self._attachment_candidates: List[ContextCandidate] = []
        self._context_reload_in_progress: bool = False
        self._context_reload_pending: bool = False
        self._context_overlay = ContextOverlay(self)
        self._context_overlay.selected.connect(self._handle_context_overlay_selected)
        self._context_popup = ContextListPopup(self)
        self._context_popup.activated.connect(self._open_context_item)
        self._context_popup.deleted.connect(self._context_popup_delete_handler)
        self._context_popup.refreshed.connect(self._context_popup_refresh_handler)
        self._context_popup_position: Optional[QtCore.QPoint] = None
        self._context_popup_width: Optional[int] = None
        self._quick_choice_overlay: Optional[QuickChoiceOverlay] = None
        self._page_title_link_cache: dict[str, Optional[str]] = {}
        self._api_client = api_client
        self._editor_context_provider: Optional[Callable[[str], Optional[str]]] = None
        self._chat_history: List[str] = []
        self._chat_history_index: Optional[int] = None
        self._unsent_buffer: str = ""
        self._building_tree = False
        self._current_chat_path = None
        self.system_prompts: list[dict[str, str]] = []
        self.system_prompts_tree: dict = {}
        self.current_system_prompt = None
        self.font_size = config.load_panel_font_size("ai_chat_font_size", font_size)
        self.font_family = config.load_ai_chat_font_family() or self._default_chat_font_family()
        self.condense_prompt = self._load_condense_prompt()
        self._condense_buffer = ""
        self._summary_content = None
        self._cancel_pending_send = False
        self._cancel_pending_condense = False
        self._suppress_navigation = False
        # Stream coalescing to keep UI responsive
        self._pending_stream_chunks: dict[int, list[str]] = {}
        self._stream_flush_timer = QtCore.QTimer(self)
        self._stream_flush_timer.setInterval(100)
        self._stream_flush_timer.setSingleShot(True)
        self._stream_flush_timer.timeout.connect(self._flush_pending_stream_chunks)
        self._stream_think_state: dict[int, dict[str, str | bool]] = {}
        self._message_think: dict[int, str] = {}
        self._message_think_active: set[int] = set()
        self._message_think_expanded: set[int] = set()
        self._condense_think_state: dict[str, str | bool] = {
            "in_think": False,
            "pending": "",
            "visible": "",
        }
        self._condense_flush_timer = QtCore.QTimer(self)
        self._condense_flush_timer.setInterval(100)
        self._condense_flush_timer.setSingleShot(True)
        self._condense_flush_timer.timeout.connect(self._flush_condense_buffer)
        self._preserve_session_on_reset = False
        self._reset_keep_context = False
        self._vault_accent_color: Optional[str] = None
        self._folder_icon = _load_icon("folder.svg", QSize(14, 14))
        self._chat_icon = _load_icon("chat-bubble.svg", QSize(14, 14))
        self._chat_list_visible_icon = _load_tinted_icon(_get_asset_directory() / "folder-collapse.svg", QSize(20, 20))
        self._chat_list_hidden_icon = _load_tinted_icon(_get_asset_directory() / "folder-expand.svg", QSize(20, 20))
        self._build_ui()
        self._load_system_prompts()
        self._refresh_server_dropdown()
        self._refresh_model_dropdown(initial=True)
        self._load_chat_tree()
        self._select_default_chat()
        self._update_stop_button()
        self._reset_warning_shown = False

    def _config_default_server(self) -> Optional[str]:
        try:
            return stillpoint_config.load_default_ai_server()
        except Exception:
            return None

    def _config_default_model(self) -> Optional[str]:
        try:
            return stillpoint_config.load_default_ai_model()
        except Exception:
            return None

    def _build_ui(self) -> None:
        self.setObjectName("aiChatPanel")
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)
        icon_row = QtWidgets.QHBoxLayout()
        icon_row.setSpacing(4)
        self.new_chat_btn = QtWidgets.QToolButton()
        new_chat_path = _get_asset_directory() / "new-chat.svg"
        self.new_chat_btn.setIcon(_load_tinted_icon(new_chat_path, QSize(18, 18)))
        self.new_chat_btn.setToolTip("Create a new chat")
        self.new_chat_btn.setAutoRaise(True)
        self.new_chat_btn.clicked.connect(self._new_chat_from_selection)
        self.context_label = QtWidgets.QLabel("")
        self.context_label.setStyleSheet(
            "color: "
            f"{theme_value('ai_chat_panel.context_label.color', '#e0e0e0')}; "
            "font-weight: "
            f"{theme_value('ai_chat_panel.context_label.weight', 'bold')};"
        )
        icon_row.addWidget(self.context_label)
        icon_row.addStretch()
        # Move toggles to the right
        self.server_config_btn = QtWidgets.QToolButton()
        settings_path = _get_asset_directory() / "settings.svg"
        self.server_config_btn.setIcon(_load_tinted_icon(settings_path, QSize(18, 18)))
        self.server_config_btn.setToolTip("Server Configurations")
        self.server_config_btn.setCheckable(True)
        self.server_config_btn.setChecked(False)
        self.server_config_btn.toggled.connect(self._toggle_server_config)
        self.show_chats_btn = QtWidgets.QToolButton()
        self.show_chats_btn.setCheckable(True)
        self.show_chats_btn.setChecked(False)
        self.show_chats_btn.toggled.connect(self._toggle_chat_list)
        self._update_chat_list_toggle_button(False)
        self.zoom_out_btn = QtWidgets.QToolButton()
        self.zoom_out_btn.setText("A-")
        self.zoom_out_btn.setToolTip("Decrease font size")
        self.zoom_out_btn.setAutoRaise(True)
        self.zoom_out_btn.setFixedSize(22, 22)
        self.zoom_out_btn.clicked.connect(lambda: self.set_font_size(self.font_size - 1))
        self.zoom_in_btn = QtWidgets.QToolButton()
        self.zoom_in_btn.setText("A+")
        self.zoom_in_btn.setToolTip("Increase font size")
        self.zoom_in_btn.setAutoRaise(True)
        self.zoom_in_btn.setFixedSize(22, 22)
        self.zoom_in_btn.clicked.connect(lambda: self.set_font_size(self.font_size + 1))
        icon_row.addWidget(self.server_config_btn)
        icon_row.addWidget(self.zoom_out_btn)
        icon_row.addWidget(self.zoom_in_btn)
        layout.addLayout(icon_row)
        self.server_config_widget = QtWidgets.QWidget()
        self.server_config_widget.setObjectName("aiChatServerConfig")
        self.server_config_widget.setVisible(False)
        cfg_layout = QtWidgets.QVBoxLayout(self.server_config_widget)
        cfg_layout.setContentsMargins(0, 0, 0, 0)
        cfg_layout.setSpacing(4)
        server_row = QtWidgets.QHBoxLayout()
        server_row.addWidget(QtWidgets.QLabel("Server:"))
        self.server_combo = QtWidgets.QComboBox()
        self.server_combo.currentIndexChanged.connect(self._on_server_selected)
        server_row.addWidget(self.server_combo, 1)
        cfg_layout.addLayout(server_row)
        model_row = QtWidgets.QHBoxLayout()
        model_row.addWidget(QtWidgets.QLabel("Model:"))
        self.model_combo = QtWidgets.QComboBox()
        self.model_combo.currentTextChanged.connect(self._on_model_selected)
        model_row.addWidget(self.model_combo, 1)
        refresh_models_btn = QtWidgets.QPushButton("Refresh Models")
        refresh_models_btn.clicked.connect(self._refresh_models_from_server)
        model_row.addWidget(refresh_models_btn)
        self.prompt_btn = QtWidgets.QPushButton("System Prompts")
        self.prompt_btn.clicked.connect(self._open_prompt_dialog)
        self.prompt_btn.setVisible(False)
        model_row.addWidget(self.prompt_btn)
        self.debug_checkbox = QtWidgets.QCheckBox("Debug")
        self.debug_checkbox.setChecked(False)
        self.debug_checkbox.setToolTip("Show debug traces in chat")
        model_row.addWidget(self.debug_checkbox)
        # Use a compact font size for model/server controls
        self._refresh_models_btn = refresh_models_btn
        model_row.addWidget(self.prompt_btn)
        cfg_layout.addLayout(model_row)
        layout.addWidget(self.server_config_widget)
        self.context_bar = QtWidgets.QWidget()
        self.context_bar.setObjectName("aiChatContextBar")
        context_layout = QtWidgets.QHBoxLayout(self.context_bar)
        context_layout.setContentsMargins(4, 2, 4, 2)
        self.context_refresh_btn = QtWidgets.QToolButton()
        self.context_refresh_btn.setText("+ Page")
        self.context_refresh_btn.setToolTip("Attach current page to this chat")
        self.context_refresh_btn.setAutoRaise(True)
        self.context_refresh_btn.clicked.connect(self._refresh_current_page_context)
        context_layout.addWidget(self.show_chats_btn)
        context_layout.addWidget(self.context_refresh_btn)
        self.context_summary_label = ClickableLabel("Context: —")
        self.context_summary_label.setStyleSheet(
            "color: "
            f"{theme_value('ai_chat_panel.context_summary.color', '#007acc')}; "
            "text-decoration: underline;"
        )
        self.context_summary_label.clicked.connect(self._show_context_popup)
        context_layout.addWidget(self.context_summary_label)
        context_layout.addStretch()
        layout.addWidget(self.context_bar)
        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        left_container = QtWidgets.QWidget()
        left_container.setObjectName("aiChatLeft")
        left_layout = QtWidgets.QVBoxLayout(left_container)
        left_layout.setContentsMargins(4, 4, 4, 4)
        left_layout.setSpacing(4)
        header_row = QtWidgets.QHBoxLayout()
        header_row.addWidget(QtWidgets.QLabel("Chat Folders"))
        header_row.addStretch()
        header_row.addWidget(self.new_chat_btn)
        add_folder_btn = QtWidgets.QToolButton()
        new_folder_path = _get_asset_directory() / "new-folder.svg"
        add_folder_btn.setIcon(_load_tinted_icon(new_folder_path, QSize(18, 18)))
        add_folder_btn.setToolTip("Create folder")
        add_folder_btn.setAutoRaise(True)
        add_folder_btn.clicked.connect(self._new_folder_from_selection)
        header_row.addWidget(add_folder_btn)
        left_layout.addLayout(header_row)
        self.chat_tree = ChatTreeWidget()
        self.chat_tree.setHeaderHidden(True)
        self.chat_tree.itemSelectionChanged.connect(self._on_chat_selected)
        self.chat_tree.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.chat_tree.customContextMenuRequested.connect(self._on_chat_context_menu)
        self.chat_tree.itemMoveRequested.connect(self._move_tree_session)
        self.chat_tree.deleteRequested.connect(self._delete_selected_tree_item)
        left_layout.addWidget(self.chat_tree, 1)
        self.chat_tree_container = left_container
        self.splitter.addWidget(left_container)

        right_container = QtWidgets.QWidget()
        right_container.setObjectName("aiChatRight")
        right_layout = QtWidgets.QVBoxLayout(right_container)
        right_layout.setContentsMargins(4, 4, 4, 4)
        right_layout.setSpacing(4)
        chat_split = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        chat_split.setObjectName("aiChatMessageSplitter")
        right_layout.addWidget(chat_split, 1)
        self.chat_view = QtWidgets.QTextBrowser()
        self.chat_view.setOpenExternalLinks(False)
        self.chat_view.setOpenLinks(False)
        self.chat_view.anchorClicked.connect(self._on_anchor_clicked)
        self.chat_view.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.chat_view.customContextMenuRequested.connect(self._on_history_context_menu)
        self.chat_view.setReadOnly(True)
        self.chat_view.installEventFilter(self)
        self._apply_font_size()
        chat_split.addWidget(self.chat_view)
        # Compact input row: two-line textbox with controls on the right
        input_container = QtWidgets.QWidget()
        input_container.setObjectName("aiChatInputContainer")
        composer_layout = QtWidgets.QVBoxLayout(input_container)
        composer_layout.setContentsMargins(0, 0, 0, 0)
        mode_row = QtWidgets.QHBoxLayout()
        mode_row.addWidget(QtWidgets.QLabel("Mode:"))
        self.agent_mode_combo = QtWidgets.QComboBox()
        self.agent_mode_combo.setObjectName("aiChatAgentMode")
        self.agent_mode_combo.setAccessibleName("Chat mode")
        self.agent_mode_combo.addItem("Chat", "chat")
        self.agent_mode_combo.addItem("Research", "research")
        self.agent_mode_combo.addItem("Create / Edit", "create")
        self.agent_mode_combo.setMinimumContentsLength(12)
        self.agent_mode_combo.currentIndexChanged.connect(self._on_agent_mode_changed)
        mode_row.addWidget(self.agent_mode_combo)
        self.agent_mode_hint = QtWidgets.QLabel()
        self.agent_mode_hint.setWordWrap(True)
        mode_row.addWidget(self.agent_mode_hint, 1)
        composer_layout.addLayout(mode_row)
        input_layout = QtWidgets.QHBoxLayout()
        composer_layout.addLayout(input_layout)
        input_layout.setContentsMargins(0, 0, 0, 0)
        input_layout.setSpacing(6)
        self.input_edit = QtWidgets.QPlainTextEdit()
        self.input_edit.setPlaceholderText("Ask anything…")
        metrics = self.input_edit.fontMetrics()
        line_height = metrics.lineSpacing()
        two_line_height = line_height * 2 + 6
        self.input_edit.setFixedHeight(two_line_height)
        self.input_edit.installEventFilter(self)
        input_layout.addWidget(self.input_edit, 1)
        btn_col = QtWidgets.QVBoxLayout()
        btn_col.setSpacing(4)
        self.condense_btn = QtWidgets.QToolButton()
        self.condense_btn.setToolTip("Condense Chat")
        condense_icon = _load_icon("condense.svg", QSize(10, 10))
        self.condense_btn.setIcon(condense_icon)
        self.condense_btn.setIconSize(QSize(10, 10))
        self.condense_btn.clicked.connect(self._condense_chat)
        self.condense_btn.setFixedWidth(28)
        self.stop_btn = QtWidgets.QToolButton()
        self.stop_btn.setToolTip("Stop current request")
        stop_icon = _load_icon("cancel.svg", QSize(10, 10))
        self.stop_btn.setIcon(stop_icon)
        self.stop_btn.setIconSize(QSize(10, 10))
        self.stop_btn.clicked.connect(self._cancel_active_operation)
        self.stop_btn.setFixedWidth(28)
        self.send_btn = QtWidgets.QToolButton()
        self.send_btn.setToolTip(shortcut_hint("Send message (Ctrl+Enter)"))
        send_icon = _load_icon("send-message.svg", QSize(10, 10))
        self.send_btn.setIcon(send_icon)
        self.send_btn.setIconSize(QSize(10, 10))
        self.send_btn.clicked.connect(self._send_message)
        self.send_btn.setFixedWidth(28)
        self.reset_btn = QtWidgets.QToolButton()
        self.reset_btn.setText("↺")
        self.reset_btn.setToolTip("Reset chat history")
        self.reset_btn.clicked.connect(self._show_reset_warning)
        self.reset_btn.setFixedWidth(28)
        top_btn_row = QtWidgets.QHBoxLayout()
        top_btn_row.setSpacing(4)
        top_btn_row.addWidget(self.condense_btn)
        top_btn_row.addWidget(self.reset_btn)
        top_btn_row.addStretch()
        btn_col.addLayout(top_btn_row)
        for btn in (self.send_btn, self.stop_btn):
            btn_col.addWidget(btn)
        btn_col.addStretch()
        input_layout.addLayout(btn_col)
        self.status_label = QtWidgets.QLabel()
        self.status_label.setObjectName("aiChatStatusLabel")
        right_layout.addWidget(self.status_label)
        self.model_status_label = QtWidgets.QLabel()
        self.model_status_label.setObjectName("aiChatModelStatusLabel")
        self.model_status_label.setWordWrap(False)
        self.model_status_label.setMinimumWidth(0)
        self.model_status_label.setMaximumWidth(500)
        self.model_status_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        right_layout.addWidget(self.model_status_label)
        right_layout.addWidget(input_container)
        self.splitter.addWidget(right_container)
        layout.addWidget(self.splitter, 1)
        self._apply_theme_styles()
        install_primary_wheel_zoom(
            self, lambda direction: self.set_font_size(self.font_size + direction)
        )

    def _apply_theme_styles(self) -> None:
        colors = _chat_surface_defaults(self)
        panel_bg = colors["window"]
        panel_text = colors["window_text"]
        surface_bg = colors["base"]
        alt_bg = colors["alt"]
        border = colors["mid"]
        input_bg = colors["input_bg"]
        input_text = colors["input_text"]
        highlight = colors["highlight"]
        highlighted_text = colors["highlighted_text"]
        disabled_text = colors["disabled_text"]
        self.setStyleSheet(
            f"""
            QWidget#aiChatPanel {{
                background: {panel_bg};
                color: {panel_text};
            }}
            QWidget#aiChatLeft,
            QWidget#aiChatRight,
            QWidget#aiChatContextBar,
            QWidget#aiChatServerConfig,
            QWidget#aiChatInputContainer {{
                background: {panel_bg};
                color: {panel_text};
            }}
            QSplitter#aiChatMessageSplitter {{
                background: {panel_bg};
            }}
            QSplitter#aiChatMessageSplitter::handle {{
                background: {border};
                height: 1px;
            }}
            QTreeWidget {{
                background: {surface_bg};
                color: {input_text};
                border: 1px solid {border};
                border-radius: 6px;
            }}
            QTreeWidget::item:selected {{
                background: {highlight};
                color: {highlighted_text};
            }}
            QPlainTextEdit,
            QLineEdit,
            QComboBox,
            QListWidget,
            QTableWidget {{
                background: {input_bg};
                color: {input_text};
                border: 1px solid {border};
                border-radius: 6px;
            }}
            QListWidget::item:selected,
            QTableWidget::item:selected {{
                background: {highlight};
                color: {highlighted_text};
            }}
            QHeaderView::section {{
                background: {alt_bg};
                color: {panel_text};
                border: 1px solid {border};
            }}
            QLabel {{
                color: {panel_text};
            }}
            QLabel#aiChatStatusLabel,
            QLabel#aiChatModelStatusLabel {{
                background: {panel_bg};
            }}
            QCheckBox {{
                color: {disabled_text};
            }}
            """
        )
        self._apply_theme_widget_styles(colors)
        self._toggle_chat_list(False)
        self._update_context_summary()
        self._apply_font_size()

    def _apply_theme_widget_styles(self, colors: Optional[dict[str, str]] = None) -> None:
        colors = colors or _chat_surface_defaults(self)
        if hasattr(self, "context_label"):
            self.context_label.setStyleSheet(
                "color: "
                f"{colors['text']}; "
                "background: transparent; "
                "font-weight: "
                f"{theme_value('ai_chat_panel.context_label.weight', 'bold')};"
            )
        if hasattr(self, "context_summary_label"):
            self.context_summary_label.setStyleSheet(
                "color: "
                f"{colors['highlight']}; "
                "background: transparent; "
                "text-decoration: underline;"
            )
        if hasattr(self, "context_bar"):
            self.context_bar.setStyleSheet(
                f"QWidget#aiChatContextBar {{ background: {colors['window']}; color: {colors['window_text']}; }}"
            )
        if hasattr(self, "chat_view"):
            chat_bg = colors["base"]
            chat_text = colors["text"]
            chat_border = colors["mid"]
            palette = self.chat_view.palette()
            palette.setColor(QPalette.ColorRole.Base, QColor(chat_bg))
            palette.setColor(QPalette.ColorRole.Window, QColor(chat_bg))
            palette.setColor(QPalette.ColorRole.Text, QColor(chat_text))
            self.chat_view.setPalette(palette)
            self.chat_view.viewport().setPalette(palette)
            self.chat_view.viewport().setAutoFillBackground(True)
            self.chat_view.document().setDefaultStyleSheet(
                f"html, body {{ background: {chat_bg}; color: {chat_text}; }}"
            )
            self.chat_view.setStyleSheet(
                f"""
                QTextBrowser {{
                    padding: 6px;
                    background: {chat_bg};
                    background-color: {chat_bg};
                    color: {chat_text};
                    border: 1px solid {chat_border};
                }}
                QTextBrowser QWidget {{
                    background: {chat_bg};
                    background-color: {chat_bg};
                }}
                """
            )
        if hasattr(self, "input_edit"):
            input_palette = self.input_edit.palette()
            input_palette.setColor(QPalette.ColorRole.Base, QColor(colors["input_bg"]))
            input_palette.setColor(QPalette.ColorRole.Window, QColor(colors["input_bg"]))
            input_palette.setColor(QPalette.ColorRole.Text, QColor(colors["input_text"]))
            self.input_edit.setPalette(input_palette)
            self.input_edit.viewport().setPalette(input_palette)
            self.input_edit.viewport().setAutoFillBackground(True)
            self.input_edit.setStyleSheet(
                f"""
                QPlainTextEdit {{
                    background: {colors['input_bg']};
                    background-color: {colors['input_bg']};
                    color: {colors['input_text']};
                    border: 1px solid {colors['mid']};
                    border-radius: 6px;
                    selection-background-color: {colors['highlight']};
                    selection-color: {colors['highlighted_text']};
                }}
                QPlainTextEdit QWidget {{
                    background: {colors['input_bg']};
                    background-color: {colors['input_bg']};
                }}
                """
            )
        compact_css = f"font-size: {theme_value('ai_chat_panel.compact_font_size_px', 12)}px;"
        for widget_name in ("server_config_widget", "prompt_btn", "_refresh_models_btn"):
            widget = getattr(self, widget_name, None)
            if widget is not None:
                widget.setStyleSheet(compact_css)
        if hasattr(self, "debug_checkbox"):
            self.debug_checkbox.setStyleSheet(
                f"color: {colors['disabled_text']}; background: transparent;"
            )
        if hasattr(self, "status_label") and not self.status_label.text():
            self.status_label.setStyleSheet(
                f"color: {colors['window_text']}; background: transparent;"
            )
        if hasattr(self, "stop_btn"):
            self.stop_btn.setStyleSheet(
                "background:"
                f"{theme_value('ai_chat_panel.stop_button.bg', '#e53935')}; "
                "color:"
                f"{theme_value('ai_chat_panel.stop_button.text', '#ffffff')}; "
                "border:1px solid "
                f"{theme_value('ai_chat_panel.stop_button.border', '#c62828')};"
            )
        if hasattr(self, "model_status_label"):
            self.model_status_label.setStyleSheet(
                "font-size: "
                f"{theme_value('ai_chat_panel.model_status.size_px', 10)}px; "
                "color: "
                f"{colors['disabled_text']}; "
                "background: transparent;"
            )
        self._refresh_theme_icons()

    def _refresh_theme_icons(self) -> None:
        if hasattr(self, "new_chat_btn"):
            self.new_chat_btn.setIcon(_load_tinted_icon(_get_asset_directory() / "new-chat.svg", QSize(18, 18)))
        if hasattr(self, "server_config_btn"):
            self.server_config_btn.setIcon(_load_tinted_icon(_get_asset_directory() / "settings.svg", QSize(18, 18)))
        self._chat_list_visible_icon = _load_tinted_icon(_get_asset_directory() / "folder-collapse.svg", QSize(20, 20))
        self._chat_list_hidden_icon = _load_tinted_icon(_get_asset_directory() / "folder-expand.svg", QSize(20, 20))
        if hasattr(self, "show_chats_btn"):
            self._update_chat_list_toggle_button(bool(getattr(self, "chat_tree_container", None) and self.chat_tree_container.isVisible()))
        if hasattr(self, "condense_btn"):
            self.condense_btn.setIcon(_load_icon("condense.svg", QSize(10, 10)))
        if hasattr(self, "stop_btn"):
            self.stop_btn.setIcon(_load_icon("cancel.svg", QSize(10, 10)))
        if hasattr(self, "send_btn"):
            self.send_btn.setIcon(_load_icon("send-message.svg", QSize(10, 10)))
        if hasattr(self, "agent_mode_combo"):
            for index, asset in enumerate(("chat-bubble.svg", "research-agent.svg", "agent-create.svg")):
                self.agent_mode_combo.setItemIcon(index, _load_tinted_icon(
                    _get_asset_directory() / asset, QSize(18, 18), QColor(_chat_surface_defaults(self)["text"])
                ))
            self._update_agent_mode_hint()

    def apply_theme(self) -> None:
        """Rebuild theme-sensitive styles after the effective theme changes."""
        self._apply_theme_styles()
        self.set_vault_accent_color(self._vault_accent_color)
        try:
            self._render_messages()
        except Exception:
            pass

    def _reset_chat_history(self) -> None:
        _log_ai_chat("[AIChat][reset] Starting chat reset.")
        if not self.current_session_id or not self.store:
            _log_ai_chat("[AIChat][reset] No current_session_id or store; aborting.")
            return

        session_id = self.current_session_id
        if self._preserve_session_on_reset:
            if not self._reset_keep_context:
                if self.ai_manager and self._current_ai_conversation_id:
                    try:
                        self.ai_manager.clear_context_items(self._current_ai_conversation_id)
                    except Exception:
                        import traceback
                        traceback.print_exc()
                self._context_items = []
                self._current_ai_conversation_id = None
                self._update_context_summary()
            self.messages = []
            self.chat_view.clear()
            self._context_overlay.hide()
            self._context_popup.hide()
            try:
                self.store.clear_chat(session_id)
            except Exception as exc:
                _log_ai_chat(f"[AIChat][reset] Failed to clear chat {session_id}: {exc}")
            self._condense_buffer = ""
            self._summary_content = None
            self._message_think.clear()
            self._message_think_active.clear()
            self._message_think_expanded.clear()
            self._condense_think_state = {"in_think": False, "pending": "", "visible": ""}
            self._clear_debug_entries()
            self._context_popup_position = None
            self._context_popup_width = None
            self._set_status("Chat history cleared.")
            _log_ai_chat("[AIChat][reset] Finished _reset_chat_history")
            return

        if self.ai_manager and self._current_ai_conversation_id:
            try:
                self.ai_manager.clear_context_items(self._current_ai_conversation_id)
            except Exception:
                import traceback
                traceback.print_exc()
        self._context_items = []
        self._current_ai_conversation_id = None
        self._update_context_summary()
        self.messages = []
        self.chat_view.clear()
        self._context_overlay.hide()
        self._context_popup.hide()
        try:
            self.store.delete_session(session_id)
        except Exception as exc:
            _log_ai_chat(f"[AIChat][reset] Failed to delete session {session_id}: {exc}")
        self.current_session_id = None
        self._condense_buffer = ""
        self._summary_content = None
        self._message_think.clear()
        self._message_think_active.clear()
        self._message_think_expanded.clear()
        self._condense_think_state = {"in_think": False, "pending": "", "visible": ""}
        self._clear_debug_entries()
        self._context_popup_position = None
        self._context_popup_width = None
        self._load_chat_tree()
        if self._ensure_active_chat() and self.current_session_id:
            self._load_chat_messages(self.current_session_id)
        self._set_status("Chat history cleared.")
        _log_ai_chat("[AIChat][reset] Finished _reset_chat_history")

    def set_preserve_session_on_reset(self, preserve: bool, *, keep_context: bool = False) -> None:
        """Control whether reset clears messages but keeps the current chat session."""
        self._preserve_session_on_reset = bool(preserve)
        self._reset_keep_context = bool(keep_context)

    def _load_condense_prompt(self) -> str:
        """Load the condense prompt from file or fall back to a default."""
        # Prefer a vault-specific prompt if present, otherwise try bundled paths.
        candidates = []
        if self.vault_root:
            candidates.append(Path(self.vault_root) / ".stillpoint" / "condense_prompt.txt")
        candidates.append(PROJECT_ROOT / "sp" / "app" / "condense_prompt.txt")
        candidates.append(Path(__file__).resolve().parent.parent / "condense_prompt.txt")
        for path in candidates:
            try:
                if path.exists():
                    return path.read_text(encoding="utf-8").strip()
            except Exception:
                continue
        _log_ai_chat("[AIChat][condense] Using fallback condense prompt; file not found.")
        return "You are a helpful assistant. Summarize the following chat history."

    def focusInEvent(self, event):  # type: ignore[override]
        # Update server dropdown to reflect latest config state
        self._refresh_server_dropdown()
        # Re-apply the current font size to avoid focus-triggered resets
        try:
            self._apply_font_size()
        except Exception:
            pass
        super().focusInEvent(event)
        # When the chat panel receives focus, ensure the send / input box actually receives focus
        try:
            if hasattr(self, "input_edit") and self.input_edit is not None:
                self.input_edit.setFocus(Qt.OtherFocusReason)
        except Exception:
            pass

    def _toggle_chat_list(self, checked: bool) -> None:
        self.chat_tree_container.setVisible(checked)
        self._update_chat_list_toggle_button(checked)
        if checked:
            self.splitter.setSizes([240, 760])
        else:
            self.splitter.setSizes([0, 1])

    def _update_chat_list_toggle_button(self, visible: bool) -> None:
        self.show_chats_btn.setIcon(self._chat_list_visible_icon if visible else self._chat_list_hidden_icon)
        self.show_chats_btn.setToolTip("Hide chats" if visible else "Show chats")

    def _on_chat_context_menu(self, pos: QtCore.QPoint) -> None:
        item = self.chat_tree.itemAt(pos)
        menu = QtWidgets.QMenu(self)
        apply_menu_theme(menu, self.chat_tree)

        if not item:
            create_folder = menu.addAction("New Folder")
            create_folder.triggered.connect(self._new_folder)
            menu.exec(self.chat_tree.viewport().mapToGlobal(pos))
            return

        data = item.data(0, QtCore.Qt.UserRole) or {}
        item_type = data.get("type")
        if item_type == "folder":
            create_folder = menu.addAction("New Subfolder")
            create_folder.triggered.connect(lambda: self._new_folder(parent_data=data))
            create_chat = menu.addAction("New Chat")
            create_chat.triggered.connect(lambda: self._new_chat(parent_data=data))
            rename_folder = menu.addAction("Rename Folder")
            rename_folder.triggered.connect(lambda: self._rename_folder(data))
            delete_folder = menu.addAction("Delete Folder")
            delete_folder.triggered.connect(lambda: self._delete_folder(data))
        elif item_type == "chat":
            generate_summary = menu.addAction("Generate Chat Summary")
            generate_summary.triggered.connect(lambda: self._request_chat_summary_title(data))
            self._add_chat_context_menu_actions(menu, data)
            menu.addSeparator()
            rename_chat = menu.addAction("Rename Chat")
            rename_chat.triggered.connect(lambda: self._rename_chat(data))
            delete_chat = menu.addAction("Delete Chat")
            delete_chat.triggered.connect(lambda: self._delete_chat_session(data))
        menu.exec(self.chat_tree.viewport().mapToGlobal(pos))

    def _add_chat_context_menu_actions(self, menu: QtWidgets.QMenu, data: dict) -> None:
        _ = menu, data

    def _delete_selected_tree_item(self) -> None:
        if self._has_active_operation():
            self._set_status("Wait for the active run to finish before deleting chats.", "#f6c343")
            return
        item = self.chat_tree.currentItem() if hasattr(self, "chat_tree") else None
        if not item:
            return
        data = item.data(0, QtCore.Qt.UserRole) or {}
        if not isinstance(data, dict):
            return
        item_type = data.get("type")
        if item_type == "chat":
            self._delete_chat_session(data)
        elif item_type == "folder":
            self._delete_folder(data)

    def _toggle_server_config(self, checked: bool) -> None:
        self.server_config_widget.setVisible(checked)
        self.server_config_btn.setToolTip("Hide Config" if checked else "Server Config")
        self.prompt_btn.setVisible(checked)
        # Do not auto-refresh models on config toggle

    def _has_active_operation(self) -> bool:
        return bool(self._api_worker or self._condense_worker or self._title_worker or self._agent_tool_worker)

    def _update_stop_button(self) -> None:
        active = self._has_active_operation()
        if hasattr(self, "stop_btn"):
            self.stop_btn.setVisible(active)
        if hasattr(self, "send_btn"):
            self.send_btn.setEnabled(not active)
        if hasattr(self, "agent_mode_combo"):
            self.agent_mode_combo.setEnabled(not active)
        if hasattr(self, "chat_tree"):
            self.chat_tree.setEnabled(not active)
        if hasattr(self, "new_chat_btn"):
            self.new_chat_btn.setEnabled(not active)

    def _set_status(self, text: str, color: str | None = None) -> None:
        self.status_label.setText(text)
        if color:
            self.status_label.setStyleSheet(f"color: {color}; font-weight: bold;")
        else:
            self.status_label.setStyleSheet("")

    def _strip_think_blocks(self, text: str) -> str:
        if not text:
            return ""
        cleaned = re.sub(r"<think\b[^>]*>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"<think\b[^>]*/>", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"<think\b[^>]*>.*", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
        return cleaned

    def _extract_think_blocks(self, text: str) -> str:
        if not text:
            return ""
        matches = re.findall(r"<think\b[^>]*>(.*?)</think>", text, flags=re.DOTALL | re.IGNORECASE)
        if not matches:
            return ""
        return "\n\n".join(match.strip() for match in matches if match.strip())

    def _extract_think_pending(self, tail: str, marker: str) -> str:
        if not tail:
            return ""
        max_len = len(marker) - 1
        snippet = tail[-max_len:] if len(tail) > max_len else tail
        last_lt = snippet.rfind("<")
        if last_lt == -1:
            return snippet if marker.startswith(snippet) else ""
        candidate = snippet[last_lt:]
        return candidate if marker.startswith(candidate) else ""

    def _apply_stream_think_chunk(self, idx: int, chunk: str) -> None:
        state = self._stream_think_state.setdefault(
            idx, {"in_think": False, "pending": "", "visible": "", "think": ""}
        )
        text = f"{state['pending']}{chunk}"
        state["pending"] = ""
        visible_append = ""
        think_append = ""
        i = 0
        while i < len(text):
            if state["in_think"]:
                end = text.find("</think>", i)
                if end == -1:
                    trailing = text[i:]
                    pending = self._extract_think_pending(trailing, "</think>")
                    if pending:
                        think_append += trailing[: -len(pending)]
                        state["pending"] = pending
                    else:
                        think_append += trailing
                    break
                think_append += text[i:end]
                i = end + len("</think>")
                state["in_think"] = False
                continue
            start = text.find("<think", i)
            if start == -1:
                trailing = text[i:]
                pending = self._extract_think_pending(trailing, "<think")
                if pending:
                    visible_append += trailing[: -len(pending)]
                    state["pending"] = pending
                else:
                    visible_append += trailing
                break
            visible_append += text[i:start]
            tag_end = text.find(">", start)
            if tag_end == -1:
                state["pending"] = text[start:]
                break
            tag_text = text[start : tag_end + 1]
            if tag_text.endswith("/>"):
                i = tag_end + 1
                continue
            state["in_think"] = True
            i = tag_end + 1
        state["visible"] = f"{state['visible']}{visible_append}"
        state["think"] = f"{state['think']}{think_append}"
        display_text = state["visible"]
        if 0 <= idx < len(self.messages):
            role, _ = self.messages[idx]
            if role == "assistant":
                self.messages[idx] = (role, display_text)
        if state["think"]:
            self._message_think[idx] = state["think"]
        if state["in_think"]:
            self._message_think_active.add(idx)
        else:
            self._message_think_active.discard(idx)

    def _apply_condense_think_chunk(self, chunk: str) -> None:
        state = self._condense_think_state
        text = f"{state['pending']}{chunk}"
        state["pending"] = ""
        visible_append = ""
        i = 0
        while i < len(text):
            if state["in_think"]:
                end = text.find("</think>", i)
                if end == -1:
                    state["pending"] = self._extract_think_pending(text[i:], "</think>")
                    break
                i = end + len("</think>")
                state["in_think"] = False
                continue
            start = text.find("<think", i)
            if start == -1:
                trailing = text[i:]
                pending = self._extract_think_pending(trailing, "<think")
                if pending:
                    visible_append += trailing[: -len(pending)]
                    state["pending"] = pending
                else:
                    visible_append += trailing
                break
            visible_append += text[i:start]
            tag_end = text.find(">", start)
            if tag_end == -1:
                state["pending"] = text[start:]
                break
            tag_text = text[start : tag_end + 1]
            if tag_text.endswith("/>"):
                i = tag_end + 1
                continue
            state["in_think"] = True
            i = tag_end + 1
        state["visible"] = f"{state['visible']}{visible_append}"
        display_text = state["visible"]
        if state["in_think"]:
            display_text = f"{display_text}\n\nThinking..." if display_text.strip() else "Thinking..."
        self._condense_buffer = display_text

    def _render_messages(self) -> None:
        parts: List[str] = []
        chat_colors = _chat_surface_defaults(self.chat_view)
        base_color = chat_colors["base"]
        text_color = chat_colors["text"]
        accent = chat_colors["highlight"]
        code_bg = chat_colors["alt"]
        code_text = chat_colors["text"]
        code_border = chat_colors["mid"]
        parts.append(
            f"<style>body {{ background:{base_color}; color:{text_color}; font-family: \"Courier New\", monospace; }}"
            f".bubble {{ position:relative; border-radius:6px; padding:6px 8px 12px; margin-bottom:8px; }}"
            f".bubble:hover {{ background:rgba(255,255,255,0.04); }}"
            f".actions {{ text-align:left; display:none; margin-top:6px; margin-left:0; }}"
            f".bubble:hover .actions {{ display:block; }}"
            f".actions a {{ margin-right:12px; margin-left:0; text-decoration:none; color:{accent}; }}"
            f".user {{ color:{chat_colors['link']}; background:transparent; }}"
            f".assistant {{ color:{chat_colors['text']}; background:transparent; }}"
            f".app {{ color:{theme_value('ai_chat_panel.chat_html.app', chat_colors['disabled_text'])}; background:transparent; "
            f"font-size:0.92em; font-style:italic; }}"
            f".summary {{ border:1px solid {chat_colors['mid']}; }}"
            f".bubble pre {{ background:{code_bg}; color:{code_text}; border:1px solid {code_border}; "
            f"border-radius:6px; padding:8px; overflow-x:auto; white-space:pre-wrap; }}"
            f".bubble code {{ background:{code_bg}; color:{code_text}; border-radius:4px; padding:0 4px; }}"
            f".bubble pre code {{ border-radius:0; padding:0; background:transparent; color:{code_text}; }}"
            f".debug {{ color:{chat_colors['disabled_text']}; background:transparent; }}"
            f".debug details {{ margin-top:4px; }}"
            f".debug-toggle {{ cursor:pointer; color:{accent}; text-decoration:underline; display:inline-block; }}"
            f".debug-title {{ color:{chat_colors['disabled_text']}; }}"
            f".debug-body {{ margin-top:6px; white-space:pre-wrap; }}"
            f".think-toggle {{ margin-top:6px; color:{accent}; text-decoration:none; display:inline-block; }}"
            f".think-active a {{ animation: thinkPulse 1.2s infinite; }}"
            f".think-body {{ margin-top:6px; padding:6px; border:2px solid "
            f"{chat_colors['highlight']};"
            f" background:{chat_colors['alt']}; max-height:7em; overflow:auto; white-space:pre-wrap;"
            f" color:{chat_colors['text']}; }}"
            f"@keyframes thinkPulse {{ 0% {{ opacity:0.4; }} 50% {{ opacity:1; }} 100% {{ opacity:0.4; }} }}"
            f".role {{ font-weight:bold; color:{accent}; }}"
            f".app .role {{ font-size:0.95em; }}</style>"
        )
        self._message_map = {}
        debug_by_anchor: dict[int, list[dict]] = {}
        debug_enabled = bool(getattr(self, "debug_checkbox", None) and self.debug_checkbox.isChecked())
        if debug_enabled:
            for entry in self._debug_entries:
                anchor = int(entry.get("anchor_index", -1))
                debug_by_anchor.setdefault(anchor, []).append(entry)
            for entry in debug_by_anchor.get(-1, []):
                title = html.escape(str(entry.get("title") or "Debug"))
                content = html.escape(str(entry.get("content") or "")).replace("\n", "<br>")
                open_attr = " open" if entry.get("open") else ""
                toggle_label = "▾ Hide" if entry.get("open") else "▸ Show"
                entry_id = entry.get("id", -1)
                body = f"<div class='debug-body'>{content}</div>" if entry.get("open") else ""
                parts.append(
                    f"<div class='bubble debug'>"
                    f"<span class='role'>Debug:</span> "
                    f"<a class='debug-toggle' href='action:debug:{entry_id}'>{toggle_label}</a> "
                    f"<span class='debug-title'>{title}</span>"
                    f"{body}"
                    f"</div>"
                )
        for idx, (role, content) in enumerate(self.messages):
            if role == "assistant":
                cls = "assistant"
            elif role == "app":
                cls = "app"
            else:
                cls = "user"
            msg_id = f"msg-{idx}"
            linkified = self._linkify_vault_paths(content)
            rendered = markdown(linkified, extensions=["fenced_code", "tables"])
            if self._is_plain_markdown(rendered):
                if "<a href=" in linkified:
                    rendered = f"<p>{linkified.replace(chr(10), '<br>')}</p>"
                else:
                    safe = html.escape(linkified).replace("\n", "<br>")
                    rendered = f"<p>{safe}</p>"
            actions = [
                f"<a href='action:copy:{msg_id}'>{_icon_tag('copy.svg','Copy message', 20)}</a>",
                f"<a href='action:goto:{msg_id}'>{_icon_tag('go-to-top.svg','Go to start', 20)}</a>",
                f"<a href='action:delete:{msg_id}'>{_icon_tag('icons8-trash.svg','Delete message', 20)}</a>",
            ]
            think_html = ""
            if role == "assistant":
                think_text = self._message_think.get(idx, "")
                if think_text or idx in self._message_think_active:
                    label = "Hide thinking" if idx in self._message_think_expanded else "Thinking..."
                    safe_think = html.escape(think_text).replace("\n", "<br>")
                    if not safe_think:
                        safe_think = "<em>...</em>"
                    body_style = "color:#888;" if getattr(self, "debug_checkbox", None) and self.debug_checkbox.isChecked() else ""
                    body = (
                        f"<div class='think-body' style='{body_style}'>{safe_think}</div>"
                        if idx in self._message_think_expanded
                        else ""
                    )
                    active_class = " think-active" if idx in self._message_think_active else ""
                    gray_style = "color:#888;" if getattr(self, "debug_checkbox", None) and self.debug_checkbox.isChecked() else ""
                    think_html = (
                        f"<div class='think-toggle{active_class}' style='{gray_style}'>"
                        f"<a href='action:think:{msg_id}' title='Toggle thinking details' style='{gray_style}'>{label}</a>"
                        f"{body}</div>"
                    )
            role_label = "StillPoint" if role == "app" else role.title()
            parts.append(
                f"<div class='bubble {cls}' id='{msg_id}'><a name='{msg_id}' href='msg:{msg_id}'></a>"
                f"<span class='role'>{role_label}:</span><br>{think_html}{rendered}"
                f"<div class='actions'>{' | '.join(actions)}</div>"
                f"</div>"
            )
            self._message_map[msg_id] = (role, content)
            if debug_enabled:
                for entry in debug_by_anchor.get(idx, []):
                    title = html.escape(str(entry.get("title") or "Debug"))
                    content = html.escape(str(entry.get("content") or "")).replace("\n", "<br>")
                    open_attr = " open" if entry.get("open") else ""
                    toggle_label = "▾ Hide" if entry.get("open") else "▸ Show"
                    entry_id = entry.get("id", -1)
                    body = f"<div class='debug-body'>{content}</div>" if entry.get("open") else ""
                    parts.append(
                        f"<div class='bubble debug'>"
                        f"<span class='role'>Debug:</span> "
                        f"<a class='debug-toggle' href='action:debug:{entry_id}'>{toggle_label}</a> "
                        f"<span class='debug-title'>{title}</span>"
                        f"{body}"
                        f"</div>"
                    )
        if self._condense_buffer or self._summary_content:
            summary_text = self._summary_content or self._condense_buffer
            actions = []
            if self._summary_content:
                actions = [
                    "<a href='action:summary:accept' title='Accept condensed chat'>Accept</a>",
                    "<a href='action:summary:reject' title='Reject condensed chat'>Reject</a>",
                ]
            summary_linkified = self._linkify_vault_paths(summary_text)
            summary_html = markdown(summary_linkified, extensions=["fenced_code", "tables"])
            if self._is_plain_markdown(summary_html):
                if "<a href=" in summary_linkified:
                    summary_html = f"<p>{summary_linkified.replace(chr(10), '<br>')}</p>"
                else:
                    safe = html.escape(summary_linkified).replace("\n", "<br>")
                    summary_html = f"<p>{safe}</p>"
            action_html = ("<div class='actions'>" + " | ".join(actions) + "</div>") if actions else ""
            parts.append(
                f"<div class='bubble summary' id='summary'><a name='summary'></a>"
                f"<span class='role'>Summary:</span><br>{summary_html}"
                f"{action_html}"
                f"</div>"
            )
        if debug_enabled:
            for entry in debug_by_anchor.get(len(self.messages), []):
                title = html.escape(str(entry.get("title") or "Debug"))
                content = html.escape(str(entry.get("content") or "")).replace("\n", "<br>")
                open_attr = " open" if entry.get("open") else ""
                toggle_label = "▾ Hide" if entry.get("open") else "▸ Show"
                entry_id = entry.get("id", -1)
                body = f"<div class='debug-body'>{content}</div>" if entry.get("open") else ""
                parts.append(
                    f"<div class='bubble debug'>"
                    f"<span class='role'>Debug:</span> "
                    f"<a class='debug-toggle' href='action:debug:{entry_id}'>{toggle_label}</a> "
                    f"<span class='debug-title'>{title}</span>"
                    f"{body}"
                    f"</div>"
                )
        self.chat_view.setHtml("".join(parts))
        cursor = self.chat_view.textCursor()
        cursor.movePosition(QTextCursor.End)
        self.chat_view.setTextCursor(cursor)

    def _linkify_vault_paths(self, text: str) -> str:
        if not text:
            return text
        output: list[str] = []
        fence = ""
        for line in text.splitlines(keepends=True):
            marker = re.match(r"\s*(`{3,}|~{3,})", line)
            if marker:
                value = marker.group(1)
                if not fence:
                    fence = value
                elif value[0] == fence[0] and len(value) >= len(fence):
                    fence = ""
                output.append(line)
            else:
                output.append(line if fence else self._linkify_inline_paths(line))
        return "".join(output)

    def _linkify_inline_paths(self, text: str) -> str:
        # Consume complete links before looking for bare paths. Otherwise a
        # path inside [target|label] can become a nested, malformed hyperlink.
        segments = re.split(
            r"(`+[^`]*`+|!?\[[^\]\n]*\]\([^\)\n]*\)|\[[^\]|\n]+\|[^\]\n]*\])",
            text,
        )
        for idx, seg in enumerate(segments):
            if seg.startswith("`"):
                continue
            wiki = re.fullmatch(r"\[([^\]|]+)\|([^\]]*)\]", seg)
            md_link = re.fullmatch(r"\[([^\]]*)\]\(([^)]+)\)", seg)
            if wiki or md_link:
                target, label = wiki.groups() if wiki else (md_link.group(2), md_link.group(1))
                target = target.strip()
                if target.startswith("/"):
                    target = ensure_root_colon_link(path_to_colon(target))
                if target.startswith((":", "http://", "https://", "#")):
                    href = vault_link_href(target) if target.startswith((":", "/")) else target
                    safe_target = html.escape(href, quote=True)
                    safe_title = html.escape(target, quote=True)
                    safe_label = html.escape(label.strip() or target.lstrip(":"), quote=False)
                    segments[idx] = f'<a href="{safe_target}" title="{safe_title}">{safe_label}</a>'
                continue
            if seg.startswith("!["):
                continue
            transformed = self._replace_path_tokens(seg)
            segments[idx] = self._replace_title_lines_with_links(transformed)
        return "".join(segments)

    def _resolve_page_title_path(self, title: str) -> Optional[str]:
        key = (title or "").strip().lower()
        if not key:
            return None
        if key in self._page_title_link_cache:
            return self._page_title_link_cache[key]
        resolved: Optional[str] = None
        try:
            matches = config.search_pages(title, limit=20) or []
        except Exception:
            matches = []
        exact: list[str] = []
        for item in matches:
            path = (item or {}).get("path")
            item_title = ((item or {}).get("title") or "").strip().lower()
            if not path:
                continue
            stem = Path(str(path).lstrip("/")).stem.lower()
            if item_title == key or stem == key:
                exact.append(str(path))
        if len(exact) == 1:
            resolved = exact[0]
        self._page_title_link_cache[key] = resolved
        return resolved

    def _replace_title_lines_with_links(self, text: str) -> str:
        if not text:
            return text
        line_pattern = re.compile(
            r"^(\s*(?:[-*]\s+)?)"
            r"([A-Za-z0-9][A-Za-z0-9 _:+\-/\.]{0,120}?)"
            r"(\s+[—-]\s+)"
            r"(.*)$"
        )
        out: list[str] = []
        for line in text.splitlines(keepends=True):
            newline = "\n" if line.endswith("\n") else ""
            core = line[:-1] if newline else line
            match = line_pattern.match(core)
            if not match:
                out.append(line)
                continue
            prefix, title, sep, rest = match.groups()
            stripped = (title or "").strip()
            if not stripped or stripped.startswith(":") or stripped.startswith("/") or "<a " in stripped:
                out.append(line)
                continue
            path = self._resolve_page_title_path(stripped)
            if not path:
                out.append(line)
                continue
            colon = path_to_colon(path)
            if not colon:
                out.append(line)
                continue
            href = html.escape(vault_link_href(f":{colon}"), quote=True)
            title = html.escape(f":{colon}", quote=True)
            label = html.escape(stripped, quote=False)
            out.append(f"{prefix}<a href=\"{href}\" title=\"{title}\">{label}</a>{sep}{rest}{newline}")
        return "".join(out)

    def _replace_path_tokens(self, text: str) -> str:
        pattern = re.compile(
            rf"(^|[\s\(\[\"'])"
            rf"(/[^\s`<>\"'()\]]+(?:{re.escape(PAGE_SUFFIX)}|{re.escape(LEGACY_SUFFIX)})?)"
        )

        def _replace(match: re.Match[str]) -> str:
            prefix = match.group(1)
            raw_path = match.group(2)
            trimmed = raw_path.rstrip(",:;.!?")
            trailing = raw_path[len(trimmed):]
            if not trimmed:
                return f"{prefix}{raw_path}"
            colon = path_to_colon(trimmed)
            if not colon:
                return f"{prefix}{raw_path}"
            colon = f":{colon}"
            label = Path(trimmed).stem or colon.split(":")[-1]
            safe_label = html.escape(label, quote=False)
            safe_colon = html.escape(vault_link_href(colon), quote=True)
            title = html.escape(colon, quote=True)
            return f"{prefix}<a href=\"{safe_colon}\" title=\"{title}\">{safe_label}</a>{trailing}"

        return pattern.sub(_replace, text)

    def _refresh_context_items(self) -> None:
        if not self.ai_manager or not self._current_ai_conversation_id:
            self._context_items = []
            self._update_context_summary()
            return
        try:
            self._context_items = self.ai_manager.list_context_items(self._current_ai_conversation_id)
        except Exception:
            self._context_items = []
        self._update_context_summary()

    def _bind_ai_conversation(self) -> None:
        if not self.ai_manager or not self.current_session_id:
            self._current_ai_conversation_id = None
            self._refresh_context_items()
            return
        session = self.store.get_session_by_id(self.current_session_id)
        if not session:
            self._current_ai_conversation_id = None
            self._refresh_context_items()
            return
        conv_id = session.get("ai_conversation_id")
        conv = self.ai_manager.get_conversation(conv_id) if conv_id else None
        if not conv:
            title = session.get("name") or "Chat"
            conv = self.ai_manager.create_global_chat(title=title)
            conv_id = conv.id
            try:
                self.store.update_session_ai_conversation(self.current_session_id, conv_id)
            except Exception:
                pass
        self._current_ai_conversation_id = conv_id
        self._refresh_context_items()

    def _update_context_summary(self) -> None:
        counts = Counter(item.kind for item in self._context_items)
        tooltip = "No context selected yet."
        page_items = [item for item in self._context_items if item.kind == "page"]
        primary_page = page_items[0].page_ref if page_items else None
        base_text = "None"
        if primary_page:
            display_primary = Path(primary_page).stem
            parent = Path(primary_page).parent
            if parent and parent.parts:
                base_text = f"...{display_primary}"
            else:
                base_text = display_primary
            tooltip = self._context_item_label(page_items[0])
        elif counts and any(counts.values()):
            parts: List[str] = []
            page_count = counts.get("page", 0)
            tree_count = counts.get("page-tree", 0)
            attachment_count = counts.get("attachment", 0)
            if page_count:
                suffix = "s" if page_count != 1 else ""
                parts.append(f"{page_count} page{suffix}")
            if tree_count:
                suffix = "s" if tree_count != 1 else ""
                parts.append(f"{tree_count} tree{suffix}")
            if attachment_count:
                suffix = "s" if attachment_count != 1 else ""
                parts.append(f"{attachment_count} attachment{suffix}")
            base_text = " • ".join(parts)
            tooltip = "\n".join(self._context_item_label(item) for item in self._context_items)
        counts_parts: List[str] = []
        page_count = counts.get("page", 0)
        tree_count = counts.get("page-tree", 0)
        attachment_count = counts.get("attachment", 0)
        other_page_count = max(page_count - (1 if primary_page else 0), 0)
        if other_page_count > 0:
            suffix = "s" if other_page_count != 1 else ""
            counts_parts.append(f"{other_page_count} other{suffix}")
        if tree_count:
            suffix = "s" if tree_count != 1 else ""
            counts_parts.append(f"{tree_count} tree{suffix}")
        if attachment_count:
            suffix = "s" if attachment_count != 1 else ""
            counts_parts.append(f"{attachment_count} attachment{suffix}")
        if counts_parts and base_text:
            summary = f"Context: {base_text} and ({', '.join(counts_parts)})"
        else:
            summary = f"Context: {base_text}"
        self.context_summary_label.setText(summary)
        self.context_summary_label.setToolTip(tooltip)

    def _page_label(self, page_ref: str) -> str:
        normalized = page_ref.lstrip("/")
        if ":" in normalized and "/" not in normalized:
            parts = [segment for segment in normalized.split(":") if segment]
            if parts:
                tail = parts[-1]
                return f"...{tail}" if len(parts) > 1 else tail
        candidate = Path(normalized)
        return candidate.stem or normalized

    def _context_item_label(self, item: ContextItem) -> str:
        if item.kind == "page":
            return f"Page: {self._page_label(item.page_ref)}"
        if item.kind == "page-tree":
            return f"Tree: {item.page_ref}"
        if item.kind == "attachment":
            if item.attachment_name:
                return f"Attachment: {self._page_label(item.page_ref)} • {item.attachment_name}"
            return f"Attachment: {item.page_ref}"
        return item.page_ref

    def _show_context_popup(self) -> None:
        if self._is_global_chat_path(self._current_chat_path):
            return
        if not self._context_items:
            QtWidgets.QMessageBox.information(self, "Context", "No context items are configured yet.")
            return
        target = getattr(self, "chat_view", self)
        offset = QtCore.QPoint(0, 6)
        point = target.mapToGlobal(QtCore.QPoint(0, 0)) + offset
        width_hint = target.width() or self.width() or 480
        width_hint = max(480, width_hint)
        self._context_popup_position = point
        self._context_popup.show_for(self._context_items, point, width_hint=width_hint)
        self._context_popup_width = self._context_popup.width()

    def _open_context_item(self, item: ContextItem) -> None:
        if item.page_ref:
            self.chatNavigateRequested.emit(item.page_ref)

    def _detect_context_trigger(self) -> Optional[str]:
        text = self.input_edit.toPlainText()
        cursor = self.input_edit.textCursor()
        pos = cursor.position()
        if pos < 2:
            return None
        snippet = text[pos - 2 : pos]
        if snippet in ("@ ", "# ", "! "):
            return snippet[0]
        return None

    def _maybe_open_context_picker(self) -> None:
        self._try_open_context_picker(attempt=0)

    def _try_open_context_picker(self, attempt: int) -> None:
        trigger = self._detect_context_trigger()
        if not trigger:
            return
        if self._is_global_chat_path(self._current_chat_path) and trigger != "@":
            return
        if not self._ensure_active_chat():
            QtWidgets.QMessageBox.information(self, "Context", "Open or create a chat before adding context.")
            return
        if not self.ai_manager:
            return
        candidates = self._candidates_for_trigger(trigger)
        if not candidates and trigger in ("@", "#") and self._api_client_available():
            pages, trees = self._fetch_context_candidates_from_api()
            if pages or trees:
                self._page_candidates = pages
                self._tree_candidates = trees
                candidates = self._candidates_for_trigger(trigger)
        if not candidates:
            QtWidgets.QMessageBox.information(self, "Context", "No context items are available.")
            return
        cursor_rect = self.input_edit.cursorRect()
        point = self.input_edit.mapToGlobal(cursor_rect.bottomLeft())
        self._context_overlay.show_for(
            trigger, list(candidates), point,
            candidate_provider=self._context_candidate_provider(trigger),
        )

    def _context_candidate_provider(self, trigger: str):
        """Optionally resolve picker results as the user types a filter."""
        _ = trigger
        return None

    def _candidates_for_trigger(self, trigger: str) -> List[ContextCandidate]:
        if trigger == "@":
            return self._ordered_page_candidates()
        if trigger == "#":
            return self._tree_candidates
        if trigger == "!":
            return self._attachment_candidates_for_trigger()
        return []

    def _ordered_page_candidates(self) -> List[ContextCandidate]:
        if not self.current_page_path:
            return list(self._page_candidates)
        current = self.current_page_path
        exact: list[ContextCandidate] = []
        rest: list[ContextCandidate] = []
        for candidate in self._page_candidates:
            if candidate.page_ref == current:
                exact.append(candidate)
            else:
                rest.append(candidate)
        return exact + rest

    def _attachment_candidates_for_trigger(self) -> List[ContextCandidate]:
        if not self.vault_root:
            return []
        pages = self._attachment_context_pages()
        seen: set[tuple[str, str]] = set()
        candidates: list[ContextCandidate] = []
        for page_ref in sorted(pages):
            for attachment in self._attachments_in_page(page_ref):
                key = (page_ref, attachment.name)
                if key in seen:
                    continue
                seen.add(key)
                display = f"{page_ref} · {attachment.name}"
                candidates.append(
                    ContextCandidate(
                        page_ref=page_ref,
                        label=display,
                        attachment_name=attachment.name,
                    )
                )
        return candidates

    def _attachment_context_pages(self) -> set[str]:
        pages: set[str] = set()
        if self.current_page_path:
            pages.add(self.current_page_path)
        for item in self._context_items:
            if item.kind == "page" and item.page_ref:
                pages.add(item.page_ref)
            elif item.kind == "page-tree" and item.page_ref:
                try:
                    pages.update(self._list_context_pages(item.page_ref)[:30])
                except httpx.HTTPError:
                    pass
        return pages

    def _pages_under_tree(self, tree_ref: str) -> set[str]:
        if not self.vault_root:
            return set()
        root = Path(self.vault_root)
        rel = tree_ref.lstrip("/")
        folder = root / rel
        if not folder.exists():
            return set()
        result: set[str] = set()
        for suffix in PAGE_SUFFIXES:
            for page_file in sorted(folder.rglob(f"*{suffix}")):
                if suffix == LEGACY_SUFFIX and page_file.with_suffix(PAGE_SUFFIX).exists():
                    continue
                if ".stillpoint" in page_file.parts:
                    continue
                result.add("/" + page_file.relative_to(root).as_posix())
        return result

    def _attachments_in_page(self, page_ref: str) -> list[Path]:
        if self._api_client_available():
            try:
                response = self._api_client.get("/files/", params={"page_path": page_ref})
                response.raise_for_status()
                return [
                    Path(str(entry.get("attachment_path") or entry.get("stored_path")))
                    for entry in response.json().get("attachments", [])
                    if entry.get("attachment_path") or entry.get("stored_path")
                ]
            except (httpx.HTTPError, ValueError):
                return []
        if not self.vault_root:
            return []
        root = Path(self.vault_root)
        candidate_file = root / page_ref.lstrip("/")
        if candidate_file.is_dir():
            folder = candidate_file
        elif candidate_file.exists():
            folder = candidate_file.parent
        else:
            candidate_with_md = candidate_file.with_suffix(PAGE_SUFFIX)
            candidate_with_txt = candidate_file.with_suffix(LEGACY_SUFFIX)
            if candidate_with_md.exists():
                folder = candidate_with_md.parent
            elif candidate_with_txt.exists():
                folder = candidate_with_txt.parent
            else:
                folder = candidate_file.parent
        attachments: list[Path] = []
        for entry in sorted(folder.iterdir()):
            if not entry.is_file():
                continue
            if entry.name.startswith("."):
                continue
            if entry.suffix.lower() in PAGE_SUFFIXES and entry.stem == entry.parent.name:
                continue
            if ".stillpoint" in entry.parts:
                continue
            attachments.append(entry)
        return attachments

    def _build_context_prompt(self, query: str) -> Optional[str]:
        _ = query
        return build_context_prompt(
            self._context_items,
            read_page=self._read_context_page,
            list_pages=self._list_context_pages,
            read_attachment=self._read_context_attachment,
            agent_mode=self._should_use_agent_tools(),
            source_label=self._context_source_label(),
            file_label=self._context_file_label(),
            folder_listing_complete=self._folder_listing_complete(),
        )

    def _context_source_label(self) -> str:
        return "StillPoint vault"

    def _context_file_label(self) -> str:
        return "Page"

    def _folder_listing_complete(self) -> bool:
        return True

    def _build_context_payload(self, query: str) -> tuple[Optional[str], list[str], Optional[str]]:
        """Build the normal prompt, vision images, and an OCR-only retry prompt."""
        images = [
            item for item in self._context_items
            if item.kind == "attachment" and item.attachment_name
            and Path(item.attachment_name).suffix.lower() in VISION_IMAGE_SUFFIXES
        ]
        if not images:
            return self._build_context_prompt(query), [], None
        if len(images) > MAX_VISION_IMAGES_PER_REQUEST:
            raise ValueError(
                f"Select at most {MAX_VISION_IMAGES_PER_REQUEST} images for one request. "
                "Remove images from chat context before sending."
            )
        data_urls = []
        payload_chars = 0
        for item in images:
            try:
                data_url = self._read_context_image(item.page_ref, item.attachment_name)
            except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
                _log_context(f"Could not prepare vision image; using OCR text: {exc}")
                return self._build_context_prompt(query), [], None
            payload_chars += len(data_url)
            if payload_chars > MAX_VISION_PAYLOAD_CHARS:
                raise ValueError(
                    "Selected images exceed the 20 MiB request limit. "
                    "Remove images from chat context before sending."
                )
            data_urls.append(data_url)
        prompt = build_context_prompt(
            self._context_items,
            read_page=self._read_context_page,
            list_pages=self._list_context_pages,
            read_attachment=self._read_context_attachment,
            agent_mode=self._should_use_agent_tools(),
            vision_images=True,
            source_label=self._context_source_label(),
            file_label=self._context_file_label(),
            folder_listing_complete=self._folder_listing_complete(),
        )
        def read_ocr_fallback(page_ref: str, attachment_name: str) -> str:
            try:
                return self._read_context_attachment(page_ref, attachment_name)
            except (httpx.HTTPError, OSError, RuntimeError, ValueError):
                if Path(attachment_name).suffix.lower() not in VISION_IMAGE_SUFFIXES:
                    raise
                return "[OCR text unavailable for this image.]"

        fallback = build_context_prompt(
            self._context_items,
            read_page=self._read_context_page,
            list_pages=self._list_context_pages,
            read_attachment=read_ocr_fallback,
            agent_mode=self._should_use_agent_tools(),
            source_label=self._context_source_label(),
            file_label=self._context_file_label(),
            folder_listing_complete=self._folder_listing_complete(),
        )
        return prompt, data_urls, fallback

    def set_editor_context_provider(self, provider: Optional[Callable[[str], Optional[str]]]) -> None:
        self._editor_context_provider = provider

    def _read_context_page(self, page_ref: str) -> str:
        if self._editor_context_provider:
            live = self._editor_context_provider(page_ref)
            if live is not None:
                return live
        if self._api_client_available():
            response = self._api_client.post("/api/context/page", json={"path": page_ref})
            response.raise_for_status()
            return str(response.json().get("content", ""))
        if self.vault_root:
            target = (Path(self.vault_root) / page_ref.lstrip("/")).resolve()
            root = Path(self.vault_root).resolve()
            if target.is_relative_to(root) and target.is_file():
                return target.read_text(encoding="utf-8")
        raise RuntimeError(f"Could not read selected page {page_ref}")

    def _list_context_pages(self, tree_ref: str) -> list[str]:
        if self._api_client_available():
            response = self._api_client.get(
                "/api/vault/tree", params={"path": tree_ref, "recursive": True, "include_journal": True}
            )
            response.raise_for_status()
            result: list[str] = []
            def collect(nodes: list[dict]) -> None:
                for node in nodes:
                    page = str(node.get("open_path") or "")
                    if page:
                        result.append(page)
                    collect(node.get("children") or [])
            collect(response.json().get("tree") or [])
            return result
        return sorted(self._pages_under_tree(tree_ref))

    def _read_context_attachment(self, page_ref: str, attachment_name: str) -> str:
        attachment_ref = f"{Path(page_ref).parent.as_posix()}/{attachment_name}"
        if self._api_client_available():
            response = self._api_client.post("/api/attachment/text", json={"path": attachment_ref})
            if getattr(response, "status_code", 200) == 422 and Path(attachment_name).suffix.lower() in VISION_IMAGE_SUFFIXES:
                return "[No readable text found in this image.]"
            response.raise_for_status()
            data = response.json()
            content = str(data.get("content", ""))
            if data.get("truncated"):
                content += "\n[Attachment shortened by the vault server.]"
            return content
        path = self._attachment_path(page_ref, attachment_name)
        if path:
            content = extract_attachment_text(path, max_chars=MAX_OFFICE_CONTEXT_CHARS)
            if not content and Path(attachment_name).suffix.lower() in VISION_IMAGE_SUFFIXES:
                return "[No readable text found in this image.]"
            return content
        raise RuntimeError(f"Could not read selected attachment {attachment_ref}")

    def _read_context_image(self, page_ref: str, attachment_name: str) -> str:
        attachment_ref = f"{Path(page_ref).parent.as_posix()}/{attachment_name}"
        if self._api_client_available():
            response = self._api_client.post("/api/attachment/image", json={"path": attachment_ref})
            response.raise_for_status()
            data_url = response.json().get("data_url")
            if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
                raise ValueError("Vault server did not return a usable image")
            return data_url
        path = self._attachment_path(page_ref, attachment_name)
        if path:
            return image_data_url(attachment_name, path.read_bytes())
        raise RuntimeError(f"Could not read selected image {attachment_ref}")

    def _record_chat_history(self, content: str) -> None:
        if not content:
            return
        if self._chat_history and self._chat_history[-1] == content:
            self._chat_history_index = None
            self._unsent_buffer = ""
            return
        self._chat_history.append(content)
        if len(self._chat_history) > 10:
            self._chat_history.pop(0)
        self._chat_history_index = None
        self._unsent_buffer = ""

    def _navigate_chat_history(self, direction: int) -> bool:
        if not self._chat_history:
            return False
        if direction < 0:
            if self._chat_history_index is None:
                self._unsent_buffer = self.input_edit.toPlainText()
                self._chat_history_index = len(self._chat_history) - 1
            elif self._chat_history_index > 0:
                self._chat_history_index -= 1
        else:
            if self._chat_history_index is None:
                return False
            if self._chat_history_index < len(self._chat_history) - 1:
                self._chat_history_index += 1
            else:
                self._chat_history_index = None
                self.input_edit.setPlainText(self._unsent_buffer)
                self.input_edit.moveCursor(QTextCursor.End)
                return True
        if 0 <= self._chat_history_index < len(self._chat_history):
            self.input_edit.setPlainText(self._chat_history[self._chat_history_index])
            self.input_edit.moveCursor(QTextCursor.End)
            return True
        return False

    def _apply_context_selection(self, trigger: str, candidate: ContextCandidate) -> None:
        self._remove_trigger_sequence(trigger)
        self._add_context_item(trigger, candidate)

    def _remove_trigger_sequence(self, trigger: str) -> None:
        cursor = self.input_edit.textCursor()
        pos = cursor.position()
        seq = f"{trigger} "
        if pos >= len(seq):
            text = self.input_edit.toPlainText()
            if text[pos - len(seq) : pos] == seq:
                cursor.setPosition(pos - len(seq))
                cursor.setPosition(pos, QTextCursor.KeepAnchor)
                cursor.removeSelectedText()
                self.input_edit.setTextCursor(cursor)

    def _add_context_item(self, trigger: str, candidate: ContextCandidate) -> None:
        if not self._ensure_context_conversation():
            return
        conv_id = self._current_ai_conversation_id
        if not conv_id or not self.ai_manager:
            return
        same = self._context_items
        kind = {"@": "page", "#": "page-tree"}.get(trigger, "attachment")
        already = any(
            item for item in same
            if item.kind == kind
            and item.page_ref == candidate.page_ref
            and (kind != "attachment" or item.attachment_name == candidate.attachment_name)
        )
        if already:
            self._set_status("That context is already attached.", theme_value("ai_chat_panel.status.warning", "#f6c343"))
            return
        try:
            if trigger == "@":
                self.ai_manager.add_context_page(conv_id, candidate.page_ref)
            elif trigger == "#":
                self.ai_manager.add_context_page_tree(conv_id, candidate.page_ref)
            else:
                name = candidate.attachment_name or ""
                self.ai_manager.add_context_attachment(conv_id, candidate.page_ref, name)
        except Exception:
            return
        self._refresh_context_items()
        self._append_app_message(self._context_added_message(trigger, candidate))
        self._set_status("Context added.", theme_value("ai_chat_panel.status.success", "#2ecc71"))

    def _context_added_message(self, trigger: str, candidate: ContextCandidate) -> str:
        if trigger == "@":
            return f"Added page context: {self._page_label(candidate.page_ref)}"
        if trigger == "#":
            return f"Added folder context: {candidate.page_ref}"
        if candidate.attachment_name:
            return f"Added attachment context: {self._page_label(candidate.page_ref)} • {candidate.attachment_name}"
        return f"Added context: {candidate.label or candidate.page_ref}"

    def _append_app_message(self, text: str) -> None:
        note = (text or "").strip()
        if not note:
            return
        self.messages.append(("app", note))
        if self.current_session_id:
            self.store.save_message(self.current_session_id, "app", note)
        self._render_messages()

    def _ensure_context_conversation(self) -> bool:
        if not self.ai_manager or not self.current_session_id:
            return False
        if not self._current_ai_conversation_id:
            self._bind_ai_conversation()
        return bool(self._current_ai_conversation_id)

    def _handle_context_overlay_selected(self, candidate: ContextCandidate) -> None:
        trigger = self._context_overlay.current_trigger()
        if not trigger:
            return
        self._apply_context_selection(trigger, candidate)

    def _insert_context_link(self, candidate: ContextCandidate) -> None:
        if not candidate.page_ref:
            return
        try:
            link = ensure_root_colon_link(path_to_colon(candidate.page_ref))
            cursor = self.input_edit.textCursor()
            pos = cursor.position()
            text = self.input_edit.toPlainText()
            if pos >= 2 and text[pos - 2 : pos] in ("@ ", "@\u00a0"):
                cursor.setPosition(pos - 2)
                cursor.setPosition(pos, QTextCursor.KeepAnchor)
                cursor.removeSelectedText()
            cursor.insertText(f"{link} ")
            self.input_edit.setTextCursor(cursor)
        except Exception:
            pass

    def _delete_context_item(self, item: ContextItem) -> None:
        if not self.ai_manager:
            return
        try:
            self.ai_manager.delete_context_item(item.id)
        except Exception:
            pass
        self._refresh_context_items()
        if self._context_popup.isVisible() and self._context_popup_position:
            self._context_popup.show_for(
                self._context_items,
                self._context_popup_position,
                width_hint=self._context_popup_width,
            )
            self._context_popup_width = self._context_popup.width()

    def _context_popup_delete_handler(self, item: ContextItem) -> None:
        self._context_popup.remove_item(item)
        self._delete_context_item(item)

    def _context_popup_refresh_handler(self, item: ContextItem) -> None:
        self._refresh_context_item(item)

    def _refresh_context_item(self, item: ContextItem) -> None:
        _ = item
        self._set_status("Context is read fresh when you send.", theme_value("ai_chat_panel.status.success", "#2ecc71"))

    def _refresh_current_page_context(self) -> None:
        if not self.current_page_path:
            self._set_status("Open a page before attaching it.", theme_value("ai_chat_panel.status.warning", "#f6c343"))
            return
        target = next(
            (
                item
                for item in self._context_items
                if item.kind == "page" and item.page_ref == self.current_page_path
            ),
            None,
        )
        if target:
            self._set_status("Current page is already attached.", theme_value("ai_chat_panel.status.success", "#2ecc71"))
            return
        if self.ensure_context_page_ref(self.current_page_path, index=False):
            self._set_status("Current page attached.", theme_value("ai_chat_panel.status.success", "#2ecc71"))
        else:
            detail = getattr(self, "_last_context_attach_error", "")
            message = "Could not attach the current page."
            if detail:
                message = f"{message} {detail}"
            self._set_status(message, theme_value("ai_chat_panel.status.warning", "#f6c343"))

    def _attachment_path(self, page_ref: str, attachment_name: str) -> Optional[Path]:
        if not self.vault_root:
            return None
        root = Path(self.vault_root).resolve()
        base = (root / page_ref.lstrip("/")).resolve()
        if not base.is_relative_to(root):
            return None
        if base.is_dir():
            folder = base
        else:
            folder = base.parent
        candidate = (folder / attachment_name).resolve()
        if not candidate.is_relative_to(root) or any(part.startswith(".") for part in candidate.relative_to(root).parts):
            return None
        return candidate if candidate.is_file() else None

    def _reload_context_index(self) -> None:
        if not self._api_client_available():
            self._page_candidates = []
            self._tree_candidates = []
            self._attachment_candidates = []
            self._context_reload_in_progress = False
            self._context_reload_pending = False
            return
        if self._context_reload_in_progress:
            self._context_reload_pending = True
            return
        self._context_reload_in_progress = True

        def finish(result: tuple[list[ContextCandidate], list[ContextCandidate], list[ContextCandidate]]) -> None:
            pages, trees, attachments = result
            self._page_candidates = pages
            self._tree_candidates = trees
            self._attachment_candidates = attachments
            self._context_reload_in_progress = False
            if self._context_reload_pending:
                self._context_reload_pending = False
                self._reload_context_index()

        def worker() -> None:
            try:
                pages, trees = self._fetch_context_candidates_from_api()
                result = (pages, trees, [])
            except Exception as exc:
                _log_context(f"Failed to build context index: {exc}")
                result = ([], [], [])
            QtCore.QTimer.singleShot(0, lambda r=result: finish(r))

        threading.Thread(target=worker, daemon=True).start()

    def _is_plain_markdown(self, rendered_html: str) -> bool:
        """Heuristic: detect if the markdown output is just a <p> block without rich tags."""
        if not rendered_html.startswith("<p>") or not rendered_html.endswith("</p>"):
            return False
        heavy_tags = ("<strong", "<em", "<b>", "<i>", "<del", "<ul", "<ol", "<pre", "<code", "<h", "<table", "<blockquote", "<li", "<hr", "<img", "<a ")
        return not any(tag in rendered_html for tag in heavy_tags)

    def _on_history_context_menu(self, pos: QtCore.QPoint) -> None:
        cursor = self.chat_view.textCursor()
        if cursor.hasSelection():
            menu = QtWidgets.QMenu(self)
            apply_menu_theme(menu, self.chat_view)
            copy_sel = menu.addAction("Copy")
            def _copy_selected():
                try:
                    txt = cursor.selection().toPlainText()
                    QtWidgets.QApplication.clipboard().setText(self._sanitize_for_clipboard(txt))
                except Exception:
                    QtWidgets.QApplication.clipboard().setText("")
            copy_sel.triggered.connect(_copy_selected)
            copy_md_sel = menu.addAction("Copy As Markdown")
            def _copy_selected_md():
                try:
                    txt = cursor.selection().toPlainText()
                    QtWidgets.QApplication.clipboard().setText(self._sanitize_for_clipboard(txt))
                except Exception:
                    QtWidgets.QApplication.clipboard().setText("")
            copy_md_sel.triggered.connect(_copy_selected_md)
            menu.exec(self.chat_view.mapToGlobal(pos))
            return
        anchor = self.chat_view.anchorAt(pos)
        msg_id = None
        if anchor:
            if anchor.startswith("msg:"):
                msg_id = anchor.split(":", 1)[1]
            elif anchor.startswith("action:") and ":" in anchor:
                msg_id = anchor.split(":")[-1]
        if not msg_id and self._message_map:
            msg_id = list(self._message_map.keys())[-1]
        self._show_history_context_menu_for(msg_id, pos)

    def _show_history_context_menu_for(self, msg_id: Optional[str], pos: QtCore.QPoint) -> None:
        if not msg_id or msg_id not in self._message_map:
            return
        _, content = self._message_map[msg_id]
        menu = QtWidgets.QMenu(self)
        apply_menu_theme(menu, self.chat_view)
        copy_act = menu.addAction("Copy Message")
        def _copy_message():
            try:
                QtWidgets.QApplication.clipboard().setText(self._sanitize_for_clipboard(content))
            except Exception:
                QtWidgets.QApplication.clipboard().setText("")
        copy_act.triggered.connect(_copy_message)
        copy_md = menu.addAction("Copy As Markdown")
        def _copy_message_md():
            try:
                # content is stored as the original markdown/plain text for the message
                QtWidgets.QApplication.clipboard().setText(self._sanitize_for_clipboard(content))
            except Exception:
                QtWidgets.QApplication.clipboard().setText("")
        copy_md.triggered.connect(_copy_message_md)
        goto_act = menu.addAction("Go To Start")
        goto_act.triggered.connect(lambda: self.chat_view.scrollToAnchor(msg_id))
        del_act = menu.addAction("Delete Message")
        del_act.triggered.connect(lambda: self._delete_message(msg_id))
        if self.current_session_id:
            menu.addSeparator()
            delete_chat_act = menu.addAction("Delete Chat")
            delete_chat_act.triggered.connect(self._delete_current_chat_from_context_menu)
        menu.addSeparator()
        menu.exec(self.chat_view.mapToGlobal(pos))

    def _delete_current_chat_from_context_menu(self) -> None:
        if not self.current_session_id:
            return
        session = self.store.get_session_by_id(self.current_session_id)
        if not session:
            return
        self._delete_chat_session(session)

    def _set_main_window_focus_border_suppressed(self, suppressed: bool) -> None:
        window = self.window()
        if window is None:
            return
        if hasattr(window, "_suppress_focus_borders"):
            try:
                window._suppress_focus_borders = bool(suppressed)
            except Exception:
                pass

    def _ai_overlay_payload_text(self) -> str:
        """Return selected text in chat view or full chat content."""
        try:
            cursor = self.chat_view.textCursor()
            if cursor.hasSelection():
                return cursor.selection().toPlainText().replace("\u2029", "\n")
            return self.chat_view.toPlainText().replace("\u2029", "\n")
        except Exception:
            return ""

    def _sanitize_for_clipboard(self, text: str) -> str:
        """Normalize text for copying to the system clipboard.

        Keep markdown characters but remove non-printable control characters and
        normalize paragraph separators.
        """
        if text is None:
            return ""
        text = text.replace("\u2029", "\n")
        try:
            # Remove low-control characters but keep common whitespace (\n,\r,\t)
            text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]+", "", text)
            # Also remove BOM, object-replacement, zero-width and bidi control characters,
            # and private-use-area glyphs that can appear as weird symbols when pasted.
            text = re.sub(
                r"[\u200B-\u200F\u2028\u202A-\u202E\uFEFF\uFFFC\uE000-\uF8FF]",
                "",
                text,
            )
        except Exception:
            pass
        return text.strip()

    def _trigger_ai_overlay_from_chat(self) -> None:
        text = (self._ai_overlay_payload_text() or "").strip()
        if not text:
            return
        try:
            anchor = self.chat_view.mapToGlobal(self.chat_view.rect().center())
        except Exception:
            anchor = None
        self.aiOverlayRequested.emit(text, anchor)

    def _select_default_chat(self) -> None:
        sessions = self.store.get_sessions()
        first_chat = next((sess for sess in sessions if sess.get("type") == "chat"), None)
        if not first_chat:
            first_chat = self.store._create_root_chat()  # type: ignore[attr-defined]
            if first_chat:
                default_server = self._config_default_server()
                if default_server:
                    self.store.update_session_last_server(first_chat["id"], default_server)
                default_model = self._config_default_model()
                if default_model:
                    self.store.update_session_last_model(first_chat["id"], default_model)
        if first_chat:
            self.current_session_id = first_chat["id"]
            self._load_chat_tree(select_id=first_chat["id"])
            self._load_chat_messages(first_chat["id"])

    def _load_chat_tree(self, select_id: Optional[int] = None, *, notify: bool = True) -> None:
        self._building_tree = True
        self.chat_tree.clear()
        sessions = self.store.get_sessions()
        items: Dict[int, QtWidgets.QTreeWidgetItem] = {}
        children_by_parent: Dict[Optional[int], list[Dict]] = {}
        for sess in sessions:
            item = QtWidgets.QTreeWidgetItem([sess["name"]])
            item.setData(0, QtCore.Qt.UserRole, sess)
            if sess["type"] == "chat":
                font = item.font(0)
                font.setBold(True)
                item.setFont(0, font)
                item.setIcon(0, self._chat_icon)
                if self._chat_uses_non_default_config(sess):
                    item.setForeground(
                        0,
                        QColor(theme_value("ai_chat_panel.chat_tree.customized_text", "#d08a2f")),
                    )
                item.setFlags((item.flags() | Qt.ItemIsDragEnabled) & ~Qt.ItemIsDropEnabled)
            else:
                item.setIcon(0, self._folder_icon)
                folder_flags = item.flags() | Qt.ItemIsDropEnabled
                if sess.get("path") != "/":
                    folder_flags |= Qt.ItemIsDragEnabled
                else:
                    folder_flags &= ~Qt.ItemIsDragEnabled
                item.setFlags(folder_flags)
            items[sess["id"]] = item

            parent_id = sess.get("parent_id")
            children_by_parent.setdefault(parent_id, []).append(sess)

        def _ordered_children(parent_id: Optional[int]) -> list[Dict]:
            rows = list(children_by_parent.get(parent_id, []))
            folders = [row for row in rows if row.get("type") == "folder"]
            chats = [row for row in rows if row.get("type") == "chat"]
            folders.sort(key=lambda row: (int(row.get("sort_order") or 0), int(row.get("id") or 0)))
            chats.sort(key=lambda row: (int(row.get("sort_order") or 0), int(row.get("id") or 0)))
            return folders + chats

        def _attach(parent_item: Optional[QtWidgets.QTreeWidgetItem], parent_id: Optional[int]) -> None:
            for sess in _ordered_children(parent_id):
                item = items[sess["id"]]
                if parent_item is None:
                    self.chat_tree.addTopLevelItem(item)
                else:
                    parent_item.addChild(item)
                _attach(item, sess["id"])

        _attach(None, None)
        self.chat_tree.collapseAll()
        self._building_tree = False
        if select_id:
            self._select_chat_by_id(select_id)
        elif self.current_session_id:
            self._select_chat_by_id(self.current_session_id)
        if notify:
            self.chatListChanged.emit(str(self.store.db_path.resolve()))

    def refresh_chat_list(self, database_path: str) -> None:
        """Reload another window's list changes without replacing its draft/chat."""
        if str(self.store.db_path.resolve()) != database_path:
            return
        tree = self.chat_tree
        expanded = set()
        iterator = QtWidgets.QTreeWidgetItemIterator(tree)
        while iterator.value() is not None:
            item = iterator.value()
            if item.isExpanded():
                expanded.add((item.data(0, Qt.UserRole) or {}).get("id"))
            iterator += 1
        selected = tree.currentItem()
        selected_id = (selected.data(0, Qt.UserRole) or {}).get("id") if selected else None
        scroll = tree.verticalScrollBar().value()
        # Selecting the rebuilt item must not reload messages or clear input.
        with QtCore.QSignalBlocker(tree):
            self._load_chat_tree(select_id=selected_id, notify=False)
            iterator = QtWidgets.QTreeWidgetItemIterator(tree)
            while iterator.value() is not None:
                item = iterator.value()
                item.setExpanded((item.data(0, Qt.UserRole) or {}).get("id") in expanded)
                iterator += 1
            tree.verticalScrollBar().setValue(scroll)

    def _move_tree_session(self, session_id: int, folder_id: int, insert_index: int, item_type: str) -> None:
        if self._has_active_operation():
            self._set_status("Wait for the active run to finish before moving chats.", "#f6c343")
            self._select_chat_by_id(self.current_session_id or session_id)
            return
        session = self.store.get_session_by_id(session_id)
        folder = self.store.get_session_by_id(folder_id)
        if not session or not folder or folder.get("type") != "folder":
            self._load_chat_tree(select_id=self.current_session_id)
            return
        moved = None
        if item_type == "chat" and session.get("type") == "chat":
            moved = self.store.move_chat(session_id, folder_id, insert_index)
        elif item_type == "folder" and session.get("type") == "folder":
            moved = self.store.move_folder(session_id, folder_id, insert_index)
        if not moved:
            self._load_chat_tree(select_id=self.current_session_id)
            return
        moved_label = "Folder" if item_type == "folder" else "Chat"
        self._set_status(f"Moved {moved_label.lower()} '{moved.get('name', moved_label)}' to {folder.get('name', 'Folder')}.")
        QtCore.QTimer.singleShot(0, lambda sid=session_id: self._load_chat_tree(select_id=sid))

    def _select_chat_by_id(self, session_id: int) -> None:
        def walk(item: QtWidgets.QTreeWidgetItem) -> bool:
            data = item.data(0, QtCore.Qt.UserRole) or {}
            if data.get("id") == session_id:
                self.chat_tree.setCurrentItem(item)
                return True
            for i in range(item.childCount()):
                if walk(item.child(i)):
                    return True
            return False

        for i in range(self.chat_tree.topLevelItemCount()):
            if walk(self.chat_tree.topLevelItem(i)):
                return

    def _on_chat_selected(self) -> None:
        if self._building_tree:
            return
        if self._has_active_operation():
            if self.current_session_id:
                self._select_chat_by_id(self.current_session_id)
            self._set_status("Wait for the active run to finish before switching chats.", "#f6c343")
            return
        item = self.chat_tree.currentItem()
        if not item:
            return
        data = item.data(0, QtCore.Qt.UserRole) or {}
        if data.get("type") != "chat":
            return
        self._load_chat_messages(data["id"])

    def _load_chat_messages(self, session_id: int) -> None:
        self.current_session_id = session_id
        self.messages = self.store.get_messages(session_id)
        self._message_think.clear()
        self._message_think_active.clear()
        self._message_think_expanded.clear()
        self._clear_debug_entries()
        self._render_messages()
        session = self.store.get_session_by_id(session_id)
        if session:
            self._apply_session_defaults(session)
            self.current_system_prompt = session.get("system_prompt")
        else:
            self._update_model_status()
        self._bind_ai_conversation()

    def _chat_uses_non_default_config(self, session: Optional[Dict]) -> bool:
        if not session or session.get("type") != "chat":
            return False
        default_server = (self._config_default_server() or "").strip()
        default_model = (self._config_default_model() or "").strip()
        session_server = (session.get("last_server") or "").strip()
        session_model = (session.get("last_model") or "").strip()
        if default_server and session_server and session_server != default_server:
            return True
        if default_model and session_model and session_model != default_model:
            return True
        return False

    def _apply_session_defaults(self, session: Dict) -> None:
        """Apply stored server/model defaults to UI for a chat session."""
        if hasattr(self, "agent_mode_combo"):
            self.agent_mode_combo.blockSignals(True)
            self.agent_mode_combo.setCurrentIndex(self.agent_mode_combo.findData(normalize_mode(session.get("agent_mode"))))
            self.agent_mode_combo.blockSignals(False)
            self._update_agent_mode_hint()
        # Server
        last_server = session.get("last_server")
        if not last_server:
            last_server = self._config_default_server()
        if last_server:
            names = self.server_manager.list_server_names()
            if last_server in names:
                self.server_combo.blockSignals(True)
                self.server_combo.setCurrentText(last_server)
                self.server_combo.blockSignals(False)
                self.current_server = self.server_manager.get_server(last_server)
                if session.get("last_server") != last_server and self.current_session_id:
                    self.store.update_session_last_server(self.current_session_id, last_server)
        # Model
        server = self.current_server or self.server_manager.get_server(self.server_combo.currentText())
        # Only update model dropdown from cache, do not fetch
        models = get_available_models(server)
        if not models:
            models = [server.get("default_model") or "gpt-3.5-turbo"]
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItems(models)
        desired_model = session.get("last_model")
        if not desired_model:
            cfg_model = self._config_default_model()
            if cfg_model in models:
                desired_model = cfg_model
        if desired_model in models:
            self.model_combo.setCurrentText(desired_model)
        elif server.get("default_model") in models:
            self.model_combo.setCurrentText(server.get("default_model"))
        else:
            self.model_combo.setCurrentIndex(0)
        self.model_combo.blockSignals(False)
        if self.current_session_id:
            chosen = self.model_combo.currentText()
            if session.get("last_model") != chosen:
                self.store.update_session_last_model(self.current_session_id, chosen)
        # System prompt
        self.current_system_prompt = session.get("system_prompt")
        self._update_model_status()

    def _refresh_server_dropdown(self, select_name: Optional[str] = None) -> None:
        names = self.server_manager.list_server_names()
        self.server_combo.blockSignals(True)
        self.server_combo.clear()
        self.server_combo.addItems(names)
        desired = select_name
        if not desired and self.current_session_id:
            session = self.store.get_session_by_id(self.current_session_id)
            if session and session.get("last_server") in names:
                desired = session.get("last_server")
        if not desired:
            desired = self.server_manager.get_active_server_name()
        if not desired:
            cfg_default = self._config_default_server()
            if cfg_default in names:
                desired = cfg_default
        if desired and desired in names:
            self.server_combo.setCurrentText(desired)
        elif names:
            self.server_combo.setCurrentIndex(0)
        self.server_combo.blockSignals(False)
        current_name = self.server_combo.currentText()
        self.current_server = self.server_manager.get_server(current_name)
        if current_name:
            self.server_manager.set_active_server(current_name)
            if self.current_session_id:
                session = self.store.get_session_by_id(self.current_session_id) or {}
                if session.get("last_server") != current_name:
                    self.store.update_session_last_server(self.current_session_id, current_name)

    def _refresh_model_dropdown(self, initial: bool) -> None:
        server = self.current_server or {}
        models = get_available_models(server)
        if not models:
            models = [server.get("default_model") or "gpt-3.5-turbo"]
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItems(models)
        target = None
        if self.current_session_id:
            session = self.store.get_session_by_id(self.current_session_id)
            if session and session.get("last_model") in models:
                target = session.get("last_model")
        if not target:
            cfg_model = self._config_default_model()
            if cfg_model in models:
                target = cfg_model
        if not target:
            target = server.get("default_model") or models[0]
        if target in models:
            self.model_combo.setCurrentText(target)
        else:
            self.model_combo.setCurrentIndex(0)
        self.model_combo.blockSignals(False)
        if not initial:
            self.status_label.setText("Models refreshed.")
        self._update_model_status()

    def _refresh_models_from_server(self) -> None:
        if not self.current_server:
            QtWidgets.QMessageBox.warning(self, "No Server", "Please select a server to refresh models.")
            return
        models = fetch_and_cache_models(self.current_server)
        self._refresh_model_dropdown(initial=False)
        self.status_label.setText(f"Models refreshed from server. {len(models)} models cached.")

    def _on_server_selected(self) -> None:
        selected_name = self.server_combo.currentText()
        server = self.server_manager.get_server(selected_name)
        if not server:
            QtWidgets.QMessageBox.critical(self, "Server", "Selected server is unavailable.")
            return
        self.current_server = server
        self.server_manager.set_active_server(selected_name)
        if self.current_session_id:
            self.store.update_session_last_server(self.current_session_id, selected_name)
        self._refresh_model_dropdown(initial=False)
        if self.current_session_id:
            self._load_chat_tree(select_id=self.current_session_id)
        self.status_label.setText(f"Switched to server: {selected_name}")
        self._update_model_status()

    def _on_model_selected(self) -> None:
        """Persist chosen model for the current chat."""
        if self.current_session_id:
            self.store.update_session_last_model(self.current_session_id, self.model_combo.currentText())
            self._load_chat_tree(select_id=self.current_session_id)
        self._update_model_status()

    def _slash_command_anchor(self) -> QtCore.QPoint:
        cursor_rect = self.input_edit.cursorRect()
        return self.input_edit.mapToGlobal(cursor_rect.bottomLeft())

    def _ensure_quick_choice_overlay(self, title: str, placeholder: str, on_chosen) -> QuickChoiceOverlay:
        if self._quick_choice_overlay is not None:
            try:
                self._quick_choice_overlay.close()
            except Exception:
                pass
        overlay = QuickChoiceOverlay(parent=self, title=title, placeholder=placeholder)
        overlay.chosen.connect(on_chosen)
        overlay.finished.connect(lambda _result: setattr(self, "_quick_choice_overlay", None))
        self._quick_choice_overlay = overlay
        return overlay

    def _show_server_command_picker(self) -> None:
        names = self.server_manager.list_server_names()
        if not names:
            self._set_status("No AI servers configured.", theme_value("ai_chat_panel.status.warning", "#f6c343"))
            return
        overlay = self._ensure_quick_choice_overlay(
            "Quick Server",
            "Type to search servers...",
            self._apply_server_command_choice,
        )
        overlay.set_items(names)
        current = self.server_combo.currentText().strip()
        if current:
            overlay.search.setText(current)
        overlay.popup_at(self._slash_command_anchor())

    def _apply_server_command_choice(self, name: str) -> None:
        idx = self.server_combo.findText(name)
        if idx >= 0:
            self.server_combo.setCurrentIndex(idx)
        else:
            self.server_combo.setCurrentText(name)
        self._set_status(f"Switched to server: {name}", theme_value("ai_chat_panel.status.success", "#2ecc71"))
        self.focus_input()

    def _show_model_command_picker(self) -> None:
        models = [self.model_combo.itemText(i) for i in range(self.model_combo.count()) if self.model_combo.itemText(i)]
        if not models and self.current_server:
            models = get_available_models(self.current_server)
        if not models:
            self._set_status("No models available for the current server.", theme_value("ai_chat_panel.status.warning", "#f6c343"))
            return
        overlay = self._ensure_quick_choice_overlay(
            "Quick Model",
            "Type to search models...",
            self._apply_model_command_choice,
        )
        overlay.set_items(models)
        current = self.model_combo.currentText().strip()
        if current:
            overlay.search.setText(current)
        overlay.popup_at(self._slash_command_anchor())

    def _apply_model_command_choice(self, model_name: str) -> None:
        idx = self.model_combo.findText(model_name)
        if idx >= 0:
            self.model_combo.setCurrentIndex(idx)
        else:
            self.model_combo.setCurrentText(model_name)
        self._set_status(f"Model set to {model_name}", theme_value("ai_chat_panel.status.success", "#2ecc71"))
        self.focus_input()

    def _manage_servers(self) -> None:
        dialog = ServerConfigDialog(self, self.current_server, existing_names=self.server_manager.list_server_names())
        if dialog.exec() == QtWidgets.QDialog.Accepted and dialog.result:
            try:
                new_server = self.server_manager.add_or_update_server(dialog.result)
                self._refresh_server_dropdown(select_name=new_server["name"])
                self.current_server = new_server
                self._refresh_model_dropdown(initial=True)
                dialog.accept()  # Ensure dialog closes
            except ValueError as exc:
                QtWidgets.QMessageBox.critical(self, "Server Exists", str(exc))
                dialog.reject()
                return

    def _add_server(self) -> None:
        dialog = ServerConfigDialog(self, None, existing_names=self.server_manager.list_server_names())
        if dialog.exec() == QtWidgets.QDialog.Accepted and dialog.result:
            try:
                new_server = self.server_manager.add_or_update_server(dialog.result)
                # Fetch and cache models for the new server
                fetch_and_cache_models(new_server)
                self._refresh_server_dropdown(select_name=new_server["name"])
                self.current_server = new_server
                self._refresh_model_dropdown(initial=True)
                self.status_label.setText(f"Added server: {new_server['name']} (models cached)")
                dialog.accept()  # Ensure dialog closes
            except ValueError as exc:
                QtWidgets.QMessageBox.critical(self, "Server Exists", str(exc))
                dialog.reject()
                return

    def _ensure_active_chat(self) -> bool:
        if self.current_session_id:
            return True
        sessions = self.store.get_sessions()
        chat = next((sess for sess in sessions if sess.get("type") == "chat"), None)
        if not chat:
            chat = self.store._create_root_chat()  # type: ignore[attr-defined]
        if chat:
            self.current_session_id = chat["id"]
            self._load_chat_tree(select_id=chat["id"])
            return True
        return False

    def _cancel_active_operation(self) -> None:
        cancelled = False
        if self._api_worker:
            try:
                self._api_worker.request_cancel()
            except Exception:
                pass
            cancelled = True
            self._cancel_pending_send = True
            if self.messages and self.messages[-1][0] == "assistant":
                role, content = self.messages[-1]
                note = "[cancelled]"
                self.messages[-1] = (role, content + ("\n\n" if content else "") + note if content else note)
            self.send_btn.setEnabled(True)
        if self._condense_worker:
            try:
                self._condense_worker.request_cancel()
            except Exception:
                pass
            cancelled = True
            self._cancel_pending_condense = True
            if not self._summary_content:
                self._summary_content = "[condense cancelled]"
            self._condense_buffer = ""
            self._condense_think_state = {"in_think": False, "pending": "", "visible": ""}
            self.condense_btn.setEnabled(True)
        if self._title_worker:
            try:
                self._title_worker.request_cancel()
            except Exception:
                pass
            cancelled = True
            self._title_target_session_id = None
        if cancelled:
            self._render_messages()
            self._set_status("Cancelled.", "#2ecc71")
        self._update_stop_button()
        if self._agent_tool_worker:
            self._stop_agent_worker("Cancelled.")

    def _stop_agent_worker(self, status: str) -> None:
        worker = self._agent_tool_worker
        if not worker:
            return
        try:
            worker.request_cancel()
        except Exception:
            pass
        try:
            worker.wait(2000)
        except Exception:
            pass
        self._agent_tool_worker = None
        self._agent_placeholder_index = None
        try:
            self.send_btn.setEnabled(True)
        except Exception:
            pass
        if status:
            self._set_status(status, "#2ecc71")
        self._update_stop_button()

    def _send_message(self) -> None:
        content = self.input_edit.toPlainText().strip()
        self.input_edit.clear()
        self._start_send(content)

    def send_text_message(self, text: str) -> None:
        """Send arbitrary text as the next user message in the active chat."""
        content = (text or "").strip()
        if not content:
            return
        if not self.current_session_id and not self._ensure_active_chat():
            return
        self._start_send(content)

    def focus_input(self) -> None:
        if hasattr(self, "input_edit"):
            self.input_edit.setFocus(QtCore.Qt.FocusReason.ShortcutFocusReason)

    def send_action_message(self, action: str, prompt: str, text: str) -> None:
        """Send a structured action message into the chat."""
        content = f"[{action}] {prompt}\n\n{text}"
        extra_system = f"AI Action: {action}\nInstruction: {prompt}"
        self._start_send(content, extra_system=extra_system)

    def _condense_chat(self) -> None:
        """Send the full chat history through the condense prompt."""
        if self._condense_worker:
            return
        if not self.current_server:
            QtWidgets.QMessageBox.critical(self, "Server", "Please configure a server before condensing.")
            return
        if not self._ensure_active_chat():
            QtWidgets.QMessageBox.critical(self, "Chat", "Could not find or create a chat.")
            return
        if not self.messages:
            QtWidgets.QMessageBox.information(self, "Condense", "No messages to condense yet.")
            return
        # Refresh prompt at use-time so edits take effect
        self.condense_prompt = self._load_condense_prompt()
        history_source = self.messages
        if self.current_session_id:
            try:
                history_source = self.store.get_messages(self.current_session_id)
            except Exception:
                history_source = self.messages
        history_text = "\n\n".join(
            f"{role.upper()}: {content}"
            for role, content in history_source
            if role in {"user", "assistant"}
        )
        blocks = [{"role": "system", "content": self.condense_prompt}, {"role": "user", "content": history_text}]
        self._condense_buffer = ""
        self._summary_content = None
        self._condense_think_state = {"in_think": False, "pending": "", "visible": ""}
        self._render_messages()
        try:
            self._condense_worker = ApiWorker(self.current_server, blocks, self.model_combo.currentText(), stream=True)
            self._condense_worker.chunk.connect(self._handle_condense_chunk)
            self._condense_worker.finished.connect(self._handle_condense_finished)
            self._condense_worker.failed.connect(self._handle_condense_error)
            self._condense_worker.start()
            self._set_status(
                "Condensing chat…",
                theme_value("ai_chat_panel.status.warning", "#f6c343"),
            )
            self.condense_btn.setEnabled(False)
            self._update_stop_button()
        except Exception as exc:
            if self._condense_worker is not None:
                self._condense_worker.deleteLater()
            self._condense_worker = None
            QtWidgets.QMessageBox.critical(self, "Condense", str(exc))

    def _start_send(self, content: str, extra_system: Optional[str] = None) -> None:
        if self._has_active_operation():
            self._set_status("Wait for the active run to finish before sending another prompt.", "#f6c343")
            return
        content = (content or "").strip()
        if not content:
            return
        self._last_user_prompt = content
        self._record_chat_history(content)
        _log_ai_chat(f"[AIChat]: prompt: {content}")
        if not self.current_server:
            QtWidgets.QMessageBox.critical(self, "Server", "Please configure a server before sending.")
            return
        if not self._ensure_active_chat():
            QtWidgets.QMessageBox.critical(self, "Chat", "Could not find or create a chat.")
            return
        if self._selected_agent_mode() != "chat" and not self._should_use_agent_tools():
            self._set_status("Agent mode unavailable. Enable agents in Preferences → Agents and open a vault or folder.", "#f6c343")
            return
        try:
            context_prompt, vision_images, ocr_context_prompt = self._build_context_payload(content)
        except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
            QtWidgets.QMessageBox.critical(self, "Context unavailable", str(exc))
            return
        if self._should_use_agent_tools():
            self._start_agent_send(
                content, extra_system=extra_system, record_user=True,
                context_prompt=context_prompt, vision_images=vision_images,
                ocr_context_prompt=ocr_context_prompt,
            )
            return
        self.messages.append(("user", content))
        if self.current_session_id:
            self.store.save_message(self.current_session_id, "user", content)
        self.messages.append(("assistant", ""))
        assistant_index = len(self.messages) - 1
        self._stream_think_state[assistant_index] = {
            "in_think": False,
            "pending": "",
            "visible": "",
            "think": "",
        }
        self._render_messages()
        try:
            blocks = [
                {"role": role, "content": text}
                for role, text in self.messages[:-1]
                if role in {"user", "assistant"}
            ]
            merged_systems: List[str] = []
            if context_prompt:
                merged_systems.append(context_prompt)
            if self.current_system_prompt:
                merged_systems.append(self.current_system_prompt)
            if extra_system:
                merged_systems.append(extra_system)
            if merged_systems:
                blocks.insert(0, {"role": "system", "content": "\n\n".join(merged_systems)})
                _log_ai_chat(f"[system prompt] sending {len(merged_systems)} system block(s); primary:\n{merged_systems[-1]}")
            ocr_blocks = None
            if vision_images and ocr_context_prompt:
                ocr_systems = [block for block in (ocr_context_prompt, self.current_system_prompt, extra_system) if block]
                ocr_blocks = [dict(block) for block in blocks]
                ocr_blocks[0] = {"role": "system", "content": "\n\n".join(ocr_systems)}
            if getattr(self, "debug_checkbox", None) and self.debug_checkbox.isChecked():
                try:
                    debug_payload = json.dumps(blocks, ensure_ascii=False, indent=2)
                except Exception:
                    debug_payload = str(blocks)
                anchor_index = len(self.messages) - 2 if len(self.messages) >= 2 else None
                self._append_debug_message(f"LLM request:\n{debug_payload}", anchor_index=anchor_index)
            self._api_worker = ApiWorker(
                self.current_server, blocks, self.model_combo.currentText(), stream=True,
                vision_images=vision_images, ocr_fallback_messages=ocr_blocks,
            )
            self._api_worker.chunk.connect(lambda chunk, idx=assistant_index: self._handle_chunk(idx, chunk))
            self._api_worker.visionFallback.connect(self._show_vision_fallback_notice)
            self._api_worker.finished.connect(lambda full, idx=assistant_index: self._handle_finished(idx, full))
            self._api_worker.failed.connect(self._handle_error)
            self._api_worker.start()
            self.send_btn.setEnabled(False)
            self._set_status(
                "Waiting for response…",
                theme_value("ai_chat_panel.status.warning", "#f6c343"),
            )
            self._update_stop_button()
        except Exception as exc:
            self.messages.pop()  # remove assistant placeholder
            QtWidgets.QMessageBox.critical(self, "Send failed", str(exc))
            self._render_messages()

    def _should_use_agent_tools(self) -> bool:
        try:
            self._agent_tools_enabled = config.load_global_enable_ai_agents()
        except Exception:
            pass
        if not self._agent_tools_enabled or self._selected_agent_mode() == "chat":
            return False
        if not self._api_client:
            return False
        return True

    def _selected_agent_mode(self) -> str:
        combo = getattr(self, "agent_mode_combo", None)
        return normalize_mode(combo.currentData() if combo is not None else "chat")

    def _on_agent_mode_changed(self, _index) -> None:
        mode = self._selected_agent_mode()
        if self._ensure_active_chat():
            self.agent_mode_combo.blockSignals(True)
            self.agent_mode_combo.setCurrentIndex(self.agent_mode_combo.findData(mode))
            self.agent_mode_combo.blockSignals(False)
            self.store.update_session_agent_mode(self.current_session_id, mode)
        self._update_agent_mode_hint()

    def _update_agent_mode_hint(self) -> None:
        mode = self._selected_agent_mode()
        descriptions = {
            "chat": "Attached context only · No tools",
            "research": "Search and read · No changes",
            "create": "Search, create and edit · Can change files",
        }
        text = descriptions[mode]
        if mode != "chat" and not config.load_global_enable_ai_agents():
            text = "Enable agents in Preferences → Agents to use this mode"
        self.agent_mode_hint.setText(text)
        self.agent_mode_combo.setToolTip(text)

    def _append_assistant_message(self, text: str) -> None:
        self.messages.append(("assistant", text))
        if self.current_session_id:
            self.store.save_message(self.current_session_id, "assistant", text)
        self._render_messages()

    def _append_debug_message(self, text: str, *, anchor_index: Optional[int] = None) -> None:
        if not getattr(self, "debug_checkbox", None):
            return
        try:
            if not self.debug_checkbox.isChecked():
                return
        except Exception:
            return
        self._append_debug_entry("Debug", text, open_state=True, anchor_index=anchor_index)

    def _append_debug_entry(
        self,
        title: str,
        content: str,
        *,
        open_state: bool = False,
        anchor_index: Optional[int] = None,
    ) -> int:
        if anchor_index is None:
            anchor_index = len(self.messages) - 1 if self.messages else -1
        entry_id = len(self._debug_entries)
        entry = {
            "id": entry_id,
            "title": title or "Debug",
            "content": content or "",
            "open": bool(open_state),
            "anchor_index": anchor_index,
        }
        self._debug_entries.append(entry)
        self._render_messages()
        return entry_id

    def _update_debug_entry(self, entry_id: int, content: str, *, open_state: Optional[bool] = None) -> None:
        if entry_id is None or entry_id < 0 or entry_id >= len(self._debug_entries):
            return
        entry = self._debug_entries[entry_id]
        entry["content"] = content or ""
        if open_state is not None:
            entry["open"] = bool(open_state)
        self._render_messages()

    def _close_debug_entry(self, entry_id: int) -> None:
        self._update_debug_entry(entry_id, self._debug_entries[entry_id]["content"], open_state=False)

    def _clear_debug_entries(self) -> None:
        self._debug_entries = []
        self._active_think_debug = {}
        self._active_tool_debug = None

    def _start_agent_send(
        self, content: str, extra_system: Optional[str], record_user: bool,
        context_prompt: Optional[str] = None,
        vision_images: Optional[list[str]] = None,
        ocr_context_prompt: Optional[str] = None,
    ) -> None:
        if not self._should_use_agent_tools():
            self._set_status("Select Research or Create / Edit to use agent tools.", "#f6c343")
            return
        content = (content or "").strip()
        if not content:
            return
        if self._agent_tool_worker:
            self._set_status("Agent tools already running…", "#f6c343")
            return
        if not self._api_client:
            QtWidgets.QMessageBox.critical(self, "Agent Tools", "No vault API client available.")
            return
        if not self.vault_root:
            QtWidgets.QMessageBox.critical(self, "Agent Tools", "Open a vault before running Agent tools.")
            return

        history = list(self.messages)
        if not record_user:
            for index in range(len(history) - 1, -1, -1):
                if history[index] == ("user", content):
                    history = history[:index]
                    break

        api_base = str(self._api_client.base_url) if getattr(self._api_client, "base_url", None) else ""
        vault_key = build_vault_key(api_base, self.vault_root)
        if not config.is_agent_tool_approved(vault_key):
            if record_user:
                self.messages.append(("user", content))
                if self.current_session_id:
                    self.store.save_message(self.current_session_id, "user", content)
                approve_msg = (
                    "Agent tools are disabled for this vault. "
                    "<a href='action:agent-approve:accept'>Approve</a> to allow tool use."
                )
                self._append_assistant_message(approve_msg)
            self._pending_agent_prompt = content
            return

        if record_user:
            self.messages.append(("user", content))
            if self.current_session_id:
                self.store.save_message(self.current_session_id, "user", content)

        self.messages.append(("assistant", "Running agent tools..."))
        self._agent_placeholder_index = len(self.messages) - 1
        self._agent_progress_lines = []
        self._render_messages()

        if context_prompt is None:
            try:
                context_prompt, vision_images, ocr_context_prompt = self._build_context_payload(content)
            except (httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
                self._handle_agent_failed(f"Context unavailable: {exc}")
                return
        merged_systems: List[str] = [DEFAULT_AGENT_SYSTEM_PROMPT]
        if context_prompt:
            merged_systems.append(context_prompt)
        if self.current_system_prompt:
            merged_systems.append(self.current_system_prompt)
        if extra_system:
            merged_systems.append(extra_system)
        system_prompt = "\n\n".join([block for block in merged_systems if block])
        ocr_system_prompt = None
        if vision_images and ocr_context_prompt:
            ocr_system_prompt = "\n\n".join(
                block for block in (DEFAULT_AGENT_SYSTEM_PROMPT, ocr_context_prompt, self.current_system_prompt, extra_system)
                if block
            )

        config_obj = AgentLoopConfig(
            server_config=self.current_server,
            model=self.model_combo.currentText(),
            system_prompt=system_prompt,
            mode=self._selected_agent_mode(),
        )
        self._agent_tool_worker = AgentToolChatWorker(
            config=config_obj,
            client=self._api_client,
            user_prompt=content,
            vision_images=vision_images,
            ocr_fallback_system_prompt=ocr_system_prompt,
            history=history,
            context={
                "current_path": self.current_page_path or "",
                "chat_page_path": self._current_chat_path or "",
                "current_editor_path": self._current_editor_path or "",
                "chat_scope": "chat",
                "vault_root_name": Path(self.vault_root).name if self.vault_root else "",
                "last_read_path": self._last_agent_read_path or "",
                "debug": bool(getattr(self, "debug_checkbox", None) and self.debug_checkbox.isChecked()),
            },
        )
        self._agent_tool_worker.toolMessage.connect(self._handle_agent_tool_message)
        self._agent_tool_worker.visionFallback.connect(self._show_vision_fallback_notice)
        self._agent_tool_worker.finalMessage.connect(self._handle_agent_final)
        self._agent_tool_worker.failed.connect(self._handle_agent_failed)
        self._agent_tool_worker.start()
        self.send_btn.setEnabled(False)
        self._set_status("Waiting for agent response…", "#f6c343")
        self._update_stop_button()

    def _show_vision_fallback_notice(self) -> None:
        self._append_app_message("This model could not accept the attached image; using OCR text instead.")

    def _update_agent_progress(self, line: str) -> None:
        if not line:
            return
        self._agent_progress_lines.append(line)
        if self._agent_placeholder_index is not None and 0 <= self._agent_placeholder_index < len(self.messages):
            role, _ = self.messages[self._agent_placeholder_index]
            preview = "\n".join(self._agent_progress_lines[-20:])
            self.messages[self._agent_placeholder_index] = (role, f"Running agent tools...\n\n{preview}")
            self._render_messages()

    def _handle_agent_tool_message(self, text: str) -> None:
        if not text:
            return
        if text.startswith((
            "Tool result: vault.write status=ok",
            "Tool result: vault.create_child status=ok",
        )) and "path=" in text:
            try:
                path_part = text.split("path=", 1)[1]
                path = path_part.split()[0].strip()
                if path:
                    self.pageWritten.emit(path)
            except Exception:
                pass
        if "Tool result: vault.read status=ok" in text and "path=" in text:
            try:
                path_part = text.split("path=", 1)[1]
                path = path_part.split()[0].strip()
                if path:
                    self._last_agent_read_path = path
            except Exception:
                pass
        debug_enabled = bool(getattr(self, "debug_checkbox", None) and self.debug_checkbox.isChecked())
        if text.startswith("Agent activity:"):
            self._update_agent_progress(text.split("Agent activity:", 1)[-1].strip())
            return
        if debug_enabled:
            anchor_index = (self._agent_placeholder_index - 1) if self._agent_placeholder_index is not None else None
            if text.startswith("Guard:"):
                self._append_debug_entry("Guard", text, open_state=False, anchor_index=anchor_index)
                return
            if text.startswith("Tool call:"):
                title = "Executing tool"
                parts = text.split("Tool call:", 1)[-1].strip()
                if parts:
                    title = f"Executing {parts.split()[0]}"
                self._active_tool_debug = self._append_debug_entry(
                    title,
                    text,
                    open_state=True,
                    anchor_index=anchor_index,
                )
                return
            if text.startswith("Tool result:"):
                if self._active_tool_debug is not None:
                    entry_id = self._active_tool_debug
                    content = str(self._debug_entries[entry_id].get("content", ""))
                    combined = f"{content}\n{text}" if content else text
                    self._update_debug_entry(entry_id, combined, open_state=False)
                    self._active_tool_debug = None
                    return
                self._append_debug_entry("Tool result", text, open_state=False, anchor_index=anchor_index)
                return
            if text.startswith("Thinking:"):
                think_text = text.split("Thinking:", 1)[-1].strip()
                self._append_debug_entry(
                    "Thinking...",
                    think_text or "Thinking...",
                    open_state=False,
                    anchor_index=anchor_index,
                )
                return
        if text.startswith("Tool result:"):
            if " status=error" in text:
                tool_name = text.split("Tool result:", 1)[-1].strip().split()[0]
                message = text.split(" message=", 1)[-1].split(" details=", 1)[0].strip()
                suffix = f" — {message[:120]}" if message and message != text else ""
                self._update_agent_progress(f"[Agent: {tool_name} failed{suffix}]")
            return
        if text.startswith(("Tool call:", "Guard:", "Thinking:")):
            return
        compact = " ".join(text.split())
        if compact:
            self._update_agent_progress(f"[Agent: {compact[:140]}]")

    def _handle_agent_final(self, text: str) -> None:
        final_text = text or ""
        debug_enabled = bool(getattr(self, "debug_checkbox", None) and self.debug_checkbox.isChecked())
        if not debug_enabled and final_text.lstrip().startswith(("Tool call:", "Tool result:")):
            final_text = "[Agent: unable to parse the tool operation response.]"
        if self._agent_placeholder_index is not None and 0 <= self._agent_placeholder_index < len(self.messages):
            self.messages[self._agent_placeholder_index] = ("assistant", final_text)
            if self.current_session_id:
                self.store.save_message(self.current_session_id, "assistant", final_text)
        else:
            self._append_assistant_message(final_text)
        self._agent_placeholder_index = None
        self._agent_progress_lines = []
        self._agent_tool_worker = None
        self.send_btn.setEnabled(True)
        self._set_status("Response received.", "#2ecc71")
        self._render_messages()
        self._update_stop_button()

    def _handle_agent_failed(self, err: str) -> None:
        msg = f"[error] {err}"
        if self._agent_placeholder_index is not None and 0 <= self._agent_placeholder_index < len(self.messages):
            self.messages[self._agent_placeholder_index] = ("assistant", msg)
            if self.current_session_id:
                self.store.save_message(self.current_session_id, "assistant", msg)
        else:
            self._append_assistant_message(msg)
        self._agent_placeholder_index = None
        self._agent_progress_lines = []
        self._agent_tool_worker = None
        self.send_btn.setEnabled(True)
        self._set_status(f"API error: {err}")
        self._notify_status_bar_connection_error(err)
        self._render_messages()
        self._update_stop_button()

    def _approve_agent_tools(self) -> None:
        if not self._api_client or not self.vault_root:
            return
        api_base = str(self._api_client.base_url) if getattr(self._api_client, "base_url", None) else ""
        vault_key = build_vault_key(api_base, self.vault_root)
        config.approve_agent_tool_for_vault(vault_key)
        self._append_assistant_message("Agent tools approved for this vault.")
        if self._pending_agent_prompt:
            pending = self._pending_agent_prompt
            self._pending_agent_prompt = None
            self._start_agent_send(pending, extra_system=None, record_user=False)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        try:
            self._cancel_active_operation()
        except Exception:
            pass
        super().closeEvent(event)

    def _handle_chunk(self, idx: int, chunk: str) -> None:
        if self._cancel_pending_send:
            return
        self._pending_stream_chunks.setdefault(idx, []).append(chunk)
        if not self._stream_flush_timer.isActive():
            self._stream_flush_timer.start()

    def _handle_finished(self, idx: int, full: str) -> None:
        if self._cancel_pending_send:
            self._cancel_pending_send = False
            self._stream_think_state.pop(idx, None)
            self._message_think_active.discard(idx)
            self._api_worker.deleteLater()
            self._api_worker = None
            self._update_stop_button()
            return
        pending = self._pending_stream_chunks.pop(idx, [])
        if pending:
            self._apply_stream_think_chunk(idx, "".join(pending))
        state = self._stream_think_state.pop(idx, None)
        fallback = ""
        if state:
            fallback = str(state.get("visible", ""))
        clean_full = self._strip_think_blocks(full or fallback)
        if getattr(self, "debug_checkbox", None) and self.debug_checkbox.isChecked():
            anchor_index = idx - 1
            self._append_debug_message(f"LLM response:\n{clean_full}", anchor_index=anchor_index)
        think_text = ""
        if state:
            think_text = str(state.get("think", ""))
        if not think_text and full:
            think_text = self._extract_think_blocks(full)
        if think_text:
            self._message_think[idx] = think_text
        else:
            self._message_think.pop(idx, None)
        self._message_think_active.discard(idx)
        if getattr(self, "debug_checkbox", None) and self.debug_checkbox.isChecked():
            active_id = self._active_think_debug.pop(idx, None)
            if active_id is not None:
                self._close_debug_entry(active_id)
            if think_text:
                anchor_index = idx - 1
                self._append_debug_entry(
                    "Thinking...",
                    think_text,
                    open_state=False,
                    anchor_index=anchor_index,
                )
        if 0 <= idx < len(self.messages):
            role, _ = self.messages[idx]
            self.messages[idx] = (role, clean_full)
            if self.current_session_id:
                self.store.save_message(self.current_session_id, "assistant", clean_full)
                self.store.update_session_last_model(self.current_session_id, self.model_combo.currentText())
                self.store.update_session_last_server(self.current_session_id, self.current_server.get("name", ""))
                self._maybe_auto_title_chat()
        self._render_messages()
        self._set_status(
            "Response received.",
            theme_value("ai_chat_panel.status.success", "#2ecc71"),
        )
        try:
            if clean_full:
                QtWidgets.QApplication.clipboard().setText(self._sanitize_for_clipboard(clean_full))
                self.responseCopied.emit("Last chat response copied to buffer.")
        except Exception:
            pass
        self._update_model_status()
        self.send_btn.setEnabled(True)
        self._api_worker.deleteLater()
        self._api_worker = None
        self._update_stop_button()
        _log_llm_response(f"[AIChat][stream complete] response_len={len(full)}")

    def _maybe_auto_title_chat(self) -> None:
        if not self.current_session_id:
            return
        if not self.store.can_auto_title(self.current_session_id):
            return
        assistant_count = sum(1 for role, _ in self.messages if role == "assistant")
        if assistant_count != 1:
            return
        user_msgs = [text.strip() for role, text in self.messages if role == "user" and text.strip()]
        assistant_msgs = [text.strip() for role, text in self.messages if role == "assistant" and text.strip()]
        if not user_msgs or not assistant_msgs:
            return
        prompt = (user_msgs[-1] + " " + assistant_msgs[-1]).strip()
        title = self._summarize_chat_title(prompt)
        if not title:
            return
        self.store.rename_session(self.current_session_id, title, manual=False)
        self._load_chat_tree(select_id=self.current_session_id)

    def _summarize_chat_title(self, text: str) -> Optional[str]:
        text = (text or "").strip()
        if not text:
            return None
        words = [w.strip(".,:;!?()[]{}\"'") for w in text.split()]
        words = [w for w in words if w]
        if not words:
            return None
        clipped = words[:6]
        title = " ".join(clipped)
        return title[:72]

    def _summary_server_and_model(self, session: Optional[Dict] = None) -> Optional[tuple[dict, str]]:
        del session  # Operations intentionally do not inherit a chat session's model.
        return resolve_operations_server_and_model(self.server_manager)

    def _normalize_generated_chat_title(self, text: str) -> Optional[str]:
        cleaned = self._strip_think_blocks(text or "")
        cleaned = cleaned.replace("\r", " ").strip()
        if not cleaned:
            return None
        cleaned = cleaned.splitlines()[0].strip()
        cleaned = cleaned.strip(" \t\"'`")
        cleaned = re.sub(r"\s+", " ", cleaned)
        cleaned = cleaned.rstrip(".,:;!?")
        words = [word for word in cleaned.split(" ") if word]
        if not words:
            return None
        if len(words) > 6:
            cleaned = " ".join(words[:6])
        return cleaned[:72] or None

    def _build_chat_summary_request_messages(self, chat_messages: List[Tuple[str, str]]) -> List[dict]:
        rows = [(role, (text or "").strip()) for role, text in chat_messages if role in {"user", "assistant"} and (text or "").strip()]
        if not rows:
            return []
        recent_count = min(8, len(rows))
        earlier_rows = rows[:-recent_count]
        recent_rows = rows[-recent_count:]
        sections: List[str] = []
        if earlier_rows:
            earlier_lines = [f"{role.title()}: {text}" for role, text in earlier_rows]
            sections.append("Earlier chat messages:\n" + "\n".join(earlier_lines))
        recent_lines = [f"{role.title()}: {text}" for role, text in recent_rows]
        sections.append("Latest chat messages to weight most heavily:\n" + "\n".join(recent_lines))
        return [
            {"role": "system", "content": CHAT_SUMMARY_TITLE_PROMPT},
            {"role": "user", "content": "\n\n".join(sections)},
        ]

    def _request_chat_summary_title(self, data: Dict) -> None:
        if self._has_active_operation():
            self._set_status("Wait for the active run to finish before renaming chats.", "#f6c343")
            return
        session_id = data.get("id")
        if not isinstance(session_id, int):
            return
        session = self.store.get_session_by_id(session_id)
        if not session or session.get("type") != "chat":
            return
        chat_messages = self.store.get_messages(session_id)
        request_messages = self._build_chat_summary_request_messages(chat_messages)
        if not request_messages:
            self._set_status("Add some chat messages before generating a summary.", "#f6c343")
            return
        server_model = self._summary_server_and_model(session)
        if not server_model:
            self._set_status("Configure an AI server and operations model before generating a summary.", "#f6c343")
            return
        server, model = server_model
        self._title_target_session_id = session_id
        self._title_worker = ApiWorker(server, request_messages, model, stream=False)
        self._title_worker.finished.connect(self._handle_chat_summary_title_finished)
        self._title_worker.failed.connect(self._handle_chat_summary_title_failed)
        self._title_worker.start()
        self._set_status(
            "Generating chat summary...",
            theme_value("ai_chat_panel.status.warning", "#f6c343"),
        )
        self._update_stop_button()

    def _handle_chat_summary_title_finished(self, text: str) -> None:
        session_id = self._title_target_session_id
        try:
            self._title_worker.deleteLater()
        except Exception:
            pass
        self._title_worker = None
        self._title_target_session_id = None
        title = self._normalize_generated_chat_title(text)
        if not session_id or not title:
            self._set_status("Unable to generate a chat summary title.", "#f6c343")
            self._update_stop_button()
            return
        self.store.rename_session(session_id, title, manual=False)
        select_id = self.current_session_id or session_id
        self._load_chat_tree(select_id=select_id)
        self._set_status(
            f"Renamed chat to '{title}'.",
            theme_value("ai_chat_panel.status.success", "#2ecc71"),
        )
        self._update_stop_button()

    def _handle_chat_summary_title_failed(self, err: str) -> None:
        try:
            self._title_worker.deleteLater()
        except Exception:
            pass
        self._title_worker = None
        self._title_target_session_id = None
        if err == "Cancelled":
            self._set_status("Cancelled.", theme_value("ai_chat_panel.status.success", "#2ecc71"))
        else:
            self._set_status(f"Chat summary failed: {err}")
            self._notify_status_bar_connection_error(err)
        self._update_stop_button()

    def _handle_condense_chunk(self, chunk: str) -> None:
        if self._cancel_pending_condense:
            return
        self._apply_condense_think_chunk(chunk)
        if not self._condense_flush_timer.isActive():
            self._condense_flush_timer.start()

    def _handle_condense_finished(self, full: str) -> None:
        if self._cancel_pending_condense:
            self._cancel_pending_condense = False
            self._condense_worker.deleteLater()
            self._condense_worker = None
            self._condense_think_state = {"in_think": False, "pending": "", "visible": ""}
            self._update_stop_button()
            return
        fallback = str(self._condense_think_state.get("visible", ""))
        clean_full = self._strip_think_blocks(full or fallback)
        self._summary_content = clean_full or self._strip_think_blocks(self._condense_buffer)
        self._condense_buffer = ""
        self._condense_worker.deleteLater()
        self._condense_worker = None
        self._condense_think_state = {"in_think": False, "pending": "", "visible": ""}
        self.condense_btn.setEnabled(True)
        self._render_messages()
        self._set_status(
            "Condensed chat ready.",
            theme_value("ai_chat_panel.status.success", "#2ecc71"),
        )
        self._update_stop_button()

    def _handle_condense_error(self, err: str) -> None:
        self._condense_buffer = ""
        if err != "Cancelled":
            self._summary_content = None
        self._condense_worker.deleteLater()
        self._condense_worker = None
        self._cancel_pending_condense = False
        self._condense_think_state = {"in_think": False, "pending": "", "visible": ""}
        self.condense_btn.setEnabled(True)
        self._render_messages()
        if err == "Cancelled":
            self._set_status(
                "Condense cancelled.",
                theme_value("ai_chat_panel.status.success", "#2ecc71"),
            )
        else:
            self._set_status(f"Condense failed: {err}")
            self._notify_status_bar_connection_error(err)
        self._update_stop_button()

    @staticmethod
    def _is_connection_error(err: str) -> bool:
        text = (err or "").lower()
        triggers = [
            "connect",
            "connection",
            "timed out",
            "timeout",
            "name or service not known",
            "nodename nor servname",
            "temporary failure",
            "network is unreachable",
            "failed to establish a new connection",
            "connection refused",
            "max retries",
            "errno 111",
            "errno 110",
            "errno 113",
        ]
        return any(token in text for token in triggers)

    def _notify_status_bar_connection_error(self, err: str) -> None:
        if not self._is_connection_error(err):
            return
        try:
            window = self.window()
            if window and hasattr(window, "statusBar"):
                window.statusBar().showMessage("AI connection failed.", 5000)
        except Exception:
            pass

    def _flush_pending_stream_chunks(self) -> None:
        if self._cancel_pending_send:
            self._pending_stream_chunks.clear()
            return
        updated = False
        for idx, chunks in list(self._pending_stream_chunks.items()):
            if not chunks:
                continue
            if 0 <= idx < len(self.messages):
                role, existing = self.messages[idx]
                chunk_text = "".join(chunks)
                if role == "assistant":
                    self._apply_stream_think_chunk(idx, chunk_text)
                    if getattr(self, "debug_checkbox", None) and self.debug_checkbox.isChecked():
                        state = self._stream_think_state.get(idx)
                        if state:
                            think_text = str(state.get("think") or "")
                            in_think = bool(state.get("in_think"))
                            active_id = self._active_think_debug.get(idx)
                            if think_text or in_think:
                                title = "Thinking..."
                                content = think_text if think_text else "Thinking..."
                                if active_id is None:
                                    anchor_index = idx - 1
                                    self._active_think_debug[idx] = self._append_debug_entry(
                                        title,
                                        content,
                                        open_state=True,
                                        anchor_index=anchor_index,
                                    )
                                else:
                                    self._update_debug_entry(active_id, content, open_state=True)
                            elif active_id is not None:
                                self._close_debug_entry(active_id)
                                self._active_think_debug.pop(idx, None)
                    updated = True
                else:
                    self.messages[idx] = (role, existing + chunk_text)
                    updated = True
            self._pending_stream_chunks[idx] = []
        if updated:
            self._render_messages()

    def _flush_condense_buffer(self) -> None:
        if self._cancel_pending_condense:
            self._condense_buffer = ""
            return
        if self._condense_buffer:
            self._render_messages()

    def _handle_error(self, err: str) -> None:
        self._message_think_active.clear()
        if self.messages and self.messages[-1][0] == "assistant" and not self.messages[-1][1]:
            self.messages[-1] = ("assistant", f"[error] {err}")
        self._render_messages()
        if err == "Cancelled":
            self._set_status(
                "Cancelled.",
                theme_value("ai_chat_panel.status.success", "#2ecc71"),
            )
        else:
            self._set_status(f"API error: {err}")
            self._notify_status_bar_connection_error(err)
        self.send_btn.setEnabled(True)
        self._api_worker.deleteLater()
        self._api_worker = None
        self._cancel_pending_send = False
        self._update_model_status()
        self._update_stop_button()

    def _show_reset_warning(self) -> None:
        """Insert a warning message before resetting chat history."""
        warning = (
            "Warning! Resetting chat history will wipe this chat. "
            "<a href='action:reset_chat:accept'>Accept</a>"
        )
        self.messages.append(("assistant", warning))
        self._render_messages()
        self.chat_view.ensureCursorVisible()

    def _delete_message(self, msg_id: str) -> None:
        role, content = self._message_map.get(msg_id, ("", ""))
        if not content or self.current_session_id is None:
            return
        try:
            self.store.delete_message(self.current_session_id, role, content)
        except Exception:
            pass
        try:
            idx = int(msg_id.split("-")[-1])
            if 0 <= idx < len(self.messages):
                self.messages.pop(idx)
                self._shift_think_indices(idx)
        except Exception:
            self.messages = [m for m in self.messages if not (m[0] == role and m[1] == content)]
        self._render_messages()

    def _shift_think_indices(self, removed_idx: int) -> None:
        if self._message_think:
            self._message_think = {
                (idx - 1 if idx > removed_idx else idx): text
                for idx, text in self._message_think.items()
                if idx != removed_idx
            }
        if self._message_think_active:
            self._message_think_active = {
                idx - 1 if idx > removed_idx else idx
                for idx in self._message_think_active
                if idx != removed_idx
            }
        if self._message_think_expanded:
            self._message_think_expanded = {
                idx - 1 if idx > removed_idx else idx
                for idx in self._message_think_expanded
                if idx != removed_idx
            }
        if self._stream_think_state:
            self._stream_think_state = {
                (idx - 1 if idx > removed_idx else idx): state
                for idx, state in self._stream_think_state.items()
                if idx != removed_idx
            }

    def _current_folder_path(self) -> str:
        if self.current_page_path:
            path_obj = Path(self.current_page_path.lstrip("/"))
            return "/" + path_obj.parent.as_posix()
        session = self.store.get_session_by_id(self.current_session_id or -1) if self.current_session_id else None
        if session:
            return session.get("path", "/")
        return "/"

    def _go_to_page_for_chat(self, data: Dict) -> None:
        """Emit signal to focus the editor on the page associated with this chat."""
        path = data.get("path") or self._current_chat_path
        if path:
            self.chatNavigateRequested.emit(path)

    def _chat_has_contents(self, session_id: int) -> bool:
        try:
            messages = self.store.get_messages(session_id)
        except Exception:
            return True
        for role, content in messages:
            if role not in {"user", "assistant"}:
                continue
            if (content or "").strip():
                return True
        return False

    def _prepare_chat_delete_focus_state(self, deleting_current: bool) -> None:
        if not deleting_current:
            return
        self._clear_loaded_chat_state()
        try:
            self.chat_tree.clearSelection()
        except Exception:
            pass
        try:
            self.setFocus(QtCore.Qt.OtherFocusReason)
        except Exception:
            pass
        try:
            self.chat_view.clearFocus()
        except Exception:
            pass
        try:
            self.input_edit.clearFocus()
        except Exception:
            pass

    def _delete_chat_session(self, data: Dict) -> None:
        if self._has_active_operation():
            self._set_status("Wait for the active run to finish before deleting chats.", "#f6c343")
            return
        session_id = data.get("id")
        if not session_id:
            return

        # Tear down any in-flight streaming/API operations that reference this
        # session before removing state.  Leaving workers or flush timers alive
        # while we clear widget state below can cause callbacks to fire against
        # already-cleaned-up objects, which in turn triggers cascading repaints
        # that can crash the underlying Qt C++ paint machinery.
        if self._api_worker:
            try:
                self._api_worker.request_cancel()
            except Exception:
                pass
        if self._condense_worker:
            try:
                self._condense_worker.request_cancel()
            except Exception:
                pass
        try:
            if self._stream_flush_timer.isActive():
                self._stream_flush_timer.stop()
        except Exception:
            pass
        try:
            if self._condense_flush_timer.isActive():
                self._condense_flush_timer.stop()
        except Exception:
            pass
        self._pending_stream_chunks.clear()

        session = self.store.get_session_by_id(session_id) or data
        was_current = int(session_id) == int(self.current_session_id or -1)
        if self._chat_has_contents(int(session_id)):
            self._set_main_window_focus_border_suppressed(True)
            try:
                confirm = QtWidgets.QMessageBox.question(
                    self,
                    "Delete Chat",
                    f"Delete chat '{session.get('name', 'Chat')}'?",
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                    QtWidgets.QMessageBox.No,
                )
            finally:
                self._set_main_window_focus_border_suppressed(False)
            if confirm != QtWidgets.QMessageBox.Yes:
                return
        self._set_main_window_focus_border_suppressed(True)
        try:
            self._prepare_chat_delete_focus_state(was_current)
            conv_id = session.get("ai_conversation_id")
            if self.ai_manager and conv_id:
                try:
                    self.ai_manager.delete_conversation(conv_id)
                except Exception:
                    pass
            try:
                self.store.delete_session(session_id)
            except Exception as exc:
                QtWidgets.QMessageBox.critical(self, "Delete Chat", str(exc))
                return
            if was_current:
                sessions = self.store.get_sessions()
                next_chat = next((s for s in sessions if s.get("type") == "chat"), None)
                if next_chat:
                    self.current_session_id = next_chat["id"]
                    # Block tree-selection signals while we rebuild the tree so that
                    # _on_chat_selected / _load_chat_messages is not called
                    # re-entrantly during the tree clear-and-repopulate sequence.
                    # We load messages explicitly afterwards.
                    self.chat_tree.blockSignals(True)
                    try:
                        self._load_chat_tree(select_id=next_chat["id"])
                    finally:
                        self.chat_tree.blockSignals(False)
                    self._load_chat_messages(next_chat["id"])
                else:
                    self.chat_tree.blockSignals(True)
                    try:
                        self._load_chat_tree()
                    finally:
                        self.chat_tree.blockSignals(False)
                    self._select_default_chat()
            else:
                # Deleting a non-current session: rebuild the tree with signals
                # blocked so that _on_chat_selected / _load_chat_messages is NOT
                # re-triggered for the unchanged current session.  _load_chat_tree
                # will still visually re-select the current item via
                # _select_chat_by_id even with signals suppressed.
                self.chat_tree.blockSignals(True)
                try:
                    self._load_chat_tree()
                finally:
                    self.chat_tree.blockSignals(False)
        finally:
            self._set_main_window_focus_border_suppressed(False)
        self._set_status(
            "Chat deleted.",
            theme_value("ai_chat_panel.status.success", "#2ecc71"),
        )

    def _clear_loaded_chat_state(self) -> None:
        self.current_session_id = None
        self.messages = []
        self.chat_view.clear()
        self._context_items = []
        self._current_ai_conversation_id = None
        self._current_chat_path = None
        self._update_context_summary()
        self._condense_buffer = ""
        self._summary_content = None
        self._message_think.clear()
        self._message_think_active.clear()
        self._message_think_expanded.clear()
        self._condense_think_state = {"in_think": False, "pending": "", "visible": ""}
        self._clear_debug_entries()

    def _on_anchor_clicked(self, url: QUrl) -> None:
        if url.scheme() == "stillpoint-page":
            self.chatNavigateRequested.emit(decode_vault_link_href(url.toString(QUrl.FullyEncoded)))
            return
        href = url.toString(QUrl.FullyDecoded).strip()
        try:
            href = html.unescape(href)
        except Exception:
            pass
        if href.startswith("action:"):
            parts = href.split(":")
            if len(parts) >= 3:
                action, msg_id = parts[1], parts[2]
                if action == "summary":
                    if msg_id == "accept":
                        self._accept_summary()
                    elif msg_id == "reject":
                        self._reject_summary()
                    return
                if action == "agent-approve":
                    self._approve_agent_tools()
                    return
                if action == "think":
                    try:
                        idx = int(msg_id.split("-")[-1])
                    except Exception:
                        return
                    if idx in self._message_think_expanded:
                        self._message_think_expanded.discard(idx)
                    else:
                        self._message_think_expanded.add(idx)
                    self._render_messages()
                    return
                if action == "debug":
                    try:
                        entry_id = int(msg_id)
                    except Exception:
                        return
                    if 0 <= entry_id < len(self._debug_entries):
                        entry = self._debug_entries[entry_id]
                        entry["open"] = not bool(entry.get("open"))
                        self._render_messages()
                    return
                if action == "copy":
                    content = self._message_map.get(msg_id, ("", ""))[1]
                    try:
                        QtWidgets.QApplication.clipboard().setText(self._sanitize_for_clipboard(content))
                    except Exception:
                        QtWidgets.QApplication.clipboard().setText("")
                elif action == "goto":
                    self.chat_view.scrollToAnchor(msg_id)
                elif action == "delete":
                    self._delete_message(msg_id)
                elif action == "reset_chat":
                    self._reset_chat_history()
            return
        if href.startswith("msg:"):
            msg_id = href.split(":", 1)[1]
            self._show_history_context_menu_for(msg_id, self.mapFromGlobal(QCursor.pos()))
            return
        if href.startswith("http://") or href.startswith("https://"):
            QDesktopServices.openUrl(QUrl(href))
            return
        # Internal vault links (absolute /path or colon :Vault:Page) — forward to app navigation
        if href.startswith("/") or href.startswith(":"):
            try:
                self.chatNavigateRequested.emit(href)
            except Exception:
                pass
            return

    def _accept_summary(self) -> None:
        """Replace history with condensed summary."""
        if not self.current_session_id or not self._summary_content:
            return
        summary_text = self._summary_content
        self.store.clear_chat(self.current_session_id)
        self.store.save_message(self.current_session_id, "assistant", summary_text)
        self.messages = [("assistant", summary_text)]
        self._condense_buffer = ""
        self._summary_content = None
        self._render_messages()
        self._set_status(
            "Chat condensed.",
            theme_value("ai_chat_panel.status.success", "#2ecc71"),
        )

    def _reject_summary(self) -> None:
        self._condense_buffer = ""
        self._summary_content = None
        self._render_messages()

    def _update_model_status(self) -> None:
        current_model = self.model_combo.currentText()
        last_model = ""
        last_server = (self.current_server or {}).get("name", "")
        if self.current_session_id:
            session = self.store.get_session_by_id(self.current_session_id)
            if session:
                last_model = session.get("last_model", "") or current_model
                last_server = session.get("last_server", "") or last_server
        status_text = (
            f"current model: {current_model} | last model used: {last_model} | last server: {last_server}"
        )
        self.model_status_label.setText(status_text)
        self.model_status_label.setToolTip(status_text)
        # Track the page path associated with the current chat
        self._current_chat_path = None
        if self.current_session_id:
            session = self.store.get_session_by_id(self.current_session_id)
            if session:
                path_val = session.get("path")
                self._current_chat_path = None if self._is_global_chat_path(path_val) else path_val
        self._update_load_current_page_button()

    def set_font_size(self, size: int) -> None:
        """Apply font size to chat view and input."""
        self.font_size = max(6, min(24, size))
        self._apply_font_size()
        config.save_panel_font_size("ai_chat_font_size", self.font_size)

    def get_font_size(self) -> int:
        return self.font_size

    def set_font_family(self, family: str | None) -> None:
        self.font_family = family or ""
        self._apply_font_size()
        config.save_ai_chat_font_family(family)

    def _apply_font_size(self) -> None:
        from PySide6.QtGui import QFont

        font = QFont()
        if self.font_family:
            font.setFamily(self.font_family)
        font.setPointSize(self.font_size)
        if hasattr(self, "chat_view"):
            self.chat_view.document().setDefaultFont(font)
        if hasattr(self, "input_edit"):
            self.input_edit.setFont(font)
            try:
                metrics = self.input_edit.fontMetrics()
                line_height = metrics.lineSpacing()
                self.input_edit.setFixedHeight(line_height * 2 + 6)
            except Exception:
                pass

    def _default_chat_font_family(self) -> str:
        from PySide6.QtGui import QFontDatabase
        import platform

        if platform.system() != "Windows":
            return ""
        families = {f.lower(): f for f in QFontDatabase().families()}
        for candidate in ("Segoe UI Variable", "Segoe UI"):
            picked = families.get(candidate.lower())
            if picked:
                return picked
        return ""

    def _new_chat(self, parent_data: Optional[Dict] = None) -> None:
        if self._has_active_operation():
            self._set_status("Wait for the active run to finish before switching chats.", "#f6c343")
            return
        folder_path = "/"
        if parent_data and parent_data.get("type") == "folder":
            folder_path = parent_data.get("path") or "/"
        chat = self.store.create_named_chat(folder_path, "New Chat")
        default_server = self._config_default_server()
        if default_server:
            self.store.update_session_last_server(chat["id"], default_server)
            if default_server in self.server_manager.list_server_names():
                self.server_combo.setCurrentText(default_server)
                self.current_server = self.server_manager.get_server(default_server)
        models = get_available_models(self.current_server or {})
        default_model = self._config_default_model()
        if default_model and default_model in models:
            self.store.update_session_last_model(chat["id"], default_model)
        elif models:
            self.store.update_session_last_model(chat["id"], models[0])
        self._load_chat_tree(select_id=chat["id"])
        self._load_chat_messages(chat["id"])
        self.status_label.setText(f"Created chat '{chat['name']}'")

    def _selected_folder_target(self) -> Optional[Dict]:
        item = self.chat_tree.currentItem() if hasattr(self, "chat_tree") else None
        if not item:
            return None
        data = item.data(0, QtCore.Qt.UserRole) or {}
        if not isinstance(data, dict):
            return None
        if data.get("type") == "folder":
            return data
        if data.get("type") == "chat":
            parent_id = data.get("parent_id")
            if parent_id:
                parent = self.store.get_session_by_id(int(parent_id))
                if parent and parent.get("type") == "folder":
                    return parent
        return None

    def _new_chat_from_selection(self) -> None:
        self._new_chat(parent_data=self._selected_folder_target())

    def _new_folder(self, parent_data: Optional[Dict] = None) -> None:
        name, ok = QtWidgets.QInputDialog.getText(self, "New Folder", "Folder name:", text="New Folder")
        if not ok or not name.strip():
            return
        parent_path = "/"
        if parent_data and parent_data.get("type") == "folder":
            parent_path = parent_data.get("path") or "/"
        base_path = self.store._normalize_folder_path(parent_path)
        new_path = (f"{base_path.rstrip('/')}/{name.strip()}").replace("//", "/") if base_path != "/" else f"/{name.strip()}"
        if self.store.get_session_by_path(new_path, "folder"):
            QtWidgets.QMessageBox.information(self, "Folder", "A folder with that name already exists.")
            return
        parent_id, _ = self.store._ensure_folder_chain(base_path)
        folder_id = self.store._create_session(name.strip(), parent_id, new_path, "folder")
        self._load_chat_tree(select_id=folder_id)

    def _new_folder_from_selection(self) -> None:
        self._new_folder(parent_data=self._selected_folder_target())

    def _rename_folder(self, data: Dict) -> None:
        old_name = data.get("name") or "Folder"
        new_name, ok = QtWidgets.QInputDialog.getText(self, "Rename Folder", "Folder name:", text=old_name)
        if not ok or not new_name.strip() or new_name.strip() == old_name:
            return
        self.store.rename_session(data["id"], new_name.strip(), manual=True)
        self._load_chat_tree(select_id=data["id"])

    def _rename_chat(self, data: Dict) -> None:
        old_name = data.get("name") or "New Chat"
        new_name, ok = QtWidgets.QInputDialog.getText(self, "Rename Chat", "Chat name:", text=old_name)
        if not ok or not new_name.strip() or new_name.strip() == old_name:
            return
        self.store.rename_session(data["id"], new_name.strip(), manual=True)
        self._load_chat_tree(select_id=data["id"])

    def _delete_folder(self, data: Dict) -> None:
        if self._has_active_operation():
            self._set_status("Wait for the active run to finish before deleting chats.", "#f6c343")
            return
        folder_path = data.get("path")
        if not folder_path:
            return
        if folder_path == "/":
            QtWidgets.QMessageBox.information(self, "Folder", "Cannot delete the root folder.")
            return
        chats_under = self.store.get_chats_under(folder_path)
        chat_count = len(chats_under)
        populated_count = sum(1 for chat in chats_under if self._chat_has_contents(int(chat.get("id") or 0)))
        if populated_count > 0:
            if populated_count == 1 and chat_count == 1:
                prompt = f"Delete folder '{data.get('name', 'Folder')}' and its chat with contents?"
            else:
                prompt = (
                    f"Delete folder '{data.get('name', 'Folder')}' and its {chat_count} chats? "
                    f"{populated_count} contain saved conversation data."
                )
            self._set_main_window_focus_border_suppressed(True)
            try:
                confirm = QtWidgets.QMessageBox.question(
                    self,
                    "Delete Folder",
                    prompt,
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                    QtWidgets.QMessageBox.No,
                )
            finally:
                self._set_main_window_focus_border_suppressed(False)
            if confirm != QtWidgets.QMessageBox.Yes:
                return
        self._set_main_window_focus_border_suppressed(True)
        try:
            current_session = self.store.get_session_by_id(self.current_session_id or -1) if self.current_session_id else None
            current_in_folder = False
            if current_session:
                current_path = str(current_session.get("path") or "")
                current_in_folder = current_path == folder_path or current_path.startswith(f"{str(folder_path).rstrip('/')}/")
            if current_in_folder:
                self._clear_loaded_chat_state()
                try:
                    self.chat_tree.clearSelection()
                except Exception:
                    pass
                try:
                    self.setFocus(QtCore.Qt.OtherFocusReason)
                except Exception:
                    pass
                try:
                    self.chat_view.clearFocus()
                except Exception:
                    pass
                try:
                    self.input_edit.clearFocus()
                except Exception:
                    pass
            if self.ai_manager:
                for chat in chats_under:
                    conv_id = chat.get("ai_conversation_id")
                    if not conv_id:
                        continue
                    try:
                        self.ai_manager.delete_conversation(conv_id)
                    except Exception:
                        pass
            self.store.delete_chats_under(folder_path)
            self.store.delete_session(data["id"])
            self._load_chat_tree()
            self._ensure_active_chat()
        finally:
            self._set_main_window_focus_border_suppressed(False)
    def _load_system_prompts(self):
        self.system_prompts = []
        self.system_prompts_tree = {}
        home_prompts = Path.home() / ".stillpoint" / "ai-system-prompts.json"
        vault_prompts: Optional[Path] = None
        if self.vault_root:
            vault_prompts = Path(self.vault_root) / ".stillpoint" / "ai-system-prompts.json"

        source_paths = [home_prompts]
        if vault_prompts and not home_prompts.exists():
            source_paths.append(vault_prompts)
        asset_path = _resolve_asset_path("ai-system-prompts.json")
        if asset_path and not home_prompts.exists():
            source_paths.append(asset_path)

        self._prompts_source_path: Optional[Path] = None
        for path in source_paths:
            if path and path.exists():
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    tree = self._normalize_prompt_tree(data)
                    if tree:
                        self.system_prompts_tree = tree
                        self._prompts_source_path = path
                        _log_ai_chat(f"[AIChat][prompts] loaded system prompts from {path}")
                        break
                    _log_ai_chat(f"[AIChat][prompts] {path} had no prompts after normalization, skipping.")
                except Exception:
                    _log_ai_chat(f"[AIChat][prompts] failed to load {path}")
                    continue

        if not self.system_prompts_tree:
            self.system_prompts_tree = {"User Defined": [{"name": "Default", "text": "You are a helpful assistant."}]}
        self.system_prompts = self._flatten_prompt_tree(self.system_prompts_tree)
        self.prompts_path = home_prompts

    def _save_system_prompts(self):
        if not hasattr(self, "prompts_path"):
            return
        try:
            self.prompts_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.prompts_path, "w", encoding="utf-8") as f:
                json.dump(self.system_prompts_tree, f, indent=2)
        except Exception:
            pass

    @staticmethod
    def _normalize_prompt_tree(data: object) -> dict:
        """Convert legacy list or nested dict to a consistent {category: prompts|subdict} tree."""
        def _coerce_prompts(seq: object) -> list[dict]:
            prompts: list[dict] = []
            if isinstance(seq, list):
                for entry in seq:
                    if isinstance(entry, dict) and entry.get("text"):
                        prompts.append({"name": entry.get("name", "Prompt"), "text": entry.get("text", "")})
            return prompts

        if isinstance(data, list):
            return {"User Defined": _coerce_prompts(data)}
        if not isinstance(data, dict):
            return {}
        tree: dict = {}
        for key, val in data.items():
            if isinstance(val, dict):
                subtree = {}
                for sub_key, sub_val in val.items():
                    if isinstance(sub_val, dict):
                        nested = {}
                        for leaf_key, leaf_val in sub_val.items():
                            prompts = _coerce_prompts(leaf_val)
                            if prompts:
                                nested[leaf_key] = prompts
                        if nested:
                            subtree[sub_key] = nested
                    else:
                        prompts = _coerce_prompts(sub_val)
                        if prompts:
                            subtree[sub_key] = prompts
                if subtree:
                    tree[key] = subtree
            else:
                prompts = _coerce_prompts(val)
                if prompts:
                    tree[key] = prompts
        return tree

    @staticmethod
    def _flatten_prompt_tree(tree: dict) -> list[dict]:
        """Flatten hierarchical prompts for quick access in other UI."""
        flat: list[dict] = []

        def _walk(node: object, path: list[str]):
            if isinstance(node, list):
                for entry in node:
                    if isinstance(entry, dict) and entry.get("text"):
                        flat.append({"name": entry.get("name", "Prompt"), "text": entry.get("text", ""), "path": list(path)})
            elif isinstance(node, dict):
                for key, val in node.items():
                    _walk(val, path + [key])

        _walk(tree, [])
        return flat

    def _open_prompt_dialog(self):
        dialog = SystemPromptDialog(
            self,
            prompts_tree=copy.deepcopy(self.system_prompts_tree),
            current_prompt=self.current_system_prompt,
        )
        if dialog.exec() == QtWidgets.QDialog.Accepted and dialog.selected_prompt:
            self.current_system_prompt = dialog.selected_prompt
            if self.current_session_id:
                self.store.update_session_system_prompt(self.current_session_id, self.current_system_prompt)
            self.system_prompts_tree = dialog.prompt_tree
            self.system_prompts = dialog.flattened_prompts
            self._save_system_prompts()

    def set_current_page(self, rel_path: Optional[str]) -> None:
        """Track the currently open page when the editor changes without auto-switching chats."""
        self.current_page_path = rel_path
        self._current_editor_path = rel_path
        self._update_load_current_page_button()

    def open_chat_for_page(self, rel_path: Optional[str]) -> None:
        """Create a new chat and optionally attach the launching page as context."""
        self._new_chat()
        if rel_path:
            self.set_current_page(rel_path)
            self.ensure_context_page_ref(rel_path, index=False)
    def open_named_chat(self, name: str, folder_path: str = "/") -> None:
        """Open (and create if needed) a stable named chat under the given folder."""
        if self._has_active_operation():
            self._set_status("Wait for the active run to finish before switching chats.", "#f6c343")
            return
        self.current_page_path = None
        self._suppress_navigation = True
        chat = self.store.get_or_create_named_chat(folder_path, name)
        if chat:
            self.current_session_id = chat["id"]
            self._load_chat_tree(select_id=chat["id"])
            self._load_chat_messages(chat["id"])
        self._update_model_status()
        self._update_load_current_page_button()

    def ensure_context_page_ref(self, page_ref: str, *, index: bool = True) -> bool:
        """Ensure a context page is attached to the current conversation."""
        self._last_context_attach_error = ""
        if not page_ref:
            self._last_context_attach_error = "No page is open."
            return False
        if not self.current_session_id and not self._ensure_active_chat():
            self._last_context_attach_error = "No active chat is available."
            return False

        last_error: Exception | None = None
        for attempt in range(2):
            try:
                if not self.ai_manager:
                    self.ai_manager = AIManager()

                # Rebind on every explicit attach.  This validates the persisted
                # session-to-conversation mapping and recreates a conversation
                # if an older/stale id was left behind.
                self._bind_ai_conversation()
                conv_id = self._current_ai_conversation_id
                if not conv_id:
                    raise RuntimeError("chat conversation is unavailable")
                if self._context_matches_page(page_ref):
                    return True

                self.ai_manager.add_context_page(conv_id, page_ref)
                _ = index  # Compatibility with callers; context is read at send time.
                self._refresh_context_items()
                if not self._context_matches_page(page_ref):
                    # The write succeeded, but a transient refresh failure can
                    # leave the UI cache empty.  Retain the confirmed attachment
                    # locally so it is included if the user sends immediately.
                    self._context_items.append(
                        ContextItem(0, conv_id, "page", page_ref, None, None)
                    )
                    self._update_context_summary()
                return True
            except Exception as exc:
                last_error = exc
                _log_context(
                    f"Failed to attach page context (attempt {attempt + 1}/2): {exc}"
                )
                if attempt == 0:
                    continue

        if last_error:
            text = str(last_error).strip()
            if "locked" in text.casefold() or "busy" in text.casefold():
                self._last_context_attach_error = "The context database is busy; try again."
            else:
                self._last_context_attach_error = "Chat context storage is unavailable."
        return False

    def _load_current_page_chat(self) -> None:
        self._new_chat()
    def _page_has_existing_chat(self, rel_path: Optional[str]) -> bool:
        _ = rel_path
        return False
    @staticmethod
    def _is_global_chat_path(path: Optional[str]) -> bool:
        _ = path
        return False
    def _update_load_current_page_button(self) -> None:
        self.context_label.setText("Chat")
        self.context_bar.setVisible(True)
        self.context_refresh_btn.setEnabled(bool(self.current_page_path))
    def get_active_chat_path(self) -> Optional[str]:
        """Return the folder path for the currently loaded chat session."""
        return self._current_chat_path

    def _context_matches_page(self, page: str | None) -> bool:
        if not page:
            return False
        for item in self._context_items:
            if item.kind == "page" and item.page_ref == page:
                return True
        return False

    def has_chat_for_path(self, rel_path: Optional[str]) -> bool:
        """Expose store lookup for whether a chat exists for the given page path."""
        return self.store.has_chat_for_path(rel_path)

    def set_vault_accent_color(self, color_hex: Optional[str]) -> None:
        self._vault_accent_color = (color_hex or "").strip() or None
        if hasattr(self, "chat_tree") and self.chat_tree is not None:
            self.chat_tree.set_vault_accent_color(self._vault_accent_color)

    def set_vault_root(self, vault_root: Optional[str]) -> None:
        """Switch backing store to the current vault's .stillpoint folder."""
        self.vault_root = vault_root
        self._page_title_link_cache.clear()
        if vault_root:
            try:
                self.ai_manager = AIManager()
            except Exception:
                self.ai_manager = None
        else:
            self.ai_manager = None
        self._current_ai_conversation_id = None
        self._context_items = []
        self._update_context_summary()
        self.store = AIChatStore(vault_root=vault_root)
        self.current_session_id = None
        self.messages = []
        self.chat_view.clear()
        self._load_system_prompts()
        self._load_chat_tree()
        self.set_vault_accent_color(config.load_vault_accent_color())
        try:
            self.apply_theme()
        except Exception:
            pass

    def set_api_client(self, api_client: Optional[httpx.Client]) -> None:
        """Update the shared vault API client used to resolve context."""
        self._api_client = api_client

    def _api_client_available(self) -> bool:
        if self._api_client is None:
            return False
        try:
            return not self._api_client.is_closed
        except Exception:
            return True

    def _collect_candidates_from_tree(self, tree: list[dict]) -> tuple[list[ContextCandidate], list[ContextCandidate]]:
        pages: list[ContextCandidate] = []
        trees: list[ContextCandidate] = []
        seen_pages: set[str] = set()
        seen_trees: set[str] = set()

        def norm(path: str) -> str:
            return path if path.startswith("/") else f"/{path}"

        def walk(node: dict) -> None:
            path = node.get("path")
            if path:
                path = norm(str(path))
                if path not in seen_trees:
                    seen_trees.add(path)
                    trees.append(ContextCandidate(page_ref=path, label=path))
            open_path = node.get("open_path")
            if open_path:
                open_path = norm(str(open_path))
                if open_path not in seen_pages:
                    seen_pages.add(open_path)
                    pages.append(ContextCandidate(page_ref=open_path, label=open_path))
            for child in node.get("children") or []:
                if isinstance(child, dict):
                    walk(child)

        for node in tree:
            if isinstance(node, dict):
                walk(node)
        return pages, trees

    def _fetch_context_candidates_from_api(self) -> tuple[list[ContextCandidate], list[ContextCandidate]]:
        if not self._api_client_available():
            return [], []
        try:
            _log_context("Fetching context tree from API for context picker.")
            resp = self._api_client.get("/api/vault/tree", params={"path": "/", "recursive": "true"})
            resp.raise_for_status()
            payload = resp.json() or {}
            tree = payload.get("tree") or []
            return self._collect_candidates_from_tree(tree)
        except Exception as exc:
            _log_context(f"Failed to load context tree from API: {exc}")
            return [], []
        self._select_default_chat()
        self._update_load_current_page_button()

class ContextOverlay(QtWidgets.QFrame):
    selected = QtCore.Signal(ContextCandidate)

    def __init__(self, parent=None):
        super().__init__(parent, QtCore.Qt.Popup | QtCore.Qt.FramelessWindowHint)
        self.setFrameShape(QtWidgets.QFrame.Box)
        self.setFrameShadow(QtWidgets.QFrame.Plain)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter context…")
        self.filter_edit.setStyleSheet(
            f"font-size: {theme_value('ai_chat_panel.context_picker.font_size_px', 9)}px;"
        )
        self.filter_edit.textChanged.connect(self._filter_items)
        layout.addWidget(self.filter_edit)
        self.list_widget = QListWidget()
        self.list_widget.setStyleSheet(
            f"font-size: {theme_value('ai_chat_panel.context_picker.font_size_px', 9)}px;"
        )
        # Accept selection via keyboard (Enter) or mouse click
        self.list_widget.itemActivated.connect(self._on_item_activated)
        self.list_widget.itemClicked.connect(self._on_item_activated)
        layout.addWidget(self.list_widget)
        self._candidates: list[ContextCandidate] = []
        self._trigger: Optional[str] = None
        self._candidate_provider: Optional[Callable[[str], list[ContextCandidate]]] = None

    def show_for(
        self, trigger: str, candidates: list[ContextCandidate], position: QtCore.QPoint,
        candidate_provider: Optional[Callable[[str], list[ContextCandidate]]] = None,
    ) -> None:
        self._trigger = trigger
        self._candidates = candidates
        self._candidate_provider = candidate_provider
        self.filter_edit.clear()
        self._filter_items()
        self.adjustSize()
        parent = self.parentWidget()
        if parent:
            width = max(520, parent.width() - 16)
            self.setFixedWidth(width)
            self.list_widget.setFixedWidth(width - 16)
        # Prefer placing above the anchor point so the popup doesn't get
        # obscured at the bottom of the screen. If there's not enough room
        # above, fall back to placing below.
        screen_geo = popup_available_geometry(anchor=position, parent=parent or self)
        width = self.width()
        height = self.height() or self.sizeHint().height()
        margin = 6
        # Horizontal placement: keep the left edge at the provided x (clamped)
        left = max(screen_geo.left(), min(position.x(), screen_geo.right() - width))
        # Try above first
        above_top = position.y() - height - margin
        below_top = position.y() + margin
        if above_top >= screen_geo.top():
            top = max(screen_geo.top(), min(above_top, screen_geo.bottom() - height))
        else:
            top = max(screen_geo.top(), min(below_top, screen_geo.bottom() - height))
        self.move(QtCore.QPoint(left, top))
        super().show()
        self.filter_edit.setFocus(QtCore.Qt.FocusReason.ShortcutFocusReason)

    def current_trigger(self) -> Optional[str]:
        return self._trigger

    def _filter_items(self) -> None:
        pattern = self.filter_edit.text().strip().lower()
        if self._candidate_provider is not None:
            self._candidates = self._candidate_provider(pattern)
        self.list_widget.clear()
        for candidate in self._candidates:
            searchable = f"{candidate.label} {candidate.page_ref}".lower()
            if pattern and self._candidate_provider is None and pattern not in searchable:
                continue
            display = self._candidate_display_label(candidate)
            item = QtWidgets.QListWidgetItem(display)
            item.setData(QtCore.Qt.UserRole, candidate)
            self.list_widget.addItem(item)
        if self.list_widget.count():
            self.list_widget.setCurrentRow(0)

    def _on_item_activated(self, item: QtWidgets.QListWidgetItem) -> None:
        candidate = item.data(QtCore.Qt.UserRole)
        if isinstance(candidate, ContextCandidate):
            self.selected.emit(candidate)
            self.hide()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self.hide()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key_Escape:
            self.hide()
            return
        if event.key() in (QtCore.Qt.Key_Down, QtCore.Qt.Key_J) and (
            event.key() != QtCore.Qt.Key_J or event.modifiers() & QtCore.Qt.ShiftModifier
        ):
            self._move_selection(1)
            return
        if event.key() in (QtCore.Qt.Key_Up, QtCore.Qt.Key_K) and (
            event.key() != QtCore.Qt.Key_K or event.modifiers() & QtCore.Qt.ShiftModifier
        ):
            self._move_selection(-1)
            return
        if event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            current = self.list_widget.currentItem()
            if current:
                candidate = current.data(QtCore.Qt.UserRole)
                if isinstance(candidate, ContextCandidate):
                    self.selected.emit(candidate)
                    self.hide()
                    return
        super().keyPressEvent(event)

    def _move_selection(self, delta: int) -> None:
        count = self.list_widget.count()
        if not count:
            return
        current = self.list_widget.currentRow()
        next_row = (current + delta) % count
        self.list_widget.setCurrentRow(next_row)

    def _candidate_display_label(self, candidate: ContextCandidate) -> str:
        if candidate.display_label:
            return candidate.display_label
        return self._label(candidate.page_ref, candidate.attachment_name)

    def _label(self, page_ref: str, attachment: Optional[str]) -> str:
        colon = path_to_colon(page_ref) or page_ref
        parts = [segment for segment in colon.split(":") if segment]
        leaf = parts[-1] if parts else Path(page_ref.lstrip("/")).stem or page_ref
        parent = ":".join(parts[:-1]) if len(parts) > 1 else ""
        if attachment:
            return f"{attachment} ({leaf})"
        if parent:
            return f"{leaf} ({parent})"
        return leaf


class ContextListPopup(QtWidgets.QFrame):
    activated = QtCore.Signal(ContextItem)
    deleted = QtCore.Signal(ContextItem)
    refreshed = QtCore.Signal(ContextItem)

    def __init__(self, parent=None):
        super().__init__(parent, QtCore.Qt.Popup | QtCore.Qt.FramelessWindowHint)
        self.context_labeler: Optional[Callable[[ContextItem], str]] = None
        self.kind_labels: Optional[dict[str, str]] = None
        self.setFrameShape(QtWidgets.QFrame.Box)
        self.setFrameShadow(QtWidgets.QFrame.Plain)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(2)
        header = QtWidgets.QWidget()
        header_layout = QtWidgets.QHBoxLayout(header)
        header_layout.setContentsMargins(2, 2, 2, 2)
        header_layout.addWidget(QtWidgets.QLabel("Action"))
        header_layout.addWidget(QtWidgets.QLabel("Name"), 1)
        header_layout.addWidget(QtWidgets.QLabel("Type"))
        layout.addWidget(header)
        self.table = QtWidgets.QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Action", "Name", "Type"])
        self.table.setStyleSheet(
            f"font-size: {theme_value('ai_chat_panel.context_picker.font_size_px', 9)}px;"
        )
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        header.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.table.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.table.cellActivated.connect(self._handle_cell_activated)
        # Accept selection via single mouse click as well as keyboard
        self.table.cellClicked.connect(self._handle_cell_activated)
        layout.addWidget(self.table)

    def show_for(self, items: list[ContextItem], position: QtCore.QPoint, width_hint: Optional[int] = None) -> None:
        self.table.setRowCount(0)
        for item in items:
            row = self.table.rowCount()
            self.table.insertRow(row)
            delete_btn = QtWidgets.QToolButton()
            delete_btn.setText("✕")
            delete_btn.setToolTip("Remove context")
            delete_btn.setAutoRaise(True)
            delete_btn.clicked.connect(lambda checked=False, tgt=item: self.deleted.emit(tgt))
            actions = QtWidgets.QWidget()
            actions_layout = QtWidgets.QHBoxLayout(actions)
            actions_layout.setContentsMargins(0, 0, 0, 0)
            actions_layout.setSpacing(4)
            actions_layout.addWidget(delete_btn)
            self.table.setCellWidget(row, 0, actions)
            name_item = QtWidgets.QTableWidgetItem(self._context_label(item))
            name_item.setData(QtCore.Qt.UserRole, item)
            self.table.setItem(row, 1, name_item)
            self.table.setItem(row, 2, QtWidgets.QTableWidgetItem(self._kind_label(item.kind)))
            self.table.setRowHeight(row, 28)
        if self.table.rowCount():
            self.table.setCurrentCell(0, 1)
        self.adjustSize()
        parent = self.parentWidget()
        width = width_hint
        if width is None and parent:
            if hasattr(parent, "chat_view"):
                width = parent.chat_view.width()
            else:
                width = parent.width()
        if width is None or width <= 0:
            width = 480
        if parent:
            width = min(width, parent.width())
        self.setFixedWidth(width)
        # Prefer to show above the given position when possible (keeps popup
        # readable when input is at bottom of screen). Otherwise show below.
        screen_geo = popup_available_geometry(anchor=position, parent=parent or self)
        self.adjustSize()
        height = self.height() or self.sizeHint().height()
        margin = 6
        left = max(screen_geo.left(), min(position.x(), screen_geo.right() - width))
        above_top = position.y() - height - margin
        below_top = position.y() + margin
        if above_top >= screen_geo.top():
            top = max(screen_geo.top(), min(above_top, screen_geo.bottom() - height))
        else:
            top = max(screen_geo.top(), min(below_top, screen_geo.bottom() - height))
        self.move(QtCore.QPoint(left, top))
        super().show()

    def _context_label(self, item: ContextItem) -> str:
        if self.context_labeler is not None:
            return self.context_labeler(item)
        if item.kind == "attachment" and item.attachment_name:
            return f"{item.page_ref}/{item.attachment_name}"
        return item.page_ref

    def _kind_label(self, kind: str) -> str:
        if self.kind_labels is not None:
            return self.kind_labels.get(kind, kind.title())
        return {"page": "Page", "page-tree": "Tree", "attachment": "File"}.get(kind, kind.title())

    def _handle_cell_activated(self, row: int, column: int) -> None:
        data = self.table.item(row, 1)
        if data:
            ctx = data.data(QtCore.Qt.UserRole)
            if isinstance(ctx, ContextItem):
                self.activated.emit(ctx)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        self.hide()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key_Escape:
            self.hide()
            return
        if event.key() in (QtCore.Qt.Key_Down, QtCore.Qt.Key_J) and (
            event.key() != QtCore.Qt.Key_J or event.modifiers() & QtCore.Qt.ShiftModifier
        ):
            self._move_selection(1)
            return
        if event.key() in (QtCore.Qt.Key_Up, QtCore.Qt.Key_K) and (
            event.key() != QtCore.Qt.Key_K or event.modifiers() & QtCore.Qt.ShiftModifier
        ):
            self._move_selection(-1)
            return
        super().keyPressEvent(event)

    def _move_selection(self, delta: int) -> None:
        count = self.table.rowCount()
        if not count:
            return
        current = self.table.currentRow()
        next_row = (current + delta) % count if current >= 0 else 0
        self.table.setCurrentCell(next_row, 1)

    def remove_item(self, target: ContextItem) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 1)
            if item and item.data(QtCore.Qt.UserRole) == target:
                self.table.removeRow(row)
                return

class SystemPromptDialog(QtWidgets.QDialog):
    def __init__(
        self,
        parent=None,
        prompts_tree: Optional[Dict] = None,
        current_prompt: Optional[str] = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("System Prompts")
        self.prompt_tree = prompts_tree or {"User Defined": []}
        self.flattened_prompts: list[dict] = []
        self.selected_prompt: Optional[str] = current_prompt
        self.resize(520, 520)
        self._dirty = False
        self._build_ui()
        self._reload_tree()
        self._select_prompt_by_text(current_prompt)

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        row1 = QtWidgets.QHBoxLayout()
        row1.addWidget(QtWidgets.QLabel("Category:"))
        self.level1_combo = QtWidgets.QComboBox()
        self.level1_combo.currentIndexChanged.connect(self._on_level1_changed)
        row1.addWidget(self.level1_combo, 1)
        layout.addLayout(row1)

        row2 = QtWidgets.QHBoxLayout()
        self.level2_label = QtWidgets.QLabel("Subcategory:")
        row2.addWidget(self.level2_label)
        self.level2_combo = QtWidgets.QComboBox()
        self.level2_combo.currentIndexChanged.connect(self._on_level2_changed)
        row2.addWidget(self.level2_combo, 1)
        layout.addLayout(row2)

        row3 = QtWidgets.QHBoxLayout()
        row3.addWidget(QtWidgets.QLabel("Prompt:"))
        self.prompt_combo = QtWidgets.QComboBox()
        self.prompt_combo.currentIndexChanged.connect(self._on_prompt_select)
        row3.addWidget(self.prompt_combo, 1)
        del_btn = QtWidgets.QPushButton("Delete")
        del_btn.clicked.connect(self._delete_prompt)
        row3.addWidget(del_btn)
        layout.addLayout(row3)

        self.helper_label = QtWidgets.QLabel("Define how the AI should behave (role, tone, rules, formatting).")
        layout.addWidget(self.helper_label)

        self.text_edit = QtWidgets.QPlainTextEdit()
        self.text_edit.textChanged.connect(self._on_text_changed)
        layout.addWidget(self.text_edit, 1)

        btn_row = QtWidgets.QHBoxLayout()
        self.save_btn = QtWidgets.QPushButton("Save Prompt")
        self.save_btn.clicked.connect(self._save_prompt)
        import_btn = QtWidgets.QPushButton("Import")
        import_btn.clicked.connect(self._import_prompts)
        export_btn = QtWidgets.QPushButton("Export")
        export_btn.clicked.connect(self._export_prompts)
        ok_btn = QtWidgets.QPushButton("Use Prompt")
        ok_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.save_btn)
        btn_row.addWidget(import_btn)
        btn_row.addWidget(export_btn)
        btn_row.addStretch()
        btn_row.addWidget(ok_btn)
        layout.addLayout(btn_row)

    def _reload_tree(self) -> None:
        if not self.prompt_tree:
            self.prompt_tree = {"User Defined": []}
        self.flattened_prompts = self._flatten_prompt_tree(self.prompt_tree)
        self.level1_combo.blockSignals(True)
        self.level1_combo.clear()
        for key in self.prompt_tree.keys():
            self.level1_combo.addItem(key)
        self.level1_combo.blockSignals(False)
        if self.level1_combo.count() == 0:
            self.prompt_combo.clear()
            return
        self._on_level1_changed(self.level1_combo.currentIndex())

    def _on_level1_changed(self, idx: int):
        key = self.level1_combo.currentText()
        node = self.prompt_tree.get(key) if key else None
        has_sub = isinstance(node, dict)
        self.level2_combo.blockSignals(True)
        self.level2_combo.clear()
        if has_sub:
            for sub in node.keys():
                self.level2_combo.addItem(sub)
            self.level2_combo.setVisible(True)
            self.level2_label.setVisible(True)
        else:
            self.level2_combo.setVisible(False)
            self.level2_label.setVisible(False)
        self.level2_combo.blockSignals(False)
        self._reload_prompt_combo()

    def _on_level2_changed(self, idx: int):
        self._reload_prompt_combo()

    def _prompt_list_for_selection(self) -> list[dict]:
        level1 = self.level1_combo.currentText()
        node = self.prompt_tree.get(level1) if level1 else None
        if isinstance(node, dict):
            sub = self.level2_combo.currentText()
            node = node.get(sub) if sub else None
        return node if isinstance(node, list) else []

    def _reload_prompt_combo(self):
        prompts = self._prompt_list_for_selection()
        self.prompt_combo.blockSignals(True)
        self.prompt_combo.clear()
        self.prompt_combo.addItem("Add New...")
        for prompt in prompts:
            self.prompt_combo.addItem(prompt.get("name", "Prompt"))
        self.prompt_combo.blockSignals(False)
        self._on_prompt_select(self.prompt_combo.currentIndex())

    def _on_prompt_select(self, idx: int):
        prompts = self._prompt_list_for_selection()
        if idx <= 0 or idx - 1 >= len(prompts):
            self.text_edit.clear()
            self.selected_prompt = None
            self._update_save_button_label()
            return
        prompt = prompts[idx - 1]
        self.text_edit.setPlainText(prompt.get("text", ""))
        self.selected_prompt = prompt.get("text", "")
        self._dirty = False
        self._update_save_button_label()

    def _save_prompt(self):
        text = self.text_edit.toPlainText()
        if not text.strip():
            QtWidgets.QMessageBox.warning(self, "Prompt", "Prompt text cannot be empty.")
            return
        idx = self.prompt_combo.currentIndex()
        if idx <= 0:
            name, ok = QtWidgets.QInputDialog.getText(self, "Prompt name", "Name:")
            if not ok or not name.strip():
                return
            target = self.prompt_tree.setdefault("User Defined", [])
            if not isinstance(target, list):
                target = []
                self.prompt_tree["User Defined"] = target
            target.append({"name": name.strip(), "text": text})
            self._reload_tree()
            self._select_prompt_by_text(text)
        else:
            prompts = self._prompt_list_for_selection()
            if idx - 1 < len(prompts):
                prompts[idx - 1]["text"] = text
            self._dirty = False
            self._update_save_button_label()

    def _delete_prompt(self):
        idx = self.prompt_combo.currentIndex()
        prompts = self._prompt_list_for_selection()
        if idx <= 0 or idx - 1 >= len(prompts):
            return
        del prompts[idx - 1]
        self._reload_tree()
        self.text_edit.clear()
        self.selected_prompt = None
        self._update_save_button_label()

    def _import_prompts(self):
        default_dir = str(Path.home())
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Import prompts", str(Path(default_dir) / "ai-system-prompts.json"), "JSON files (*.json)"
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.prompt_tree = AIChatPanel._normalize_prompt_tree(data)
            self._reload_tree()
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Import failed", str(exc))

    def _export_prompts(self):
        default_dir = str(Path.home())
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export prompts",
            str(Path(default_dir) / "ai-system-prompts.json"),
            "JSON files (*.json)",
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.prompt_tree, f, indent=2)
        except Exception as exc:
            QtWidgets.QMessageBox.critical(self, "Export failed", str(exc))

    def _select_prompt_by_text(self, prompt_text: Optional[str]) -> None:
        if not prompt_text:
            self.prompt_combo.setCurrentIndex(0)
            return
        for entry in self.flattened_prompts:
            if entry.get("text") == prompt_text:
                path = entry.get("path") or []
                if path:
                    level1 = path[0]
                    idx1 = self.level1_combo.findText(level1)
                    if idx1 >= 0:
                        self.level1_combo.setCurrentIndex(idx1)
                    if len(path) > 1:
                        level2 = path[1]
                        idx2 = self.level2_combo.findText(level2)
                        if idx2 >= 0:
                            self.level2_combo.setCurrentIndex(idx2)
                    prompts = self._prompt_list_for_selection()
                    for idx, prompt in enumerate(prompts, start=1):
                        if prompt.get("text") == prompt_text:
                            self.prompt_combo.setCurrentIndex(idx)
                            return
        self.text_edit.setPlainText("Prompt not found")
        self.prompt_combo.setCurrentIndex(0)

    def accept(self):
        idx = self.prompt_combo.currentIndex()
        prompts = self._prompt_list_for_selection()
        if idx > 0 and idx - 1 < len(prompts):
            self.selected_prompt = prompts[idx - 1].get("text", "")
        else:
            self.selected_prompt = self.text_edit.toPlainText().strip() or None
        super().accept()

    def _update_save_button_label(self):
        idx = self.prompt_combo.currentIndex()
        if idx <= 0:
            label = "Save Prompt"
            enabled = bool(self.text_edit.toPlainText().strip())
        else:
            label = "Update Prompt"
            enabled = self._dirty
        if hasattr(self, "save_btn"):
            self.save_btn.setText(label)
            self.save_btn.setEnabled(enabled)

    def _on_text_changed(self):
        idx = self.prompt_combo.currentIndex()
        if idx > 0:
            self._dirty = True
        self._update_save_button_label()

    @staticmethod
    def _flatten_prompt_tree(tree: dict) -> list[dict]:
        flat: list[dict] = []

        def _walk(node: object, path: list[str]):
            if isinstance(node, list):
                for entry in node:
                    if isinstance(entry, dict) and entry.get("text"):
                        flat.append({"name": entry.get("name", "Prompt"), "text": entry.get("text", ""), "path": list(path)})
            elif isinstance(node, dict):
                for key, val in node.items():
                    _walk(val, path + [key])

        _walk(tree, [])
        return flat
