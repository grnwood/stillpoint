"""Standalone Mermaid editor window with split view and rendering."""

from __future__ import annotations

import json
import html
import os
import sys
import textwrap
import threading
import time
import base64
import traceback
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal, QSize, QPointF, QUrl, QByteArray, QBuffer, QIODevice, QMimeData, QEventLoop
from PySide6.QtGui import QKeySequence, QShortcut, QPixmap, QPainter, QColor
from PySide6.QtWidgets import (
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSplitter,
    QToolButton,
    QComboBox,
    QMenu,
    QApplication,
    QMessageBox,
    QFileDialog,
    QCheckBox,
    QDialog,
    QPushButton,
    QTextEdit,
)
from PySide6.QtGui import QDesktopServices

from .keyboard_shortcuts import shortcut_hint
from .screen_positioning import fit_window_to_available_screen, popup_available_geometry


def _env_truthy(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _configure_linux_webengine_env() -> None:
    """Apply conservative Chromium flags for Linux WebEngine preview stability.

    These flags are applied only when Mermaid inline web preview is enabled.
    They must be set before importing QtWebEngine modules.
    """
    if not sys.platform.startswith("linux"):
        return

    if _env_truthy("SP_DISABLE_MERMAID_WEB_PREVIEW"):
        return

    inline_pref = False
    if _env_truthy("SP_ENABLE_MERMAID_WEB_PREVIEW"):
        inline_pref = True
    else:
        cfg_path = Path.home() / ".stillpoint_config.json"
        if cfg_path.exists():
            try:
                payload = json.loads(cfg_path.read_text(encoding="utf-8"))
                inline_pref = bool(payload.get("mermaid_inline_web_preview", True))
            except Exception:
                inline_pref = True
        else:
            inline_pref = True

    if not inline_pref:
        return

    configure_linux_webengine_env(disable_env_var="SP_DISABLE_MERMAID_WEB_PREVIEW")


_QWEBENGINE_VIEW_CLASS = None
_QWEBENGINE_IMPORT_ATTEMPTED = False

from sp.app import config
from sp.app.mermaid_renderer import MermaidRenderer
from sp.logging_flags import log_enabled
from .theme import apply_menu_theme, theme_color, theme_value
from .ai_chat_panel import ApiWorker, ServerManager
from .plantuml_editor_window import BackgroundRenderNotifier, ChatLineEdit, ViPlainTextEdit, ZoomablePreviewLabel, diagram_code_font, style_diagram_code_editor
from .webengine_env import configure_linux_webengine_env
from .diagram_recovery import load_recovery, remove_recovery, write_recovery
from .merge_conflict_dialog import MergeConflictDialog
from .diagram_file_save import read_diagram_revision, save_diagram_source

_LOGGING = log_enabled("diagrams")


def _truthy_env(name: str) -> bool:
    return _env_truthy(name)


def _load_qwebengine_view_class():
    """Load QtWebEngine lazily to avoid hard crashes on unsupported Linux setups."""
    global _QWEBENGINE_VIEW_CLASS, _QWEBENGINE_IMPORT_ATTEMPTED
    if _QWEBENGINE_IMPORT_ATTEMPTED:
        return _QWEBENGINE_VIEW_CLASS
    _QWEBENGINE_IMPORT_ATTEMPTED = True
    try:
        _configure_linux_webengine_env()
        from PySide6.QtWebEngineWidgets import QWebEngineView as _QWebEngineView  # type: ignore
        _QWEBENGINE_VIEW_CLASS = _QWebEngineView
    except Exception:
        _QWEBENGINE_VIEW_CLASS = None
    return _QWEBENGINE_VIEW_CLASS


def _inline_preview_preference_enabled() -> bool:
    value = config.load_mermaid_inline_web_preview()
    if _truthy_env("SP_ENABLE_MERMAID_WEB_PREVIEW"):
        value = True
    if _truthy_env("SP_DISABLE_MERMAID_WEB_PREVIEW"):
        value = False
    return value


def _should_use_web_preview() -> bool:
    if not _inline_preview_preference_enabled():
        return False
    if _truthy_env("SP_MERMAID_DISABLE_INPROCESS_WEBENGINE"):
        return False
    # Qt WebEngine can terminate the entire application with a native crash
    # while constructing QWebEngineView on Linux and macOS.  Python cannot
    # catch that failure, so keep it out of the main process by default on
    # those platforms.  The opt-in remains useful for known-good Qt installs.
    unsafe_inprocess_platform = sys.platform.startswith("linux") or sys.platform == "darwin"
    if unsafe_inprocess_platform and not _truthy_env("SP_MERMAID_ALLOW_INPROCESS_WEBENGINE"):
        return False
    if _load_qwebengine_view_class() is None:
        return False
    return True


def _generate_error_svg(error_message: str, line_number: int = 0) -> str:
    line_info = f" (Line {line_number})" if line_number > 0 else ""
    wrapped_lines: list[str] = []
    for source_line in str(error_message or "Unknown Mermaid render error").splitlines():
        wrapped_lines.extend(textwrap.wrap(source_line, width=105) or [""])
    max_lines = 80
    if len(wrapped_lines) > max_lines:
        omitted = len(wrapped_lines) - max_lines
        wrapped_lines = wrapped_lines[:max_lines]
        wrapped_lines.append(f"… {omitted} additional lines omitted")
    line_height = 18
    canvas_height = max(400, 125 + (len(wrapped_lines) * line_height))
    error_display = "\n".join(
        f'<tspan x="40" dy="{0 if index == 0 else line_height}">{html.escape(line)}</tspan>'
        for index, line in enumerate(wrapped_lines)
    )
    bg = theme_value("mermaid_editor.error.bg", "#f8f8f8")
    title = theme_value("mermaid_editor.error.title", "#cc0000")
    msg = theme_value("mermaid_editor.error.message", "#333333")
    box_fill = theme_value("mermaid_editor.error.box_fill", "#ffe6e6")
    box_stroke = theme_value("mermaid_editor.error.box_stroke", "#ff9999")
    error_font = theme_value("mermaid_editor.error.font_family", "monospace")
    title_size = theme_value("mermaid_editor.error.title_size_px", 24)
    title_weight = theme_value("mermaid_editor.error.title_weight", "bold")
    box_font_size = theme_value("mermaid_editor.error.box_font_size_px", 13)
    svg = f"""<svg width="900" height="{canvas_height}" xmlns="http://www.w3.org/2000/svg">
    <rect width="900" height="{canvas_height}" fill="{bg}"/>
    <defs>
        <style type="text/css"><![CDATA[
            .error-title {{ font-size: {title_size}px; font-weight: {title_weight}; fill: {title}; font-family: {error_font}; }}
            .error-message {{ font-size: {box_font_size}px; fill: {msg}; font-family: {error_font}; }}
            .error-box {{ fill: {box_fill}; stroke: {box_stroke}; stroke-width: 2; }}
        ]]></style>
    </defs>
    <rect class="error-box" x="20" y="20" width="860" height="{canvas_height - 40}" rx="5" ry="5"/>
    <text class="error-title" x="40" y="60">Mermaid Render Error{line_info}</text>
    <text class="error-message" x="40" y="100">{error_display}</text>
</svg>"""
    return svg


def _render_failure_details(result: object, error: object) -> str:
    """Build the text shown in the Mermaid preview when rendering fails."""
    if error is not None:
        if isinstance(error, BaseException):
            traceback_text = "".join(
                traceback.format_exception(type(error), error, error.__traceback__)
            ).strip()
            return traceback_text or str(error)
        return str(error)

    details = "Mermaid preview is unavailable."
    if result and getattr(result, "error_message", ""):
        details = str(result.error_message)
    stderr = getattr(result, "stderr", "") if result else ""
    if stderr and stderr != details:
        details = f"{details}\n\nDetails:\n{stderr}"
    return details


class MermaidEditorWindow(QMainWindow):
    """Non-modal editor window for Mermaid diagrams with split editor/preview."""

    fileSaved = Signal(str)

    def __init__(self, file_path: str, parent=None, on_save=None, *, settings_scope="main") -> None:
        super().__init__(parent)

        from sp.app.ui.diagram_editor_icons import get_diagram_editor_icon

        self.setWindowIcon(get_diagram_editor_icon("mermaid"))

        self.file_path = Path(file_path)
        self._on_save = on_save
        self._external_browser_preview = not _inline_preview_preference_enabled()
        self._web_preview_failed = False
        # Inline previews use the CLI PNG directly. Passing even a finished PNG
        # through an SVG <image> in WebEngine adds another browser scaling and
        # compositing pass, which can make it differ from Folder Navigator.
        self._stable_cli_raster_preview = True
        self._use_web_preview = False
        if self._external_browser_preview:
            self._use_web_preview = False
        self.preview_web = None
        self.renderer = MermaidRenderer()
        self._vi_enabled: bool = config.load_vi_mode_enabled()
        self._vi_insert_active: bool = False
        self._ai_prompt_history: list[str] = []
        self._ai_chat_enabled: bool = config.load_enable_ai_chats()
        self._auto_render_enabled: bool = config.load_mermaid_auto_render(default=False)
        self._mermaid_theme: str = config.load_mermaid_render_theme(default="default")
        self._editor_dirty: bool = False
        self._last_saved_content: Optional[str] = None
        self._last_svg: str = ""
        self._window_shown = False
        self._splitter_layout_initialized = False
        self._pending_hsplit_state: Optional[str] = None
        self._pending_vsplit_state: Optional[str] = None
        self._startup_render_pending = True
        self._render_in_progress = False
        self._render_requeued = False
        self._render_request_token = 0
        self._closing = False
        self._external_browser_payload_token = 0
        self._render_notifier = BackgroundRenderNotifier()
        self._render_notifier.finished.connect(self._on_background_render_finished)
        self.setWindowTitle(f"Mermaid Editor - {self.file_path.name}")
        self.setGeometry(100, 100, 1400, 800)

        main_widget = QWidget()
        main_layout = QVBoxLayout()
        main_layout.setContentsMargins(0, 0, 0, 0)
        from .diagram_editor_header import DiagramEditorHeader
        self.header_controls = DiagramEditorHeader("mermaid", settings_scope, self)

        editor_section = QHBoxLayout()
        editor_section.setContentsMargins(5, 5, 5, 5)

        self.save_btn = QToolButton()
        self.save_btn.setText("Save")
        self.save_btn.setAccessibleName("Save diagram")
        self.save_btn.setToolTip(shortcut_hint("Save file (Ctrl+S or Ctrl+Enter)"))
        self.save_btn.clicked.connect(self._save_file)
        self.header_controls.add_action(self.save_btn, "save.svg")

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

        self.auto_render_checkbox = QCheckBox("Auto render?")
        self.auto_render_checkbox.setToolTip("Automatically render diagram on text changes")
        self.auto_render_checkbox.setChecked(self._auto_render_enabled)
        self.auto_render_checkbox.toggled.connect(self._on_auto_render_toggled)
        if self._external_browser_preview:
            self.auto_render_checkbox.setChecked(False)
            self.auto_render_checkbox.setEnabled(False)
            self.auto_render_checkbox.setToolTip("Disabled when inline preview is off")
            self._auto_render_enabled = False
        editor_section.addWidget(self.auto_render_checkbox)

        self.render_status_label = QLabel()
        self.render_status_label.setStyleSheet(
            "color: "
            f"{theme_value('mermaid_editor.render_status.color', '#ffa500')}; "
            "font-style: italic; margin-left: 10px;"
        )
        editor_section.addWidget(self.render_status_label)
        self._update_render_status_label()

        editor_section.addStretch()

        preview_section = QHBoxLayout()
        preview_section.setContentsMargins(5, 0, 5, 0)

        self.render_btn = QToolButton()
        self.render_btn.setText("Render")
        self.render_btn.setToolTip(shortcut_hint("Render diagram (Ctrl+S)"))
        self.render_btn.clicked.connect(self._render)
        preview_section.addWidget(self.render_btn)

        preview_section.addSpacing(10)

        preview_theme_label = QLabel("Theme:")
        preview_section.addWidget(preview_theme_label)

        self.preview_theme_combo = QComboBox()
        self.preview_theme_combo.addItem("Default", "default")
        self.preview_theme_combo.addItem("Neutral", "neutral")
        self.preview_theme_combo.addItem("Forest", "forest")
        self.preview_theme_combo.addItem("Dark", "dark")
        self.preview_theme_combo.addItem("Base", "base")
        idx = self.preview_theme_combo.findData(self._mermaid_theme)
        self.preview_theme_combo.setCurrentIndex(idx if idx >= 0 else self.preview_theme_combo.findData("neutral"))
        self.preview_theme_combo.currentIndexChanged.connect(self._on_mermaid_theme_changed)
        preview_section.addWidget(self.preview_theme_combo)

        preview_section.addSpacing(10)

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

        self.export_btn = QToolButton()
        self.export_btn.setText("Export")
        self.export_btn.setToolTip("Export diagram as SVG or PNG")
        self.export_btn.clicked.connect(self._show_export_menu)
        preview_section.addWidget(self.export_btn)
        self.header_controls.add_preview_controls(preview_section)

        center_widget = QWidget()
        center_layout = QVBoxLayout()
        center_layout.setContentsMargins(0, 0, 0, 0)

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

        shortcuts_layout.addSpacing(20)

        server_label = QLabel("Server:")
        self.ai_server_combo = QComboBox()
        self.ai_server_combo.setMaximumWidth(150)
        self.ai_server_combo.currentTextChanged.connect(self._on_ai_server_changed)
        server_label.setVisible(self._ai_chat_enabled)
        self.ai_server_combo.setVisible(self._ai_chat_enabled)
        shortcuts_layout.addWidget(server_label)
        shortcuts_layout.addWidget(self.ai_server_combo)

        model_label = QLabel("Model:")
        self.ai_model_combo = QComboBox()
        self.ai_model_combo.setMaximumWidth(150)
        model_label.setVisible(self._ai_chat_enabled)
        self.ai_model_combo.setVisible(self._ai_chat_enabled)
        shortcuts_layout.addWidget(model_label)
        shortcuts_layout.addWidget(self.ai_model_combo)

        shortcuts_layout.addStretch()

        if self._ai_chat_enabled:
            self._load_ai_servers_models()

        self.header_controls.add_row(shortcuts_layout)
        main_layout.addWidget(self.header_controls)

        main_h_splitter = QSplitter(Qt.Horizontal)

        self.editor = ViPlainTextEdit()
        self.editor.zoomRequested.connect(
            lambda direction: self._zoom_in_editor() if direction > 0 else self._zoom_out_editor()
        )
        self.editor.setPlaceholderText("Enter Mermaid diagram code here...")
        self.editor.setFont(self._get_monospace_font())
        self._editor_base_point_size = self.editor.font().pointSize()
        style_diagram_code_editor(self.editor, "mermaid_editor", "mermaid")

        editor_container = QWidget()
        editor_layout = QVBoxLayout()
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.addLayout(editor_section)
        editor_layout.addWidget(self.editor, 1)
        from .diagram_editor_search import DiagramEditorSearch
        self._find_replace = DiagramEditorSearch(self, self.editor, editor_layout)
        editor_container.setLayout(editor_layout)
        main_h_splitter.addWidget(editor_container)

        right_v_splitter = None
        self.loading_overlay = None
        self.preview_label = ZoomablePreviewLabel()
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setMinimumSize(400, 300)
        self.preview_label.setStyleSheet(
            "background-color: "
            f"{theme_value('mermaid_editor.preview.bg', '#f8f8f8')}; "
            "color: "
            f"{theme_value('mermaid_editor.preview.text', '#000000')};"
        )
        self.preview_label.setWordWrap(True)
        self.preview_label.zoomRequested.connect(self._on_preview_wheel_zoom)
        self.preview_label.setContextMenuPolicy(Qt.CustomContextMenu)
        self.preview_label.customContextMenuRequested.connect(self._show_preview_context_menu)

        self.preview_scroll_area = QScrollArea()
        self.preview_scroll_area.setWidgetResizable(True)
        self.preview_scroll_area.setWidget(self.preview_label)
        self.preview_scroll_area.setFocusProxy(self.preview_label)
        self.preview_scroll_area.setStyleSheet(
            "background-color: "
            f"{theme_value('mermaid_editor.preview.bg', '#f8f8f8')};"
        )
        if not self._external_browser_preview:
            right_v_splitter = QSplitter(Qt.Vertical)

            preview_container = QWidget()
            preview_layout = QVBoxLayout()
            preview_layout.setContentsMargins(0, 0, 0, 0)
            preview_surface = QWidget()
            preview_surface_layout = QVBoxLayout(preview_surface)
            preview_surface_layout.setContentsMargins(0, 0, 0, 0)
            preview_layout.addWidget(preview_surface, 1)

            if self._use_web_preview:
                web_view_class = _load_qwebengine_view_class()
                if web_view_class is None:
                    self._use_web_preview = False
                else:
                    self.preview_web = web_view_class(preview_surface)
            if self._use_web_preview and self.preview_web is not None:
                self.preview_web.setContextMenuPolicy(Qt.NoContextMenu)
                self.preview_web.installEventFilter(self)
                self.preview_web.loadStarted.connect(self._on_web_preview_load_started)
                self.preview_web.loadFinished.connect(self._on_web_preview_load_finished)
                self.preview_scroll_area.hide()
                preview_surface_layout.addWidget(self.preview_web)
                preview_surface_layout.addWidget(self.preview_scroll_area)
            else:
                preview_surface_layout.addWidget(self.preview_scroll_area)
            self.loading_overlay = self._create_loading_overlay(preview_surface)
            preview_container.setLayout(preview_layout)
            right_v_splitter.addWidget(preview_container)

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
            if self._ai_chat_enabled:
                right_v_splitter.setCollapsible(1, True)

            main_h_splitter.addWidget(right_v_splitter)
            main_h_splitter.setStretchFactor(0, 2)
            main_h_splitter.setStretchFactor(1, 3)
            main_h_splitter.setSizes([400, 600])
            main_h_splitter.setCollapsible(0, False)
            main_h_splitter.setCollapsible(1, False)
        else:
            self.ai_panel = None
            main_h_splitter.setSizes([1000])
            main_h_splitter.setCollapsible(0, False)

        center_layout.addWidget(self.header_controls.wrap_code_surface(main_h_splitter))
        center_widget.setLayout(center_layout)
        main_layout.addWidget(center_widget, 1)

        main_widget.setLayout(main_layout)
        self.setCentralWidget(main_widget)

        self.editor_preview_splitter = main_h_splitter
        self._vertical_splitter = right_v_splitter
        self.header_controls.bind(main_h_splitter, self.ai_panel, right_v_splitter)

        self._geom_timer = QTimer()
        self._geom_timer.setSingleShot(True)
        self._geom_timer.setInterval(500)
        self._geom_timer.timeout.connect(self._save_geometry_prefs)
        self.editor_preview_splitter.splitterMoved.connect(lambda *_: self._geom_timer.start())
        if self._ai_chat_enabled and self._vertical_splitter is not None:
            self._vertical_splitter.splitterMoved.connect(lambda *_: self._geom_timer.start())

        self._restore_geometry_prefs()

        # Enable legacy panning only for label fallback mode.
        if (not self._use_web_preview) and (not self._external_browser_preview):
            self.preview_label.setMouseTracking(True)
            self.preview_label.installEventFilter(self)
        self._preview_pan_start = None
        self._preview_pan_origin = None

        self._badge_base_style = (
            "border: 1px solid "
            f"{theme_value('mermaid_editor.badge.border', '#666666')}; "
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

        self._load_file()

        self.render_timer = QTimer()
        self.render_timer.setSingleShot(True)
        self.render_timer.setInterval(1000)
        self.render_timer.timeout.connect(self._render)

        self._recovery_timer = QTimer(self)
        self._recovery_timer.setInterval(30_000)
        self._recovery_timer.timeout.connect(self._write_recovery_snapshot)
        self._recovery_timer.start()
        self._recovery_debounce = QTimer(self)
        self._recovery_debounce.setSingleShot(True)
        self._recovery_debounce.setInterval(2_000)
        self._recovery_debounce.timeout.connect(self._write_recovery_snapshot)

        self.editor.textChanged.connect(self._on_editor_changed)

        QShortcut(QKeySequence.Save, self, self._save_file)
        ctrl_enter_shortcut = QShortcut(QKeySequence(Qt.CTRL | Qt.Key_Return), self.editor)
        ctrl_enter_shortcut.activated.connect(self._render)
        if self._ai_chat_enabled:
            QShortcut(QKeySequence(Qt.CTRL | Qt.SHIFT | Qt.Key_Space), self, self._toggle_focus_editor_ai)

        try:
            self.editor_zoom_level = int(config.load_mermaid_editor_zoom(0))
        except Exception:
            self.editor_zoom_level = 0
        try:
            self.preview_zoom_level = int(config.load_mermaid_preview_zoom(0))
        except Exception:
            self.preview_zoom_level = 0
        self._preview_fit_mode = False
        self._preview_fit_scale = 1.0
        self.preview_pixmap: Optional[QPixmap] = None
        try:
            base_pt = self._editor_base_point_size
            font = self.editor.font()
            font.setPointSize(max(6, base_pt + self.editor_zoom_level))
            self.editor.setFont(font)
        except Exception:
            pass

        self._set_preview_loading_state("Generating preview…")

    def _create_loading_overlay(self, parent: QWidget) -> QWidget:
        overlay = QWidget(parent)
        overlay.setObjectName("loadingOverlay")
        overlay_bg = theme_value("mermaid_editor.loading.overlay_bg", "rgba(12, 18, 28, 215)")
        label_color = theme_value("mermaid_editor.loading.label_text", "#f4f7fb")
        label_size = theme_value("mermaid_editor.loading.label_size_px", 16)
        label_weight = theme_value("mermaid_editor.loading.label_weight", "bold")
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
        self.spinner_label = QLabel("⠋")
        spinner_size = theme_value("mermaid_editor.loading.spinner_size_px", 80)
        spinner_color = theme_value("mermaid_editor.loading.spinner_color", "#9ad1ff")
        self.spinner_label.setStyleSheet(f"font-size: {spinner_size}px; color: {spinner_color};")
        self.spinner_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.spinner_label)
        self.loading_text_label = QLabel("Generating preview…")
        self.loading_text_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.loading_text_label)
        self.spinner_timer = QTimer()
        self.spinner_timer.setInterval(100)
        self.spinner_angle = 0
        self.spinner_timer.timeout.connect(self._animate_spinner)
        return overlay

    def _animate_spinner(self) -> None:
        spinners = ['⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏']
        if hasattr(self, 'spinner_label'):
            self.spinner_angle = (self.spinner_angle + 1) % len(spinners)
            self.spinner_label.setText(spinners[self.spinner_angle])

    def _show_loading(self, message: str = "Generating preview…") -> None:
        if self._external_browser_preview:
            return
        if not hasattr(self, 'loading_overlay'):
            return
        try:
            if hasattr(self, "loading_text_label"):
                self.loading_text_label.setText(message)
            parent = self.loading_overlay.parent()
            if parent:
                self.loading_overlay.setGeometry(0, 0, parent.width(), parent.height())
            self.loading_overlay.raise_()
            self.loading_overlay.show()
            self.spinner_timer.start()
        except Exception:
            pass

    def _hide_loading(self) -> None:
        if self._external_browser_preview:
            return
        if not hasattr(self, 'loading_overlay'):
            return
        try:
            self.spinner_timer.stop()
            self.loading_overlay.hide()
        except Exception:
            pass

    def _set_preview_loading_state(self, message: str = "Generating preview…") -> None:
        self._refresh_preview_mode()
        if self._external_browser_preview:
            return
        if self._use_web_preview and self.preview_web is not None:
            return
        try:
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText(message)
        except Exception:
            pass

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._window_shown:
            self._window_shown = True
            self._initialize_splitter_layout()
            # In external browser mode don't auto-render on open —
            # the user triggers preview explicitly via Render button.
            if self._startup_render_pending and not self._external_browser_preview:
                QTimer.singleShot(0, self._render)
            QTimer.singleShot(0, self._focus_initial_preview)

    def _focus_initial_preview(self) -> None:
        if self._closing or not self.isVisible():
            return
        if self._external_browser_preview:
            return
        preview = self.preview_web if self._use_web_preview and self.preview_web is not None else self.preview_label
        preview.setFocus(Qt.OtherFocusReason)

    def _initialize_splitter_layout(self) -> None:
        """Apply splitter state after Qt has assigned the window its final size."""
        if self._splitter_layout_initialized:
            return
        self._splitter_layout_initialized = True

        h_restored = False
        if self._pending_hsplit_state and not self._external_browser_preview:
            try:
                h_restored = self.editor_preview_splitter.restoreState(
                    QByteArray.fromBase64(self._pending_hsplit_state.encode("utf-8"))
                )
            except Exception:
                h_restored = False
        if not h_restored and not self._external_browser_preview:
            total = max(1, self.editor_preview_splitter.width())
            self.editor_preview_splitter.setSizes([max(1, total * 2 // 5), max(1, total * 3 // 5)])

        if self._vertical_splitter is None:
            self.header_controls.restore_visibility()
            return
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

    def _run_render_in_background(self, token: int, render_fn) -> None:
        def _worker() -> None:
            try:
                result = render_fn()
                error = None
            except Exception as exc:  # pragma: no cover - surfaced in callback
                result = None
                error = exc
            try:
                self._render_notifier.finished.emit(token, result, error)
            except RuntimeError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_web_preview_load_started(self) -> None:
        self._show_loading("Generating preview…")

    def _on_web_preview_load_finished(self, ok: bool) -> None:
        self._render_in_progress = False
        self._hide_loading()
        self.render_btn.setText("Render OK" if ok else "Render Failed")
        if not ok:
            # A loaded document can display Mermaid's own detailed JS error.
            # A failed document cannot, so retry through mmdc and surface its
            # stdout/stderr in the label-based preview instead.
            self._web_preview_failed = True
            self._use_web_preview = False
            if self.preview_web is not None:
                self.preview_web.hide()
            self.preview_scroll_area.show()
            QTimer.singleShot(0, self._render)
            return
        if self._render_requeued and not self._closing:
            QTimer.singleShot(0, self._render)

    def _restore_geometry_prefs(self) -> None:
        """Restore window and splitter geometry from config."""
        try:
            geom = config.load_mermaid_editor_geometry()
            if geom:
                self.restoreGeometry(QByteArray.fromBase64(geom.encode("utf-8")))
        except Exception:
            pass
        try:
            splitter = config.load_mermaid_editor_splitter()
            if splitter:
                self.editor_preview_splitter.restoreState(QByteArray.fromBase64(splitter.encode("utf-8")))
        except Exception:
            pass

    def _save_geometry_prefs(self) -> None:
        """Save window and splitter geometry to config."""
        try:
            geom = self.saveGeometry().toBase64().data().decode("utf-8")
            config.save_mermaid_editor_geometry(geom)
        except Exception:
            pass
        try:
            splitter = self.editor_preview_splitter.saveState().toBase64().data().decode("utf-8")
            config.save_mermaid_editor_splitter(splitter)
        except Exception:
            pass

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._geom_timer.start()
        if hasattr(self, 'loading_overlay') and self.loading_overlay.isVisible():
            parent = self.loading_overlay.parent()
            if parent:
                self.loading_overlay.setGeometry(0, 0, parent.width(), parent.height())

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._geom_timer.start()

    # --- Preview panning (mouse drag to scroll) using eventFilter ---
    def eventFilter(self, obj, event):
        if self._use_web_preview and self.preview_web is not None and obj is self.preview_web:
            from PySide6.QtCore import QEvent
            if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.RightButton:
                pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
                self._show_preview_context_menu(pos)
                return True
        if (not self._use_web_preview) and hasattr(self, "preview_label") and obj is self.preview_label:
            from PySide6.QtCore import QEvent
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self.preview_label.setFocus(Qt.MouseFocusReason)
                self._preview_pan_start = event.pos()
                self._preview_pan_origin = self.preview_scroll_area.horizontalScrollBar().value(), self.preview_scroll_area.verticalScrollBar().value()
                return True
            elif event.type() == QEvent.MouseMove and self._preview_pan_start is not None and event.buttons() & Qt.LeftButton:
                dx = event.pos().x() - self._preview_pan_start.x()
                dy = event.pos().y() - self._preview_pan_start.y()
                orig_x, orig_y = self._preview_pan_origin
                self.preview_scroll_area.horizontalScrollBar().setValue(orig_x - dx)
                self.preview_scroll_area.verticalScrollBar().setValue(orig_y - dy)
                return True
            elif event.type() == QEvent.MouseButtonRelease:
                self._preview_pan_start = None
                self._preview_pan_origin = None
                return True
        return super().eventFilter(obj, event)

    def _get_monospace_font(self):
        return diagram_code_font(
            config.load_mermaid_editor_font(), config.load_mermaid_editor_font_size()
        )

    def _load_shortcuts(self) -> None:
        """Load Mermaid diagram templates from mmd_shortcuts.json into two-level combos."""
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
            candidates = [
                Path(__file__).resolve().parents[1] / "mmd_shortcuts.json",
                Path(__file__).resolve().parents[0] / "mmd_shortcuts.json",
                Path.cwd() / "sp" / "app" / "mmd_shortcuts.json",
            ]
            for p in candidates:
                try:
                    if p.exists():
                        with open(p, "r", encoding="utf-8") as f:
                            shortcuts = json.load(f)
                        loaded_from = str(p)
                        print(f"[Mermaid] Loaded shortcuts from {p} ({len(shortcuts) if isinstance(shortcuts, list) else 'invalid'} items)")
                        break
                except Exception as exc:
                    print(f"[Mermaid] Failed reading {p}: {exc}")
            if shortcuts is None:
                try:
                    import importlib.resources as ilr
                    data = ilr.files("sp.app").joinpath("mmd_shortcuts.json").read_text(encoding="utf-8")
                    shortcuts = json.loads(data)
                    loaded_from = "package:sp.app/mmd_shortcuts.json"
                    print("[Mermaid] Loaded shortcuts via importlib.resources")
                except Exception as exc:
                    print(f"[Mermaid] resources load failed: {exc}")

            if isinstance(shortcuts, list):
                self._shortcuts_data = shortcuts
                for item in shortcuts:
                    name = item.get("name", "")
                    if name:
                        self.shortcuts_category_combo.addItem(name, name)
                print(f"[Mermaid] Shortcuts loaded: {len(shortcuts)} categories from {loaded_from}")
            else:
                print("[Mermaid] No shortcuts loaded (not a list)")
        except Exception as exc:
            print(f"[Mermaid] Failed to load shortcuts: {exc}")

    def _on_shortcuts_category_changed(self, index: int) -> None:
        """When the category changes, offer Simple/Advanced variants and enable help."""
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
        variants = []
        if item.get("simple_mmd"):
            variants.append(("Simple", "simple_mmd"))
        if item.get("advanced_mmd"):
            variants.append(("Advanced", "advanced_mmd"))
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
        code = code.replace("!!BR!!", "\n")
        cursor = self.editor.textCursor()
        pos = cursor.position()
        text = self.editor.toPlainText()
        if pos > 0 and text and text[pos - 1] != "\n":
            cursor.insertText("\n")
        cursor.insertText(code)
        cursor.insertText("\n")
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
                print(f"[Mermaid] Failed to open help URL: {exc}")

    def _toggle_focus_editor_ai(self) -> None:
        """Toggle focus between editor and AI chat input (Ctrl+Shift+Space)."""
        if self.editor.hasFocus():
            self.ai_input.setFocus()
            self.ai_input.selectAll()
        else:
            self.editor.setFocus()

    def _create_ai_chat_panel(self) -> QWidget:
        """Create AI chat panel with message input and send button."""
        panel = QWidget()
        panel.setStyleSheet(
            f"QWidget {{ background-color: {theme_value('mermaid_editor.chat_panel.bg', '#1e1e1e')}; "
            f"border-top: 1px solid {theme_value('mermaid_editor.chat_panel.border', '#444444')}; }} "
            f"QLineEdit {{ background-color: {theme_value('mermaid_editor.chat_panel.input_bg', '#2d2d2d')}; "
            f"color: {theme_value('mermaid_editor.chat_panel.input_text', '#e0e0e0')}; border: 1px solid "
            f"{theme_value('mermaid_editor.chat_panel.input_border', '#444444')}; }}"
        )
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.ai_input = ChatLineEdit(self._ai_prompt_history)
        self.ai_input.setPlaceholderText("Describe the diagram you want to generate or update...")
        self.ai_input.sendRequested.connect(self._on_ai_send)
        font_metrics = self.ai_input.fontMetrics()
        line_height = font_metrics.lineSpacing()
        self.ai_input.setFixedHeight(line_height * 3)
        layout.addWidget(self.ai_input)

        self.ai_send_btn = QToolButton()
        self.ai_send_btn.setText("Send")
        self.ai_send_btn.setToolTip(shortcut_hint("Send message to AI (Ctrl+Enter)"))
        self.ai_send_btn.clicked.connect(self._on_ai_send)
        self.ai_send_btn.setFixedHeight(line_height * 3)
        layout.addWidget(self.ai_send_btn)

        panel.setLayout(layout)
        return panel

    def _load_ai_servers_models(self) -> None:
        """Load available servers and models from configuration."""
        try:
            from sp.app.ui.ai_chat_panel import get_available_models

            mgr = ServerManager()
            servers = mgr.load_servers()
            server_names = [srv["name"] for srv in servers]

            self.ai_server_combo.clear()
            self.ai_server_combo.addItems(server_names)

            try:
                default_server = config.load_default_ai_server()
                if default_server and default_server in server_names:
                    self.ai_server_combo.setCurrentText(default_server)
                elif server_names:
                    self.ai_server_combo.setCurrentIndex(0)
            except Exception:
                if server_names:
                    self.ai_server_combo.setCurrentIndex(0)

            self._refresh_ai_models()
        except Exception as exc:
            if _LOGGING:
                print(f"[Mermaid] Failed to load AI servers: {exc}")

    def _on_ai_server_changed(self, server_name: str) -> None:
        self._refresh_ai_models()

    def _refresh_ai_models(self) -> None:
        try:
            from sp.app.ui.ai_chat_panel import get_available_models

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
                print(f"[Mermaid] Failed to refresh AI models: {exc}")

    def _on_ai_send(self) -> None:
        user_message = self.ai_input.text().strip()
        if not user_message:
            return

        self.ai_input.clear()
        self.ai_input.setEnabled(False)
        self.ai_send_btn.setEnabled(False)

        self.statusBar().showMessage("AI is thinking...", 0)
        QApplication.setOverrideCursor(Qt.BusyCursor)

        try:
            if not self._ai_prompt_history or self._ai_prompt_history[-1] != user_message:
                self._ai_prompt_history.append(user_message)
            if hasattr(self.ai_input, "_history_index"):
                self.ai_input._history_index = None
        except Exception:
            pass

        try:
            server_name = self.ai_server_combo.currentText()
            model_name = self.ai_model_combo.currentText()

            if not server_name or not model_name:
                QMessageBox.warning(self, "Error", "Please select a server and model")
                self.ai_input.setEnabled(True)
                self.ai_send_btn.setEnabled(True)
                return

            try:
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

            try:
                prompt_path = Path(__file__).resolve().parents[1] / "mmd_prompt.txt"
                system_prompt = prompt_path.read_text(encoding="utf-8")
            except Exception:
                system_prompt = "You are a helpful assistant. You generate Mermaid diagrams."

            editor_content = self.editor.toPlainText()
            user_content = f"Current diagram:\n```\n{editor_content}\n```\n\nUser request: {user_message}"
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ]

            worker = ApiWorker(server_config, messages, model_name, stream=True, parent=self)
            self._ai_worker = worker
            self._ai_response_buffer = ""
            worker.chunk.connect(self._on_ai_response_chunk)
            worker.finished.connect(self._on_ai_response_finished)
            worker.failed.connect(self._on_ai_response_failed)
            worker.start()
        except Exception as exc:
            if _LOGGING:
                print(f"[Mermaid] AI send error: {exc}")
            QMessageBox.critical(self, "Error", f"AI request failed: {exc}")
            self.ai_input.setEnabled(True)
            self.ai_send_btn.setEnabled(True)

    def _on_ai_response_chunk(self, chunk: str) -> None:
        try:
            if not hasattr(self, "_ai_response_buffer"):
                self._ai_response_buffer = ""
            self._ai_response_buffer += chunk or ""
            if _LOGGING and chunk:
                print(f"[Mermaid] Received chunk: {len(chunk)} chars")
        except Exception as exc:
            if _LOGGING:
                print(f"[Mermaid] Chunk error: {exc}")

    def _on_ai_response_finished(self, content: str) -> None:
        QApplication.restoreOverrideCursor()
        self.ai_input.setEnabled(True)
        self.ai_send_btn.setEnabled(True)
        self.statusBar().showMessage("AI response received", 3000)

        try:
            response = self._ai_response_buffer or content or ""
            if _LOGGING:
                print(f"[Mermaid] Response finished. Buffer len: {len(self._ai_response_buffer)}, Content len: {len(content)}, Final response len: {len(response)}")
            if not response:
                return

            if "```mermaid" in response.lower():
                start = response.lower().find("```mermaid") + 10
                end = response.find("```", start)
                if end > start:
                    response = response[start:end].strip()
            elif "```" in response:
                start = response.find("```") + 3
                end = response.find("```", start)
                if end > start:
                    response = response[start:end].strip()

            if _LOGGING:
                print(f"[Mermaid] Extracted response len: {len(response)}")

            self._show_ai_response_dialog(response)
        except Exception as exc:
            if _LOGGING:
                print(f"[Mermaid] Response finish error: {exc}")
        finally:
            try:
                self._ai_worker = None
            except Exception:
                pass

    def _on_ai_response_failed(self, message: str) -> None:
        QApplication.restoreOverrideCursor()
        self.ai_input.setEnabled(True)
        self.ai_send_btn.setEnabled(True)
        self.statusBar().showMessage("AI request failed", 3000)
        QMessageBox.warning(self, "AI Error", f"Failed to get AI response: {message}")
        try:
            self._ai_worker = None
        except Exception:
            pass

    def _show_ai_response_dialog(self, ai_text: str) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Review AI Generated Diagram - Accept or Decline")
        available = popup_available_geometry(parent=self)
        stack_diff = available.width() < 760
        dialog_bg = theme_value("mermaid_editor.diff_dialog.bg", "#1e1e1e")
        dialog_label = theme_value("mermaid_editor.diff_dialog.label", "#e0e0e0")
        button_bg = theme_value("mermaid_editor.diff_dialog.button_bg", "#2d2d2d")
        button_text = theme_value("mermaid_editor.diff_dialog.button_text", "#e0e0e0")
        button_border = theme_value("mermaid_editor.diff_dialog.button_border", "#444444")
        button_hover = theme_value("mermaid_editor.diff_dialog.button_hover", "#3d3d3d")
        button_weight = theme_value("mermaid_editor.diff_dialog.button_weight", "bold")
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

        comparison_hint = "Top: Current | Bottom: AI Generated" if stack_diff else "Left: Current | Right: AI Generated"
        title = QLabel(f"Review Changes - {comparison_hint}")
        title.setWordWrap(True)
        title_color = theme_value("mermaid_editor.diff_dialog.title_color", "#e0e0e0")
        title_weight = theme_value("mermaid_editor.diff_dialog.title_weight", "bold")
        title_size = theme_value("mermaid_editor.diff_dialog.title_size_px", 12)
        title.setStyleSheet(
            f"color: {title_color}; font-weight: {title_weight}; font-size: {title_size}px; padding: 5px;"
        )
        layout.addWidget(title)

        diff_splitter = QSplitter(Qt.Vertical if stack_diff else Qt.Horizontal)
        diff_splitter.setChildrenCollapsible(False)

        left_panel = QWidget()
        left_layout = QVBoxLayout()
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_label = QLabel("Current Mermaid")
        label_weight = theme_value("mermaid_editor.diff_dialog.label_weight", "bold")
        left_label.setStyleSheet(f"color: {dialog_label}; font-weight: {label_weight};")
        left_layout.addWidget(left_label)

        original_text = self.editor.toPlainText()
        left_display = self._create_diff_display(original_text, ai_text, is_original=True)
        left_layout.addWidget(left_display)
        left_panel.setLayout(left_layout)

        right_panel = QWidget()
        right_layout = QVBoxLayout()
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_label = QLabel("AI Generated Mermaid")
        right_label.setStyleSheet(f"color: {dialog_label}; font-weight: {label_weight};")
        right_layout.addWidget(right_label)

        right_display = self._create_diff_display(original_text, ai_text, is_original=False)
        right_layout.addWidget(right_display)
        right_panel.setLayout(right_layout)

        diff_splitter.addWidget(left_panel)
        diff_splitter.addWidget(right_panel)
        diff_splitter.setStretchFactor(0, 1)
        diff_splitter.setStretchFactor(1, 1)
        layout.addWidget(diff_splitter, stretch=1)

        button_layout = QVBoxLayout() if available.width() < 380 else QHBoxLayout()
        if isinstance(button_layout, QHBoxLayout):
            button_layout.addStretch()

        accept_btn = QPushButton("Accept Changes")
        accept_btn.setMinimumWidth(150)
        accept_btn.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {theme_value('mermaid_editor.diff_dialog.accept_bg', '#1e5c1e')};
                color: {theme_value('mermaid_editor.diff_dialog.accept_text', '#7CFC98')};
                border: 1px solid {theme_value('mermaid_editor.diff_dialog.accept_border', '#4caf50')};
                padding: 8px 16px;
                font-weight: {button_weight};
            }}
            QPushButton:hover {{
                background-color: {theme_value('mermaid_editor.diff_dialog.accept_hover', '#2d7a2d')};
            }}
        """
        )
        accept_btn.clicked.connect(lambda: self._accept_ai_response(ai_text, dialog))
        button_layout.addWidget(accept_btn)

        decline_btn = QPushButton("Decline")
        decline_btn.setMinimumWidth(150)
        decline_btn.setStyleSheet(
            f"""
            QPushButton {{
                background-color: {theme_value('mermaid_editor.diff_dialog.decline_bg', '#5c1e1e')};
                color: {theme_value('mermaid_editor.diff_dialog.decline_text', '#ff6b6b')};
                border: 1px solid {theme_value('mermaid_editor.diff_dialog.decline_border', '#f44336')};
                padding: 8px 16px;
                font-weight: {button_weight};
            }}
            QPushButton:hover {{
                background-color: {theme_value('mermaid_editor.diff_dialog.decline_hover', '#7a2d2d')};
            }}
        """
        )
        decline_btn.clicked.connect(dialog.reject)
        button_layout.addWidget(decline_btn)

        layout.addLayout(button_layout)
        dialog.setLayout(layout)
        fit_window_to_available_screen(dialog, QSize(1400, 800), parent=self)

        self._active_diff_dialog = dialog
        dialog.exec()

    def _create_diff_display(self, original: str, modified: str, is_original: bool) -> QTextEdit:
        display = QTextEdit()
        display.setReadOnly(True)
        display.setStyleSheet(
            f"""
            QTextEdit {{
                background-color: {theme_value('mermaid_editor.diff_display.bg', '#2d2d2d')};
                color: {theme_value('mermaid_editor.diff_display.text', '#e0e0e0')};
                border: 1px solid {theme_value('mermaid_editor.diff_display.border', '#444444')};
                padding: 5px;
                font-family: {theme_value('mermaid_editor.diff_display.font_family', 'Courier, monospace')};
                font-size: {theme_value('mermaid_editor.diff_display.font_size_px', 10)}px;
            }}
        """
        )

        if is_original:
            display.setPlainText(original)
            self._highlight_diff_lines(display, original, modified, is_added=False)
        else:
            display.setPlainText(modified)
            self._highlight_diff_lines(display, original, modified, is_added=True)

        return display

    def _highlight_diff_lines(self, text_edit: QTextEdit, original: str, modified: str, is_added: bool) -> None:
        from PySide6.QtGui import QTextCharFormat, QBrush
        from PySide6.QtGui import QTextCursor as QtgQTextCursor
        from PySide6.QtGui import QColor

        original_lines = original.splitlines()
        modified_lines = modified.splitlines()

        cursor = text_edit.textCursor()
        cursor.movePosition(QtgQTextCursor.MoveOperation.Start)

        if is_added:
            for i, line in enumerate(modified_lines):
                if i < len(original_lines):
                    if line != original_lines[i]:
                        fmt = QTextCharFormat()
                        fmt.setBackground(QBrush(theme_color("mermaid_editor.diff.changed_bg", "#645000")))
                        cursor.select(QtgQTextCursor.SelectionType.LineUnderCursor)
                        cursor.setCharFormat(fmt)
                else:
                    fmt = QTextCharFormat()
                    fmt.setBackground(QBrush(theme_color("mermaid_editor.diff.added_bg", "#005000")))
                    cursor.select(QtgQTextCursor.SelectionType.LineUnderCursor)
                    cursor.setCharFormat(fmt)

                if not cursor.movePosition(QtgQTextCursor.MoveOperation.Down):
                    break
        else:
            for i, line in enumerate(original_lines):
                if i < len(modified_lines):
                    if line != modified_lines[i]:
                        fmt = QTextCharFormat()
                        fmt.setBackground(QBrush(theme_color("mermaid_editor.diff.changed_bg", "#645000")))
                        cursor.select(QtgQTextCursor.SelectionType.LineUnderCursor)
                        cursor.setCharFormat(fmt)
                else:
                    fmt = QTextCharFormat()
                    fmt.setBackground(QBrush(theme_color("mermaid_editor.diff.removed_bg", "#500000")))
                    cursor.select(QtgQTextCursor.SelectionType.LineUnderCursor)
                    cursor.setCharFormat(fmt)

                if not cursor.movePosition(QtgQTextCursor.MoveOperation.Down):
                    break

    def _accept_ai_response(self, ai_text: str, dialog: QDialog) -> None:
        try:
            self.editor.setPlainText(ai_text)
            self._save_file()
            self._render()
            dialog.accept()
        except Exception as exc:
            if _LOGGING:
                print(f"[Mermaid] Accept error: {exc}")
            QMessageBox.critical(self, "Error", f"Failed to accept response: {exc}")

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
        if self._vi_enabled:
            if insert_active:
                style += (
                    " background-color: "
                    f"{theme_value('mermaid_editor.vi_badge.active_bg', '#ffd54d')}; "
                    "color: "
                    f"{theme_value('mermaid_editor.vi_badge.active_text', '#000000')};"
                )
            else:
                style += (
                    " background-color: transparent; color: "
                    f"{theme_value('mermaid_editor.vi_badge.inactive_text', '#e0e0e0')};"
                )
        else:
            style += (
                " background-color: transparent; color: "
                f"{theme_value('mermaid_editor.vi_badge.inactive_text', '#e0e0e0')};"
            )
        self._vi_status_label.setStyleSheet(style)

    def _on_auto_render_toggled(self, checked: bool) -> None:
        self._auto_render_enabled = checked
        config.save_mermaid_auto_render(checked)
        self._update_render_status_label()

    def _on_mermaid_theme_changed(self, index: int) -> None:
        if index < 0:
            return
        value = self.preview_theme_combo.itemData(index)
        if not isinstance(value, str) or not value:
            value = "neutral"
        self._mermaid_theme = value
        try:
            config.save_mermaid_render_theme(value)
        except Exception:
            pass
        self._render()

    def _update_render_status_label(self) -> None:
        if not hasattr(self, 'render_status_label'):
            return
        if not self._auto_render_enabled and self._editor_dirty:
            self.render_status_label.setText(shortcut_hint("Ctrl+Enter to render..."))
        else:
            self.render_status_label.setText("")

    def _restore_geometry_prefs(self) -> None:
        try:
            geom64 = config.load_mermaid_window_geometry()
            if geom64:
                self.restoreGeometry(QByteArray.fromBase64(geom64.encode("utf-8")))
        except Exception:
            pass
        try:
            if not self._external_browser_preview:
                self._pending_hsplit_state = config.load_mermaid_hsplit_state()
        except Exception:
            pass
        try:
            self._pending_vsplit_state = config.load_mermaid_vsplit_state()
        except Exception:
            pass

    def _save_geometry_prefs(self) -> None:
        try:
            g = self.saveGeometry().toBase64().data().decode("utf-8")
            config.save_mermaid_window_geometry(g)
        except Exception:
            pass
        try:
            if not self._external_browser_preview:
                h = self.editor_preview_splitter.saveState().toBase64().data().decode("utf-8")
                config.save_mermaid_hsplit_state(h)
        except Exception:
            pass
        try:
            if hasattr(self, "_vertical_splitter") and self._vertical_splitter:
                v = self._vertical_splitter.saveState().toBase64().data().decode("utf-8")
                config.save_mermaid_vsplit_state(v)
        except Exception:
            pass

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if hasattr(self, "_geom_timer"):
            self._geom_timer.start()
        if hasattr(self, 'loading_overlay') and self.loading_overlay is not None and self.loading_overlay.isVisible():
            parent = self.loading_overlay.parent()
            if parent:
                self.loading_overlay.setGeometry(0, 0, parent.width(), parent.height())
        if getattr(self, "_preview_fit_mode", False):
            QTimer.singleShot(0, self._fit_preview_to_viewport)

    def moveEvent(self, event) -> None:  # type: ignore[override]
        super().moveEvent(event)
        if hasattr(self, "_geom_timer"):
            self._geom_timer.start()

    def closeEvent(self, event) -> None:  # type: ignore[override]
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
        return super().closeEvent(event)

    def _confirm_close_changes(self) -> str:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Unsaved Mermaid Changes")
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

    def _load_file(self) -> None:
        disk_content = ""
        self._disk_revision = None
        try:
            self._disk_revision = read_diagram_revision(self.file_path)
            disk_content = self._disk_revision.content
        except Exception as exc:
            QMessageBox.warning(self, "Error", f"Failed to load file: {exc}")
        self._last_saved_content = disk_content
        content = disk_content
        if not self.file_path.exists():
            content = """flowchart TD
  A[Start] --> B[End]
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
            window_title="Recover Unsaved Mermaid Work",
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

    def _save_file(self) -> bool:
        return save_diagram_source(self)

    def _is_dirty(self) -> bool:
        current = self.editor.toPlainText()
        return current != (self._last_saved_content or "")

    def _write_recovery_snapshot(self) -> None:
        if not self._is_dirty():
            return
        try:
            write_recovery(
                self.file_path,
                self.editor.toPlainText(),
                self._last_saved_content or "",
            )
        except OSError as exc:
            self.statusBar().showMessage(f"Could not autosave recovery: {exc}", 5000)

    def _on_editor_changed(self) -> None:
        self._editor_dirty = True
        self._recovery_debounce.start()
        self._update_render_status_label()
        if self._auto_render_enabled and not self._external_browser_preview:
            self.render_timer.start()

    def _refresh_preview_mode(self) -> None:
        if self._external_browser_preview:
            return
        want_web = (
            not self._stable_cli_raster_preview
            and _should_use_web_preview()
            and not self._web_preview_failed
        )
        if want_web and self.preview_web is None:
            web_view_class = _load_qwebengine_view_class()
            if web_view_class is not None:
                self.preview_web = web_view_class(self)
                self.preview_web.setContextMenuPolicy(Qt.NoContextMenu)
                self.preview_web.installEventFilter(self)
                self.preview_web.loadStarted.connect(self._on_web_preview_load_started)
                self.preview_web.loadFinished.connect(self._on_web_preview_load_finished)
                if hasattr(self, "preview_scroll_area"):
                    self.preview_scroll_area.hide()
                    self.preview_scroll_area.setParent(self.preview_web.parent())
        if want_web != self._use_web_preview:
            self._use_web_preview = want_web and self.preview_web is not None
        if hasattr(self, "preview_scroll_area"):
            self.preview_scroll_area.setVisible(not self._use_web_preview)
        if self._use_web_preview and self.preview_web is not None:
            self.preview_web.setVisible(True)
        elif self.preview_web is not None:
            self.preview_web.setVisible(False)

    def _render(self) -> None:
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

        self._refresh_preview_mode()
        self._startup_render_pending = False
        self._render_in_progress = True
        self._render_requeued = False
        self._editor_dirty = False
        self._update_render_status_label()
        self._render_request_token += 1
        token = self._render_request_token
        mermaid_text = self.editor.toPlainText()
        self.render_btn.setText("Generating…")

        if self._external_browser_preview:
            self._render_in_progress = False
            self._render_requeued = False
            self._open_external_browser_preview(mermaid_text)
            self.render_btn.setText("Opened in Browser")
            return

        if self._stable_cli_raster_preview:
            self._last_svg = ""
            self._show_loading("Generating preview…")
            preview_bg = self._preview_background_color()
            self._run_render_in_background(
                token,
                lambda: self._render_web_preview_assets(mermaid_text, preview_bg),
            )
            return

        if self._use_web_preview and self.preview_web is not None:
            self._last_svg = ""
            self._show_loading("Generating preview…")
            preview_bg = self._preview_background_color()
            self._run_render_in_background(
                token,
                lambda: self._render_web_preview_assets(mermaid_text, preview_bg),
            )
            return
        preview_bg = self._preview_background_color()
        self._show_loading("Generating preview…")
        self._run_render_in_background(
            token,
            lambda: self.renderer.render_svg(
                mermaid_text,
                theme=self._mermaid_theme,
                background_color=preview_bg,
            ),
        )

    def _render_web_preview_assets(self, mermaid_text: str, preview_bg: str) -> dict[str, object]:
        """Render the same stable raster preview used by Folder Navigator.

        Chromium can recalculate Mermaid ``foreignObject`` label geometry when
        raw CLI SVG is inserted into a WebEngine page.  That makes participants,
        notes, and flowchart labels move outside their boxes.  The CLI-rendered
        PNG is authoritative for display; the raw SVG is retained for export.
        """
        svg_result = self.renderer.render_svg(
            mermaid_text,
            theme=self._mermaid_theme,
            background_color=preview_bg,
            normalize_for_qtsvg=False,
        )
        png_result = self.renderer.render_png(
            mermaid_text,
            theme=self._mermaid_theme,
            background_color=preview_bg,
            scale=2.0,
        )
        return {"svg": svg_result, "png": png_result}

    def _open_external_browser_preview(self, mermaid_text: str) -> None:
        """Render Mermaid using browser runtime outside the main Qt process."""
        try:
            cache_dir = Path.home() / ".stillpoint_cache" / "mermaid_browser_preview"
            cache_dir.mkdir(parents=True, exist_ok=True)
            html_path = cache_dir / "preview.html"
            payload_path = cache_dir / "preview_payload.js"
            self._external_browser_payload_token += 1
            token = self._external_browser_payload_token
            payload_path.write_text("window.__SP_MERMAID_PAYLOAD__ = {version: 0};\n", encoding="utf-8")
            html_doc = self._build_mermaid_html(
                mermaid_text,
                include_browser_controls=True,
                payload_js_url=payload_path.as_uri(),
            )
            html_path.write_text(html_doc, encoding="utf-8")
            self._open_browser_preview_url(html_path.as_uri())
            self.statusBar().showMessage("Opened Mermaid preview", 3000)
            self._build_external_browser_payload_async(
                token=token,
                mermaid_text=mermaid_text,
                payload_path=payload_path,
            )
        except Exception as exc:
            QMessageBox.critical(self, "Preview Error", f"Failed to open browser preview: {exc}")
            self.render_btn.setText("Render Failed")

    def _open_browser_preview_url(self, url: str) -> None:
        QDesktopServices.openUrl(QUrl(url))

    def _external_browser_png_scale(self) -> float:
        zoom = 1.0 + (self.preview_zoom_level * 0.1)
        return max(4.0, min(8.0, zoom * 3.0))

    def _build_external_browser_payload_async(self, *, token: int, mermaid_text: str, payload_path: Path) -> None:
        theme = self._mermaid_theme
        background = self._preview_background_color()
        png_scale = self._external_browser_png_scale()

        def _worker() -> None:
            pre_rendered_svg_text = ""
            pre_rendered_png_data_url = ""

            svg_result = self.renderer.render_svg(
                mermaid_text,
                theme=theme,
                background_color=background,
                normalize_for_qtsvg=False,
            )
            if svg_result.success and svg_result.svg_content:
                pre_rendered_svg_text = self.renderer.prepare_svg_for_export(svg_result.svg_content)

            png_result = self.renderer.render_png(
                mermaid_text,
                theme=theme,
                background_color=background,
                scale=png_scale,
            )
            if png_result.success and png_result.png_bytes:
                encoded_png = base64.b64encode(png_result.png_bytes).decode("ascii")
                pre_rendered_png_data_url = f"data:image/png;base64,{encoded_png}"

            if token != self._external_browser_payload_token:
                return

            payload = {
                "version": token,
                "svg": pre_rendered_svg_text,
                "pngDataUrl": pre_rendered_png_data_url,
            }
            payload_path.write_text(
                "window.__SP_MERMAID_PAYLOAD__ = " + json.dumps(payload, ensure_ascii=False) + ";\n",
                encoding="utf-8",
            )

        threading.Thread(target=_worker, daemon=True).start()

    def _on_background_render_finished(self, token: int, result: object, error: object) -> None:
        if self._closing or token != self._render_request_token:
            return

        if self._stable_cli_raster_preview and isinstance(result, dict):
            self._render_in_progress = False
            svg_result = result.get("svg")
            png_result = result.get("png")
            try:
                if (
                    error is None
                    and svg_result
                    and getattr(svg_result, "success", False)
                    and getattr(svg_result, "svg_content", "")
                ):
                    self._last_svg = svg_result.svg_content

                pixmap = QPixmap()
                if (
                    error is None
                    and png_result
                    and getattr(png_result, "success", False)
                    and getattr(png_result, "png_bytes", b"")
                ):
                    pixmap.loadFromData(png_result.png_bytes, "PNG")

                if not pixmap.isNull():
                    self.preview_pixmap = pixmap
                    self._update_preview_display()
                    self.render_btn.setText("Render OK")
                    return

                if self._last_svg:
                    compatible_svg = self.renderer._normalize_svg_for_qtsvg(self._last_svg)
                    fallback = self._svg_to_pixmap(
                        compatible_svg,
                        background_color=self._preview_background_color(),
                    )
                    if fallback is not None and not fallback.isNull():
                        self.preview_pixmap = fallback
                        self._update_preview_display()
                        self.render_btn.setText("Render OK")
                        return

                failure = png_result if png_result and not getattr(png_result, "success", False) else svg_result
                message = _render_failure_details(failure, error)
                error_svg = _generate_error_svg(message)
                self._last_svg = error_svg
                self.preview_pixmap = self._svg_to_pixmap(
                    error_svg,
                    background_color=self._preview_background_color(),
                )
                self._update_preview_display()
                self.render_btn.setText("Render Failed")
            finally:
                self._hide_loading()
                if self._render_requeued and not self._closing:
                    QTimer.singleShot(0, self._render)
            return

        if self._use_web_preview and self.preview_web is not None:
            svg_result = result.get("svg") if error is None and isinstance(result, dict) else result
            png_result = result.get("png") if error is None and isinstance(result, dict) else None
            svg_content = ""
            png_data_url = ""
            if (
                svg_result
                and getattr(svg_result, "success", False)
                and getattr(svg_result, "svg_content", "")
            ):
                svg_content = svg_result.svg_content
                self._last_svg = svg_content
            if (
                png_result
                and getattr(png_result, "success", False)
                and getattr(png_result, "png_bytes", b"")
            ):
                encoded_png = base64.b64encode(png_result.png_bytes).decode("ascii")
                png_data_url = f"data:image/png;base64,{encoded_png}"

            if png_data_url:
                html_doc = self._build_mermaid_html(
                    "",
                    pre_rendered_svg=svg_content,
                    pre_rendered_png_data_url=png_data_url,
                )
            elif svg_content:
                html_doc = self._build_mermaid_html("", pre_rendered_svg=svg_content)
            else:
                # Keep the editor usable when mmdc is unavailable. The local
                # browser runtime remains a compatibility fallback, although
                # the pre-rendered SVG is the preferred fidelity path.
                html_doc = self._build_mermaid_html(self.editor.toPlainText())
            self.preview_web.setHtml(html_doc, self._web_preview_base_url())
            return

        self._render_in_progress = False
        preview_bg = self._preview_background_color()

        try:
            if error is not None:
                error_svg = _generate_error_svg(_render_failure_details(None, error))
                self._last_svg = error_svg
                self.preview_pixmap = self._svg_to_pixmap(error_svg, background_color=preview_bg)
                self._update_preview_display()
                self.render_btn.setText("Render Failed")
                return

            if result and getattr(result, "success", False) and getattr(result, "svg_content", ""):
                self._last_svg = result.svg_content
                self.preview_pixmap = self._svg_to_pixmap(result.svg_content, background_color=preview_bg)

                if self.preview_pixmap:
                    self._update_preview_display()
                    self.render_btn.setText("Render OK")
                    return
                error_svg = _generate_error_svg("Failed to convert Mermaid SVG to image")
                self._last_svg = error_svg
                self.preview_pixmap = self._svg_to_pixmap(error_svg, background_color=preview_bg)
                self._update_preview_display()
                self.render_btn.setText("Render Failed")
                return

            error_svg = _generate_error_svg(_render_failure_details(result, None))
            self._last_svg = error_svg
            self.preview_pixmap = self._svg_to_pixmap(error_svg, background_color=preview_bg)
            self._update_preview_display()
            self.render_btn.setText("Render Failed")
        finally:
            self._hide_loading()
            if self._render_requeued and not self._closing:
                QTimer.singleShot(0, self._render)

    def _preview_background_color(self) -> str:
        value = theme_value("mermaid_editor.preview.bg", "#ffffff")
        if isinstance(value, str) and value.strip():
            return value.strip()
        return "#ffffff"

    def _svg_to_pixmap(self, svg_content: str, *, background_color: Optional[str] = None) -> Optional[QPixmap]:
        try:
            from PySide6.QtSvg import QSvgRenderer

            renderer = QSvgRenderer(QByteArray(svg_content.encode("utf-8")))
            if not renderer.isValid():
                return None
            size = renderer.defaultSize()
            if not size.isValid():
                size = QSize(800, 600)
            pixmap = QPixmap(size)
            bg = QColor(background_color or self._preview_background_color())
            pixmap.fill(bg if bg.isValid() else Qt.white)
            painter = QPainter(pixmap)
            renderer.render(painter)
            painter.end()
            return pixmap
        except Exception:
            return None

    def _update_preview_display(self) -> None:
        self._refresh_preview_mode()
        if self._use_web_preview:
            self._apply_web_zoom_level()
            return
        try:
            if not self or not hasattr(self, 'preview_label') or not self.preview_pixmap:
                return
            _ = self.preview_label
        except RuntimeError:
            return

        try:
            self.preview_label.setText("")
        except Exception:
            pass
        zoom_factor = (
            self._preview_fit_scale
            if self._preview_fit_mode
            else 1.0 + (self.preview_zoom_level * 0.1)
        )
        size = self.preview_pixmap.size()
        new_size = QSize(int(size.width() * zoom_factor), int(size.height() * zoom_factor))
        scaled_pixmap = self.preview_pixmap.scaledToWidth(
            new_size.width(),
            Qt.SmoothTransformation
        )
        try:
            self.preview_label.setMinimumSize(scaled_pixmap.size())
            self.preview_label.resize(scaled_pixmap.size())
            self.preview_label.setPixmap(scaled_pixmap)
        except RuntimeError:
            pass

    def _show_preview_error(self, message: str) -> None:
        self._refresh_preview_mode()
        if self._use_web_preview and self.preview_web is not None:
            self.preview_web.setHtml(self._build_mermaid_html("", error_message=message), self._web_preview_base_url())
            return
        try:
            if not self or not hasattr(self, "preview_label"):
                return
            _ = self.preview_label
        except RuntimeError:
            return
        try:
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setMinimumSize(400, 300)
            self.preview_label.setText(message)
        except Exception:
            pass

    def _zoom_in_editor(self) -> None:
        self.editor_zoom_level += 1
        font = self.editor.font()
        font.setPointSize(self._editor_base_point_size + self.editor_zoom_level)
        self.editor.setFont(font)
        try:
            config.save_mermaid_editor_zoom(self.editor_zoom_level)
        except Exception:
            pass
        if hasattr(self, "_geom_timer"):
            self._geom_timer.start()

    def _zoom_out_editor(self) -> None:
        if self.editor_zoom_level > -5:
            self.editor_zoom_level -= 1
            font = self.editor.font()
            font.setPointSize(self._editor_base_point_size + self.editor_zoom_level)
            self.editor.setFont(font)
            try:
                config.save_mermaid_editor_zoom(self.editor_zoom_level)
            except Exception:
                pass
            if hasattr(self, "_geom_timer"):
                self._geom_timer.start()

    def _zoom_in_preview(self) -> None:
        self._preview_fit_mode = False
        self.preview_zoom_level += 1
        try:
            self._update_preview_display()
        except RuntimeError:
            pass
        try:
            config.save_mermaid_preview_zoom(self.preview_zoom_level)
        except Exception:
            pass
        if hasattr(self, "_geom_timer"):
            self._geom_timer.start()

    def _zoom_out_preview(self) -> None:
        if self.preview_zoom_level > -10:
            self._preview_fit_mode = False
            self.preview_zoom_level -= 1
            try:
                self._update_preview_display()
            except RuntimeError:
                pass
            try:
                config.save_mermaid_preview_zoom(self.preview_zoom_level)
            except Exception:
                pass
            if hasattr(self, "_geom_timer"):
                self._geom_timer.start()

    def _preview_zoom_anchor_state(self, anchor):
        if not isinstance(anchor, QPointF) or not self.preview_pixmap:
            return None
        displayed = self.preview_label.pixmap()
        if displayed is None or displayed.isNull():
            return None
        viewport_point = QPointF(
            self.preview_label.mapTo(self.preview_scroll_area.viewport(), anchor.toPoint())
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
        displayed = self.preview_label.pixmap()
        if displayed is None or displayed.isNull() or not self.preview_pixmap:
            return
        offset_x = (self.preview_label.width() - displayed.width()) / 2.0
        offset_y = (self.preview_label.height() - displayed.height()) / 2.0
        target_x = offset_x + source.x() * displayed.width() / max(1, self.preview_pixmap.width())
        target_y = offset_y + source.y() * displayed.height() / max(1, self.preview_pixmap.height())
        self.preview_scroll_area.horizontalScrollBar().setValue(
            round(target_x - viewport_point.x())
        )
        self.preview_scroll_area.verticalScrollBar().setValue(
            round(target_y - viewport_point.y())
        )

    def _on_preview_wheel_zoom(self, delta: int, anchor=None) -> None:
        state = self._preview_zoom_anchor_state(anchor)
        if delta > 0:
            self._zoom_in_preview()
        else:
            self._zoom_out_preview()
        self._restore_preview_zoom_anchor(state)

    def _show_export_menu(self) -> None:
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
        menu = QMenu(self)
        apply_menu_theme(menu, self)
        reset_view = menu.addAction("Reset View")
        reset_view.triggered.connect(self._reset_preview_view)
        menu.addSeparator()
        copy_svg = menu.addAction("Copy SVG")
        copy_svg.triggered.connect(self._copy_svg)
        copy_png = menu.addAction("Copy PNG")
        copy_png.triggered.connect(self._copy_png)
        if self._use_web_preview and self.preview_web is not None:
            menu.exec(self.preview_web.mapToGlobal(pos))
        else:
            menu.exec(self.preview_label.mapToGlobal(pos))

    def _reset_preview_view(self) -> None:
        if self._use_web_preview and self.preview_web is not None:
            # Match keyboard '0' behavior in the embedded web preview.
            self.preview_web.page().runJavaScript(
                "if (window.spFitDiagram) { window.spFitDiagram(); } else if (typeof fitDiagram === 'function') { fitDiagram(); }"
            )
            return
        self._preview_fit_mode = True
        self._fit_preview_to_viewport()

    def _fit_preview_to_viewport(self) -> None:
        """Fit the complete CLI raster inside the visible preview area."""
        if not self._preview_fit_mode or not self.preview_pixmap:
            return
        viewport = self.preview_scroll_area.viewport().size()
        image = self.preview_pixmap.size()
        if viewport.width() <= 0 or viewport.height() <= 0 or image.isEmpty():
            return
        self._preview_fit_scale = max(
            0.01,
            min(
                max(1, viewport.width() - 4) / max(1, image.width()),
                max(1, viewport.height() - 4) / max(1, image.height()),
            ),
        )
        try:
            self._update_preview_display()
        except RuntimeError:
            return
        if hasattr(self, "preview_scroll_area"):
            def _center_scrollbars() -> None:
                try:
                    hbar = self.preview_scroll_area.horizontalScrollBar()
                    vbar = self.preview_scroll_area.verticalScrollBar()
                    hbar.setValue(max(0, int(hbar.maximum() / 2)))
                    vbar.setValue(max(0, int(vbar.maximum() / 2)))
                except Exception:
                    pass
            QTimer.singleShot(0, _center_scrollbars)
        if hasattr(self, "_geom_timer"):
            self._geom_timer.start()

    def _export_svg(self) -> None:
        if not self._ensure_svg():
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
        if self._external_browser_preview:
            result = self.renderer.render_png(
                self.editor.toPlainText(),
                theme=self._mermaid_theme,
                background_color=self._preview_background_color(),
                scale=self._external_browser_png_scale(),
            )
            pixmap = None
            if result.success and result.png_bytes:
                pixmap = QPixmap()
                pixmap.loadFromData(result.png_bytes, "PNG")
        elif self._use_web_preview and self.preview_web is not None:
            pixmap = self.preview_web.grab()
        else:
            pixmap = self.preview_pixmap

        if not pixmap:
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
                pixmap.save(file_path, "PNG")
                QMessageBox.information(self, "Exported", f"Saved to {file_path}")
            except Exception as exc:
                QMessageBox.critical(self, "Error", f"Failed to export: {exc}")

    def _copy_svg(self) -> None:
        if not self._ensure_svg():
            QMessageBox.warning(self, "No Diagram", "Render the diagram first.")
            return
        clipboard = QApplication.clipboard()
        if clipboard:
            clipboard.setText(self._last_svg)
            self.statusBar().showMessage("SVG copied to clipboard", 2000)

    def _ensure_svg(self) -> bool:
        if hasattr(self, "_last_svg") and self._last_svg:
            return True
        if self._external_browser_preview:
            result = self.renderer.render_svg(
                self.editor.toPlainText(),
                theme=self._mermaid_theme,
                background_color=self._preview_background_color(),
                normalize_for_qtsvg=False,
            )
            if result.success and result.svg_content:
                self._last_svg = result.svg_content
                return True
            self._show_preview_error("Mermaid Error\n\nUnable to generate SVG for export.")
            return False
        if self._use_web_preview and self.preview_web is not None:
            svg = self._get_svg_from_web_preview()
            if svg:
                self._last_svg = svg
                return True
            self._show_preview_error("Mermaid Error\n\nUnable to read SVG from web preview.")
            return False
        self._show_preview_error("Mermaid web preview is unavailable. Install/enable Qt WebEngine.")
        return False

    def _copy_png(self) -> None:
        if self._external_browser_preview:
            result = self.renderer.render_png(
                self.editor.toPlainText(),
                theme=self._mermaid_theme,
                background_color=self._preview_background_color(),
                scale=self._external_browser_png_scale(),
            )
            pixmap = None
            if result.success and result.png_bytes:
                pixmap = QPixmap()
                pixmap.loadFromData(result.png_bytes, "PNG")
        elif self._use_web_preview and self.preview_web is not None:
            pixmap = self.preview_web.grab()
        else:
            pixmap = self.preview_pixmap
        if not pixmap:
            QMessageBox.warning(self, "No Diagram", "Render the diagram first.")
            return
        clipboard = QApplication.clipboard()
        if clipboard:
            buffer = QBuffer()
            buffer.open(QIODevice.WriteOnly)
            pixmap.save(buffer, "PNG")
            png_bytes = bytes(buffer.data())
            mime = QMimeData()
            mime.setData("image/png", png_bytes)
            mime.setImageData(pixmap.toImage())
            clipboard.setMimeData(mime)
            self.statusBar().showMessage("PNG copied to clipboard", 2000)

    def _apply_web_zoom_level(self) -> None:
        if not self._use_web_preview or self.preview_web is None:
            return
        zoom = max(0.2, min(4.0, 1.0 + (self.preview_zoom_level * 0.1)))
        script = f"if (window.spSetZoom) window.spSetZoom({zoom});"
        self.preview_web.page().runJavaScript(script)

    def _get_svg_from_web_preview(self) -> Optional[str]:
        if not self._use_web_preview or self.preview_web is None:
            return None
        loop = QEventLoop(self)
        holder = {"done": False, "value": None}

        def _callback(value):
            holder["done"] = True
            holder["value"] = value
            loop.quit()

        self.preview_web.page().runJavaScript(
            "window.spGetSvg ? window.spGetSvg() : '';",
            _callback,
        )
        QTimer.singleShot(1500, loop.quit)
        loop.exec()
        value = holder.get("value")
        if isinstance(value, str) and "<svg" in value:
            return value
        return None

    def _build_mermaid_html(
        self,
        mermaid_text: str,
        error_message: str = "",
        *,
        include_browser_controls: bool = False,
        payload_js_url: str = "",
        pre_rendered_svg: str = "",
        pre_rendered_png_data_url: str = "",
    ) -> str:
        preview_bg = theme_value('mermaid_editor.preview.bg', '#f8f8f8')
        preview_text = theme_value('mermaid_editor.preview.text', '#000000')
        mermaid_theme = json.dumps(self._mermaid_theme)
        escaped_source = json.dumps(mermaid_text)
        escaped_pre_rendered_svg = json.dumps(pre_rendered_svg or "")
        escaped_pre_rendered_png = json.dumps(pre_rendered_png_data_url or "")
        escaped_error = json.dumps(error_message)
        controls_enabled = "true" if include_browser_controls else "false"
        payload_js_url_json = json.dumps(payload_js_url or "")
        error_bg = json.dumps(theme_value("mermaid_editor.error.bg", "#ffffff"))
        error_title = json.dumps(theme_value("mermaid_editor.error.title", "#cc0000"))
        error_msg = json.dumps(theme_value("mermaid_editor.error.message", "#333333"))
        error_box_fill = json.dumps(theme_value("mermaid_editor.error.box_fill", "#ffe6e6"))
        error_box_stroke = json.dumps(theme_value("mermaid_editor.error.box_stroke", "#ff9999"))
        error_box_text = json.dumps(theme_value("mermaid_editor.error.box_text", "#333333"))
        error_font = json.dumps(theme_value("mermaid_editor.error.font_family", "monospace"))
        error_title_size = int(theme_value("mermaid_editor.error.title_size_px", 24))
        error_title_weight = json.dumps(theme_value("mermaid_editor.error.title_weight", "bold"))
        error_box_font_size = int(theme_value("mermaid_editor.error.box_font_size_px", 13))
        error_box_line_height = float(theme_value("mermaid_editor.error.box_line_height", 1.4))
        initial_zoom = max(0.2, min(4.0, 1.0 + (self.preview_zoom_level * 0.1)))
        local_mermaid_js = json.dumps((Path(__file__).resolve().parents[2] / "assets" / "vendor" / "mermaid.min.js").as_uri())
        return f"""<!doctype html>
<html>
<head>
    <meta charset=\"utf-8\" />
    <style>
        html, body {{ margin: 0; padding: 0; width: 100%; height: 100%; background: {preview_bg}; color: {preview_text}; overflow: hidden; }}
        body {{ font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }}
        #app-shell {{ width: 100%; height: 100%; display: flex; flex-direction: column; }}
        #browser-controls {{
            display: none;
            align-items: center;
            gap: 10px;
            padding: 10px 12px;
            border-bottom: 1px solid rgba(0, 0, 0, 0.12);
            background: rgba(255, 255, 255, 0.88);
            backdrop-filter: blur(10px);
            flex: 0 0 auto;
        }}
        #browser-controls button {{
            appearance: none;
            border: 1px solid rgba(0, 0, 0, 0.18);
            background: #ffffff;
            color: #1a1a1a;
            border-radius: 8px;
            padding: 7px 12px;
            font: inherit;
            cursor: pointer;
        }}
        #browser-controls button:hover {{ background: #f3f5f7; }}
        #browser-controls button:disabled {{ opacity: 0.55; cursor: default; }}
        #browser-status {{
            font-size: 13px;
            color: rgba(0, 0, 0, 0.65);
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}
        #browser-controls .spacer {{ flex: 1 1 auto; }}
        #viewport {{ width: 100%; flex: 1 1 auto; overflow: hidden; cursor: default; user-select: none; }}
        #diagram-host {{ width: 100%; height: 100%; position: relative; overflow: visible; }}
        #diagram-host svg {{ position: absolute; left: 0; top: 0; max-width: none; max-height: none; transform-origin: 0 0; }}
    </style>
    <script>
        let viewport = null;
        let host = null;
        let browserControls = null;
        let browserStatus = null;
        const state = {{ zoom: {initial_zoom}, tx: 0, ty: 0, panning: false, panX: 0, panY: 0 }};
        const wheelState = {{ accumulator: 0 }};
        const includeBrowserControls = {controls_enabled};
        const payloadJsUrl = {payload_js_url_json};
        const initialPreRenderedSvg = {escaped_pre_rendered_svg};
        const initialPreRenderedPngDataUrl = {escaped_pre_rendered_png};
        let preRenderedPngDataUrl = initialPreRenderedPngDataUrl;
        let preRenderedSvgText = initialPreRenderedSvg;
        let payloadVersion = 0;
        let payloadPollTimer = null;
        const errorTheme = {{
            bg: {error_bg},
            title: {error_title},
            message: {error_msg},
            boxFill: {error_box_fill},
            boxStroke: {error_box_stroke},
            boxText: {error_box_text},
            fontFamily: {error_font},
            titleSize: {error_title_size},
            titleWeight: {error_title_weight},
            boxFontSize: {error_box_font_size},
            boxLineHeight: {error_box_line_height}
        }};

        function currentSvg() {{
            return host ? host.querySelector('svg') : null;
        }}

        function showPreRenderedPng(dataUrl) {{
            return new Promise((resolve, reject) => {{
                const img = new Image();
                img.onload = () => {{
                    const width = Math.max(1, img.naturalWidth || 1);
                    const height = Math.max(1, img.naturalHeight || 1);
                    const namespace = 'http://www.w3.org/2000/svg';
                    const svg = document.createElementNS(namespace, 'svg');
                    svg.setAttribute('xmlns', namespace);
                    svg.setAttribute('width', String(width));
                    svg.setAttribute('height', String(height));
                    svg.setAttribute('viewBox', `0 0 ${{width}} ${{height}}`);
                    const image = document.createElementNS(namespace, 'image');
                    image.setAttribute('href', dataUrl);
                    image.setAttribute('width', String(width));
                    image.setAttribute('height', String(height));
                    image.setAttribute('preserveAspectRatio', 'xMidYMid meet');
                    svg.appendChild(image);
                    if (host) host.replaceChildren(svg);
                    resolve(true);
                }};
                img.onerror = () => reject(new Error('Failed to load CLI-rendered Mermaid preview.'));
                img.src = dataUrl;
            }});
        }}

        function setStatus(message) {{
            if (browserStatus) browserStatus.textContent = message || '';
        }}

        function escapeHtml(value) {{
            return String(value)
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;');
        }}

        function buildErrorSvg(message, title = 'Mermaid Render Error') {{
            const safeMessage = escapeHtml(message || 'Unknown Mermaid render error').replace(/\\n/g, '<br/>');
            return `
                <svg width="800" height="400" viewBox="0 0 800 400" xmlns="http://www.w3.org/2000/svg">
                    <rect width="800" height="400" fill="${{errorTheme.bg}}"/>
                    <defs>
                        <style type="text/css"><![CDATA[
                            .error-title {{ font-size: ${{errorTheme.titleSize}}px; font-weight: ${{errorTheme.titleWeight}}; fill: ${{errorTheme.title}}; font-family: ${{errorTheme.fontFamily}}; }}
                            .error-box {{ fill: ${{errorTheme.boxFill}}; stroke: ${{errorTheme.boxStroke}}; stroke-width: 2; }}
                        ]]></style>
                    </defs>
                    <rect class="error-box" x="20" y="20" width="760" height="360" rx="5" ry="5"/>
                    <text class="error-title" x="40" y="60">${{escapeHtml(title)}}</text>
                    <foreignObject x="40" y="90" width="720" height="270">
                        <div xmlns="http://www.w3.org/1999/xhtml"
                             style="font-family: ${{errorTheme.fontFamily}}; font-size: ${{errorTheme.boxFontSize}}px; color: ${{errorTheme.boxText}}; white-space: pre-wrap; word-break: break-word; line-height: ${{errorTheme.boxLineHeight}};">
                            ${{safeMessage}}
                        </div>
                    </foreignObject>
                </svg>
            `;
        }}

        function applyTransform() {{
            const svg = currentSvg();
            if (!svg) return;
            svg.style.transform = `translate(${{state.tx}}px, ${{state.ty}}px) scale(${{state.zoom}})`;
        }}

        function centerSvgAtZoom(zoom) {{
            const svg = currentSvg();
            if (!svg || !viewport) return;
            const rect = viewport.getBoundingClientRect();
            const bbox = fitSvgToCanvas(svg);
            state.zoom = Math.max(0.2, Math.min(4.0, zoom));
            state.tx = Math.round((rect.width - (bbox.width * state.zoom)) / 2 - (bbox.x * state.zoom));
            state.ty = Math.round((rect.height - (bbox.height * state.zoom)) / 2 - (bbox.y * state.zoom));
            applyTransform();
        }}

        function fitSvgToCanvas(svg) {{
            // Mermaid normally emits width="100%". Resolve that responsive size
            // to the intrinsic viewBox before applying our own transform;
            // otherwise the browser scales once and Fit scales it a second time.
            const viewBox = svg.viewBox && svg.viewBox.baseVal
                ? svg.viewBox.baseVal
                : null;
            if (viewBox && viewBox.width > 0 && viewBox.height > 0) {{
                svg.style.width = `${{viewBox.width}}px`;
                svg.style.height = `${{viewBox.height}}px`;
                return {{
                    x: 0,
                    y: 0,
                    width: Math.max(1, Math.ceil(viewBox.width)),
                    height: Math.max(1, Math.ceil(viewBox.height)),
                }};
            }}
            try {{
                if (svg && typeof svg.getBBox === 'function') {{
                    const box = svg.getBBox();
                    if (box && box.width > 0 && box.height > 0) {{
                        svg.style.width = `${{box.width}}px`;
                        svg.style.height = `${{box.height}}px`;
                        return {{
                            x: 0,
                            y: 0,
                            width: Math.max(1, Math.ceil(box.width)),
                            height: Math.max(1, Math.ceil(box.height)),
                        }};
                    }}
                }}
            }} catch (_err) {{
                // Fall back to the intrinsic SVG box below.
            }}
            const width = svg.width && svg.width.baseVal ? svg.width.baseVal.value : 1200;
            const height = svg.height && svg.height.baseVal ? svg.height.baseVal.value : 800;
            svg.style.width = `${{Math.max(1, width || 1200)}}px`;
            svg.style.height = `${{Math.max(1, height || 800)}}px`;
            return {{
                x: 0,
                y: 0,
                width: Math.max(1, Math.ceil(width || 1200)),
                height: Math.max(1, Math.ceil(height || 800)),
            }};
        }}

        function fitDiagram(fillFactor = 1.0) {{
            const svg = currentSvg();
            if (!svg || !viewport) return;
            const rect = viewport.getBoundingClientRect();
            const bbox = fitSvgToCanvas(svg);
            const fitZoom = Math.max(
                0.2,
                Math.min(
                    4.0,
                    Math.min(rect.width / bbox.width, rect.height / bbox.height) * 0.96 * fillFactor
                )
            );
            centerSvgAtZoom(fitZoom);
        }}

        function scheduleFitDiagram(fillFactor = 1.0) {{
            window.requestAnimationFrame(() => {{
                window.requestAnimationFrame(() => {{
                    fitDiagram(fillFactor);
                }});
            }});
        }}

        function zoomAbout(delta, cx, cy) {{
            const oldZoom = state.zoom;
            const nextZoom = Math.max(0.2, Math.min(4.0, oldZoom + (0.1 * delta)));
            if (Math.abs(nextZoom - oldZoom) < 1e-9) return;
            state.tx = cx - ((cx - state.tx) * (nextZoom / oldZoom));
            state.ty = cy - ((cy - state.ty) * (nextZoom / oldZoom));
            state.zoom = nextZoom;
            applyTransform();
        }}

        function stepZoom(delta) {{
            if (!viewport || !currentSvg()) return;
            const rect = viewport.getBoundingClientRect();
            zoomAbout(delta, rect.width / 2, rect.height / 2);
        }}

        function loadScript(url) {{
            return new Promise((resolve, reject) => {{
                const script = document.createElement('script');
                script.src = url;
                script.async = true;
                script.onload = () => resolve(true);
                script.onerror = () => reject(new Error(`Failed to load script: ${{url}}`));
                document.head.appendChild(script);
            }});
        }}

        async function ensureMermaid() {{
            if (window.mermaid) return window.mermaid;
            try {{
                await loadScript({local_mermaid_js});
            }} catch (localErr) {{
                try {{
                    await loadScript('https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js');
                }} catch (cdnErr) {{
                    const localMessage = localErr && localErr.message ? localErr.message : String(localErr);
                    const cdnMessage = cdnErr && cdnErr.message ? cdnErr.message : String(cdnErr);
                    throw new Error(`Local Mermaid runtime: ${{localMessage}}\nCDN fallback: ${{cdnMessage}}`);
                }}
            }}
            if (!window.mermaid) throw new Error('Mermaid runtime not available.');
            return window.mermaid;
        }}

        function ensureSvgNamespaces(svgText) {{
            let text = String(svgText || '');
            if (!text) return text;
            if (!/xmlns=/.test(text)) {{
                text = text.replace('<svg', '<svg xmlns="http://www.w3.org/2000/svg"', 1);
            }}
            if (!/xmlns:xlink=/.test(text)) {{
                text = text.replace('<svg', '<svg xmlns:xlink="http://www.w3.org/1999/xlink"', 1);
            }}
            return text;
        }}

        function getSerializedSvg() {{
            if (preRenderedSvgText) {{
                return ensureSvgNamespaces(preRenderedSvgText);
            }}
            const svg = currentSvg();
            if (!svg) return '';
            const clone = svg.cloneNode(true);
            const styleAttr = clone.getAttribute('style') || '';
            const keptStyle = styleAttr
                .split(';')
                .map((part) => part.trim())
                .filter((part) => part && !part.startsWith('transform:') && !part.startsWith('max-width:'))
                .join('; ');
            if (keptStyle) {{
                clone.setAttribute('style', keptStyle);
            }} else {{
                clone.removeAttribute('style');
            }}
            const serializer = new XMLSerializer();
            let text = serializer.serializeToString(clone);
            text = ensureSvgNamespaces(text);
            return text;
        }}

        window.spGetSvg = () => getSerializedSvg();

        function triggerDownload(url, filename) {{
            const link = document.createElement('a');
            link.href = url;
            link.download = filename;
            document.body.appendChild(link);
            link.click();
            link.remove();
        }}

        async function rasterizeSvgToCanvas() {{
            const svg = currentSvg();
            const svgText = getSerializedSvg();
            if (!svg || !svgText) {{
                throw new Error('No diagram available to export as PNG.');
            }}

            const size = fitSvgToCanvas(svg);
            const canvas = document.createElement('canvas');
            canvas.width = size.width;
            canvas.height = size.height;
            const ctx = canvas.getContext('2d');
            if (!ctx) throw new Error('Canvas context unavailable.');
            ctx.fillStyle = {json.dumps(preview_bg)};
            ctx.fillRect(0, 0, canvas.width, canvas.height);

            const img = new Image();
            const dataUrl = `data:image/svg+xml;charset=utf-8,${{encodeURIComponent(svgText)}}`;
            await new Promise((resolve, reject) => {{
                img.onload = () => resolve(true);
                img.onerror = () => reject(new Error('Failed to rasterize SVG for PNG export.'));
                img.src = dataUrl;
            }});
            ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
            return canvas;
        }}

        async function getPngBlob() {{
            if (preRenderedPngDataUrl) {{
                const img = new Image();
                await new Promise((resolve, reject) => {{
                    img.onload = () => resolve(true);
                    img.onerror = () => reject(new Error('Failed to load pre-rendered PNG.'));
                    img.src = preRenderedPngDataUrl;
                }});
                const outputScale = Math.max(1.0, Math.min(4.0, state.zoom));
                const canvas = document.createElement('canvas');
                canvas.width = Math.max(1, Math.round(img.naturalWidth * outputScale));
                canvas.height = Math.max(1, Math.round(img.naturalHeight * outputScale));
                const ctx = canvas.getContext('2d');
                if (!ctx) {{
                    throw new Error('Canvas context unavailable.');
                }}
                ctx.fillStyle = {json.dumps(preview_bg)};
                ctx.fillRect(0, 0, canvas.width, canvas.height);
                ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
                const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
                if (!blob) {{
                    throw new Error('Failed to prepare PNG blob.');
                }}
                return blob;
            }}
            const canvas = await rasterizeSvgToCanvas();
            const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
            if (!blob) {{
                throw new Error('Failed to prepare PNG blob.');
            }}
            return blob;
        }}

        async function copyTextToClipboard(text) {{
            if (navigator.clipboard && navigator.clipboard.writeText) {{
                await navigator.clipboard.writeText(text);
                return true;
            }}
            const textarea = document.createElement('textarea');
            textarea.value = text;
            textarea.setAttribute('readonly', '');
            textarea.style.position = 'fixed';
            textarea.style.opacity = '0';
            document.body.appendChild(textarea);
            textarea.focus();
            textarea.select();
            try {{
                return document.execCommand('copy');
            }} finally {{
                textarea.remove();
            }}
        }}

        async function exportSvg() {{
            const svgText = getSerializedSvg();
            if (!svgText) {{
                setStatus('No SVG available to save.');
                return;
            }}
            const blob = new Blob([svgText], {{ type: 'image/svg+xml;charset=utf-8' }});
            const url = URL.createObjectURL(blob);
            triggerDownload(url, 'diagram.svg');
            URL.revokeObjectURL(url);
            setStatus('Saved SVG.');
        }}

        async function exportPng() {{
            try {{
                if (preRenderedPngDataUrl) {{
                    const blob = await getPngBlob();
                    const pngUrl = URL.createObjectURL(blob);
                    triggerDownload(pngUrl, 'diagram.png');
                    setTimeout(() => URL.revokeObjectURL(pngUrl), 0);
                    setStatus('Exported PNG.');
                    return;
                }}
                const canvas = await rasterizeSvgToCanvas();
                const pngUrl = canvas.toDataURL('image/png');
                triggerDownload(pngUrl, 'diagram.png');
                setStatus('Exported PNG.');
            }} catch (err) {{
                setStatus(err && err.message ? err.message : String(err));
            }}
        }}

        async function copySvg() {{
            const svgText = getSerializedSvg();
            if (!svgText) {{
                setStatus('No SVG available to copy.');
                return;
            }}
            try {{
                const copied = await copyTextToClipboard(svgText);
                setStatus(copied ? 'Copied SVG to clipboard.' : 'Browser blocked SVG clipboard copy.');
            }} catch (err) {{
                setStatus(err && err.message ? err.message : 'Browser blocked SVG clipboard copy.');
            }}
        }}

        async function copyPng() {{
            try {{
                if (!(navigator.clipboard && window.ClipboardItem)) {{
                    setStatus('PNG clipboard copy is not available in this browser context.');
                    return;
                }}
                const blob = await getPngBlob();
                if (!blob) {{
                    setStatus('Failed to prepare PNG clipboard data.');
                    return;
                }}
                await navigator.clipboard.write([
                    new ClipboardItem({{ 'image/png': blob }})
                ]);
                setStatus('Copied PNG to clipboard.');
            }} catch (err) {{
                setStatus(err && err.message ? err.message : 'Browser blocked PNG clipboard copy.');
            }}
        }}

        function bindBrowserControls() {{
            if (!includeBrowserControls || !browserControls) return;
            browserControls.style.display = 'flex';
            const zoomOutBtn = document.getElementById('zoom-out-btn');
            const zoomInBtn = document.getElementById('zoom-in-btn');
            const fitBtn = document.getElementById('fit-btn');
            const saveSvgBtn = document.getElementById('save-svg-btn');
            const exportPngBtn = document.getElementById('export-png-btn');
            const copySvgBtn = document.getElementById('copy-svg-btn');
            const copyPngBtn = document.getElementById('copy-png-btn');
            if (zoomOutBtn) zoomOutBtn.addEventListener('click', () => stepZoom(-1));
            if (zoomInBtn) zoomInBtn.addEventListener('click', () => stepZoom(1));
            if (fitBtn) fitBtn.addEventListener('click', () => scheduleFitDiagram());
            if (saveSvgBtn) saveSvgBtn.addEventListener('click', () => void exportSvg());
            if (exportPngBtn) exportPngBtn.addEventListener('click', () => void exportPng());
            if (copySvgBtn) copySvgBtn.addEventListener('click', () => void copySvg());
            if (copyPngBtn) copyPngBtn.addEventListener('click', () => void copyPng());
            setStatus('Mouse wheel or Ctrl+scroll to zoom. Two-finger scroll or right-drag to pan. Keys: +, -, 0. Export payloads loading...');
        }}

        function loadPayloadScript() {{
            if (!payloadJsUrl) return;
            const script = document.createElement('script');
            script.src = `${{payloadJsUrl}}?v=${{Date.now()}}`;
            script.async = true;
            script.onload = () => {{
                const payload = window.__SP_MERMAID_PAYLOAD__;
                if (!payload || !payload.version || payload.version === payloadVersion) return;
                payloadVersion = payload.version;
                preRenderedSvgText = payload.svg || '';
                preRenderedPngDataUrl = payload.pngDataUrl || '';
                setStatus('Export payloads ready. Mouse wheel or Ctrl+scroll to zoom. Two-finger scroll or right-drag to pan. Keys: +, -, 0.');
            }};
            script.onerror = () => {{}};
            document.head.appendChild(script);
            setTimeout(() => script.remove(), 0);
        }}

        window.spSetZoom = (zoom) => {{
            const next = Math.max(0.2, Math.min(4.0, Number(zoom) || 1.0));
            if (!viewport || !currentSvg()) return;
            const rect = viewport.getBoundingClientRect();
            const cx = rect.width / 2;
            const cy = rect.height / 2;
            const old = state.zoom;
            state.zoom = old;
            zoomAbout((next - old) / 0.1, cx, cy);
        }};

        window.spFitDiagram = () => {{
            scheduleFitDiagram();
        }};

        function bindInteractions() {{
            if (!viewport) return;
            viewport.addEventListener('wheel', (event) => {{
                event.preventDefault();
                const rawDelta = Number(event.deltaY || 0);
                const legacyWheelDelta = Math.abs(Number(event.wheelDeltaY || 0));
                const windowsPlatform = /Win/.test(navigator.platform || '');
                const discreteMouseWheel = event.deltaMode !== 0 ||
                    (!windowsPlatform && legacyWheelDelta >= 120 && legacyWheelDelta % 120 === 0 && !event.deltaX);
                const primaryModifier = event.ctrlKey || event.metaKey;
                const wantsZoom = primaryModifier || discreteMouseWheel;
                if (!wantsZoom) {{
                    // Precision touchpads report continuous pixel deltas. Pan
                    // the canvas on both axes, matching normal two-finger
                    // scrolling in document and diagram applications.
                    state.tx -= Number(event.deltaX || 0);
                    state.ty -= rawDelta;
                    applyTransform();
                    return;
                }}
                if (!rawDelta) return;
                wheelState.accumulator += rawDelta;
                const wheelStep = primaryModifier && !discreteMouseWheel ? 40 : 120;
                if (Math.abs(wheelState.accumulator) < wheelStep) return;
                const rect = viewport.getBoundingClientRect();
                const cx = event.clientX - rect.left;
                const cy = event.clientY - rect.top;
                const steps = Math.trunc(Math.abs(wheelState.accumulator) / wheelStep);
                const direction = wheelState.accumulator < 0 ? 1 : -1;
                for (let i = 0; i < steps; i += 1) {{
                    zoomAbout(direction, cx, cy);
                }}
                wheelState.accumulator -= direction < 0 ? (steps * wheelStep) : (-steps * wheelStep);
            }}, {{ passive: false }});

            viewport.addEventListener('mousedown', (event) => {{
                // Match PlantUML behavior: pan with right mouse drag only.
                if (event.button !== 2) return;
                state.panning = true;
                state.panX = event.clientX;
                state.panY = event.clientY;
                viewport.style.cursor = 'grabbing';
                event.preventDefault();
            }});

            window.addEventListener('mousemove', (event) => {{
                if (!state.panning) return;
                const dx = event.clientX - state.panX;
                const dy = event.clientY - state.panY;
                state.panX = event.clientX;
                state.panY = event.clientY;
                state.tx += dx;
                state.ty += dy;
                applyTransform();
            }});

            window.addEventListener('mouseup', (event) => {{
                if (event.button !== 2 || !state.panning) return;
                state.panning = false;
                if (viewport) viewport.style.cursor = 'default';
                event.preventDefault();
            }});

            viewport.addEventListener('dragstart', (event) => {{
                event.preventDefault();
            }});

            viewport.addEventListener('contextmenu', (event) => {{
                if (state.panning) event.preventDefault();
            }});

            window.addEventListener('keydown', (event) => {{
                if (event.target && ['INPUT', 'TEXTAREA'].includes(event.target.tagName)) return;
                if (event.target && event.target.isContentEditable) return;
                if (event.ctrlKey || event.metaKey || event.altKey) return;
                const key = event.key.toLowerCase();
                const up = key === 'arrowup' || key === 'k';
                const down = key === 'arrowdown' || key === 'j';
                if (event.shiftKey && (up || down)) {{
                    stepZoom(key === 'arrowup' || key === 'j' ? 1 : -1);
                    event.preventDefault();
                }} else if (!event.shiftKey && ['arrowleft', 'h', 'arrowright', 'l', 'arrowup', 'k', 'arrowdown', 'j'].includes(key)) {{
                    if (key === 'arrowleft' || key === 'h') state.tx += 40;
                    if (key === 'arrowright' || key === 'l') state.tx -= 40;
                    if (up) state.ty += 40;
                    if (down) state.ty -= 40;
                    applyTransform();
                    event.preventDefault();
                }} else if (event.key === '+' || event.key === '=') {{
                    stepZoom(1);
                    event.preventDefault();
                }} else if (event.key === '-' || event.key === '_') {{
                    stepZoom(-1);
                    event.preventDefault();
                }} else if (event.key === '0') {{
                    fitDiagram();
                    event.preventDefault();
                }}
            }});
        }}

        async function renderDiagram() {{
            const forcedError = {escaped_error};
            if (forcedError) {{
                if (host) host.innerHTML = buildErrorSvg(forcedError);
                state.tx = 0;
                state.ty = 0;
                state.zoom = {initial_zoom};
                applyTransform();
                setStatus('Mermaid render error.');
                return;
            }}
            if (initialPreRenderedPngDataUrl) {{
                try {{
                    await showPreRenderedPng(initialPreRenderedPngDataUrl);
                }} catch (err) {{
                    if (initialPreRenderedSvg && host) host.innerHTML = initialPreRenderedSvg;
                }}
                scheduleFitDiagram(1.12);
                setStatus(includeBrowserControls ? 'Rendered by Mermaid CLI. Mouse wheel or Ctrl+scroll to zoom. Two-finger scroll or right-drag to pan. Keys: +, -, 0.' : '');
                return;
            }}
            if (initialPreRenderedSvg) {{
                if (host) host.innerHTML = initialPreRenderedSvg;
                scheduleFitDiagram(1.12);
                setStatus(includeBrowserControls ? 'Rendered by Mermaid CLI. Mouse wheel or Ctrl+scroll to zoom. Two-finger scroll or right-drag to pan. Keys: +, -, 0.' : '');
                return;
            }}
            const source = {escaped_source};
            if (!source || !source.trim()) {{
                if (host) host.innerHTML = buildErrorSvg('Enter Mermaid diagram code here...', 'Mermaid Preview');
                state.tx = 0;
                state.ty = 0;
                state.zoom = {initial_zoom};
                applyTransform();
                setStatus('No Mermaid source to render.');
                return;
            }}
            try {{
                const mermaid = await ensureMermaid();
                mermaid.initialize({{
                    startOnLoad: false,
                    securityLevel: 'loose',
                    theme: {mermaid_theme},
                    fontFamily: 'Arial, Helvetica, "DejaVu Sans", "Noto Sans", sans-serif',
                    flowchart: {{ htmlLabels: true }},
                    sequence: {{ wrap: true, wrapPadding: 12 }}
                }});
                const id = `sp-mermaid-${{Date.now()}}`;
                const rendered = await mermaid.render(id, source);
                if (host) host.innerHTML = rendered.svg;
                // Give a freshly rendered diagram a little more presence than
                // a strict contain-fit. The Fit control still restores the
                // complete diagram with comfortable margins.
                scheduleFitDiagram(1.12);
                setStatus(includeBrowserControls ? 'Rendered. Mouse wheel or Ctrl+scroll to zoom. Two-finger scroll or right-drag to pan. Keys: +, -, 0. Export payloads loading...' : '');
            }} catch (err) {{
                const errorDetail = err && err.stack ? err.stack : (err && err.message ? err.message : String(err));
                if (host) host.innerHTML = buildErrorSvg(errorDetail);
                state.tx = 0;
                state.ty = 0;
                state.zoom = {initial_zoom};
                applyTransform();
                setStatus('Mermaid render error.');
            }}
        }}

        window.addEventListener('DOMContentLoaded', () => {{
            browserControls = document.getElementById('browser-controls');
            browserStatus = document.getElementById('browser-status');
            viewport = document.getElementById('viewport');
            host = document.getElementById('diagram-host');
            bindBrowserControls();
            bindInteractions();
            if (payloadJsUrl) {{
                loadPayloadScript();
                payloadPollTimer = window.setInterval(loadPayloadScript, 1500);
            }}
            renderDiagram();
        }});
    </script>
</head>
<body>
    <div id=\"app-shell\">
        <div id=\"browser-controls\">
            <button id=\"zoom-out-btn\" type=\"button\">Zoom -</button>
            <button id=\"zoom-in-btn\" type=\"button\">Zoom +</button>
            <button id=\"fit-btn\" type=\"button\">Fit</button>
            <button id=\"save-svg-btn\" type=\"button\">Save SVG</button>
            <button id=\"export-png-btn\" type=\"button\">Export PNG</button>
            <button id=\"copy-svg-btn\" type=\"button\">Copy SVG</button>
            <button id=\"copy-png-btn\" type=\"button\">Copy PNG</button>
            <div class=\"spacer\"></div>
            <div id=\"browser-status\"></div>
        </div>
        <div id=\"viewport\">
            <div id=\"diagram-host\"></div>
        </div>
    </div>
</body>
</html>
"""

    def _web_preview_base_url(self) -> QUrl:
        assets_dir = Path(__file__).resolve().parents[2] / "assets"
        return QUrl.fromLocalFile(str(assets_dir) + os.sep)
