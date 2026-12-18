import json
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QMimeData, QPoint, QThreadPool, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QMessageBox

from sp.app import config, indexer
from sp.app.task_hierarchy import add_task_hierarchy, task_ancestors_from_content
from sp.app.ui import task_board
from sp.app.ui.task_board import MIME, TaskBoardWindow
from sp.app.ui.task_hover_preview import task_inspector_html
from sp.app.ui.task_quick_editor import TaskQuickEditor
from sp.app.ui.save_changes_dialog import SaveChangesDialog


CONTENT = (
    "# Website\n\n"
    "- [ ] Launch website @stage_next\n"
    "    - [ ] Design @stage_doing\n"
    "        - [ ] Review <API> & readiness @stage_blocked >2026-12-18 <2026-12-20 !!\n"
    "            Check contrast\n"
    "    - [x] Completed child\n"
    "    - [ ] Publish @stage_next\n"
    "- [x] Archived parent\n"
    "    - [ ] Follow up @stage_doing\n"
)
PAGE = "/Website/Website.md"


@pytest.fixture
def hierarchy_board(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    token = config.push_active_vault_context(str(tmp_path))
    page = tmp_path / "Website" / "Website.md"
    page.parent.mkdir()
    page.write_text(CONTENT)
    indexer.index_page(PAGE, CONTENT)
    board = TaskBoardWindow(tmp_path)
    qtbot.addWidget(board)
    try:
        yield board, page
    finally:
        board.close()
        config.reset_active_vault_context(token)


def _task(board, text):
    return next(task for task in board.tasks.values() if task["text"] == text)


def test_nested_cards_keep_parent_context_and_open_counts_without_loading_done(hierarchy_board):
    board, _ = hierarchy_board
    assert _task(board, "Launch website")["open_subtasks"] == 2
    assert _task(board, "Design")["open_subtasks"] == 1
    review = _task(board, "Review <API> & readiness")
    assert [parent["text"] for parent in review["ancestors"]] == ["Launch website", "Design"]
    assert _task(board, "Follow up")["ancestors"][-1]["text"] == "Archived parent"
    assert all(task["status"] != "done" for task in board.tasks.values())
    assert board.lists[-1].count() == 0
    assert not config._TASK_FETCH_CACHE
    board.filter_edit.setText("Launch website")
    board._filter_changed()
    assert len(board.tasks) == 1
    assert _task(board, "Launch website")["open_subtasks"] == 2


def test_card_parent_link_opens_immediate_parent_at_exact_line(hierarchy_board, monkeypatch):
    board, _ = hierarchy_board
    opened = []
    monkeypatch.setattr(board, "go_to_page", opened.append)
    review = _task(board, "Review <API> & readiness")
    cards = board.lists[board._task_lanes[review["id"]]]
    item = next(cards.item(i) for i in range(cards.count()) if cards.item(i).data(Qt.UserRole)["id"] == review["id"])
    rect = cards.visualItemRect(item)
    QTest.mouseClick(cards.viewport(), Qt.LeftButton, pos=rect.topLeft() + QPoint(35, 22))
    assert opened == [review["ancestors"][-1]]
    assert opened[0]["path"] == PAGE
    assert opened[0]["line"] == 4


def test_board_editor_receives_full_ancestry(hierarchy_board, monkeypatch):
    board, _ = hierarchy_board
    seen = []
    def inspect(dialog):
        seen.append(dialog.ancestry_label.toolTip())
        return 0
    monkeypatch.setattr(TaskQuickEditor, "exec", inspect)
    board.edit_task(_task(board, "Review <API> & readiness"))
    assert seen == ["Launch website › Design"]


def test_hover_loads_ancestry_and_links_to_each_ancestor(hierarchy_board, qapp, monkeypatch):
    board, _ = hierarchy_board
    navigated = []
    monkeypatch.setattr(board, "go_to_page", navigated.append)
    task = _task(board, "Review <API> & readiness")
    preview = board.lists[board._task_lanes[task["id"]]].task_preview
    preview.show_task(task, board.geometry(), pointer=QPoint(100, 100))
    preview._hover_timer.stop()
    QThreadPool.globalInstance().waitForDone(1000)
    qapp.processEvents()
    assert "Launch website › Design" in preview.browser.toPlainText()
    assert "Check contrast" in preview.browser.toPlainText()
    opened = []
    preview.pageRequested.connect(opened.append)
    cursor = preview.browser.document().find("Launch website")
    assert cursor.charFormat().anchorHref() == "task-ancestor:0"
    cursor.setPosition(cursor.selectionStart() + 2)
    preview.browser.setTextCursor(cursor)
    preview.browser.ensureCursorVisible()
    QTest.mouseClick(preview.browser.viewport(), Qt.LeftButton, pos=preview.browser.cursorRect(cursor).center())
    assert opened[0]["line"] == 3
    assert navigated == opened


def test_hierarchy_titles_are_escaped_in_hover_and_edit_views(qtbot):
    ancestors = [{"text": "Root <tag> & stuff", "path": PAGE, "line": 1}]
    task = {"text": "Child", "ancestors": ancestors}
    assert "Root &lt;tag&gt; &amp; stuff" in task_inspector_html(task, "")
    editor = TaskQuickEditor(task)
    qtbot.addWidget(editor)
    assert "Root &lt;tag&gt; &amp; stuff" in editor.findChild(QLabel, "taskAncestryPath").text()


@pytest.mark.parametrize("remote", [False, True])
def test_shared_detail_loader_gets_full_ancestry_for_task_panels(hierarchy_board, remote):
    from sp.app.ui.task_hover_preview import read_task_details
    board, _ = hierarchy_board
    client = SimpleNamespace(get=lambda path, params: SimpleNamespace(
        raise_for_status=lambda: None, content=CONTENT.encode())) if remote else None
    details = read_task_details(_task(board, "Review <API> & readiness"), root=board.vault_root, client=client)
    assert details["notes"] == "    Check contrast"
    assert [parent["text"] for parent in details["ancestors"]] == ["Launch website", "Design"]


def test_editor_parent_link_respects_unsaved_edits(hierarchy_board, qtbot, qapp, monkeypatch):
    board, _ = hierarchy_board
    task = _task(board, "Review <API> & readiness")
    opened = []
    editor = TaskQuickEditor(task, open_page=opened.append)
    qtbot.addWidget(editor)
    editor.text_edit.load_task_text("Changed task")
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Cancel)
    editor.ancestry_label.linkActivated.emit("0")
    qapp.processEvents()
    assert editor.isVisible() and not opened
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    editor.ancestry_label.linkActivated.emit("1")
    qapp.processEvents()
    assert not editor.isVisible()
    assert opened == [task["ancestors"][1]]


def test_subtask_badge_does_not_filter_the_board(hierarchy_board):
    board, _ = hierarchy_board
    cards = board.lists[1]
    item = next(cards.item(i) for i in range(cards.count()) if cards.item(i).text() == "Launch website")
    before = set(board.tasks)
    QTest.mouseClick(cards.viewport(), Qt.LeftButton,
                     pos=cards.visualItemRect(item).topLeft() + QPoint(45, 48))
    assert board.filter_edit.text() == ""
    assert set(board.tasks) == before


def _drop_event(ids):
    mime = QMimeData()
    mime.setData(MIME, json.dumps({"ids": ids, "lane": 1}).encode())
    accepted, ignored = [], []
    return SimpleNamespace(mimeData=lambda: mime, acceptProposedAction=lambda: accepted.append(True),
                           ignore=lambda: ignored.append(True)), accepted, ignored


def test_hidden_done_drop_target_completes_multiple_tasks_and_undoes(hierarchy_board):
    board, page = hierarchy_board
    ids = [_task(board, text)["id"] for text in ("Design", "Publish")]
    target = board.done_drop_target
    target.present(len(ids))
    assert target.isVisible()
    event, accepted, ignored = _drop_event(ids)
    target.dragEnterEvent(event)
    assert "Release" in target.detail.text()
    target.dropEvent(event)
    assert accepted and not ignored
    assert not target.isVisible()
    assert "- [x] Design" in page.read_text()
    assert "- [x] Publish" in page.read_text()
    assert _task(board, "Review <API> & readiness")["status"] == "todo"
    assert board.lists[-1].count() == 0
    assert not board.show_done.isChecked()
    assert not config._TASK_FETCH_CACHE
    board.undo_move()
    assert page.read_text() == CONTENT


def test_hidden_done_drop_rejects_unknown_tasks_and_shown_done(hierarchy_board):
    board, page = hierarchy_board
    event, accepted, ignored = _drop_event(["not-a-task"])
    board.done_drop_target.dropEvent(event)
    assert ignored and not accepted
    assert page.read_text() == CONTENT
    board.show_done.setChecked(True)
    board.done_drop_target.present(1)
    assert not board.done_drop_target.isVisible()


def test_drag_lifetime_shows_and_clears_completion_target(hierarchy_board, monkeypatch):
    board, page = hierarchy_board
    cards = board.lists[1]
    cards.setCurrentRow(0)
    seen = []
    class Drag:
        def __init__(self, source): pass
        def setMimeData(self, mime): pass
        def setPixmap(self, pixmap): pass
        def setHotSpot(self, point): pass
        def exec(self, action): seen.append(board.done_drop_target.isVisible())
    monkeypatch.setattr(task_board, "QDrag", Drag)
    cards.startDrag(Qt.MoveAction)
    assert seen == [True]
    assert not board.done_drop_target.isVisible()
    assert page.read_text() == CONTENT


def test_hierarchy_cycle_does_not_loop():
    task = {"id": "1", "path": PAGE, "line": 1, "text": "Task", "parent": "1", "status": "todo"}
    add_task_hierarchy([task])
    assert task["ancestors"] == []
    assert task_ancestors_from_content(CONTENT, {"path": PAGE, "line": 5})[-1]["line"] == 4
