import json
from pathlib import Path
from datetime import date, timedelta

import pytest
from types import SimpleNamespace

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDateEdit, QCheckBox, QDialog, QLabel, QMessageBox, QPushButton, QInputDialog, QMenu, QToolButton

from sp.app import config, indexer
from sp.app.ui import task_board
from sp.app.ui.task_board import TaskBoardWindow, moved_tags, parse_filter, place_task, stage_for_task
from sp.app.ui.task_panel import TaskPanel


def test_card_font_zoom_resizes_and_persists_without_changing_tasks(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    config.save_panel_font_size("task_board_card_font_size", 12)
    config.save_panel_font_size("task_editor_font_size", 19)
    vault = tmp_path / "vault"
    page = vault / "Tasks" / "Tasks.md"
    page.parent.mkdir(parents=True)
    content = "- [ ] Parent\n\t- [ ] Child\n"
    page.write_text(content)
    token = config.push_active_vault_context(str(vault))
    try:
        indexer.index_page("/Tasks/Tasks.md", content)
        board = TaskBoardWindow(vault)
        qtbot.addWidget(board)
        cards = board.lists[0]
        item = cards.item(1)
        cards.setCurrentItem(item)
        item.setSelected(True)
        cards.setFocus()
        old_height = item.sizeHint().height()
        old_width = cards.parentWidget().minimumWidth()
        before = item.data(Qt.UserRole)
        QTest.mouseClick(board.card_zoom_in, Qt.LeftButton)
        QTest.mouseClick(board.card_zoom_in, Qt.LeftButton)
        assert item.sizeHint().height() > old_height
        assert cards.parentWidget().minimumWidth() > old_width
        assert cards.currentItem() is item and item.isSelected()
        assert item.data(Qt.UserRole) == before
        QTest.mouseClick(board.card_zoom_out, Qt.LeftButton)
        assert cards.font().pointSize() == 13
        board.refresh()
        assert cards.font().pointSize() == 13
        assert all(cards.item(row).sizeHint() == cards.card_size(cards.item(row).data(Qt.UserRole))
                   for row in range(cards.count()))
        board.close()
        reopened = TaskBoardWindow(vault)
        qtbot.addWidget(reopened)
        assert all(lane.font().pointSize() == 13 for lane in reopened.lists)
        assert config.load_panel_font_size("task_editor_font_size") == 19
        assert page.read_text() == content
        reopened.close()
    finally:
        config.reset_active_vault_context(token)


@pytest.mark.parametrize("size", [6, 32])
def test_card_font_zoom_limits(qtbot, tmp_path, monkeypatch, size):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    config.save_panel_font_size("task_board_card_font_size", size)
    token = config.push_active_vault_context(str(tmp_path))
    try:
        board = TaskBoardWindow(tmp_path)
        qtbot.addWidget(board)
        assert board.card_zoom_out.isEnabled() == (size > 6)
        assert board.card_zoom_in.isEnabled() == (size < 32)
        QTest.mouseClick(board.card_zoom_out if size == 6 else board.card_zoom_in, Qt.LeftButton)
        assert all(cards.font().pointSize() == size for cards in board.lists)
        board.close()
    finally:
        config.reset_active_vault_context(token)


def test_board_restores_window_geometry_after_relaunch(qtbot, tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    token = config.push_active_vault_context(str(vault))
    try:
        board = TaskBoardWindow(vault)
        qtbot.addWidget(board)
        board.show()
        board.setGeometry(10, 50, 760, 600)
        QTest.qWait(20)
        expected = board.geometry()
        board.close()
        assert config.load_dialog_geometry("task_board")
        reopened = TaskBoardWindow(vault)
        qtbot.addWidget(reopened)
        reopened.show()
        QTest.qWait(20)
        assert reopened.geometry() == expected
        reopened.close()
    finally:
        config.reset_active_vault_context(token)


def test_card_task_keys_dispatch_without_modified_key_conflicts(qtbot):
    from PySide6.QtWidgets import QListWidgetItem
    calls = []
    board = SimpleNamespace(lists=[], _refreshing=False,
                            task_command=lambda task, command: calls.append((task, command)))
    cards = task_board.BoardList(board, 0)
    board.lists.append(cards)
    qtbot.addWidget(cards)
    item = QListWidgetItem("Task")
    task = {"id": "1"}
    item.setData(Qt.UserRole, task)
    cards.addItem(item)
    cards.setCurrentItem(item)
    for key, command in ((Qt.Key_E, "edit"), (Qt.Key_D, "due"), (Qt.Key_S, "start"),
                         (Qt.Key_T, "tags"), (Qt.Key_R, "remove_indicators")):
        QTest.keyClick(cards, key)
        assert calls[-1] == (task, command)
    QTest.keyClick(cards, Qt.Key_M)
    assert len(calls) == 5


@pytest.mark.parametrize("key", [Qt.Key_L, Qt.Key_Right])
def test_enter_opens_lone_card_after_cross_column_navigation(qtbot, key):
    from PySide6.QtWidgets import QListWidgetItem
    calls = []
    board = SimpleNamespace(lists=[], _refreshing=False, edit_task=calls.append)
    for lane in range(3):
        cards = task_board.BoardList(board, lane)
        board.lists.append(cards)
        qtbot.addWidget(cards)
    task = {"id": "second-column"}
    item = QListWidgetItem("Only card")
    item.setData(Qt.UserRole, task)
    board.lists[1].addItem(item)
    QTest.keyClick(board.lists[0], key)
    assert board.lists[1].currentItem() is item
    QTest.keyClick(board.lists[1], Qt.Key_Return)
    assert calls == [task]
    # A lone card must remain keyboard-accessible even if Qt loses its index.
    board.lists[1].setCurrentRow(-1)
    QTest.keyClick(board.lists[1], Qt.Key_Enter)
    assert calls == [task, task]


def test_board_task_editor_receives_vi_and_notes_without_page_move(qapp, tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    page = vault / "Tasks" / "Tasks.md"
    destination = vault / "Projects" / "Launch" / "Launch.md"
    for path in (page, destination):
        path.parent.mkdir(parents=True)
    page.write_text("- [ ] Call Sarah @phone\n\tAn existing note\n")
    destination.write_text("# Launch\n")
    token = config.push_active_vault_context(str(vault))
    try:
        indexer.index_page("/Tasks/Tasks.md", page.read_text())
        indexer.index_page("/Projects/Launch/Launch.md", destination.read_text())
        monkeypatch.setattr(config, "load_task_board_filter", lambda: "")
        monkeypatch.setattr(config, "load_vi_mode_enabled", lambda: True)
        monkeypatch.setattr(config, "load_vault_accent_color", lambda: "#bd5895")
        board = TaskBoardWindow(vault)
        try:
            calls = []
            class Editor:
                def __init__(self, item, parent, **kwargs):
                    assert item["notes"] == "\tAn existing note"
                    calls.append(kwargs)
                def exec(self): return 0
            monkeypatch.setattr(task_board, "TaskQuickEditor", Editor)
            task = next(iter(board.tasks.values()))
            board.task_command(task, "edit")
            assert calls[0]["vi_mode"]
            assert calls[0]["vault_accent_color"] == "#bd5895"
            assert calls[0]["focus_field"] == "text"
            assert "phone" in calls[0]["known_tags"]
            assert "page_search" not in calls[0]
            labels = [action.text() for action in board.lists[0]._card_menu(task).actions()]
            assert "Set Due Date… (D)" in labels
            assert "Move… (M)" not in labels
        finally:
            board.close()
    finally:
        config.reset_active_vault_context(token)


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


@pytest.mark.parametrize("light", [False, True])
def test_board_task_editor_matches_main_window_appearance(qapp, tmp_path, monkeypatch, light):
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QLabel, QWidget
    from sp.app.ui import theme
    from sp.app.ui.task_quick_editor import TaskQuickEditor

    vault = tmp_path / "vault"
    page = vault / "Tasks" / "Tasks.md"
    page.parent.mkdir(parents=True)
    page.write_text("- [ ] Call Sarah\n\tAn existing note\n")
    token = config.push_active_vault_context(str(vault))
    original_palette, original_font = qapp.palette(), qapp.font()
    background, surface, text = ("#f4f0e8", "#ffffff", "#242126") if light else ("#242129", "#16151b", "#eee9f1")
    overrides = {"page_editor_window.base.bg": background,
                 "markdown_editor.base.bg": surface, "markdown_editor.base.text": text}
    original_theme_value = theme.theme_value
    monkeypatch.setattr(theme, "theme_value", lambda key, default=None:
                        overrides.get(key, original_theme_value(key, default)))
    monkeypatch.setattr(config, "load_vault_accent_color", lambda: "#bd5895")
    monkeypatch.setattr(config, "load_application_font", lambda: original_font.family())
    monkeypatch.setattr(config, "load_application_font_size", lambda: 16)
    monkeypatch.setattr(config, "load_task_board_filter", lambda: "")
    board = main_parent = main_editor = None
    try:
        indexer.index_page("/Tasks/Tasks.md", page.read_text())
        board = TaskBoardWindow(vault)
        assert board.palette().color(QPalette.Window).name() == background
        assert qapp.font().pointSize() == 16
        task = next(iter(board.tasks.values()))
        # The main window applies this same application palette before editing.
        main_parent = QWidget()
        main_editor = TaskQuickEditor(dict(task, notes="\tAn existing note"), main_parent,
                                      vault_accent_color="#bd5895")
        # A stale parent palette must not leak into a newly opened board editor.
        stale = board.palette()
        stale.setColor(QPalette.Window, QColor("#ff0000"))
        board.setPalette(stale)
        inspected = []

        def inspect_editor(editor):
            inspected.append(editor)
            qapp.processEvents()
            assert editor.styleSheet() == main_editor.styleSheet()
            assert editor.size() == main_editor.size()
            assert editor.font() == main_editor.font()
            for role in (QPalette.Window, QPalette.Base, QPalette.Text, QPalette.Highlight):
                assert editor.palette().color(role) == main_editor.palette().color(role)
            assert editor.text_edit.toPlainText() == main_editor.text_edit.toPlainText()
            assert [label.text() for label in editor.findChildren(QLabel, "taskInspectorKey")] == [
                label.text() for label in main_editor.findChildren(QLabel, "taskInspectorKey")]
            return 0

        monkeypatch.setattr(TaskQuickEditor, "exec", inspect_editor)
        board.edit_task(task)
        assert len(inspected) == 1
    finally:
        if main_editor is not None:
            main_editor.close()
        if main_parent is not None:
            main_parent.close()
        if board is not None:
            board.close()
        qapp.setPalette(original_palette)
        qapp.setFont(original_font)
        config.reset_active_vault_context(token)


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
            board.show_done.setChecked(True)
            board.move_task(task_id, 1)
            assert "- [ ] Draft plan" in page.read_text(encoding="utf-8")
            assert "@stage_next" in page.read_text(encoding="utf-8")
        finally:
            board.close()
    finally:
        config.reset_active_vault_context(token)


def test_board_launches_independent_process(tmp_path: Path, monkeypatch):
    calls = []
    monkeypatch.setattr(task_board, "activate_running_board", lambda: False)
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
            assert board.unsaved_filter_label.isHidden()

            board.filter_edit.setText("@other")
            assert board.preset_combo.currentData() == "Project phase 1"
            assert not board.unsaved_filter_label.isHidden()
            assert config.load_task_board_filter_presets() == {"Project phase 1": "@projectx @phase1"}
            board.filter_edit.setText("@projectx @phase1")
            assert board.unsaved_filter_label.isHidden()
            board.filter_edit.setText("@other")
            board.preset_combo.setCurrentIndex(0)
            assert board.unsaved_filter_label.isHidden()
            board.preset_combo.setCurrentIndex(1)
            assert board.filter_edit.text() == "@projectx @phase1"
            assert config.load_task_board_filter() == "@projectx @phase1"

            board.filter_edit.setText("@other")
            board.save_filter_button.click()
            assert config.load_task_board_filter_presets() == {"Project phase 1": "@other"}
            assert board.unsaved_filter_label.isHidden()

            board.delete_filter_preset()
            assert config.load_task_board_filter_presets() == {}
            assert board.filter_edit.text() == "@other"
        finally:
            board.close()
        reopened = TaskBoardWindow(vault)
        try:
            assert reopened.filter_edit.text() == "@other"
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
            assert "Go to task (G)" in [action.text() for action in menu.actions()]
            requests, launches = [], []
            monkeypatch.setattr(task_board, "request_open_page", lambda root, path, **kwargs: requests.append((root, path, kwargs)) or True)
            monkeypatch.setattr(task_board, "launch_stillpoint_page", lambda root, path, **kwargs: launches.append((root, path, kwargs)))
            board.go_to_page(task)
            assert requests == [(vault, "/app/page/page.md", {"line": 1})]
            assert launches == []
            monkeypatch.setattr(task_board, "request_open_page", lambda root, path, **kwargs: False)
            board.go_to_page(task)
            assert launches == [(vault, "/app/page/page.md", {"line": 1})]
        finally:
            board.close()
    finally:
        config.reset_active_vault_context(token)



@pytest.fixture
def board_setup(qtbot, tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    page = vault / "Project" / "Project.md"
    page.parent.mkdir(parents=True)
    today = date.today()
    original = (
        f"- [ ] First @stage_next <{today}\n"
        f"- [ ] Second @stage_next >{today+timedelta(days=2)}\n"
        f"- [ ] Third @stage_next <{today-timedelta(days=2)}\n"
        "- [ ] Fourth @stage_next\n"
        f"- [ ] Doing @stage_doing <{today}\n"
        f"- [x] Finished <{today-timedelta(days=2)}\n"
    )
    page.write_text(original)
    token = config.push_active_vault_context(str(vault))
    monkeypatch.setattr(config, "load_task_board_stages", lambda: ["@stage_next", "@stage_doing"])
    monkeypatch.setattr(config, "load_task_board_filter", lambda: "")
    try:
        indexer.index_page("/Project/Project.md", original)
        config.save_task_board_show_done(True)
        board = TaskBoardWindow(vault)
        qtbot.addWidget(board)
        yield board, page, original
        board.close()
    finally:
        config.reset_active_vault_context(token)


def card_texts(cards):
    return [cards.item(row).data(Qt.UserRole)["text"] for row in range(cards.count())]


@pytest.mark.parametrize("status,target", [("todo", "done"), ("done", "todo")])
def test_board_hover_checkbox_persists_completion_and_supports_undo(board_setup, status, target):
    board, page, original = board_setup
    if status == "done":
        board.show_done.setChecked(True)
    task = next(task for task in board.tasks.values() if task["status"] == status)
    board.lists[0].task_preview.completionRequested.emit(task)
    expected = "[x]" if target == "done" else "[ ]"
    assert expected in page.read_text().splitlines()[task["line"] - 1]
    assert board.undo_button.isEnabled()
    board.undo_move()
    assert page.read_text() == original


@pytest.mark.parametrize("save_edits", [False, True])
def test_board_editor_source_link_uses_go_to_page_after_saving(board_setup, qapp, monkeypatch, save_edits):
    from sp.app.ui.save_changes_dialog import SaveChangesDialog

    board, page, original = board_setup
    task = next(task for task in board.tasks.values() if task["text"] == "First")
    opened = []
    monkeypatch.setattr(board, "go_to_page", lambda item: opened.append((item, page.read_text())))
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Save)

    def follow_source(dialog):
        dialog.show()
        if save_edits:
            dialog.text_edit.load_task_text("Updated task")
        dialog.findChild(QLabel, "taskSourcePath").linkActivated.emit("source")
        assert opened == []
        return dialog.result()

    monkeypatch.setattr(task_board.TaskQuickEditor, "exec", follow_source)
    board.edit_task(task)
    qapp.processEvents()
    assert len(opened) == 1
    assert opened[0][0]["path"] == task["path"]
    assert ("Updated task" in opened[0][1]) == save_edits
    if not save_edits:
        assert page.read_text() == original


def test_column_sort_toggles_preserve_selection_and_manual_order(board_setup):
    board, page, original = board_setup
    content = original.replace("First @stage_next", "First @stage_next !!").replace(
        "Third @stage_next", "Third @stage_next !!"
    )
    page.write_text(content)
    indexer.index_page("/Project/Project.md", content)
    board.refresh()
    cards = board.lists[1]
    doing = board.lists[2]
    buttons = board._column_sort_buttons["stage:@stage_next"]
    priority, dates = buttons["priority"], buttons["due"]
    doing_dates = board._column_sort_buttons["stage:@stage_doing"]["due"]
    manual = config.load_task_board_order()
    cards.item(0).setSelected(True)
    cards.item(2).setSelected(True)

    priority.click()
    assert card_texts(cards) == ["First", "Third", "Second", "Fourth"]
    dates.click()
    assert dates.text() == "Due ↑"
    assert priority.text() == "!! off" and not priority.isChecked()
    assert card_texts(cards) == ["Third", "First", "Second", "Fourth"]
    dates.click()
    assert dates.text() == "Due ↓"
    assert card_texts(cards) == ["First", "Third", "Second", "Fourth"]
    assert card_texts(doing) == ["Doing"]
    assert not doing_dates.isChecked()
    priority.click()
    assert card_texts(cards) == ["First", "Third", "Second", "Fourth"]
    assert dates.text() == "Due off" and not dates.isChecked()
    priority.click()
    assert card_texts(cards) == ["Second", "Fourth", "First", "Third"]
    assert {item.text() for item in cards.selectedItems()} == {"First", "Third"}
    priority.click()
    assert not any(button.isChecked() for button in buttons.values())
    assert card_texts(cards) == ["First", "Second", "Third", "Fourth"]
    assert config.load_task_board_order() == manual
    assert page.read_text() == content


def test_saved_board_filter_restores_text_and_date_filters(board_setup, monkeypatch):
    board, _, _ = board_setup
    today = date.today()
    board.filter_edit.setText("@stage_next")
    board.set_date_filter(today, today + timedelta(days=2))
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Next by date", True))
    board.save_filter_preset()
    board.clear_filters()
    board.set_date_filter(preset="unscheduled")
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Unscheduled", True))
    board.save_filter_preset()

    config.save_task_board_filter_presets({**config.load_task_board_filter_presets(), "Legacy": "@stage_doing"})
    board._reload_filter_presets()
    for name, expected in (
        ("Next by date", {"First", "Second"}),
        ("Unscheduled", {"Fourth"}),
        ("Legacy", {"Doing"}),
    ):
        board.preset_combo.setCurrentIndex(board.preset_combo.findData(name))
        assert {task["text"] for task in board.tasks.values()} == expected
        assert board.preset_combo.currentData() == name
        assert board.date_filter_button.isChecked() == (name != "Legacy")


def test_calendar_changes_update_the_selected_saved_board_filter(board_setup, monkeypatch):
    board, _, _ = board_setup
    presets = {"Search": "ir @stage_next", "Doing": "@stage_doing"}
    config.save_task_board_filter_presets(presets)
    board._reload_filter_presets()
    search_index = board.preset_combo.findData("Search")
    board.preset_combo.setCurrentIndex(search_index)
    assert card_texts(board.lists[1]) == ["First", "Third"]
    assert board.unsaved_filter_label.isHidden()

    board.open_date_filter()
    next(button for button in board._date_dialog.findChildren(QPushButton) if button.text() == "Today").click()
    assert board.preset_combo.currentData() == "Search"
    assert board.filter_edit.text() == "ir @stage_next"
    assert card_texts(board.lists[1]) == ["First"]
    assert config.load_task_board_filter_presets() == presets
    assert not board.unsaved_filter_label.isHidden()

    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: pytest.fail("Updating prompted for a name"))
    board.save_filter_button.click()
    assert config.load_task_board_filter_presets() == {
        **presets, "Search": {"text": "ir @stage_next", "date_preset": "today"},
    }
    assert board.preset_combo.currentData() == "Search"
    assert board.unsaved_filter_label.isHidden()
    board.preset_combo.setCurrentIndex(board.preset_combo.findData("Doing"))
    assert not board.date_filter_button.isChecked()
    board.preset_combo.setCurrentIndex(search_index)
    assert board.date_filter_button.isChecked()
    assert card_texts(board.lists[1]) == ["First"]

    board.set_date_filter()
    assert board.preset_combo.currentData() == "Search"
    assert card_texts(board.lists[1]) == ["First", "Third"]
    assert not board.unsaved_filter_label.isHidden()
    board.save_filter_button.click()
    assert config.load_task_board_filter_presets() == presets
    assert board.unsaved_filter_label.isHidden()


def test_column_date_filter_matches_selected_field_and_round_trips_in_preset(board_setup, monkeypatch):
    board, page, original = board_setup
    today = date.today()
    content = original.replace("First @stage_next", f"First @stage_next >{today + timedelta(days=3)}")
    page.write_text(content)
    indexer.index_page("/Project/Project.md", content)
    board.refresh()
    column = board.lists[1]
    button = next(
        button for button in column.parentWidget().findChildren(QToolButton)
        if button.accessibleName().endswith("Filter by date field")
    )
    sort_by_date = board._column_sort_buttons["stage:@stage_next"]["start"]
    all_dates, start_only, due_only = button.menu().actions()

    start_only.trigger()
    assert button.isChecked() and button.text() == "Start"
    assert card_texts(column) == ["First", "Second"]
    assert card_texts(board.lists[2]) == ["Doing"]
    sort_by_date.click()
    assert card_texts(column) == ["Second", "First"]
    sort_by_date.click()
    sort_by_date.click()
    board.set_date_filter(today, today)
    assert card_texts(column) == []
    assert card_texts(board.lists[2]) == ["Doing"]
    due_only.trigger()
    assert button.text() == "Due"
    assert card_texts(column) == ["First"]
    board.set_date_filter()
    assert card_texts(column) == ["First", "Third"]
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Next due dates", True))
    board.save_filter_preset()

    all_dates.trigger()
    assert card_texts(column) == ["First", "Second", "Third", "Fourth"]
    assert board.preset_combo.currentData() == "Next due dates"
    assert not board.unsaved_filter_label.isHidden()
    board.preset_combo.setCurrentIndex(0)
    board.preset_combo.setCurrentIndex(board.preset_combo.findData("Next due dates"))
    assert due_only.isChecked()
    assert card_texts(column) == ["First", "Third"]
    assert board.unsaved_filter_label.isHidden()
    board.clear_filters()
    assert all_dates.isChecked() and not button.isChecked()


def test_shift_arrows_and_vi_select_ranges_and_survive_refresh(board_setup):
    board, _, _ = board_setup
    cards = board.lists[1]
    cards.setFocus()
    cards.setCurrentRow(0)
    QTest.keyClick(cards, Qt.Key_Down, Qt.ShiftModifier)
    QTest.keyClick(cards, Qt.Key_J, Qt.ShiftModifier)
    assert [cards.row(item) for item in cards.selectedItems()] == [0, 1, 2]
    QTest.keyClick(cards, Qt.Key_Up, Qt.ShiftModifier)
    assert [cards.row(item) for item in cards.selectedItems()] == [0, 1]
    board.refresh()
    assert [cards.row(item) for item in cards.selectedItems()] == [0, 1]
    assert cards.currentRow() == 1
    QTest.keyClick(cards, Qt.Key_L)
    assert board.lists[2].hasFocus()
    assert board.lists[2].currentRow() == 0
    assert not cards.selectedItems()
    QTest.keyClick(board.lists[2], Qt.Key_H)
    assert cards.hasFocus()
    assert cards.currentRow() == 0


def test_multi_drag_payload_and_drop_preserve_card_order(board_setup, monkeypatch):
    board, page, original = board_setup
    cards = board.lists[1]
    cards.setCurrentRow(0)
    QTest.keyClick(cards, Qt.Key_Down, Qt.ShiftModifier)
    payloads = []
    class Drag:
        def __init__(self, source):
            pass
        def setMimeData(self, mime):
            payloads.append(mime)
        def setPixmap(self, pixmap):
            assert not pixmap.isNull()
        def setHotSpot(self, point):
            pass
        def exec(self, action):
            pass
    monkeypatch.setattr(task_board, "QDrag", Drag)
    # Press an already-selected card, as a real mouse drag does.
    point = cards.visualItemRect(cards.item(0)).center()
    QTest.mousePress(cards.viewport(), Qt.LeftButton, pos=point)
    cards.startDrag(Qt.MoveAction)
    payload = json.loads(bytes(payloads[0].data(task_board.MIME)))
    assert len(payload["ids"]) == 2
    target = board.lists[2]
    target._show_placeholder(QPoint(0, 0))
    target.dropEvent(SimpleNamespace(mimeData=lambda: payloads[0], position=lambda: QPointF(0, 0),
                                    acceptProposedAction=lambda: None))
    assert card_texts(target) == ["First", "Second", "Doing"]
    assert len(target.selectedItems()) == 2
    assert "First @stage_doing" in page.read_text()
    assert "Second @stage_doing" in page.read_text()
    board.undo_move()
    assert page.read_text() == original
    assert card_texts(board.lists[1]) == ["First", "Second", "Third", "Fourth"]


def test_multi_reorder_is_one_undo_and_retains_hidden_neighbors(board_setup):
    board, page, original = board_setup
    cards = board.lists[1]
    ids = [cards.item(row).data(Qt.UserRole)["id"] for row in (0, 1)]
    board.move_tasks(ids, 1, 4)
    assert card_texts(board.lists[1]) == ["Third", "Fourth", "First", "Second"]
    assert page.read_text() == original
    board.undo_move()
    assert card_texts(board.lists[1]) == ["First", "Second", "Third", "Fourth"]


def test_failed_multi_move_rolls_back_earlier_changes(board_setup, monkeypatch):
    board, page, original = board_setup
    ids = [board.lists[1].item(row).data(Qt.UserRole)["id"] for row in (0, 1)]
    real = task_board.mutate_task
    calls = []
    def mutate(*args, **kwargs):
        calls.append(True)
        if len(calls) == 2:
            raise task_board.TaskConflictError("Second card changed")
        return real(*args, **kwargs)
    monkeypatch.setattr(task_board, "mutate_task", mutate)
    warnings = []
    monkeypatch.setattr(task_board.QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    before_order = list(board._order_keys)
    board.move_tasks(ids, 2)
    assert page.read_text() == original
    assert board._order_keys == before_order
    assert warnings == ["Second card changed"]
    assert card_texts(board.lists[1]) == ["First", "Second", "Third", "Fourth"]


def test_date_filters_and_escape_clear_from_cards_and_search(board_setup):
    board, _, _ = board_setup
    today = date.today()
    assert not board.date_filter_button.icon().isNull()
    board.set_date_filter(today, today, "today")
    assert {task["text"] for task in board.tasks.values()} == {"First", "Doing"}
    board.filter_edit.setText("First")
    board._filter_timer.stop()
    board._filter_changed()
    assert len(board.tasks) == 1
    QTest.keyClick(board.filter_edit, Qt.Key_Escape)
    assert board.filter_edit.text() == ""
    assert len(board.tasks) == 6
    assert not board.date_filter_button.isChecked()
    board.set_date_filter(None, today-timedelta(days=1), "overdue")
    assert [task["text"] for task in board.tasks.values()] == ["Third"]
    board.set_date_filter(preset="unscheduled")
    assert [task["text"] for task in board.tasks.values()] == ["Fourth"]
    QTest.keyClick(board.lists[1], Qt.Key_Escape)
    assert len(board.tasks) == 6
    board.set_date_filter(today+timedelta(days=1), today+timedelta(days=3))
    assert [task["text"] for task in board.tasks.values()] == ["Second"]


def test_calendar_context_menu_clears_only_the_date_filter(board_setup):
    board, _, _ = board_setup
    calendar = board.date_filter_button
    calendar.customContextMenuRequested.emit(QPoint())
    assert calendar.findChild(QMenu) is None

    board.filter_edit.setText("@stage_next")
    today = date.today()
    board.set_date_filter(today, today, "today")
    assert calendar.isChecked()
    assert card_texts(board.lists[1]) == ["First"]
    calendar.customContextMenuRequested.emit(QPoint())
    menu = calendar.findChild(QMenu)
    assert menu.isVisible()
    assert [action.text() for action in menu.actions()] == ["Clear date filter"]
    menu.actions()[0].trigger()
    menu.close()
    assert not calendar.isChecked()
    assert board.filter_edit.text() == "@stage_next"
    assert card_texts(board.lists[1]) == ["First", "Second", "Third", "Fourth"]


@pytest.mark.parametrize("key,modifiers", [(Qt.Key_Tab, Qt.NoModifier), (Qt.Key_Return, Qt.NoModifier),
                                         (Qt.Key_Enter, Qt.NoModifier), (Qt.Key_Enter, Qt.KeypadModifier)])
def test_search_accept_focuses_first_filtered_card_without_waiting_for_debounce(board_setup, key, modifiers):
    board, _, _ = board_setup
    board.show()
    board.filter_edit.setFocus()
    board.filter_edit.setText("Doing")
    QTest.keyClick(board.filter_edit, key, modifiers)
    assert board.lists[2].hasFocus()
    assert board.lists[2].currentItem().text() == "Doing"
    assert board.lists[2].currentItem().isSelected()
    assert board.filter_edit.text() == "Doing"
    assert not board._filter_timer.isActive()

    board.filter_edit.setFocus()
    board.filter_edit.setText("")
    QTest.keyClick(board.filter_edit, key, modifiers)
    assert board.lists[1].hasFocus()
    assert board.lists[1].currentItem().text() == "First"
    QTest.keyClick(board.lists[1], Qt.Key_Down)
    assert board.lists[1].currentItem().text() == "Second"


@pytest.mark.parametrize("key", [Qt.Key_Return, Qt.Key_Enter])
def test_enter_with_no_matching_cards_keeps_search_focus(board_setup, monkeypatch, key):
    board, _, _ = board_setup
    opened = []
    monkeypatch.setattr(board, "edit_task", opened.append)
    board.filter_edit.setFocus()
    board.filter_edit.setText("No matching tasks")
    QTest.keyClick(board.filter_edit, key)
    assert board.filter_edit.hasFocus()
    assert board.filter_edit.text() == "No matching tasks"
    assert not board._filter_timer.isActive()
    assert not any(cards.count() for cards in board.lists)
    assert not opened


def test_question_mark_opens_shortcuts_only_outside_search(board_setup):
    board, _, _ = board_setup
    board.show()
    board.filter_edit.setFocus()
    QApplication.processEvents()
    QTest.keyClicks(board.filter_edit, "?")
    assert board.filter_edit.text() == "?"
    assert not board.findChildren(QDialog)

    for widget, modifiers in ((board.lists[1], Qt.ShiftModifier), (board.save_filter_button, Qt.NoModifier)):
        widget.setFocus()
        QTest.keyClick(widget, Qt.Key_Question, modifiers)
        dialog = next(dialog for dialog in board.findChildren(QDialog) if dialog.isVisible())
        assert dialog.windowTitle() == "Task Board Shortcuts"
        QTest.keyClick(dialog, Qt.Key_Escape)
        assert not dialog.isVisible()
    assert board.filter_edit.text() == "?"


def test_board_fullscreen_button_and_shortcut_preserve_search_typing(board_setup):
    board, _, _ = board_setup
    board.show()
    board.lists[1].setFocus()
    QApplication.processEvents()
    button = board.fullscreen_button
    assert button.geometry().left() > board.undo_button.geometry().right()
    assert not button.icon().isNull()

    QTest.keyClick(board.lists[1], Qt.Key_F, Qt.ShiftModifier)
    assert board.isFullScreen()
    assert button.accessibleName() == "Exit fullscreen"
    button.click()
    assert not board.isFullScreen()
    assert button.accessibleName() == "Enter fullscreen"

    board.filter_edit.setFocus()
    QTest.keyClick(board.filter_edit, Qt.Key_F, Qt.ShiftModifier)
    assert board.filter_edit.text().casefold() == "f"
    assert not board.isFullScreen()


@pytest.mark.parametrize("focus", ["cards", "toolbar", "filter"])
def test_escape_selects_first_card_then_tag_typing_focuses_filter(board_setup, monkeypatch, focus):
    board, _, _ = board_setup
    monkeypatch.setattr(board, "task_command", lambda *args: pytest.fail("Typing a tag invoked a card action"))
    board.filter_edit.setText("First")
    board._filter_timer.stop()
    board._filter_changed()
    target = {"cards": board.lists[1], "toolbar": board.save_filter_button,
              "filter": board.filter_edit}[focus]
    target.setFocus()
    QTest.keyClick(target, Qt.Key_Escape)
    first = next(cards for cards in board.lists if cards.count())
    assert first.hasFocus()
    assert first.currentRow() == 0
    assert board.filter_edit.text() == ""
    QTest.keyClicks(board.focusWidget(), "@")
    assert board.filter_edit.hasFocus()
    assert board.filter_edit.text() == "@"
    QTest.keyClicks(board.focusWidget(), "stage_next")
    assert board.filter_edit.text() == "@stage_next"
    board._filter_timer.stop()
    board._filter_changed()
    assert board.filter_edit.hasFocus()
    assert len(board.tasks) == 4


def test_find_shortcut_focuses_filter_and_typing_preserves_card_navigation(board_setup):
    from PySide6.QtGui import QKeySequence
    board, _, _ = board_setup
    board.clear_filters()
    cards = board.lists[1]
    QTest.keyClick(cards, Qt.Key_J)
    assert cards.currentRow() == 1
    assert cards.hasFocus()
    QTest.keyClicks(cards, "w")
    assert board.filter_edit.hasFocus()
    assert board.filter_edit.text() == "w"
    board.clear_filters()
    QTest.keySequence(board.focusWidget(), QKeySequence(QKeySequence.Find))
    assert board.filter_edit.hasFocus()
    QTest.keyClicks(board.filter_edit, "filter")
    assert board.filter_edit.text() == "filter"


def test_escape_on_empty_board_keeps_card_area_ready_for_typing(board_setup):
    board, page, _ = board_setup
    page.write_text("# No tasks\n")
    indexer.index_page("/Project/Project.md", page.read_text())
    board.clear_filters()
    assert board.lists[0].hasFocus()
    assert not any(cards.count() for cards in board.lists)
    QTest.keyClicks(board.focusWidget(), "@")
    assert board.filter_edit.hasFocus()
    assert board.filter_edit.text() == "@"


def test_vi_enter_and_saved_filter_chooser_with_modified_keys(board_setup, monkeypatch):
    board, _, _ = board_setup
    cards = board.lists[1]
    cards.setCurrentRow(0)
    edited = []
    monkeypatch.setattr(board, "edit_task", lambda task: edited.append(task["text"]))
    QTest.keyClick(cards, Qt.Key_J)
    QTest.keyClick(cards, Qt.Key_Return)
    assert edited == ["Second"]
    config.save_task_board_filter_presets({"First only": "First", "Second only": "Second", "Third only": "Third"})
    board._reload_filter_presets()
    QTest.keyClick(cards, Qt.Key_F)
    choices = board._saved_filter_choices
    QTest.keyClick(choices, Qt.Key_J, Qt.ControlModifier)
    assert choices.currentRow() == 1
    QTest.keyClick(choices, Qt.Key_J, Qt.ShiftModifier)
    assert choices.currentRow() == 2
    QTest.keyClick(choices, Qt.Key_Up, Qt.ControlModifier | Qt.ShiftModifier)
    assert choices.currentRow() == 1
    QTest.keyClick(choices, Qt.Key_Return)
    assert board.filter_edit.text() == "Second"
    assert [task["text"] for task in board.tasks.values()] == ["Second"]
    assert not board.windowIcon().isNull()


def test_refresh_preserves_current_card_when_board_list_loses_focus(board_setup, monkeypatch):
    board, _, _ = board_setup
    cards = board.lists[1]
    cards.setCurrentRow(1)
    task = cards.currentItem().data(Qt.UserRole)
    board.filter_edit.setFocus()
    board.refresh()
    assert cards.currentItem() is not None
    assert cards.currentItem().data(Qt.UserRole)["id"] == task["id"]
    opened = []
    monkeypatch.setattr(board, "edit_task", opened.append)
    cards.setFocus()
    QTest.keyClick(cards, Qt.Key_Return)
    assert opened[0]["id"] == task["id"]


@pytest.mark.parametrize("right,left", [(Qt.Key_L, Qt.Key_H), (Qt.Key_Right, Qt.Key_Left)])
@pytest.mark.parametrize("modifiers", [Qt.NoModifier, Qt.KeypadModifier])
def test_one_key_moves_to_adjacent_column(board_setup, qapp, right, left, modifiers):
    board, _, _ = board_setup
    source = board.lists[1]
    source.setFocus()
    source.setCurrentRow(0)
    qapp.processEvents()
    for key, expected in ((right, 2), (right, 3), (left, 2), (left, 1), (left, 0), (right, 1)):
        QTest.keyClick(qapp.focusWidget(), key, modifiers)
        qapp.processEvents()
        assert qapp.focusWidget() is board.lists[expected]
        if board.lists[expected].count():
            assert board.lists[expected].currentItem() is not None
            assert board.lists[expected].currentItem().isSelected()


@pytest.mark.parametrize("right,left", [(Qt.Key_L, Qt.Key_H), (Qt.Key_Right, Qt.Key_Left)])
@pytest.mark.parametrize("modifiers", [Qt.NoModifier, Qt.KeypadModifier])
def test_horizontal_card_navigation_visits_empty_columns(qtbot, qapp, right, left, modifiers):
    from PySide6.QtWidgets import QMainWindow, QWidget, QHBoxLayout, QListWidgetItem
    board = QMainWindow()
    board.lists = []
    board._refreshing = False
    body = QWidget()
    layout = QHBoxLayout(body)
    board.setCentralWidget(body)
    for lane in range(5):
        cards = task_board.BoardList(board, lane)
        board.lists.append(cards)
        layout.addWidget(cards)
        if lane in (0, 2, 4):
            item = QListWidgetItem(f"Card in {lane}")
            item.setData(Qt.UserRole, {"id": str(lane)})
            cards.addItem(item)
    qtbot.addWidget(board)
    board.lists[0].setFocus()
    board.lists[0].setCurrentRow(0)
    qapp.processEvents()
    for key, expected in ((right, 1), (right, 2), (right, 3), (right, 4), (right, 4),
                          (left, 3), (left, 2), (left, 1), (left, 0), (left, 0)):
        QTest.keyClick(qapp.focusWidget(), key, modifiers)
        qapp.processEvents()
        assert qapp.focusWidget() is board.lists[expected]
        selected = [(index, cards.row(item)) for index, cards in enumerate(board.lists) for item in cards.selectedItems()]
        assert selected == ([(expected, 0)] if board.lists[expected].count() else [])


@pytest.mark.parametrize("key,modifiers", [(Qt.Key_L, Qt.NoModifier), (Qt.Key_Right, Qt.KeypadModifier)])
def test_window_navigation_resumes_from_last_column(board_setup, qapp, key, modifiers):
    board, _, _ = board_setup
    board.lists[2].setFocus()
    board.lists[2].setCurrentRow(0)
    qapp.processEvents()
    # Reproduce a navigation key arriving at the window after toolbar focus.
    board.save_filter_button.setFocus()
    QTest.keyClick(qapp.focusWidget(), key, modifiers)
    qapp.processEvents()
    assert qapp.focusWidget() is board.lists[3]


def test_multi_page_move_done_and_undo_restore_every_page(board_setup):
    board, page, original = board_setup
    other = page.parents[1] / "Other" / "Other.md"
    other.parent.mkdir()
    second_original = "- [ ] Elsewhere @stage_next\n"
    other.write_text(second_original)
    indexer.index_page("/Other/Other.md", second_original)
    board.refresh()
    ids = [task["id"] for task in board.tasks.values() if task["text"] in {"First", "Elsewhere"}]
    board.move_tasks(ids, len(board.lists)-1)
    assert "- [x] First" in page.read_text()
    assert "- [x] Elsewhere" in other.read_text()
    board.undo_move()
    assert page.read_text() == original
    assert other.read_text() == second_original


def test_calendar_popup_applies_inclusive_date_range(board_setup):
    board, _, _ = board_setup
    board.open_date_filter()
    dialog = board._date_dialog
    checks = dialog.findChildren(QCheckBox)
    edits = dialog.findChildren(QDateEdit)
    for enabled in checks:
        enabled.setChecked(True)
    from PySide6.QtCore import QDate
    today = date.today()
    edits[0].setDate(QDate(today.year, today.month, today.day))
    edits[1].setDate(edits[0].date().addDays(2))
    next(button for button in dialog.findChildren(QPushButton) if button.text() == "Apply").click()
    assert board.date_filter_button.isChecked()
    assert {task["text"] for task in board.tasks.values()} == {"First", "Second", "Doing"}


def test_saved_filter_key_does_not_interrupt_search_typing(board_setup):
    board, _, _ = board_setup
    config.save_task_board_filter_presets({"First only": "First"})
    board._reload_filter_presets()
    board.filter_edit.setFocus()
    QTest.keyClicks(board.filter_edit, "filter")
    assert board.filter_edit.text() == "filter"
    assert not getattr(board, "_saved_filter_popup", None)
    board.save_filter_button.setFocus()
    QTest.keyClick(board.save_filter_button, Qt.Key_F)
    assert board._saved_filter_popup.isVisible()
    board._saved_filter_popup.close()


@pytest.mark.parametrize("modifier", [Qt.ControlModifier, Qt.MetaModifier])
@pytest.mark.parametrize("key,lane", [(Qt.Key_Left, 0), (Qt.Key_H, 0), (Qt.Key_Right, 2), (Qt.Key_L, 2)])
def test_bulk_move_keys_preserve_order_selection_and_single_undo(board_setup, modifier, key, lane):
    board, page, original = board_setup
    source = board.lists[1]
    source.setCurrentRow(0)
    source.setFocus()
    QTest.keyClick(source, Qt.Key_Down, Qt.ShiftModifier)
    QTest.keyClick(source, key, modifier | Qt.ShiftModifier)
    target = board.lists[lane]
    assert [item.data(Qt.UserRole)["text"] for item in sorted(target.selectedItems(), key=target.row)] == ["First", "Second"]
    assert card_texts(target)[-2:] == ["First", "Second"]
    assert card_texts(source) == ["Third", "Fourth"]
    assert target.hasFocus()
    board.undo_move()
    assert page.read_text() == original
    assert card_texts(board.lists[1]) == ["First", "Second", "Third", "Fourth"]


def test_repeated_bulk_key_moves_keep_selection_and_stop_at_board_edge(board_setup):
    board, page, original = board_setup
    board.show_done.setChecked(True)
    source = board.lists[1]
    source.setCurrentRow(0)
    source.setFocus()
    QTest.keyClick(source, Qt.Key_Down, Qt.ShiftModifier)
    chord = Qt.ControlModifier | Qt.ShiftModifier
    QTest.keyClick(source, Qt.Key_Right, chord)
    QTest.keyClick(board.lists[2], Qt.Key_L, chord)
    done = board.lists[-1]
    assert {item.data(Qt.UserRole)["text"] for item in done.selectedItems()} == {"First", "Second"}
    assert "- [x] First" in page.read_text()
    assert "- [x] Second" in page.read_text()
    last_receipt = board._undo_receipt
    QTest.keyClick(done, Qt.Key_Right, chord)
    assert board._undo_receipt is last_receipt
    assert len(done.selectedItems()) == 2
    board.undo_move()
    assert {item.data(Qt.UserRole)["text"] for item in board.lists[2].selectedItems()} == {"First", "Second"}
