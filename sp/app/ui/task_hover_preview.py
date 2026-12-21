"""Shared, non-activating task inspector for lists and boards."""
from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, QEvent, QPoint, QRect, Qt, QUrl, Signal
from PySide6.QtGui import QCursor, QTextCursor, QTextOption
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QTextBrowser, QTreeWidget, QVBoxLayout

from sp.app import config
from sp.app.task_mutations import TaskMutationTarget, task_editor_notes
from sp.app.task_hierarchy import task_ancestors_from_content
from sp.app.task_notes import flat_note_text
from sp.server.adapters import files
from .screen_positioning import popup_available_geometry, clamp_popup_top_left
from .task_style import priority_time_label, due_colors_from_task, task_semantic_colors
from .task_inspector_style import task_inspector_colors, task_source_location, task_label_color, task_checkbox_color
from .theme import theme_value


def _read_task_content(task, *, root=None, client=None):
    if client is not None:
        response = client.get("/api/file/raw", params={"path": task["path"]})
        response.raise_for_status()
        content = response.content.decode("utf-8")
    elif root is not None:
        content = files.read_file(Path(root), task["path"], create_missing=False)
    else:
        raise ValueError("No vault is open")
    return content


def read_task_notes(task, *, root=None, client=None):
    content = _read_task_content(task, root=root, client=client)
    return task_editor_notes(content, TaskMutationTarget(
        task["path"], int(task["line"]), task["text"], task["status"]))


def read_task_details(task, *, root=None, client=None):
    content = _read_task_content(task, root=root, client=client)
    notes = task_editor_notes(content, TaskMutationTarget(
        task["path"], int(task["line"]), task["text"], task["status"]))
    return {"notes": notes, "ancestors": task_ancestors_from_content(content, task)}


def _value_html(value):
    lines = str(value).expandtabs(4).splitlines() or [""]
    return "<br/>".join(
        "&nbsp;" * (len(line) - len(line.lstrip(" "))) + html.escape(line.lstrip(" "))
        for line in lines
    )


def task_inspector_html(task, notes, *, column="", error="", colors=None):
    inspector = colors or task_inspector_colors()
    label_color = task_label_color()
    priority = max(0, min(int(task.get("priority") or 0), 3))
    priority_text, overdue = priority_time_label(dict(task, priority=priority))
    priority_colors = task_semantic_colors(task)
    priority_bg = priority_colors["bg"] if priority_colors else None
    priority_fg = priority_colors["fg"] if priority_colors else None
    due_colors = due_colors_from_task(task)
    priority_style = "font-weight:bold;"
    if priority_bg is not None:
        priority_style += f"background-color:{priority_bg.name()};"
    if priority_fg is not None:
        priority_style += f"color:{priority_fg.name()};"
    if overdue:
        priority_style += "text-decoration:underline;"
    task_style = (f"background-color:{priority_bg.name()};color:{priority_fg.name()};"
                  if priority_colors else "")
    due_style = (f"background-color:{due_colors[1].name()};color:{due_colors[0].name()};font-weight:bold;"
                 if due_colors else "")
    done = task.get("status") == "done"
    checkbox_color = task_checkbox_color(inspector.BACKGROUND)
    checkbox_font = html.escape(str(theme_value("markdown_editor.syntax.checkbox_font", "Segoe UI Symbol")), quote=True)
    checkbox = (
        f'<a href="task-completion" title="{"Reopen task" if done else "Mark task complete"}" '
        f'style="font-family:{checkbox_font}; font-size:18px; color:{checkbox_color}; text-decoration:none;">'
        + ("☑" if done else "☐") + "</a>"
    )

    rows = [
        ("TASK", task.get("text") or "—"),
        ("NOTES", error or notes or "—"),
        ("STATUS", "☑ CLOSED" if task.get("status") == "done" else "☐ OPEN"),
        ("PRIORITY", priority_text or "None"),
    ]
    if task.get("ancestors"):
        rows.insert(0, ("PARENT", " › ".join(str(parent["text"]) for parent in task["ancestors"])))
    if column:
        rows.append(("COLUMN", column))
    rows.extend([
        ("TAGS", "  ".join("@" + str(tag).lstrip("@") for tag in task.get("tags", [])) or "—"),
        ("START", task.get("starts") or task.get("start") or "—"),
        ("DUE", task.get("due") or "—"),
    ])
    if "actionable" in task:
        rows.append(("ACTIONABLE", "Yes" if task["actionable"] else "No"))
    rows.append(("PAGE / LINE", task_source_location(task)))
    return '<table width="100%" cellspacing="0" cellpadding="5">' + "".join(
        f'<tr><td width="100" valign="top" style="color:{label_color}; border-bottom:1px solid {inspector.DIVIDER};">'
        + key + f'</td><td valign="top" style="color:{inspector.TEXT}; border-bottom:1px solid {inspector.DIVIDER};">'
        + (f'<span style="{priority_style}">&nbsp;{_value_html(value)}&nbsp;</span>'
           if key == "PRIORITY" and (priority or priority_text) else
           f'<table cellspacing="0" cellpadding="0"><tr><td width="26" valign="top">{checkbox}</td>'
           f'<td valign="top"><span style="{task_style}">{_value_html(value)}</span></td></tr></table>'
           if key == "TASK" else
           f'<table width="100%" cellspacing="0" cellpadding="0"><tr>'
           f'<td width="44" style="border-left:1px solid {inspector.DIVIDER};">&nbsp;</td>'
           f'<td valign="top">{_value_html(flat_note_text(value))}</td></tr></table>'
           if key == "NOTES" else
           f'<span style="font-family:sans-serif; font-size:16px;">{value[0]}</span>{_value_html(value[1:])}'
           if key == "STATUS" else
           f'<span style="{due_style}">&nbsp;{_value_html(value)}&nbsp;</span>'
           if key == "DUE" and due_colors else
           f'<a href="task-source" style="color:{label_color};">{_value_html(value)}</a>'
           if key == "PAGE / LINE" and task.get("path") else
           " › ".join(f'<a href="task-ancestor:{i}" style="color:{label_color};">{_value_html(parent["text"])}</a>'
                      for i, parent in enumerate(task["ancestors"]))
           if key == "PARENT" else _value_html(value))
        + "</td></tr>" for key, value in rows
    ) + "</table>"


class _InspectorBrowser(QTextBrowser):
    """Make the inspector's source and action links explicit keyboard targets."""

    def link_ranges(self):
        links = []
        block = self.document().begin()
        while block.isValid():
            fragment_iterator = block.begin()
            while not fragment_iterator.atEnd():
                fragment = fragment_iterator.fragment()
                href = fragment.charFormat().anchorHref()
                if href:
                    start, end = fragment.position(), fragment.position() + fragment.length()
                    if links and links[-1][0] == href and links[-1][2] == start:
                        links[-1] = (href, links[-1][1], end)
                    else:
                        links.append((href, start, end))
                fragment_iterator += 1
            block = block.next()
        return links

    def focus_link(self, href):
        for target, start, end in self.link_ranges():
            if target == href:
                cursor = QTextCursor(self.document())
                cursor.setPosition(start)
                cursor.setPosition(end, QTextCursor.KeepAnchor)
                self.setTextCursor(cursor)
                self.ensureCursorVisible()
                self._focused_href = href
                return True
        return False

    def focusNextPrevChild(self, forward):
        links = [href for href, _, _ in self.link_ranges()]
        current = getattr(self, "_focused_href", None)
        if links:
            index = links.index(current) if current in links else (-1 if forward else 0)
            return self.focus_link(links[(index + (1 if forward else -1)) % len(links)])
        return super().focusNextPrevChild(forward)

    def keyPressEvent(self, event):
        target = getattr(self, "_focused_href", None)
        if (target and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space)
                and not (event.modifiers() & ~Qt.KeypadModifier)):
            if not event.isAutoRepeat():
                self.anchorClicked.emit(QUrl(target))
            event.accept()
            return
        super().keyPressEvent(event)


class _NotesSignals(QObject):
    loaded = Signal(int, str, str, dict)


class _NotesRequest(QRunnable):
    def __init__(self, signals, token, loader, task):
        super().__init__()
        self.signals, self.token, self.loader, self.task = signals, token, loader, task

    def run(self):
        context = {}
        try:
            result = self.loader(self.task)
            if isinstance(result, dict):
                notes = str(result.get("notes") or "")
                context = {"ancestors": result.get("ancestors", [])}
            else:
                notes = result
            error = ""
        except Exception:
            notes, error = "", "Notes unavailable. Refresh the task or check the vault connection."
        try:
            self.signals.loaded.emit(self.token, notes, error, context)
        except RuntimeError:
            pass  # The source window was closed while reading its notes.


class TaskHoverPreview(QFrame):
    pageRequested = Signal(dict)
    completionRequested = Signal(dict)

    def __init__(self, view, notes_loader=None, column_label=None, *, loader_factory=None):
        super().__init__(view, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus)
        self.view, self.notes_loader, self.column_label = view, notes_loader, column_label
        self._viewport = view.viewport()
        self.loader_factory = loader_factory
        self._token = 0
        self._keyboard_active = False
        self._promoting = False
        self.setObjectName("taskHoverPreview")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAccessibleName("Task details")
        self._apply_style()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 10)
        header = QLabel("▸ TASK // INSPECT")
        header.setToolTip("Tab selects page/line · Enter opens · g goes to task in vi mode · Esc returns to the list")
        layout.addWidget(header)
        self.browser = _InspectorBrowser()
        self.browser.setFont(self.font())
        self.browser.setFocusPolicy(Qt.NoFocus)
        self.browser.setOpenLinks(False)
        self.browser.setOpenExternalLinks(False)
        self.browser.anchorClicked.connect(self._open_source_page)
        self.browser.installEventFilter(self)
        self.browser.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        layout.addWidget(self.browser)
        self._signals = _NotesSignals(self)
        self._signals.loaded.connect(self._notes_loaded)
        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(150)
        self._hover_timer.timeout.connect(self._check_pointer)
        self._viewport.installEventFilter(self)
        view.installEventFilter(self)
        for bar in (view.verticalScrollBar(), view.horizontalScrollBar()):
            bar.valueChanged.connect(self.hide)
        view.model().modelReset.connect(self.hide)
        view.model().rowsRemoved.connect(self.hide)

    def _open_source_page(self, url):
        target = url.toString()
        if target.startswith("task-ancestor:"):
            number = target.partition(":")[2]
            ancestors = self._task.get("ancestors", [])
            if number.isdigit() and int(number) < len(ancestors):
                parent = dict(ancestors[int(number)])
                self.hide()
                self.pageRequested.emit(parent)
            return
        if target in ("task-source", "task-completion") and self._task.get("path"):
            task = dict(self._task)
            self.hide()
            if target == "task-source":
                self.pageRequested.emit(task)
            else:
                self.completionRequested.emit(task)

    def _apply_style(self):
        inspector = self._inspector_colors = task_inspector_colors(self.view)
        self.setFont(QApplication.font())
        if hasattr(self, "browser"):
            self.browser.setFont(self.font())
        self.setStyleSheet(
            f"QFrame#taskHoverPreview {{ background:{inspector.BACKGROUND}; border:1px solid {inspector.ACCENT}; border-radius:8px; }}"
            f"QLabel {{ color:{task_label_color()}; background:transparent; border:none; padding:3px; font-weight:bold; }}"
            f"QTextBrowser {{ background:{inspector.SURFACE}; color:{inspector.TEXT}; border:none; }}"
        )

    def eventFilter(self, obj, event):
        if self.isVisible() and event.type() == QEvent.KeyPress:
            modifiers = event.modifiers() & ~Qt.KeypadModifier
            if event.key() == Qt.Key_G and not modifiers and self._vi_mode_enabled():
                if not event.isAutoRepeat():
                    self._open_source_page(QUrl("task-source"))
                event.accept()
                return True
            if obj in (self.view, self._viewport) and event.key() == Qt.Key_Tab and not modifiers:
                self._focus_source_link()
                event.accept()
                return True
            if obj is self.browser:
                if event.key() == Qt.Key_Escape:
                    self.hide()
                    self.view.window().activateWindow()
                    self.view.setFocus(Qt.BacktabFocusReason)
                    event.accept()
                    return True
                return False
        if obj is self.browser:
            return False
        if obj is self._viewport and event.type() == QEvent.ToolTip:
            item = self.view.itemAt(event.pos())
            task = item.data(0, Qt.UserRole) if isinstance(self.view, QTreeWidget) and item else item.data(Qt.UserRole) if item else None
            if task and task.get("status") in ("todo", "done") and task.get("path"):
                rect = self.view.visualItemRect(item).intersected(self.view.viewport().rect())
                rect.moveTopLeft(self.view.viewport().mapToGlobal(rect.topLeft()))
                self.show_task(task, rect, pointer=event.globalPos())
                event.accept()
                return True
            self.hide()
        if event.type() in (QEvent.Hide, QEvent.KeyPress, QEvent.MouseButtonPress, QEvent.Wheel):
            self.hide()
        return False

    def _vi_mode_enabled(self):
        owner = self.view
        while owner is not None:
            if hasattr(owner, "_is_vi_mode"):
                return owner._is_vi_mode()
            owner = owner.parentWidget()
        return config.load_vi_mode_enabled()

    def _focus_source_link(self):
        self._keyboard_active = True
        self._hover_timer.stop()
        self._promoting = True
        try:
            self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint)
            self.show()
            self.activateWindow()
            self.browser.setFocusPolicy(Qt.StrongFocus)
            self.browser.setFocus(Qt.TabFocusReason)
            self.browser.focus_link("task-source")
        finally:
            self._promoting = False

    def show_task(self, task, anchor, *, pointer=None):
        # Hosts can add command filters after constructing the preview. While
        # inspecting, its keys must target the hovered task rather than the
        # list's independently selected row.
        self.view.installEventFilter(self)
        self._viewport.installEventFilter(self)
        self._keyboard_active = False
        self.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus)
        self.browser.setFocusPolicy(Qt.NoFocus)
        self.browser._focused_href = None
        self._apply_style()
        self._token += 1
        self._task, self._anchor = dict(task), QRect(anchor)
        self._pointer = QPoint(pointer) if pointer is not None else self._anchor.center()
        self._column = self.column_label(task) if self.column_label else ""
        self._render("Loading notes…")
        self.show()
        self._hover_timer.start()
        loader = self.loader_factory() if self.loader_factory else self.notes_loader
        QThreadPool.globalInstance().start(_NotesRequest(
            self._signals, self._token, loader, dict(task)))

    def _render(self, notes, error=""):
        focused_link = getattr(self.browser, "_focused_href", None) if self._keyboard_active else None
        self.browser.setHtml(task_inspector_html(self._task, notes, column=self._column, error=error, colors=self._inspector_colors))
        bounds = popup_available_geometry(anchor=self._pointer, parent=self.view)
        right_side = self._pointer.x() <= bounds.center().x()
        below = self._pointer.y() <= bounds.center().y()
        horizontal_room = (bounds.right() - self._pointer.x() if right_side else self._pointer.x() - bounds.left()) - 28
        vertical_room = (bounds.bottom() - self._pointer.y() if below else self._pointer.y() - bounds.top()) - 28
        width = max(1, min(580, horizontal_room))
        self.browser.document().setTextWidth(max(1, width - 40))
        height = min(round(self.browser.document().size().height()) + 62, vertical_room)
        self.resize(width, max(1, height))
        x = self._pointer.x() + 16 if right_side else self._pointer.x() - width - 16
        y = self._pointer.y() + 16 if below else self._pointer.y() - self.height() - 16
        self.move(clamp_popup_top_left(QPoint(x, y), self.size(), bounds, margin=12))
        if focused_link:
            self.browser.focus_link(focused_link)

    def _notes_loaded(self, token, notes, error, context=None):
        if token == self._token and self.isVisible():
            self._task.update(context or {})
            self._render(notes, error)

    def _check_pointer(self):
        if self._keyboard_active:
            return
        point = QCursor.pos()
        if (not self.view.isVisible() or not (
                self.frameGeometry().contains(point) or self._anchor.adjusted(-14, -14, 14, 14).contains(point))):
            self.hide()

    def hideEvent(self, event):
        if not self._promoting:
            self._token += 1
            self._hover_timer.stop()
            self._keyboard_active = False
        super().hideEvent(event)

    def event(self, event):
        if (event.type() == QEvent.WindowDeactivate and getattr(self, "_keyboard_active", False)
                and not self._promoting):
            self.hide()
        return super().event(event)
