"""Calendar tasks expose the same editing commands as the Tasks list."""
from datetime import date, timedelta
import time

import httpx
import pytest
from PySide6.QtCore import QDate, QPoint, QTimer, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMenu

from sp.app import config, indexer
from sp.app.ui.calendar_panel import CalendarPanel
from sp.app.ui.task_panel import TaskPanel
from sp.app.ui.task_quick_editor import TaskQuickEditor


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


@pytest.fixture
def calendar(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    token = config.push_active_vault_context(str(tmp_path))
    page = tmp_path / "Page" / "Page.md"
    page.parent.mkdir()
    page.write_text(f"- [ ] Overdue @work <{date.today() - timedelta(days=1)}\n"
                    "\tExisting notes\n"
                    f"- [ ] Due today @home <{date.today()}\n"
                    "- [ ] No date @work\n")
    indexer.index_page("/Page/Page.md", page.read_text())
    panel = CalendarPanel()
    monkeypatch.setattr(panel, "_refresh_now", lambda: panel._update_due_tasks([QDate.currentDate()]))
    panel._refresh_timer.timeout.disconnect()
    panel._refresh_timer.timeout.connect(panel._refresh_now)
    panel.set_vault_root(str(tmp_path))
    panel.resize(900, 700)
    qtbot.addWidget(panel)
    panel._update_due_tasks([QDate.currentDate()])
    first = next(row for row in panel._visible_items() if row.data(0, Qt.UserRole)["text"] == "Overdue")
    panel.tasks_due_list.setCurrentItem(first)
    panel.tasks_due_list.setFocus()
    try:
        yield panel, page
    finally:
        panel._mutation_refresh_timer.stop()
        panel._refresh_timer.stop()
        panel._selection_detail_timer.stop()
        panel._api_task_result_timer.stop()
        config.reset_active_vault_context(token)


@pytest.mark.parametrize("key,method", [
    (Qt.Key_E, "_open_task_editor"), (Qt.Key_F2, "_open_task_editor"),
    (Qt.Key_T, "_edit_selected_tags"), (Qt.Key_P, "_cycle_selected_priority"),
    (Qt.Key_R, "_remove_selected_task_indicators"), (Qt.Key_Delete, "_delete_selected_tasks"),
])
def test_calendar_edit_hotkeys_use_shared_task_commands(calendar, monkeypatch, key, method):
    panel, _ = calendar
    calls = []
    monkeypatch.setattr(panel, method, lambda: calls.append(True))
    QTest.keyClick(panel.tasks_due_list, key)
    assert calls == [True]


@pytest.mark.parametrize("key,role", [(Qt.Key_D, "due"), (Qt.Key_S, "start")])
def test_date_hotkeys_target_selected_task(calendar, monkeypatch, key, role):
    panel, _ = calendar
    calls = []
    monkeypatch.setattr(panel, "_open_task_date_quick_menu", lambda *args: calls.append(args))
    QTest.keyClick(panel.tasks_due_list, key)
    assert calls[0][0] == role
    assert calls[0][1][0]["task"]["text"] == "Overdue"


@pytest.mark.parametrize("vi", [True, False])
def test_arrows_and_vi_navigate_only_tasks_and_wrap(calendar, monkeypatch, vi):
    panel, _ = calendar
    monkeypatch.setattr(panel, "_is_vi_mode", lambda: vi)
    rows = panel._visible_items()
    assert len(rows) == 3
    panel.tasks_due_list.setCurrentItem(rows[0])
    QTest.keyClick(panel.tasks_due_list, Qt.Key_J if vi else Qt.Key_Down)
    assert panel.tasks_due_list.currentItem() is rows[1]
    QTest.keyClick(panel.tasks_due_list, Qt.Key_K if vi else Qt.Key_Up)
    assert panel.tasks_due_list.currentItem() is rows[0]
    QTest.keyClick(panel.tasks_due_list, Qt.Key_K if vi else Qt.Key_Up)
    assert panel.tasks_due_list.currentItem() is rows[-1]
    assert panel.tasks_due_list.hasFocus()


def test_calendar_context_menu_matches_tasks_and_tracks_right_clicked_task(calendar, qtbot, monkeypatch):
    panel, _ = calendar
    tasks = TaskPanel()
    qtbot.addWidget(tasks)
    targets = panel._collect_task_targets()
    expected = [action.text() for action in tasks._build_task_context_menu(targets).actions()]
    menu = panel._build_task_context_menu(targets)
    assert [action.text() for action in menu.actions()] == expected
    clicked = next(row for row in panel._visible_items() if row.data(0, Qt.UserRole)["text"] == "Due today")
    calls = []
    monkeypatch.setattr(panel, "_open_task_editor", lambda: calls.append(panel._current_row_data()["text"]))
    errors = []
    def execute():
        menu = QApplication.activePopupWidget()
        try:
            assert isinstance(menu, QMenu)
            next(action for action in menu.actions() if action.text().startswith("Edit Task")).trigger()
        except BaseException as exc:
            errors.append(exc)
        finally:
            if menu:
                menu.close()
    rect = panel.tasks_due_list.visualItemRect(clicked)
    x = panel.tasks_due_list.header().sectionViewportPosition(1) + 8
    QTimer.singleShot(0, execute)
    panel._open_task_date_context_menu(QPoint(x, rect.center().y()))
    if errors:
        raise errors[0]
    assert calls == ["Due today"]


def test_space_completion_updates_source_counts_and_undo(calendar):
    panel, page = calendar
    assert panel.task_summary_label.text() == "Tasks - open 3 • overdue 1"
    QTest.keyClick(panel.tasks_due_list, Qt.Key_Space)
    wait_for(lambda: panel._due_task_count == 2)
    assert "- [x] Overdue" in page.read_text()
    assert panel.task_summary_label.text() == "Tasks - open 2 • overdue 0"
    assert panel.tasks_due_list.hasFocus()
    assert panel._current_row_data()["text"] in {"Due today", "No date"}
    QTest.keyClick(panel.tasks_due_list, Qt.Key_Z, Qt.ControlModifier)
    wait_for(lambda: panel._due_task_count == 3)
    assert "- [ ] Overdue" in page.read_text()
    assert panel.task_summary_label.text() == "Tasks - open 3 • overdue 1"
    QTest.keyClick(panel.tasks_due_list, Qt.Key_Right)  # clear synthetic modifiers


def test_counts_follow_tag_filter_and_no_matching_tasks(calendar):
    panel, _ = calendar
    panel._set_task_tag_filter({"work"})
    assert panel.task_summary_label.text() == "Tasks - open 2 • overdue 1"
    panel._set_task_tag_filter({"missing"})
    assert panel.task_summary_label.text() == "Tasks - open 0 • overdue 0"


def test_edit_keeps_collapsed_sections_in_task_counts(calendar):
    panel, _ = calendar
    current = panel.tasks_due_list.currentItem()
    panel.tasks_due_list.topLevelItem(1).setExpanded(False)
    assert panel._apply_task_mutation([current.data(0, Qt.UserRole)], text="Changed")
    assert panel.tasks_due_list.currentItem() is current
    assert panel.task_summary_label.text() == "Tasks - open 3 • overdue 1"


def test_identical_refresh_keeps_existing_rows_and_collapsed_sections(calendar):
    panel, _ = calendar
    current = panel.tasks_due_list.currentItem()
    section = panel.tasks_due_list.topLevelItem(1)
    section.setExpanded(False)
    resets = []
    panel.tasks_due_list.model().modelReset.connect(lambda: resets.append(True))
    panel.refresh_tasks()
    QTest.qWait(100)
    assert resets == []
    assert panel.tasks_due_list.currentItem() is current
    assert not section.isExpanded()


def test_actual_quick_editor_saves_notes_and_keeps_task_list_focus(calendar, monkeypatch):
    panel, page = calendar
    errors = []
    def edit():
        dialog = next((w for w in panel.findChildren(TaskQuickEditor) if w.isVisible()), None)
        try:
            assert dialog is not None
            assert dialog.values()["notes"] == "\tExisting notes"
            cursor = dialog.text_edit.textCursor()
            cursor.movePosition(QTextCursor.Start)
            cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            cursor.insertText("Updated task")
            dialog.accept()
        except BaseException as exc:
            errors.append(exc)
            if dialog:
                dialog.reject()
    QTimer.singleShot(0, edit)
    QTest.keyClick(panel.tasks_due_list, Qt.Key_E)
    if errors:
        raise errors[0]
    wait_for(lambda: "Updated task" in page.read_text())
    wait_for(lambda: any(row.text(1) == "Updated task" for row in panel._visible_items()))
    assert "\tExisting notes" in page.read_text()
    wait_for(panel.tasks_due_list.hasFocus)


def test_remote_commands_use_task_mutation_api_and_notify_owner(calendar):
    panel, page = calendar
    original = page.read_text()
    requests = []
    notified = []
    panel.taskDatesWillApply.connect(lambda paths: notified.append(("before", paths)))
    panel.taskDatesApplied.connect(lambda paths: notified.append(("after", paths)))
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"paths": ["/Page/Page.md"], "undo_id": "undo-1"})
    with httpx.Client(base_url="http://remote.test", transport=httpx.MockTransport(respond)) as client:
        panel.http = client
        QTest.keyClick(panel.tasks_due_list, Qt.Key_Space)
        assert requests[0].url.path == "/api/tasks/mutate"
        assert notified == [("before", ["/Page/Page.md"]), ("after", ["/Page/Page.md"])]
        assert page.read_text() == original
        assert panel._last_undo_id == "undo-1"
        panel._refresh_timer.stop()
        panel.http = None


def test_calendar_editor_source_link_opens_task_page(calendar, qapp, monkeypatch):
    panel, page = calendar
    original = page.read_text()
    task = panel._current_row_data()
    opened = []
    panel.taskActivated.connect(lambda path, line: opened.append((path, line)))

    def follow_source(dialog):
        dialog.show()
        dialog.findChild(QLabel, "taskSourcePath").linkActivated.emit("source")
        return dialog.result()

    monkeypatch.setattr(TaskQuickEditor, "exec", follow_source)
    panel._open_task_editor()
    qapp.processEvents()
    assert opened == [(task["path"], task["line"])]
    assert page.read_text() == original


def test_date_changes_support_undo_and_selection_survives_refresh(calendar):
    panel, page = calendar
    task = panel._current_row_data()
    panel._apply_task_date_choice("due", "Tomorrow", panel._collect_task_targets())
    wait_for(lambda: f"<{date.today() + timedelta(days=1)}" in page.read_text())
    panel._update_due_tasks([QDate.currentDate()])
    assert panel._current_row_data()["text"] == task["text"]
    assert panel._last_undo_receipt
    panel._undo_last_mutation()
    wait_for(lambda: f"<{date.today() - timedelta(days=1)}" in page.read_text())


def test_bulk_completion_excludes_section_headers_and_supports_undo(calendar):
    panel, page = calendar
    original = page.read_text()
    for row in panel._visible_items():
        row.setSelected(True)
    panel.tasks_due_list.topLevelItem(0).setSelected(True)
    QTest.keyClick(panel.tasks_due_list, Qt.Key_Space)
    wait_for(lambda: panel._due_task_count == 0)
    assert page.read_text().count("- [x]") == 3
    assert panel.task_summary_label.text() == "Tasks - open 0 • overdue 0"
    panel._undo_last_mutation()
    wait_for(lambda: panel._due_task_count == 3)
    assert page.read_text() == original


def test_edit_updates_same_row_and_delays_refresh_while_keyboard_navigation_continues(calendar):
    panel, _ = calendar
    current = panel.tasks_due_list.currentItem()
    task = panel._current_row_data()
    resets = []
    panel.tasks_due_list.model().modelReset.connect(lambda: resets.append(True))
    assert panel._apply_task_mutation([task], text="Changed in place")
    assert panel.tasks_due_list.currentItem() is current
    assert current.text(1) == "Changed in place"
    assert resets == []
    QTest.keyClick(panel.tasks_due_list, Qt.Key_Up)
    next_task = panel._current_row_data()["text"]
    panel.refresh_tasks()  # Owner notification must not bypass the grace period.
    QTest.qWait(300)
    assert resets == []
    assert panel._current_row_data()["text"] == next_task
    wait_for(lambda: not panel._mutation_grace_active)
    assert len(resets) == 1
    assert panel._current_row_data()["text"] == next_task
    assert panel.tasks_due_list.hasFocus()
