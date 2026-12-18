import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from sp.app import config, indexer
from sp.app.ui.task_board import TaskBoardWindow


@pytest.fixture
def board_vault(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    vault = tmp_path / "vault"
    vault.mkdir()
    token = config.push_active_vault_context(str(vault))
    monkeypatch.setattr(config, "load_task_board_stages", lambda: ["@stage_next", "@stage_doing"])
    for name, content in (
        ("Open", "- [ ] First @stage_next\n- [ ] Second @stage_next\n"),
        ("Archive", "".join(f"- [x] Archived {n}\n" for n in range(100))),
    ):
        page = vault / name / f"{name}.md"
        page.parent.mkdir()
        page.write_text(content)
        indexer.index_page(f"/{name}/{name}.md", content)
    try:
        yield vault
    finally:
        config.reset_active_vault_context(token)


def test_done_is_hidden_without_querying_or_reading_completed_records(board_vault, qtbot, monkeypatch):
    reads, statements = [], []
    original = TaskBoardWindow._source_line

    def read(window, task):
        reads.append(task["status"])
        return original(window, task)

    monkeypatch.setattr(TaskBoardWindow, "_source_line", read)
    conn = config._get_conn()
    conn.set_trace_callback(statements.append)
    try:
        board = TaskBoardWindow(board_vault)
        qtbot.addWidget(board)
        assert not board.show_done.isChecked()
        assert board.lists[-1].isHidden()
        assert board.lists[-1].parentWidget().isHidden()
        assert len(board.tasks) == 2
        assert reads == ["todo", "todo"]
        queries = [sql for sql in statements if "FROM tasks t LEFT JOIN task_tags" in sql]
        assert queries and all("t.status != 'done'" in sql for sql in queries)
        assert not config._TASK_FETCH_CACHE
        board.refresh()
        assert all(task["status"] == "todo" for task in board.tasks.values())
        assert set(reads) == {"todo"}
    finally:
        conn.set_trace_callback(None)


def test_show_done_loads_on_demand_and_hide_releases_records(board_vault, qtbot):
    board = TaskBoardWindow(board_vault)
    qtbot.addWidget(board)
    board.show_done.click()
    assert board.show_done.isChecked()
    assert board.lists[-1].isVisible()
    assert board.lists[-1].count() == 100
    assert len(board.tasks) == 102
    assert not config._TASK_FETCH_CACHE
    order = list(board._order_keys)
    board.lists[-1].task_preview._task = dict(board.lists[-1].item(0).data(Qt.UserRole))
    board.lists[-1].task_preview.browser.setPlainText("Archived task notes")
    board.show_done.click()
    assert len(board.tasks) == 2
    assert board.lists[-1].count() == 0
    assert board.lists[-1].task_preview._task == {}
    assert not board.lists[-1].task_preview.browser.toPlainText()
    assert not config._TASK_FETCH_CACHE
    assert board._order_keys == order
    board.show_done.click()
    assert board.lists[-1].count() == 100
    assert board._order_keys == order


@pytest.mark.parametrize("visible", [False, True])
def test_done_visibility_is_saved_and_restored_per_vault(board_vault, qtbot, visible):
    board = TaskBoardWindow(board_vault)
    qtbot.addWidget(board)
    board.show_done.setChecked(True)
    board.show_done.setChecked(visible)
    board.close()
    reopened = TaskBoardWindow(board_vault)
    qtbot.addWidget(reopened)
    assert reopened.show_done.isChecked() == visible
    assert reopened.lists[-1].isVisible() == visible
    assert reopened.lists[-1].count() == (100 if visible else 0)
    other_vault = board_vault.parent / "other-vault"
    other_vault.mkdir()
    token = config.push_active_vault_context(str(other_vault))
    try:
        assert not config.load_task_board_show_done()
    finally:
        config.reset_active_vault_context(token)


def test_hidden_done_is_not_a_keyboard_move_destination(board_vault, qtbot):
    board = TaskBoardWindow(board_vault)
    qtbot.addWidget(board)
    task_id = board.lists[1].item(0).data(Qt.UserRole)["id"]
    board.move_task(task_id, 2)
    cards = board.lists[2]
    cards.setFocus()
    QTest.keyClick(cards, Qt.Key_Right, Qt.ControlModifier | Qt.ShiftModifier)
    assert board.tasks[task_id]["status"] == "todo"
    assert cards.count() == 1


def test_completing_with_done_hidden_removes_card_and_undo_restores_it(board_vault, qtbot):
    board = TaskBoardWindow(board_vault)
    qtbot.addWidget(board)
    task = board.lists[1].item(0).data(Qt.UserRole)
    board.task_command(task, "complete")
    assert len(board.tasks) == 1
    assert board.lists[-1].count() == 0
    assert not config._TASK_FETCH_CACHE
    board.undo_move()
    assert len(board.tasks) == 2
    assert board.tasks[task["id"]]["status"] == "todo"


def test_duplicate_open_task_order_is_stable_when_done_is_toggled(board_vault, qtbot):
    page = board_vault / "Open" / "Open.md"
    content = "- [x] Same title\n- [ ] Same title @stage_next\n- [ ] Same title @stage_next\n"
    page.write_text(content)
    indexer.index_page("/Open/Open.md", content)
    board = TaskBoardWindow(board_vault)
    qtbot.addWidget(board)
    keys = {task["id"]: task["board_key"] for task in board.tasks.values()}
    board.move_task(board.lists[1].item(1).data(Qt.UserRole)["id"], 1, 0)
    expected = [board.lists[1].item(i).data(Qt.UserRole)["id"] for i in range(2)]
    board.show_done.setChecked(True)
    assert all(board.tasks[task_id]["board_key"] == key for task_id, key in keys.items())
    assert [board.lists[1].item(i).data(Qt.UserRole)["id"] for i in range(2)] == expected
    board.show_done.setChecked(False)
    assert [board.lists[1].item(i).data(Qt.UserRole)["id"] for i in range(2)] == expected
