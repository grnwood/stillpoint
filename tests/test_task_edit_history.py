import json

import httpx
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QTableWidget

from sp.app import config, indexer
from sp.app.task_history import TaskEdit, TaskEditHistory
from sp.app.ui.task_panel import TaskPanel
from sp.server import api


@pytest.fixture
def history_panel(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    root = tmp_path / "vault"
    page = root / "Tasks/Tasks.md"
    page.parent.mkdir(parents=True)
    page.write_text("☐ Initial task\n")
    token = config.push_active_vault_context(str(root))
    indexer.index_page("/Tasks/Tasks.md", page.read_text())
    panel = TaskPanel()
    qtbot.addWidget(panel)
    panel.vault_root = str(root)
    errors = []
    monkeypatch.setattr(panel, "_show_mutation_error", errors.append)
    yield panel, page, errors
    config.reset_active_vault_context(token)


def current_task(page):
    return dict(indexer.extract_tasks("/Tasks/Tasks.md", page.read_text())[0], path="/Tasks/Tasks.md")


def test_history_buffer_has_ten_entries_and_new_edits_discard_redo():
    history = TaskEditHistory()
    for index in range(12):
        history.record(TaskEdit(str(index), []))
    assert [entry.description for entry in history.entries] == [str(index) for index in range(2, 12)]
    history.moved()
    history.moved()
    assert history.pending(redo=True).description == "10"
    history.record(TaskEdit("Branch", []))
    assert history.pending(redo=True) is None
    assert history.entries[-1].description == "Branch"


@pytest.mark.parametrize("remote", [False, True])
def test_task_list_undo_redo_ten_edits_and_branch(history_panel, monkeypatch, remote):
    panel, page, errors = history_panel
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: None)
    monkeypatch.setattr(api, "_get_vault_root", lambda: page.parent.parent)
    monkeypatch.setattr(api, "_clear_task_cache", lambda: None)
    requests = []
    def server(request):
        path = request.url.path
        requests.append(path)
        if path == "/api/tasks/mutate":
            result = api.api_mutate_tasks(api.TaskMutationPayload(**json.loads(request.content)), user=None)
        elif path.startswith("/api/tasks/undo/"):
            result = api.api_undo_task_mutation(path.rsplit("/", 1)[-1], user=None)
        elif path.startswith("/api/tasks/redo/"):
            result = api.api_redo_task_mutation(path.rsplit("/", 1)[-1], user=None)
        else:
            raise AssertionError(path)
        return httpx.Response(200, json=result)
    if remote:
        client = httpx.Client(base_url="http://test", transport=httpx.MockTransport(server))
        panel._http_client = client
    try:
        for number in range(1, 13):
            assert panel._apply_task_mutation([current_task(page)], text=f"Task {number}")
        history = panel._task_edit_history()
        assert len(history.entries) == 10 and history.cursor == 10
        for _ in range(11):
            panel._undo_last_mutation()
        assert page.read_text() == "☐ Task 2\n"
        assert history.cursor == 0
        for _ in range(11):
            panel._redo_last_mutation()
        assert page.read_text() == "☐ Task 12\n"
        assert history.cursor == 10
        panel._undo_last_mutation()
        panel._undo_last_mutation()
        assert panel._apply_task_mutation([current_task(page)], text="Branch")
        panel._redo_last_mutation()
        assert page.read_text() == "☐ Branch\n"
        assert history.pending(redo=True) is None
        assert errors == []
        if remote:
            assert sum("/undo/" in path for path in requests) == 12
            assert sum("/redo/" in path for path in requests) == 10
    finally:
        if remote:
            client.close()


def test_completion_can_be_undone_after_its_row_disappears(history_panel):
    panel, page, errors = history_panel
    panel.show_completed.setChecked(False)
    panel._refresh_tasks()
    item = next(item for item in panel._visible_items() if item.data(0, Qt.UserRole).get("text") == "Initial task")
    panel.task_tree.setCurrentItem(item)
    panel.task_tree.setFocus()
    QTest.keyClick(panel.task_tree, Qt.Key_Space)
    panel._finish_mutation_grace()
    assert page.read_text() == "☑ Initial task\n"
    QTest.keyClick(panel.task_tree, Qt.Key_Z, Qt.MetaModifier)
    assert page.read_text() == "☐ Initial task\n"
    assert any(item.data(0, Qt.UserRole).get("text") == "Initial task" for item in panel._visible_items())
    QTest.keyClick(panel.task_tree, Qt.Key_Y, Qt.MetaModifier)
    assert page.read_text() == "☑ Initial task\n"
    assert errors == []


def test_history_preserves_external_edits_and_does_not_advance_on_conflict(history_panel, monkeypatch):
    panel, page, errors = history_panel
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: None)
    assert panel._apply_task_mutation([current_task(page)], status="done")
    page.write_text(page.read_text() + "External edit\n")
    expected = page.read_text()
    panel._undo_last_mutation()
    assert page.read_text() == expected
    assert panel._task_edit_history().cursor == 1
    assert len(errors) == 1


def test_redo_preserves_external_edits(history_panel, monkeypatch):
    panel, page, errors = history_panel
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: None)
    assert panel._apply_task_mutation([current_task(page)], priority=2)
    panel._undo_last_mutation()
    page.write_text(page.read_text() + "External edit\n")
    panel._redo_last_mutation()
    assert "!!" not in page.read_text()
    assert panel._task_edit_history().cursor == 0
    assert errors


def test_task_history_clears_when_vault_changes(history_panel, monkeypatch, tmp_path):
    panel, page, errors = history_panel
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: None)
    assert panel._apply_task_mutation([current_task(page)], priority=1)
    panel.vault_root = str(tmp_path / "other-vault")
    panel._undo_last_mutation()
    assert page.read_text() == "☐ Initial task !\n"
    assert panel._task_edit_history().entries == []
    assert not panel._last_undo_id and not panel._last_undo_receipt
    assert not errors


@pytest.mark.parametrize("key,modifiers,action", [
    (Qt.Key_Z, Qt.ControlModifier, "undo"), (Qt.Key_Z, Qt.MetaModifier, "undo"),
    (Qt.Key_Y, Qt.ControlModifier, "redo"), (Qt.Key_Y, Qt.MetaModifier, "redo"),
    (Qt.Key_Z, Qt.MetaModifier | Qt.ShiftModifier, "redo"),
    (Qt.Key_U, Qt.NoModifier, "undo"), (Qt.Key_Y, Qt.NoModifier, "redo"),
])
def test_task_history_shortcuts_are_scoped_to_task_list(history_panel, monkeypatch, key, modifiers, action):
    panel, _, _ = history_panel
    calls = []
    monkeypatch.setattr(panel, "_is_vi_mode", lambda: True)
    monkeypatch.setattr(panel, "_undo_last_mutation", lambda: calls.append("undo"))
    monkeypatch.setattr(panel, "_redo_last_mutation", lambda: calls.append("redo"))
    QTest.keyClick(panel.task_tree, key, modifiers)
    assert calls == [action]
    calls.clear()
    panel.search.setFocus()
    QTest.keyClick(panel.search, key, modifiers)
    assert calls == []


def test_h_shows_ten_read_only_history_rows_with_undone_state(history_panel, monkeypatch):
    panel, page, _ = history_panel
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: None)
    for number in range(12):
        assert panel._apply_task_mutation([current_task(page)], text=f"Task {number}")
    panel._undo_last_mutation()
    QTest.keyClick(panel.task_tree, Qt.Key_H)
    dialog = panel._task_history_dialog
    table = dialog.findChild(QTableWidget)
    assert dialog.isVisible()
    assert table.rowCount() == 10
    assert table.editTriggers() == QAbstractItemView.NoEditTriggers
    assert "Task 11" in table.item(0, 1).text()
    assert table.item(0, 2).text() == "Undone"
    assert table.item(1, 2).text() == "Applied"
    menu = panel._build_task_context_menu([{"task": current_task(page)}])
    assert any(action.text().startswith("Redo Last Change") for action in menu.actions())
    assert any(action.text() == "Task Edit History (H)" for action in menu.actions())


def test_task_redo_takes_precedence_over_window_editor_shortcut(history_panel, monkeypatch):
    from PySide6.QtGui import QKeySequence, QShortcut
    panel, _, _ = history_panel
    calls = []
    shortcut = QShortcut(QKeySequence("Ctrl+Y"), panel)
    shortcut.activated.connect(lambda: calls.append("editor redo"))
    monkeypatch.setattr(panel, "_redo_last_mutation", lambda: calls.append("task redo"))
    panel.task_tree.setFocus()
    QTest.keyClick(panel.task_tree, Qt.Key_Y, Qt.ControlModifier)
    assert calls == ["task redo"]
