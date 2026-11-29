import json
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtWidgets import QInputDialog

from sp.app import config, indexer
from sp.app.ui import task_board
from sp.app.ui.task_board import TaskBoardWindow, moved_tags, parse_filter, place_task, stage_for_task
from sp.app.ui.task_panel import TaskPanel


def test_board_filter_and_stage_tags_use_task_own_tags():
    assert parse_filter("@ProjectX @phase1 draft") == ("draft", ["projectx", "phase1"])
    stages = ["@stage_next", "@stage_doing", "@stage_blocked"]
    task = {"status": "todo", "tags": ["stage_next", "projectx"]}
    assert stage_for_task(task, "- [ ] Child @projectx\n", stages) == 0
    assert moved_tags("- [ ] Child @projectx @stage_next !! <2026-12-01\n", stages, 2) == [
        "projectx", "stage_doing",
    ]
    assert stage_for_task({"status": "done"}, "- [x] Child @stage_next\n", stages) == 4
    assert place_task(["a", "hidden", "b"], "b", ["a"], 0) == ["b", "a", "hidden"]


def test_board_filters_moves_and_undoes_markdown_tasks(qapp, tmp_path: Path, monkeypatch):
    vault = tmp_path / "vault"
    page = vault / "Project" / "Project.md"
    page.parent.mkdir(parents=True)
    original = (
        "# Project\n\n"
        "- [ ] Draft plan @ProjectX @phase1 @stage_next !! <2026-12-01\n"
        "- [ ] Other task @ProjectX\n"
    )
    page.write_text(original, encoding="utf-8")
    token = config.push_active_vault_context(str(vault))
    try:
        indexer.index_page("/Project/Project.md", original)
        monkeypatch.setattr(config, "load_task_board_stages", lambda: [
            "@stage_next", "@stage_doing", "@stage_blocked",
        ])
        monkeypatch.setattr(config, "load_task_board_filter", lambda: "@projectx @PHASE1")
        monkeypatch.setattr(config, "save_task_board_filter", lambda _value: None)
        board = TaskBoardWindow(vault)
        try:
            assert len(board.tasks) == 1
            task_id = next(iter(board.tasks))
            assert board.lists[1].count() == 1
            assert board.lists[1].item(0).toolTip().startswith("Project · line")
            assert "/Project/Project.md" not in board.lists[1].item(0).text()
            board.move_task(task_id, 2)
            updated = page.read_text(encoding="utf-8")
            assert "@ProjectX @phase1 @stage_doing" in updated
            assert "!!" in updated and "<2026-12-01" in updated
            assert board.lists[2].count() == 1
            board.undo_move()
            assert page.read_text(encoding="utf-8") == original
            board.move_task(task_id, 4)
            assert "- [x] Draft plan" in page.read_text(encoding="utf-8")
            assert "@stage_next" not in page.read_text(encoding="utf-8")
            board.move_task(task_id, 1)
            assert "- [ ] Draft plan" in page.read_text(encoding="utf-8")
            assert "@stage_next" in page.read_text(encoding="utf-8")
        finally:
            board.close()
    finally:
        config.reset_active_vault_context(token)


def test_board_launches_independent_process(tmp_path: Path, monkeypatch):
    calls = []
    monkeypatch.setattr(task_board.subprocess, "Popen", lambda command, **kwargs: calls.append((command, kwargs)))
    task_board.launch(tmp_path)
    command, kwargs = calls[0]
    assert command[-2:] == ["sp.app.ui.task_board", str(tmp_path.resolve())]
    assert kwargs["stdin"] == task_board.subprocess.DEVNULL
    if task_board.sys.platform != "win32":
        assert kwargs["start_new_session"] is True


def test_board_filter_presets_save_apply_delete_and_remember_last_filter(qapp, tmp_path: Path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    token = config.push_active_vault_context(str(vault))
    try:
        board = TaskBoardWindow(vault)
        try:
            board.filter_edit.setText("@projectx @phase1")
            monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Project phase 1", True))
            board.save_filter_preset()
            assert config.load_task_board_filter_presets() == {"Project phase 1": "@projectx @phase1"}
            assert board.preset_combo.currentData() == "Project phase 1"

            board.filter_edit.setText("@other")
            board._filter_timer.stop()
            board._filter_changed()
            assert board.preset_combo.currentData() is None
            board.preset_combo.setCurrentIndex(1)
            assert board.filter_edit.text() == "@projectx @phase1"
            assert config.load_task_board_filter() == "@projectx @phase1"

            board.delete_filter_preset()
            assert config.load_task_board_filter_presets() == {}
            assert board.filter_edit.text() == "@projectx @phase1"
        finally:
            board.close()
        reopened = TaskBoardWindow(vault)
        try:
            assert reopened.filter_edit.text() == "@projectx @phase1"
            assert reopened.preset_combo.count() == 1
        finally:
            reopened.close()
    finally:
        config.reset_active_vault_context(token)


def test_board_filter_presets_are_scoped_to_vaults(tmp_path: Path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    token = config.push_active_vault_context(str(first))
    try:
        config.save_task_board_filter_presets({"Work": "@work"})
    finally:
        config.reset_active_vault_context(token)
    token = config.push_active_vault_context(str(second))
    try:
        assert config.load_task_board_filter_presets() == {}
    finally:
        config.reset_active_vault_context(token)


def test_tasks_header_places_kanban_icon_beside_date_filter(qapp, monkeypatch):
    monkeypatch.setattr(config, "load_task_boards_enabled", lambda: True)
    panel = TaskPanel()
    try:
        panel.resize(900, 700)
        panel.show()
        qapp.processEvents()
        assert panel.board_button.isVisible()
        assert not panel.board_button.icon().isNull()
        assert panel.board_button.text() == ""
        assert panel.board_button.x() >= panel._date_filter_btn.x() + panel._date_filter_btn.width()
        assert panel.board_button.x() < panel.search.x()
    finally:
        panel.close()


def test_board_insertion_slots_and_order_survive_reopen(qapp, tmp_path: Path, monkeypatch):
    vault = tmp_path / "vault"
    page = vault / "Project" / "Project.md"
    page.parent.mkdir(parents=True)
    original = "".join(f"- [ ] {name} @stage_next\n" for name in ("First", "Second", "Third"))
    page.write_text(original, encoding="utf-8")
    token = config.push_active_vault_context(str(vault))
    try:
        indexer.index_page("/Project/Project.md", original)
        monkeypatch.setattr(config, "load_task_board_filter", lambda: "")
        monkeypatch.setattr(config, "load_task_board_stages", lambda: ["@stage_next"])
        board = TaskBoardWindow(vault)
        board.show()
        qapp.processEvents()
        try:
            cards = board.lists[1]
            assert cards.count() == 3
            drag_images = []

            class FakeDrag:
                def __init__(self, _source):
                    pass

                def setMimeData(self, _mime):
                    pass

                def setPixmap(self, pixmap):
                    drag_images.append(pixmap)

                def setHotSpot(self, _point):
                    pass

                def exec(self, _action):
                    pass

            with monkeypatch.context() as patch:
                patch.setattr(task_board, "QDrag", FakeDrag)
                cards.setCurrentItem(cards.item(0))
                cards.startDrag(Qt.MoveAction)
            assert drag_images and not drag_images[0].isNull()
            assert drag_images[0].width() > cards.visualItemRect(cards.item(0)).width()

            empty = board.lists[0]
            empty._show_placeholder(QPoint(10, empty.viewport().height() - 1))
            assert empty._drop_index == 0
            assert empty.item(0).data(Qt.UserRole + 1) is True
            empty._clear_placeholder()

            cards._show_placeholder(QPoint(10, 0))
            assert cards._drop_index == 0
            assert cards.item(0).data(Qt.UserRole + 1) is True
            cards._clear_placeholder()
            between = cards.visualItemRect(cards.item(1)).top()
            cards._show_placeholder(QPoint(10, between))
            assert cards._drop_index == 1
            cards._clear_placeholder()
            cards._show_placeholder(QPoint(10, cards.viewport().height() - 1))
            assert cards._drop_index == 3
            third = cards.item(2).data(Qt.UserRole)["id"]
            mime = QMimeData()
            mime.setData(task_board.MIME, json.dumps({"id": third, "lane": 1}).encode())
            drops = []
            with monkeypatch.context() as patch:
                patch.setattr(board, "move_task", lambda *args: drops.append(args))
                cards.dropEvent(SimpleNamespace(
                    mimeData=lambda: mime,
                    position=lambda: QPointF(10, cards.viewport().height() - 1),
                    acceptProposedAction=lambda: None,
                ))
            assert drops == [(third, 1, 3)]
            assert cards.count() == 3

            board.move_task(third, 1, 0)
            assert [board.lists[1].item(row).data(Qt.UserRole)["text"] for row in range(3)] == [
                "Third", "First", "Second",
            ]
            assert page.read_text(encoding="utf-8") == original
            board.undo_move()
            assert board.lists[1].item(0).data(Qt.UserRole)["text"] == "First"
            board.move_task(third, 1, 0)
            board.move_task(third, 1, 3)
            assert [board.lists[1].item(row).data(Qt.UserRole)["text"] for row in range(3)] == [
                "First", "Second", "Third",
            ]
            board.move_task(third, 1, 1)
            assert [board.lists[1].item(row).data(Qt.UserRole)["text"] for row in range(3)] == [
                "First", "Third", "Second",
            ]
        finally:
            board.close()
        shifted = "# Notes\n\n" + original
        page.write_text(shifted, encoding="utf-8")
        indexer.index_page("/Project/Project.md", shifted)
        reopened = TaskBoardWindow(vault)
        try:
            assert reopened.lists[1].item(1).data(Qt.UserRole)["text"] == "Third"
        finally:
            reopened.close()
    finally:
        config.reset_active_vault_context(token)


def test_cross_column_drop_keeps_requested_position(qapp, tmp_path: Path, monkeypatch):
    vault = tmp_path / "vault"
    page = vault / "Project" / "Project.md"
    page.parent.mkdir(parents=True)
    content = (
        "- [ ] Move me @stage_next\n"
        "- [ ] Doing first @stage_doing\n"
        "- [ ] Doing last @stage_doing\n"
    )
    page.write_text(content, encoding="utf-8")
    token = config.push_active_vault_context(str(vault))
    try:
        indexer.index_page("/Project/Project.md", content)
        monkeypatch.setattr(config, "load_task_board_filter", lambda: "")
        monkeypatch.setattr(config, "load_task_board_stages", lambda: ["@stage_next", "@stage_doing"])
        board = TaskBoardWindow(vault)
        try:
            task_id = board.lists[1].item(0).data(Qt.UserRole)["id"]
            board.move_task(task_id, 2, 1)
            assert [board.lists[2].item(row).data(Qt.UserRole)["text"] for row in range(3)] == [
                "Doing first", "Move me", "Doing last",
            ]
            assert "Move me @stage_doing" in page.read_text(encoding="utf-8")
            board.undo_move()
            assert page.read_text(encoding="utf-8") == content
            assert board.lists[1].item(0).data(Qt.UserRole)["text"] == "Move me"
            board.move_task(task_id, 2, 1)
        finally:
            board.close()
        reopened = TaskBoardWindow(vault)
        try:
            assert reopened.lists[2].item(1).data(Qt.UserRole)["text"] == "Move me"
        finally:
            reopened.close()
    finally:
        config.reset_active_vault_context(token)


def test_go_to_page_uses_running_window_then_starts_stillpoint(qapp, tmp_path: Path, monkeypatch):
    vault = tmp_path / "vault"
    page = vault / "app" / "page" / "page.md"
    page.parent.mkdir(parents=True)
    page.write_text("- [ ] Task\n", encoding="utf-8")
    token = config.push_active_vault_context(str(vault))
    try:
        indexer.index_page("/app/page/page.md", page.read_text(encoding="utf-8"))
        monkeypatch.setattr(config, "load_task_board_filter", lambda: "")
        board = TaskBoardWindow(vault)
        try:
            task = next(iter(board.tasks.values()))
            assert board.lists[0].item(0).toolTip().startswith("app:page · line")
            assert "app:page" not in board.lists[0].item(0).text()
            menu = board.lists[0]._card_menu(task)
            assert "Go to page" in [action.text() for action in menu.actions()]
            requests, launches = [], []
            monkeypatch.setattr(task_board, "request_open_page", lambda root, path: requests.append((root, path)) or True)
            monkeypatch.setattr(task_board, "launch_stillpoint_page", lambda root, path: launches.append((root, path)))
            board.go_to_page(task)
            assert requests == [(vault, "/app/page/page.md")]
            assert launches == []
            monkeypatch.setattr(task_board, "request_open_page", lambda root, path: False)
            board.go_to_page(task)
            assert launches == [(vault, "/app/page/page.md")]
        finally:
            board.close()
    finally:
        config.reset_active_vault_context(token)
