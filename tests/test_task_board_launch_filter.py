import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from sp.app import config, indexer
from sp.app.ui import task_board
from sp.app.ui.task_board_instance import TaskBoardInstance
from sp.app.ui.task_panel import TaskPanel
from tests.test_task_board import board_setup


@pytest.fixture(autouse=True)
def isolated_preferences(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")


@pytest.mark.parametrize("tags,expression", [(set(), ""), ({"alpha"}, "@alpha"), ({"beta", "alpha"}, "@alpha @beta")])
def test_kanban_button_passes_selected_task_picker_tags(board_setup, qtbot, monkeypatch, tags, expression):
    board, page, original = board_setup
    content = original.replace("First @stage_next", "First @stage_next @alpha @beta")
    page.write_text(content)
    indexer.index_page("/Project/Project.md", content)
    config.save_task_boards_enabled(True)
    panel = TaskPanel()
    qtbot.addWidget(panel)
    panel.vault_root = str(board.vault_root)
    panel.active_tags = tags
    launched = []
    monkeypatch.setattr(task_board, "launch", lambda root, **kwargs: launched.append((root, kwargs)))
    QTest.mouseClick(panel.board_button, Qt.LeftButton)
    assert launched == [(board.vault_root, {"filter_text": expression})]


@pytest.mark.parametrize("frozen", [False, True])
@pytest.mark.parametrize("expression", ["@alpha @beta", ""])
def test_new_board_process_receives_filter_as_single_argument(tmp_path, monkeypatch, frozen, expression):
    calls, activations = [], []
    monkeypatch.setattr(task_board.sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(task_board, "activate_running_board", lambda **kwargs: activations.append(kwargs) or False)
    monkeypatch.setattr(task_board.subprocess, "Popen", lambda command, **kwargs: calls.append(command))
    task_board.launch(tmp_path, filter_text=expression)
    assert activations == [{"filter_text": expression}]
    assert calls[0][-2:] == ["--filter", expression]
    assert str(tmp_path.resolve()) in calls[0]


def test_existing_board_receives_filter_without_another_process(tmp_path, monkeypatch):
    received = []
    monkeypatch.setattr(task_board, "activate_running_board", lambda **kwargs: received.append(kwargs) or True)
    monkeypatch.setattr(task_board.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("Must reuse the running board"))
    assert task_board.launch(tmp_path, filter_text="@alpha @beta") is None
    assert received == [{"filter_text": "@alpha @beta"}]


@pytest.mark.parametrize("expression,expected", [("@alpha @beta", {"First"}),
    ("", {"First", "Second", "Third", "Fourth", "Doing", "Finished"})])
def test_running_board_applies_launch_filter_immediately(board_setup, monkeypatch, expression, expected):
    board, page, original = board_setup
    content = original.replace("First @stage_next", "First @stage_next @alpha @beta")
    page.write_text(content)
    indexer.index_page("/Project/Project.md", content)
    board.filter_edit.setText("@unrelated")
    saved = []
    monkeypatch.setattr(config, "save_task_board_filter", saved.append)
    board.apply_launch_filter(expression)
    assert board.filter_edit.text() == expression
    assert not board._filter_timer.isActive()
    assert {task["text"] for task in board.tasks.values()} == expected
    assert saved == [expression]


def test_initial_filter_overrides_saved_board_search(board_setup, qtbot, monkeypatch):
    board, page, original = board_setup
    content = original.replace("First @stage_next", "First @stage_next @alpha @beta")
    page.write_text(content)
    indexer.index_page("/Project/Project.md", content)
    monkeypatch.setattr(config, "load_task_board_filter", lambda: "@unrelated")
    window = task_board.TaskBoardWindow(board.vault_root, initial_filter="@alpha @beta")
    qtbot.addWidget(window)
    assert window.filter_edit.text() == "@alpha @beta"
    assert {task["text"] for task in window.tasks.values()} == {"First"}


@pytest.mark.parametrize("data,filters,activations", [
    (b"activate\n", [], [True]),
    (json.dumps({"action": "activate", "filter": "@alpha @beta"}).encode() + b"\n", ["@alpha @beta"], [True]),
    (json.dumps({"action": "activate", "filter": ""}).encode() + b"\n", [""], [True]),
    (b"invalid\n", [], []),
])
def test_activation_protocol_carries_selected_tags_and_supports_plain_activation(qapp, tmp_path, data, filters, activations):
    instance = TaskBoardInstance(name="board-filter-test", lock_path=tmp_path / "board.lock")
    received, activated = [], []
    instance.filterRequested.connect(received.append)
    instance.activated.connect(lambda: activated.append(True))
    class Socket:
        disconnected = False
        def canReadLine(self): return True
        def readLine(self, size): return data
        def disconnectFromServer(self): self.disconnected = True
    socket = Socket()
    instance._read(socket)
    assert received == filters and activated == activations
    assert socket.disconnected
    instance.close()
