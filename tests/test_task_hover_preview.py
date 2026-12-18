from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QThreadPool
from PySide6.QtGui import QHelpEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidget, QListWidgetItem, QMainWindow, QTreeWidget, QTreeWidgetItem, QWidget, QVBoxLayout

from sp.app.ui.task_hover_preview import TaskHoverPreview, read_task_notes, task_inspector_html
from sp.app.ui import task_hover_preview


def task_record():
    return {"text": "Review <API> & readiness " + "full task " * 30,
            "path": "/Projects/Launch/Launch.md", "line": 1, "status": "todo",
            "priority": 2, "tags": ["release", "stage_doing"], "starts": "2026-11-30",
            "due": "2026-12-04", "actionable": True}


def test_inspector_escapes_content_and_includes_complete_metadata():
    task = task_record()
    rendered = task_inspector_html(task, "\tComment <img src='https://example.com/image'>\n    Next line", column="Doing")
    assert "<img " not in rendered
    assert "&lt;API&gt; &amp; readiness" in rendered
    assert "Comment &lt;img" in rendered
    assert "&nbsp;&nbsp;&nbsp;&nbsp;Comment" not in rendered
    for value in ("2026-11-30", "2026-12-04", "@release", "@stage_doing", "Doing", "Projects:Launch", "ACTIONABLE"):
        assert value in rendered
    assert "full task " * 30 in rendered
    assert "PAGE / LINE" in rendered
    assert ":Projects:Launch · line 1" in rendered
    assert ">LINE</td>" not in rendered
    assert 'href="task-source"' in rendered


def test_inspector_notes_align_with_a_single_inset_and_wrap_inside_it(qtbot):
    from PySide6.QtWidgets import QTextBrowser

    browser = QTextBrowser()
    qtbot.addWidget(browser)
    browser.resize(500, 600)
    browser.setHtml(task_inspector_html(
        dict(task_record(), text="Task title"),
        "\tFirst comment\n\t\tSecond comment\n    Third comment " + "wrapped words " * 25))
    browser.show()

    def position(text):
        cursor = browser.document().find(text)
        assert not cursor.isNull()
        cursor.setPosition(cursor.selectionStart())
        return browser.cursorRect(cursor).topLeft()

    task = position("Task title")
    first, second, third = (position(text) for text in ("First comment", "Second comment", "Third comment"))
    assert first.x() == second.x() == third.x()
    assert first.x() > task.x()
    assert task.y() < first.y() < second.y() < third.y()
    cursor = browser.document().find("Third comment")
    layout = cursor.block().layout()
    assert layout.lineCount() > 1
    assert layout.lineAt(0).x() == layout.lineAt(1).x()


def test_inspector_uses_normal_application_font(qtbot, qapp):
    view = QListWidget()
    qtbot.addWidget(view)
    preview = TaskHoverPreview(view)
    qtbot.addWidget(preview)
    assert preview.font().family() == qapp.font().family()
    assert preview.browser.font().family() == qapp.font().family()


@pytest.mark.parametrize("detached", [False, True])
@pytest.mark.parametrize("status,symbol,target", [("todo", "☐", "done"), ("done", "☑", "todo")])
def test_hover_checkbox_toggles_task_via_panel_mutation(qtbot, qapp, monkeypatch, detached, status, symbol, target):
    from sp.app.ui.task_panel import TaskPanel

    panel = TaskPanel(font_size_key="task_font_size_detached" if detached else "task_font_size_tabbed")
    qtbot.addWidget(panel)
    task = dict(task_record(), text="Task title", status=status)
    changed = []
    monkeypatch.setattr(panel, "_apply_task_mutation", lambda tasks, **changes: changed.append((tasks, changes)) or True)
    preview = panel.task_preview
    preview.loader_factory = lambda: lambda _task: "Notes"
    preview.show_task(task, panel.task_tree.geometry(), pointer=QPoint(100, 100))
    preview._hover_timer.stop()
    QThreadPool.globalInstance().waitForDone(1000)
    qapp.processEvents()
    cursor = preview.browser.document().find(symbol)
    assert cursor.charFormat().anchorHref() == "task-completion"
    cursor.setPosition(cursor.selectionStart())
    preview.browser.setTextCursor(cursor)
    preview.browser.ensureCursorVisible()
    point = preview.browser.cursorRect(cursor).center() + QPoint(3, 0)
    assert preview.browser.anchorAt(point) == "task-completion"
    QTest.mouseClick(preview.browser.viewport(), Qt.LeftButton, pos=point)
    assert changed == [([task], {"status": target})]
    assert not preview.isVisible()


@pytest.mark.parametrize("detached", [False, True])
def test_task_panel_hover_source_link_activates_exact_task(qtbot, qapp, detached):
    from sp.app.panel_companion import PanelHost
    from sp.app.ui.task_panel import TaskPanel

    host = QMainWindow()
    panel = TaskPanel(font_size_key="task_font_size_detached" if detached else "task_font_size_tabbed")
    host.setCentralWidget(panel)
    host.resize(720, 680)
    qtbot.addWidget(host)
    opened = []
    if detached:
        bridge = SimpleNamespace(panel=panel, request=lambda *args: opened.append(args))
        panel.taskActivated.connect(lambda *args: PanelHost._activate(bridge, "task", args))
    else:
        panel.taskActivated.connect(lambda path, line: opened.append((path, line)))
    task = dict(task_record(), text="Second task", path="/Projects/R&D/R&D.md", line=19)
    preview = panel.task_preview
    preview.loader_factory = lambda: lambda _task: "Task notes"
    preview.show_task(task, panel.task_tree.geometry(), pointer=QPoint(100, 100))
    preview._hover_timer.stop()
    QThreadPool.globalInstance().waitForDone(1000)
    qapp.processEvents()
    cursor = preview.browser.document().find(":Projects:R&D")
    assert not cursor.isNull()
    assert cursor.charFormat().anchorHref() == "task-source"
    cursor.setPosition(cursor.selectionStart() + 2)
    preview.browser.setTextCursor(cursor)
    preview.browser.ensureCursorVisible()
    point = preview.browser.cursorRect(cursor).center()
    assert preview.browser.anchorAt(point) == "task-source"
    QTest.mouseClick(preview.browser.viewport(), Qt.LeftButton, pos=point)
    if detached:
        assert opened == [("activate", "task", [task["path"], 19], "keyboard")]
    else:
        assert opened == [(task["path"], 19)]
    assert not preview.isVisible()


@pytest.mark.parametrize("remote", [False, True])
def test_hover_notes_use_task_indentation_and_never_create_pages(tmp_path, remote):
    task = dict(task_record(), text="Parent", path="/Page/Page.md")
    content = "☐ Parent\n\tOwn note\n    Another note\n\t☐ Child\n\t\tChild note\nParagraph\n"
    page = tmp_path / "Page/Page.md"
    page.parent.mkdir()
    page.write_text(content)
    def get(path, params):
        assert path == "/api/file/raw"
        assert params == {"path": task["path"]}
        return SimpleNamespace(raise_for_status=lambda: None, content=content.encode())
    assert read_task_notes(task, root=tmp_path, client=SimpleNamespace(get=get) if remote else None) == "\tOwn note\n    Another note"
    assert page.read_text() == content
    if not remote:
        missing = dict(task, path="/Page/Missing.md")
        with pytest.raises((FileNotFoundError, ValueError)):
            read_task_notes(missing, root=tmp_path)
        assert not (page.parent / "Missing.md").exists()


@pytest.mark.parametrize("tree", [False, True])
@pytest.mark.parametrize("fullscreen", [False, True])
def test_hover_popup_is_shared_scrollable_and_does_not_change_selection(qtbot, qapp, tree, fullscreen):
    host = QWidget()
    layout = QVBoxLayout(host)
    view = QTreeWidget() if tree else QListWidget()
    layout.addWidget(view)
    host.resize(420, 350)
    qtbot.addWidget(host)
    if fullscreen:
        host.showFullScreen()
    task = task_record()
    if tree:
        item = QTreeWidgetItem([task["text"]])
        item.setData(0, Qt.UserRole, task)
        view.addTopLevelItem(item)
    else:
        item = QListWidgetItem(task["text"])
        item.setData(Qt.UserRole, task)
        view.addItem(item)
    view.setCurrentItem(item)
    view.setFocus()
    notes = "\tA comment\n" + "\tLong note\n" * 100
    preview = TaskHoverPreview(view, lambda _task: notes)
    point = view.visualItemRect(item).center()
    event = QHelpEvent(QEvent.ToolTip, point, view.viewport().mapToGlobal(point))
    QApplication.sendEvent(view.viewport(), event)
    preview._hover_timer.stop()
    for _ in range(100):
        qapp.processEvents()
        if "A comment" in preview.browser.toPlainText():
            break
        QTest.qWait(5)
    assert preview.isVisible()
    assert view.currentItem() is item
    assert view.hasFocus()
    assert task["text"].strip() in preview.browser.toPlainText()
    assert "A comment" in preview.browser.toPlainText()
    assert preview.browser.verticalScrollBar().maximum() > 0
    # A stale result for the preceding card must not overwrite this card.
    before = preview.browser.toPlainText()
    preview._notes_loaded(preview._token - 1, "Wrong card", "")
    assert preview.browser.toPlainText() == before
    QTest.keyClick(view, Qt.Key_Down)
    assert not preview.isVisible()


def test_hover_notes_error_keeps_task_details_visible(qtbot, qapp):
    view = QListWidget()
    qtbot.addWidget(view)
    def unavailable(_task):
        raise OSError("offline")
    preview = TaskHoverPreview(view, unavailable)
    preview.show_task(task_record(), view.geometry())
    preview._hover_timer.stop()
    for _ in range(100):
        qapp.processEvents()
        if "Notes unavailable" in preview.browser.toPlainText():
            break
        QTest.qWait(5)
    assert "Notes unavailable" in preview.browser.toPlainText()
    assert "2026-12-04" in preview.browser.toPlainText()
    preview.hide()


@pytest.mark.parametrize("left", [0, -1920])
@pytest.mark.parametrize("x,y", [(100, 100), (1800, 100), (100, 950), (1800, 950), (940, 530)])
def test_preview_placement_tracks_pointer_quadrant_and_monitor(qtbot, monkeypatch, left, x, y):
    bounds = QRect(left, 0, 1920, 1080)
    pointer = QPoint(left + x, y)
    anchors = []
    def available(*, anchor, parent):
        anchors.append(anchor)
        return bounds
    monkeypatch.setattr(task_hover_preview, "popup_available_geometry", available)
    view = QListWidget()
    qtbot.addWidget(view)
    preview = TaskHoverPreview(view, lambda _task: "A note")
    preview.show_task(task_record(), QRect(left, y - 10, 1900, 30), pointer=pointer)
    preview._hover_timer.stop()
    preview._notes_loaded(preview._token, "A long note\n" * 100, "")
    assert anchors == [pointer, pointer]
    assert bounds.contains(preview.geometry())
    if x <= bounds.width() // 2:
        assert preview.x() > pointer.x()
    else:
        assert preview.x() + preview.width() < pointer.x()
    if y <= bounds.height() // 2:
        assert preview.y() > pointer.y()
    else:
        assert preview.y() + preview.height() < pointer.y()
    preview.hide()


def test_preview_header_and_labels_use_editor_link_color(qapp, qtbot, monkeypatch):
    from PySide6.QtGui import QPalette, QTextDocument
    from PySide6.QtWidgets import QLabel
    from sp.app.ui import theme

    original = theme.theme_value
    monkeypatch.setattr(theme, "theme_value", lambda key, default=None:
                        "#85c7ff" if key == "markdown_editor.syntax.link" else original(key, default))
    view = QListWidget()
    qtbot.addWidget(view)
    preview = TaskHoverPreview(view)
    qtbot.addWidget(preview)
    preview.ensurePolished()
    header = preview.findChild(QLabel)
    header.ensurePolished()
    assert header.palette().color(QPalette.WindowText).name() == "#85c7ff"
    document = QTextDocument()
    document.setHtml(task_inspector_html(task_record(), "Notes"))
    for label in ("TASK", "NOTES", "STATUS", "PAGE / LINE"):
        cursor = document.find(label)
        assert cursor.charFormat().foreground().color().name() == "#85c7ff"


@pytest.mark.parametrize("priority", [1, 2, 3])
def test_preview_priority_uses_task_list_colors(qapp, priority):
    from PySide6.QtGui import QTextDocument
    from sp.app.ui.task_style import priority_brush

    task = dict(task_record(), priority=priority, due="", starts="")
    document = QTextDocument()
    document.setHtml(task_inspector_html(task, ""))
    cursor = document.find("!" * priority)
    assert not cursor.isNull()
    fmt = cursor.charFormat()
    colors = priority_brush(priority)
    assert fmt.background().color() == colors["bg"]
    assert fmt.foreground().color() == colors["fg"]
    assert "/  " + str(priority) not in document.toPlainText()


@pytest.mark.parametrize("status,expected", [("todo", "☐ OPEN"), ("done", "☑ CLOSED")])
def test_preview_status_includes_checkbox_icon(status, expected):
    from PySide6.QtGui import QTextDocument

    document = QTextDocument()
    document.setHtml(task_inspector_html(dict(task_record(), status=status), ""))
    assert expected in document.toPlainText()


def test_preview_priority_matches_overdue_task_list(qapp):
    from datetime import date, timedelta
    from PySide6.QtGui import QTextDocument
    from sp.app.ui.task_style import due_colors_from_task, priority_time_label

    task = dict(task_record(), priority=1, due=(date.today() - timedelta(days=1)).isoformat())
    document = QTextDocument()
    document.setHtml(task_inspector_html(task, ""))
    text, overdue = priority_time_label(task)
    cursor = document.find(text)
    assert not cursor.isNull()
    foreground, background = due_colors_from_task(task)
    assert cursor.charFormat().background().color() == background
    assert cursor.charFormat().foreground().color() == foreground
    assert cursor.charFormat().fontUnderline()
