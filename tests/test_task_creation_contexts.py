import json

import httpx
import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow

from sp.app import config
from sp.app.ui import task_board
from sp.app.ui.task_quick_editor import TaskQuickEditor
from sp.server import api
from tests.test_task_board import board_setup
from tests.test_task_edit_history import history_panel


@pytest.fixture(autouse=True)
def isolated_preferences(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")


@pytest.mark.parametrize("focus", ["column", "toolbar", "window"])
@pytest.mark.parametrize("empty", [False, True])
def test_board_n_creates_task_in_current_column_without_searching(board_setup, monkeypatch, focus, empty):
    board, _, _ = board_setup
    cards = board.lists[2]
    if empty:
        cards.clear()
    cards.setFocus()
    target = {"column": cards, "toolbar": board.card_zoom_in, "window": board}[focus]
    target.setFocus()
    opened = []
    monkeypatch.setattr(board, "new_task", opened.append)
    QTest.keyClick(target, Qt.Key_N)
    assert opened == [2]
    assert board.filter_edit.text() == ""
    board.filter_edit.setFocus()
    QTest.keyClicks(board.filter_edit, "n")
    assert board.filter_edit.text() == "n"
    assert opened == [2]


@pytest.mark.parametrize("down,up", [(Qt.Key_Down, Qt.Key_Up), (Qt.Key_J, Qt.Key_K), (Qt.Key_N, Qt.Key_U)])
@pytest.mark.parametrize("keypad", [Qt.NoModifier, Qt.KeypadModifier])
@pytest.mark.parametrize("focus", ["card", "toolbar", "window"])
def test_board_shift_selection_aliases_extend_shrink_and_cross_anchor(board_setup, down, up, keypad, focus):
    board, _, _ = board_setup
    cards = board.lists[1]
    cards.setCurrentRow(1)
    cards.setFocus()
    for key, rows, current in ((down, [1, 2], 2), (down, [1, 2, 3], 3),
                               (up, [1, 2], 2), (up, [1], 1), (up, [0, 1], 0), (down, [1], 1)):
        target = {"card": cards, "toolbar": board.card_zoom_in, "window": board}[focus]
        target.setFocus()
        QTest.keyClick(target, key, Qt.ShiftModifier | keypad)
        assert cards.hasFocus()
        assert cards.currentRow() == current
        assert sorted(cards.row(item) for item in cards.selectedItems()) == rows
        assert board.filter_edit.text() == ""


def test_board_shift_n_u_in_empty_column_does_not_create_or_filter(board_setup, monkeypatch):
    board, _, _ = board_setup
    cards = board.lists[2]
    cards.clear()
    cards.setFocus()
    created = []
    monkeypatch.setattr(board, "new_task", created.append)
    QTest.keyClick(cards, Qt.Key_N, Qt.ShiftModifier)
    QTest.keyClick(cards, Qt.Key_U, Qt.ShiftModifier)
    assert cards.hasFocus() and not cards.selectedItems()
    assert not created and not board.filter_edit.text()


def test_board_search_accepts_uppercase_n_u(board_setup):
    board, _, _ = board_setup
    board.filter_edit.setFocus()
    for key, text in ((Qt.Key_N, "N"), (Qt.Key_U, "U")):
        QApplication.sendEvent(board.filter_edit, QKeyEvent(QEvent.KeyPress, key, Qt.ShiftModifier, text))
    assert board.filter_edit.text() == "NU"
    assert board.filter_edit.hasFocus()


def test_board_card_new_task_action_uses_clicked_column(board_setup, monkeypatch):
    board, _, _ = board_setup
    cards = board.lists[1]
    opened = []
    monkeypatch.setattr(board, "new_task", opened.append)
    menu = cards._card_menu(cards.item(0).data(Qt.UserRole))
    next(action for action in menu.actions() if action.text() == "New task").trigger()
    assert opened == [1]


@pytest.mark.parametrize("key", [Qt.Key_Right, Qt.Key_L])
def test_keyboard_can_enter_empty_column_refresh_and_create_there(board_setup, monkeypatch, key):
    board, _, _ = board_setup
    board.filter_edit.setText("First")
    board._filter_changed()
    board.lists[1].setCurrentRow(0)
    board.lists[1].setFocus()
    QTest.keyClick(board.lists[1], key)
    empty = board.lists[2]
    assert empty.hasFocus() and not empty.count()
    assert not any(cards.selectedItems() for cards in board.lists)
    board.refresh()
    assert empty.hasFocus() and board._last_board_lane == 2
    def edit(dialog):
        assert dialog.item["tags"] == ["stage_doing"]
        dialog.text_edit.load_task_text("First new task")
        return QDialog.Accepted
    monkeypatch.setattr(TaskQuickEditor, "exec", edit)
    board.card_zoom_in.setFocus()
    QTest.keyClick(board.card_zoom_in, Qt.Key_N)
    assert empty.hasFocus()
    assert empty.currentItem().data(Qt.UserRole)["text"] == "First new task"
    assert empty.currentItem().data(Qt.UserRole)["tags"] == ["stage_doing"]


def test_navigation_skips_hidden_done_column_but_can_enter_visible_empty_done(board_setup, monkeypatch):
    board, _, _ = board_setup
    board.filter_edit.setText("First")
    board._filter_changed()
    board.show_done.setChecked(False)
    board.lists[2].setFocus()
    QTest.keyClick(board.lists[2], Qt.Key_Right)
    assert board.lists[2].hasFocus()
    board.show_done.setChecked(True)
    QTest.keyClick(board.lists[2], Qt.Key_Right)
    assert board.lists[3].hasFocus() and not board.lists[3].count()
    opened = []
    monkeypatch.setattr(board, "new_task", opened.append)
    QTest.keyClick(board.lists[3], Qt.Key_N)
    assert opened == [3]


@pytest.mark.parametrize("key,destination", [(Qt.Key_Right, 2), (Qt.Key_L, 2),
                                           (Qt.Key_Left, 0), (Qt.Key_H, 0)])
@pytest.mark.parametrize("primary", [Qt.ControlModifier, Qt.MetaModifier])
@pytest.mark.parametrize("focus", ["card", "toolbar", "window"])
def test_modified_horizontal_keys_move_focused_unselected_card(board_setup, key, destination, primary, focus):
    from PySide6.QtCore import QItemSelectionModel
    board, page, _ = board_setup
    cards = board.lists[1]
    cards.setCurrentRow(1, QItemSelectionModel.NoUpdate)
    cards.clearSelection()
    cards.setFocus()
    task = cards.currentItem().data(Qt.UserRole)
    assert task["text"] == "Second" and not cards.selectedItems()
    target = {"card": cards, "toolbar": board.card_zoom_in, "window": board}[focus]
    target.setFocus()
    QTest.keyClick(target, key, primary | Qt.ShiftModifier | Qt.KeypadModifier)
    assert board._task_lanes[task["id"]] == destination
    target = board.lists[destination]
    assert target.hasFocus()
    assert target.currentItem().data(Qt.UserRole)["text"] == "Second"
    source_line = page.read_text().splitlines()[task["line"] - 1]
    assert ("@stage_doing" in source_line) == (destination == 2)


@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
def test_task_list_menu_creates_with_same_destination_tags_and_undo(history_panel, monkeypatch, remote, cancel):
    panel, page, errors = history_panel
    root = page.parent.parent
    config.save_task_board_new_task_page_mode("custom")
    config.save_task_board_new_task_custom_page(":INBOX")
    monkeypatch.setattr(panel, "_known_tags_for_editor", lambda: ["project", "stage_doing"])
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: None)
    monkeypatch.setattr(api, "_get_vault_root", lambda: root)
    monkeypatch.setattr(api, "_clear_task_cache", lambda: None)
    requests = []
    def server(request):
        requests.append((request.method, request.url.path))
        path = request.url.path
        if request.method == "GET":
            assert path == "/api/file/raw"
            return httpx.Response(404)
        if path == "/api/tasks/create":
            result = api.api_create_task(api.TaskCreatePayload(**json.loads(request.content)), user=None)
        elif path.startswith("/api/tasks/undo/"):
            result = api.api_undo_task_mutation(path.rsplit("/", 1)[-1], user=None)
        else:
            result = api.api_redo_task_mutation(path.rsplit("/", 1)[-1], user=None)
        return httpx.Response(200, json=result)
    client = httpx.Client(base_url="http://test", transport=httpx.MockTransport(server)) if remote else None
    if client:
        panel._http_client = client
    def edit(dialog):
        assert dialog.item["path"] == "/INBOX/INBOX.md"
        assert dialog.item["tags"] == ["project", "stage_doing"]
        assert dialog.item["status"] == "todo"
        if cancel:
            return QDialog.Rejected
        dialog.text_edit.load_task_text("Created from menu")
        return QDialog.Accepted
    monkeypatch.setattr(TaskQuickEditor, "exec", edit)
    clicked = {"text": "Clicked", "tags": ["project", "stage_doing"], "status": "done"}
    menu = panel._build_task_context_menu([{"task": {"text": "Other"}}], source_task=clicked)
    try:
        next(action for action in menu.actions() if action.text() == "New task").trigger()
        destination = root / "INBOX/INBOX.md"
        if cancel:
            assert not destination.exists()
            assert not any(method == "POST" for method, _ in requests)
        else:
            assert destination.read_text().endswith("☐ Created from menu @project @stage_doing\n")
            panel._undo_last_mutation()
            assert "Created from menu" not in destination.read_text()
            panel._redo_last_mutation()
            assert "Created from menu" in destination.read_text()
        assert errors == []
    finally:
        if client:
            client.close()


def test_main_editor_new_task_dispatch_saves_and_uses_clicked_task(history_panel, qtbot, monkeypatch):
    from types import SimpleNamespace
    from sp.app.ui.main_window import MainWindow
    from sp.app.ui.markdown_editor import MarkdownEditor
    panel, _, _ = history_panel
    editor = MarkdownEditor()
    host = QMainWindow()
    host.setCentralWidget(editor)
    qtbot.addWidget(host)
    editor.set_markdown("Text\n☐ Clicked task @project @stage_next\n")
    owner = SimpleNamespace(editor=editor, right_panel=SimpleNamespace(task_panel=panel),
                            current_path="/Source/Source.md", _dirty_flag=True)
    events = []
    def save(**kwargs):
        events.append("save")
        owner._dirty_flag = False
        editor.document().setModified(False)
    owner._save_current_file = save
    monkeypatch.setattr(panel, "create_task", lambda task, **kwargs: events.append((task, kwargs)))
    menu = MainWindow._main_editor_task_context_menu(owner, 1, QPoint(10, 10), parent=host)
    next(action for action in menu.actions() if action.text() == "New task").trigger()
    assert events[0] == "save"
    assert events[1][0]["tags"] == ["project", "stage_next"]
    assert events[1][1] == {"parent": host}


def test_detached_page_editor_new_task_uses_its_authenticated_api(qtbot, monkeypatch):
    from tests.test_page_editor_window_tasks import _new_window
    window = _new_window(monkeypatch)
    qtbot.addWidget(window)
    config.save_task_board_new_task_page_mode("custom")
    config.save_task_board_new_task_custom_page(":INBOX")
    window.editor.set_markdown("☐ Source task @project\n")
    monkeypatch.setattr(window, "_prepare_task_action", lambda: True)
    monkeypatch.setattr(window, "_task_editor_known_tags", lambda: ["project"])
    monkeypatch.setattr(window, "_api_get", lambda *args, **kwargs: httpx.Response(404))
    posts, refreshed = [], []
    monkeypatch.setattr(window, "_open_in_main", lambda path, **kwargs: refreshed.append(path))
    def post(path, payload):
        posts.append((path, payload))
        return httpx.Response(200, request=httpx.Request("POST", "http://test" + path), json={
            "paths": ["/INBOX/INBOX.md"], "undo_id": "new-task-undo",
            "task": {"text": payload["text"], "path": "/INBOX/INBOX.md"}})
    monkeypatch.setattr(window, "_api_post", post)
    def edit(dialog):
        assert dialog.item["tags"] == ["project"]
        dialog.text_edit.load_task_text("New task")
        return QDialog.Accepted
    monkeypatch.setattr(TaskQuickEditor, "exec", edit)
    menu = window._task_context_menu(0, QPoint(10, 10))
    next(action for action in menu.actions() if action.text() == "New task").trigger()
    assert posts[0][0] == "/api/tasks/create"
    assert posts[0][1]["path"] == "/INBOX/INBOX.md"
    assert posts[0][1]["text"] == "New task"
    assert window._task_undo_id == "new-task-undo"
    assert refreshed == ["/INBOX/INBOX.md"]
