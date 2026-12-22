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


def test_keyboard_move_to_hidden_done_completes_with_feedback_and_keeps_column_focus(board_vault, qtbot):
    board = TaskBoardWindow(board_vault)
    qtbot.addWidget(board)
    task_id = board.lists[1].item(0).data(Qt.UserRole)["id"]
    board.move_task(task_id, 2)
    cards = board.lists[2]
    cards.setFocus()
    QTest.keyClick(cards, Qt.Key_Right, Qt.ControlModifier | Qt.ShiftModifier)
    assert task_id not in board.tasks
    assert cards.count() == 0 and cards.hasFocus()
    assert board.lists[-1].isHidden() and not board.lists[-1].count()
    assert board._done_feedback is not None
    assert board._done_feedback.title.text() == "✓ Moved to Done"
    board.undo_move()
    assert board.tasks[task_id]["status"] == "todo"
    assert cards.count() == 1
    assert board._done_feedback is None


@pytest.mark.parametrize("key", [Qt.Key_Right, Qt.Key_L])
@pytest.mark.parametrize("primary", [Qt.ControlModifier, Qt.MetaModifier])
@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("show_done", [False, True])
def test_keyboard_completion_animates_single_and_group_moves_and_supports_one_undo(
        board_vault, qtbot, key, primary, count, show_done):
    from PySide6.QtCore import QAbstractAnimation
    board = TaskBoardWindow(board_vault)
    qtbot.addWidget(board)
    board.show_done.setChecked(show_done)
    task_ids = [board.lists[1].item(row).data(Qt.UserRole)["id"] for row in range(count)]
    assert board.move_tasks(task_ids, 2)
    source = board.lists[2]
    source.setCurrentRow(0)
    source.setFocus()
    if count == 2:
        QTest.keyClick(source, Qt.Key_Down, Qt.ShiftModifier)
    page = board_vault / "Open/Open.md"
    before = page.read_text()
    QTest.keyClick(source, key, primary | Qt.ShiftModifier | Qt.KeypadModifier)
    feedback = board._done_feedback
    assert feedback is not None and feedback.isVisible()
    assert feedback.animations.state() == QAbstractAnimation.Running
    assert feedback.ghost is not None
    assert feedback.testAttribute(Qt.WA_TransparentForMouseEvents)
    assert feedback.title.text() == ("✓ Moved to Done" if count == 1 else "✓ 2 tasks moved to Done")
    assert page.read_text().count("- [x]") == count
    if show_done:
        assert board.lists[-1].hasFocus()
        assert {item.data(Qt.UserRole)["id"] for item in board.lists[-1].selectedItems()} == set(task_ids)
    else:
        assert source.hasFocus() and board._last_board_lane == 2
        assert not board.lists[-1].count()
        assert all(task_id not in board.tasks for task_id in task_ids)
    board.undo_move()
    assert page.read_text() == before
    assert board._done_feedback is None
    assert all(board.tasks[task_id]["status"] == "todo" for task_id in task_ids)


def test_done_animation_finishes_without_taking_keyboard_focus(board_vault, qtbot):
    from sp.app.ui.task_done_feedback import TaskDoneFeedback
    board = TaskBoardWindow(board_vault)
    qtbot.addWidget(board)
    task_id = board.lists[1].item(0).data(Qt.UserRole)["id"]
    board.move_task(task_id, 2)
    source = board.lists[2]
    source.setFocus()
    QTest.keyClick(source, Qt.Key_L, Qt.ControlModifier | Qt.ShiftModifier)
    assert board._done_feedback is not None
    QTest.qWait(1400)
    assert board._done_feedback is None
    assert source.hasFocus()
    assert not board.findChildren(TaskDoneFeedback)


def test_failed_keyboard_completion_does_not_animate_success(board_vault, qtbot, monkeypatch):
    from sp.app.ui import task_board
    board = TaskBoardWindow(board_vault)
    qtbot.addWidget(board)
    task_id = board.lists[1].item(0).data(Qt.UserRole)["id"]
    board.move_task(task_id, 2)
    source = board.lists[2]
    source.setFocus()
    before = (board_vault / "Open/Open.md").read_text()
    errors = []
    def fail(*args, **kwargs):
        raise task_board.TaskConflictError("Task changed")
    monkeypatch.setattr(task_board, "mutate_task", fail)
    monkeypatch.setattr(task_board.QMessageBox, "warning", lambda *args: errors.append(args[-1]))
    QTest.keyClick(source, Qt.Key_Right, Qt.ControlModifier | Qt.ShiftModifier)
    assert errors == ["Task changed"]
    assert board._done_feedback is None
    assert (board_vault / "Open/Open.md").read_text() == before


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
