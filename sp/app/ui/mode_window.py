from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional
import time

from PySide6.QtCore import Qt, QEvent, QPoint, QTimer, Signal, QPropertyAnimation, QSize
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QShortcut,
    QTextCursor,
    QTextFormat,
    QTextOption,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QSizePolicy,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from sp.app import config
from .theme import theme_color, theme_value

_ONE_SHOT_PROMPT_CACHE: Optional[str] = None
_MODE_DEBUG_LOG = Path("/tmp/stillpoint_mode_window_debug.log")


def _mode_debug_enabled() -> bool:
    return os.getenv("SP_MODE_DEBUG", "0") in ("1", "true", "True")


def _mode_debug_log(label: str, **fields) -> None:
    if not _mode_debug_enabled():
        return
    try:
        parts = [f"{k}={fields[k]!r}" for k in sorted(fields)]
        _MODE_DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
        with _MODE_DEBUG_LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.time():.6f} {label} " + " ".join(parts) + "\n")
    except Exception:
        pass


def _load_one_shot_prompt() -> str:
    """Load the one-shot system prompt once and cache it."""
    global _ONE_SHOT_PROMPT_CACHE
    if _ONE_SHOT_PROMPT_CACHE is not None:
        return _ONE_SHOT_PROMPT_CACHE
    default_prompt = "you are a helpful assistent, you will respond with markdown formatting"
    try:
        prompt_path = Path(__file__).parent.parent / "one-shot-prompt.txt"
        if prompt_path.exists():
            content = prompt_path.read_text(encoding="utf-8").strip()
            if content:
                _ONE_SHOT_PROMPT_CACHE = content
                return content
    except Exception:
        pass
    _ONE_SHOT_PROMPT_CACHE = default_prompt
    return default_prompt
from .markdown_editor import MarkdownEditor
from .markdown_preview import MarkdownReadingView
from .keyboard_shortcuts import is_vi_navigation_chord
from .date_insert_dialog import DateInsertDialog
from .find_replace_bar import FindReplaceBar
from .screen_positioning import popup_available_geometry, clamp_popup_top_left


class _ClickableLabel(QLabel):
    clicked = Signal()

    def mousePressEvent(self, event):  # type: ignore[override]
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class _CursorHalo(QWidget):
    """Lightweight halo that tracks the editor caret without stealing focus."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._diameter = 88
        self.resize(self._diameter, self._diameter)
        self.hide()
        self._mode = "line"

    def set_center(self, center: QPoint) -> None:
        half = self._diameter // 2
        self.move(center.x() - half, center.y() - half)
        self.update()

    def toggle_mode(self) -> None:
        self._mode = "line" if self._mode == "circle" else "circle"
        self.update()

    def set_mode(self, mode: str) -> None:
        if mode in {"line", "circle"}:
            self._mode = mode
        self.update()

    def paintEvent(self, event):  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        color = theme_color("mode_window.cursor_halo.fill", "#6fc1ff")
        color.setAlpha(int(theme_value("mode_window.cursor_halo.fill_alpha", 60)))
        painter.setBrush(color if self._mode == "circle" else Qt.NoBrush)
        painter.setPen(
            QPen(
                theme_color("mode_window.cursor_halo.stroke", "#b7e2ff"),
                float(theme_value("mode_window.cursor_halo.stroke_width", 2)),
            )
        )
        if self._mode == "circle":
            radius = self._diameter / 2
            painter.drawEllipse(2, 2, int(radius * 2) - 4, int(radius * 2) - 4)
        else:
            painter.drawRoundedRect(0, self.height() // 2 - 12, self.width(), 24, 8, 8)
        painter.end()


class ModeWindow(QMainWindow):
    """Full-screen overlay window for Focus and Audience modes."""

    closed = Signal(str, int)  # Emits the mode label and cursor position when dismissed
    ready = Signal()  # Emits when the overlay has fully initialized

    _HIGHLIGHT_KEY = 7021

    def __init__(
        self,
        mode: str,
        base_editor: MarkdownEditor,
        *,
        vault_root: Optional[str],
        page_path: Optional[str],
        read_only: bool,
        heading_provider: Callable[[], list[dict]],
        settings: Optional[dict] = None,
        initial_cursor: Optional[int] = None,
        parent=None,
    ) -> None:
        # Keep the owner for callbacks without making it a native/transient
        # parent. On macOS, activating an owned mode window can also bring the
        # main window forward on another display.
        super().__init__(None)
        self._owner = parent
        if parent is not None:
            self.setScreen(parent.screen())

        # Set window icon explicitly (especially important on Windows)
        from sp.app.main import get_app_icon
        from .diagram_editor_icons import get_diagram_editor_icon

        mode_icon = get_diagram_editor_icon(mode.lower())
        self.setWindowIcon(mode_icon if not mode_icon.isNull() else get_app_icon())
        
        self.mode = mode.lower()
        self._base_editor = base_editor
        self._base_wrap_mode = base_editor.lineWrapMode()
        try:
            self._base_text_wrap = base_editor.document().defaultTextOption().wrapMode()
        except Exception:
            self._base_text_wrap = QTextOption.WrapAtWordBoundaryOrAnywhere
        self._settings = settings or {}
        base_font = base_editor.font()
        self._base_font_family = base_font.family()
        self._base_font_size = float(self._settings.get("font_size", config.load_default_markdown_font_size()))
        try:
            self._doc_default_font = QFont(base_editor.document().defaultFont())
        except Exception:
            self._doc_default_font = QFont(base_font)
        self._base_min_width = base_editor.minimumWidth()
        self._base_max_width = base_editor.maximumWidth()
        try:
            # Qt's default max is QWIDGETSIZE_MAX (typically 16777215); use it as a sane reset value.
            temp_widget = QWidget()
            self._default_max_width = temp_widget.maximumWidth()
            temp_widget.deleteLater()
        except Exception:
            self._default_max_width = 16777215
        self._vault_root = vault_root
        self._page_path = page_path
        self._read_only = read_only
        self._heading_provider = heading_provider
        self._tools_timer = QTimer(self)
        self._tools_timer.setInterval(1600)
        self._tools_timer.setSingleShot(True)
        self._tools_timer.timeout.connect(self._show_tools)
        self._font_scale = float(self._settings.get("font_scale", 1.0))
        self._line_height_scale = float(self._settings.get("line_height_scale", 1.0))
        self._halo_rect_mode = True
        self._initial_cursor = initial_cursor
        self._scroll_anim: Optional[QPropertyAnimation] = None
        self._ready = False
        self._pending_close = False
        self._windowed = False
        self._shortcuts: list[QShortcut] = []
        # Heading picker state
        self._popup_items: list = []
        self._popup_index: int = -1
        self._popup_mode: Optional[str] = None
        self._heading_popup: Optional[QWidget] = None
        self._heading_popup_label: Optional[QLabel] = None
        self._heading_popup_list: Optional[QListWidget] = None
        self._base_doc_was_modified = False
        self._base_markdown_on_open = ""
        try:
            self._base_doc_was_modified = bool(self._base_editor.document().isModified())
        except Exception:
            self._base_doc_was_modified = False
        try:
            self._base_markdown_on_open = self._base_editor.to_markdown()
        except Exception:
            self._base_markdown_on_open = ""
        try:
            # Suppress link scanning in both overlay and base editors during startup.
            self.editor._suppress_link_scan = True
            self._base_editor._suppress_link_scan = True
            self.editor._suppress_vi_cursor = True
            self._base_editor._suppress_vi_cursor = True
            self.editor._cursor_events_blocked = True
            self._base_editor._cursor_events_blocked = True
            try:
                type(self.editor)._LOAD_GUARD_DEPTH += 1
            except Exception:
                pass
            self.editor._overlay_transition = True
            self._base_editor._overlay_transition = True
            self.editor._overlay_active = True
            self._base_editor._overlay_active = True
        except Exception:
            pass
        QTimer.singleShot(0, lambda: self._flash_cursor_line(self.editor))

        # Fullscreen hides the native frame itself. Changing decoration flags
        # during a macOS fullscreen transition can leave the title bar clipped.
        self.setWindowFlag(Qt.FramelessWindowHint, False)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, False)
        self.setWindowModality(Qt.NonModal)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self._update_window_title()

        self._build_ui(read_only)
        self._wire_shortcuts()
        self._apply_mode_styling()
        self._set_reading_view(bool(self._settings.get("reading_view", False)), persist=False)
        self._position_overlays()
        
        # Install event filter to catch Control key release for popup navigation
        self.installEventFilter(self)
        
        QTimer.singleShot(0, self.showFullScreen)
        QTimer.singleShot(0, self._mark_ready)

    # ------------------------------------------------------------------ UI
    def _build_ui(self, read_only: bool) -> None:
        container = QWidget()
        root = QVBoxLayout(container)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        title_label = QLabel(self._page_title())
        title_label.setStyleSheet(
            "font-size: "
            f"{theme_value('mode_window.title.font_size_px', 18)}px; "
            "font-weight: "
            f"{theme_value('mode_window.title.font_weight', 600)};"
        )
        self._ai_button = self._build_ai_button()
        if self.mode == "audience" and self._ai_button:
            header.addWidget(self._ai_button, 0, Qt.AlignVCenter)
        header.addWidget(title_label, 0, Qt.AlignVCenter)
        header.addStretch(1)
        self._reading_toggle = QToolButton()
        self._reading_toggle.setIcon(self._tinted_icon(Path(__file__).resolve().parents[2] / "assets" / "read-mode.svg"))
        self._reading_toggle.setFixedSize(36, 28)
        self._reading_toggle.setText("Read")
        self._reading_toggle.setToolTip("Toggle Reading View")
        self._reading_toggle.setAccessibleName("Toggle Reading View")
        self._reading_toggle.setCheckable(True)
        self._reading_toggle.setFocusPolicy(Qt.NoFocus)
        self._reading_toggle.setStyleSheet(self._mode_button_style())
        self._reading_toggle.toggled.connect(self._set_reading_view)
        header.addWidget(self._reading_toggle)
        if self.mode != "audience" and self._ai_button:
            header.addWidget(self._ai_button, 0, Qt.AlignRight | Qt.AlignVCenter)

        # Add audience tools to header if in audience mode
        if self.mode == "audience" and self._settings.get("show_floating_tools", True):
            self._build_audience_tools_in_header(header)
        elif self.mode == "focus":
            self._build_focus_tools_in_header(header)
        self._vi_badge = QLabel("INS")
        self._vi_badge.setVisible(False)
        self._vi_badge.setStyleSheet(
            "border: 1px solid "
            f"{theme_value('mode_window.vi_badge.border', '#666666')}; "
            "padding: 2px 6px; border-radius: 3px; margin-right: 6px; background: "
            f"{theme_value('mode_window.vi_badge.active_bg', '#ffd54d')}; color: "
            f"{theme_value('mode_window.vi_badge.active_text', '#000000')};"
        )
        self._window_button = self._build_window_button("minimize.svg", "Exit full screen")
        if self._window_button:
            self._window_button.clicked.connect(self._toggle_window_mode)
            header.addWidget(self._window_button, 0, Qt.AlignRight | Qt.AlignVCenter)
        self._close_button = QToolButton()
        self._close_button.setText("✕")
        self._close_button.setToolTip("Exit mode")
        self._close_button.setStyleSheet(
            "QToolButton { background: "
            f"{theme_value('mode_window.close_button.bg', '#1c1f24')}; color: "
            f"{theme_value('mode_window.close_button.text', '#f0f3f8')}; border: 1px solid "
            f"{theme_value('mode_window.close_button.border', '#3b4251')}; "
            "padding: 6px 10px; border-radius: 10px; }"
            "QToolButton:hover { background: "
            f"{theme_value('mode_window.close_button.bg_hover', '#2a303c')}; "
            "}"
        )
        self._close_button.setEnabled(False)
        self._close_button.clicked.connect(self._request_close)
        header.addWidget(self._close_button, 0, Qt.AlignRight)
        root.addLayout(header)

        self._find_bar = FindReplaceBar(self)
        root.addWidget(self._find_bar)

        editor_host = QWidget()
        editor_host.setObjectName("modeEditorHost")
        host_layout = QVBoxLayout(editor_host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(6)

        self.editor = MarkdownEditor()
        self._overlay_initial_markdown = ""
        try:
            self._overlay_initial_markdown = self._base_editor.to_markdown()
            self.editor.set_markdown(self._overlay_initial_markdown)
        except Exception:
            try:
                self.editor.setPlainText(self._base_editor.toPlainText())
            except Exception:
                pass
        _mode_debug_log(
            "overlay_editor_attached",
            mode=self.mode,
            doc_len=len(self.editor.toPlainText()),
            base_doc_len=len(self._base_editor.toPlainText()),
            same_document=self.editor.document() is self._base_editor.document(),
        )
        try:
            self.editor.refresh_theme_styling()
        except Exception:
            pass
        self.editor.set_context(self._vault_root, self._page_path)
        # Avoid duplicate symbol enforcement on the overlay. Derived outline/HR
        # state now uses the editor's coalesced document-change invalidation.
        try:
            self.editor.textChanged.disconnect(self.editor._enforce_display_symbols)
        except Exception:
            pass
        # Keep lightweight symbol enforcement (bullet/checkbox/heading line transforms) active in the overlay
        try:
            self.editor.textChanged.connect(self.editor._enforce_display_symbols)
        except Exception:
            pass
        self.editor.set_read_only_mode(read_only)
        self.editor.set_vi_mode_enabled(config.load_vi_mode_enabled())
        self.editor.set_vi_cursor_style(config.load_vi_cursor_style())
        self._sync_vi_insert_from_base()
        # Custom context menu with Edit operations only
        self.editor.setContextMenuPolicy(Qt.CustomContextMenu)
        self.editor.customContextMenuRequested.connect(self._show_editor_context_menu)
        self.editor.task_context_menu_provider = self._task_context_menu
        self.editor.viewport().installEventFilter(self)
        self.editor.cursorPositionChanged.connect(self._on_cursor_moved)
        self.editor.viInsertModeChanged.connect(lambda _insert: self._update_paragraph_highlight())
        self.editor.textChanged.connect(self._on_editor_text_changed)
        self.editor.insertDateRequested.connect(self._insert_date)
        self.editor.findBarRequested.connect(self._on_editor_find_requested)
        try:
            self.editor.aiInlinePromptRequested.connect(lambda _a, _p: self._open_ai_assist(insert_pos=_p))
        except Exception:
            pass
        try:
            self.editor.headingPickerRequested.connect(self._handle_heading_picker_request)
        except Exception:
            pass
        try:
            self.editor.viInsertModeChanged.connect(self._update_vi_badge)
        except Exception:
            pass
        self.editor.setFocusPolicy(Qt.StrongFocus)
        self.editor.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        host_layout.addWidget(self.editor, 1)
        self.reading_view = MarkdownReadingView(preference_scope=self.mode)
        self.reading_view.locate_in_tree_callback = self._locate_in_page_tree
        self.reading_view.set_header_visible(False)
        self.reading_view.browser.installEventFilter(self)
        self.reading_view.hide()
        host_layout.addWidget(self.reading_view, 1)
        self._reading_background = self.reading_view.theme_toggle
        self._reading_background.setParent(container)
        self._reading_background.setFixedSize(40, 28)
        background_size_policy = self._reading_background.sizePolicy()
        background_size_policy.setRetainSizeWhenHidden(True)
        self._reading_background.setSizePolicy(background_size_policy)
        self._reading_background.setStyleSheet(self._mode_button_style())
        header.insertWidget(header.indexOf(self._reading_toggle) + 1, self._reading_background)
        self._reading_options = self.reading_view.options_button
        self._reading_options.setParent(container)
        self._reading_options.setFixedSize(36, 28)
        self._reading_options.setStyleSheet(self._mode_button_style())
        self._reading_options_opacity = QGraphicsOpacityEffect(self._reading_options)
        self._reading_options.setGraphicsEffect(self._reading_options_opacity)
        self._reading_options.setIcon(self._tinted_icon(Path(__file__).resolve().parents[2] / "assets" / "reading-options.svg"))
        header.insertWidget(header.indexOf(self._reading_background) + 1, self._reading_options)

        root.addWidget(editor_host, 1)

        # Mode indicator footer
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(self._vi_badge, 0, Qt.AlignRight)
        root.addLayout(footer)

        self._cursor_halo = _CursorHalo(self.editor.viewport())
        self._cursor_halo.set_mode("line")
        self._find_bar.findNextRequested.connect(self._on_find_next_requested)
        self._find_bar.replaceRequested.connect(self._on_replace_requested)
        self._find_bar.replaceAllRequested.connect(self._on_replace_all_requested)
        self._find_bar.closed.connect(lambda: self.editor.setFocus(Qt.ShortcutFocusReason))

        self.setCentralWidget(container)

    @staticmethod
    def _color_contrast_ratio(fg: QColor, bg: QColor) -> float:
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

    def _set_reading_view(self, enabled: bool, *, persist: bool = True) -> None:
        if enabled:
            self.reading_view.set_vi_enabled(config.load_vi_mode_enabled())
            self.reading_view.match_editor_layout(self.editor)
            line, screen_y = self.reading_view.editor_view_position(self.editor)
            self.reading_view.set_markdown(
                self.editor.to_markdown(),
                base_directory=(Path(self._vault_root) / self._page_path.lstrip("/")).parent
                if self._vault_root and self._page_path else None,
                source_line=line, anchor_global_y=screen_y,
            )
        elif not self.reading_view.isHidden():
            line, _ = self.reading_view.reading_view_position()
            block = self.editor.document().findBlockByNumber(max(0, line - 1))
            if block.isValid():
                self.editor.setTextCursor(QTextCursor(block))
                self.editor.ensureCursorVisible()
        self.editor.setVisible(not enabled)
        self.reading_view.setVisible(enabled)
        self._reading_background.setVisible(enabled)
        self._reading_options.setEnabled(enabled)
        self._reading_options_opacity.setOpacity(1.0 if enabled else 0.35)
        self._reading_toggle.blockSignals(True)
        self._reading_toggle.setChecked(enabled)
        self._reading_toggle.blockSignals(False)
        if persist:
            self._settings["reading_view"] = enabled
            save = config.save_focus_mode_settings if self.mode == "focus" else config.save_audience_mode_settings
            save(self._settings)
        self._focus_active_surface()
        # Let shortcut dispatch and deferred layout finish before restoring
        # focus, so scrolling keys reach the newly visible surface.
        QTimer.singleShot(0, self._focus_active_surface)

    def _focus_active_surface(self) -> None:
        if self._reading_toggle.isChecked():
            self.reading_view.browser.setFocus(Qt.ShortcutFocusReason)
        else:
            self.editor.setFocus(Qt.ShortcutFocusReason)

    def _build_audience_tools_in_header(self, header: QHBoxLayout) -> None:
        """Add audience mode tools directly to the header bar."""
        def _btn(text: str, tooltip: str, handler):
            btn = QToolButton()
            btn.setText(text)
            btn.setToolTip(tooltip)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setStyleSheet(self._mode_button_style())
            btn.clicked.connect(handler)
            header.addWidget(btn, 0, Qt.AlignRight | Qt.AlignVCenter)
            return btn

        _btn("A+", "Increase text size (Ctrl+Alt+=)", lambda: self._adjust_font_scale(0.05))
        _btn("A-", "Decrease text size (Ctrl+Alt+-)", lambda: self._adjust_font_scale(-0.05))

    def _build_focus_tools_in_header(self, header: QHBoxLayout) -> None:
        """Add focus mode tools directly to the header bar."""
        def _btn(text: str, tooltip: str, handler):
            btn = QToolButton()
            btn.setText(text)
            btn.setToolTip(tooltip)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setStyleSheet(self._mode_button_style())
            btn.clicked.connect(handler)
            header.addWidget(btn, 0, Qt.AlignRight | Qt.AlignVCenter)
            return btn

        _btn("A+", "Increase text size", lambda: self._adjust_font_scale(0.05))
        _btn("A-", "Decrease text size", lambda: self._adjust_font_scale(-0.05))

    def _build_ai_button(self) -> Optional[QToolButton]:
        ai_path = Path(__file__).resolve().parents[2] / "assets" / "ai.svg"
        if not ai_path.exists():
            return None
        btn = QToolButton()
        btn.setAutoRaise(True)
        icon = self._tinted_icon(ai_path, size=18)
        if icon:
            btn.setIcon(icon)
        btn.setIconSize(QSize(18, 18))
        btn.setToolTip("AI assist (one-shot)")
        btn.setCursor(Qt.PointingHandCursor)
        palette = QApplication.palette()
        btn.setStyleSheet(
            "QToolButton { padding: 4px 6px; color: "
            f"{theme_value('mode_window.mode_toggle.text', palette.color(QPalette.Text).name())}; background: "
            f"{theme_value('mode_window.mode_toggle.bg', palette.color(QPalette.Button).name())}; "
            "border: 1px solid "
            f"{theme_value('mode_window.mode_toggle.border', palette.color(QPalette.Mid).name())}; "
            "border-radius: 8px; "
            "} "
            "QToolButton:hover { background: "
            f"{theme_value('mode_window.mode_toggle.bg_hover', palette.color(QPalette.AlternateBase).name())}; "
            "}"
        )
        btn.clicked.connect(self._open_ai_assist)
        return btn

    def _build_window_button(self, icon_name: str, tooltip: str) -> Optional[QToolButton]:
        icon_path = Path(__file__).resolve().parents[2] / "assets" / icon_name
        if not icon_path.exists():
            return None
        btn = QToolButton()
        btn.setAutoRaise(True)
        icon = self._tinted_icon(icon_path, size=16)
        btn.setIcon(icon if icon else QIcon(str(icon_path)))
        btn.setIconSize(QSize(16, 16))
        btn.setToolTip(tooltip)
        btn.setCursor(Qt.PointingHandCursor)
        palette = QApplication.palette()
        btn.setStyleSheet(
            "QToolButton { padding: 4px 6px; color: "
            f"{theme_value('mode_window.mode_toggle.text', palette.color(QPalette.Text).name())}; background: "
            f"{theme_value('mode_window.mode_toggle.bg', palette.color(QPalette.Button).name())}; "
            "border: 1px solid "
            f"{theme_value('mode_window.mode_toggle.border', palette.color(QPalette.Mid).name())}; "
            "border-radius: 8px; "
            "} "
            "QToolButton:hover { background: "
            f"{theme_value('mode_window.mode_toggle.bg_hover', palette.color(QPalette.AlternateBase).name())}; "
            "}"
        )
        return btn

    def _mode_button_style(self) -> str:
        palette = QApplication.palette()
        text_default = palette.color(QPalette.ButtonText).name()
        bg_default = palette.color(QPalette.Button).name()
        border_default = palette.color(QPalette.Mid).name()
        hover_default = palette.color(QPalette.AlternateBase).name()
        return (
            "QToolButton { padding: 4px 8px; color: "
            f"{theme_value('mode_window.mode_button.text', text_default)}; background: "
            f"{theme_value('mode_window.mode_button.bg', bg_default)}; "
            "border: 1px solid "
            f"{theme_value('mode_window.mode_button.border', border_default)}; "
            "border-radius: 6px; font-weight: "
            f"{theme_value('mode_window.mode_button.font_weight', 600)}; margin-right: 4px; "
            "} "
            "QToolButton:hover { background: "
            f"{theme_value('mode_window.mode_button.bg_hover', hover_default)}; "
            "}"
        )

    def _tinted_icon(self, path: Path, size: int = 16) -> Optional[QIcon]:
        try:
            icon = QIcon(str(path))
            pm = icon.pixmap(size, size)
            if pm.isNull():
                return None
            window_color = self.palette().color(QPalette.Window)
            tint = (
                theme_color("mode_window.icon_tint.light", "#111111")
                if window_color.lightness() > 128
                else theme_color("mode_window.icon_tint.dark", "#f5f5f5")
            )
            colored = QPixmap(pm.size())
            colored.fill(Qt.transparent)
            painter = QPainter(colored)
            painter.drawPixmap(0, 0, pm)
            painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
            painter.fillRect(colored.rect(), tint)
            painter.end()
            return QIcon(colored)
        except Exception:
            return None

    def _wire_shortcuts(self) -> None:
        def _add_shortcut(seq: QKeySequence | Qt.Key, handler) -> QShortcut:
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WindowShortcut)
            sc.setEnabled(False)  # Enabled once overlay reports ready
            sc.activated.connect(handler)
            self._shortcuts.append(sc)
            return sc

        # Treat both mode hotkeys as toggles while overlay is open.
        _add_shortcut("Ctrl+Alt+F", self._request_close)
        _add_shortcut("Ctrl+Alt+A", self._request_close)
        _add_shortcut("Ctrl+Space", self._reading_toggle.toggle)
        _add_shortcut("Meta+Space", self._reading_toggle.toggle)

        if self.mode == "audience":
            _add_shortcut("Ctrl+Alt+=", lambda: self._adjust_font_scale(0.05))
            _add_shortcut("Ctrl+Alt+-", lambda: self._adjust_font_scale(-0.05))
            _add_shortcut("Ctrl+Alt+H", self._toggle_paragraph_highlight)
            _add_shortcut("Ctrl+Alt+S", self._toggle_soft_scroll)
            _add_shortcut("Ctrl+Alt+C", self._toggle_halo_mode)
            _add_shortcut(Qt.Key_Control, self._toggle_halo_mode)
        _add_shortcut("Ctrl+D", self._insert_date)
        _add_shortcut("Ctrl+F", lambda: self._show_find_bar(replace=False, backwards=False))
        _add_shortcut("Ctrl+H", lambda: self._show_find_bar(replace=True, backwards=False))
        _add_shortcut("Ctrl+Alt+T", self._request_heading_picker_popup)

    def _open_ai_assist(self, *, insert_pos: Optional[int] = None) -> None:
        if not config.load_enable_ai_chats():
            self._status_message("Enable AI Chats in Preferences to use AI assist.")
            return
        if self._read_only:
            self._status_message("Cannot use AI assist while read-only.")
            return
        cursor = self.editor.textCursor()
        selection_text = ""
        has_selection = cursor.hasSelection()
        if has_selection:
            selection_text = cursor.selectedText().replace("\u2029", "\n")
        try:
            from .ai_chat_panel import ServerManager
        except Exception:
            self._status_message("AI worker unavailable.")
            return
        try:
            from .one_shot_overlay import OneShotPromptOverlay, selection_replacement_handler
        except Exception:
            self._status_message("One-Shot overlay unavailable.")
            return

        server_config: dict = {}
        try:
            default_server_name = config.load_default_ai_server()
        except Exception:
            default_server_name = None
        try:
            server_mgr = ServerManager()
            if default_server_name:
                server_cfg = server_mgr.get_server(default_server_name)
                if server_cfg:
                    server_config = server_cfg
        except Exception:
            server_config = {}
        if not server_config:
            self._status_message("No AI server configured.")
            return

        try:
            default_model_name = config.load_default_ai_model()
        except Exception:
            default_model_name = None
        model = default_model_name or server_config.get("default_model") or "gpt-3.5-turbo"

        doc = self.editor.document()
        if has_selection:
            start_pos = cursor.selectionStart()
            end_pos = cursor.selectionEnd()
        else:
            pos = insert_pos if insert_pos is not None else cursor.position()
            start_pos = pos
            end_pos = pos

        captured_cursor = QTextCursor(doc)
        captured_cursor.setPosition(start_pos)
        captured_cursor.setPosition(end_pos, QTextCursor.KeepAnchor)
        _accept_insert = selection_replacement_handler(self.editor, captured_cursor)

        system_prompt = _load_one_shot_prompt()
        overlay = OneShotPromptOverlay(
            parent=self,
            server_config=server_config,
            model=model,
            system_prompt=system_prompt,
            on_accept=_accept_insert,
        )
        try:
            self._one_shot_overlay = overlay
        except Exception:
            pass
        try:
            self.editor.push_focus_lost_suppression()
        except Exception:
            try:
                setattr(self.editor, "_suppress_focus_lost_once", True)
            except Exception:
                pass

        def _overlay_cleanup() -> None:
            try:
                self.editor.pop_focus_lost_suppression()
            except Exception:
                pass
            try:
                setattr(self, "_one_shot_overlay", None)
            except Exception:
                pass

        try:
            overlay.finished.connect(lambda *_: _overlay_cleanup())
        except Exception:
            pass
        try:
            geo = self.geometry()
            overlay.move(geo.center() - overlay.rect().center())
        except Exception:
            pass
        if selection_text:
            overlay.open_with_selection(selection_text)
        else:
            overlay.show()

    # ------------------------------------------------------------------ Behavior
    def _apply_mode_styling(self) -> None:
        base_font: QFont = self._base_editor.font()
        palette = QApplication.palette()
        bg_value = (
            theme_value("mode_window.editor.focus_bg", palette.color(QPalette.Base).name())
            if self.mode == "focus"
            else theme_value("mode_window.editor.audience_bg", palette.color(QPalette.Base).name())
        )
        palette_bg = QColor(str(bg_value))
        if not palette_bg.isValid():
            palette_bg = palette.color(QPalette.Base)
        text_color_value = theme_value("mode_window.editor.text", palette.color(QPalette.Text).name())
        text_color = QColor(str(text_color_value))
        if not text_color.isValid() or self._color_contrast_ratio(text_color, palette_bg) < 4.5:
            text_color = palette.color(QPalette.Text)
        selection_bg_value = theme_value("mode_window.editor.selection_bg", palette.color(QPalette.Highlight).name())
        selection_bg = QColor(str(selection_bg_value))
        if not selection_bg.isValid():
            selection_bg = palette.color(QPalette.Highlight)
        padding = "28px 40px" if self.mode == "focus" else "38px 72px"
        scaled_size = int(self._base_font_size * self._font_scale)
        # A hidden editor has not necessarily had its stylesheet polished yet.
        # Reading startup must see the mode font immediately, before first show.
        mode_font = QFont(self.editor.font())
        mode_font.setFamily(self._base_font_family)
        mode_font.setPointSize(scaled_size)
        self.editor.setFont(mode_font)
        self.editor.set_font_point_size(scaled_size)
        pal = self.editor.palette()
        pal.setColor(QPalette.Base, palette_bg)
        pal.setColor(QPalette.Text, text_color)
        pal.setColor(QPalette.Highlight, selection_bg)
        # Reading theme colors follow this mode's editor palette.
        self.reading_view.set_theme_palette(pal)
        self.editor.setPalette(pal)
        try:
            viewport = self.editor.viewport()
            viewport.setPalette(pal)
            viewport.setAutoFillBackground(True)
        except Exception:
            pass
        self.editor.setStyleSheet(
            f"QTextEdit {{ background: {palette_bg.name()}; color: {text_color.name()}; padding: {padding};"
            " border: none; selection-background-color: "
            f"{selection_bg.name()}; "
            f" font-family: '{self._base_font_family}'; font-size: {scaled_size}pt; }}"
        )
        try:
            sb = self.editor.verticalScrollBar()
            _mode_debug_log(
                "apply_mode_styling",
                mode=self.mode,
                bg=palette_bg.name(),
                text=text_color.name(),
                selection=selection_bg.name(),
                font_family=self._base_font_family,
                font_size=scaled_size,
                doc_len=len(self.editor.toPlainText()),
                scroll=sb.value() if sb else None,
                scroll_max=sb.maximum() if sb else None,
                updates=self.editor.updatesEnabled(),
                suppress_paint=getattr(self.editor, "_suppress_paint", None),
                suppress_depth=getattr(self.editor, "_suppress_paint_depth", None),
                suppress_link_scan=getattr(self.editor, "_suppress_link_scan", None),
                overlay_transition=getattr(self.editor, "_overlay_transition", None),
                cursor_blocked=getattr(self.editor, "_cursor_events_blocked", None),
                load_guard=getattr(type(self.editor), "_LOAD_GUARD_DEPTH", None),
                cursor_rect=(self.editor.cursorRect().x(), self.editor.cursorRect().y(), self.editor.cursorRect().height()),
            )
        except Exception:
            pass
        self._update_vi_badge(self.editor._vi_insert_mode if hasattr(self.editor, "_vi_insert_mode") else False)
        if self._initial_cursor is not None:
            try:
                cursor = self.editor.textCursor()
                cursor.setPosition(max(0, int(self._initial_cursor)))
                self.editor.setTextCursor(cursor)
                # Defer scroll until after window is fully shown and layout is complete
                QTimer.singleShot(100, self._safe_ensure_cursor_visible)
            except Exception:
                pass

        if self.mode == "focus" and self._settings.get("center_column", True):
            self._apply_center_column(int(self._settings.get("max_column_width_chars", 80)))
        if self.mode == "audience" and self._settings.get("center_column", True):
            self._apply_center_column(int(self._settings.get("max_column_width_chars", 120)))
        if self.mode == "focus" and self._settings.get("paragraph_focus", False):
            self._update_paragraph_highlight()
        if self.mode == "audience" and self._settings.get("paragraph_highlight", True):
            self._update_paragraph_highlight()
        if self.mode == "audience" and self._settings.get("cursor_spotlight", True):
            self._update_cursor_halo()
        else:
            self._cursor_halo.hide()

    def _safe_ensure_cursor_visible(self) -> None:
        try:
            if not getattr(self, "_ready", True):
                return
            if not self.isVisible():
                return
            self.editor.ensureCursorVisible()
        except Exception:
            pass

    def _toggle_window_mode(self) -> None:
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() != QEvent.WindowStateChange or not hasattr(self, "_window_button"):
            return
        # Also follow native macOS green-button / Escape transitions. Minimize
        # preserves the state to return to when the window is restored.
        if not self.isMinimized():
            self._windowed = not self.isFullScreen()
            if self._window_button is not None:
                self._window_button.setToolTip("Enter full screen" if self._windowed else "Exit full screen")
                self._set_window_button_icon("maximize.svg" if self._windowed else "minimize.svg")

    def _set_window_button_icon(self, icon_name: str) -> None:
        if not hasattr(self, "_window_button") or not self._window_button:
            return
        icon_path = Path(__file__).resolve().parents[2] / "assets" / icon_name
        if not icon_path.exists():
            return
        icon = self._tinted_icon(icon_path, size=16)
        if icon:
            self._window_button.setIcon(icon)

    def _sync_vi_insert_from_base(self) -> None:
        if not config.load_vi_mode_enabled():
            return
        if not hasattr(self._base_editor, "_vi_insert_mode"):
            return
        if getattr(self._base_editor, "_read_only_mode", False):
            return
        insert_active = bool(getattr(self._base_editor, "_vi_insert_mode", False))
        if insert_active:
            try:
                self.editor._enter_vi_insert_mode()
                return
            except Exception:
                pass
        try:
            self.editor._enter_vi_navigation_mode()
        except Exception:
            try:
                self.editor._handle_vi_escape()
            except Exception:
                pass

    def _sync_vi_insert_to_base(self) -> None:
        if not config.load_vi_mode_enabled():
            return
        if not hasattr(self.editor, "_vi_insert_mode"):
            return
        insert_active = bool(getattr(self.editor, "_vi_insert_mode", False))
        if insert_active and not getattr(self._base_editor, "_read_only_mode", False):
            try:
                self._base_editor._enter_vi_insert_mode()
                return
            except Exception:
                pass
        try:
            self._base_editor._enter_vi_navigation_mode()
        except Exception:
            try:
                self._base_editor._handle_vi_escape()
            except Exception:
                pass

    def _apply_center_column(self, max_chars: int) -> None:
        max_chars = max(40, max_chars)
        metrics = self.editor.fontMetrics()
        width = int(metrics.horizontalAdvance("M") * max_chars) + 48
        self.editor.setMaximumWidth(width)
        self.editor.setMinimumWidth(min(width, 760))
        try:
            self.editor.parentWidget().layout().setAlignment(self.editor, Qt.AlignHCenter)
        except Exception:
            pass

    def _update_paragraph_highlight(self) -> None:
        if not getattr(self, "_ready", False) or self._should_block_highlight():
            return
        # Prevent recursion
        if getattr(self, '_highlight_guard', False):
            return
        self._highlight_guard = True
        enable = (
            (self.mode == "focus" and self._settings.get("paragraph_focus", False))
            or (self.mode == "audience" and self._settings.get("paragraph_highlight", True))
        )
        if self.editor._vi_mode_active and self.editor._vi_cursor_style == "line":
            enable = False
        selections = [s for s in self.editor.extraSelections() if s.format.property(self._HIGHLIGHT_KEY) is None]
        if not enable:
            try:
                self.editor.setExtraSelections(selections)
            finally:
                self._highlight_guard = False
            return
        cursor = self.editor.textCursor()
        try:
            cursor.select(QTextCursor.BlockUnderCursor)
        except Exception:
            self._highlight_guard = False
            return
        extra = QTextEdit.ExtraSelection()
        extra.cursor = cursor
        color = (
            theme_color("mode_window.cursor_line.focus_bg", "#24466b")
            if self.mode == "focus"
            else theme_color("mode_window.cursor_line.audience_bg", "#1d4b80")
        )
        color.setAlpha(
            int(
                theme_value(
                    "mode_window.cursor_line.audience_alpha" if self.mode == "audience" else "mode_window.cursor_line.focus_alpha",
                    110 if self.mode == "audience" else 90,
                )
            )
        )
        extra.format.setForeground(
            theme_color("mode_window.cursor_line.text", QApplication.palette().color(QPalette.Text).name())
        )
        extra.format.setBackground(color)
        extra.format.setProperty(self._HIGHLIGHT_KEY, True)
        try:
            extra.format.setProperty(QTextFormat.FullWidthSelection, True)
        except Exception:
            pass
        selections.append(extra)
        try:
            self.editor.setExtraSelections(selections)
        finally:
            self._highlight_guard = False

    def _update_cursor_halo(self) -> None:
        if self.mode != "audience" or not self._settings.get("cursor_spotlight", True):
            self._cursor_halo.hide()
            return
        rect = self.editor.cursorRect()
        center = rect.center()
        if self._halo_rect_mode:
            half = self._cursor_halo._diameter // 2
            self._cursor_halo.resize(self.editor.viewport().width(), 32)
            self._cursor_halo.move(0, rect.center().y() - 16)
        else:
            self._cursor_halo.resize(self._cursor_halo._diameter, self._cursor_halo._diameter)
            self._cursor_halo.set_center(center)
        self._cursor_halo.show()
        self._cursor_halo.raise_()

    def _should_block_highlight(self) -> bool:
        try:
            if getattr(self.editor, "_cursor_events_blocked", False):
                return True
            if getattr(type(self.editor), "_LOAD_GUARD_DEPTH", 0) > 0:
                return True
        except Exception:
            return True
        return False

    def _show_find_bar(self, *, replace: bool, backwards: bool, seed: Optional[str] = None) -> None:
        if self._reading_toggle.isChecked():
            self.reading_view.show_find()
            return
        query = (seed or "").strip()
        if not query:
            query = self.editor.last_search_query()
        self._find_bar.show_bar(replace=replace, query=query or "", backwards=backwards)

    def _on_editor_find_requested(self, replace_mode: bool, backwards: bool, seed_query: str) -> None:
        self._show_find_bar(replace=replace_mode, backwards=backwards, seed=seed_query)

    def _on_find_next_requested(self, query: str, backwards: bool, case_sensitive: bool) -> None:
        search_query = (query or "").strip() or (self.editor.last_search_query() or "").strip()
        if not search_query:
            self._status_message("Enter text to find.", 2000)
            self._find_bar.focus_query()
            return
        self._find_bar.query_edit.setText(search_query)
        self.editor.search_find_next(search_query, backwards=backwards, wrap=True, case_sensitive=case_sensitive)

    def _on_replace_requested(self, replacement: str) -> None:
        self.editor.search_replace_current(replacement)

    def _on_replace_all_requested(self, query: str, replacement: str, case_sensitive: bool) -> None:
        search_query = query.strip() or self.editor.last_search_query()
        if not search_query:
            self._status_message("Enter text to find.", 2000)
            self._find_bar.focus_query()
            return
        self.editor.search_replace_all(search_query, replacement, case_sensitive=case_sensitive)

    def _soft_autoscroll(self) -> None:
        if not self._ready or self.mode != "audience" or not self._settings.get("soft_autoscroll", True):
            return
        sb = self.editor.verticalScrollBar()
        viewport = self.editor.viewport()
        rect = self.editor.cursorRect()
        if not sb or not viewport:
            return
        if self._scroll_anim and self._scroll_anim.state() == QPropertyAnimation.Running:
            return
        height = viewport.height()
        top_threshold_px = max(2, int(height * 0.05))
        bottom_margin_px = 48  # Keep in sync with MarkdownEditor._ensure_cursor_margin
        bottom_threshold_px = max(top_threshold_px, bottom_margin_px + 4)
        target_value = None
        top_edge = rect.top()
        bottom_edge = height - rect.bottom()
        if bottom_edge < bottom_threshold_px or top_edge < top_threshold_px:
            desired_top = height // 2 - rect.height() // 2
            delta = int(rect.top() - desired_top)
            target_value = sb.value() + delta
        if target_value is None:
            return
        target_value = max(sb.minimum(), min(sb.maximum(), int(target_value)))
        if target_value == sb.value():
            return
        if self._scroll_anim is None:
            self._scroll_anim = QPropertyAnimation(sb, b"value", self)
            self._scroll_anim.setDuration(220)
        elif self._scroll_anim.state() == QPropertyAnimation.Running:
            self._scroll_anim.stop()
        self._scroll_anim.setStartValue(sb.value())
        self._scroll_anim.setEndValue(target_value)
        self._scroll_anim.start()

    def _typewriter_scroll(self) -> None:
        if not self._ready or self.mode != "focus" or not self._settings.get("typewriter_scrolling", False):
            return
        sb = self.editor.verticalScrollBar()
        viewport = self.editor.viewport()
        rect = self.editor.cursorRect()
        if not sb or not viewport:
            return
        target_center = viewport.height() // 2
        delta = rect.center().y() - target_center
        if abs(delta) > 6:
            sb.setValue(max(sb.minimum(), min(sb.maximum(), sb.value() + delta)))

    def _adjust_font_scale(self, delta: float) -> None:
        self._font_scale = max(1.0, min(2.5, self._font_scale + delta))
        self._apply_mode_styling()
        if self._reading_toggle.isChecked():
            line, y = self.reading_view.reading_view_position()
            self.reading_view.match_editor_layout(self.editor)
            self.reading_view.set_markdown(self.editor.to_markdown(),
                                          base_directory=self.reading_view.base_directory,
                                          source_line=line, anchor_global_y=y)
        if self.mode == "audience":
            settings = config.load_audience_mode_settings()
            settings["font_scale"] = self._font_scale
            config.save_audience_mode_settings(settings)

    def _toggle_paragraph_highlight(self) -> None:
        if self.mode == "focus":
            self._settings["paragraph_focus"] = not bool(self._settings.get("paragraph_focus", False))
            config.save_focus_mode_settings(self._settings)
        else:
            self._settings["paragraph_highlight"] = not bool(self._settings.get("paragraph_highlight", True))
            config.save_audience_mode_settings(self._settings)
        self._update_paragraph_highlight()

    def _toggle_soft_scroll(self) -> None:
        if self.mode != "audience":
            return
        self._settings["soft_autoscroll"] = not bool(self._settings.get("soft_autoscroll", True))
        config.save_audience_mode_settings(self._settings)
        if hasattr(self, "_scroll_btn"):
            self._scroll_btn.setText("S*" if self._settings["soft_autoscroll"] else "S")

    def _jump_to_heading(self) -> None:
        headings = self._heading_provider() or []
        if not headings:
            return
        # Choose the closest heading after the current cursor
        cursor_pos = self.editor.textCursor().position()
        candidates = sorted(headings, key=lambda h: abs(h.get("position", 0) - cursor_pos))
        target = candidates[0]
        pos = int(target.get("position", cursor_pos))
        cursor = self.editor.textCursor()
        cursor.setPosition(max(0, pos))
        self.editor.setTextCursor(cursor)
        self.editor.setFocus(Qt.ShortcutFocusReason)

    def _locate_in_page_tree(self) -> None:
        locate = getattr(self._owner, "_locate_page_in_tree", None)
        if callable(locate):
            path = self._page_path
            if self.close():
                QTimer.singleShot(0, lambda: locate(path))

    def _show_editor_context_menu(self, pos) -> None:
        """Show context menu with Edit operations matching main window."""
        from PySide6.QtWidgets import QMenu
        
        # Get standard context menu (Undo, Redo, Cut, Copy, Paste, Delete, Select All)
        base_menu = self.editor.createStandardContextMenu()
        
        # Install custom copy actions (sanitized Copy + Copy As Markdown)
        try:
            if hasattr(self.editor, '_install_copy_actions'):
                self.editor._install_copy_actions(base_menu)
        except Exception:
            pass

        anchor = self.editor.viewport().mapToGlobal(pos)
        self.editor._add_task_actions_menu(
            base_menu, self.editor.cursorForPosition(pos), anchor,
        )

        ai_action = QAction("AI assist...", self)
        ai_action.triggered.connect(self._open_ai_assist)
        base_menu.addSeparator()
        base_menu.addAction(ai_action)
        
        # Show the menu
        base_menu.exec(anchor)

    def _task_context_menu(self, block_number: int, anchor_pos):
        owner = self._owner
        if owner is None or not hasattr(owner, "_main_editor_task_context_menu"):
            return None
        return owner._main_editor_task_context_menu(
            block_number, anchor_pos, editor=self.editor, page_path=self._page_path,
            parent=self, prepare=self._save_task_buffer,
        )

    def _save_task_buffer(self) -> bool:
        """Persist the visible buffer before the shared task service changes it."""
        owner = self._owner
        if self._read_only or owner is None or owner.current_path != self._page_path:
            return False
        markdown = self.editor.to_markdown()
        if self._base_editor.to_markdown() != markdown:
            self._base_editor.set_markdown(markdown)
            self._base_editor.document().setModified(True)
        if owner._dirty_flag or self._base_editor.document().isModified():
            owner._save_current_file(
                auto=True, reason="mode task context action", force=True,
                allow_when_suspended=True,
            )
        if owner._dirty_flag or self._base_editor.document().isModified():
            QMessageBox.warning(self, "Task update blocked", "Save the page before changing this task.")
            return False
        return True

    def _reload_after_task_mutation(self) -> None:
        """Refresh both buffers without closing or activating another window."""
        owner = self._owner
        if owner is None or owner.current_path != self._page_path:
            return
        try:
            response = owner.http.post("/api/file/read", json={"path": self._page_path})
            response.raise_for_status()
            payload = response.json()
            content = payload["content"]
        except Exception as exc:
            QMessageBox.warning(self, "Task refresh failed", str(exc))
            return
        suspended = owner._suspend_autosave
        owner._suspend_autosave = True
        try:
            for editor in (self._base_editor, self.editor):
                cursor = editor.textCursor()
                position, anchor = cursor.position(), cursor.anchor()
                scroll = editor.verticalScrollBar().value()
                editor.set_markdown(content)
                cursor = editor.textCursor()
                limit = editor.document().characterCount() - 1
                cursor.setPosition(min(anchor, limit))
                cursor.setPosition(min(position, limit), QTextCursor.KeepAnchor)
                editor.setTextCursor(cursor)
                editor.verticalScrollBar().setValue(scroll)
                editor.document().setModified(False)
            owner._update_page_revision(self._page_path, payload)
            owner._last_saved_content = self._base_editor.to_markdown()
            owner._dirty_flag = False
            self._overlay_initial_markdown = self.editor.to_markdown()
            self._base_markdown_on_open = self._overlay_initial_markdown
            self._base_doc_was_modified = False
        finally:
            owner._suspend_autosave = suspended

    # ------------------------------------------------------------------ Events
    def resizeEvent(self, event):  # type: ignore[override]
        super().resizeEvent(event)
        self._position_overlays()

    def eventFilter(self, obj, event):  # type: ignore[override]
        if obj is self.editor.viewport() and event.type() == QEvent.Resize:
            self._position_overlays()
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):  # type: ignore[override]
        if event.modifiers() == (Qt.ControlModifier | Qt.AltModifier) and event.key() in (
            Qt.Key_F,
            Qt.Key_A,
        ):
            self._request_close()
            event.accept()
            return
        super().keyPressEvent(event)

    def _position_overlays(self) -> None:
        if not hasattr(self, "_cursor_halo") or self._cursor_halo is None:
            return
        if self._cursor_halo.isVisible():
            self._update_cursor_halo()

    def _on_cursor_moved(self) -> None:
        if getattr(self, "_ready", False) and not self._should_block_highlight():
            self._update_paragraph_highlight()
            self._update_cursor_halo()
            self._soft_autoscroll()
            self._typewriter_scroll()

    def _on_editor_text_changed(self) -> None:
        if self.mode == "audience" and self._settings.get("paragraph_highlight", True):
            if getattr(self, "_ready", False) and not self._should_block_highlight():
                self._update_paragraph_highlight()

    def _show_tools(self) -> None:
        # Tools are now always visible in header - just update halo
        if self.mode == "audience" and self._halo_rect_mode:
            self._update_cursor_halo()

    def _handle_heading_picker_request(self, global_point, prefer_above: bool) -> None:
        """Handle Ctrl+Alt+T heading picker request from editor - show filterable picker."""
        self._show_filterable_heading_picker(global_point, prefer_above)

    def _request_heading_picker_popup(self) -> None:
        cursor_rect = self.editor.cursorRect()
        viewport = self.editor.viewport()
        prefer_above = False
        try:
            prefer_above = cursor_rect.center().y() > (viewport.height() // 2)
        except Exception:
            prefer_above = False
        global_point = viewport.mapToGlobal(cursor_rect.bottomLeft())
        self._show_filterable_heading_picker(global_point, prefer_above)

    def _show_filterable_heading_picker(self, global_pos, prefer_above: bool = False) -> None:
        """Show the filterable heading picker."""
        headings = self._heading_provider() or []
        if not headings:
            return
        is_windows = os.name == "nt"
        line_edit_padding = "1px 5px" if is_windows else "4px 6px"
        item_padding = "1px 5px" if is_windows else "4px 6px"
        layout_margins = (6, 5, 6, 5) if is_windows else (8, 8, 8, 8)
        layout_spacing = 3 if is_windows else 6
        hr_height = 1 if is_windows else 3
        hr_margin = "0 5px" if is_windows else "0 8px"
        selected_bg = theme_value(
            "mode_window.picker_popup.list_selected_bg",
            "rgba(90,161,255,80)",
        )
        try:
            accent = config.load_vault_accent_color()
            if accent:
                color = QColor(accent)
                if color.isValid():
                    selected_bg = color.name()
        except Exception:
            pass
        # Dispose any existing picker
        if hasattr(self, "_heading_picker") and self._heading_picker:
            try:
                self._heading_picker.close()
            except Exception:
                pass
        popup = QWidget(self, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        popup.setStyleSheet(
            "QWidget { background: "
            f"{theme_value('mode_window.picker_popup.bg', 'rgba(32,32,32,240)')}; "
            "border: 1px solid "
            f"{theme_value('mode_window.picker_popup.border', '#666666')}; "
            "border-radius: 6px; }"
            "QLineEdit { border: 1px solid "
            f"{theme_value('mode_window.picker_popup.input_border', '#777777')}; "
            f"border-radius: 4px; padding: {line_edit_padding}; min-height: 0px; }}"
            "QListWidget { background: transparent; color: "
            f"{theme_value('mode_window.picker_popup.list_text', '#f5f5f5')}; border: none; }}"
            f"QListWidget::item {{ padding: {item_padding}; }}"
            "QListWidget::item:selected { background: "
            f"{selected_bg}; }}"
        )
        layout = QVBoxLayout(popup)
        layout.setContentsMargins(*layout_margins)
        layout.setSpacing(layout_spacing)
        filter_edit = QLineEdit(popup)
        filter_edit.setPlaceholderText("Filter headings…")
        list_widget = QListWidget(popup)
        list_widget.setSpacing(0)
        layout.addWidget(filter_edit)
        layout.addWidget(list_widget, 1)

        hr_line_color = theme_value("markdown_editor.syntax.hr_line", "#60656f")

        def populate(query: str = "") -> None:
            list_widget.clear()
            needle = query.lower().strip()
            # Two-pass: collect visible items, then render with HR dedup
            visible: list[dict] = []
            for h in headings:
                if h.get("type") == "hr":
                    visible.append(h)
                    continue
                title = h.get("title") or "(heading)"
                if needle and needle not in title.lower():
                    continue
                visible.append(h)
            # Strip leading/trailing HRs and collapse consecutive HRs
            heading_since_last_hr = False
            pending_hr = False
            for h in visible:
                if h.get("type") == "hr":
                    if heading_since_last_hr:
                        pending_hr = True
                    continue
                # Flush a pending HR divider before this heading
                if pending_hr:
                    item = QListWidgetItem()
                    item.setFlags(Qt.NoItemFlags)
                    item.setSizeHint(QSize(0, hr_height))
                    list_widget.addItem(item)
                    line_frame = QFrame()
                    line_frame.setFrameShape(QFrame.HLine)
                    line_frame.setFixedHeight(hr_height)
                    line_frame.setStyleSheet(f"color: {hr_line_color}; margin: {hr_margin};")
                    list_widget.setItemWidget(item, line_frame)
                    pending_hr = False
                title = h.get("title") or "(heading)"
                line = h.get("line", 1)
                level = max(1, min(5, int(h.get("level", 1))))
                indent = "    " * (level - 1)
                item = QListWidgetItem(f"{indent}{title}  (line {line})")
                item.setData(Qt.UserRole, h)
                list_widget.addItem(item)
                heading_since_last_hr = True
            if list_widget.count():
                list_widget.setCurrentRow(0)

        def activate_current() -> None:
            item = list_widget.currentItem()
            if not item:
                popup.close()
                return
            data = item.data(Qt.UserRole) or {}
            try:
                pos = int(data.get("position", 0))
            except Exception:
                pos = 0
            if pos <= 0:
                try:
                    line = int(data.get("line", 1))
                except Exception:
                    line = 1
                block = self.editor.document().findBlockByNumber(max(0, line - 1))
                if block.isValid():
                    pos = block.position()
            cursor = self.editor.textCursor()
            cursor.setPosition(max(0, pos))
            self.editor.setTextCursor(cursor)
            self.editor.ensureCursorVisible()
            self._flash_heading_selection(cursor)
            if self._reading_toggle.isChecked():
                self.reading_view.scroll_to_source_line(cursor.blockNumber() + 1)
            popup.close()
            QTimer.singleShot(0, self._focus_active_surface)

        filter_edit.textChanged.connect(populate)
        list_widget.itemDoubleClicked.connect(lambda *_: activate_current())
        list_widget.itemActivated.connect(lambda *_: activate_current())

        editor_ref = self.editor
        focus_active_surface = self._focus_active_surface

        from PySide6.QtCore import QObject
        class _PickerFilter(QObject):
            @staticmethod
            def _next_selectable(start: int, delta: int) -> int:
                """Find next selectable row, skipping HR dividers."""
                row = start + delta
                count = list_widget.count()
                while 0 <= row < count:
                    item = list_widget.item(row)
                    if item and item.flags() != Qt.NoItemFlags:
                        return row
                    row += delta
                return start

            def eventFilter(self, obj, ev):  # type: ignore[override]
                if ev.type() == QEvent.KeyPress:
                    modifiers = ev.modifiers() & ~Qt.KeypadModifier
                    if ev.key() in (Qt.Key_Return, Qt.Key_Enter):
                        activate_current()
                        return True
                    if ev.key() == Qt.Key_Down and modifiers == Qt.NoModifier:
                        row = self._next_selectable(list_widget.currentRow(), 1)
                        list_widget.setCurrentRow(row)
                        return True
                    if ev.key() == Qt.Key_Up and modifiers == Qt.NoModifier:
                        row = self._next_selectable(list_widget.currentRow(), -1)
                        list_widget.setCurrentRow(row)
                        return True
                    if is_vi_navigation_chord(modifiers):
                        if ev.key() == Qt.Key_J:
                            row = self._next_selectable(list_widget.currentRow(), 1)
                            list_widget.setCurrentRow(row)
                            return True
                        if ev.key() == Qt.Key_K:
                            row = self._next_selectable(list_widget.currentRow(), -1)
                            list_widget.setCurrentRow(row)
                            return True
                    if ev.key() == Qt.Key_Escape:
                        popup.close()
                        if editor_ref:
                            QTimer.singleShot(0, focus_active_surface)
                        return True
                return False

        filt = _PickerFilter(popup)
        filter_edit.installEventFilter(filt)
        list_widget.installEventFilter(filt)
        populate("")

        surface = self.reading_view if self._reading_toggle.isChecked() else self.editor
        page_rect = surface.rect()
        popup_width = min(max(420, int(page_rect.width() * 0.65)), max(420, page_rect.width() - 40))
        popup_height = max(260, int(page_rect.height() * 0.65))
        popup.resize(popup_width, popup_height)
        size = popup.size()
        center = surface.mapToGlobal(page_rect.center())
        top = surface.mapToGlobal(page_rect.topLeft())
        screen = popup_available_geometry(anchor=center, parent=surface)
        x = center.x() - size.width() // 2
        y = top.y() + page_rect.height() // 4
        popup.move(clamp_popup_top_left(QPoint(x, y), size, screen))
        popup.show()
        popup.raise_()
        popup.activateWindow()
        filter_edit.setFocus()
        self._heading_picker = popup

    def _heading_popup_candidates(self) -> list[dict]:
        """Return headings for current page (excluding horizontal rules)."""
        headings = self._heading_provider() or []
        return [h for h in headings if h and h.get("type") != "hr"]

    def _ensure_heading_popup(self) -> None:
        """Create heading popup widget if it doesn't exist."""
        if self._heading_popup is None:
            popup = QWidget(self, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
            popup.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            popup.setStyleSheet(
                "background: "
                f"{theme_value('mode_window.heading_popup.bg', 'rgba(30,30,30,220)')}; "
                "border: 1px solid "
                f"{theme_value('mode_window.heading_popup.border', '#888888')}; "
                "border-radius: 6px; padding: 8px;"
            )
            layout = QVBoxLayout(popup)
            layout.setContentsMargins(12, 8, 12, 8)
            self._heading_popup_label = QLabel(popup)
            self._heading_popup_label.setStyleSheet(
                "color: "
                f"{theme_value('mode_window.heading_popup.label_text', '#f5f5f5')}; "
                "font-weight: bold;"
            )
            layout.addWidget(self._heading_popup_label)
            self._heading_popup_list = QListWidget(popup)
            self._heading_popup_list.setStyleSheet(
                "QListWidget { background: transparent; color: "
                f"{theme_value('mode_window.heading_popup.list_text', '#f5f5f5')}; "
                "border: none; }"
                "QListWidget::item { padding: 4px 6px; }"
                "QListWidget::item:selected { background: "
                f"{theme_value('mode_window.heading_popup.list_selected_bg', 'rgba(255,255,255,40)')}; }}"
            )
            layout.addWidget(self._heading_popup_list)
            self._heading_popup_list.itemActivated.connect(self._activate_heading_popup_selection)
            self._heading_popup = popup

    def _show_heading_popup(self) -> None:
        """Display the heading popup with current items and selection."""
        self._ensure_heading_popup()
        if not self._heading_popup or not self._heading_popup_label or not self._heading_popup_list:
            return
        self._heading_popup_list.clear()
        if self._popup_mode == "heading":
            for heading in self._popup_items:
                title = heading.get("title") or "(heading)"
                line = heading.get("line", 1)
                level = max(1, min(5, int(heading.get("level", 1))))
                indent = "    " * (level - 1)
                item = QListWidgetItem(f"{indent}{title}  (line {line})")
                self._heading_popup_list.addItem(item)
            label = "Headings"
        else:
            return
        if 0 <= self._popup_index < self._heading_popup_list.count():
            self._heading_popup_list.setCurrentRow(self._popup_index)
        self._heading_popup_label.setText(label)
        editor_rect = self.editor.rect()
        top_left = self.editor.mapToGlobal(editor_rect.topLeft())
        popup_width = max(self._heading_popup.sizeHint().width(), editor_rect.width() // 3)
        min_height = int(editor_rect.height() * 0.5)
        popup_height = max(self._heading_popup.sizeHint().height(), min_height)
        x = top_left.x() + editor_rect.width() // 2 - popup_width // 2
        y = top_left.y() + 24
        self._heading_popup.resize(popup_width, popup_height)
        self._heading_popup.move(x, y)
        self._heading_popup.show()
        self._heading_popup.raise_()

    def _cycle_popup(self, mode: str, reverse: bool = False) -> None:
        """Cycle through heading popup items."""
        if mode == "heading":
            items = self._heading_popup_candidates()
        else:
            return
        if not items:
            return
        if self._popup_mode != mode:
            self._popup_items = items
            self._popup_mode = mode
            self._popup_index = 0
        else:
            self._popup_items = items
            if self._popup_index < 0 or self._popup_index >= len(items):
                self._popup_index = 0
            else:
                delta = -1 if reverse else 1
                self._popup_index = (self._popup_index + delta) % len(items)
        self._show_heading_popup()

    def _activate_heading_popup_selection(self) -> None:
        """Navigate to selected heading and hide popup."""
        if not self._popup_items or self._popup_index < 0 or not self._popup_mode:
            self._hide_heading_popup()
            return
        target = self._popup_items[self._popup_index]
        mode = self._popup_mode
        self._hide_heading_popup()
        if mode == "heading" and target:
            try:
                pos = int(target.get("position", 0))
            except Exception:
                pos = 0
            if pos <= 0:
                try:
                    line = int(target.get("line", 1))
                except Exception:
                    line = 1
                block = self.editor.document().findBlockByNumber(max(0, line - 1))
                if block.isValid():
                    pos = block.position()
            cursor = self.editor.textCursor()
            cursor.setPosition(max(0, pos))
            self.editor.setTextCursor(cursor)
            self.editor.ensureCursorVisible()
            self._flash_heading_selection(cursor)

    def _hide_heading_popup(self) -> None:
        """Hide the heading popup and reset state."""
        self._popup_items = []
        self._popup_index = -1
        self._popup_mode = None
        if self._heading_popup:
            self._heading_popup.hide()

    def _flash_heading_selection(self, cursor: QTextCursor) -> None:
        """Briefly highlight the heading line with yellow flash."""
        try:
            sel = QTextEdit.ExtraSelection()
            sel.cursor = cursor
            sel.cursor.clearSelection()
            sel.format.setBackground(self._flash_highlight_color())
            sel.format.setProperty(QTextFormat.FullWidthSelection, True)
            sel.format.setProperty(QTextFormat.UserProperty, 9992)  # Different from _flash_cursor_line
            current = self.editor.extraSelections()
            self.editor.setExtraSelections(current + [sel])

            def clear_flash() -> None:
                try:
                    keep = [
                        s
                        for s in self.editor.extraSelections()
                        if s.format.property(QTextFormat.UserProperty) != 9992
                    ]
                    self.editor.setExtraSelections(keep)
                except Exception:
                    pass

            QTimer.singleShot(220, clear_flash)
        except Exception:
            pass

    def eventFilter(self, obj, event):  # type: ignore[override]
        """Handle Ctrl key release to activate heading popup selection."""
        if (obj is getattr(getattr(self, "reading_view", None), "browser", None) and event.type() == QEvent.KeyPress
                and event.key() == Qt.Key_T and event.modifiers() == Qt.NoModifier):
            self._request_heading_picker_popup()
            return True
        if event.type() == QEvent.KeyRelease:
            if event.key() == Qt.Key_Control and self._popup_items:
                self._activate_heading_popup_selection()
                return True
        # Check if filtering the editor viewport for resize events
        if obj is self.editor.viewport() and event.type() == QEvent.Resize:
            self._position_overlays()
            return False
        return super().eventFilter(obj, event)

    def _page_title(self) -> str:
        if not self._page_path:
            return "Untitled"
        return Path(self._page_path).name or self._page_path

    def _update_window_title(self) -> None:
        mode_label = "Focus" if self.mode == "focus" else "Audience"
        self.setWindowTitle(f"{self._page_title()} ({mode_label})")


    def closeEvent(self, event):  # type: ignore[override]
        if not getattr(self, "_ready", True):
            self._pending_close = True
            event.ignore()
            return
        if self._reading_toggle.isChecked():
            line, _ = self.reading_view.reading_view_position()
            block = self.editor.document().findBlockByNumber(max(0, line - 1))
            if block.isValid():
                self.editor.setTextCursor(QTextCursor(block))
        self._sync_vi_insert_to_base()
        try:
            if not self._read_only:
                overlay_markdown = self.editor.to_markdown()
                overlay_changed = overlay_markdown != getattr(self, "_overlay_initial_markdown", "")
                base_changed_during_overlay = overlay_markdown != getattr(self, "_base_markdown_on_open", "")
                if overlay_changed or base_changed_during_overlay:
                    self._base_editor.set_markdown(overlay_markdown)
                    try:
                        self._base_editor.document().setModified(True)
                    except Exception:
                        pass
                elif getattr(self, "_base_doc_was_modified", False):
                    try:
                        self._base_editor.document().setModified(True)
                    except Exception:
                        pass
        except Exception:
            pass
        self._pending_close = False
        try:
            pos = 0
            try:
                pos = int(self.editor.textCursor().position())
            except Exception:
                pos = 0
            self.closed.emit(self.mode, pos)
        except Exception:
            pass
        try:
            self.editor._suppress_link_scan = False
            self._base_editor._suppress_link_scan = False
            self.editor._suppress_vi_cursor = False
            self._base_editor._suppress_vi_cursor = False
            QTimer.singleShot(0, lambda: setattr(self.editor, "_cursor_events_blocked", False))
            QTimer.singleShot(0, lambda: setattr(self._base_editor, "_cursor_events_blocked", False))
            QTimer.singleShot(0, lambda: setattr(type(self.editor), "_LOAD_GUARD_DEPTH", max(0, getattr(type(self.editor), "_LOAD_GUARD_DEPTH", 0) - 1)))
            self.editor._overlay_transition = False
            self._base_editor._overlay_transition = False
            self.editor._overlay_active = False
            self._base_editor._overlay_active = False
        except Exception:
            pass
        # Restore wrap state on the base editor to avoid leaking overlay changes.
        try:
            self._base_editor.setLineWrapMode(self._base_wrap_mode)
        except Exception:
            pass
        try:
            opt = self._base_editor.document().defaultTextOption()
            opt.setWrapMode(self._base_text_wrap)
            self._base_editor.document().setDefaultTextOption(opt)
        except Exception:
            pass
        try:
            doc = self._base_editor.document()
            doc.setDefaultFont(self._doc_default_font)
        except Exception:
            pass
        try:
            self.editor.document().setDefaultFont(self._doc_default_font)
        except Exception:
            pass
        try:
            self.editor._suppress_link_scan = False
            self._base_editor._suppress_link_scan = False
            self.editor._suppress_vi_cursor = False
            self._base_editor._suppress_vi_cursor = False
        except Exception:
            pass
        try:
            self._base_editor.set_font_point_size(self._base_font_size)
            base_font = self._base_editor.font()
            base_font.setFamily(self._base_font_family)
            self._base_editor.setFont(base_font)
            self._base_editor.setMinimumWidth(self._base_min_width)
            # Always restore to an unconstrained width so the main editor isn't left narrow.
            self._base_editor.setMaximumWidth(getattr(self, "_default_max_width", 16777215))
            self._base_editor.updateGeometry()
        except Exception:
            pass
        try:
            self._base_editor.refresh_theme_styling()
        except Exception:
            pass
        super().closeEvent(event)
        # Flash the main editor cursor line after returning without scrolling.
        QTimer.singleShot(20, lambda: self._flash_cursor_line(self._base_editor))

    def _request_close(self) -> None:
        """Delay closing until the overlay is fully initialized."""
        if not self._ready:
            self._pending_close = True
            return
        self.close()

    def _mark_ready(self) -> None:
        """Mark the window as ready; allow close actions queued during init."""
        self._ready = True
        if hasattr(self, "_close_button") and self._close_button:
            self._close_button.setEnabled(True)
        if self._shortcuts:
            for sc in self._shortcuts:
                try:
                    sc.setEnabled(True)
                except Exception:
                    continue
        try:
            self.ready.emit()
        except Exception:
            pass
        try:
            self.editor._suppress_link_scan = False
            self._base_editor._suppress_link_scan = False
            self.editor._suppress_vi_cursor = False
            self._base_editor._suppress_vi_cursor = False
            self.editor._cursor_events_blocked = False
            self._base_editor._cursor_events_blocked = False
            QTimer.singleShot(0, lambda: setattr(type(self.editor), "_LOAD_GUARD_DEPTH", max(0, getattr(type(self.editor), "_LOAD_GUARD_DEPTH", 0) - 1)))
            self.editor._overlay_transition = False
            self._base_editor._overlay_transition = False
            self.editor._suppress_paint = False
            self.editor._suppress_paint_depth = 0
            self.editor.setUpdatesEnabled(True)
            try:
                self.editor.viewport().update()
                self.editor.viewport().repaint()
            except Exception:
                pass
        except Exception:
            pass
        if self._pending_close:
            self._pending_close = False
            QTimer.singleShot(0, self.close)
        try:
            sb = self.editor.verticalScrollBar()
            viewport = self.editor.viewport()
            _mode_debug_log(
                "mark_ready",
                mode=self.mode,
                ready=self._ready,
                doc_len=len(self.editor.toPlainText()),
                updates=self.editor.updatesEnabled(),
                suppress_paint=getattr(self.editor, "_suppress_paint", None),
                suppress_depth=getattr(self.editor, "_suppress_paint_depth", None),
                suppress_link_scan=getattr(self.editor, "_suppress_link_scan", None),
                overlay_transition=getattr(self.editor, "_overlay_transition", None),
                cursor_blocked=getattr(self.editor, "_cursor_events_blocked", None),
                load_guard=getattr(type(self.editor), "_LOAD_GUARD_DEPTH", None),
                scroll=sb.value() if sb else None,
                scroll_max=sb.maximum() if sb else None,
                viewport_size=(viewport.width(), viewport.height()) if viewport else None,
                cursor_rect=(self.editor.cursorRect().x(), self.editor.cursorRect().y(), self.editor.cursorRect().height()),
                stylesheet=self.editor.styleSheet(),
            )
        except Exception:
            pass
        QTimer.singleShot(0, self._focus_active_surface)

    def _update_vi_badge(self, insert_active: bool) -> None:
        if not hasattr(self, "_vi_badge"):
            return
        if not config.load_vi_mode_enabled():
            self._vi_badge.hide()
            return
        self._vi_badge.show()
        style = (
            "border: 1px solid "
            f"{theme_value('mode_window.vi_badge.border', '#666666')}; "
            "padding: 2px 6px; border-radius: 3px; margin-right: 6px;"
        )
        if insert_active:
            style += (
                " background: "
                f"{theme_value('mode_window.vi_badge.active_bg', '#ffd54d')}; color: "
                f"{theme_value('mode_window.vi_badge.active_text', '#000000')};"
            )
        else:
            style += (
                " background: transparent; color: "
                f"{theme_value('mode_window.vi_badge.inactive_text', '#cbd4e6')};"
            )
        self._vi_badge.setStyleSheet(style)

    def _toggle_halo_mode(self) -> None:
        if self.mode != "audience":
            return
        self._halo_rect_mode = not self._halo_rect_mode
        try:
            if self._halo_rect_mode:
                self._cursor_halo.set_mode("line")
            else:
                self._cursor_halo.set_mode("circle")
        except Exception:
            pass
        self._update_cursor_halo()

    def _scroll_cursor_center(self, tolerance_px: int = 12, animated: bool = True) -> None:
        """Scroll so the existing cursor stays selected but is centered in the viewport."""
        sb = self.editor.verticalScrollBar()
        viewport = self.editor.viewport()
        if not sb or not viewport:
            return
        rect = self.editor.cursorRect()
        target_center = viewport.height() // 2
        delta = rect.center().y() - target_center
        if abs(delta) <= tolerance_px:
            return
        target_value = max(sb.minimum(), min(sb.maximum(), sb.value() + delta))
        if not animated:
            sb.setValue(target_value)
            return
        duration = 260 if self.mode == "audience" else 200
        if self._scroll_anim is None:
            self._scroll_anim = QPropertyAnimation(sb, b"value", self)
        else:
            try:
                self._scroll_anim.stop()
                self._scroll_anim.setTargetObject(sb)
            except Exception:
                pass
        try:
            self._scroll_anim.setDuration(duration)
            self._scroll_anim.setStartValue(sb.value())
            self._scroll_anim.setEndValue(target_value)
            self._scroll_anim.start()
        except Exception:
            sb.setValue(target_value)
        # Cursor/selection already maintained by QTextEdit when scrolling via scrollbar.

    def _flash_cursor_line(self, editor: Optional[MarkdownEditor]) -> None:
        """Briefly flash the line under the cursor to guide the eye."""
        if not editor:
            return
        try:
            cursor = editor.textCursor()
            sel = QTextEdit.ExtraSelection()
            sel.cursor = cursor
            sel.cursor.clearSelection()
            sel.format.setBackground(self._flash_highlight_color())
            sel.format.setProperty(QTextFormat.FullWidthSelection, True)
            sel.format.setProperty(QTextFormat.UserProperty, 9991)
            current = editor.extraSelections()
            editor.setExtraSelections(current + [sel])

            def clear_flash() -> None:
                try:
                    keep = [s for s in editor.extraSelections() if s.format.property(QTextFormat.UserProperty) != 9991]
                    editor.setExtraSelections(keep)
                except Exception:
                    pass

            QTimer.singleShot(220, clear_flash)
        except Exception:
            pass

    def _flash_highlight_color(self) -> QColor:
        accent = None
        try:
            accent = config.load_vault_accent_color()
        except Exception:
            accent = None
        if accent:
            color = QColor(accent)
            if color.isValid():
                return color
        return theme_color("mode_window.highlight.selection_bg", "#ffd54f")

    def _insert_date(self) -> None:
        """Show calendar/date dialog and insert selected date in the overlay editor."""
        if not self._vault_root:
            self._alert_parent("Select a vault before inserting dates.")
            return
        cursor = self.editor.textCursor()
        saved_cursor_pos = cursor.position()
        saved_anchor_pos = cursor.anchor()
        cursor_rect = self.editor.cursorRect()
        anchor = self.editor.viewport().mapToGlobal(cursor_rect.bottomRight() + QPoint(0, 4))
        dlg = DateInsertDialog(self, anchor_pos=anchor)
        result = dlg.exec()
        doc_len = len(self.editor.toPlainText())
        anchor_pos = max(0, min(saved_anchor_pos, doc_len))
        cursor_pos = max(0, min(saved_cursor_pos, doc_len))
        restore_cursor = QTextCursor(self.editor.document())
        restore_cursor.setPosition(anchor_pos)
        restore_cursor.setPosition(
            cursor_pos,
            QTextCursor.KeepAnchor if anchor_pos != cursor_pos else QTextCursor.MoveAnchor,
        )
        self.editor.setTextCursor(restore_cursor)
        if result == QDialog.Accepted:
            text = dlg.selected_date_text()
            if text:
                restore_cursor.insertText(text)
                self.editor.setTextCursor(restore_cursor)
                self._status_message(f"Inserted date: {text}", 3000)

    def _status_message(self, msg: str, duration: int = 2000) -> None:
        parent = self._owner
        try:
            if parent and hasattr(parent, "statusBar"):
                parent.statusBar().showMessage(msg, duration)
        except Exception:
            pass

    def _alert_parent(self, msg: str) -> None:
        parent = self._owner
        try:
            if parent and hasattr(parent, "_alert"):
                parent._alert(msg)
        except Exception:
            pass
