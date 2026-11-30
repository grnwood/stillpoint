from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QHelpEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidget, QListWidgetItem, QTreeWidget, QTreeWidgetItem, QWidget, QVBoxLayout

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
    assert "&nbsp;&nbsp;&nbsp;&nbsp;Comment" in rendered
    for value in ("2026-11-30", "2026-12-04", "@release", "@stage_doing", "Doing", "Projects:Launch", "ACTIONABLE"):
        assert value in rendered
    assert "full task " * 30 in rendered
    assert "PAGE / LINE" in rendered
    assert ":Projects:Launch · line 1" in rendered
    assert ">LINE</td>" not in rendered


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
