from __future__ import annotations

from typing import TYPE_CHECKING
from pathlib import Path
from PySide6.QtCore import Qt, QByteArray, QTimer, QRect, QRectF, QSize, QEvent, QPoint
from PySide6.QtGui import QIcon, QKeyEvent, QPainter, QTextDocument, QAbstractTextDocumentLayout
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QStyledItemDelegate,
    QStyle,
)

from sp.app import config
from .keyboard_shortcuts import is_vi_navigation_chord
from .picker_dialog import PickerDialog
from .path_utils import path_to_colon
from .screen_positioning import popup_available_geometry, clamp_popup_top_left
import html
import re

if TYPE_CHECKING:
    import httpx


class HTMLDelegate(QStyledItemDelegate):
    """Custom delegate to render HTML in list items."""
    
    def paint(self, painter: QPainter, option, index):
        painter.save()
        
        # Get the HTML text from the item
        text = index.data(Qt.DisplayRole)
        
        # Create a QTextDocument to render HTML
        doc = QTextDocument()
        doc.setHtml(text)
        doc.setDefaultFont(option.font)
        doc.setDocumentMargin(2)
        
        # Set the width to match the item width
        icon = index.data(Qt.DecorationRole)
        icon_width = 20 if isinstance(icon, QIcon) and not icon.isNull() else 0
        doc.setTextWidth(max(1, option.rect.width() - icon_width))
        
        # Draw background if selected
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, option.palette.highlight())
            # Adjust text color for selection
            doc.setDefaultStyleSheet("body { color: white; }")
            doc.setHtml(text)  # Re-parse with new stylesheet
        
        # Translate painter to item position
        if icon_width:
            icon_rect = QRect(option.rect.left() + 2, option.rect.center().y() - 8, 16, 16)
            icon.paint(painter, icon_rect)
        painter.translate(option.rect.topLeft() + QPoint(icon_width, 0))
        
        # Render the document
        doc.drawContents(painter)
        
        painter.restore()
    
    def sizeHint(self, option, index):
        text = index.data(Qt.DisplayRole)
        doc = QTextDocument()
        doc.setHtml(text)
        doc.setDefaultFont(option.font)
        doc.setDocumentMargin(2)
        icon = index.data(Qt.DecorationRole)
        icon_width = 20 if isinstance(icon, QIcon) and not icon.isNull() else 0
        doc.setTextWidth(
            max(1, option.rect.width() - icon_width)
            if option.rect.width() > 0 else 400
        )
        size = doc.size()
        return QSize(int(size.width()) + icon_width, int(size.height()))


class JumpToPageDialog(PickerDialog):
    picker_width_fraction = 0.6
    picker_fixed_font = False

    def __init__(
        self,
        parent=None,
        filter_prefix: str | None = None,
        filter_label: str | None = None,
        clear_filter_cb=None,
        allow_filter_removal: bool = True,
        *,
        compact: bool = False,
        geometry_key: str | None = "jump_dialog",
        anchor_global_pos=None,
        show_rewrite_links_checkbox: bool = False,
        http_client: "httpx.Client" = None,
        remote_mode: bool = False,
        launch_mode: str = "jump",
        current_page_path: str | None = None,
        implied_target_path: str | None = None,
        implied_target_label: str | None = None,
        quick_targets: list[tuple[str, str]] | None = None,
        allowed_paths: list[str] | None = None,
        folder_paths: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._launch_mode = launch_mode  # 'jump', 'insert_link', or 'create_new'
        self._current_page_path = current_page_path
        self._has_matching_pages = True
        self.setWindowTitle(self._get_title())
        self.setModal(True)
        self._filter_prefix = filter_prefix
        self._filter_label = filter_label
        self._clear_filter_cb = clear_filter_cb
        self._allow_filter_removal = bool(allow_filter_removal)
        self._compact = bool(compact)
        self._geometry_key = geometry_key
        self._anchor_global_pos = anchor_global_pos
        self._show_rewrite_links_checkbox = show_rewrite_links_checkbox
        self._implied_target_path = self._normalize_implied_target_path(implied_target_path)
        self._implied_target_label = implied_target_label.strip() if isinstance(implied_target_label, str) else ""
        self._quick_targets: list[tuple[str, str]] = []
        seen_quick_paths: set[str] = set()
        if self._implied_target_path:
            self._quick_targets.append(
                (self._implied_target_path, self._implied_target_label or "<Vault Root>")
            )
            seen_quick_paths.add(self._implied_target_path)
        if quick_targets:
            for raw_path, raw_label in quick_targets:
                path = self._normalize_implied_target_path(raw_path)
                if not path or path in seen_quick_paths:
                    continue
                label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else path
                self._quick_targets.append((path, label))
                seen_quick_paths.add(path)
        self._allowed_paths: list[str] = []
        if allowed_paths:
            seen: set[str] = set()
            for raw in allowed_paths:
                if not isinstance(raw, str):
                    continue
                path = raw.strip()
                if not path:
                    continue
                if not path.startswith("/"):
                    path = f"/{path}"
                if path in seen:
                    continue
                seen.add(path)
                self._allowed_paths.append(path)
        self._folder_paths = list(dict.fromkeys(
            path for path in (folder_paths or []) if isinstance(path, str) and path.strip()
        ))
        self.rewrite_links_checkbox = None
        self.http = http_client
        self._remote_mode = remote_mode
        
        # Set up geometry save timer (debounced)
        self.geometry_save_timer = QTimer(self)
        self.geometry_save_timer.setInterval(500)  # 500ms debounce
        self.geometry_save_timer.setSingleShot(True)
        self.geometry_save_timer.timeout.connect(self._save_geometry)
        
        # Make dialog same size as insert link dialog
        self.resize(520, 280) if self._compact else self.resize(640, 360)
        layout = QVBoxLayout()

        if self._filter_prefix:
            self.filter_banner = QLabel()
            self.filter_banner.setTextFormat(Qt.RichText)
            self.filter_banner.setTextInteractionFlags(Qt.TextBrowserInteraction)
            self.filter_banner.setOpenExternalLinks(False)
            label = self._filter_label or self._filter_prefix
            if self._allow_filter_removal:
                self.filter_banner.setText(
                    f"<div style='background:#c62828; color:#ffffff; padding:6px; font-weight:bold;'>"
                    f"Filtered by {label} "
                    f"(<a href='remove' style='color:#ffffff; text-decoration:underline;'>Remove</a>)"
                    f"</div>"
                )
                self.filter_banner.linkActivated.connect(self._on_remove_filter)
            else:
                self.filter_banner.setText(
                    f"<div style='background:#c62828; color:#ffffff; padding:6px; font-weight:bold;'>"
                    f"Filtered by {label}"
                    f"</div>"
                )
            layout.addWidget(self.filter_banner)
        else:
            self.filter_banner = None

        # Add checkbox for link rewriting option (for move operations)
        if self._show_rewrite_links_checkbox:
            from PySide6.QtWidgets import QCheckBox
            self.rewrite_links_checkbox = QCheckBox("Rewrite target page links")
            self.rewrite_links_checkbox.setChecked(True)  # Pre-selected
            layout.addWidget(self.rewrite_links_checkbox)

        self.insert_link_checkbox = None
        if self._launch_mode == "move_text":
            from PySide6.QtWidgets import QCheckBox
            self.insert_link_checkbox = QCheckBox("Insert link to this page")
            self.insert_link_checkbox.setChecked(config.load_move_text_insert_link_enabled())
            self.insert_link_checkbox.toggled.connect(config.save_move_text_insert_link_enabled)
            layout.addWidget(self.insert_link_checkbox)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Start typing to filter pages…")
        self.search.textChanged.connect(self._refresh)
        self.search.returnPressed.connect(self._activate_current)
        self.search.installEventFilter(self)
        layout.addWidget(self.search)

        self.list_widget = QListWidget()
        self.list_widget.setItemDelegate(HTMLDelegate(self.list_widget))
        self.list_widget.itemDoubleClicked.connect(self.accept)
        self.list_widget.installEventFilter(self)
        try:
            self.list_widget.viewport().installEventFilter(self)
        except Exception:
            pass
        layout.addWidget(self.list_widget, 1)

        buttons = QDialogButtonBox()
        cancel_button = buttons.addButton("Cancel", QDialogButtonBox.RejectRole)
        buttons.rejected.connect(self.reject)
        if cancel_button is not None:
            cancel_button.clicked.connect(self.reject)
        layout.addWidget(buttons)

        self.setLayout(layout)
        
        # Restore saved geometry after layout is set up
        if self._geometry_key:
            self._restore_geometry()
        self._center_on_active_screen()
        
        self.search.setFocus()
        self._refresh()

    def showEvent(self, event):  # type: ignore[override]
        super().showEvent(event)
        # Ensure the search field takes focus when the dialog appears
        QTimer.singleShot(0, self.search.setFocus)

    def selected_path(self) -> str | None:
        item = self.list_widget.currentItem()
        if item:
            return item.data(Qt.UserRole)
        # If no selection but in insert_link/create_new mode with search text, return new page path
        if self._launch_mode in ("insert_link", "create_new", "move_text") and not self._has_matching_pages:
            search_term = self.search.text().strip()
            if search_term:
                return self._generate_new_page_path(search_term)
        return None

    def selected_is_folder_navigator(self) -> bool:
        item = self.list_widget.currentItem()
        return bool(item and item.data(Qt.UserRole + 1) == "folder_navigator")
    
    def should_rewrite_links(self) -> bool:
        """Return whether link rewriting is enabled (only relevant for move operations)."""
        if self.rewrite_links_checkbox:
            return self.rewrite_links_checkbox.isChecked()
        return True  # Default to true if checkbox not shown

    def should_insert_link(self) -> bool:
        """Return whether move-text should insert a link to the destination."""
        if self.insert_link_checkbox:
            return self.insert_link_checkbox.isChecked()
        return True

    def keyPressEvent(self, event):  # type: ignore[override]
        # If list has focus, allow type-ahead into the search field
        previous_focus = self.focusWidget()
        if previous_focus is self.list_widget:
            key = event.key()
            text = event.text()
            if text and text.isprintable() and not (event.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)):
                self.search.setFocus()
                self.search.insert(text)
                event.accept()
                return
            if key in (Qt.Key_Backspace, Qt.Key_Delete):
                self.search.setFocus()
                self._apply_search_delete(backspace=(key == Qt.Key_Backspace))
                event.accept()
                return
        # Handle arrow keys and vi-mode shortcuts (Shift+J/K)
        if event.key() in (Qt.Key_Up, Qt.Key_Down):
            self._move_list_selection(-1 if event.key() == Qt.Key_Up else 1)
            if previous_focus is not None and previous_focus is not self.list_widget:
                try:
                    previous_focus.setFocus()
                except Exception:
                    pass
            event.accept()
            return
        elif event.key() in (Qt.Key_J, Qt.Key_K) and is_vi_navigation_chord(
            event.modifiers() & ~Qt.KeypadModifier
        ):
            self._move_list_selection(1 if event.key() == Qt.Key_J else -1)
            event.accept()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if self._activate_current():
                return
        super().keyPressEvent(event)

    def eventFilter(self, obj, event):  # type: ignore[override]
        if obj is self.search and event.type() == QEvent.KeyPress:
            key = event.key()
            mods = event.modifiers() & ~Qt.KeypadModifier
            if key in (Qt.Key_Up, Qt.Key_Down) and mods == Qt.NoModifier:
                self._move_list_selection(-1 if key == Qt.Key_Up else 1)
                return True
            if key in (Qt.Key_J, Qt.Key_K) and is_vi_navigation_chord(mods):
                self._move_list_selection(1 if key == Qt.Key_J else -1)
                return True
        if obj in (self.list_widget, self.list_widget.viewport()) and event.type() == QEvent.KeyPress:
            key = event.key()
            text = event.text()
            if key in (Qt.Key_Return, Qt.Key_Enter):
                return self._activate_current()
            if text and text.isprintable() and not (event.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)):
                self.search.setFocus()
                self.search.insert(text)
                return True
            if key in (Qt.Key_Backspace, Qt.Key_Delete):
                self.search.setFocus()
                self._apply_search_delete(backspace=(key == Qt.Key_Backspace))
                return True
        return super().eventFilter(obj, event)

    def _activate_current(self) -> bool:
        if self.list_widget.currentItem():
            self.accept()
            return True
        return False

    def _move_list_selection(self, delta: int) -> None:
        count = self.list_widget.count()
        if count <= 0:
            return
        current_row = self.list_widget.currentRow()
        if current_row < 0:
            current_row = 0 if delta >= 0 else count - 1
        next_row = max(0, min(count - 1, current_row + delta))
        if next_row != current_row:
            self.list_widget.setCurrentRow(next_row)

    def _apply_search_delete(self, *, backspace: bool) -> None:
        text = self.search.text()
        sel_start = self.search.selectionStart()
        cursor_pos = self.search.cursorPosition()
        if sel_start >= 0:
            sel_len = len(self.search.selectedText())
            start = sel_start
            end = sel_start + sel_len
            self.search.setText(text[:start] + text[end:])
            self.search.setCursorPosition(start)
            return
        if backspace:
            if cursor_pos <= 0:
                return
            self.search.setText(text[: cursor_pos - 1] + text[cursor_pos:])
            self.search.setCursorPosition(cursor_pos - 1)
            return
        if cursor_pos >= len(text):
            return
        self.search.setText(text[:cursor_pos] + text[cursor_pos + 1 :])
        self.search.setCursorPosition(cursor_pos)

    def _refresh(self) -> None:
        term = self.search.text().strip()
        if term.startswith(":"):
            term = term.lstrip(":")

        pages: list[dict]
        if self._allowed_paths or self._folder_paths:
            needle = term.lower().strip()
            pages = []
            for page_path in self._allowed_paths:
                title = Path(page_path).stem or path_to_colon(page_path) or page_path
                haystack = f"{title} {path_to_colon(page_path)}".lower()
                if needle and needle not in haystack:
                    continue
                pages.append({"path": page_path, "title": title})
        else:
            # Get pages from remote API or local config
            if self._remote_mode and self.http:
                try:
                    resp = self.http.get("/api/pages/search", params={"q": term, "limit": 100})
                    resp.raise_for_status()
                    pages = resp.json().get("pages", [])
                except Exception as exc:
                    print(f"[JumpDialog] Failed to fetch pages from API: {exc}")
                    pages = []
            else:
                pages = config.search_pages(term)
        
        self.list_widget.clear()
        quick_target_count = 0
        for quick_path, quick_label in self._quick_targets:
            quick_item = QListWidgetItem(f"<b>{html.escape(quick_label)}</b>")
            quick_item.setData(Qt.UserRole, quick_path)
            quick_item.setToolTip(quick_label)
            self.list_widget.addItem(quick_item)
            quick_target_count += 1
        matching_page_paths: set[str] = set()
        for page in pages:
            if self._filter_prefix and not page["path"].startswith(self._filter_prefix):
                continue
            item = QListWidgetItem(self._display_label(page))
            item.setData(Qt.UserRole, page["path"])
            self.list_widget.addItem(item)
            matching_page_paths.add(page["path"])
        if self._launch_mode == "bookmarks":
            needle = term.casefold()
            folder_icon = self.style().standardIcon(QStyle.SP_DirIcon)
            for folder_path in self._folder_paths:
                name = Path(folder_path).name or folder_path
                if needle and needle not in f"{name} {folder_path}".casefold():
                    continue
                item = QListWidgetItem(
                    f"<b>{html.escape(name)}</b> — Folder Navigator — {html.escape(folder_path)}"
                )
                item.setData(Qt.UserRole, folder_path)
                item.setData(Qt.UserRole + 1, "folder_navigator")
                item.setIcon(folder_icon)
                item.setToolTip(folder_path)
                self.list_widget.addItem(item)
        
        # Track actual page matches before adding any create action. Pinned quick
        # targets and folder navigators are destinations, but are not search
        # matches for purposes of the dialog title or new-page affordance.
        self._has_matching_pages = bool(matching_page_paths)

        # Moving text should always make the current page's child-page option
        # explicit, even when similarly named pages exist elsewhere. If that
        # exact child already exists, its normal search result is the valid
        # destination and a create action would be misleading.
        if self._launch_mode == "move_text" and term:
            new_path = self._generate_new_page_path(term)
            if new_path not in matching_page_paths:
                parent_label = self._new_page_parent_label()
                item = QListWidgetItem(
                    f"<i>Create child page: <b>{html.escape(term)}</b> "
                    f"— under {html.escape(parent_label)}</i>"
                )
                item.setData(Qt.UserRole, new_path)
                item.setToolTip(f"Create {new_path}")
                self.list_widget.addItem(item)
        elif self._launch_mode == "insert_link" and not self._has_matching_pages and term:
            new_path = self._generate_new_page_path(term)
            item = QListWidgetItem(f"<i>Create new page: {html.escape(term)}</i>")
            item.setData(Qt.UserRole, new_path)
            self.list_widget.addItem(item)
        
        if self.list_widget.count() > 0:
            default_row = 0
            if quick_target_count and term and self.list_widget.count() > quick_target_count:
                # While searching, prefer the first real result over pinned destinations.
                default_row = quick_target_count
            self.list_widget.setCurrentRow(default_row)
        
        # Update title based on whether we have matches
        self.setWindowTitle(self._get_title())

    def _display_label(self, page: dict) -> str:
        """Format display label with search term highlighting."""
        full_path = page.get("path") or ""
        title = page.get("title") or ""
        if self._filter_prefix and full_path.startswith(self._filter_prefix):
            rel = full_path[len(self._filter_prefix) :].lstrip("/")
            rel_colon = path_to_colon("/" + rel) if rel else path_to_colon(full_path)
            display_text = rel_colon or rel or title or full_path
        else:
            pretty_path = path_to_colon(full_path)
            display_text = f"{title} — {pretty_path}" if title else pretty_path
        
        # Apply search term highlighting
        return self._highlight_search_term(display_text)
    
    def _restore_geometry(self) -> None:
        """Restore saved dialog geometry."""
        if not self._geometry_key:
            return
        saved_geometry = config.load_dialog_geometry(self._geometry_key)
        if saved_geometry:
            try:
                print(f"[Dialog] Restoring jump dialog geometry: {len(saved_geometry)} chars")
                geometry_bytes = QByteArray.fromBase64(saved_geometry.encode('ascii'))
                result = self.restoreGeometry(geometry_bytes)
                print(f"[Dialog] Jump dialog geometry restore result: {result}")
            except Exception as e:
                print(f"[Dialog] Failed to restore jump dialog geometry: {e}")
        else:
            print("[Dialog] No saved jump dialog geometry found")

    def _position_near_anchor(self) -> None:
        """Position dialog near a global cursor point, clamped to the visible screen."""
        anchor = self._anchor_global_pos
        if anchor is None:
            return
        try:
            avail = popup_available_geometry(anchor=anchor, parent=self.parentWidget() or self)
            # Prefer below-right of the cursor, with a small offset.
            desired = QPoint(anchor.x() + 12, anchor.y() + 12)
            self.move(clamp_popup_top_left(desired, self.size(), avail))
        except Exception:
            return

    def _center_on_active_screen(self) -> None:
        """Center the dialog on the screen of the active parent/anchor."""
        try:
            anchor = self._anchor_global_pos
            avail = popup_available_geometry(anchor=anchor, parent=self.parentWidget() or self)
            desired = QPoint(
                avail.center().x() - (self.width() // 2),
                avail.center().y() - (self.height() // 2),
            )
            self.move(clamp_popup_top_left(desired, self.size(), avail))
        except Exception:
            return
    
    def _save_geometry(self) -> None:
        """Save current dialog geometry."""
        if not self._geometry_key:
            return
        try:
            geometry_bytes = self.saveGeometry()
            geometry_b64 = geometry_bytes.toBase64().data().decode('ascii')
            config.save_dialog_geometry(self._geometry_key, geometry_b64)
            print(f"[Dialog] Saved jump dialog geometry: {len(geometry_b64)} chars")
        except Exception as e:
            print(f"[Dialog] Failed to save jump dialog geometry: {e}")
    
    def resizeEvent(self, event) -> None:  # type: ignore[override]
        """Handle dialog resize: save geometry with debounce."""
        super().resizeEvent(event)
        self.geometry_save_timer.start()

    def _on_remove_filter(self, link: str) -> None:
        if not self._allow_filter_removal:
            return
        if self._clear_filter_cb:
            try:
                self._clear_filter_cb()
            except Exception:
                pass
        self._filter_prefix = None
        if self.filter_banner:
            self.filter_banner.hide()
        self._refresh()
    
    def _get_title(self) -> str:
        """Generate dialog title based on launch mode and search state."""
        if self._launch_mode == "move_text":
            if not self._has_matching_pages and self.search.text().strip():
                return "Move to New Page"
            return "Move text to..."
        if self._launch_mode == "insert_link":
            if not self._has_matching_pages and self.search.text().strip():
                vault_level = self._get_current_vault_level()
                return f"Create New Page in {vault_level}"
            return "Insert Link to Page"
        if self._launch_mode == "bookmarks":
            return "Jump to Bookmark"
        return "Jump to Page"
    
    def _get_current_vault_level(self) -> str:
        """Get the current vault level (folder hierarchy) from current page path."""
        if not self._current_page_path:
            return "Vault Root"
        # Extract folder path from current page
        # Path format: /Folder1/Folder2/Page/Page.md
        parts = self._current_page_path.strip("/").split("/")
        if len(parts) <= 1:
            return "Vault Root"
        # Return parent folder (where current page lives)
        return parts[-2] if len(parts) >= 2 else "Vault Root"

    def _new_page_parent_label(self) -> str:
        """Return an unambiguous label for the page that will own a new child."""
        if not self._current_page_path:
            return "Vault Root"
        return path_to_colon(self._current_page_path) or self._current_page_path
    
    def _generate_new_page_path(self, page_name: str) -> str:
        """Generate path for a new page at the current vault level."""
        # Clean up the page name
        clean_name = page_name.strip().replace("/", "_")
        if not self._current_page_path:
            # Create at root
            return f"/{clean_name}/{clean_name}.md"
        # Get parent folder from current page path
        parts = self._current_page_path.strip("/").split("/")
        if len(parts) <= 1:
            return f"/{clean_name}/{clean_name}.md"
        # Create in same folder as current page
        parent_parts = parts[:-1]
        if not parent_parts:
            return f"/{clean_name}/{clean_name}.md"
        parent_path = "/".join(parent_parts)
        return f"/{parent_path}/{clean_name}/{clean_name}.md"
    
    def _highlight_search_term(self, text: str) -> str:
        """Highlight search term in text using HTML."""
        search_term = self.search.text().strip()
        if not search_term or len(search_term) < 2:
            # Escape HTML but don't highlight
            return html.escape(text)
        
        # Escape the text first
        escaped_text = html.escape(text)
        
        # Escape the search term for regex
        escaped_search = re.escape(search_term)
        
        # Case-insensitive highlighting with bold styling
        pattern = re.compile(f"({escaped_search})", re.IGNORECASE)
        highlighted = pattern.sub(r'<span style="font-weight: bold; font-size: 105%;">\1</span>', escaped_text)
        
        return highlighted

    @staticmethod
    def _normalize_implied_target_path(path: str | None) -> str | None:
        if not path:
            return None
        cleaned = str(path).strip()
        if not cleaned:
            return None
        if not cleaned.startswith("/"):
            cleaned = f"/{cleaned}"
        return cleaned.rstrip("/") or "/"
    
    def closeEvent(self, event) -> None:  # type: ignore[override]
        """Save dialog geometry when closing."""
        self.geometry_save_timer.stop()  # Cancel any pending save
        self._save_geometry()  # Immediate save on close
        super().closeEvent(event)
