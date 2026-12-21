from datetime import date, timedelta

import pytest
from PySide6.QtCore import QPoint, QRect, Qt, QThreadPool
from PySide6.QtGui import QPalette, QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QMessageBox, QTreeWidgetItem

from sp.app import config
from sp.app.ui.save_changes_dialog import SaveChangesDialog
from sp.app.ui.task_hover_preview import TaskHoverPreview, task_inspector_html
from sp.app.ui.task_quick_editor import TaskQuickEditor


@pytest.fixture(autouse=True)
def isolated_preferences(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)


def task_record(**changes):
    return dict(dict(text="Review launch", notes="\tOne note", path="/Launch/Launch.md", line=12,
                     status="todo", priority=1), **changes)


@pytest.mark.parametrize("offset,background,label", [
    (-1, "#cc0000", "OD !"), (0, "#f57900", "0d !"), (1, "#fdd835", "1d !"),
])
def test_editor_and_view_show_urgency_on_dates_and_task(qtbot, offset, background, label):
    task = task_record(due=(date.today() + timedelta(days=offset)).isoformat())
    editor = TaskQuickEditor(task)
    qtbot.addWidget(editor)
    editor.urgency_badge.ensurePolished()
    editor.due.ensurePolished()
    assert editor.urgency_badge.text() == label
    assert editor.urgency_badge.palette().color(QPalette.Window).name() == background
    assert editor.due.palette().color(QPalette.Base).name() == background
    assert editor.priority.palette().color(QPalette.Button).name() == "#fff9c4"
    document = QTextDocument()
    document.setHtml(task_inspector_html(task, "One note"))
    for text in (task["text"], task["due"], label):
        cursor = document.find(text)
        assert not cursor.isNull()
        assert cursor.charFormat().background().color().name() == background


def test_editor_colors_follow_live_date_and_priority_edits(qtbot):
    editor = TaskQuickEditor(task_record(priority=3))
    qtbot.addWidget(editor)
    assert editor.urgency_badge.text() == "!!!"
    editor.due.setText("tomorrow")
    assert editor.urgency_badge.text() == "1d !!!"
    assert "#fdd835" in editor.due.styleSheet()
    editor.due.setText("yesterday")
    assert editor.urgency_badge.text() == "OD !!!"
    assert "#cc0000" in editor.due.styleSheet()
    editor.due.setText("not a date")
    assert editor.urgency_badge.text() == "!!!"
    assert editor.due.styleSheet() == ""
    editor.due.setText("clear")
    editor.priority.setCurrentIndex(0)
    assert editor.urgency_badge.isHidden()
    assert editor.priority.styleSheet() == ""
    editor.start.setText("+1w")
    assert editor.urgency_badge.text() == ">7d"
    assert editor.text_edit.task_text() == "Review launch"
    assert editor.notes_edit.task_text() == "One note"


@pytest.mark.parametrize("vi_mode", [False, True])
@pytest.mark.parametrize("method", ["tab", "vi_chord"])
def test_editor_source_link_is_in_keyboard_focus_order(qtbot, qapp, vi_mode, method):
    opened = []
    task = task_record()
    editor = TaskQuickEditor(task, open_page=opened.append, vi_mode=vi_mode)
    qtbot.addWidget(editor)
    editor.tags.setFocus()
    if method == "tab":
        QTest.keyClick(editor.tags, Qt.Key_Tab)
    else:
        QTest.keyClick(editor.tags, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
    assert editor.source_link.hasFocus()
    QTest.keyClick(editor.source_link, Qt.Key_Enter, Qt.KeypadModifier)
    qapp.processEvents()
    assert opened == [task]
    assert not editor.isVisible()


@pytest.mark.parametrize("field", ["text_edit", "notes_edit", "source_link"])
def test_editor_vi_g_goes_to_exact_source(qtbot, qapp, field):
    opened = []
    task = task_record()
    editor = TaskQuickEditor(task, open_page=opened.append, vi_mode=True)
    qtbot.addWidget(editor)
    target = getattr(editor, field)
    target.setFocus()
    QTest.keyClick(target, Qt.Key_G)
    qapp.processEvents()
    assert opened == [task]
    assert not editor.isVisible()


@pytest.mark.parametrize("vi_mode", [False, True])
def test_g_is_text_when_editor_accepts_text(qtbot, vi_mode):
    opened = []
    editor = TaskQuickEditor(task_record(), open_page=opened.append, vi_mode=vi_mode)
    qtbot.addWidget(editor)
    editor.text_edit.setFocus()
    if vi_mode:
        QTest.keyClick(editor.text_edit, Qt.Key_I)
    QTest.keyClick(editor.text_edit, Qt.Key_G)
    assert "g" in editor.text_edit.task_text()
    assert opened == []


def test_vi_g_respects_unsaved_edit_cancel(qtbot, qapp, monkeypatch):
    opened = []
    editor = TaskQuickEditor(task_record(), open_page=opened.append, vi_mode=True)
    qtbot.addWidget(editor)
    editor.text_edit.load_task_text("Changed task")
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Cancel)
    QTest.keyClick(editor.text_edit, Qt.Key_G)
    qapp.processEvents()
    assert editor.isVisible()
    assert opened == []
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)


@pytest.fixture
def preview_setup(qtbot, qapp):
    view = QListWidget()
    qtbot.addWidget(view)
    task = task_record()
    item = QListWidgetItem(task["text"])
    item.setData(Qt.UserRole, task)
    view.addItem(item)
    view.setCurrentItem(item)
    view.setFocus()
    preview = TaskHoverPreview(view, lambda _task: "One note")
    preview.show_task(task, QRect(80, 80, 200, 40), pointer=QPoint(100, 100))
    preview._hover_timer.stop()
    QThreadPool.globalInstance().waitForDone(1000)
    qapp.processEvents()
    return view, preview, task


@pytest.mark.parametrize("key", [Qt.Key_Return, Qt.Key_Enter])
def test_preview_tab_selects_source_and_enter_opens_it(preview_setup, qtbot, qapp, key):
    view, preview, task = preview_setup
    opened = []
    preview.pageRequested.connect(opened.append)
    assert view.hasFocus()
    QTest.keyClick(view, Qt.Key_Tab)
    qapp.processEvents()
    assert preview.browser.hasFocus()
    assert preview.browser._focused_href == "task-source"
    assert preview.browser.textCursor().selectedText() == ":Launch · line 12"
    QTest.keyClick(preview.browser, key)
    assert opened == [task]
    assert not preview.isVisible()


def test_preview_keeps_keyboard_link_through_async_render_and_escape_returns(preview_setup, qapp):
    view, preview, _ = preview_setup
    QTest.keyClick(view, Qt.Key_Tab)
    preview._notes_loaded(preview._token, "Updated notes", "")
    assert preview.browser._focused_href == "task-source"
    assert preview.browser.textCursor().selectedText() == ":Launch · line 12"
    QTest.keyClick(preview.browser, Qt.Key_Backtab, Qt.ShiftModifier)
    assert preview.browser._focused_href == "task-completion"
    QTest.keyClick(preview.browser, Qt.Key_Tab)
    assert preview.browser._focused_href == "task-source"
    preview._check_pointer()
    assert preview.isVisible()
    QTest.keyClick(preview.browser, Qt.Key_Escape)
    qapp.processEvents()
    assert not preview.isVisible()
    assert view.hasFocus()


@pytest.mark.parametrize("focus_link", [False, True])
def test_preview_vi_g_opens_hovered_task(preview_setup, monkeypatch, focus_link):
    view, preview, task = preview_setup
    monkeypatch.setattr(config, "load_vi_mode_enabled", lambda: True)
    opened = []
    preview.pageRequested.connect(opened.append)
    if focus_link:
        QTest.keyClick(view, Qt.Key_Tab)
    QTest.keyClick(preview.browser if focus_link else view, Qt.Key_G)
    assert opened == [task]
    assert not preview.isVisible()


def test_task_list_vi_g_opens_current_source(qtbot, monkeypatch):
    from sp.app.ui.task_panel import TaskPanel
    panel = TaskPanel()
    qtbot.addWidget(panel)
    monkeypatch.setattr(panel, "_is_vi_mode", lambda: True)
    task = task_record()
    item = QTreeWidgetItem(["", task["text"], ""])
    item.setData(0, Qt.UserRole, task)
    panel.task_tree.addTopLevelItem(item)
    panel.task_tree.setCurrentItem(item)
    opened = []
    panel.taskActivated.connect(lambda path, line: opened.append((path, line)))
    QTest.keyClick(panel.task_tree, Qt.Key_G)
    assert opened == [(task["path"], task["line"])]


@pytest.mark.parametrize("action", ["g", "tab_enter"])
def test_task_panel_inspector_keys_target_hovered_task_not_selected_row(qtbot, qapp, monkeypatch, action):
    from sp.app.ui.task_panel import TaskPanel
    panel = TaskPanel()
    qtbot.addWidget(panel)
    monkeypatch.setattr(panel, "_is_vi_mode", lambda: True)
    selected, hovered = task_record(line=3), task_record(line=42, text="Hovered task")
    for task in (selected, hovered):
        item = QTreeWidgetItem(["", task["text"], ""])
        item.setData(0, Qt.UserRole, task)
        panel.task_tree.addTopLevelItem(item)
    panel.task_tree.setCurrentItem(panel.task_tree.topLevelItem(0))
    panel.task_tree.setFocus()
    preview = panel.task_preview
    preview.loader_factory = lambda: lambda _task: "Notes"
    preview.show_task(hovered, QRect(80, 80, 200, 40), pointer=QPoint(100, 100))
    preview._hover_timer.stop()
    QThreadPool.globalInstance().waitForDone(1000)
    qapp.processEvents()
    opened = []
    panel.taskActivated.connect(lambda path, line: opened.append((path, line)))
    if action == "g":
        QTest.keyClick(panel.task_tree, Qt.Key_G)
    else:
        QTest.keyClick(panel.task_tree, Qt.Key_Tab)
        qapp.processEvents()
        assert preview.browser.hasFocus()
        QTest.keyClick(preview.browser, Qt.Key_Return)
    assert opened == [(hovered["path"], 42)]
    assert panel.task_tree.currentItem().data(0, Qt.UserRole) == selected
