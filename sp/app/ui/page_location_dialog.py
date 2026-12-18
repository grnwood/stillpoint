"""A small, read-only location inspector shared by both editors."""
from __future__ import annotations

from dataclasses import dataclass, field
from html import escape
from pathlib import Path
import re

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontInfo, QPalette, QPainter, QPen, QTextCursor
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel, QTextBrowser, QVBoxLayout

from .task_inspector_style import task_inspector_colors
from .theme import theme_color
from .screen_positioning import clamp_popup_top_left, popup_available_geometry
from .path_utils import path_to_colon


@dataclass
class PageLocation:
    root: str
    path: str
    parents: list[str]
    current: str
    children: list[str]
    note: str = ""
    parent_paths: list[str] = field(default_factory=list)
    child_paths: list[str] = field(default_factory=list)
    root_path: str = "/"


def _clean(value):
    return " ".join(str(value).split())


def _title(source, fallback):
    for line in source.splitlines():
        match = re.match(r"^#\s+(.+?)(?:\s+#+)?\s*$", line)
        if match:
            return _clean(match.group(1))
    return _clean(fallback)


def _file_title(path, fallback=None):
    try:
        with path.open(encoding="utf-8-sig", errors="replace") as stream:
            return _title(stream.read(16384), fallback or path.stem)
    except OSError:
        return _clean(fallback or path.stem)


def _folder_page(folder):
    for suffix in (".md", ".txt"):
        page = folder / (folder.name + suffix)
        if page.is_file():
            return page
    return None


def local_page_location(root, path, source=None):
    root, path = Path(root).resolve(), Path(path).resolve()
    relative = path.relative_to(root)
    directory = path.is_dir()
    canonical = not directory and path.stem.casefold() == path.parent.name.casefold()
    root_page = canonical and relative.parts == (root.name, path.name)
    parent_parts = relative.parts[:-2] if canonical else relative.parts[:-1]
    parents, parent_paths = [], []
    folder = root
    for part in parent_parts:
        folder /= part
        page = _folder_page(folder)
        parents.append(_file_title(page) if page else _clean(part))
        parent_paths.append("/" + (page or folder).relative_to(root).as_posix())
    child_folder = path
    if not directory:
        child_folder = root if root_page else path.parent if canonical else path.with_suffix("")
    children, child_paths = [], []
    note = ""
    try:
        if child_folder.is_dir():
            for entry in sorted(child_folder.iterdir(), key=lambda item: item.name.casefold()):
                if entry.name.startswith(".") or entry.is_symlink() or (root_page and entry == path.parent):
                    continue
                if entry.is_dir():
                    page = _folder_page(entry)
                    children.append(_file_title(page) if page else _clean(entry.name) + " /")
                    child_paths.append("/" + (page or entry).relative_to(root).as_posix())
                elif entry != path and entry.is_file():
                    if entry.suffix.casefold() in {".md", ".txt"}:
                        children.append(_file_title(entry))
                    elif directory:
                        children.append(entry.name)
                    else:
                        continue
                    child_paths.append("/" + entry.relative_to(root).as_posix())
    except OSError:
        note = "Some child pages could not be read."
    if directory:
        current = path.name
    else:
        current = _title(source, path.stem) if source is not None else _file_title(path)
    root_file = _folder_page(root) or _folder_page(root / root.name)
    root_path = "/" + root_file.relative_to(root).as_posix() if root_file else "/"
    return PageLocation(root.name, relative.as_posix(), parents, current, children, note,
                        parent_paths, child_paths, root_path)


def editor_page_location(editor):
    window = editor.window()
    # Folder Navigator also supports source files, whose editor context is not
    # necessarily a vault-relative Markdown path.
    active_tab = getattr(window, "active_tab", None)
    tab = active_tab() if callable(active_tab) else None
    if tab is not None and getattr(tab, "editor", None) is editor:
        source = editor.to_markdown() if getattr(tab, "markdown", False) else None
        return local_page_location(window.root, tab.path, source)
    root = getattr(editor, "_vault_root", None)
    relative = str(getattr(editor, "_current_path", None) or "").lstrip("/")
    if not root or not relative:
        return None
    source = editor.to_markdown()
    if not getattr(editor, "_remote_mode", False):
        return local_page_location(root, Path(root) / relative, source)

    # Ask for just this level; remote and filtered vaults need not have their
    # full navigation tree loaded in the window.
    folder = Path(relative).parent
    parents = list(folder.parts[:-1])
    root_page = (Path(relative).stem == folder.name and
                 tuple(Path(relative).parts) == (Path(root).name, Path(relative).name))
    tree_path = "/" if root_page else "/" + folder.as_posix()
    known_titles, known_paths = {}, {}
    host = window
    while host is not None:
        pending = list(getattr(host, "_full_tree_data", []) or [])
        for cached in (getattr(host, "_tree_cache", {}) or {}).values():
            pending.extend(cached)
        while pending:
            node = pending.pop()
            node_path = str(node.get("path") or "").rstrip("/") or "/"
            known_titles[node_path] = _clean(
                node.get("title") or node.get("name") or "")
            if node.get("open_path"):
                known_paths[node_path] = node["open_path"]
            pending.extend(node.get("children") or [])
        host = host.parentWidget()
    parents = [known_titles.get("/" + Path(*folder.parts[:index + 1]).as_posix()) or name
               for index, name in enumerate(parents)]
    parent_paths = []
    for index in range(len(parents)):
        ancestor = Path(*folder.parts[:index + 1])
        parent_paths.append(known_paths.get("/" + ancestor.as_posix()) or
                            "/" + (ancestor / (ancestor.name + ".md")).as_posix())
    children, child_paths, note = [], [], ""
    client = getattr(editor, "_http_client", None)
    try:
        response = client.get("/api/vault/tree", params={
            "path": tree_path, "recursive": "false", "include_journal": "true",
        })
        response.raise_for_status()
        nodes = response.json().get("tree") or []
        for node in nodes:
            if (str(node.get("path", "")).rstrip("/") or "/") == tree_path:
                nodes = node.get("children") or []
                break
        for node in nodes:
            if node.get("open_path") == "/" + relative:
                continue
            children.append(_clean(node.get("title") or node.get("name") or node.get("path")))
            child_folder = Path(node.get("path") or (folder / str(node.get("name") or "")))
            child_paths.append(node.get("open_path") or
                               "/" + (child_folder / (child_folder.name + ".md")).as_posix().lstrip("/"))
    except Exception:
        note = "Child pages are unavailable."
    return PageLocation(Path(root).name, relative, parents,
                        _title(source, Path(relative).stem), children, note,
                        parent_paths, child_paths,
                        known_paths.get("/") or f"/{Path(root).name}/{Path(root).name}.md")


def location_diagram(location):
    """Return diagram lines with a marker for the active page."""
    lines = [(location.root + " /", False)]
    for depth, title in enumerate(location.parents):
        lines.append(("    " * depth + "└── " + title, False))
    depth = len(location.parents)
    lines.append(("    " * depth + "└── " + location.current + "  ◀ YOU ARE HERE", True))
    prefix = "    " * (depth + 1)
    if location.children:
        for index, title in enumerate(location.children):
            branch = "└── " if index == len(location.children) - 1 else "├── "
            lines.append((prefix + branch + title, False))
    else:
        lines.append((prefix + "└── (" + ("children unavailable" if location.note else "no child pages") + ")", False))
    return lines


class LocationTreeBrowser(QTextBrowser):
    """Read-only diagram with a movable, outlined page selection."""

    def set_pages(self, pages, current_row, activate):
        self._pages = pages
        self._activate_page = activate
        self._selected_page = next(index for index, (row, _) in enumerate(pages) if row == current_row)
        self.setAccessibleDescription("Up/Down or j/k selects a page; Enter opens it.")
        self._show_selected_page()

    def _show_selected_page(self):
        row, _ = self._pages[self._selected_page]
        cursor = QTextCursor(self.document().findBlockByNumber(row))
        self.setTextCursor(cursor)
        self.ensureCursorVisible()
        self.viewport().update()

    def keyPressEvent(self, event):
        if hasattr(self, "_pages") and event.modifiers() == Qt.NoModifier:
            key = event.key()
            if key in (Qt.Key_Up, Qt.Key_K, Qt.Key_Down, Qt.Key_J):
                step = -1 if key in (Qt.Key_Up, Qt.Key_K) else 1
                self._selected_page = max(0, min(len(self._pages) - 1, self._selected_page + step))
                self._show_selected_page()
                event.accept()
                return
            if key in (Qt.Key_Return, Qt.Key_Enter):
                self._activate_page(self._pages[self._selected_page][1])
                event.accept()
                return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not hasattr(self, "_pages"):
            return
        row, _ = self._pages[self._selected_page]
        block = self.document().findBlockByNumber(row)
        rect = self.cursorRect(QTextCursor(block))
        height = max(rect.height(), round(block.layout().boundingRect().height()))
        painter = QPainter(self.viewport())
        painter.setPen(QPen(self.palette().color(QPalette.Text), 2))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(2, rect.top(), max(0, self.viewport().width() - 4), height, 3, 3)
        painter.end()


class PageLocationDialog(QDialog):
    def __init__(self, location, parent=None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.selected_path = None
        self._link_targets = {}
        self.setWindowTitle("Where am I?")
        self.setObjectName("pageLocationDialog")
        font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        if not QFontInfo(font).fixedPitch():
            families = QFontDatabase.families()
            for family in ("Menlo", "Consolas", "DejaVu Sans Mono", "Liberation Mono", "Courier New"):
                if family in families:
                    font = QFont(family, max(10, font.pointSize()))
                    break
        self.setFont(font)
        colors = task_inspector_colors(parent or self)
        palette = self.palette()
        for role, color in ((QPalette.Window, colors.BACKGROUND), (QPalette.Base, colors.SURFACE),
                            (QPalette.Text, colors.TEXT), (QPalette.WindowText, colors.TEXT),
                            (QPalette.Button, colors.SURFACE), (QPalette.ButtonText, colors.TEXT),
                            (QPalette.Highlight, colors.ACCENT), (QPalette.HighlightedText, colors.ON_ACCENT)):
            palette.setColor(role, QColor(color))
        self.setPalette(palette)
        self.setStyleSheet(
            f"QDialog#pageLocationDialog {{ background: {colors.BACKGROUND}; "
            f"border: 1px solid {colors.DIVIDER}; border-radius: 6px; }}"
        )
        self.resize(720, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        header = QLabel("▸ LOCATION // WHERE AM I?")
        header.setStyleSheet(f"color: {colors.ACCENT}; font-weight: bold; padding: 4px 0;")
        layout.addWidget(header)
        app = QApplication.instance()
        light_palette = app is not None and app.palette().color(QPalette.Base).lightness() >= 128
        self._link_color = theme_color(
            "markdown_editor.syntax.link", "#2563eb" if light_palette else "#4fa3ff"
        ).name()
        parts = path_to_colon(location.path).split(":")
        breadcrumb_paths = []
        for index in range(len(parts) - 1):
            if index < len(location.parent_paths):
                breadcrumb_paths.append(location.parent_paths[index])
            else:
                folder = Path(*Path(location.path).parts[:index + 1])
                breadcrumb_paths.append("/" + (folder / (folder.name + ".md")).as_posix())
        breadcrumb_paths.append("/" + location.path.lstrip("/"))
        self.path_label = QLabel(":" + ":".join(
            self._page_link(part, target) for part, target in zip(parts, breadcrumb_paths)))
        self.path_label.setTextFormat(Qt.RichText)
        self.path_label.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.path_label.setOpenExternalLinks(False)
        self.path_label.linkActivated.connect(self._activate_link)
        self.path_label.setWordWrap(True)
        self.path_label.setAccessibleName("Page location breadcrumb")
        self.path_label.setStyleSheet(f"color: {colors.MUTED};")
        layout.addWidget(self.path_label)
        self.diagram = LocationTreeBrowser()
        self.diagram.setAccessibleName("Page location diagram")
        self.diagram.setFont(self.font())
        self.diagram.setLineWrapMode(QTextBrowser.NoWrap)
        self.diagram.setOpenLinks(False)
        self.diagram.setOpenExternalLinks(False)
        self.diagram.anchorClicked.connect(lambda url: self._activate_link(url.toString()))
        self.diagram.setStyleSheet(f"border: 1px solid {colors.DIVIDER}; padding: 14px;")
        # Choose the stronger contrast against the actual theme accent, including
        # custom colors whose configured on-accent text may be hard to read.
        accent = QColor(colors.ACCENT)
        channels = [accent.redF(), accent.greenF(), accent.blueF()]
        linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                  for value in channels]
        luminance = sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))
        marker_text = "#000000" if luminance > 0.179 else "#ffffff"
        rows = []
        targets = [(location.root, location.root_path)]
        targets.extend((title, location.parent_paths[index] if index < len(location.parent_paths)
                        else breadcrumb_paths[index]) for index, title in enumerate(location.parents))
        targets.append((location.current, "/" + location.path.lstrip("/")))
        targets.extend((title, location.child_paths[index] if index < len(location.child_paths) else "")
                       for index, title in enumerate(location.children))
        for index, (text, current) in enumerate(location_diagram(location)):
            if index < len(targets):
                title, target = targets[index]
                start = text.index(title)
                text = (escape(text[:start]) + self._page_link(title, target)
                        + escape(text[start + len(title):]))
            else:
                text = escape(text)
            if current:
                marker = "◀ YOU ARE HERE"
                before, _, after = text.rpartition(marker)
                text = (f'<span style="font-weight: bold;">{before}'
                        f'<span style="background-color: {accent.name()}; color: {marker_text}; '
                        f'font-size: 110%;">{marker}</span>{after}</span>')
            rows.append(text)
        family = escape(font.family(), quote=True)
        self.diagram.setHtml(f'<pre style="font-family: \'{family}\'; line-height: 160%;">' + "\n".join(rows) + "</pre>")
        pages = [(row, target) for row, (_, target) in enumerate(targets) if target]
        self.diagram.set_pages(pages, len(location.parents) + 1, self._activate_path)
        layout.addWidget(self.diagram, 1)
        if location.note:
            layout.addWidget(QLabel(location.note))
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        copy = buttons.addButton("Copy diagram", QDialogButtonBox.ActionRole)
        copy.clicked.connect(self._copy_diagram)
        layout.addWidget(buttons)
        self.diagram.setFocus()

    def _page_link(self, title, target):
        if not target:
            return escape(title)
        key = f"location:{len(self._link_targets)}"
        self._link_targets[key] = target
        return (f'<a href="{key}" style="color: {self._link_color}; text-decoration: underline;">'
                + escape(title) + "</a>")

    def _activate_link(self, link):
        target = self._link_targets.get(link)
        if target is not None:
            self._activate_path(target)

    def _activate_path(self, target):
        self.selected_path = target
        self.accept()

    def _copy_diagram(self):
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(self.diagram.toPlainText())


def show_editor_location(editor):
    try:
        location = editor_page_location(editor)
    except (OSError, ValueError):
        location = None
    if location is not None:
        window = editor.window()
        anchor_widget = editor if editor.isVisible() else window
        show_page_location(location, window, anchor_widget)


def show_page_location(location, window, anchor_widget):
    dialog = PageLocationDialog(location, window)
    center = anchor_widget.mapToGlobal(anchor_widget.rect().center())
    available = popup_available_geometry(anchor=center, parent=anchor_widget)
    dialog.resize(min(dialog.width(), available.width()), min(dialog.height(), available.height()))
    desired = center - dialog.rect().center()
    dialog.move(clamp_popup_top_left(desired, dialog.size(), available))
    dialog.exec()
    selected_path = dialog.selected_path
    dialog.deleteLater()
    if selected_path is not None:
        open_location_page(window, selected_path)


def open_location_page(window, target):
    """Use the owning editor's normal page navigation after the dialog closes."""
    if callable(getattr(window, "active_tab", None)):
        path = Path(window.root) / target.lstrip("/")
        if path.is_file():
            window.open_file(path, pinned=True)
            window._focus_tab_content(window.active_tab())
        elif path.is_dir():
            window.reveal_tree(path)
        return
    if target == "/" and callable(getattr(window, "_vault_root_page_path", None)):
        target = window._vault_root_page_path()
    if not target:
        return
    handler = getattr(window, "_open_link_in_context", None) or getattr(window, "_open_in_main", None)
    if callable(handler):
        handler(target)


def add_where_am_i_action(menu, editor):
    if editor is None or any(action.objectName() == "whereAmIAction" for action in menu.actions()):
        return
    action = menu.addAction("Where am I?")
    action.setObjectName("whereAmIAction")
    action.triggered.connect(lambda checked=False: show_editor_location(editor))
    host = editor.window()
    while host is not None:
        show_index = getattr(host, "_show_quick_vault_picker", None)
        if callable(show_index):
            index_action = menu.addAction("Vault Index")
            index_action.setObjectName("vaultIndexAction")
            index_action.triggered.connect(lambda checked=False, show=show_index: QTimer.singleShot(0, show))
            break
        host = host.parentWidget()
