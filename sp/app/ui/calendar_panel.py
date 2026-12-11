from __future__ import annotations

from pathlib import Path
import html
import tempfile
import re
import os
import calendar
import queue
import threading
import time
from datetime import date as Date, datetime, timedelta
from typing import Optional, Callable

from PySide6.QtCore import Qt, Signal, QDate, QEvent, QTimer, QByteArray, QRect, QMimeData, QUrl, QPoint, QItemSelectionModel
from PySide6.QtGui import QFont, QTextCharFormat, QKeyEvent, QColor, QIcon, QPainter, QPixmap, QPalette, QBrush, QDrag, QDesktopServices
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QApplication,
    QCalendarWidget,
    QTableView,
    QAbstractItemView,
    QTreeWidget,
    QTreeWidgetItem,
    QTreeWidgetItemIterator,
    QVBoxLayout,
    QWidget,
    QMenu,
    QLabel,
    QMessageBox,
    QHBoxLayout,
    QSplitter,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QCheckBox,
    QSizePolicy,
    QToolButton,
    QTextBrowser,
    QStyle,
    QTabWidget,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QDialog,
    QComboBox,
    QSpinBox,
    QDialogButtonBox,
    QLayout,
    QFrame,
)
from PySide6.QtCore import QSize
from PySide6.QtSvg import QSvgRenderer
from shiboken6 import Shiboken

from sp.server.adapters.files import LEGACY_SUFFIX, PAGE_SUFFIX, PAGE_SUFFIXES
from sp.app import config
from sp.app.external_launch import open_path_in_system
from sp.app import indexer
from sp.logging_flags import log_enabled
from .theme import apply_menu_theme, theme_color, theme_value
from .canvas_navigation import install_primary_wheel_zoom, _is_precision_scroll
from .path_utils import path_to_colon, ensure_root_colon_link
from .task_style import (
    contrast_text_color,
    due_colors_from_due_str,
    priority_brush,
    priority_time_label,
    relative_day_label,
    TaskSemanticColorDelegate,
)
from markdown import markdown as render_markdown
from .ai_chat_panel import ApiWorker, resolve_operations_server_and_model
from .date_insert_dialog import DateInsertDialog, journal_day_file_days, journal_day_text_format
from .screen_positioning import popup_available_geometry, clamp_popup_top_left
from .task_tag_filter import TaskTagFilterDialog, normalized_tags
from .task_list_actions import TaskListActionsMixin, TaskDateQuickMenu, TASK_MUTATION_GRACE_MS
from sp.app.task_mutations import TaskMutationTarget, mutate_task, undo_file_mutation


PATH_ROLE = Qt.UserRole + 1
LINE_ROLE = Qt.UserRole + 2
RECENT_ACTION_ROLE = Qt.UserRole + 50
RECENT_MODIFIED_ROLE = Qt.UserRole + 51
PRINT_LINK_PATTERN = re.compile(
    r"(?P<md>\[(?P<md_label>[^\]]+)\]\((?P<md_url>[^\s)]+)\))|"
    r"(?P<wiki>\[(?P<wiki_link>[^\]|]+)\|(?P<wiki_label>[^\]]+)\])"
)


class MultiSelectCalendarDelegate(QStyledItemDelegate):
    """Custom delegate to paint multi-selected dates with highlighting."""
    
    def __init__(self, parent=None, calendar_widget=None):
        super().__init__(parent)
        self.multi_selected_dates = set()
        self.highlight_color = theme_color("calendar_panel.multi_select.highlight", "#4A90E2")
        self.text_color = theme_color("calendar_panel.multi_select.text", "#FFFFFF")
        self.calendar_widget = calendar_widget

    @staticmethod
    def _first_data_row(model) -> int:
        rows = model.rowCount()
        cols = model.columnCount()
        for r in range(rows):
            for c in range(cols):
                val = model.index(r, c).data(int(Qt.ItemDataRole.DisplayRole))
                if isinstance(val, int) and 1 <= val <= 31:
                    return r
        return 0

    def _date_for_index_with_role(self, index) -> tuple[QDate, Optional[int]]:
        # Prefer exact per-cell date payload when available.
        for role in (int(Qt.ItemDataRole.UserRole), int(Qt.ItemDataRole.EditRole)):
            try:
                date_val = index.data(role)
            except Exception:
                date_val = None
            if isinstance(date_val, QDate) and date_val.isValid():
                return date_val, role

        # Fallback for model variants that only expose day number.
        if not self.calendar_widget:
            return QDate(), None
        year = self.calendar_widget.yearShown()
        month = self.calendar_widget.monthShown()
        first = QDate(year, month, 1)
        if not first.isValid():
            return QDate(), None
        first_day_enum = self.calendar_widget.firstDayOfWeek()
        first_day = int(getattr(first_day_enum, "value", first_day_enum))
        first_of_month_weekday = first.dayOfWeek()  # 1=Mon .. 7=Sun
        leading_days = (first_of_month_weekday - first_day + 7) % 7
        # When the month starts on the first weekday column, Qt still renders
        # a leading week from the previous month in the calendar grid.
        if leading_days == 0:
            leading_days = 7
        model = index.model()
        first_row = self._first_data_row(model) if model is not None else 0
        row = index.row() - first_row
        day_offset = row * 7 + index.column() - leading_days
        return first.addDays(day_offset), None

    def _date_for_index(self, index) -> QDate:
        date_val, _role = self._date_for_index_with_role(index)
        return date_val
    
    def paint(self, painter, option, index):
        # Try multiple ways to get the date from this cell
        date_val = self._date_for_index(index)
        
        # Check if this EXACT date (year, month, day) is in the multi-selection
        is_multi_selected = False
        if isinstance(date_val, QDate) and date_val.isValid():
            # Check if date matches any in multi_selected_dates (exact match: year, month, day)
            for sel_date in self.multi_selected_dates:
                if (sel_date.isValid() and 
                    sel_date.year() == date_val.year() and 
                    sel_date.month() == date_val.month() and 
                    sel_date.day() == date_val.day()):
                    is_multi_selected = True
                    break
        
        if is_multi_selected:
            # Paint base without selection state
            opt = QStyleOptionViewItem(option)
            opt.state &= ~QStyle.State_Selected
            super().paint(painter, opt, index)
            
            # Overlay our custom highlight
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing)
            
            # Paint background
            rect = option.rect.adjusted(2, 2, -2, -2)
            painter.setBrush(QBrush(self.highlight_color))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(rect, 4, 4)
            
            # Draw text
            painter.setPen(self.text_color)
            font = QFont(option.font)
            font.setBold(True)
            font.setWeight(QFont.Bold)
            painter.setFont(font)
            
            text = str(index.data(Qt.DisplayRole))
            if text:
                painter.drawText(option.rect, Qt.AlignCenter, text)
            
            painter.restore()
        else:
            # Use default painting
            super().paint(painter, option, index)
            if date_val == QDate.currentDate():
                painter.save()
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setPen(self.highlight_color)
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(option.rect.adjusted(3, 3, -3, -3), 5, 5)
                painter.setPen(self.calendar_widget.palette().color(QPalette.Text))
                painter.drawText(option.rect, Qt.AlignCenter, str(index.data(Qt.DisplayRole)))
                painter.restore()


class InsightDragList(QListWidget):
    """QListWidget that drags page paths into the editor."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.empty_label = QLabel(self.viewport())
        self.empty_label.setWordWrap(True)
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.empty_label.setForegroundRole(QPalette.PlaceholderText)
        for signal in (self.model().rowsInserted, self.model().rowsRemoved, self.model().modelReset):
            signal.connect(self._update_empty_state)

    def set_empty_text(self, text):
        self.empty_label.setText(text)
        self._update_empty_state()

    def _update_empty_state(self, *_):
        if not Shiboken.isValid(self) or not Shiboken.isValid(self.empty_label):
            return
        self.empty_label.setVisible(self.count() == 0)
        self.empty_label.setGeometry(self.viewport().rect().adjusted(12, 8, -12, -8))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_empty_state()

    def startDrag(self, supportedActions):  # type: ignore[override]
        item = self.currentItem()
        if not item:
            selected = self.selectedItems()
            item = selected[0] if selected else None
        if not item:
            return super().startDrag(supportedActions)
        path = item.data(PATH_ROLE)
        if not path:
            return super().startDrag(supportedActions)
        mime = QMimeData()
        mime.setText(str(path))
        mime.setData("application/x-stillpoint-path", str(path).encode("utf-8"))
        label = item.text()
        path_text = str(path)
        if "#" not in path_text:
            try:
                label = Path(path_text).stem or label
            except Exception:
                pass
        if label:
            mime.setData("application/x-stillpoint-label", label.encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.CopyAction)


class _CalendarFocusBorder(QWidget):
    """Paint focus chrome without repolishing or resizing the panel contents."""

    def __init__(self, parent):
        super().__init__(parent)
        self.color = QColor()
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.hide()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(self.color)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 4, 4)


class CalendarPanel(TaskListActionsMixin, QWidget):
    """Calendar tab with a journal-focused navigation tree."""

    dateActivated = Signal(int, int, int)  # year, month, day
    pageActivated = Signal(str)  # relative path to a page
    taskActivated = Signal(str, int)  # path, line number
    tasksUpdated = Signal()
    taskEditorClosed = Signal(object)  # keyboard task-list position, or None
    taskDatesWillApply = Signal(list)  # affected page paths
    taskDatesApplied = Signal(list)  # affected page paths
    openInWindowRequested = Signal(str)
    pageAboutToBeDeleted = Signal(str)  # emitted BEFORE page deletion (for editor unload)
    pageDeleted = Signal(str)  # emitted AFTER page is deleted
    remoteRequestObserved = Signal(str, float, str)  # state, latency_ms, message

    def __init__(
        self,
        parent=None,
        *,
        font_size_key: str = "calendar_font_size_tabbed",
        splitter_key: str = "calendar_splitter_tabbed",
        header_state_key: str = "calendar_tasks_header_tabbed",
        http_client=None,
        api_base: Optional[str] = None,
    ) -> None:
        super().__init__(parent)
        self.http = http_client
        self.api_base = api_base or os.getenv("ZIMX_API_BASE", "http://127.0.0.1:8734")
        self._font_size_key = font_size_key
        self._font_size = config.load_panel_font_size(self._font_size_key, max(8, self.font().pointSize() or 12))
        self._splitter_key = splitter_key
        self._splitter_save_timer = QTimer(self)
        self._splitter_save_timer.setInterval(200)
        self._splitter_save_timer.setSingleShot(True)
        self._splitter_save_timer.timeout.connect(self._save_splitter_sizes)
        self._header_state_key = header_state_key
        self._header_save_timer = QTimer(self)
        self._header_save_timer.setInterval(200)
        self._header_save_timer.setSingleShot(True)
        self._header_save_timer.timeout.connect(self._save_header_state)
        self._due_task_count: int = 0
        self._insight_file_count = 0
        self._task_tags, self._task_untagged = config.load_calendar_task_tag_filter()
        self._task_tag_filter_vault = config.get_active_vault()
        self._task_tag_dialog: TaskTagFilterDialog | None = None
        self._triage_mode = False
        self._advance_after_refresh = False
        self._focus_after_removed_task = None
        self._last_undo_id = None
        self._last_undo_receipt = None
        self._pending_task_position = None
        self._task_render_signature = None
        self._mutation_grace_active = False
        self._mutation_refresh_timer = QTimer(self)
        self._mutation_refresh_timer.setSingleShot(True)
        self._mutation_refresh_timer.setInterval(TASK_MUTATION_GRACE_MS)
        self._mutation_refresh_timer.timeout.connect(self._finish_task_mutation_grace)
        self._reset_month_swipe()
        self._ai_enabled = config.load_enable_ai_chats()
        self._ai_worker: ApiWorker | None = None
        self._ai_response_buffer: str = ""
        self._page_text_provider: Optional[Callable[[Optional[str]], str]] = None
        self._ai_last_markdown: str = ""
        self._recent_fetch_guard: int = 0
        self._recent_pending_params: Optional[tuple[list[QDate], Optional[str], bool]] = None
        self._recent_fetching: bool = False
        self._recent_data_loaded: bool = False
        self._activity_last_markdown: str = ""
        self._activity_selection_label: str = ""
        self._activity_entries: list[dict] = []
        self._activity_selection_key: tuple = ()
        self._task_date_filter_opener: Optional[Callable[[Optional[QWidget]], None]] = None
        self._task_date_filter_setter: Optional[Callable[[Optional[Date], Optional[Date], Optional[str]], None]] = None
        self._task_date_dialog: QDialog | None = None
        self._task_date_start_cal: QCalendarWidget | None = None
        self._task_date_due_cal: QCalendarWidget | None = None
        self._task_date_apply_start: QCheckBox | None = None
        self._task_date_apply_due: QCheckBox | None = None
        self._task_date_clear_start = False
        self._task_date_clear_due = False
        self._task_date_targets: list[dict] = []
        self._suppress_task_activation = False
        # Avoid syncing the task panel's date filter for programmatic month changes.
        self._suppress_task_filter_sync = False
        self._api_task_cache: dict[tuple[bool, bool, bool], tuple[int, list[dict]]] = {}
        self._api_task_stale: set[tuple[bool, bool, bool]] = set()
        self._task_cache_generation: int = 0
        self._api_task_inflight: set[tuple[bool, bool, bool]] = set()
        self._api_task_error_until: dict[tuple[bool, bool, bool], float] = {}
        self._api_tasks_global_error_until: float = 0.0
        self._api_task_result_queue: queue.Queue[tuple[str, tuple[bool, bool, bool], object]] = queue.Queue()
        self._api_task_result_timer = QTimer(self)
        self._api_task_result_timer.setInterval(200)
        self._api_task_result_timer.timeout.connect(self._drain_task_fetch_results)
        self._api_task_result_timer.start()
        self._remote_mode = False
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh_now)
        self._last_refresh_signature: Optional[tuple] = None
        self._selection_detail_timer = QTimer(self)
        self._selection_detail_timer.setSingleShot(True)
        self._selection_detail_timer.timeout.connect(self._refresh_pending_selection_details)
        self._pending_selection_detail_date: Optional[QDate] = None
        self._pending_selection_detail_path: Optional[str] = None
        # The calendar tab no longer displays the journal navigator tree.
        # Keep the widget for compatibility, but skip expensive model rebuilds.
        self._journal_tree_enabled = False

        self.calendar = QCalendarWidget()
        self.calendar.setGridVisible(True)
        self.calendar.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        try:
            self.calendar.setDateEditEnabled(False)
        except Exception:
            pass
        # Determine light vs dark mode
        palette = QApplication.palette()
        is_light = palette.color(QPalette.Window).lightness() > 128
        base_bg = palette.color(QPalette.Base)
        alt_bg = palette.color(QPalette.AlternateBase)
        text_fg = palette.color(QPalette.Text)
        
        # Prominent selected day colors
        selected_bg = theme_value("calendar_panel.calendar.selected_bg", "#2D7FF9")
        selected_text = theme_value("calendar_panel.calendar.selected_text", "#FFFFFF")
        self._calendar_theme_selected_bg = QColor(selected_bg)
        self._calendar_theme_selected_text = QColor(selected_text)
        self._calendar_selected_bg = QColor(self._calendar_theme_selected_bg)
        self._calendar_selected_text = QColor(self._calendar_theme_selected_text)
        self._vault_accent_color: Optional[str] = None
        
        # Friendly calendar styling
        grid_color = (
            theme_value("calendar_panel.calendar.grid_light", "#DDDDDD")
            if is_light
            else theme_value("calendar_panel.calendar.grid_dark", "#555555")
        )
        default_header_bg = (
            theme_value("calendar_panel.calendar.header_dark", "#3A3A3A")
            if not is_light
            else theme_value("calendar_panel.calendar.header_light", "#F5F5F5")
        )
        if alt_bg.isValid():
            # On some Windows palette/theme combinations, AlternateBase can be
            # nearly white even in dark UI, which washes out the month header.
            alt_lightness = alt_bg.lightness()
            if (not is_light and alt_lightness > 140) or (is_light and alt_lightness > 245):
                header_bg = default_header_bg
            else:
                header_bg = alt_bg.name()
        else:
            header_bg = default_header_bg
        nav_text = text_fg.name() if text_fg.isValid() else (
            theme_value("calendar_panel.calendar.nav_text_dark", "#E6E6E6")
            if not is_light
            else theme_value("calendar_panel.calendar.nav_text_light", "#1F1F1F")
        )
        
        self._calendar_grid_color = grid_color
        self._calendar_header_bg = header_bg
        self._calendar_nav_text = nav_text
        self._apply_calendar_stylesheet()
        self.calendar.clicked.connect(self._on_date_clicked)
        self.calendar.currentPageChanged.connect(self._on_month_changed)
        self.calendar.selectionChanged.connect(self._update_today_visibility)
        self.calendar.setSelectedDate(QDate.currentDate())
        self.calendar.setFocusPolicy(Qt.StrongFocus)
        self.calendar.setToolTip("Two-finger swipe left for next month, right for previous month")
        # Install event filter on calendar itself to capture modifier keys
        self.calendar.installEventFilter(self)
        self._update_today_visibility()
        self.calendar_view: QTableView | None = None
        self._suppress_next_click = False
        self._pending_shift_click = False
        self.multi_selected_dates: set[QDate] = {self.calendar.selectedDate()}
        self._selection_anchor: QDate | None = self.calendar.selectedDate()
        
        # Create custom delegate for multi-selection highlighting
        self.calendar_delegate = MultiSelectCalendarDelegate(calendar_widget=self.calendar)
        self.calendar_delegate.multi_selected_dates = self.multi_selected_dates
        # Determine colors based on theme
        palette = QApplication.palette()
        is_light = palette.color(QPalette.Window).lightness() > 128
        self.calendar_delegate.highlight_color = self._calendar_selected_bg
        self.calendar_delegate.text_color = self._calendar_selected_text

        self.prev_calendar = QCalendarWidget()
        self.prev_calendar.setGridVisible(True)
        self.prev_calendar.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        self.prev_calendar.setStyleSheet(self.calendar.styleSheet())
        self.prev_calendar.setStyleSheet(
            self.calendar.styleSheet()
            + "\nQCalendarWidget { color: "
            + f"{theme_value('calendar_panel.calendar.dim_text', '#a0a0a0')}; }}"
            + "\nQCalendarWidget QTableView::item { color: "
            + f"{theme_value('calendar_panel.calendar.dim_text', '#a0a0a0')}; }}"
            + "\nQCalendarWidget QTableView::item:selected { background: transparent; color: "
            + f"{theme_value('calendar_panel.calendar.dim_text', '#a0a0a0')}; border: none; }}"
        )
        try:
            self.prev_calendar.setNavigationBarVisible(False)
        except Exception:
            pass
        try:
            self.prev_calendar.setSelectionMode(QCalendarWidget.NoSelection)
        except Exception:
            pass
        self.prev_calendar.setEnabled(False)
        self.prev_calendar.setFocusPolicy(Qt.NoFocus)
        self.prev_calendar.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.prev_month_label = QLabel("")
        self.prev_month_label.setAlignment(Qt.AlignCenter)
        self.prev_month_label.setStyleSheet(
            "color: "
            f"{theme_value('calendar_panel.month_label.color', '#9a9a9a')}; "
            "font-weight: "
            f"{theme_value('calendar_panel.month_label.weight', 600)}; "
            "padding: 2px 0;"
        )
        self.prev_calendar_container = QWidget()
        prev_layout = QVBoxLayout(self.prev_calendar_container)
        prev_layout.setContentsMargins(0, 0, 0, 0)
        prev_layout.setSpacing(4)
        prev_layout.addWidget(self.prev_month_label)
        self.prev_calendar_hint = QLabel("Reference only")
        self.prev_calendar_hint.setAlignment(Qt.AlignCenter)
        prev_layout.addWidget(self.prev_calendar_hint)
        prev_layout.addWidget(self.prev_calendar)
        prev_layout.setContentsMargins(4, 12, 4, 0)
        self.prev_calendar_container.setVisible(False)

        self.next_calendar = QCalendarWidget()
        self.next_calendar.setGridVisible(True)
        self.next_calendar.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        self.next_calendar.setStyleSheet(self.calendar.styleSheet())
        self.next_calendar.setStyleSheet(
            self.calendar.styleSheet()
            + "\nQCalendarWidget { color: "
            + f"{theme_value('calendar_panel.calendar.dim_text', '#a0a0a0')}; }}"
            + "\nQCalendarWidget QTableView::item { color: "
            + f"{theme_value('calendar_panel.calendar.dim_text', '#a0a0a0')}; }}"
            + "\nQCalendarWidget QTableView::item:selected { background: transparent; color: "
            + f"{theme_value('calendar_panel.calendar.dim_text', '#a0a0a0')}; border: none; }}"
        )
        try:
            self.next_calendar.setNavigationBarVisible(False)
        except Exception:
            pass
        try:
            self.next_calendar.setSelectionMode(QCalendarWidget.NoSelection)
        except Exception:
            pass
        self.next_calendar.setEnabled(False)
        self.next_calendar.setFocusPolicy(Qt.NoFocus)
        self.next_calendar.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.next_month_label = QLabel("")
        self.next_month_label.setAlignment(Qt.AlignCenter)
        self.next_month_label.setStyleSheet(
            "color: "
            f"{theme_value('calendar_panel.month_label.color', '#9a9a9a')}; "
            "font-weight: "
            f"{theme_value('calendar_panel.month_label.weight', 600)}; "
            "padding: 2px 0;"
        )
        self.next_calendar_container = QWidget()
        next_layout = QVBoxLayout(self.next_calendar_container)
        next_layout.setContentsMargins(0, 0, 0, 0)
        next_layout.setSpacing(4)
        next_layout.addWidget(self.next_month_label)
        self.next_calendar_hint = QLabel("Reference only")
        self.next_calendar_hint.setAlignment(Qt.AlignCenter)
        next_layout.addWidget(self.next_calendar_hint)
        next_layout.addWidget(self.next_calendar)
        next_layout.setContentsMargins(4, 12, 4, 0)
        self.next_calendar_container.setVisible(False)

        self._show_three_calendars = False
        self._syncing_calendars = False
        self._compact_insights_layout = True
        self._wide_insight_sizes: Optional[list[int]] = None

        self._attach_calendar_view()
        self.day_insights = QWidget()
        self.day_insights.setMinimumWidth(180)
        self.day_insights_layout = QVBoxLayout(self.day_insights)
        self.day_insights_layout.setContentsMargins(8, 8, 8, 8)
        self.day_insights_layout.setSpacing(6)
        self.insight_title = QLabel("No date selected")
        self.insight_title.setStyleSheet("font-weight: 600; padding: 4px 2px;")
        # Title row with an optional Clear button when multiple days are selected
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(6)
        self.filter_btn = QPushButton("Clear")
        self.filter_btn.setVisible(False)
        self.filter_btn.setStyleSheet(
            "background:"
            f"{theme_value('calendar_panel.filter_button.bg', '#e53935')}; "
            "color:"
            f"{theme_value('calendar_panel.filter_button.text', '#ffffff')}; "
            "font-weight:"
            f"{theme_value('calendar_panel.filter_button.weight', 'bold')}; "
            "padding:2px 6px;"
        )
        self.filter_btn.setCursor(self.insight_title.cursor())
        self.filter_btn.clicked.connect(self._clear_filter)
        title_row.addWidget(self.insight_title)
        title_row.addStretch(1)
        title_row.addWidget(self.filter_btn)
        self.insight_counts = QLabel("")
        self.insight_tags = QLabel("")
        self.insight_tags.hide()
        # Keep the date label on one line; allow counts and tags to wrap if needed.
        self.insight_title.setWordWrap(False)
        for lbl in (self.insight_counts, self.insight_tags):
            lbl.setWordWrap(True)
        # Title row widget (label + optional clear button)
        title_container = QWidget()
        title_container.setLayout(title_row)
        self.zoom_out_btn = QToolButton()
        self.zoom_out_btn.setText("−")
        self.zoom_out_btn.setToolTip("Decrease font size")
        self.zoom_out_btn.setAutoRaise(True)
        self.zoom_out_btn.setFixedSize(26, 26)
        self.zoom_out_btn.clicked.connect(lambda: self._adjust_font_size(-1))
        self.zoom_in_btn = QToolButton()
        self.zoom_in_btn.setText("+")
        self.zoom_in_btn.setToolTip("Increase font size")
        self.zoom_in_btn.setAutoRaise(True)
        self.zoom_in_btn.setFixedSize(26, 26)
        self.zoom_in_btn.clicked.connect(lambda: self._adjust_font_size(1))
        cal_zoom_row = QHBoxLayout()
        cal_zoom_row.setContentsMargins(0, 0, 0, 0)
        cal_zoom_row.setSpacing(6)
        cal_zoom_row.addStretch(1)
        cal_zoom_row.addWidget(self.zoom_out_btn)
        cal_zoom_row.addWidget(self.zoom_in_btn)
        self.day_insights_layout.addWidget(self.insight_counts)
        self.day_insights_layout.addWidget(self.insight_tags)

        self.subpage_list = InsightDragList()
        self.subpage_list.set_empty_text("No additional journal pages for this day.")
        self.subpage_list.itemActivated.connect(self._open_insight_link)
        self.subpage_list.itemClicked.connect(self._open_insight_link)
        self.subpage_list.installEventFilter(self)
        self.subpage_list.setDragEnabled(True)
        self.subpage_list.setAlternatingRowColors(True)
        self.subpage_list.setStyleSheet(
            f"""
            QListWidget {{ background: {theme_value('calendar_panel.list.bg', '#2f2f2f')}; color: {theme_value('calendar_panel.list.text', '#f0f0f0')}; }}
            QListWidget::item {{ padding: 2px 4px; background: {theme_value('calendar_panel.list.bg', '#2f2f2f')}; }}
            QListWidget::item:alternate {{ background: {theme_value('calendar_panel.list.alt_bg', '#3a3a3a')}; }}
            """
        )
        # Ensure items do not wrap (single-line, elide) and use uniform sizing
        try:
            self.subpage_list.setWordWrap(False)
            self.subpage_list.setUniformItemSizes(True)
            self.subpage_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.subpage_list.setTextElideMode(Qt.ElideRight)
        except Exception:
            pass

        self.headings_list = InsightDragList()
        self.headings_list.set_empty_text("No headings in this journal entry.")
        self.headings_list.itemActivated.connect(self._open_insight_link)
        self.headings_list.itemClicked.connect(self._open_insight_link)
        self.headings_list.installEventFilter(self)
        self.headings_list.setDragEnabled(True)
        self.headings_list.setAlternatingRowColors(True)
        self.headings_list.setStyleSheet(
            f"""
            QListWidget {{ background: {theme_value('calendar_panel.list.bg', '#2f2f2f')}; color: {theme_value('calendar_panel.list.text', '#f0f0f0')}; }}
            QListWidget::item {{ padding: 2px 4px; background: {theme_value('calendar_panel.list.bg', '#2f2f2f')}; }}
            QListWidget::item:alternate {{ background: {theme_value('calendar_panel.list.alt_bg_alt', '#363636')}; }}
            """
        )
        try:
            self.headings_list.setWordWrap(False)
            self.headings_list.setUniformItemSizes(True)
            self.headings_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.headings_list.setTextElideMode(Qt.ElideRight)
        except Exception:
            pass
        # Pages and headings: split into two columns (Headings | Sub Pages)
        pages_headings_container = QWidget()
        ph_layout = QHBoxLayout()
        ph_layout.setContentsMargins(0, 0, 0, 0)
        ph_layout.setSpacing(12)

        headings_col = QFrame()
        headings_col.setObjectName("calendarJournalHeadings")
        self._headings_col = headings_col
        headings_col_layout = QVBoxLayout()
        headings_col_layout.setContentsMargins(8, 8, 8, 8)
        headings_col_layout.setSpacing(4)
        headings_label = QLabel("Journal headings")
        self._headings_label = headings_label
        headings_label.setStyleSheet("font-weight: bold;")
        headings_col_layout.addWidget(headings_label)
        headings_col_layout.addWidget(self.headings_list, 1)
        headings_col.setLayout(headings_col_layout)

        subpages_col = QFrame()
        subpages_col.setObjectName("calendarJournalPages")
        self._subpages_col = subpages_col
        subpages_col_layout = QVBoxLayout()
        subpages_col_layout.setContentsMargins(8, 8, 8, 8)
        subpages_col_layout.setSpacing(4)
        subpages_label = QLabel("Journal pages")
        self._subpages_label = subpages_label
        subpages_label.setStyleSheet("font-weight: bold;")
        subpages_col_layout.addWidget(subpages_label)
        subpages_col_layout.addWidget(self.subpage_list, 1)
        subpages_col.setLayout(subpages_col_layout)

        ph_layout.addWidget(headings_col, 1)
        ph_layout.addWidget(subpages_col, 1)
        pages_headings_container.setLayout(ph_layout)
        print_row = QHBoxLayout()
        print_row.setContentsMargins(0, 0, 0, 0)
        print_row.setSpacing(6)
        self.open_journal_button = QToolButton()
        self.open_journal_button.setText("Open journal")
        self.open_journal_button.setToolTip("Open or create the selected day's journal entry")
        self.open_journal_button.clicked.connect(self._open_selected_journal)
        print_row.addWidget(self.open_journal_button)
        print_row.addStretch(1)
        self._print_btn = QToolButton()
        self._print_btn.setToolTip("Print calendar view to browser")
        self._print_btn.setAutoRaise(True)
        self._print_btn.setIcon(self._load_svg_icon("print.svg", QSize(20, 20)))
        self._print_btn.setIconSize(QSize(20, 20))
        self._print_btn.clicked.connect(self._print_calendar_view)
        print_row.addWidget(self._print_btn)

        self.day_insights_layout.addLayout(print_row)
        self.day_insights_layout.addWidget(pages_headings_container, 1)
        self.recent_journal_checkbox = QCheckBox("Journal?")
        self.recent_journal_checkbox.setChecked(True)
        self.recent_journal_checkbox.stateChanged.connect(self._on_activity_filter_changed)
        self.recent_list = QListWidget()
        self.recent_list.setAlternatingRowColors(True)
        self.recent_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.recent_list.itemActivated.connect(self._on_recent_item_activated)
        self.recent_list.itemClicked.connect(self._on_recent_item_activated)
        try:
            self.recent_list.setWordWrap(False)
            self.recent_list.setUniformItemSizes(True)
        except Exception:
            pass
        try:
            self.recent_list.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            row_h = self.recent_list.sizeHintForRow(0) or (self.recent_list.fontMetrics().height() + 6)
            row_h = max(20, row_h)
            # Start collapsed to 1 row, will expand to 4 when data is loaded
            self.recent_list.setMinimumHeight(row_h * 1)
            self.recent_list.setMaximumHeight(row_h * 1 + 12)
        except Exception:
            pass
        self.tasks_due_list = QTreeWidget()
        self.tasks_due_list.setItemDelegate(TaskSemanticColorDelegate(self.tasks_due_list))
        self._show_task_start_column = False
        self._show_task_page_column = False
        self._configure_task_columns(force=True)
        self.tasks_due_list.setRootIsDecorated(True)
        self.tasks_due_list.setItemsExpandable(True)
        self.tasks_due_list.setExpandsOnDoubleClick(True)
        self.tasks_due_list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tasks_due_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tasks_due_list.setAlternatingRowColors(True)
        self.tasks_due_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.tasks_due_list.itemActivated.connect(self._open_task_item)
        self.tasks_due_list.itemDoubleClicked.connect(self._open_task_item)
        self.tasks_due_list.itemClicked.connect(self._on_task_item_clicked)
        self.tasks_due_list.setSortingEnabled(True)
        self.tasks_due_list.setColumnWidth(0, 48)
        self.tasks_due_list.setColumnWidth(2, 90)
        header = self.tasks_due_list.header()
        header.setSortIndicatorShown(True)
        header.setStretchLastSection(False)
        try:
            from PySide6.QtWidgets import QHeaderView
            header.setSectionResizeMode(0, QHeaderView.Interactive)
            header.setSectionResizeMode(1, QHeaderView.Stretch)
            header.setSectionResizeMode(2, QHeaderView.Interactive)
        except Exception:
            pass
        saved_header = config.load_header_state(self._header_state_key)
        if saved_header:
            try:
                self.tasks_due_list.header().restoreState(QByteArray.fromBase64(saved_header.encode("ascii")))
                self.tasks_due_list.header().setSectionResizeMode(1, QHeaderView.Stretch)
            except Exception:
                pass
        self.tasks_due_list.header().sectionMoved.connect(lambda *_: self._header_save_timer.start())
        self.tasks_due_list.header().sectionResized.connect(lambda *_: self._header_save_timer.start())
        self.tasks_due_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tasks_due_list.customContextMenuRequested.connect(self._open_task_date_context_menu)
        self.tasks_due_list.installEventFilter(self)
        self.tasks_due_list.viewport().installEventFilter(self)
        self._apply_task_list_selection_style()
        self._apply_insight_list_styles()

        due_row = QWidget()
        due_row_layout = QHBoxLayout()
        due_row_layout.setContentsMargins(0, 0, 0, 0)
        due_row_layout.setSpacing(6)
        self.task_summary_label = QLabel("Tasks - open 0 • overdue 0")
        self.task_summary_label.setWordWrap(True)
        self.task_summary_label.setMinimumWidth(0)
        self.task_summary_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.overdue_checkbox = QToolButton()
        self.overdue_checkbox.setCheckable(True)
        self.overdue_checkbox.setChecked(True)
        self.overdue_checkbox.setIcon(self._load_svg_icon("late.svg", QSize(18, 18)))
        self.overdue_checkbox.setIconSize(QSize(18, 18))
        self.overdue_checkbox.setFixedSize(26, 26)
        self.overdue_checkbox.setAutoRaise(True)
        self.overdue_checkbox.setToolTip("Include overdue tasks")
        self.overdue_checkbox.setStyleSheet(
            f"""
            QToolButton {{
                border: 1px solid {theme_value('calendar_panel.toggle.border', 'transparent')};
                border-radius: 13px;
                background: {theme_value('calendar_panel.toggle.bg', 'transparent')};
                padding: 2px;
            }}
            QToolButton:hover {{
                border: 1px solid {theme_value('calendar_panel.toggle.hover_border', '#666666')};
                background: {theme_value('calendar_panel.toggle.hover_bg', 'rgba(255,255,255,0.06)')};
            }}
            QToolButton:checked {{
                border: 1px solid {theme_value('calendar_panel.toggle.active_border', '#4a90e2')};
                background: {theme_value('calendar_panel.toggle.active_bg', 'rgba(74,144,226,0.22)')};
            }}
            QToolButton:disabled {{
                border: 1px solid {theme_value('calendar_panel.toggle.disabled_border', theme_value('calendar_panel.toggle.border', 'transparent'))};
                background: {theme_value('calendar_panel.toggle.disabled_bg', theme_value('calendar_panel.toggle.bg', 'transparent'))};
            }}
            """
        )
        self.overdue_checkbox.toggled.connect(self._on_task_filters_changed)
        due_row_layout.addWidget(self.task_summary_label, 1)
        self.tag_filter_btn = QToolButton()
        self.tag_filter_btn.setCheckable(True)
        self.tag_filter_btn.setAutoRaise(True)
        self.tag_filter_btn.setFocusPolicy(Qt.StrongFocus)
        self.tag_filter_btn.setFixedHeight(26)
        self.tag_filter_btn.setMaximumWidth(110)
        self.tag_filter_btn.clicked.connect(self._open_task_tag_filter)
        self._apply_toggle_button_style(self.tag_filter_btn, radius=6)
        self._update_task_tag_button()
        due_row_layout.addWidget(self.tag_filter_btn)
        self.date_filter_btn = QToolButton()
        self.date_filter_btn.setAutoRaise(True)
        self.date_filter_btn.setIcon(self._load_svg_icon("calendar-days.svg", QSize(18, 18)))
        self.date_filter_btn.setIconSize(QSize(18, 18))
        self.date_filter_btn.setToolTip("Filter tasks by date range")
        self.date_filter_btn.clicked.connect(self._open_task_date_filter)
        self.date_filter_btn.setEnabled(False)
        self.date_filter_btn.setFixedSize(26, 26)
        self.date_filter_btn.setStyleSheet(
            f"""
            QToolButton {{
                border: 1px solid {theme_value('calendar_panel.toggle.border', 'transparent')};
                border-radius: 13px;
                padding: 2px;
                background: {theme_value('calendar_panel.toggle.bg', 'transparent')};
            }}
            QToolButton:hover {{
                border: 1px solid {theme_value('calendar_panel.toggle.hover_border', '#666666')};
                background: {theme_value('calendar_panel.toggle.hover_bg', 'rgba(255,255,255,0.06)')};
            }}
            QToolButton:pressed {{
                border: 1px solid {theme_value('calendar_panel.toggle.active_border', '#4a90e2')};
                background: {theme_value('calendar_panel.toggle.active_bg', 'rgba(74,144,226,0.22)')};
            }}
            QToolButton:disabled {{
                border: 1px solid {theme_value('calendar_panel.toggle.disabled_border', theme_value('calendar_panel.toggle.border', 'transparent'))};
                background: {theme_value('calendar_panel.toggle.disabled_bg', theme_value('calendar_panel.toggle.bg', 'transparent'))};
            }}
            """
        )
        due_row_layout.addWidget(self.date_filter_btn)
        # Future checkbox (shows future-starting tasks); checked by default
        self.future_checkbox = QToolButton()
        self.future_checkbox.setCheckable(True)
        self.future_checkbox.setChecked(True)
        self.future_checkbox.setIcon(self._load_svg_icon("future.svg", QSize(18, 18)))
        self.future_checkbox.setIconSize(QSize(18, 18))
        self.future_checkbox.setFixedSize(26, 26)
        self.future_checkbox.setAutoRaise(True)
        self.future_checkbox.setToolTip("Include future-starting tasks in this month")
        self.future_checkbox.setStyleSheet(
            f"""
            QToolButton {{
                border: 1px solid {theme_value('calendar_panel.toggle.border', 'transparent')};
                border-radius: 13px;
                background: {theme_value('calendar_panel.toggle.bg', 'transparent')};
                padding: 2px;
            }}
            QToolButton:hover {{
                border: 1px solid {theme_value('calendar_panel.toggle.hover_border', '#666666')};
                background: {theme_value('calendar_panel.toggle.hover_bg', 'rgba(255,255,255,0.06)')};
            }}
            QToolButton:checked {{
                border: 1px solid {theme_value('calendar_panel.toggle.active_border', '#4a90e2')};
                background: {theme_value('calendar_panel.toggle.active_bg', 'rgba(74,144,226,0.22)')};
            }}
            QToolButton:disabled {{
                border: 1px solid {theme_value('calendar_panel.toggle.disabled_border', theme_value('calendar_panel.toggle.border', 'transparent'))};
                background: {theme_value('calendar_panel.toggle.disabled_bg', theme_value('calendar_panel.toggle.bg', 'transparent'))};
            }}
            """
        )
        self.future_checkbox.toggled.connect(self._on_task_filters_changed)
        due_row_layout.addWidget(self.future_checkbox)
        due_row_layout.addWidget(self.overdue_checkbox)
        due_row.setLayout(due_row_layout)

        tasks_panel = QWidget()
        tasks_layout = QVBoxLayout(tasks_panel)
        tasks_layout.setContentsMargins(8, 8, 8, 8)
        tasks_layout.setSpacing(6)
        tasks_layout.addWidget(due_row)
        self.tasks_due_list.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        tasks_layout.addWidget(self.tasks_due_list, 1)

        self.activity_panel = self._build_activity_panel()
        self.ai_insights_panel: QWidget | None = self._build_ai_summary_panel() if self._ai_enabled else None
        self.journal_tabs = QTabWidget()
        self.journal_tabs.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.journal_tabs.addTab(tasks_panel, "Tasks")
        self.journal_tabs.addTab(self.activity_panel, "Activity")
        if self.ai_insights_panel:
            self.journal_tabs.addTab(self.ai_insights_panel, "AI Insights")
        if self.journal_tabs.count() == 1:
            try:
                self.journal_tabs.tabBar().setVisible(False)
            except Exception:
                pass

        self.journal_tree = QTreeWidget()
        self.journal_tree.setHeaderHidden(True)
        self.journal_tree.setColumnCount(1)
        self.journal_tree.setAlternatingRowColors(True)
        self.journal_tree.itemClicked.connect(self._on_tree_activated)
        self.journal_tree.itemActivated.connect(self._on_tree_activated)
        self.journal_tree.setFocusPolicy(Qt.StrongFocus)
        self.journal_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.journal_tree.customContextMenuRequested.connect(self._open_context_menu)

        # Wrap calendar with a top-aligned zoom row
        cal_container = QWidget()
        cal_layout = QVBoxLayout()
        cal_layout.setContentsMargins(0, 0, 0, 0)
        cal_layout.setSpacing(4)
        zoom_row = QHBoxLayout()
        zoom_row.setContentsMargins(0, 0, 0, 0)
        zoom_row.setSpacing(6)
        zoom_row.addWidget(title_container)
        zoom_row.addStretch(1)
        self.today_btn = QToolButton()
        self.today_btn.setText("Today")
        self.today_btn.setToolTip("Jump to today's date")
        self.today_btn.setAutoRaise(False)
        try:
            btn_font = self.today_btn.font()
            btn_font.setBold(True)
            self.today_btn.setFont(btn_font)
        except Exception:
            pass
        self.today_btn.setMinimumHeight(28)
        self._apply_today_button_style()
        self.today_btn.clicked.connect(lambda: self.set_calendar_date(QDate.currentDate().year(), QDate.currentDate().month(), QDate.currentDate().day()))
        zoom_row.addWidget(self.today_btn)
        zoom_row.addWidget(self.zoom_out_btn)
        zoom_row.addWidget(self.zoom_in_btn)
        cal_layout.addLayout(zoom_row)
        navigation = QHBoxLayout()
        self.previous_month_button = QToolButton()
        self.previous_month_button.setText("‹")
        self.previous_month_button.setToolTip("Previous month")
        self.previous_month_button.setAccessibleName("Previous month")
        self.previous_month_button.setMinimumSize(28, 28)
        self.previous_month_button.clicked.connect(self.calendar.showPreviousMonth)
        self.next_month_button = QToolButton()
        self.next_month_button.setText("›")
        self.next_month_button.setToolTip("Next month")
        self.next_month_button.setAccessibleName("Next month")
        self.next_month_button.setMinimumSize(28, 28)
        self.next_month_button.clicked.connect(self.calendar.showNextMonth)
        self.month_title = QToolButton()
        self.month_title.setText(QDate(self.calendar.yearShown(), self.calendar.monthShown(), 1).toString("MMMM yyyy"))
        self.month_title.setAutoRaise(True)
        self.month_title.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.month_title.setToolTip("Choose month and year")
        self.month_title.setAccessibleName("Choose month and year")
        self.month_title.clicked.connect(self._choose_month)
        self.month_title.setStyleSheet("font-weight: 600; padding: 6px;")
        navigation.addWidget(self.previous_month_button)
        navigation.addWidget(self.month_title, 1)
        navigation.addWidget(self.next_month_button)
        cal_layout.addLayout(navigation)
        self.calendar.setNavigationBarVisible(False)
        self.calendar.setGridVisible(False)
        self.prev_calendar.setGridVisible(False)
        self.next_calendar.setGridVisible(False)
        self.calendar_row = QWidget()
        self.calendar_row.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.calendar_row.installEventFilter(self)
        self.calendar_row_layout = QHBoxLayout(self.calendar_row)
        self.calendar_row_layout.setSizeConstraint(QLayout.SetNoConstraint)
        self.calendar_row_layout.setContentsMargins(8, 4, 8, 4)
        self.calendar_row_layout.setSpacing(16)
        self.calendar_separators = []
        for _ in range(2):
            separator = QFrame()
            separator.setObjectName("calendarMonthSeparator")
            separator.setFrameShape(QFrame.VLine)
            separator.setFixedWidth(2)
            separator.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            separator.hide()
            self.calendar_separators.append(separator)
        self.calendar_row_layout.addWidget(self.prev_calendar_container, 3, Qt.AlignVCenter)
        self.calendar_row_layout.addWidget(self.calendar_separators[0])
        self.calendar_row_layout.addWidget(self.calendar, 4)
        self.calendar_row_layout.addWidget(self.calendar_separators[1])
        self.calendar_row_layout.addWidget(self.next_calendar_container, 3, Qt.AlignVCenter)
        self._apply_aux_calendar_styles()
        cal_layout.addWidget(self.calendar_row)
        cal_container.setLayout(cal_layout)

        # Horizontal splitter between insights and task/ai tabs (bottom row)
        self.main_splitter = QSplitter(Qt.Vertical)
        self.main_splitter.addWidget(self.day_insights)
        self.main_splitter.addWidget(self.journal_tabs)
        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        sizes = config.load_splitter_sizes(self._splitter_key)
        if sizes:
            try:
                self.main_splitter.setSizes(sizes)
            except Exception:
                pass
        self.main_splitter.splitterMoved.connect(lambda *_: self._splitter_save_timer.start())
        self.main_splitter.splitterMoved.connect(lambda *_: self._enforce_calendar_min_width())
        self.main_splitter.splitterMoved.connect(lambda *_: self._update_calendar_layout())
        self.main_splitter.splitterMoved.connect(lambda *_: self._update_insights_layout_visibility())
        self._apply_font_size()
        self._update_calendar_layout()

        # Vertical splitter for calendar (top) + bottom row
        self.top_splitter = QSplitter(Qt.Vertical)
        self._calendar_container = cal_container
        self.top_splitter.addWidget(cal_container)
        self.top_splitter.addWidget(self.main_splitter)
        self.top_splitter.setStretchFactor(0, 0)
        self.top_splitter.setStretchFactor(1, 1)

        # A vertical root keeps compact utility headings above the calendar;
        # the splitter remains responsible for the panel's internal geometry.
        root_layout = QVBoxLayout()
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self.top_splitter)
        self.setLayout(root_layout)
        self._apply_insight_list_styles()
        install_primary_wheel_zoom(self, self.adjust_font_size)

        self.vault_root: Optional[str] = None
        self.setFocusPolicy(Qt.StrongFocus)
        self._last_activation_source: Optional[str] = None
        self._keyboard_navigation_initialized = False
        self._last_keyboard_focus = None
        self._keyboard_focus_borders = {
            area: _CalendarFocusBorder(area)
            for area in (self._calendar_container, self.day_insights, self.journal_tabs)
        }
        for area in self._keyboard_focus_borders:
            area.installEventFilter(self)
        QApplication.instance().focusChanged.connect(self._on_keyboard_focus_changed)

    def set_page_text_provider(self, provider: Callable[[Optional[str]], str]) -> None:
        """Allow caller to supply live editor text for a given page path (relative, with leading slash)."""
        self._page_text_provider = provider

    def _single_shot_ui(self, delay_ms: int, callback) -> None:
        """Schedule a UI callback bound to this widget's lifetime."""
        delay = max(0, int(delay_ms))
        try:
            QTimer.singleShot(delay, self, callback)
        except TypeError:
            QTimer.singleShot(delay, callback)

    def _selection_text_for_background(self, bg: QColor) -> QColor:
        return contrast_text_color(bg)

    def _selection_bg_for_accent(self, accent_hex: str) -> QColor:
        color = QColor(accent_hex)
        if not color.isValid():
            return QColor(accent_hex)
        return QColor(color)

    def _effective_accent_color(self) -> str:
        accent = (self._vault_accent_color or "").strip()
        if accent.startswith("#"):
            return accent
        return QApplication.palette().color(QPalette.Highlight).name()

    def _hover_fill_for_accent(self, accent_hex: str, fallback_key: str, fallback: str) -> str:
        color = QColor(accent_hex)
        if not color.isValid():
            return theme_value(fallback_key, fallback)
        color.setAlpha(48)
        return color.name(QColor.HexArgb)

    def _apply_journal_frame_styles(self):
        palette = self.palette()
        base = QColor(theme_value("calendar_panel.list.bg", ""))
        if not base.isValid():
            base = palette.color(QPalette.Base)
        text = QColor(theme_value("calendar_panel.list.text", ""))
        if not text.isValid():
            text = palette.color(QPalette.Text)
        if abs(text.lightness() - base.lightness()) < 80:
            text = QColor("#202020" if base.lightness() >= 150 else "#eeeeee")
        accent = QColor(self._effective_accent_color())

        def blend(first, second, weight):
            return QColor(*(round(a * (1 - weight) + b * weight)
                            for a, b in zip(first.getRgb()[:3], second.getRgb()[:3]))).name()

        border = blend(base, text, .42)
        background = blend(base, accent, .06)
        header_background = blend(base, accent, .16)
        for frame, label in ((getattr(self, "_headings_col", None), getattr(self, "_headings_label", None)),
                             (getattr(self, "_subpages_col", None), getattr(self, "_subpages_label", None))):
            if frame is None:
                continue
            frame.setStyleSheet(f"QFrame#{frame.objectName()} {{ border: 2px solid {border}; "
                               f"border-radius: 6px; background: {background}; }}")
            label.setStyleSheet(f"font-weight: bold; color: {text.name()}; background: {header_background}; "
                               f"padding: 5px 6px; border: 0; border-bottom: 1px solid {border};")

    def _apply_insight_list_styles(self) -> None:
        self._apply_journal_frame_styles()
        accent = self._effective_accent_color()
        hover_bg = self._hover_fill_for_accent(
            accent,
            "calendar_panel.list.hover_bg",
            "palette(alternate-base)",
        )
        selected_bg = self._selection_bg_for_accent(accent).name()
        selected_text = self._selection_text_for_background(self._selection_bg_for_accent(accent)).name()
        base_bg = theme_value("calendar_panel.list.bg", "palette(base)")
        text = theme_value("calendar_panel.list.text", "palette(text)")
        border = theme_value("calendar_panel.list.border", "palette(mid)")
        for widget, alt_bg in (
            (getattr(self, "subpage_list", None), theme_value("calendar_panel.list.alt_bg", "palette(alternate-base)")),
            (getattr(self, "headings_list", None), theme_value("calendar_panel.list.alt_bg_alt", "palette(alternate-base)")),
            (getattr(self, "recent_list", None), theme_value("calendar_panel.list.alt_bg", "palette(alternate-base)")),
        ):
            if widget is None:
                continue
            widget.setStyleSheet(
                f"""
                QListWidget {{
                    background: {base_bg};
                    color: {text};
                    border: 1px solid {border};
                    border-radius: 6px;
                }}
                QListWidget::item {{
                    padding: 6px 8px;
                    background: {base_bg};
                    border: 1px solid transparent;
                    border-radius: 6px;
                }}
                QListWidget::item:alternate {{
                    background: {alt_bg};
                }}
                QListWidget::item:hover {{
                    background: {hover_bg};
                    border: 1px solid {accent};
                }}
                QListWidget::item:selected {{
                    background: {selected_bg};
                    color: {selected_text};
                    border: 1px solid {selected_bg};
                }}
                """
            )

    def _apply_calendar_stylesheet(self) -> None:
        accent = self._effective_accent_color()
        selected_bg = self._calendar_selected_bg.name()
        selected_text = self._calendar_selected_text.name()
        hover_bg = self._hover_fill_for_accent(
            accent,
            "calendar_panel.calendar.hover_bg",
            "palette(alternate-base)",
        )
        self.calendar.setStyleSheet(
            f"""
            QCalendarWidget QWidget#qt_calendar_navigationbar {{
                background-color: {self._calendar_header_bg};
                color: {self._calendar_nav_text};
            }}
            QCalendarWidget QWidget {{
                alternate-background-color: palette(base);
            }}
            QCalendarWidget QToolButton {{
                padding: 6px 8px;
                font-weight: bold;
                border-radius: 4px;
                background-color: {self._calendar_header_bg};
                color: {self._calendar_nav_text};
            }}
            QCalendarWidget QToolButton:hover {{
                background-color: {selected_bg};
                color: {selected_text};
            }}
            QCalendarWidget QMenu {{
                background-color: palette(base);
            }}
            QCalendarWidget QSpinBox {{
                border-radius: 4px;
                padding: 4px;
                color: {self._calendar_nav_text};
                background-color: {self._calendar_header_bg};
            }}
            QCalendarWidget QTableView {{
                selection-background-color: transparent;
                selection-color: {selected_text};
                gridline-color: {self._calendar_grid_color};
                border-radius: 6px;
                border: none;
                outline: none;
            }}
            QCalendarWidget QTableView::item {{
                border: 1px solid transparent;
                padding: 7px 4px;
                border-radius: 4px;
            }}
            QCalendarWidget QTableView::item:hover {{
                background-color: {hover_bg};
                border: 1px solid {accent};
            }}
            QCalendarWidget QTableView::item:selected {{
                background-color: transparent;
                color: palette(text);
                font-weight: normal;
                border: none;
            }}
            """
        )

    def _apply_aux_calendar_styles(self) -> None:
        dim_text = theme_value("calendar_panel.calendar.dim_text", "#a0a0a0")
        aux_style = (
            self.calendar.styleSheet()
            + "\nQCalendarWidget { color: "
            + f"{dim_text}; }}"
            + "\nQCalendarWidget QTableView::item { color: "
            + f"{dim_text}; }}"
            + "\nQCalendarWidget QTableView::item:selected { background: transparent; color: "
            + f"{dim_text}; border: none; }}"
            + "\nQCalendarWidget QTableView::item { padding: 4px 2px; }"
        )
        self.prev_calendar.setStyleSheet(aux_style)
        self.next_calendar.setStyleSheet(aux_style)
        for label in (self.prev_calendar_hint, self.next_calendar_hint):
            label.setStyleSheet(f"color: {dim_text};")
        divider = QColor(self._calendar_nav_text)
        for separator in getattr(self, "calendar_separators", []):
            separator.setStyleSheet(
                f"background-color: rgba({divider.red()}, {divider.green()}, {divider.blue()}, 90); border: none;"
            )

    def _apply_today_button_style(self) -> None:
        accent = (self._vault_accent_color or "").strip()
        if accent.startswith("#"):
            base_color = QColor(accent)
            border = base_color.darker(120).name()
            bg = base_color.name()
            text = self._selection_text_for_background(base_color).name()
            hover = base_color.lighter(112).name()
            pressed = base_color.darker(130).name()
        else:
            border = theme_value("calendar_panel.today.border", "#2b6cb0")
            bg = theme_value("calendar_panel.today.bg", "#2b6cb0")
            text = theme_value("calendar_panel.today.text", "#ffffff")
            hover = theme_value("calendar_panel.today.hover_bg", "#2f76c6")
            pressed = theme_value("calendar_panel.today.pressed_bg", "#255a92")
        self.today_btn.setStyleSheet(
            f"""
            QToolButton {{
                padding: 4px 10px;
                border-radius: 6px;
                border: 1px solid {border};
                background: {bg};
                color: {text};
            }}
            QToolButton:hover {{
                background: {hover};
            }}
            QToolButton:pressed {{
                background: {pressed};
            }}
            """
        )

    def _apply_task_list_selection_style(self) -> None:
        task_list = getattr(self, "tasks_due_list", None)
        if task_list is None:
            return
        accent = self._effective_accent_color()
        hover_bg = self._hover_fill_for_accent(
            accent,
            "calendar_panel.task_tree.hover_bg",
            "palette(alternate-base)",
        )
        task_list.setStyleSheet(
            f"""
            QTreeWidget::item {{
                border: 1px solid transparent;
                border-radius: 6px;
            }}
            QTreeWidget::item:selected {{
                background: transparent;
                border: 1px solid {accent};
            }}
            QTreeWidget::item:selected:active {{
                background: transparent;
                border: 1px solid {accent};
            }}
            QTreeWidget::item:hover {{
                background: {hover_bg};
                border: 1px solid {accent};
            }}
            """
        )

    def set_vault_accent_color(self, color_hex: Optional[str]) -> None:
        candidate = (color_hex or "").strip()
        if candidate.startswith("#"):
            self._vault_accent_color = candidate
            self._calendar_selected_bg = self._selection_bg_for_accent(candidate)
            self._calendar_selected_text = self._selection_text_for_background(self._calendar_selected_bg)
        else:
            self._vault_accent_color = None
            self._calendar_selected_bg = QColor(self._calendar_theme_selected_bg)
            self._calendar_selected_text = QColor(self._calendar_theme_selected_text)
        self.calendar_delegate.highlight_color = self._calendar_selected_bg
        self.calendar_delegate.text_color = self._calendar_selected_text
        self._apply_calendar_stylesheet()
        self._apply_aux_calendar_styles()
        self._apply_today_button_style()
        self._apply_task_list_selection_style()
        self._apply_insight_list_styles()
        self._apply_multi_selection_formats()
        self.refresh_theme_visuals()
        if hasattr(self, "_keyboard_focus_borders"):
            self._update_keyboard_focus_borders()

    def apply_theme(self) -> None:
        """Rebuild theme-sensitive styles after the effective theme changes."""
        palette = QApplication.palette()
        is_light = palette.color(QPalette.Window).lightness() > 128
        base_bg = palette.color(QPalette.Base)
        alt_bg = palette.color(QPalette.AlternateBase)
        text_fg = palette.color(QPalette.Text)

        self._calendar_theme_selected_bg = QColor(theme_value("calendar_panel.calendar.selected_bg", "#2D7FF9"))
        self._calendar_theme_selected_text = QColor(theme_value("calendar_panel.calendar.selected_text", "#FFFFFF"))

        grid_color = (
            theme_value("calendar_panel.calendar.grid_light", "#DDDDDD")
            if is_light
            else theme_value("calendar_panel.calendar.grid_dark", "#555555")
        )
        default_header_bg = (
            theme_value("calendar_panel.calendar.header_dark", "#3A3A3A")
            if not is_light
            else theme_value("calendar_panel.calendar.header_light", "#F5F5F5")
        )
        if alt_bg.isValid():
            alt_lightness = alt_bg.lightness()
            if (not is_light and alt_lightness > 140) or (is_light and alt_lightness > 245):
                header_bg = default_header_bg
            else:
                header_bg = alt_bg.name()
        else:
            header_bg = default_header_bg
        nav_text = text_fg.name() if text_fg.isValid() else (
            theme_value("calendar_panel.calendar.nav_text_dark", "#E6E6E6")
            if not is_light
            else theme_value("calendar_panel.calendar.nav_text_light", "#1F1F1F")
        )

        self._calendar_grid_color = grid_color
        self._calendar_header_bg = header_bg
        self._calendar_nav_text = nav_text
        self.set_vault_accent_color(self._vault_accent_color)

    def set_task_date_filter_opener(self, opener: Optional[Callable[[Optional[QWidget]], None]]) -> None:
        """Allow parent to provide a date filter opener for the Task panel."""
        self._task_date_filter_opener = opener
        if getattr(self, "date_filter_btn", None):
            self.date_filter_btn.setEnabled(bool(opener))

    def _open_task_date_filter(self) -> None:
        if self._task_date_filter_opener:
            self._task_date_filter_opener(self.date_filter_btn)

    def set_task_date_filter_setter(
        self,
        setter: Optional[Callable[[Optional[Date], Optional[Date], Optional[str]], None]],
    ) -> None:
        """Allow parent to provide a date filter setter for the Task panel."""
        self._task_date_filter_setter = setter

    def showEvent(self, event):  # type: ignore[override]
        """Ensure we hook the calendar view after widget is shown."""
        previous_focus = self._last_keyboard_focus
        super().showEvent(event)
        self._attach_calendar_view()
        self._apply_multi_selection_formats()
        self._update_today_visibility()
        self._update_calendar_layout()
        self.begin_keyboard_navigation()
        if previous_focus is not None and Shiboken.isValid(previous_focus) and previous_focus.isVisible():
            previous_focus.setFocus(Qt.OtherFocusReason)

    def begin_keyboard_navigation(self):
        """Initialize today and keyboard focus once, preserving later activation state."""
        if self._keyboard_navigation_initialized:
            return
        self._keyboard_navigation_initialized = True
        self._jump_calendar_to_today()
        self.focus_calendar_input()

    def _on_keyboard_focus_changed(self, old, new):
        if self.isVisible():
            if (new is not None and new.window() is self.window()
                    and any(new is area or area.isAncestorOf(new) for area in self._keyboard_focus_borders)):
                self._last_keyboard_focus = new
            self._update_keyboard_focus_borders()

    def _update_keyboard_focus_borders(self):
        focused = QApplication.focusWidget()
        color = (self._selection_bg_for_accent(self._vault_accent_color)
                 if self._vault_accent_color else QColor(theme_value("main_window.focus_border.default", "#4A90E2")))
        for area, border in self._keyboard_focus_borders.items():
            border.color = color
            border.setGeometry(area.rect())
            border.setVisible(focused is area or (focused is not None and area.isAncestorOf(focused)))
            border.raise_()
            border.update()

    def _focus_keyboard_area(self, index):
        if index == 0:
            return self.focus_calendar_input()
        if index == 1:
            targets = [widget for widget in self._insight_target_lists() if widget.isVisible()]
            if not targets:
                return False
            target = targets[0]
            self._ensure_insight_current_item(target)
        elif self.journal_tabs.currentWidget() is self.activity_panel:
            target = self.activity_view
        else:
            self.journal_tabs.setCurrentIndex(0)
            target = self.tasks_due_list
            self._ensure_task_current_item()
        target.setFocus(Qt.TabFocusReason)
        return True

    def _cycle_keyboard_area(self, widget, forward):
        if widget is self.calendar or self.calendar.isAncestorOf(widget):
            index = 0
        elif widget is self.day_insights or self.day_insights.isAncestorOf(widget):
            index = 1
        else:
            index = 2
        for step in range(1, 4):
            if self._focus_keyboard_area((index + step * (1 if forward else -1)) % 3):
                return True
        return False

    def _ensure_task_current_item(self):
        items = self._visible_items()
        if items and self.tasks_due_list.currentItem() not in items:
            self.tasks_due_list.setCurrentItem(items[0])

    def resizeEvent(self, event):  # type: ignore[override]
        super().resizeEvent(event)
        self._single_shot_ui(0, self.update_calendar_layout)

    def set_vault_root(self, vault_root: Optional[str], *, defer_refresh: bool = False) -> None:
        """Set vault root for calendar and tree data."""
        if vault_root != self.vault_root:
            self._mutation_refresh_timer.stop()
            self._mutation_grace_active = False
            self._task_render_signature = None
            if self._task_tag_dialog:
                self._task_tag_dialog.reject()
            self._task_tags, self._task_untagged = (
                config.load_calendar_task_tag_filter() if vault_root else (set(), False))
            self._task_tag_filter_vault = config.get_active_vault()
            self._update_task_tag_button()
            self._last_undo_id = None
            self._last_undo_receipt = None
            self._pending_task_position = None
        self.vault_root = vault_root
        self._last_refresh_signature = None
        self._invalidate_task_cache()
        if defer_refresh:
            self.schedule_refresh(0)
        else:
            self.refresh()

    def schedule_refresh(self, delay_ms: int = 0) -> None:
        self._refresh_timer.start(max(0, int(delay_ms)))

    def _schedule_selection_detail_refresh(
        self,
        date: Optional[QDate] = None,
        *,
        current_path: Optional[str] = None,
        delay_ms: int = 0,
    ) -> None:
        if date and date.isValid():
            self._pending_selection_detail_date = QDate(date)
        else:
            self._pending_selection_detail_date = QDate(self.calendar.selectedDate())
        if current_path is not None:
            self._pending_selection_detail_path = current_path
        self._selection_detail_timer.start(max(0, int(delay_ms)))

    def _refresh_pending_selection_details(self) -> None:
        date = self._pending_selection_detail_date or self.calendar.selectedDate()
        current_path = self._pending_selection_detail_path
        self._pending_selection_detail_date = None
        self._pending_selection_detail_path = None
        self._apply_multi_selection_formats()
        if self._journal_tree_enabled and date and date.isValid():
            self._expand_to_date(date)
            self._update_day_listing(date)
        self._update_insights_for_selection(current_path)
        self._update_today_visibility()
        self._sync_aux_calendars()

    def _move_calendar_selection(self, offset_days: int, *, extend_range: bool = False) -> bool:
        current = self.calendar.selectedDate()
        if not current or not current.isValid():
            return False
        target = current.addDays(int(offset_days))
        if not target or not target.isValid() or target == current:
            return False
        self.calendar.setSelectedDate(target)
        if extend_range:
            anchor = self._selection_anchor if self._selection_anchor and self._selection_anchor.isValid() else current
            self._set_range_selection(anchor, target)
        else:
            self._set_single_selection(target)
        self._schedule_selection_detail_refresh(target)
        return True

    def _jump_calendar_to_today(self) -> bool:
        today = QDate.currentDate()
        if not today or not today.isValid():
            return False
        if self.calendar.selectedDate() == today and self.multi_selected_dates == {today}:
            return False
        self.calendar.setSelectedDate(today)
        self._set_single_selection(today)
        self._schedule_selection_detail_refresh(today)
        return True

    def _clear_multi_day_filter_selection(self) -> bool:
        if len(self.multi_selected_dates) <= 1:
            return False
        current = self.calendar.selectedDate()
        if not current or not current.isValid():
            current = QDate.currentDate()
        if not current or not current.isValid():
            return False
        self._set_single_selection(current)
        try:
            self.filter_btn.setVisible(False)
        except Exception:
            pass
        self._schedule_selection_detail_refresh(current)
        return True

    def _insight_target_lists(self) -> list[QListWidget]:
        targets: list[QListWidget] = []
        if getattr(self, "headings_list", None) and self.headings_list.isVisible():
            targets.append(self.headings_list)
        if getattr(self, "subpage_list", None):
            targets.append(self.subpage_list)
        return [widget for widget in targets if widget is not None]

    def _ensure_insight_current_item(self, widget: Optional[QListWidget]) -> bool:
        if not widget or not widget.isVisible() or widget.count() <= 0:
            return False
        current = widget.currentItem()
        if current is None:
            widget.setCurrentRow(0)
            current = widget.currentItem()
        if current is not None:
            widget.scrollToItem(current)
            return True
        return False

    def focus_insight_area(self) -> bool:
        for widget in self._insight_target_lists():
            if self._ensure_insight_current_item(widget):
                widget.setFocus(Qt.OtherFocusReason)
                return True
        return False

    def focus_calendar_input(self) -> bool:
        target = self.calendar_view if self.calendar_view and Shiboken.isValid(self.calendar_view) else None
        if target is None:
            target = self.calendar
        try:
            target.setFocus(Qt.OtherFocusReason)
            return True
        except Exception:
            return False

    def _switch_insight_column(self, widget: QListWidget, direction: int) -> bool:
        targets = self._insight_target_lists()
        if widget not in targets:
            return False
        if len(targets) <= 1:
            return False
        index = targets.index(widget)
        next_index = index + (1 if direction > 0 else -1)
        if next_index < 0 or next_index >= len(targets):
            return False
        target = targets[next_index]
        if not self._ensure_insight_current_item(target):
            return False
        source_row = widget.currentRow()
        if source_row >= 0 and source_row < target.count():
            target.setCurrentRow(source_row)
        target.setFocus(Qt.OtherFocusReason)
        return True

    def _move_insight_row(self, widget: QListWidget, delta: int) -> bool:
        if not self._ensure_insight_current_item(widget):
            return False
        row = widget.currentRow()
        target_row = max(0, min(widget.count() - 1, row + delta))
        if target_row == row:
            return False
        widget.setCurrentRow(target_row)
        current = widget.currentItem()
        if current is not None:
            widget.scrollToItem(current)
        return True

    def _refresh_signature(self) -> tuple:
        selected_dates = tuple(sorted(d.toJulianDay() for d in self.multi_selected_dates if d and d.isValid()))
        selected = self.calendar.selectedDate()
        selected_single = selected.toJulianDay() if selected and selected.isValid() else 0
        return (
            str(self.vault_root or ""),
            bool(self._remote_mode),
            int(self.calendar.yearShown()),
            int(self.calendar.monthShown()),
            int(selected_single),
            selected_dates,
            bool(self.overdue_checkbox.isChecked()),
            bool(self.future_checkbox.isChecked()),
            tuple(sorted(self._task_tags)),
            self._task_untagged,
            bool(self.recent_journal_checkbox.isChecked()),
            bool(self._journal_tree_enabled),
            int(self._task_cache_generation),
        )

    def refresh(self, *, force: bool = False) -> None:
        self._refresh_timer.stop()
        if force:
            self._invalidate_task_cache()
        if not force:
            signature = self._refresh_signature()
            if signature == self._last_refresh_signature:
                if log_enabled("tasks_calendar"):
                    print("[CALENDAR] refresh skipped (unchanged signature)")
                return
            self._last_refresh_signature = signature
        else:
            self._last_refresh_signature = None
        self._refresh_now()

    def _refresh_now(self) -> None:
        """Refresh the journal tree and calendar highlights."""
        if self._journal_tree_enabled:
            self._populate_tree()
        self._update_calendar_dates()
        self._update_insights_from_calendar()
        self._update_today_visibility()

    def _invalidate_task_cache(self, *, preserve_cached: bool = False) -> None:
        self._task_cache_generation += 1
        self._last_refresh_signature = None
        if preserve_cached:
            self._api_task_cache = {key: (self._task_cache_generation, rows)
                                    for key, (_, rows) in self._api_task_cache.items()}
            self._api_task_stale = set(self._api_task_cache)
        else:
            self._api_task_cache.clear()
            self._api_task_stale.clear()
        self._api_task_inflight.clear()
        self._api_task_error_until.clear()
        self._api_tasks_global_error_until = 0.0
        self._api_task_result_queue = queue.Queue()

    def refresh_tasks(self, *, defer_refresh: bool = False) -> None:
        """Discard task snapshots after a mutation, including while hidden."""
        self._invalidate_task_cache(preserve_cached=True)
        if not defer_refresh and not self._mutation_grace_active:
            self.schedule_refresh(0)

    def _finish_task_mutation_grace(self):
        self._mutation_grace_active = False
        self._pending_task_position = self._capture_task_position()
        self.tasks_due_list.setSortingEnabled(True)
        self._update_due_tasks(self._selected_dates_for_tasks())

    def set_calendar_date(self, year: int, month: int, day: int) -> None:
        """Move the calendar to a specific date and expand the tree."""
        target = QDate(year, month, day)
        self._suppress_task_filter_sync = True
        try:
            self.calendar.setSelectedDate(target)
            self._set_single_selection(target)
            self._schedule_selection_detail_refresh(target)
        finally:
            self._suppress_task_filter_sync = False

    def set_current_page(self, rel_path: Optional[str]) -> None:
        """Sync calendar and tree based on an opened journal page."""
        # If a multi-day filter is active, do not change the calendar selection
        if len(self.multi_selected_dates) > 1:
            # only update insight selection highlight
            self._schedule_selection_detail_refresh(current_path=rel_path)
            return
        if not rel_path or "Journal" not in rel_path:
            return
        parts = Path(rel_path.lstrip("/")).parts
        # Expect /Journal/YYYY/MM/DD[/Sub]/file.md
        try:
            idx = parts.index("Journal")
        except ValueError:
            return
        if len(parts) < idx + 4:
            return
        year, month, day = parts[idx + 1 : idx + 4]
        try:
            y, m, d = int(year), int(month), int(day)
        except ValueError:
            return
        self.set_calendar_date(y, m, d)
        # If subpage, defer selection slightly to ensure tree is populated
        if len(parts) > idx + 4:
            # Handle both folder-based and flat subpages
            sub_name = Path(parts[-1]).stem
            if len(parts) > idx + 5:
                sub_name = parts[idx + 4]
            # Defer selection to ensure day listing is populated
            from PySide6.QtCore import QTimer
            self._single_shot_ui(10, lambda: self._select_subpage_item(y, m, d, sub_name, rel_path))
        self._schedule_selection_detail_refresh(QDate(y, m, d), current_path=rel_path)

    def _adjust_font_size(self, delta: int) -> None:
        """Adjust panel font size (Ctrl +/-) in tabs or popup windows."""
        new_size = max(8, min(24, self._font_size + delta))
        if new_size == self._font_size:
            return
        self._font_size = new_size
        self._apply_font_size()
        config.save_panel_font_size(self._font_size_key, self._font_size)

    def adjust_font_size(self, delta: int) -> None:
        """Public wrapper to allow parent containers to forward zoom shortcuts."""
        self._adjust_font_size(delta)

    def set_base_font_size(self, size: int) -> None:
        """Align calendar/journal/insights fonts to the editor font size."""
        if config.has_global_config_key(self._font_size_key):
            return
        clamped = max(6, min(48, int(size or self._font_size)))
        if clamped == self._font_size:
            return
        self._font_size = clamped
        self._apply_font_size()

    def _apply_font_size(self) -> None:
        font = QFont(self.font())
        font.setPointSize(self._font_size)
        for widget in (
            self.calendar,
            self.prev_calendar,
            self.next_calendar,
            self.insight_title,
            self.insight_counts,
            self.insight_tags,
            self.subpage_list,
            self.headings_list,
            self.tasks_due_list,
            self.journal_tree,
            self.overdue_checkbox,
            self.future_checkbox,
            getattr(self, "date_filter_btn", None),
            self.tag_filter_btn,
            self.task_summary_label,
            self.filter_btn,
            self.zoom_in_btn,
            self.zoom_out_btn,
            getattr(self, "_print_btn", None),
            getattr(self, "open_journal_button", None),
            getattr(self, "today_btn", None),
            getattr(self, "activity_info_label", None),
            getattr(self, "activity_view", None),
            getattr(self, "activity_load_btn", None),
            getattr(self, "activity_copy_btn", None),
            getattr(self, "activity_print_btn", None),
            getattr(self, "ai_title_label", None),
            getattr(self, "ai_delete_btn", None),
            getattr(self, "ai_generate_btn", None),
            getattr(self, "ai_copy_btn", None),
        ):
            try:
                widget.setFont(font)
            except Exception:
                pass
        self._update_task_tag_button()
        
        # Apply font to calendar's internal table view for date cells
        if self.calendar_view:
            try:
                self.calendar_view.setFont(font)
            except Exception:
                pass
        
        # Apply font to all calendar child widgets (buttons, headers, etc.)
        for cal in (self.calendar, self.prev_calendar, self.next_calendar):
            try:
                calendar_font = QFont(font)
                if cal is not self.calendar:
                    calendar_font.setPointSize(max(8, round(self._font_size * .85)))
                cal.setFont(calendar_font)
                for child in cal.findChildren(QWidget):
                    try:
                        child.setFont(calendar_font)
                    except Exception:
                        pass
            except Exception:
                pass
        
        if getattr(self, "ai_markdown_view", None):
            try:
                self.ai_markdown_view.setFont(font)
            except Exception:
                pass
        self._enforce_calendar_min_width()
        heading_font = QFont(font)
        heading_font.setPointSize(self._font_size + 1)
        heading_font.setBold(True)
        self.insight_title.setFont(heading_font)
        if hasattr(self, "month_title"):
            self.month_title.setFont(heading_font)
        for cal in (self.calendar, self.prev_calendar, self.next_calendar):
            cal.setMinimumHeight(max(200 if cal is self.calendar else 160, cal.fontMetrics().height() * 8 + 12))
        for label in (self.prev_month_label, self.next_month_label):
            label.setFont(self.prev_calendar.font())
        hint_font = QFont(self.prev_calendar.font())
        hint_font.setPointSize(max(8, hint_font.pointSize() - 1))
        for label in (self.prev_calendar_hint, self.next_calendar_hint):
            label.setFont(hint_font)

    def _calendar_min_width(self) -> int:
        fm = self.calendar.fontMetrics()
        cell_w = fm.horizontalAdvance("88") + 18
        base = cell_w * 7 + 28
        try:
            base = max(base, self.calendar.minimumSizeHint().width())
        except Exception:
            pass
        try:
            base = max(base, self.calendar.sizeHint().width())
        except Exception:
            pass
        return max(240, base)

    def _enforce_calendar_min_width(self) -> None:
        min_w = self._calendar_min_width()
        try:
            self.calendar.setMinimumWidth(min_w)
        except Exception:
            pass
        for cal in (self.prev_calendar, self.next_calendar):
            try:
                cal.setMinimumWidth(self._aux_calendar_min_width())
            except Exception:
                pass
        try:
            if getattr(self, "_calendar_container", None):
                # Auxiliary months must not lock the parent at its wide width;
                # the responsive row hides them when the rail narrows again.
                self._calendar_container.setMinimumWidth(min_w)
        except Exception:
            pass

    def _aux_calendar_min_width(self):
        return max(200, self.prev_calendar.minimumSizeHint().width(),
                   (self.prev_calendar.fontMetrics().horizontalAdvance("88") + 12) * 7 + 20)

    def ensure_splitter_visible(self, min_left: int = 180) -> None:
        if not getattr(self, "main_splitter", None):
            return
        try:
            sizes = self.main_splitter.sizes()
        except Exception:
            return
        if len(sizes) < 2:
            return
        total = sum(sizes)
        if total <= 0:
            return
        min_right = min(self._calendar_min_width(), total)
        target_left = min_left if total >= (min_left + min_right) else max(0, total - min_right)
        if sizes[0] >= target_left:
            return
        sizes[0] = target_left
        sizes[1] = max(0, total - target_left)
        try:
            self.main_splitter.blockSignals(True)
            self.main_splitter.setSizes(sizes)
        finally:
            self.main_splitter.blockSignals(False)
        self._splitter_save_timer.start()

    def _load_print_css(self) -> str:
        css_path = Path(__file__).resolve().parents[2] / "server" / "templates" / "print.css"
        try:
            return css_path.read_text(encoding="utf-8")
        except Exception:
            return ""

    def _calendar_table_html(self) -> tuple[str, str]:
        year = self.calendar.yearShown()
        month = self.calendar.monthShown()
        month_label = QDate(year, month, 1).toString("MMMM yyyy")
        cal = calendar.Calendar(firstweekday=0)
        weeks = cal.monthdayscalendar(year, month)
        today = QDate.currentDate()
        selected_dates = self.multi_selected_dates or {self.calendar.selectedDate()}
        selected = {(d.year(), d.month(), d.day()) for d in selected_dates if d and d.isValid()}

        headings = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        head_cells = "".join(f"<th>{h}</th>" for h in headings)
        rows = []
        for week in weeks:
            cells = []
            for day in week:
                if day == 0:
                    cells.append("<td class=\"calendar-day empty\"></td>")
                    continue
                classes = ["calendar-day"]
                if today.year() == year and today.month() == month and today.day() == day:
                    classes.append("today")
                if (year, month, day) in selected:
                    classes.append("selected")
                class_attr = " ".join(classes)
                cells.append(f"<td class=\"{class_attr}\">{day}</td>")
            rows.append("<tr>" + "".join(cells) + "</tr>")
        table_html = (
            "<table class=\"calendar-print\">"
            f"<thead><tr>{head_cells}</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody>"
            "</table>"
        )
        return month_label, table_html

    def _read_ai_summary_html(self) -> str:
        if not self.vault_root:
            return ""
        dates = sorted(self.multi_selected_dates or {self.calendar.selectedDate()}, key=lambda d: d.toJulianDay())
        if len(dates) != 1:
            return ""
        path = self._ai_summary_path_for_date(dates[0])
        if not path or not path.exists():
            return ""
        try:
            text = path.read_text(encoding="utf-8")
        except Exception:
            try:
                text = path.read_text(errors="ignore")
            except Exception:
                return ""
        if not text.strip():
            return ""
        cleaned = self._replace_emoji_with_fallback(text.strip())
        try:
            return render_markdown(cleaned, extensions=["extra", "sane_lists", "tables", "fenced_code"])
        except Exception:
            return "<pre>" + html.escape(cleaned) + "</pre>"

    def _safe_print_href(self, url: str) -> str:
        cleaned = (url or "").strip()
        if not cleaned:
            return ""
        lowered = cleaned.lower()
        if lowered.startswith(("javascript:", "data:")):
            return ""
        return html.escape(cleaned, quote=True)

    def _linkify_task_text_html(self, text: str) -> str:
        if not text:
            return ""
        text = text.replace("\n", " ").strip()
        parts: list[str] = []
        last = 0
        for match in PRINT_LINK_PATTERN.finditer(text):
            if match.start() > last:
                parts.append(html.escape(text[last:match.start()]))
            if match.group("md"):
                label = (match.group("md_label") or "").strip()
                url = (match.group("md_url") or "").strip()
            else:
                label = (match.group("wiki_label") or "").strip()
                url = (match.group("wiki_link") or "").strip()
            label = label or url
            safe_href = self._safe_print_href(url)
            if safe_href:
                parts.append(f"<a href=\"{safe_href}\">{html.escape(label)}</a>")
            else:
                parts.append(html.escape(label))
            last = match.end()
        if last < len(text):
            parts.append(html.escape(text[last:]))
        return "".join(parts)

    def _build_due_tasks_table(self) -> str:
        header = self.tasks_due_list.headerItem()
        headers = []
        if header:
            for i in range(self.tasks_due_list.columnCount()):
                headers.append(header.text(i))
        header_cells = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
        rows = []
        def _append_task_row(item: QTreeWidgetItem) -> None:
            task = item.data(0, Qt.UserRole) or {}
            try:
                task_level = max(0, int(task.get("level") or 0))
            except Exception:
                task_level = 0
            indent_px = task_level * 16
            priority_level = min(task.get("priority", 0) or 0, 3)
            _, due_overdue = self._priority_time_label(task)
            pri_style = ""
            pri_brush = self._priority_brush(priority_level)
            if pri_brush:
                pri_style += f"background-color: {pri_brush['bg'].name()}; color: {pri_brush['fg'].name()};"
            if due_overdue:
                pri_style += "text-decoration: underline;"
            due_style = ""
            due_colors = self._due_colors(task.get("due") or "")
            if due_colors:
                fg, bg = due_colors
                due_style += f"color: {fg.name()}; background-color: {bg.name()};"
            row_cells = []
            for col in range(self.tasks_due_list.columnCount()):
                text = item.text(col)
                if col == 1:
                    base_text = (task.get("text") or text or "").strip()
                    safe_text = self._linkify_task_text_html(base_text)
                    safe = (
                        f"<span class=\"task-text task-indent\" "
                        f"style=\"--task-indent: {indent_px}px;\">{safe_text}</span>"
                    )
                else:
                    safe = html.escape(text or "")
                cell_style = ""
                if col == 0 and pri_style:
                    cell_style = pri_style
                if col == 2 and due_style:
                    cell_style = due_style
                class_name = "task-cell"
                if col == 1:
                    class_name = "task-text"
                row_cells.append(f"<td class=\"{class_name}\" style=\"{cell_style}\">{safe}</td>")
            rows.append("<tr>" + "".join(row_cells) + "</tr>")

        for idx in range(self.tasks_due_list.topLevelItemCount()):
            item = self.tasks_due_list.topLevelItem(idx)
            if item.childCount():
                title = item.text(0) or item.text(1)
                safe_title = html.escape(title or "")
                rows.append(
                    f"<tr><td class=\"task-section\" colspan=\"{self.tasks_due_list.columnCount()}\">{safe_title}</td></tr>"
                )
                for child_idx in range(item.childCount()):
                    _append_task_row(item.child(child_idx))
            else:
                _append_task_row(item)
        return "<table class=\"task-print\"><thead><tr>" + header_cells + "</tr></thead><tbody>" + "".join(rows) + "</tbody></table>"

    def _build_calendar_print_html(self) -> str:
        css = self._load_print_css()
        month_label, calendar_table = self._calendar_table_html()
        title = html.escape(self.insight_title.text() or "Calendar")
        counts = html.escape(self.insight_counts.text() or "")
        tags = html.escape(self.insight_tags.text() or "")
        generated = datetime.now().strftime("%Y-%m-%d %H:%M")

        headings = [self.headings_list.item(i).text() for i in range(self.headings_list.count())] if self.headings_list.isVisible() else []
        subpages = [self.subpage_list.item(i).text() for i in range(self.subpage_list.count())]
        recent_pages = [self.recent_list.item(i).text() for i in range(self.recent_list.count())]

        ai_html = self._read_ai_summary_html()

        overdue_on = "On" if self.overdue_checkbox.isChecked() else "Off"
        future_on = "On" if self.future_checkbox.isChecked() else "Off"
        due_filters = f"Overdue: {overdue_on} · Future: {future_on}"
        tag_labels = self._task_tag_labels()
        due_filters += " · Tags: " + (", ".join(tag_labels) if tag_labels else "All")

        extra_css = f"""
        .calendar-print {{
            width: 100%;
            border-collapse: collapse;
            margin: 0.5em 0 1.25em;
        }}
        .calendar-print th,
        .calendar-print td {{
            border: 1px solid var(--border);
            text-align: center;
            padding: 0.35em;
            width: 14.28%;
        }}
        .calendar-day.today {{
            background: {theme_value('calendar_panel.print.today_bg', '#4A90E2')};
            color: {theme_value('calendar_panel.print.today_text', '#ffffff')};
            font-weight: 700;
        }}
        .calendar-day.selected {{
            background: {theme_value('calendar_panel.print.selected_bg', '#d9e9ff')};
            font-weight: 600;
        }}
        .calendar-day.empty {{
            background: {theme_value('calendar_panel.print.empty_bg', '#fafafa')};
        }}
        .section {{
            margin: 1em 0 1.4em;
        }}
        .section h2 {{
            margin: 0 0 0.4em;
            font-size: 1.2em;
        }}
        .section ul {{
            margin: 0.2em 0 0.2em 1.2em;
        }}
        table.task-print {{
            border-collapse: collapse;
            width: 100%;
        }}
        table.task-print th,
        table.task-print td {{
            border: 1px solid var(--border);
            padding: 0.35em 0.5em;
            vertical-align: top;
        }}
        table.task-print th {{
            background: {theme_value('calendar_panel.print.table_header_bg', '#f0f0f0')};
            font-weight: 600;
        }}
        .task-text {{
            white-space: normal;
        }}
        """

        def _list_html(items: list[str]) -> str:
            if not items:
                return "<p>—</p>"
            return "<ul>" + "".join(f"<li>{html.escape(item)}</li>" for item in items) + "</ul>"

        sections = []
        sections.append(
            "<section class=\"section\">"
            f"<h2>Calendar — {html.escape(month_label)}</h2>"
            f"{calendar_table}"
            "</section>"
        )
        if headings:
            sections.append(
                "<section class=\"section\"><h2>Headings</h2>" + _list_html(headings) + "</section>"
            )
        sections.append(
            "<section class=\"section\"><h2>Subpages</h2>" + _list_html(subpages) + "</section>"
        )
        if ai_html:
            sections.append(
                "<section class=\"section\"><h2>AI Summary</h2>" + ai_html + "</section>"
            )
        if recent_pages:
            sections.append(
                "<section class=\"section\"><h2>Edited Pages</h2>" + _list_html(recent_pages) + "</section>"
            )
        if self.tasks_due_list.topLevelItemCount():
            sections.append(
                "<section class=\"section\"><h2>Due Tasks</h2>"
                f"<p>{html.escape(due_filters)}</p>"
                f"{self._build_due_tasks_table()}</section>"
            )

        header_html = (
            "<header class=\"stillpoint-header\">"
            f"<h1>{title}</h1>"
            f"<div class=\"meta\">{counts}</div>"
            f"<div class=\"meta\">{tags}</div>"
            f"<div class=\"meta\">Generated {generated}</div>"
            "</header>"
        )

        return (
            "<!doctype html><html lang=\"en\">"
            "<head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>StillPoint Calendar</title>"
            f"<style>{css}\n{extra_css}</style>"
            "</head><body>"
            "<main class=\"stillpoint-print\">"
            f"{header_html}{''.join(sections)}"
            "</main></body></html>"
        )

    def _print_calendar_view(self) -> None:
        if not config.has_active_vault():
            return
        html_doc = self._build_calendar_print_html()
        if not html_doc:
            return
        try:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".html")
            with tmp:
                tmp.write(html_doc.encode("utf-8"))
            open_path_in_system(tmp.name)
        except Exception:
            return

    def _save_splitter_sizes(self) -> None:
        try:
            sizes = self.main_splitter.sizes()
        except Exception:
            return
        key = f"{self._splitter_key}_compact" if self._compact_insights_layout else self._splitter_key
        config.save_splitter_sizes(key, sizes)

    def _save_header_state(self) -> None:
        try:
            state = bytes(self.tasks_due_list.header().saveState().toBase64()).decode("ascii")
        except Exception:
            return
        config.save_header_state(self._header_state_key, state)

    def _build_activity_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        title = QLabel("Activity")
        title.setStyleSheet("font-weight: bold;")
        self.activity_load_btn = QPushButton("Load")
        self.activity_load_btn.setToolTip("Load page activity for the selected date/range")
        self.activity_load_btn.clicked.connect(self._load_recent_data)
        self.activity_scope_combo = QComboBox()
        self.activity_scope_combo.setToolTip("Choose which activity to include")
        self.activity_scope_combo.addItem("Edited + Created", "both")
        self.activity_scope_combo.addItem("Edited only", "edited")
        self.activity_scope_combo.addItem("Created only", "created")
        self.activity_scope_combo.currentIndexChanged.connect(lambda _: self._on_activity_filter_changed())
        self.activity_print_btn = QToolButton()
        self.activity_print_btn.setIcon(self._load_svg_icon("print.svg", QSize(20, 20)))
        self.activity_print_btn.setToolTip("Print activity summary to browser")
        self.activity_print_btn.setAutoRaise(True)
        self.activity_print_btn.clicked.connect(self._print_activity_view)
        self.activity_copy_btn = QToolButton()
        self.activity_copy_btn.setIcon(self._load_svg_icon("copy.svg", QSize(20, 20)))
        self.activity_copy_btn.setToolTip("Copy activity links to buffer")
        self.activity_copy_btn.setAutoRaise(True)
        self.activity_copy_btn.clicked.connect(self._copy_activity_markdown)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.activity_load_btn)
        header.addWidget(self.activity_copy_btn)
        header.addWidget(self.activity_print_btn)

        self.activity_info_label = QLabel("")
        self.activity_info_label.setWordWrap(True)
        self.activity_info_label.setStyleSheet("opacity: 0.9;")
        self.activity_view = QTextBrowser()
        self.activity_view.setOpenLinks(False)
        self.activity_view.setOpenExternalLinks(False)
        self.activity_view.installEventFilter(self)
        self.activity_view.anchorClicked.connect(self._on_activity_anchor_clicked)

        layout.addLayout(header)
        filters = QHBoxLayout()
        filters.addWidget(self.recent_journal_checkbox)
        filters.addWidget(self.activity_scope_combo, 1)
        layout.addLayout(filters)
        layout.addWidget(self.activity_info_label)
        layout.addWidget(self.activity_view, 1)
        self.activity_copy_btn.setEnabled(False)
        self.activity_print_btn.setEnabled(False)
        self._render_activity_prompt()
        return panel

    def _build_ai_summary_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.ai_title_label = QLabel("AI Insights")
        self.ai_title_label.setStyleSheet(
            "font-weight: "
            f"{theme_value('calendar_panel.ai.title_weight', 'bold')};"
        )
        self.ai_delete_btn = QToolButton()
        self.ai_delete_btn.setIcon(self._load_svg_icon("icons8-trash.svg", QSize(20, 20)))
        self.ai_delete_btn.setToolTip("Delete AI summary for this day")
        self.ai_delete_btn.setAutoRaise(True)
        self.ai_delete_btn.clicked.connect(self._delete_ai_summary)
        self.ai_copy_btn = QToolButton()
        self.ai_copy_btn.setIcon(self._load_svg_icon("copy.svg", QSize(20, 20)))
        self.ai_copy_btn.setToolTip("Copy AI summary markdown")
        self.ai_copy_btn.setAutoRaise(True)
        self.ai_copy_btn.clicked.connect(self._copy_ai_markdown)
        self.ai_generate_btn = QToolButton()
        self.ai_generate_btn.setIcon(self._load_ai_icon())
        self.ai_generate_btn.setToolTip("Generate AI summary for this day")
        self.ai_generate_btn.setAutoRaise(True)
        self.ai_generate_btn.setIconSize(QSize(28, 28))
        self.ai_generate_btn.clicked.connect(self._on_generate_ai_summary)
        header.addWidget(self.ai_title_label)
        header.addStretch(1)
        header.addWidget(self.ai_delete_btn)
        header.addWidget(self.ai_copy_btn)
        header.addWidget(self.ai_generate_btn)
        self.ai_markdown_view = QTextBrowser()
        self.ai_markdown_view.setOpenExternalLinks(True)
        self.ai_markdown_view.setReadOnly(True)
        self.ai_markdown_view.setStyleSheet(
            "background:"
            f"{theme_value('calendar_panel.ai.view_bg', '#1f1f1f')}; "
            "color:"
            f"{theme_value('calendar_panel.ai.view_text', '#f0f0f0')}; "
            "border:1px solid "
            f"{theme_value('calendar_panel.ai.view_border', '#444444')}; "
            "padding:10px;"
        )
        layout.addLayout(header)
        layout.addWidget(self.ai_markdown_view, 1)
        self._set_ai_markdown("Click buton to generate a AI summary")
        return panel

    def _find_asset(self, name: str) -> Optional[Path]:
        candidates = [
            Path(__file__).resolve().parents[2] / "assets" / name,
            Path(__file__).resolve().parents[2] / "sp" / "assets" / name,
        ]
        for path in candidates:
            if path.exists():
                return path
        return None

    def _load_svg_icon(self, name: str, size: QSize) -> QIcon:
        path = self._find_asset(name)
        if not path:
            return QIcon()
        try:
            renderer = QSvgRenderer(str(path))
            pixmap = QPixmap(size)
            pixmap.fill(Qt.transparent)
            painter = QPainter(pixmap)
            renderer.render(painter)
            painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
            painter.fillRect(pixmap.rect(), self._icon_tint_color())
            painter.end()
            return QIcon(pixmap)
        except Exception:
            return QIcon()

    def _icon_tint_color(self) -> QColor:
        palette = QApplication.palette()
        bg = palette.color(QPalette.Window)
        if bg.lightness() > 128:
            return QColor(0, 0, 0)
        return QColor(255, 255, 255)

    def _apply_toggle_button_style(self, button: QToolButton, *, radius: int = 13, pressed_only: bool = False) -> None:
        pressed_selector = "QToolButton:pressed" if pressed_only else "QToolButton:checked"
        button.setStyleSheet(
            f"""
            QToolButton {{
                border: 1px solid {theme_value('calendar_panel.toggle.border', 'transparent')};
                border-radius: {radius}px;
                background: {theme_value('calendar_panel.toggle.bg', 'transparent')};
                padding: 2px;
                color: {self._icon_tint_color().name()};
            }}
            QToolButton:hover {{
                border: 1px solid {theme_value('calendar_panel.toggle.hover_border', '#666666')};
                background: {theme_value('calendar_panel.toggle.hover_bg', 'rgba(255,255,255,0.06)')};
            }}
            {pressed_selector} {{
                border: 1px solid {theme_value('calendar_panel.toggle.active_border', '#4a90e2')};
                background: {theme_value('calendar_panel.toggle.active_bg', 'rgba(74,144,226,0.22)')};
            }}
            QToolButton:disabled {{
                border: 1px solid {theme_value('calendar_panel.toggle.disabled_border', theme_value('calendar_panel.toggle.border', 'transparent'))};
                background: {theme_value('calendar_panel.toggle.disabled_bg', theme_value('calendar_panel.toggle.bg', 'transparent'))};
            }}
            """
        )

    def refresh_theme_visuals(self) -> None:
        self._apply_toggle_button_style(self.tag_filter_btn, radius=6)
        if getattr(self, "overdue_checkbox", None):
            self.overdue_checkbox.setIcon(self._load_svg_icon("late.svg", QSize(18, 18)))
            self._apply_toggle_button_style(self.overdue_checkbox, radius=13)
        if getattr(self, "date_filter_btn", None):
            self.date_filter_btn.setIcon(self._load_svg_icon("calendar-days.svg", QSize(18, 18)))
            self._apply_toggle_button_style(self.date_filter_btn, radius=13, pressed_only=True)
        if getattr(self, "future_checkbox", None):
            self.future_checkbox.setIcon(self._load_svg_icon("future.svg", QSize(18, 18)))
            self._apply_toggle_button_style(self.future_checkbox, radius=13)
        if getattr(self, "_print_btn", None):
            self._print_btn.setIcon(self._load_svg_icon("print.svg", QSize(20, 20)))

    def _load_ai_icon(self) -> QIcon:
        return self._load_svg_icon("ai.svg", QSize(28, 28))

    def _set_ai_markdown(self, text: str) -> None:
        if not getattr(self, "ai_markdown_view", None):
            return
        self._ai_last_markdown = text or ""
        self._render_ai_markdown(self._ai_last_markdown)

    def _render_ai_markdown(self, markdown_text: str) -> None:
        if not getattr(self, "ai_markdown_view", None):
            return
        try:
            cleaned = self._replace_emoji_with_fallback(markdown_text or "")
            html = render_markdown(cleaned, extensions=["extra", "sane_lists", "tables", "fenced_code"])
            font_size = max(6, self._font_size)
            style = f"""
            <style>
            body {{ background:{theme_value('calendar_panel.ai.html_bg', '#1f1f1f')}; color:{theme_value('calendar_panel.ai.html_text', '#f0f0f0')}; font-size: {font_size}px;
                   font-family: {theme_value('calendar_panel.ai.html_font', "'Noto Sans', 'Segoe UI', 'Helvetica', 'Arial', 'Noto Color Emoji', 'Segoe UI Emoji', 'Apple Color Emoji', sans-serif")}; }}
            h1,h2,h3,h4,h5,h6 {{ margin: 0.4em 0 0.2em 0; }}
            ul,ol {{ margin-top: 0.2em; margin-bottom: 0.2em; }}
            </style>
            """
            self.ai_markdown_view.setHtml(style + html)
        except Exception:
            try:
                self.ai_markdown_view.setPlainText(markdown_text)
            except Exception:
                pass

    def _replace_emoji_with_fallback(self, text: str) -> str:
        """Replace emoji with monochrome fallbacks so they render even without emoji fonts."""
        if not text:
            return text
        replacements = {
            "📝": "✎",
            "✅": "✔",
            "✔️": "✔",
            "📅": "📆",
            "📎": "⎘",
            "🧩": "◆",
            "🔧": "🔧",
            "🧭": "➤",
            "🗒️": "✐",
            "📌": "•",
            "🎯": "◎",
            "📍": "•",
            "🗓️": "📆",
            "🏷️": "⬦",
            "👉": "→",
            "⚡": "⚡",
        }
        for emoji, fallback in replacements.items():
            text = text.replace(emoji, fallback)
        return text

    def _ai_summary_path_for_date(self, qdate: QDate) -> Optional[Path]:
        if not self.vault_root or not qdate or not qdate.isValid():
            return None
        base_dir = Path(self.vault_root) / "Journal" / f"{qdate.year():04d}" / f"{qdate.month():02d}" / f"{qdate.day():02d}"
        return base_dir / "AISummary" / f"AISummary{PAGE_SUFFIX}"

    def _update_ai_summary_for_selection(self, dates: list[QDate]) -> None:
        if not self._ai_enabled:
            return
        if not getattr(self, "ai_markdown_view", None):
            return
        if not self.vault_root or not config.has_active_vault():
            self._set_ai_markdown("Open a vault to view AI summaries.")
            return
        if len(dates) != 1:
            self._set_ai_markdown("Select a single day to view or generate a AI summary.")
            return
        date = dates[0]
        if not date or not date.isValid():
            self._set_ai_markdown("Select a single day to view or generate a AI summary.")
            return
        self._load_ai_summary_for_date(date)

    def _load_ai_summary_for_date(self, qdate: QDate) -> None:
        path = self._ai_summary_path_for_date(qdate)
        if not path:
            self._set_ai_markdown("Click buton to generate a AI summary")
            return
        if not path.exists():
            self._set_ai_markdown("Click buton to generate a AI summary")
            return
        try:
            text = path.read_text(encoding="utf-8")
        except Exception:
            try:
                text = path.read_text(errors="ignore")
            except Exception:
                self._set_ai_markdown("Click buton to generate a AI summary")
                return
        self._set_ai_markdown(text.strip() or "Click buton to generate a AI summary")

    def _read_day_text(self, qdate: QDate) -> str:
        if not self.vault_root or not qdate or not qdate.isValid():
            return ""
        base_dir = Path(self.vault_root) / "Journal" / f"{qdate.year():04d}" / f"{qdate.month():02d}" / f"{qdate.day():02d}"
        if not base_dir.exists():
            return ""
        parts: list[str] = []
        day_page = base_dir / f"{base_dir.name}{PAGE_SUFFIX}"
        main_rel: Optional[str] = None
        try:
            main_rel = "/" + day_page.relative_to(self.vault_root).as_posix()
        except Exception:
            main_rel = None
        editor_text = ""
        if self._page_text_provider and main_rel:
            try:
                editor_text = self._page_text_provider(main_rel) or ""
            except Exception:
                editor_text = ""
        if editor_text.strip():
            parts.append(editor_text)
        elif day_page.exists():
            try:
                parts.append(day_page.read_text(encoding="utf-8"))
            except Exception:
                try:
                    parts.append(day_page.read_text(errors="ignore"))
                except Exception:
                    pass
        for _, rel in self._list_day_subpages(base_dir):
            target = Path(self.vault_root) / rel.lstrip("/")
            if not target.exists():
                continue
            try:
                text = target.read_text(encoding="utf-8")
            except Exception:
                try:
                    text = target.read_text(errors="ignore")
                except Exception:
                    continue
            parts.append(f"## {Path(rel).stem}\n{text}")
        return "\n\n".join(parts).strip()

    def _resolve_ai_server_and_model(self) -> Optional[tuple[dict, str]]:
        return resolve_operations_server_and_model()

    def _on_generate_ai_summary(self) -> None:
        if not self._ai_enabled:
            return
        if self._ai_worker and self._ai_worker.isRunning():
            try:
                self._ai_worker.request_cancel()
            except Exception:
                pass
        if not self.vault_root or not config.has_active_vault():
            self._set_ai_markdown("Open a vault to generate a AI summary.")
            return
        dates = sorted(self.multi_selected_dates or {self.calendar.selectedDate()}, key=lambda d: d.toJulianDay())
        if len(dates) != 1:
            self._set_ai_markdown("Select a single day to generate a AI summary.")
            return
        date = dates[0]
        if not date or not date.isValid():
            self._set_ai_markdown("Select a single day to generate a AI summary.")
            return
        day_text = self._read_day_text(date)
        if not day_text.strip():
            self._set_ai_markdown("No journal entry found for this date to summarize.")
            return
        prompt_path = Path(__file__).resolve().parents[1] / "calendar-day-insight-prompt.txt"
        try:
            prompt_text = prompt_path.read_text(encoding="utf-8")
        except Exception:
            self._set_ai_markdown("Failed to load AI summary prompt.")
            return
        prompt_text = prompt_text.replace("{{date}}", self._pretty_date_label(date))
        server_model = self._resolve_ai_server_and_model()
        if not server_model:
            self._set_ai_markdown("Configure an AI server to generate a summary.")
            return
        server_config, model = server_model
        messages = [
            {"role": "system", "content": prompt_text},
            {"role": "user", "content": f"Daily journal for {self._pretty_date_label(date)}:\n\n{day_text}"},
        ]
        self._ai_response_buffer = ""
        self._set_ai_markdown("Generating AI summary…")
        try:
            self.ai_generate_btn.setEnabled(False)
        except Exception:
            pass
        worker = ApiWorker(server_config, messages, model, stream=True)
        self._ai_worker = worker
        worker.chunk.connect(self._on_ai_chunk)
        worker.finished.connect(lambda full, d=date: self._on_ai_finished(d, full))
        worker.failed.connect(self._on_ai_failed)
        worker.start()

    def _on_ai_chunk(self, chunk: str) -> None:
        self._ai_response_buffer += chunk or ""
        if self._ai_response_buffer.strip():
            self._ai_last_markdown = self._ai_response_buffer
            self._render_ai_markdown(self._ai_last_markdown)

    def _on_ai_finished(self, date: QDate, content: str) -> None:
        try:
            self.ai_generate_btn.setEnabled(True)
        except Exception:
            pass
        final = content or self._ai_response_buffer
        self._ai_response_buffer = final
        if not final.strip():
            self._set_ai_markdown("AI returned no content.")
        else:
            self._set_ai_markdown(final)
            self._write_ai_summary(date, final)
            # Refresh insights so the new summary shows as a subpage if applicable
            self._update_insights_for_selection()
        if self._ai_worker:
            try:
                self._ai_worker.deleteLater()
            except Exception:
                pass
            self._ai_worker = None

    def _on_ai_failed(self, message: str) -> None:
        try:
            self.ai_generate_btn.setEnabled(True)
        except Exception:
            pass
        if not message:
            message = "Failed to generate AI summary."
        self._set_ai_markdown(message)
        if self._ai_worker:
            try:
                self._ai_worker.deleteLater()
            except Exception:
                pass
            self._ai_worker = None

    def _copy_ai_markdown(self) -> None:
        if not self._ai_enabled:
            return
        try:
            clipboard = QApplication.clipboard()
        except Exception:
            return
        payload = self._ai_last_markdown or ""
        clipboard.setText(payload)

    def _delete_ai_summary(self) -> None:
        if not self._ai_enabled:
            return
        dates = sorted(self.multi_selected_dates or {self.calendar.selectedDate()}, key=lambda d: d.toJulianDay())
        if len(dates) != 1:
            self._set_ai_markdown("Select a single day to delete AI summary.")
            return
        date = dates[0]
        path = self._ai_summary_path_for_date(date)
        if not path:
            self._set_ai_markdown("cick to generate")
            return
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
        self._set_ai_markdown("cick to generate")

    def _write_ai_summary(self, date: QDate, content: str) -> None:
        path = self._ai_summary_path_for_date(date)
        if not path:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        except Exception:
            pass

    def _on_month_changed(self, year: int, month: int) -> None:
        if hasattr(self, "month_title"):
            self.month_title.setText(QDate(year, month, 1).toString("MMMM yyyy"))
        self._update_calendar_dates(year, month)
        self._schedule_selection_detail_refresh(self.calendar.selectedDate())
        if not self._suppress_task_filter_sync:
            try:
                if self._task_date_filter_setter:
                    start = Date(year, month, 1)
                    end = Date(year, month, calendar.monthrange(year, month)[1])
                    self._task_date_filter_setter(start, end, "month")
            except Exception:
                pass
        self._update_today_visibility()

    def _choose_month(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Go to month")
        layout = QVBoxLayout(dialog)
        row = QHBoxLayout()
        month = QComboBox()
        month.setAccessibleName("Month")
        for number in range(1, 13):
            month.addItem(QDate(2000, number, 1).toString("MMMM"), number)
        month.setCurrentIndex(self.calendar.monthShown() - 1)
        year = QSpinBox()
        year.setAccessibleName("Year")
        year.setRange(1, 9999)
        year.setValue(self.calendar.yearShown())
        row.addWidget(month, 1)
        row.addWidget(year)
        layout.addLayout(row)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted:
            self.calendar.setCurrentPage(year.value(), month.currentData())

    def _set_single_selection(self, date: QDate) -> None:
        if not date or not date.isValid():
            return
        self.multi_selected_dates = {date}
        self._selection_anchor = date

    def _set_range_selection(self, start: QDate, end: QDate) -> None:
        if not start or not start.isValid() or not end or not end.isValid():
            return
        start_j = start.toJulianDay()
        end_j = end.toJulianDay()
        if end_j < start_j:
            start_j, end_j = end_j, start_j
        self.multi_selected_dates = {QDate.fromJulianDay(j) for j in range(start_j, end_j + 1)}

    def _on_date_clicked(self, date: QDate) -> None:
        """Emit selected date and sync the tree."""
        if self._suppress_next_click:
            self._suppress_next_click = False
            return
        
        # Check if shift key was detected in eventFilter or is currently held
        is_shift = self._pending_shift_click or (QApplication.keyboardModifiers() & Qt.ShiftModifier)
        if is_shift:
            # Shift+Click: select range from anchor to this date
            anchor = self._selection_anchor if self._selection_anchor and self._selection_anchor.isValid() else date
            self._set_range_selection(anchor, date)
            self._pending_shift_click = False
        else:
            # Regular click: select only this date (clear previous selection)
            self._set_single_selection(date)

        if not is_shift:
            self.dateActivated.emit(date.year(), date.month(), date.day())
        self._schedule_selection_detail_refresh(date)

    def _selected_dates_for_tasks(self) -> list[QDate]:
        if self.multi_selected_dates:
            return sorted(self.multi_selected_dates, key=lambda d: d.toJulianDay())
        selected = self.calendar.selectedDate()
        return [selected] if selected and selected.isValid() else []

    def _on_task_filters_changed(self, _checked: bool) -> None:
        # Recompute tasks immediately when overdue/future filters toggle.
        self._update_insights_for_selection()

    def _task_tag_labels(self) -> list[str]:
        labels = ["@" + tag for tag in sorted(self._task_tags, key=str.casefold)]
        if self._task_untagged:
            labels.append("Untagged")
        return labels

    def _update_task_tag_button(self) -> None:
        labels = self._task_tag_labels()
        label = labels[0] if len(labels) == 1 else f"Tags ({len(labels)})" if labels else "Tags"
        self.tag_filter_btn.setText(self.tag_filter_btn.fontMetrics().elidedText(label, Qt.ElideRight, 96))
        self.tag_filter_btn.setChecked(bool(labels))
        description = ", ".join(labels) if labels else "All tasks"
        self.tag_filter_btn.setToolTip("Filter calendar tasks by tag\n" + description + "\nMatch any selected tag")
        self.tag_filter_btn.setAccessibleName("Filter calendar tasks by tag: " + description)

    def _open_task_tag_filter(self) -> None:
        self._update_task_tag_button()
        tasks = self._fetch_tasks_api(include_done=False, include_ancestors=False, actionable_only=False)
        tags = {tag for task in tasks for tag in normalized_tags(task.get("tags"))}
        dialog = TaskTagFilterDialog(tags, self._task_tags, untagged=self._task_untagged,
                                     vi_mode=config.load_vi_mode_enabled(), parent=self)
        if not tags and self._api_task_inflight:
            dialog.empty_label.setText("Loading task tags…")
        self._task_tag_dialog = dialog
        dialog.move(self.tag_filter_btn.mapToGlobal(QPoint(0, self.tag_filter_btn.height())))
        try:
            if dialog.exec() == QDialog.Accepted:
                self._set_task_tag_filter(*dialog.selection())
        finally:
            self._task_tag_dialog = None
            self._update_task_tag_button()
            dialog.deleteLater()

    def _set_task_tag_filter(self, tags, untagged: bool = False) -> None:
        if self._task_tag_filter_vault != config.get_active_vault():
            return
        self._task_tags = normalized_tags(tags)
        self._task_untagged = bool(untagged)
        config.save_calendar_task_tag_filter(self._task_tags, self._task_untagged)
        self._update_task_tag_button()
        self._update_due_tasks(self._selected_dates_for_tasks())
        self._set_insight_counts(self._insight_file_count)

    def _update_today_visibility(self) -> None:
        if not hasattr(self, "today_btn"):
            return
        self.today_btn.setVisible(True)
        self.today_btn.setEnabled(True)

    def _open_selected_journal(self) -> None:
        selected = self.calendar.selectedDate()
        self._last_activation_source = "button"
        self.dateActivated.emit(selected.year(), selected.month(), selected.day())

    def _set_insight_tags(self, tags: list[str]) -> None:
        self.insight_tags.setText("  ·  ".join(tags[:8]))
        self.insight_tags.setVisible(bool(tags))

    def _set_insight_counts(self, files: int) -> None:
        self._insight_file_count = files
        file_label = "journal file" if files == 1 else "journal files"
        task_label = "matching task" if self._due_task_count == 1 else "matching tasks"
        self.insight_counts.setText(f"{files} {file_label}  ·  {self._due_task_count} {task_label}")

    def _update_calendar_layout(self) -> None:
        if not getattr(self, "calendar_row_layout", None):
            return
        available = 0
        try:
            available = self.calendar_row.width()
        except Exception:
            available = 0
        if available <= 0:
            try:
                available = self._calendar_container.width()
            except Exception:
                available = 0
        if available <= 0:
            return
        cal_min = self._calendar_min_width()
        spacing = self.calendar_row_layout.spacing()
        margins = self.calendar_row_layout.contentsMargins()
        needed = (cal_min + 2 * (self._aux_calendar_min_width() + 8)
                  + spacing * 4 + 4 + margins.left() + margins.right())
        show_three = available >= needed
        if show_three != self._show_three_calendars:
            self._show_three_calendars = show_three
            self.prev_calendar_container.setVisible(show_three)
            self.next_calendar_container.setVisible(show_three)
            for separator in self.calendar_separators:
                separator.setVisible(show_three)
        self._enforce_calendar_min_width()
        self._sync_aux_calendars()
        self.calendar.update()
        self.prev_calendar.update()
        self.next_calendar.update()
        if self.calendar_row:
            self.calendar_row.update()

    def update_calendar_layout(self) -> None:
        """Public hook for parent containers to force layout recalculation."""
        self._update_calendar_layout()
        self._update_insights_layout_visibility()

    def _update_insights_layout_visibility(self) -> None:
        if not getattr(self, "main_splitter", None):
            return
        total = self.main_splitter.width()
        if total <= 0:
            try:
                total = sum(self.main_splitter.sizes())
            except Exception:
                total = 0
        if total <= 0:
            return
        left_min = max(320, self.day_insights.minimumWidth() or 0)
        right_hint = 0
        try:
            right_hint = self.journal_tabs.minimumSizeHint().width()
        except Exception:
            right_hint = 0
        right_min = max(260, right_hint)
        compact = total < (left_min + right_min)
        if compact == self._compact_insights_layout:
            return
        self._compact_insights_layout = compact
        self.journal_tabs.setVisible(True)
        if compact:
            self._wide_insight_sizes = self.main_splitter.sizes()
            self.main_splitter.setOrientation(Qt.Vertical)
            height = max(360, self.main_splitter.height())
            self.main_splitter.setSizes(config.load_splitter_sizes(f"{self._splitter_key}_compact")
                                       or [min(240, height // 2), max(180, height - 240)])
        else:
            self.main_splitter.setOrientation(Qt.Horizontal)
            width = max(left_min, min(400, int(total * 0.4)))
            self.main_splitter.setSizes(self._wide_insight_sizes or [width, max(1, total - width)])

    def _sync_aux_calendars(self) -> None:
        if not getattr(self, "_show_three_calendars", False):
            return
        if self._syncing_calendars:
            return
        self._syncing_calendars = True
        try:
            year = self.calendar.yearShown()
            month = self.calendar.monthShown()
            base = QDate(year, month, 1)
            prev = base.addMonths(-1)
            next_m = base.addMonths(1)
            self.prev_calendar.setCurrentPage(prev.year(), prev.month())
            self.next_calendar.setCurrentPage(next_m.year(), next_m.month())
            self.prev_month_label.setText(prev.toString("MMMM yyyy"))
            self.next_month_label.setText(next_m.toString("MMMM yyyy"))
            try:
                self.prev_calendar.setSelectedDate(QDate())
                self.next_calendar.setSelectedDate(QDate())
            except Exception:
                pass
        finally:
            self._syncing_calendars = False

    def _on_aux_calendar_clicked(self, date: QDate) -> None:
        if self._syncing_calendars:
            return
        self.calendar.setSelectedDate(date)
        self._on_date_clicked(date)

    def _on_aux_calendar_navigate(self, year: int, month: int, offset: int) -> None:
        if self._syncing_calendars:
            return
        base = QDate(year, month, 1)
        target = base.addMonths(1 if offset < 0 else -1)
        self._syncing_calendars = True
        try:
            self.calendar.setCurrentPage(target.year(), target.month())
        finally:
            self._syncing_calendars = False

    def _populate_tree(self) -> None:
        """Build a tree rooted at Journal with year/month/day nodes."""
        had_tree = self.journal_tree.topLevelItemCount() > 0
        expanded_paths = self._capture_expanded_paths()
        selected_path = self._capture_selected_path()

        self.journal_tree.clear()
        root_item = QTreeWidgetItem(["Journal"])
        root_item.setData(0, Qt.UserRole, None)
        root_item.setData(0, PATH_ROLE, "Journal")
        root_item.setExpanded("Journal" in expanded_paths or not had_tree)
        self.journal_tree.addTopLevelItem(root_item)

        if not self.vault_root:
            return

        journal_path = Path(self.vault_root) / "Journal"
        if not journal_path.exists():
            return

        self._add_children(root_item, journal_path)

        if expanded_paths:
            self._restore_expanded_paths(root_item, expanded_paths)
        if selected_path:
            self._restore_selection(selected_path)
        self._update_day_listing(self.calendar.selectedDate())
        self._update_insights_from_calendar()

    def _update_calendar_dates(self, year: Optional[int] = None, month: Optional[int] = None) -> None:
        """Refresh per-day calendar formatting for the visible month."""
        self._apply_multi_selection_formats()

    def _apply_multi_selection_formats(self) -> None:
        """Highlight all currently multi-selected dates."""
        # Update the delegate
        self.calendar_delegate.multi_selected_dates = self.multi_selected_dates.copy()

        text_color = self._calendar_selected_text
        journal_format = journal_day_text_format(self.calendar)
        
        def apply_for_calendar(cal: QCalendarWidget, *, allow_selection: bool) -> None:
            year = cal.yearShown()
            month = cal.monthShown()
            base = QDate(year, month, 1)
            if not base.isValid():
                return
            for month_offset in [-1, 0, 1]:
                check_date = base.addMonths(month_offset)
                check_year = check_date.year()
                check_month = check_date.month()
                journal_days = journal_day_file_days(self.vault_root, check_year, check_month)
                days_in_month = check_date.daysInMonth()
                for day in range(1, days_in_month + 1):
                    day_date = QDate(check_year, check_month, day)
                    fmt = QTextCharFormat()
                    if day in journal_days:
                        fmt.merge(journal_format)
                    if allow_selection:
                        today = QDate.currentDate()
                        if today.isValid() and day_date == today and today not in self.multi_selected_dates:
                            fmt.setFontWeight(max(fmt.fontWeight(), QFont.Bold))
                            fmt.setForeground(text_color)
                            fmt.setUnderlineStyle(QTextCharFormat.SingleUnderline)
                            fmt.setUnderlineColor(text_color)
                    cal.setDateTextFormat(day_date, fmt)

        apply_for_calendar(self.calendar, allow_selection=True)
        apply_for_calendar(self.prev_calendar, allow_selection=False)
        apply_for_calendar(self.next_calendar, allow_selection=False)
        
        # Force repaint
        if self.calendar_view and Shiboken.isValid(self.calendar_view):
            if self.calendar_view.viewport():
                self.calendar_view.viewport().update()
            self.calendar_view.viewport().update(self.calendar_view.viewport().rect())
        self.calendar.update()

    def _attach_calendar_view(self) -> None:
        """Find and attach to the internal calendar view for mouse tracking."""
        if self.calendar_view and Shiboken.isValid(self.calendar_view):
            try:
                self.calendar_view.removeEventFilter(self)
            except Exception:
                pass
            if self.calendar_view.viewport():
                self.calendar_view.viewport().removeEventFilter(self)

        view = (
            self.calendar.findChild(QTableView, "qt_calendar_calendarview")
            or next(iter(self.calendar.findChildren(QTableView)), None)
        )
        self.calendar_view = view
        if self.calendar_view and Shiboken.isValid(self.calendar_view) and self.calendar_view.viewport():
            self.calendar_view.setSelectionMode(QAbstractItemView.NoSelection)
            self.calendar_view.setFocusPolicy(Qt.StrongFocus)
            self.calendar.setFocusProxy(self.calendar_view)
            self.calendar_view.installEventFilter(self)
            self.calendar_view.viewport().installEventFilter(self)
            self.calendar_view.viewport().setMouseTracking(True)
            # Install the custom delegate for multi-selection highlighting
            self.calendar_view.setItemDelegate(self.calendar_delegate)

    def _on_tree_activated(self, item: QTreeWidgetItem, column: int | None = None) -> None:  # noqa: ARG002
        """Sync calendar to the activated tree item and open pages."""
        date_value = item.data(0, Qt.UserRole)
        path_value = item.data(0, PATH_ROLE)

        if isinstance(date_value, QDate):
            self.calendar.setSelectedDate(date_value)
            self._update_calendar_dates(date_value.year(), date_value.month())
            # Only trigger journal-date open for day-level nodes (directories), not child pages
            path_obj = Path(self.vault_root) / str(path_value).lstrip("/") if path_value and self.vault_root else None
            if not path_obj or path_obj.is_dir():
                self.dateActivated.emit(date_value.year(), date_value.month(), date_value.day())

        if path_value and self.vault_root:
            page_path = Path(self.vault_root) / str(path_value).lstrip("/")
            # For folder nodes, prefer the matching .md inside that folder if it exists
            if page_path.is_dir():
                candidate_md = page_path / f"{page_path.name}{PAGE_SUFFIX}"
                candidate_txt = page_path / f"{page_path.name}{LEGACY_SUFFIX}"
                if candidate_md.exists():
                    page_path = candidate_md
                elif candidate_txt.exists():
                    page_path = candidate_txt
            if page_path.is_file():
                rel_path = "/" + page_path.relative_to(self.vault_root).as_posix()
                self.pageActivated.emit(rel_path)

    def _expand_to_date(self, date: QDate) -> None:
        """Expand and select the tree path for the given date."""
        if not self._journal_tree_enabled:
            return
        target_year = f"{date.year()}"
        target_month = f"{date.month():02d}"
        target_day = f"{date.day():02d}"

        root = self.journal_tree.topLevelItem(0)
        if not root:
            return

        year_item = self._find_child_by_text(root, target_year)
        if not year_item:
            return
        self.journal_tree.expandItem(year_item)

        month_item = self._find_child_by_text(year_item, target_month)
        if not month_item:
            return
        self.journal_tree.expandItem(month_item)

        day_item = self._find_child_by_text(month_item, target_day)
        if not day_item:
            return

        self.journal_tree.setCurrentItem(day_item)
        self.journal_tree.scrollToItem(day_item)
        self._update_day_listing(date)
        self._update_insights_for_selection()

    def _find_child_by_text(self, parent: QTreeWidgetItem, text: str) -> Optional[QTreeWidgetItem]:
        for i in range(parent.childCount()):
            child = parent.child(i)
            if child and child.text(0) == text:
                return child
        return None

    def _select_subpage_item(self, year: int, month: int, day: int, sub_name: str, rel_path: Optional[str] = None) -> None:
        """Select a subpage row in the day listing if present."""
        if not self._journal_tree_enabled:
            return
        for i in range(self.journal_tree.topLevelItemCount()):
            top = self.journal_tree.topLevelItem(i)
            if not top:
                continue
            if top.data(0, Qt.UserRole) and isinstance(top.data(0, Qt.UserRole), QDate):
                if top.data(0, Qt.UserRole) == QDate(year, month, day):
                    for j in range(top.childCount()):
                        child = top.child(j)
                        if not child:
                            continue
                        child_path = child.data(0, PATH_ROLE) or ""
                        label_match = child.text(0).endswith(sub_name)
                        path_match = rel_path and str(rel_path).endswith(child_path)
                        if label_match or path_match:
                            self.journal_tree.setCurrentItem(child)
                            self.journal_tree.scrollToItem(child)
                            return

    def keyPressEvent(self, event):  # type: ignore[override]
        """Allow arrow keys and vi-style nav to move within the journal tree."""
        key_map = {
            Qt.Key_H: Qt.Key_Left,
            Qt.Key_L: Qt.Key_Right,
            Qt.Key_J: Qt.Key_Down,
            Qt.Key_K: Qt.Key_Up,
        }
        target_key = key_map.get(event.key(), event.key())
        if event.key() in (Qt.Key_H, Qt.Key_J, Qt.Key_K, Qt.Key_L) and not self._is_vi_mode():
            super().keyPressEvent(event)
            return
        if target_key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down) and self.hasFocus():
            target = self.journal_tree if self._journal_tree_enabled else self.calendar
            target.setFocus(Qt.OtherFocusReason)
            forwarded = QKeyEvent(event.type(), target_key, event.modifiers())
            QApplication.sendEvent(target, forwarded)
            event.accept()
            return
        super().keyPressEvent(event)

    def _is_vi_mode(self) -> bool:
        """Check if vi mode is enabled in the parent main window."""
        parent = self.parent()
        while parent:
            if hasattr(parent, "_vi_enabled"):
                return bool(parent._vi_enabled)
            parent = parent.parent()
        return bool(config.load_vi_mode_enabled())

    def _reset_month_swipe(self):
        self._month_swipe_x = 0.0
        self._month_swipe_y = 0.0
        self._month_swipe_axis = None
        self._month_swipe_triggered = False
        self._month_swipe_last_at = None

    def _handle_month_swipe(self, event):
        if event.modifiers() & ~Qt.KeypadModifier:
            return False
        pixels, angles = event.pixelDelta(), event.angleDelta()
        phase = event.phase()
        if pixels.isNull() and not angles.x() and not _is_precision_scroll(event):
            return False  # Leave traditional vertical mouse-wheel ticks to Qt.
        now = time.monotonic()
        if phase == Qt.ScrollBegin or (
            phase == Qt.NoScrollPhase and (
                self._month_swipe_last_at is None or now - self._month_swipe_last_at > .25
            )
        ):
            self._reset_month_swipe()
        self._month_swipe_last_at = now
        if phase == Qt.ScrollEnd:
            self._reset_month_swipe()
        elif phase != Qt.ScrollMomentum:
            # Qt deltas already follow the user's system scrolling direction.
            self._month_swipe_x += pixels.x() if not pixels.isNull() else angles.x() / 2.0
            self._month_swipe_y += pixels.y() if not pixels.isNull() else angles.y() / 2.0
            x, y = abs(self._month_swipe_x), abs(self._month_swipe_y)
            if self._month_swipe_axis is None:
                if x >= 8 and x > y * 1.25:
                    self._month_swipe_axis = "horizontal"
                elif y >= 8 and y > x * 1.25:
                    self._month_swipe_axis = "vertical"
            if (self._month_swipe_axis == "horizontal" and x >= 60
                    and not self._month_swipe_triggered):
                self._month_swipe_triggered = True
                if self._month_swipe_x < 0:
                    self.calendar.showNextMonth()
                else:
                    self.calendar.showPreviousMonth()
        event.accept()
        return True

    def eventFilter(self, obj, event):  # type: ignore[override]
        if event.type() in (QEvent.Resize, QEvent.Show):
            if obj is getattr(self, "calendar_row", None):
                self._single_shot_ui(0, self._update_calendar_layout)
            if obj in getattr(self, "_keyboard_focus_borders", {}):
                self._single_shot_ui(0, self._update_keyboard_focus_borders)
        navigation_widgets = tuple(getattr(self, name, None) for name in (
            "calendar", "calendar_view", "headings_list", "subpage_list", "tasks_due_list", "activity_view"))
        if obj in navigation_widgets and event.type() in (QEvent.KeyPress, QEvent.ShortcutOverride):
            mods = event.modifiers() & ~Qt.KeypadModifier
            tab = event.key() in (Qt.Key_Tab, Qt.Key_Backtab) and mods in (Qt.NoModifier, Qt.ShiftModifier)
            if tab:
                if event.type() == QEvent.KeyPress:
                    self._cycle_keyboard_area(obj, event.key() != Qt.Key_Backtab and mods != Qt.ShiftModifier)
                event.accept()
                return True
            if (event.type() == QEvent.ShortcutOverride and mods in (Qt.NoModifier, Qt.ShiftModifier)
                    and (event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down)
                         or (self._is_vi_mode() and event.key() in (Qt.Key_H, Qt.Key_J, Qt.Key_K, Qt.Key_L)))):
                event.accept()
                return True
            if (event.type() == QEvent.KeyPress and mods == Qt.NoModifier and self._is_vi_mode()
                    and obj in (self.tasks_due_list, getattr(self, "activity_view", None))):
                arrows = {Qt.Key_H: Qt.Key_Left, Qt.Key_L: Qt.Key_Right}
                if obj is getattr(self, "activity_view", None):
                    arrows.update({Qt.Key_J: Qt.Key_Down, Qt.Key_K: Qt.Key_Up})
                if event.key() in arrows:
                    QApplication.sendEvent(obj, QKeyEvent(QEvent.KeyPress, arrows[event.key()], Qt.NoModifier))
                    event.accept()
                    return True
        task_list = getattr(self, "tasks_due_list", None)
        task_viewport = task_list.viewport() if task_list else None
        if obj in (task_list, task_viewport) and event.type() == QEvent.KeyPress:
            mods = event.modifiers() & ~Qt.KeypadModifier
            if self._handle_task_command_key(event):
                return True
            if event.text() == "?":
                self._show_task_shortcuts()
                return True
            if event.text() in ("/", "@") and not (mods & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)):
                self._open_task_tag_filter()
                return True
            if mods == Qt.NoModifier and self._handle_task_nav_key(event):
                return True
            if event.key() == Qt.Key_Escape and self._clear_multi_day_filter_selection():
                event.accept()
                return True
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                current = self.tasks_due_list.currentItem()
                if current and current.data(0, PATH_ROLE):
                    keep_panel = mods == Qt.ShiftModifier
                    if keep_panel:
                        self._mark_activation_source("keyboard_keep_panel")
                    else:
                        self._mark_activation_source("keyboard")
                    self._open_task_item(current)
                    event.accept()
                    return True
        if obj in (getattr(self, "headings_list", None), getattr(self, "subpage_list", None)) and event.type() == QEvent.KeyPress:
            list_widget = obj
            mods = event.modifiers() & ~Qt.KeypadModifier
            if event.key() == Qt.Key_Escape:
                cleared = self._clear_multi_day_filter_selection()
                if self.focus_calendar_input():
                    event.accept()
                    return True
                if cleared:
                    event.accept()
                    return True
            if event.key() in (Qt.Key_Return, Qt.Key_Enter):
                current = list_widget.currentItem() if list_widget else None
                if current and current.data(PATH_ROLE):
                    if mods == Qt.ShiftModifier:
                        self._mark_activation_source("keyboard_keep_panel")
                    else:
                        self._mark_activation_source("keyboard")
                    self._open_insight_link(current)
                    event.accept()
                    return True
            key_map = {
                Qt.Key_Left: ("column", -1),
                Qt.Key_Right: ("column", 1),
                Qt.Key_Up: ("row", -1),
                Qt.Key_Down: ("row", 1),
            }
            if self._is_vi_mode() and not event.modifiers():
                key_map.update(
                    {
                        Qt.Key_H: ("column", -1),
                        Qt.Key_L: ("column", 1),
                        Qt.Key_K: ("row", -1),
                        Qt.Key_J: ("row", 1),
                    }
                )
            if event.key() in key_map:
                kind, value = key_map[event.key()]
                handled = False
                if kind == "column":
                    handled = self._switch_insight_column(list_widget, value)
                else:
                    handled = self._move_insight_row(list_widget, value)
                if handled:
                    event.accept()
                    return True
        # Handle calendar widget and its internal view consistently.
        if obj in (
            self.calendar,
            self.calendar_view,
            self.calendar_view.viewport() if self.calendar_view and Shiboken.isValid(self.calendar_view) and self.calendar_view.viewport() else None,
        ):
            if event.type() == QEvent.Wheel and self._handle_month_swipe(event):
                return True
            if event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter):
                mods = event.modifiers() & ~Qt.KeypadModifier
                selected = self.calendar.selectedDate()
                if selected and selected.isValid():
                    if mods == Qt.ShiftModifier:
                        self._mark_activation_source("keyboard_keep_panel")
                    else:
                        self._mark_activation_source("keyboard")
                    self.dateActivated.emit(selected.year(), selected.month(), selected.day())
                    event.accept()
                    return True
            if event.type() == QEvent.KeyPress:
                if event.key() == Qt.Key_Slash and not event.modifiers():
                    if self.focus_insight_area():
                        event.accept()
                        return True
                if event.key() == Qt.Key_Escape and self._clear_multi_day_filter_selection():
                    event.accept()
                    return True
                if event.key() == Qt.Key_T and not event.modifiers():
                    self._jump_calendar_to_today()
                    event.accept()
                    return True
                offsets = {
                    Qt.Key_Left: -1,
                    Qt.Key_Right: 1,
                    Qt.Key_Up: -7,
                    Qt.Key_Down: 7,
                }
                modifiers = event.modifiers()
                if self._is_vi_mode() and not (modifiers & ~(Qt.ShiftModifier)):
                    offsets.update(
                        {
                            Qt.Key_H: -1,
                            Qt.Key_L: 1,
                            Qt.Key_K: -7,
                            Qt.Key_J: 7,
                        }
                    )
                if event.key() in offsets:
                    self._move_calendar_selection(
                        offsets[event.key()],
                        extend_range=bool(modifiers & Qt.ShiftModifier),
                    )
                    event.accept()
                    return True
            if obj is self.calendar and event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                if event.modifiers() & Qt.ShiftModifier:
                    self._pending_shift_click = True
                else:
                    self._pending_shift_click = False
        
        if (
            self.calendar_view
            and Shiboken.isValid(self.calendar_view)
            and self.calendar_view.viewport()
            and obj is self.calendar_view.viewport()
        ):
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                date = self._date_from_pos(event.pos())
                if date.isValid():
                    is_shift = bool(event.modifiers() & Qt.ShiftModifier)
                    if is_shift:
                        # Shift+Click: select range from anchor to this date
                        anchor = self._selection_anchor if self._selection_anchor and self._selection_anchor.isValid() else date
                        self._set_range_selection(anchor, date)
                    else:
                        # Regular click: select only this date (clear previous selection)
                        self._set_single_selection(date)
                    
                    self.calendar.setSelectedDate(date)
                    self._suppress_next_click = True
                    if not is_shift:
                        self.dateActivated.emit(date.year(), date.month(), date.day())
                    self._schedule_selection_detail_refresh(date)
                    return True
            # Double-click: open/create day's page and remove any multi-day filter
            if event.type() == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
                date = self._date_from_pos(event.pos())
                if date.isValid():
                    # Clear multi-selection filter and select this date
                    try:
                        self._set_single_selection(date)
                        self.calendar.setSelectedDate(date)
                        if hasattr(self, "filter_btn"):
                            self.filter_btn.setVisible(False)
                        self._schedule_selection_detail_refresh(date)
                    except Exception:
                        pass
                    # Ensure day page exists and open it
                    try:
                        rel = self._ensure_day_page_exists(date)
                        if rel:
                            self.pageActivated.emit(rel)
                    except Exception:
                        pass
                    return True
        return super().eventFilter(obj, event)

    def _date_from_pos(self, pos) -> QDate:
        if not self.calendar_view or not Shiboken.isValid(self.calendar_view):
            return QDate()
        idx = self.calendar_view.indexAt(pos)
        if not idx.isValid():
            return QDate()
        return self.calendar_delegate._date_for_index(idx)

    def _resolve_day_from_index(self, row: int, col: int, day: int) -> QDate:
        """Best-effort mapping from table index to a real date."""
        year = self.calendar.yearShown()
        month = self.calendar.monthShown()
        # Heuristic: top rows with large day numbers belong to previous month,
        # bottom rows with small day numbers belong to next month.
        if row == 0 and day > 7:
            month -= 1
            if month == 0:
                month = 12
                year -= 1
        elif row >= 4 and day <= 14:
            month += 1
            if month == 13:
                month = 1
                year += 1
        date = QDate(year, month, day)
        if date.isValid():
            return date
        return QDate()

    def _capture_expanded_paths(self) -> set[str]:
        """Remember which nodes are expanded so refreshes don't collapse them."""
        paths: set[str] = set()

        def _walk(item: QTreeWidgetItem) -> None:
            path = item.data(0, PATH_ROLE)
            if path and item.isExpanded():
                paths.add(path)
            for i in range(item.childCount()):
                child = item.child(i)
                if child:
                    _walk(child)

        root = self.journal_tree.invisibleRootItem()
        for i in range(root.childCount()):
            child = root.child(i)
            if child:
                _walk(child)
        return paths

    def _capture_selected_path(self) -> Optional[str]:
        current = self.journal_tree.currentItem()
        if not current:
            return None
        return current.data(0, PATH_ROLE)

    def _update_day_listing(self, date: QDate) -> None:
        """Render the selected day's page and its subpages as children of the day item."""
        if not self._journal_tree_enabled:
            return
        if not self.vault_root:
            return
        day_item = self._find_item_by_path(f"Journal/{date.year():04d}/{date.month():02d}/{date.day():02d}")
        if not day_item:
            return
        day_item.takeChildren()
        base_dir = Path(self.vault_root) / "Journal" / f"{date.year():04d}" / f"{date.month():02d}" / f"{date.day():02d}"
        if not base_dir.exists():
            return
        subpages = self._list_day_subpages(base_dir)
        # Main day page first: create a main node and group headings under it
        main_path = f"/Journal/{date.year():04d}/{date.month():02d}/{date.day():02d}/{date.day():02d}{PAGE_SUFFIX}"
        main = QTreeWidgetItem([f"{date.year():04d}-{date.month():02d}-{date.day():02d} (day)"])
        main.setData(0, Qt.UserRole, date)
        main.setData(0, PATH_ROLE, main_path)
        day_item.addChild(main)

        # Parse headings from the main day page (preserve order)
        heading_texts: list[str] = []
        try:
            main_file = Path(self.vault_root) / main_path.lstrip("/")
            if main_file.exists():
                text = main_file.read_text(encoding="utf-8", errors="ignore")
                heading_texts = self._parse_headings_from_text(text)
        except Exception:
            heading_texts = []

        # Create heading nodes under the main node
        heading_nodes: dict[str, QTreeWidgetItem] = {}
        for h in heading_texts:
            hn = QTreeWidgetItem([h])
            hn.setData(0, Qt.UserRole, date)
            hn.setData(0, PATH_ROLE, None)
            main.addChild(hn)
            heading_nodes[h.lower()] = hn

        # 'Other' bucket for subpages that don't map to a heading
        other_node = QTreeWidgetItem(["Other"])
        other_node.setData(0, Qt.UserRole, date)
        other_node.setData(0, PATH_ROLE, None)
        main.addChild(other_node)

        # Add subpages and attempt to associate them with headings by searching content
        for label, rel_path in subpages:
            child_label = Path(rel_path).stem
            child_item = QTreeWidgetItem([child_label])
            child_item.setData(0, Qt.UserRole, date)
            child_item.setData(0, PATH_ROLE, rel_path)

            # Try to read subpage and find a heading match
            placed = False
            try:
                target = Path(self.vault_root) / rel_path.lstrip("/")
                if target.exists():
                    sub_text = target.read_text(encoding="utf-8", errors="ignore")
                    sub_headings = self._parse_headings_from_text(sub_text)
                    # If any heading in subpage matches a main heading, attach there
                    for sh in sub_headings:
                        key = sh.strip().lower()
                        if key in heading_nodes:
                            heading_nodes[key].addChild(child_item)
                            placed = True
                            break
                    # Otherwise, try searching page content for main heading tokens
                    if not placed and heading_texts:
                        txt_low = sub_text.lower()
                        for h in heading_texts:
                            if h.lower() in txt_low:
                                heading_nodes[h.lower()].addChild(child_item)
                                placed = True
                                break
            except Exception:
                placed = False

            if not placed:
                other_node.addChild(child_item)

        day_item.setExpanded(True)

    def _list_day_subpages(self, base_dir: Path) -> list[tuple[str, str]]:
        """Return (label, rel_path) for subpages under a journal day (recursive)."""

        entries: list[tuple[str, str]] = []

        def add_from_dir(directory: Path, prefix: str = "") -> None:
            try:
                children = sorted(directory.iterdir())
            except OSError:
                return
            for entry in children:
                if entry.is_dir():
                    add_from_dir(entry, f"{prefix}{entry.name}/")
                elif entry.is_file() and entry.suffix.lower() in PAGE_SUFFIXES:
                    if entry.suffix.lower() == LEGACY_SUFFIX and entry.with_suffix(PAGE_SUFFIX).exists():
                        continue
                    # Skip the root day's own file; everything else is a subpage
                    if directory == base_dir and entry.stem == base_dir.name:
                        continue
                    label = f"{prefix}{entry.stem}".rstrip("/")
                    rel = "/" + entry.relative_to(self.vault_root).as_posix()
                    entries.append((label, rel))

        add_from_dir(base_dir)
        return entries

    def _update_insights_from_calendar(self) -> None:
        self._update_insights_for_selection()

    def _update_insights_for_selection(self, current_path: Optional[str] = None) -> None:
        """Update insights based on the current multi-selection."""
        dates_for_tasks = self._selected_dates_for_tasks()
        # Update the due-tasks list first so insight counts reflect the visible rows
        self._update_due_tasks(dates_for_tasks)
        if self._ai_enabled:
            self._update_ai_summary_for_selection(dates_for_tasks)
        if self.multi_selected_dates:
            dates = sorted(self.multi_selected_dates, key=lambda d: d.toJulianDay())
            if len(dates) == 1:
                self._update_insights(dates[0], current_path)
            else:
                # For multi-day selection, show only subpages and hide headings
                try:
                    self.headings_list.setVisible(False)
                    if getattr(self, "_headings_col", None):
                        self._headings_col.setVisible(False)
                    if getattr(self, "_headings_label", None):
                        self._headings_label.setVisible(False)
                except Exception:
                    pass
                self._update_insights_multi(dates, current_path)
        else:
            date = self.calendar.selectedDate()
            self._update_insights(date, current_path)

    def _update_insights_multi(self, dates: list[QDate], current_path: Optional[str] = None) -> None:
        self.open_journal_button.setEnabled(False)
        self.subpage_list.set_empty_text("No journal pages for this selection.")
        if not self.vault_root:
            self.insight_title.setText("No date selected")
            self.insight_counts.setText("")
            self._set_insight_tags([])
            self.subpage_list.clear()
            try:
                self.headings_list.clear()
            except Exception:
                pass
            return
        tags: list[str] = []
        total_files: list[Path] = []
        self.subpage_list.clear()
        try:
            self.headings_list.clear()
        except Exception:
            pass
        self.recent_list.clear()
        for date in dates:
            base_dir = Path(self.vault_root) / "Journal" / f"{date.year():04d}" / f"{date.month():02d}" / f"{date.day():02d}"
            date_label = date.toString("yyyy-MM-dd")
            weekday_label = date.toString("dddd")
            if not base_dir.exists():
                continue

            day_page = base_dir / f"{base_dir.name}{PAGE_SUFFIX}"
            day_rel: Optional[str] = None
            if day_page.exists():
                try:
                    day_rel = "/" + day_page.relative_to(self.vault_root).as_posix()
                except Exception:
                    day_rel = None

            # Group multi-day subpages under a day header (clickable to day page when present).
            header_item = QListWidgetItem(f"{date_label} ({weekday_label})")
            header_item.setData(PATH_ROLE, day_rel)
            header_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            try:
                header_font = header_item.font()
                header_font.setBold(True)
                header_item.setFont(header_font)
            except Exception:
                pass
            self.subpage_list.addItem(header_item)

            if day_page.exists():
                total_files.append(day_page)
            subpages = self._list_day_subpages(base_dir)
            for label, rel in subpages:
                target = Path(self.vault_root) / rel.lstrip("/")
                if target.exists():
                    total_files.append(target)
                # Show only the page name for subpage entries
                try:
                    short = Path(rel).stem
                except Exception:
                    short = label
                self._add_insight_item(f"   {short}", rel)
        for file in total_files:
            try:
                text = file.read_text(encoding="utf-8")
            except Exception:
                continue
            tags.extend(indexer._extract_page_tags(text))
        unique_tags = sorted(set(tags))
        entries_count = len(total_files)
        self.insight_title.setText(f"Selected {len(dates)} days")
        # Show the filtered indicator so user can clear the multi-day filter
        try:
            self.filter_btn.setVisible(True)
        except Exception:
            pass
        self._set_insight_counts(entries_count)
        self._set_insight_tags(unique_tags)
        # Populate recently edited for selected dates
        self._populate_recent_modified(dates, current_path=current_path, expand_single=False)
        if current_path:
            for idx in range(self.subpage_list.count()):
                it = self.subpage_list.item(idx)
                if it and current_path.endswith(str(it.data(PATH_ROLE))):
                    self.subpage_list.setCurrentItem(it)
                    break

    def _add_insight_item(self, label: str, rel_path: str) -> None:
        item = QListWidgetItem(label)
        item.setData(PATH_ROLE, rel_path)
        # Tooltip shows full label; item text should remain single-line in the UI
        try:
            item.setToolTip(label)
        except Exception:
            pass
        self.subpage_list.addItem(item)

    def _clear_due_tasks(self, message: Optional[str] = None) -> None:
        self._configure_task_columns()
        self.tasks_due_list.clear()
        self._due_task_count = 0
        self._task_render_signature = None
        self._update_task_summary([])
        if message:
            row = QTreeWidgetItem([""] * self.tasks_due_list.columnCount())
            row.setText(0, message)
            row.setFirstColumnSpanned(True)
            row.setFlags(Qt.NoItemFlags)
            self.tasks_due_list.addTopLevelItem(row)

    def _add_task_section(self, title: str) -> QTreeWidgetItem:
        row = QTreeWidgetItem([""] * self.tasks_due_list.columnCount())
        row.setText(0, title)
        row.setFirstColumnSpanned(True)
        row.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        font = row.font(0)
        font.setBold(True)
        row.setFont(0, font)
        header_bg = theme_color("calendar_panel.task_section.bg", "#30475e")
        header_fg = theme_color("calendar_panel.task_section.text", "#FFFFFF")
        for col in range(self.tasks_due_list.columnCount()):
            row.setBackground(col, header_bg)
            row.setForeground(col, header_fg)
        self.tasks_due_list.addTopLevelItem(row)
        row.setExpanded(True)
        return row

    def _add_task_row(self, task: dict, *, parent: Optional[QTreeWidgetItem] = None,
                      row: Optional[QTreeWidgetItem] = None) -> None:
        path = str(task.get("path") or "")
        if not path.startswith("/"):
            path = "/" + path.lstrip("/")
        line = task.get("line") or 1
        due_idx = 2
        start_idx = 3 if self._show_task_start_column else None
        path_idx = 3 if (not self._show_task_start_column and self._show_task_page_column) else 4
        start_value = (task.get("starts") or task.get("start") or "").strip()
        priority_txt, is_overdue = self._priority_time_label(task)
        row_values = [""] * self.tasks_due_list.columnCount()
        row_values[0] = priority_txt
        try:
            task_level = max(0, int(task.get("level") or 0))
        except Exception:
            task_level = 0
        task_text = task.get("text") or "(task)"
        if task_level:
            task_text = ("  " * task_level) + task_text
        row_values[1] = task_text
        row_values[due_idx] = task.get("due") or ""
        if self._show_task_start_column and start_idx is not None:
            row_values[start_idx] = start_value
        if self._show_task_page_column:
            row_values[path_idx] = path_to_colon(path)
        updating = row is not None
        if row is None:
            row = QTreeWidgetItem(row_values)
        else:
            for col, text in enumerate(row_values):
                row.setText(col, text)
                row.setBackground(col, QBrush())
                row.setForeground(col, QBrush())
                row.setFont(col, self.tasks_due_list.font())
            row.setToolTip(1, "")
        row.setData(0, Qt.UserRole, task)
        row.setData(0, PATH_ROLE, path)
        row.setData(0, LINE_ROLE, line)
        for col in range(self.tasks_due_list.columnCount()):
            font = row.font(col)
            font.setStrikeOut(task.get("status") == "done")
            row.setFont(col, font)
        tooltip_parts = []
        if due_str := (task.get("due") or "").strip():
            tooltip_parts.append(f"Due: {due_str}")
        if start_str := start_value:
            tooltip_parts.append(f"Start: {start_str}")
        if tooltip_parts:
            row.setToolTip(1, " • ".join(tooltip_parts))
        pri_brush = self._priority_brush(int(task.get("priority") or 0))
        if pri_brush:
            if pri_brush.get("bg"):
                row.setBackground(0, pri_brush["bg"])
            if pri_brush.get("fg"):
                row.setForeground(0, pri_brush["fg"])
        if is_overdue:
            font = row.font(0)
            font.setUnderline(True)
            row.setFont(0, font)
        due_colors = self._due_colors(task.get("due") or "")
        if due_colors:
            fg, bg = due_colors
            row.setForeground(0, fg)
            row.setBackground(0, bg)
            row.setForeground(due_idx, fg)
            row.setBackground(due_idx, bg)
        if updating:
            return
        if parent:
            parent.addChild(row)
        else:
            self.tasks_due_list.addTopLevelItem(row)

    @staticmethod
    def _pretty_date_label(qdate: QDate) -> str:
        """Return a friendly date string like 'Wed Jan 7th 2025'."""
        if not qdate.isValid():
            return ""
        day = qdate.day()
        suffix = "th"
        if day % 10 == 1 and day != 11:
            suffix = "st"
        elif day % 10 == 2 and day != 12:
            suffix = "nd"
        elif day % 10 == 3 and day != 13:
            suffix = "rd"
        return f"{qdate.toString('ddd')} {qdate.toString('MMM')} {day}{suffix} {qdate.year()}"

    @staticmethod
    def _activity_range_label(dates: list[QDate]) -> str:
        valid = [d for d in dates if d and d.isValid()]
        if not valid:
            return "selected range"
        start = min(valid, key=lambda d: d.toJulianDay())
        end = max(valid, key=lambda d: d.toJulianDay())
        if start == end:
            return start.toString("yyyy-MM-dd")
        return f"{start.toString('yyyy-MM-dd')} to {end.toString('yyyy-MM-dd')}"

    def _render_activity_prompt(self, note: Optional[str] = None) -> None:
        label = self._activity_selection_label or "selected date/range"
        activity_label = self._activity_scope_label().lower()
        if getattr(self, "activity_info_label", None):
            self.activity_info_label.setText(
                f"Click Load to see {activity_label} on {label}. "
                "Links open pages in the editor."
            )
        message = note or "No activity loaded yet."
        if getattr(self, "activity_view", None):
            self.activity_view.setHtml(
                f"<p>{html.escape(message)}</p>"
                "<p><em>Click Load to fetch activity for the current date selection.</em></p>"
            )
        if getattr(self, "activity_copy_btn", None):
            self.activity_copy_btn.setEnabled(False)
        if getattr(self, "activity_print_btn", None):
            self.activity_print_btn.setEnabled(False)

    @staticmethod
    def _selection_key(dates: list[QDate]) -> tuple[int, ...]:
        return tuple(sorted(d.toJulianDay() for d in dates if d and d.isValid()))

    def _activity_scope_mode(self) -> str:
        combo = getattr(self, "activity_scope_combo", None)
        if combo is None:
            return "both"
        mode = str(combo.currentData() or "both").strip().lower()
        return mode if mode in {"both", "edited", "created"} else "both"

    def _activity_scope_label(self) -> str:
        mode = self._activity_scope_mode()
        if mode == "edited":
            return "edited pages"
        if mode == "created":
            return "created pages"
        return "edited and created pages"

    def _on_activity_filter_changed(self) -> None:
        self._recent_data_loaded = False
        self._activity_entries = []
        self._activity_last_markdown = ""
        self._update_insights_for_selection()

    @staticmethod
    def _format_activity_modified(value: str) -> tuple[str, str]:
        """Return (date_heading, friendly_time) for an ISO timestamp string."""
        if not value:
            return ("Unknown Date", "time unknown")
        try:
            dt_obj = datetime.fromisoformat(value)
        except Exception:
            return ("Unknown Date", "time unknown")
        if dt_obj.tzinfo is None:
            dt_obj = dt_obj.astimezone()
        local_dt = dt_obj.astimezone()
        day_heading = local_dt.strftime("%Y-%m-%d (%A)")
        tz = local_dt.strftime("%Z").strip()
        tm = local_dt.strftime("%I:%M%p").lstrip("0").lower()
        if tz:
            return (day_heading, f"{tm} {tz}")
        return (day_heading, tm)

    def _render_activity_results(self) -> None:
        if not getattr(self, "activity_view", None):
            return
        scope_label = self._activity_scope_label()
        if not self._activity_entries:
            self._activity_last_markdown = ""
            self.activity_view.setHtml(f"<p>No {html.escape(scope_label)} found for this selection.</p>")
            if getattr(self, "activity_copy_btn", None):
                self.activity_copy_btn.setEnabled(False)
            if getattr(self, "activity_print_btn", None):
                self.activity_print_btn.setEnabled(False)
            return

        html_sections: list[str] = []
        markdown_lines: list[str] = []
        grouped: dict[str, list[dict]] = {}
        for entry in self._activity_entries:
            day_heading, friendly_time = self._format_activity_modified(str(entry.get("event_time") or ""))
            grouped.setdefault(day_heading, []).append({**entry, "friendly_time": friendly_time})

        for day_heading, rows in grouped.items():
            html_items: list[str] = []
            markdown_lines.append(f"### {day_heading}")
            for row in rows:
                path = str(row.get("path") or "")
                label = str(row.get("label") or Path(path).stem or path)
                friendly_time = str(row.get("friendly_time") or "time unknown")
                event = str(row.get("event") or "updated").lower()
                event_label = "Created" if event == "created" else "Updated"
                safe_href = html.escape(path, quote=True)
                html_items.append(
                    f"<li><a href=\"{safe_href}\">{html.escape(label)}</a> "
                    f"<span style='opacity:0.75'>({event_label} {html.escape(friendly_time)})</span></li>"
                )
                colon = ensure_root_colon_link(path_to_colon(path) or path)
                markdown_lines.append(f"* [{colon}|{label}] ({event_label} {friendly_time})")
            markdown_lines.append("")
            html_sections.append(f"<p><strong>{html.escape(day_heading)}</strong></p><ul>{''.join(html_items)}</ul>")

        self._activity_last_markdown = "\n".join(markdown_lines).rstrip()
        heading = html.escape(self._activity_selection_label or "selected date/range")
        self.activity_view.setHtml(
            f"<p><strong>{html.escape(scope_label.title())} for {heading}</strong></p>"
            + "".join(html_sections)
        )
        if getattr(self, "activity_copy_btn", None):
            self.activity_copy_btn.setEnabled(True)
        if getattr(self, "activity_print_btn", None):
            self.activity_print_btn.setEnabled(True)

    def _copy_activity_markdown(self) -> None:
        if not self._activity_last_markdown:
            return
        clipboard = QApplication.clipboard()
        if not clipboard:
            return
        clipboard.setText(self._activity_last_markdown)

    def _print_activity_view(self) -> None:
        if not self._activity_last_markdown:
            return
        css = self._load_print_css()
        heading = html.escape(self._activity_selection_label or "selected date/range")
        scope_label = html.escape(self._activity_scope_label().title())
        items = []
        for line in self._activity_last_markdown.splitlines():
            items.append(f"<li>{self._linkify_task_text_html(line.lstrip('- ').strip())}</li>")
        html_doc = (
            "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>StillPoint Activity</title>"
            f"<style>{css}</style></head><body>"
            f"<h1>{scope_label} for {heading}</h1>"
            f"<ul>{''.join(items)}</ul>"
            "</body></html>"
        )
        try:
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".html")
            with tmp:
                tmp.write(html_doc.encode("utf-8"))
            open_path_in_system(tmp.name)
        except Exception:
            return

    def _on_activity_anchor_clicked(self, url: QUrl) -> None:
        if not url:
            return
        raw = bytes(url.toEncoded()).decode("utf-8", errors="ignore").strip()
        if not raw:
            return
        path = QUrl.fromPercentEncoding(raw.encode("utf-8")) if "%" in raw else raw
        if not path.startswith("/"):
            path = "/" + path.lstrip("/")
        self.pageActivated.emit(path)

    def _populate_recent_modified(self, dates: list[QDate], *, current_path: Optional[str], expand_single: bool) -> None:
        """Populate recent_list using the activity API."""
        self.recent_list.clear()
        selection_key = (self._activity_scope_mode(),) + self._selection_key(dates)
        if not self.vault_root or not dates:
            self._activity_selection_label = ""
            self._activity_selection_key = ()
            self._activity_entries = []
            self._recent_data_loaded = False
            self._render_activity_prompt("Open a vault and select a date to load activity.")
            return
        self._activity_selection_label = self._activity_range_label(dates)
        if selection_key != self._activity_selection_key:
            self._activity_selection_key = selection_key
            self._activity_entries = []
            self._recent_data_loaded = False
        # Store parameters for explicit loading action.
        self._recent_pending_params = (dates, current_path, expand_single)
        if not self._recent_data_loaded:
            self._render_activity_prompt()

    def _priority_brush(self, level: int) -> Optional[dict]:
        """Return background/foreground for priority level."""
        return priority_brush(level)

    def _contrast_text_color(self, bg: QColor) -> QColor:
        """Return a readable text color for the given background."""
        return contrast_text_color(bg)

    def _due_colors(self, due_str: str) -> Optional[tuple]:
        """Return (fg, bg) for due column with red/orange/yellow emphasis."""
        return due_colors_from_due_str(due_str, include_tomorrow=True)

    def _load_task_display_prefs(self) -> tuple[bool, bool]:
        show_start = config.load_show_task_start_date()
        show_page = config.load_show_task_page()
        return bool(show_start), bool(show_page)

    def _configure_task_columns(self, force: bool = False) -> None:
        show_start, show_page = self._load_task_display_prefs()
        if (
            not force
            and show_start == self._show_task_start_column
            and show_page == self._show_task_page_column
        ):
            return
        self._show_task_start_column = show_start
        self._show_task_page_column = show_page
        headers = ["!", "Task", "Due"]
        if show_start:
            headers.append("Start")
        if show_page:
            headers.append("Path")
        self.tasks_due_list.setColumnCount(len(headers))
        self.tasks_due_list.setHeaderLabels(headers)
        header = self.tasks_due_list.header()
        try:
            from PySide6.QtWidgets import QHeaderView
            header.setSectionResizeMode(0, QHeaderView.Interactive)
            header.setSectionResizeMode(1, QHeaderView.Stretch)
            if self._show_task_start_column:
                header.setSectionResizeMode(2, QHeaderView.Interactive)
                header.setSectionResizeMode(3, QHeaderView.Interactive)
                if self._show_task_page_column:
                    header.setSectionResizeMode(4, QHeaderView.Interactive)
            else:
                header.setSectionResizeMode(2, QHeaderView.Interactive)
                if self._show_task_page_column:
                    header.setSectionResizeMode(3, QHeaderView.Interactive)
        except Exception:
            pass
        self._ensure_task_column_widths()

    def _ensure_task_column_widths(self) -> None:
        header = self.tasks_due_list.header()
        try:
            if header.sectionSize(0) < 40:
                header.resizeSection(0, 70)
            if header.sectionSize(1) < 80:
                header.resizeSection(1, 260)
            if header.sectionSize(2) < 60:
                header.resizeSection(2, 90)
        except Exception:
            pass

    def _relative_day_label(self, target: Date, prefix: str = "") -> str:
        return relative_day_label(target, prefix=prefix)

    def _priority_time_label(self, task: dict) -> tuple[str, bool]:
        return priority_time_label(task)

    def _fetch_tasks_api(
        self,
        *,
        include_done: bool,
        include_ancestors: bool,
        actionable_only: bool,
    ) -> list[dict]:
        if self.http:
            cache_key = (
                bool(include_done),
                bool(include_ancestors),
                bool(actionable_only),
            )
            cached = self._api_task_cache.get(cache_key)
            now = time.monotonic()
            if cached and cached[0] == self._task_cache_generation and cache_key not in self._api_task_stale:
                return cached[1]
            if now < self._api_tasks_global_error_until:
                return cached[1] if cached and cached[0] == self._task_cache_generation else []
            if cache_key in self._api_task_inflight:
                return cached[1] if cached and cached[0] == self._task_cache_generation else []
            error_until = self._api_task_error_until.get(cache_key, 0.0)
            if now < error_until:
                return cached[1] if cached and cached[0] == self._task_cache_generation else []
            params = {
                "query": "",
                "include_done": include_done,
                "include_ancestors": include_ancestors,
                "actionable_only": actionable_only,
            }
            self._queue_task_fetch(cache_key, params)
            return cached[1] if cached and cached[0] == self._task_cache_generation else []
        return config.fetch_tasks(
            include_done=include_done,
            include_ancestors=include_ancestors,
            actionable_only=actionable_only,
        )

    def _queue_task_fetch(self, cache_key: tuple[bool, bool, bool], params: dict) -> None:
        if not self.http or cache_key in self._api_task_inflight:
            return
        self._api_task_inflight.add(cache_key)
        self._api_tasks_global_error_until = max(self._api_tasks_global_error_until, time.monotonic() + 0.4)
        client = self.http
        args = dict(params)
        generation = self._task_cache_generation
        results = self._api_task_result_queue

        def _worker() -> None:
            started = time.perf_counter()
            try:
                if log_enabled("tasks_calendar"):
                    print(
                        f"[CALENDAR] dispatch /api/tasks "
                        f"query={args.get('query', '')!r} "
                        f"include_done={args.get('include_done')} "
                        f"include_ancestors={args.get('include_ancestors')} "
                        f"actionable_only={args.get('actionable_only')} "
                        f"remote_mode={self._remote_mode}"
                    )
                resp = client.get("/api/tasks", params=args)
                resp.raise_for_status()
                payload = resp.json()
                items = payload.get("items", [])
                latency_ms = (time.perf_counter() - started) * 1000.0
                results.put(("ok", cache_key, (generation, items, latency_ms)))
            except Exception as exc:
                latency_ms = (time.perf_counter() - started) * 1000.0
                exc_name = exc.__class__.__name__.lower()
                error_text = str(exc)
                if "readtimeout" in exc_name:
                    error_text = (
                        "Client read timeout waiting for /api/tasks response "
                        "(request may not appear in server logs)"
                    )
                results.put(("error", cache_key, (error_text, latency_ms)))

        threading.Thread(target=_worker, daemon=True).start()

    def _drain_task_fetch_results(self) -> None:
        had_success = False
        while True:
            try:
                state, cache_key, payload = self._api_task_result_queue.get_nowait()
            except queue.Empty:
                break
            self._api_task_inflight.discard(cache_key)
            if state == "ok":
                generation = self._task_cache_generation
                items = []
                latency_ms = 0.0
                if isinstance(payload, tuple):
                    if len(payload) >= 1:
                        generation = payload[0]
                    if len(payload) >= 2 and isinstance(payload[1], list):
                        items = payload[1]
                    if len(payload) >= 3:
                        try:
                            latency_ms = float(payload[2])
                        except Exception:
                            latency_ms = 0.0
                if generation == self._task_cache_generation:
                    safe_items = items if isinstance(items, list) else []
                    self._api_task_cache[cache_key] = (self._task_cache_generation, safe_items)
                    self._api_task_stale.discard(cache_key)
                    if self._task_tag_dialog:
                        tags = {tag for task in safe_items for tag in normalized_tags(task.get("tags"))}
                        self._task_tag_dialog.add_available_tags(tags)
                self._api_task_error_until.pop(cache_key, None)
                self._api_tasks_global_error_until = 0.0
                if self._remote_mode:
                    self.remoteRequestObserved.emit("ok", latency_ms, "GET /api/tasks")
                had_success = True
                continue
            now = time.monotonic()
            self._api_task_error_until[cache_key] = now + 5.0
            self._api_tasks_global_error_until = max(self._api_tasks_global_error_until, now + 5.0)
            error_text = ""
            latency_ms = 0.0
            if isinstance(payload, tuple):
                if payload:
                    error_text = str(payload[0] or "")
                if len(payload) >= 2:
                    try:
                        latency_ms = float(payload[1])
                    except Exception:
                        latency_ms = 0.0
            else:
                error_text = str(payload or "")
            print(f"[CALENDAR] Failed to fetch tasks via API: {error_text}")
            if self._task_tag_dialog and not self._task_tag_dialog.tag_list.count():
                self._task_tag_dialog.empty_label.setText("Task tags unavailable. Close and retry.")
            if self._remote_mode:
                if "504" in error_text:
                    error_text = "Task endpoint timed out (HTTP 504)"
                self.remoteRequestObserved.emit("error", latency_ms, f"/api/tasks failed: {error_text}")
        if had_success:
            self.schedule_refresh(0)

    def set_remote_mode(self, remote_mode: bool) -> None:
        changed = self._remote_mode != bool(remote_mode)
        self._remote_mode = bool(remote_mode)
        if changed:
            self._last_refresh_signature = None

    @staticmethod
    def _parse_date(value: str) -> Optional[Date]:
        try:
            return Date.fromisoformat(value.strip())
        except Exception:
            return None

    def _update_due_tasks(self, dates: list[QDate]) -> None:
        """List tasks due on any of the selected dates."""
        if self._mutation_grace_active:
            return
        self._configure_task_columns()
        if not dates or not config.has_active_vault():
            self._clear_due_tasks("No due tasks for selection")
            return
        valid_dates = [d for d in dates if d and d.isValid()]
        if not valid_dates:
            self._clear_due_tasks("No due tasks for selection")
            return
        start_dt = min(valid_dates, key=lambda d: d.toJulianDay())
        end_dt = max(valid_dates, key=lambda d: d.toJulianDay())
        range_start = Date(start_dt.year(), start_dt.month(), start_dt.day())
        range_end = Date(end_dt.year(), end_dt.month(), end_dt.day())
        # If 'future' checkbox is enabled and a single date is selected,
        # extend the end of the range to the end of that month to show
        # future-starting tasks for the month.
        try:
            if getattr(self, "future_checkbox", None) and self.future_checkbox.isChecked() and len(valid_dates) == 1:
                y = range_start.year
                m = range_start.month
                last = calendar.monthrange(y, m)[1]
                range_end = Date(y, m, last)
        except Exception:
            pass
        try:
            tasks = self._fetch_tasks_api(include_done=False, include_ancestors=False, actionable_only=False)
        except Exception:
            tasks = []
        if log_enabled("tasks_calendar"):
            print(f"[CALENDAR] fetched tasks count={len(tasks)}")
        overdue_tasks: list[dict] = []
        due_tasks: list[dict] = []
        start_tasks: list[dict] = []
        unscheduled_tasks: list[dict] = []
        for task in tasks:
            if task.get("status") == "done":
                continue
            tags = normalized_tags(task.get("tags"))
            if (self._task_tags or self._task_untagged) and not (
                tags & self._task_tags or (self._task_untagged and not tags)
            ):
                continue
            path = task.get("path") or ""
            if not path:
                continue
            due_str = (task.get("due") or "").strip()
            start_str = (task.get("starts") or task.get("start") or "").strip()
            due_dt = self._parse_date(due_str)
            start_dt_val = self._parse_date(start_str)
            is_overdue = bool(due_dt and due_dt < range_start)
            is_due_in_range = bool(due_dt and range_start <= due_dt <= range_end)
            starts_in_range = bool(start_dt_val and range_start <= start_dt_val <= range_end)
            # Respect overdue checkbox: if unchecked, exclude all overdue items
            show_overdue = bool(getattr(self, "overdue_checkbox", True) and self.overdue_checkbox.isChecked())
            if is_overdue and not show_overdue:
                continue
            if is_overdue:
                overdue_tasks.append(task)
                continue
            if is_due_in_range:
                due_tasks.append(task)
                continue
            if starts_in_range:
                start_tasks.append(task)
                continue
            if not due_dt and not start_dt_val:
                unscheduled_tasks.append(task)
        position = self._capture_task_position()
        if not position["current"] and self._pending_task_position is not None:
            position = self._pending_task_position
        total_count = 0
        visible_tasks = []
        max_unscheduled = 50
        unscheduled_total = len(unscheduled_tasks)
        sort_key = lambda t: (
            t.get("due") or t.get("start") or t.get("starts") or "",
            t.get("path") or "",
            t.get("line") or 0,
        )
        if unscheduled_total > max_unscheduled:
            unscheduled_tasks = sorted(unscheduled_tasks, key=sort_key)[:max_unscheduled]
        section_defs = [
            ("Overdue", overdue_tasks),
            ("Due", due_tasks),
            ("Starts", start_tasks),
            (
                "Unscheduled"
                if unscheduled_total <= max_unscheduled
                else f"Unscheduled (showing {max_unscheduled} of {unscheduled_total})",
                unscheduled_tasks,
            ),
        ]
        if not any(section for _, section in section_defs):
            self._clear_due_tasks("No tasks for selection")
            if not self._api_task_inflight:
                self._pending_task_position = None
                self._advance_after_refresh = False
            return
        fields = ("path", "line", "text", "status", "priority", "due", "level")
        palette = self.tasks_due_list.palette()
        colors = tuple(palette.color(role).rgba() for role in (QPalette.Base, QPalette.Text, QPalette.Highlight))
        signature = (Date.today(), colors, self.tasks_due_list.font().toString(), self._vault_accent_color,
                     self._show_task_start_column, self._show_task_page_column,
                     tuple((title, tuple(tuple(task.get(field) for field in fields)
                                         + (task.get("starts") or task.get("start") or "",)
                                         for task in sorted(items, key=sort_key)))
                           for title, items in section_defs))
        if signature == self._task_render_signature:
            by_location = {(task.get("path"), task.get("line")): task
                           for _, items in section_defs for task in items}
            for item in self._task_items():
                old = item.data(0, Qt.UserRole) or {}
                task = by_location.get((old.get("path"), old.get("line")))
                if task is not None:
                    item.setData(0, Qt.UserRole, task)
            if self._advance_after_refresh:
                self._restore_task_position(position)
            self._pending_task_position = None
            return
        self._task_render_signature = signature
        self.tasks_due_list.clear()
        for title, items in section_defs:
            if not items:
                continue
            section_item = self._add_task_section(title)
            for task in sorted(items, key=sort_key):
                self._add_task_row(task, parent=section_item)
                visible_tasks.append(task)
                total_count += 1
        self._due_task_count = total_count
        self._update_task_summary(visible_tasks)
        self._restore_task_position(position)
        if self.tasks_due_list.hasFocus():
            self._ensure_task_current_item()
        self._pending_task_position = None
        if total_count:
            self._ensure_task_column_widths()
        if log_enabled("tasks_calendar"):
            print(
                f"[CALENDAR] sections overdue={len(overdue_tasks)} due={len(due_tasks)} "
                f"start={len(start_tasks)} unscheduled={len(unscheduled_tasks)} total={total_count}"
            )

    def _open_task_date_popup(self, pos) -> None:
        if self.tasks_due_list:
            item = self.tasks_due_list.itemAt(pos)
            if item and not item.isSelected():
                self.tasks_due_list.clearSelection()
                item.setSelected(True)
        targets = self._collect_task_date_targets()
        if not targets:
            return
        self._task_date_targets = targets
        if not self._task_date_dialog:
            self._task_date_dialog = QDialog(self, Qt.Popup)
            layout = QVBoxLayout(self._task_date_dialog)
            layout.setContentsMargins(8, 8, 8, 8)
            layout.setSpacing(6)

            calendars_row = QHBoxLayout()
            calendars_row.setContentsMargins(0, 0, 0, 0)
            calendars_row.setSpacing(8)

            start_col = QVBoxLayout()
            start_label = QLabel("Start on")
            self._task_date_start_cal = QCalendarWidget()
            self._task_date_start_cal.setGridVisible(True)
            self._task_date_start_cal.clicked.connect(self._on_task_start_date_clicked)
            self._task_date_apply_start = QCheckBox("Set start")
            self._task_date_apply_start.setChecked(True)
            clear_start_btn = QPushButton("Clear start")
            clear_start_btn.clicked.connect(self._clear_task_start_date)
            start_col.addWidget(start_label)
            start_col.addWidget(self._task_date_start_cal)
            start_col.addWidget(self._task_date_apply_start)
            start_col.addWidget(clear_start_btn)

            due_col = QVBoxLayout()
            due_label = QLabel("Due on")
            self._task_date_due_cal = QCalendarWidget()
            self._task_date_due_cal.setGridVisible(True)
            self._task_date_due_cal.clicked.connect(self._on_task_due_date_clicked)
            self._task_date_apply_due = QCheckBox("Set due")
            self._task_date_apply_due.setChecked(True)
            clear_due_btn = QPushButton("Clear due")
            clear_due_btn.clicked.connect(self._clear_task_due_date)
            due_col.addWidget(due_label)
            due_col.addWidget(self._task_date_due_cal)
            due_col.addWidget(self._task_date_apply_due)
            due_col.addWidget(clear_due_btn)

            calendars_row.addLayout(start_col, 1)
            calendars_row.addLayout(due_col, 1)
            layout.addLayout(calendars_row)

            buttons = QHBoxLayout()
            buttons.addStretch(1)
            apply_btn = QPushButton("Apply")
            apply_btn.clicked.connect(self._apply_task_date_popup)
            cancel_btn = QPushButton("Cancel")
            cancel_btn.clicked.connect(self._close_task_date_popup)
            buttons.addWidget(cancel_btn)
            buttons.addWidget(apply_btn)
            layout.addLayout(buttons)

        base_date = self.calendar.selectedDate() if self.calendar else QDate.currentDate()
        start_date = self._task_date_from_targets("start") or base_date
        due_date = self._task_date_from_targets("due") or base_date
        if self._task_date_start_cal:
            self._task_date_start_cal.setSelectedDate(start_date)
        if self._task_date_due_cal:
            self._task_date_due_cal.setSelectedDate(due_date)
        if self._task_date_apply_start:
            self._task_date_apply_start.setChecked(True)
        if self._task_date_apply_due:
            self._task_date_apply_due.setChecked(True)
        self._task_date_clear_start = False
        self._task_date_clear_due = False

        if self.tasks_due_list and self.tasks_due_list.viewport():
            global_pos = self.tasks_due_list.viewport().mapToGlobal(pos)
            hint = self._task_date_dialog.sizeHint()
            self._task_date_dialog.move(self._smart_popup_pos(global_pos, hint))
        self._task_date_dialog.show()

    def _open_task_date_quick_menu(self, role: str, targets: list[dict], anchor: QPoint) -> None:
        menu = TaskDateQuickMenu(self, use_vi_keys=self._is_vi_mode())
        apply_menu_theme(menu, self.tasks_due_list)
        for label in ("Today", "Tomorrow", "Yesterday"):
            act = menu.addAction(label)
            act.triggered.connect(lambda _, l=label: self._apply_task_date_choice(role, l, targets))
        menu.addSeparator()
        for label in ("This Week", "Next Week", "End of Week", "This Weekend", "Next Weekend"):
            act = menu.addAction(label)
            act.triggered.connect(lambda _, l=label: self._apply_task_date_choice(role, l, targets))
        menu.addSeparator()
        menu.addAction("Date...").triggered.connect(
            lambda: self._open_task_date_picker(role, targets, anchor)
        )
        if self._targets_have_date(role, targets):
            menu.addSeparator()
            menu.addAction("Clear Date").triggered.connect(
                lambda: self._clear_task_date_choice(role, targets)
            )
        menu.exec(anchor)
        self._suppress_task_activation = False

    def _apply_task_date_choice(self, role: str, label: str, targets: list[dict]) -> None:
        target_date = self._resolve_quick_date(label, role)
        if not target_date:
            return
        if role == "start":
            self._update_tasks_with_dates(
                targets,
                target_date,
                None,
                apply_start=True,
                apply_due=False,
                clear_start=False,
                clear_due=False,
            )
        else:
            self._update_tasks_with_dates(
                targets,
                None,
                target_date,
                apply_start=False,
                apply_due=True,
                clear_start=False,
                clear_due=False,
            )
        self._single_shot_ui(200, self._update_insights_for_selection)

    def _clear_task_date_choice(self, role: str, targets: list[dict]) -> None:
        if role == "start":
            self._update_tasks_with_dates(
                targets,
                None,
                None,
                apply_start=True,
                apply_due=False,
                clear_start=True,
                clear_due=False,
            )
        else:
            self._update_tasks_with_dates(
                targets,
                None,
                None,
                apply_start=False,
                apply_due=True,
                clear_start=False,
                clear_due=True,
            )
        self._single_shot_ui(200, self._update_insights_for_selection)

    def _open_task_date_picker(self, role: str, targets: list[dict], anchor: Optional[QPoint] = None) -> None:
        anchor_pos = anchor or QCursor.pos()
        dlg = DateInsertDialog(self, anchor_pos=None)
        dlg.move(self._smart_popup_pos(anchor_pos, dlg.sizeHint()))
        try:
            dlg.calendar.clicked.connect(lambda *_: dlg.accept())
        except Exception:
            pass
        if dlg.exec() != QDialog.Accepted:
            return
        value = dlg.selected_date_text()
        if not value:
            return
        if role == "start":
            self._update_tasks_with_dates(
                targets,
                value,
                None,
                apply_start=True,
                apply_due=False,
                clear_start=False,
                clear_due=False,
            )
        else:
            self._update_tasks_with_dates(
                targets,
                None,
                value,
                apply_start=False,
                apply_due=True,
                clear_start=False,
                clear_due=False,
            )
        self._single_shot_ui(200, self._update_insights_for_selection)

    def _task_date_anchor(self) -> QPoint:
        items = self.tasks_due_list.selectedItems()
        if items:
            rect = self.tasks_due_list.visualItemRect(items[0])
            return self.tasks_due_list.viewport().mapToGlobal(rect.topRight() + QPoint(0, 4))
        return QCursor.pos()

    def _smart_popup_pos(self, anchor: QPoint, hint: QSize) -> QPoint:
        avail = popup_available_geometry(anchor=anchor, parent=self)
        x = anchor.x()
        y = anchor.y()
        if x + hint.width() > avail.right():
            x = anchor.x() - hint.width()
        if y + hint.height() > avail.bottom():
            y = anchor.y() - hint.height()
        return clamp_popup_top_left(QPoint(x, y), hint, avail)

    def _resolve_quick_date(self, label: str, role: str) -> Optional[str]:
        today = Date.today()
        weekday = today.weekday()
        week_start = today - timedelta(days=weekday)
        week_end = week_start + timedelta(days=6)
        next_week_start = week_start + timedelta(days=7)
        next_week_end = next_week_start + timedelta(days=6)
        this_weekend_start = week_start + timedelta(days=5)
        this_weekend_end = week_start + timedelta(days=6)
        next_weekend_start = next_week_start + timedelta(days=5)
        next_weekend_end = next_week_start + timedelta(days=6)

        if label == "Today":
            target = today
        elif label == "Tomorrow":
            target = today + timedelta(days=1)
        elif label == "Yesterday":
            target = today - timedelta(days=1)
        elif label == "This Week":
            target = week_start if role == "start" else week_end
        elif label == "Next Week":
            target = next_week_start if role == "start" else next_week_end
        elif label == "End of Week":
            target = week_end
        elif label == "This Weekend":
            target = this_weekend_start if role == "start" else this_weekend_end
        elif label == "Next Weekend":
            target = next_weekend_start if role == "start" else next_weekend_end
        else:
            return None
        return target.isoformat()

    def _targets_have_date(self, role: str, targets: list[dict]) -> bool:
        for target in targets:
            task = target.get("task") or {}
            if role == "start":
                value = (task.get("starts") or task.get("start") or "").strip()
            else:
                value = (task.get("due") or "").strip()
            if value:
                return True
        return False

    def _collect_task_date_targets(self) -> list[dict]:
        targets: list[dict] = []
        items = self.tasks_due_list.selectedItems()
        if not items and self.tasks_due_list.currentItem():
            items = [self.tasks_due_list.currentItem()]
        for item in items:
            path = item.data(0, PATH_ROLE)
            line = item.data(0, LINE_ROLE)
            task = item.data(0, Qt.UserRole) or {}
            if not path or not line:
                continue
            try:
                line_num = int(line)
            except (TypeError, ValueError):
                line_num = 1
            targets.append({"path": str(path), "line": line_num, "task": task})
        return targets

    def _task_date_from_targets(self, field: str) -> Optional[QDate]:
        if not self._task_date_targets:
            return None
        task = self._task_date_targets[0].get("task") or {}
        value = ""
        if field == "start":
            value = (task.get("starts") or task.get("start") or "").strip()
        elif field == "due":
            value = (task.get("due") or "").strip()
        if not value:
            return None
        try:
            parsed = Date.fromisoformat(value)
        except Exception:
            return None
        return QDate(parsed.year, parsed.month, parsed.day)

    def _on_task_start_date_clicked(self, qdate: QDate) -> None:
        self._task_date_clear_start = False
        if self._task_date_apply_start:
            self._task_date_apply_start.setChecked(True)

    def _on_task_due_date_clicked(self, qdate: QDate) -> None:
        self._task_date_clear_due = False
        if self._task_date_apply_due:
            self._task_date_apply_due.setChecked(True)

    def _clear_task_start_date(self) -> None:
        self._task_date_clear_start = True
        if self._task_date_apply_start:
            self._task_date_apply_start.setChecked(True)

    def _clear_task_due_date(self) -> None:
        self._task_date_clear_due = True
        if self._task_date_apply_due:
            self._task_date_apply_due.setChecked(True)

    def _close_task_date_popup(self) -> None:
        if self._task_date_dialog:
            self._task_date_dialog.hide()

    def _apply_task_date_popup(self) -> None:
        if not self._task_date_targets:
            self._close_task_date_popup()
            return
        apply_start = bool(self._task_date_apply_start and self._task_date_apply_start.isChecked())
        apply_due = bool(self._task_date_apply_due and self._task_date_apply_due.isChecked())
        start_value = None
        due_value = None
        if apply_start and not self._task_date_clear_start and self._task_date_start_cal:
            start_value = self._task_date_start_cal.selectedDate().toString("yyyy-MM-dd")
        if apply_due and not self._task_date_clear_due and self._task_date_due_cal:
            due_value = self._task_date_due_cal.selectedDate().toString("yyyy-MM-dd")
        self._update_tasks_with_dates(
            self._task_date_targets,
            start_value,
            due_value,
            apply_start=apply_start,
            apply_due=apply_due,
            clear_start=self._task_date_clear_start,
            clear_due=self._task_date_clear_due,
        )
        self._close_task_date_popup()
        self._single_shot_ui(200, self._update_insights_for_selection)

    def _update_tasks_with_dates(self, targets, start_value, due_value, *,
                                 apply_start, apply_due, clear_start, clear_due):
        changes = {}
        if apply_start or clear_start:
            changes["start"] = "" if clear_start else start_value
        if apply_due or clear_due:
            changes["due"] = "" if clear_due else due_value
        if changes:
            self._apply_task_mutation(self._tasks_for_targets(targets), **changes)



    def _set_tasks_completed(self, targets: list[dict], done: bool) -> None:
        self._apply_task_mutation(self._tasks_for_targets(targets), status="done" if done else "todo")

    def _tasks_for_targets(self, targets):
        tasks = []
        for target in targets:
            task = target.get("task")
            if not task and not self.http and self.vault_root:
                source = Path(self.vault_root) / str(target.get("path") or "").lstrip("/")
                try:
                    content = source.read_text(encoding="utf-8")
                    task = next((row for row in indexer.extract_tasks(target["path"], content)
                                 if row.get("line") == target.get("line")), None)
                except OSError:
                    pass
            if task:
                tasks.append(dict(task, path=target["path"], line=target["line"]))
        return tasks

    def _update_insights(self, date: QDate, current_path: Optional[str] = None) -> None:
        self.open_journal_button.setEnabled(bool(self.vault_root) and date.isValid())
        self._headings_col.setVisible(True)
        self.subpage_list.set_empty_text("No additional journal pages for this day.")
        if not self.vault_root or not date.isValid():
            self.insight_title.setText("No date selected")
            self.insight_counts.setText("")
            self._set_insight_tags([])
            self.recent_list.clear()
            self.subpage_list.clear()
            try:
                self.headings_list.clear()
            except Exception:
                pass
            self.tasks_due_list.clear()
            return
        base_dir = Path(self.vault_root) / "Journal" / f"{date.year():04d}" / f"{date.month():02d}" / f"{date.day():02d}"
        if not base_dir.exists():
            self.insight_title.setText(self._pretty_date_label(date))
            self.insight_counts.setText("No journal entry.")
            self._set_insight_tags([])
            self.recent_list.clear()
            self.subpage_list.clear()
            try:
                self.headings_list.clear()
            except Exception:
                pass
            return
        day_page = base_dir / f"{base_dir.name}{PAGE_SUFFIX}"
        subpages = self._list_day_subpages(base_dir)
        files = [day_page] if day_page.exists() else []
        for _, rel_path in subpages:
            target = Path(self.vault_root) / rel_path.lstrip("/")
            if target.exists():
                files.append(target)
        tags = []
        for file in files:
            try:
                text = file.read_text(encoding="utf-8")
            except Exception:
                continue
            tags.extend(indexer._extract_page_tags(text))
        unique_tags = sorted(set(tags))
        self.insight_title.setText(self._pretty_date_label(date))
        # Hide filter when viewing a single day
        try:
            self.filter_btn.setVisible(False)
        except Exception:
            pass
        self._set_insight_counts(len(files))
        self._set_insight_tags(unique_tags)
        # Populate pages + headings list
        self.subpage_list.clear()
        self.recent_list.clear()
        try:
            self.headings_list.clear()
        except Exception:
            pass
        # Headings only relevant for single-day view
        try:
            self.headings_list.setVisible(True)
            if getattr(self, "_headings_col", None):
                self._headings_col.setVisible(True)
            if getattr(self, "_headings_label", None):
                self._headings_label.setVisible(True)
        except Exception:
            pass
        main_path = f"/Journal/{date.year():04d}/{date.month():02d}/{date.day():02d}/{date.day():02d}{PAGE_SUFFIX}"
        # Add headings from the main page (in order)
        try:
            main_file = Path(self.vault_root) / main_path.lstrip("/")
            main_text = main_file.read_text(encoding="utf-8", errors="ignore") if main_file.exists() else ""
        except Exception:
            main_text = ""
        headings = self._parse_headings_from_text(main_text)
        # Add heading items (anchor to main page with slug) into the Headings column
        for h in headings:
            slug = self._slugify(h)
            item = QListWidgetItem(h)
            item.setData(PATH_ROLE, f"{main_path}#{slug}")
            try:
                item.setToolTip(h)
            except Exception:
                pass
            self.headings_list.addItem(item)
        # Then add subpages (only the page name shown) into the Sub Pages column
        for label, rel in subpages:
            try:
                short = Path(rel).stem
            except Exception:
                short = label
            item = QListWidgetItem(short)
            item.setData(PATH_ROLE, rel)
            item.setToolTip(f"{short}\n{rel}")
            self.subpage_list.addItem(item)
        # Recently edited pages for the selected day (±1 day window)
        self._populate_recent_modified([date], current_path=current_path, expand_single=True)
        # Highlight current page if provided
        if current_path:
            # Try headings first
            for idx in range(self.headings_list.count()):
                it = self.headings_list.item(idx)
                if it and current_path.endswith(str(it.data(PATH_ROLE))):
                    self.headings_list.setCurrentItem(it)
                    break
            else:
                for idx in range(self.subpage_list.count()):
                    it = self.subpage_list.item(idx)
                    if it and current_path.endswith(str(it.data(PATH_ROLE))):
                        self.subpage_list.setCurrentItem(it)
                        break

    def _open_insight_link(self, item: QListWidgetItem) -> None:
        if not item:
            return
        path = item.data(PATH_ROLE)
        if path:
            self.pageActivated.emit(str(path))

    def _on_recent_item_activated(self, item: QListWidgetItem) -> None:
        """Handle clicks on recent list items, including the load action."""
        if not item:
            return
        
        # Check if this is the "Click to load..." action item
        action = item.data(RECENT_ACTION_ROLE)
        if action == "load":
            self._load_recent_data()
            return
        
        # Regular item - open the page
        path = item.data(PATH_ROLE)
        if path:
            self.pageActivated.emit(str(path))
    
    def _load_recent_data(self) -> None:
        """Load activity pages data."""
        if self._recent_fetching or not self._recent_pending_params:
            return

        # Mark as loading and show "Fetching data..."
        self._recent_fetching = True
        self._recent_data_loaded = True
        dates, current_path, expand_single = self._recent_pending_params
        self.recent_list.clear()
        self._render_activity_prompt("Fetching activity…")
        
        # Use QTimer to allow UI to update before blocking call
        self._single_shot_ui(0, lambda: self._do_fetch_recent(dates, current_path, expand_single))
    
    def _do_fetch_recent(self, dates: list[QDate], current_path: Optional[str], expand_single: bool) -> None:
        """Actually fetch the recent data (called via timer to avoid blocking UI)."""
        self.recent_list.clear()
        self._activity_entries = []
        
        if not self.vault_root or not dates:
            self._recent_fetching = False
            return
        
        if expand_single and len(dates) == 1:
            d = dates[0]
            span = [d.addDays(-1), d, d.addDays(1)]
            dates = span
        
        # Derive min/max ISO date strings
        try:
            start = min(dates, key=lambda d: d.toJulianDay())
            end = max(dates, key=lambda d: d.toJulianDay())
            start_str = start.toString("yyyy-MM-dd")
            end_str = end.toString("yyyy-MM-dd")
        except Exception:
            self._recent_fetching = False
            return
        
        try:
            mode = self._activity_scope_mode()
            try:
                resp = self.http.post(
                    f"{self.api_base}/api/files/activity",
                    json={"start_date": start_str, "end_date": end_str, "mode": mode},
                )
                resp.raise_for_status()
                data = resp.json()
                items = data.get("items", [])
            except Exception:
                # Backward compatibility with older servers.
                resp = self.http.post(
                    f"{self.api_base}/api/files/modified",
                    json={"start_date": start_str, "end_date": end_str},
                )
                resp.raise_for_status()
                data = resp.json()
                items = data.get("items", [])
        except Exception:
            self._recent_fetching = False
            self._render_activity_prompt("Failed to load activity.")
            return
        
        filtered: list[dict] = []
        for entry in items:
            rel = entry.get("path", "")
            if not rel or (current_path and rel == current_path):
                continue
            if not self.recent_journal_checkbox.isChecked() and rel.startswith("/Journal/"):
                continue
            label = Path(rel).stem
            filtered.append(
                {
                    "path": rel,
                    "label": label,
                    "modified": str(entry.get("modified", "")),
                    "created": str(entry.get("created", "")),
                    "event": str(entry.get("event", "updated")),
                    "event_time": str(entry.get("event_time", entry.get("modified", ""))),
                }
            )

        def _sort_key(entry: dict) -> tuple:
            raw = str(entry.get("event_time") or "")
            try:
                dt_obj = datetime.fromisoformat(raw)
                if dt_obj.tzinfo is None:
                    dt_obj = dt_obj.astimezone()
                ts = dt_obj.astimezone().timestamp()
            except Exception:
                ts = 0.0
            return (ts, str(entry.get("path") or ""))

        filtered.sort(key=_sort_key)
        self._activity_entries = filtered
        for entry in filtered:
            item = QListWidgetItem(str(entry.get("label") or ""))
            rel = str(entry.get("path") or "")
            item.setData(PATH_ROLE, rel)
            item.setData(RECENT_MODIFIED_ROLE, str(entry.get("modified") or ""))
            try:
                item.setToolTip(rel)
            except Exception:
                pass
            self.recent_list.addItem(item)
        
        self._recent_fetching = False
        self._render_activity_results()
    
    def _open_recent_link(self, item: QListWidgetItem) -> None:
        if not item:
            return
        path = item.data(PATH_ROLE)
        if path:
            self.pageActivated.emit(str(path))

    def _slugify(self, text: str) -> str:
        """Create a simple slug for headings to be used as anchor targets."""
        if not text:
            return ""
        s = text.strip().lower()
        s = re.sub(r"[^a-z0-9\s-]", "", s)
        s = re.sub(r"\s+", "-", s)
        s = re.sub(r"-+", "-", s)
        return s.strip("-")

    def _clear_filter(self) -> None:
        """Clear the multi-day filter and select the calendar's current date."""
        try:
            cur = self.calendar.selectedDate()
            self._set_single_selection(cur)
            self.filter_btn.setVisible(False)
            self._apply_multi_selection_formats()
            self._update_insights_for_selection()
        except Exception:
            pass

    def _ensure_day_page_exists(self, date: QDate) -> Optional[str]:
        """Ensure the journal day page file exists; create it if necessary and return rel path."""
        if not self.vault_root or not date or not date.isValid():
            return None
        year = f"{date.year():04d}"
        month = f"{date.month():02d}"
        day = f"{date.day():02d}"
        day_dir = Path(self.vault_root) / "Journal" / year / month / day
        try:
            day_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
                self._add_insight_item(f"{date_label} (day)", "/" + day_page.relative_to(self.vault_root).as_posix())
                # Add headings from the day's main page into the headings column
                try:
                    text = day_page.read_text(encoding="utf-8", errors="ignore")
                    day_headings = self._parse_headings_from_text(text)
                    main_path = f"/Journal/{date.year():04d}/{date.month():02d}/{date.day():02d}/{date.day():02d}{PAGE_SUFFIX}"
                    for dh in day_headings:
                        slug = self._slugify(dh)
                        label = f"{date_label}: {dh}"
                        hi = QListWidgetItem(label)
                        hi.setData(PATH_ROLE, f"{main_path}#{slug}")
                        try:
                            hi.setToolTip(label)
                        except Exception:
                            pass
                        self.headings_list.addItem(hi)
                except Exception:
                    pass
        day_file = day_dir / f"{day}{PAGE_SUFFIX}"
        if not day_file.exists():
            try:
                # Try to create from the repository template `templates/JournalDay.txt` if available
                content = None
                try:
                    template_path = Path(__file__).resolve().parents[2] / "templates" / "JournalDay.txt"
                    if template_path.exists():
                        tmpl = template_path.read_text(encoding="utf-8", errors="ignore")
                        # Use QDate formatting for localized names
                        dow = date.toString("dddd")
                        month_name = date.toString("MMMM")
                        dd = date.toString("dd")
                        yyyy = date.toString("yyyy")
                        content = (
                            tmpl.replace("{{DOW}}", dow)
                            .replace("{{Month}}", month_name)
                            .replace("{{dd}}", dd)
                            .replace("{{YYYY}}", yyyy)
                        )
                except Exception:
                    content = None

                # Fallback: a simple ISO date heading
                if content is None:
                    content = f"# {date.toString('yyyy-MM-dd')}\n\n"

                day_file.write_text(content, encoding="utf-8")
            except Exception:
                return None
        try:
            return "/" + day_file.relative_to(self.vault_root).as_posix()
        except Exception:
            return None

    def _parse_headings_from_text(self, text: str) -> list[str]:
        """Return a list of headings (text only) in order from markdown text."""
        if not text:
            return []
        out: list[str] = []
        for line in text.splitlines():
            m = re.match(r"^(#{1,6})\s+(.*)", line)
            if m:
                h = m.group(2).strip()
                if h:
                    out.append(h)
        return out

    def _open_task_item(self, item) -> None:
        """Open a due task's page at its line."""
        if self._suppress_task_activation:
            self._suppress_task_activation = False
            return
        if not item:
            return
        path = item.data(0, PATH_ROLE) if hasattr(item, "data") else None
        line = item.data(0, LINE_ROLE) if hasattr(item, "data") else None
        if not path:
            return
        try:
            line_num = int(line or 1)
        except (TypeError, ValueError):
            line_num = 1
        norm = str(path)
        if not norm.startswith("/"):
            norm = "/" + norm.lstrip("/")
        self.taskActivated.emit(norm, max(1, line_num))

    def _mark_activation_source(self, source: str) -> None:
        self._last_activation_source = source

    def consume_activation_source(self) -> Optional[str]:
        src = self._last_activation_source
        self._last_activation_source = None
        return src

    def _on_task_item_clicked(self, item: QTreeWidgetItem, col: int) -> None:
        if not item or not item.data(0, PATH_ROLE):
            return
        due_idx = 2
        start_idx = 3 if self._show_task_start_column else None
        if col == due_idx or (start_idx is not None and col == start_idx):
            self._suppress_task_activation = True
            self._open_task_date_picker_for_column(item, col)

    def _open_task_date_picker_for_column(self, item: QTreeWidgetItem, col: int) -> None:
        if item and not item.isSelected():
            self.tasks_due_list.clearSelection()
            item.setSelected(True)
        targets = self._collect_task_date_targets()
        if not targets:
            return
        path = item.data(0, PATH_ROLE)
        line = item.data(0, LINE_ROLE)
        task = item.data(0, Qt.UserRole) or {}
        if not path or not line:
            return
        try:
            line_num = int(line)
        except (TypeError, ValueError):
            line_num = 1
        role = "start" if (self._show_task_start_column and col == 3) else "due"
        anchor = QCursor.pos()
        self._open_task_date_quick_menu(role, targets, anchor)

    def _task_date_anchor_for_item(self, item: QTreeWidgetItem, col: int) -> QPoint:
        rect = self.tasks_due_list.visualItemRect(item)
        header = self.tasks_due_list.header()
        try:
            col_x = header.sectionViewportPosition(col)
        except Exception:
            col_x = rect.left()
        anchor = QPoint(col_x + rect.left(), rect.bottom() + 2)
        return self.tasks_due_list.viewport().mapToGlobal(anchor)

    def _open_task_date_context_menu(self, pos) -> None:
        col = self.tasks_due_list.columnAt(pos.x())
        if col < 0:
            return
        due_idx = 2
        start_idx = 3 if self._show_task_start_column else None
        item = self.tasks_due_list.itemAt(pos)
        if not item:
            return
        if not item.isSelected():
            self.tasks_due_list.clearSelection()
            item.setSelected(True)
        self.tasks_due_list.setCurrentItem(item, 0, QItemSelectionModel.NoUpdate)
        if col == due_idx or (start_idx is not None and col == start_idx):
            targets = self._collect_task_date_targets()
            if not targets:
                return
            role = "start" if (self._show_task_start_column and col == 3) else "due"
            anchor = self.tasks_due_list.viewport().mapToGlobal(pos)
            self._open_task_date_quick_menu(role, targets, anchor)
            return
        task = item.data(0, Qt.UserRole) or {}
        if not task:
            return
        targets = self._collect_task_date_targets()
        if not targets:
            return
        menu = self._build_task_context_menu(targets)
        if menu.actions():
            menu.exec(self.tasks_due_list.viewport().mapToGlobal(pos))

    @property
    def task_tree(self):
        return self.tasks_due_list

    @property
    def _http_client(self):
        return self.http

    @property
    def _available_tags(self):
        return {tag for _, tasks in self._api_task_cache.values()
                for task in tasks for tag in normalized_tags(task.get("tags"))}

    def _collect_task_targets(self):
        return self._collect_task_date_targets()

    def _open_task_editor(self, *, focus_field=None):
        position = self._capture_task_position() if self.tasks_due_list.hasFocus() else None
        try:
            super()._open_task_editor(focus_field=focus_field)
        finally:
            self._single_shot_ui(0, self._restore_task_list_focus)
            self.taskEditorClosed.emit(position)

    def _task_items(self):
        items = []
        iterator = QTreeWidgetItemIterator(self.tasks_due_list)
        while iterator.value():
            item = iterator.value()
            if item.data(0, PATH_ROLE):
                items.append(item)
            iterator += 1
        return items

    def _visible_items(self):
        return [item for item in self._task_items() if not item.isHidden()
                and (item.parent() is None or (item.parent().isExpanded() and not item.parent().isHidden()))]

    def _capture_task_position(self):
        items = self._visible_items()
        current = self.tasks_due_list.currentItem()
        def key(item):
            task = item.data(0, Qt.UserRole) or {}
            return str(task.get("id") or (str(task.get("path")) + ":" + str(task.get("line"))))
        return dict(current=key(current) if current in items else None,
                    selected={key(item) for item in self.tasks_due_list.selectedItems() if item in items},
                    index=items.index(current) if current in items else 0,
                    count=len(items),
                    scroll=self.tasks_due_list.verticalScrollBar().value(),
                    horizontal=self.tasks_due_list.horizontalScrollBar().value(),
                    focused=self.tasks_due_list.hasFocus())

    def _restore_task_position(self, position):
        items = self._visible_items()
        if not items or not position["current"]:
            return
        def key(item):
            task = item.data(0, Qt.UserRole) or {}
            return str(task.get("id") or (str(task.get("path")) + ":" + str(task.get("line"))))
        current = next((item for item in items if key(item) == position["current"]), None)
        index = items.index(current) if current else min(position["index"], len(items) - 1)
        if self._advance_after_refresh and (current or len(items) >= position["count"]):
            index = min(index + 1, len(items) - 1)
        current = items[index]
        self.tasks_due_list.setCurrentItem(current, 0, QItemSelectionModel.NoUpdate)
        for item in items:
            item.setSelected(key(item) in position["selected"])
        if not self.tasks_due_list.selectedItems() or self._advance_after_refresh:
            self.tasks_due_list.clearSelection()
            current.setSelected(True)
        self._advance_after_refresh = False
        self.tasks_due_list.verticalScrollBar().setValue(position["scroll"])
        self.tasks_due_list.horizontalScrollBar().setValue(position["horizontal"])
        if position["focused"]:
            self.tasks_due_list.setFocus(Qt.OtherFocusReason)

    def _update_task_summary(self, tasks):
        today = Date.today()
        overdue = sum(1 for task in tasks if (due := self._parse_date(task.get("due") or "")) and due < today)
        self.task_summary_label.setText(f"Tasks - open {len(tasks)} • overdue {overdue}")
        self.task_summary_label.setToolTip("Counts for the tasks shown, with overdue dates relative to today")

    def _show_mutation_error(self, exc):
        QMessageBox.warning(self, "Task update blocked", str(exc))

    def _apply_task_mutation(self, tasks, *, restore_list_focus=True, **changes):
        if not tasks:
            return False
        vault = self.vault_root or config.get_active_vault()
        if not vault:
            return False
        paths = sorted({"/" + str(task.get("path") or "").lstrip("/") for task in tasks})
        self.taskDatesWillApply.emit(paths)
        position = self._capture_task_position()
        position["focused"] = restore_list_focus
        try:
            if self.http:
                response = self.http.post("/api/tasks/mutate", json={
                    "targets": [self._mutation_target_payload(task) for task in tasks], **changes})
                response.raise_for_status()
                result = response.json()
                paths = list(result.get("paths") or ([] if result.get("removed_stale") else paths))
                self._last_undo_id = result.get("undo_id")
                self._last_undo_receipt = None
            else:
                receipt = {"before": {}, "after": {}}
                paths = []
                selected_ids = {task.get("id") for task in tasks if task.get("id")}
                for task in tasks:
                    if changes.get("delete") and task.get("parent") in selected_ids:
                        continue
                    result = mutate_task(Path(vault), TaskMutationTarget(**self._mutation_target_payload(task)), **changes)
                    paths.extend(result.get("paths") or [])
                    for path, content in (result.get("before") or {}).items():
                        receipt["before"].setdefault(path, content)
                    receipt["after"].update(result.get("after") or {})
                self._last_undo_receipt = receipt if receipt["before"] else None
                self._last_undo_id = None
            self._mutation_grace_active = True
            self.tasks_due_list.setSortingEnabled(False)
            self._mutation_refresh_timer.start()
            self._apply_task_changes_in_place(tasks, changes)
            self._pending_task_position = position
            if paths:
                self.taskDatesApplied.emit(list(dict.fromkeys(paths)))
            self.refresh_tasks()
            self.tasksUpdated.emit()
            if restore_list_focus:
                self.tasks_due_list.setFocus(Qt.OtherFocusReason)
                self._single_shot_ui(0, self._restore_task_list_focus)
            return True
        except Exception as exc:
            self._show_mutation_error(exc)
            return False

    def _apply_task_changes_in_place(self, tasks, changes):
        def key(task):
            return (str(task.get("path") or ""), int(task.get("line") or 1))
        changed = {key(task) for task in tasks}
        def update(task):
            if key(task) not in changed:
                return task
            updated = dict(task)
            for field in ("text", "status", "priority", "tags", "due", "notes"):
                if field in changes and changes[field] is not None:
                    updated[field] = changes[field]
            if "start" in changes and changes["start"] is not None:
                updated["start"] = updated["starts"] = changes["start"]
            return updated
        for cache_key, (generation, rows) in list(self._api_task_cache.items()):
            self._api_task_cache[cache_key] = (generation, [update(task) for task in rows])
        for item in self._task_items():
            task = item.data(0, Qt.UserRole) or {}
            if key(task) in changed:
                self._add_task_row(update(task), row=item)
        self._update_task_summary([item.data(0, Qt.UserRole) for item in self._task_items()
                                   if (item.data(0, Qt.UserRole) or {}).get("status") != "done"])

    def _restore_task_list_focus(self):
        # Popup dismissal settles after exec() returns; restore the list then.
        if QApplication.activeModalWidget() is None and QApplication.activePopupWidget() is None:
            self.window().activateWindow()
            self.tasks_due_list.setFocus(Qt.OtherFocusReason)

    def _undo_last_mutation(self):
        if not self._last_undo_id and not self._last_undo_receipt:
            return
        try:
            if self.http and self._last_undo_id:
                response = self.http.post(f"/api/tasks/undo/{self._last_undo_id}")
                response.raise_for_status()
                result = response.json()
            else:
                result = undo_file_mutation(Path(self.vault_root), self._last_undo_receipt)
            self._last_undo_id = None
            self._last_undo_receipt = None
            self._pending_task_position = self._capture_task_position()
            self.taskDatesApplied.emit(result.get("paths") or [])
            self.refresh_tasks()
            self.tasksUpdated.emit()
        except Exception as exc:
            self._show_mutation_error(exc)

    def _restore_expanded_paths(self, root: QTreeWidgetItem, expanded_paths: set[str]) -> None:
        def _walk(item: QTreeWidgetItem) -> None:
            path = item.data(0, PATH_ROLE)
            if path in expanded_paths:
                item.setExpanded(True)
            for i in range(item.childCount()):
                child = item.child(i)
                if child:
                    _walk(child)

        _walk(root)

    def _restore_selection(self, path: str) -> None:
        item = self._find_item_by_path(path)
        if item:
            self.journal_tree.setCurrentItem(item)
            self.journal_tree.scrollToItem(item)

    def _resolve_page_relpath(self, rel_path: str) -> Optional[str]:
        """Return a file relpath for deletion if it exists."""
        if not self.vault_root or not rel_path:
            return None
        path_obj = Path(self.vault_root) / rel_path.lstrip("/")
        if path_obj.is_file():
            return rel_path
        if path_obj.is_dir():
            candidate = path_obj / f"{path_obj.name}{PAGE_SUFFIX}"
            if candidate.exists() and candidate.is_file():
                return "/" + candidate.relative_to(self.vault_root).as_posix()
        return None

    def _delete_page(self, rel_path: str) -> None:
        """Delete a journal page after confirmation."""
        if not self.vault_root or not rel_path:
            return
        abs_path = Path(self.vault_root) / rel_path.lstrip("/")
        if not abs_path.exists() or not abs_path.is_file():
            return
        
        # Suppress focus border updates during deletion to prevent crashes
        main_window = self.window()
        if hasattr(main_window, '_suppress_focus_borders'):
            main_window._suppress_focus_borders = True
        
        try:
            confirm = QMessageBox.question(
                self,
                "Delete Page",
                f"Delete page:\n{path_to_colon(rel_path)}?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if confirm != QMessageBox.Yes:
                return
            
            # Emit signal BEFORE deletion so main window can unload editor
            # Use QTimer to defer and avoid focus change issues during signal processing
            from PySide6.QtCore import QTimer
            self._single_shot_ui(0, lambda: self.pageAboutToBeDeleted.emit(rel_path))
            
            # Give the signal handler time to process
            from PySide6.QtWidgets import QApplication
            QApplication.processEvents()
            
            try:
                abs_path.unlink()
            except Exception:
                QMessageBox.warning(self, "Delete Page", "Failed to delete the page.")
                return
            
            # Emit signal to notify that page was deleted
            self.pageDeleted.emit(rel_path)
            
            # Clean up empty parent folders up to Journal
            try:
                parent = abs_path.parent
                journal_root = Path(self.vault_root) / "Journal"
                while parent != journal_root and parent.is_dir():
                    if any(parent.iterdir()):
                        break
                    parent.rmdir()
                    parent = parent.parent
            except Exception:
                pass
            
            self.refresh()
        finally:
            # Restore focus border updates
            if hasattr(main_window, '_suppress_focus_borders'):
                main_window._suppress_focus_borders = False

    def _open_context_menu(self, pos) -> None:
        item = self.journal_tree.itemAt(pos)
        menu = QMenu(self)
        apply_menu_theme(menu, self.journal_tree)
        if item:
            path_value = item.data(0, PATH_ROLE)
            if path_value:
                rel_path = str(path_value)
                if not rel_path.startswith("/"):
                    rel_path = "/" + rel_path
                file_rel = self._resolve_page_relpath(rel_path)
                open_win = menu.addAction("Open in Editor Window")
                open_win.triggered.connect(lambda: self.openInWindowRequested.emit(rel_path))
                if file_rel:
                    delete_action = menu.addAction("Delete Page")
                    delete_action.triggered.connect(lambda: self._delete_page(file_rel))
                menu.addSeparator()
        refresh = menu.addAction("Refresh")
        refresh.triggered.connect(self.refresh)
        global_pos = self.journal_tree.viewport().mapToGlobal(pos)
        menu.exec(global_pos)

    def _divider(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Sunken)
        return line

    def _find_item_by_path(self, path: str) -> Optional[QTreeWidgetItem]:
        def _walk(item: QTreeWidgetItem) -> Optional[QTreeWidgetItem]:
            if item.data(0, PATH_ROLE) == path:
                return item
            for i in range(item.childCount()):
                child = item.child(i)
                if not child:
                    continue
                found = _walk(child)
                if found:
                    return found
            return None

        root = self.journal_tree.invisibleRootItem()
        for i in range(root.childCount()):
            child = root.child(i)
            if child:
                found = _walk(child)
                if found:
                    return found
        return None

    def _add_children(self, parent_item: QTreeWidgetItem, path: Path, inherited_date: Optional[QDate] = None) -> None:
        """Recursively add directories and files under the Journal root."""
        try:
            entries = sorted(path.iterdir(), key=lambda p: p.name)
        except OSError:
            return

        for entry in entries:
            if entry.is_dir():
                child_date = inherited_date
                parts = entry.parts[-3:]
                if len(parts) == 3 and all(part.isdigit() for part in parts):
                    try:
                        year, month, day = map(int, parts)
                        child_date = QDate(year, month, day)
                    except ValueError:
                        pass

                item = QTreeWidgetItem([entry.name])
                item.setData(0, Qt.UserRole, child_date)
                item.setData(0, PATH_ROLE, entry.relative_to(self.vault_root).as_posix() if self.vault_root else entry.name)
                parent_item.addChild(item)
                self._add_children(item, entry, child_date)
            # Mirror left nav: only directories, no individual .txt nodes
