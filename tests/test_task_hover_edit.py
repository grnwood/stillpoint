from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QPalette, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QToolButton

from sp.app.ui.markdown_editor import MarkdownEditor


def _hover_block(editor: MarkdownEditor, block_number: int) -> None:
    block = editor.document().findBlockByNumber(block_number)
    cursor = QTextCursor(block)
    rect = editor.cursorRect(cursor)
    QTest.mouseMove(editor.viewport(), QPoint(8, rect.center().y()))


def test_main_editor_reuses_one_hover_button_for_vi_tasks(qtbot, qapp) -> None:
    editor = MarkdownEditor()
    editor.set_markdown("- [ ] Call Sarah\n\nNot a task\n- [x] Done\n")
    editor.set_task_hover_edit_enabled(True)
    qtbot.addWidget(editor)
    editor.set_vi_mode_enabled(True)
    qapp.processEvents()

    text_x_before_hover = editor.cursorRect(QTextCursor(editor.document().firstBlock())).left()
    _hover_block(editor, 0)
    button = editor.findChild(QToolButton, "taskHoverEditButton")
    assert button is not None and button.isVisible()
    assert len(editor.findChildren(QToolButton, "taskHoverEditButton")) == 1
    assert editor._task_hover_block_number == 0
    assert button.geometry().right() < editor.viewport().geometry().left()
    assert editor.cursorRect(QTextCursor(editor.document().firstBlock())).left() == text_x_before_hover

    _hover_block(editor, 2)
    assert not button.isVisible()

    _hover_block(editor, 3)
    assert button.isVisible()
    assert editor._task_hover_block_number == 3


def test_hover_edit_button_emits_task_block_and_hides_in_insert_mode(qtbot, qapp) -> None:
    editor = MarkdownEditor()
    editor.set_markdown("- [ ] Call Sarah\n")
    editor.set_task_hover_edit_enabled(True)
    qtbot.addWidget(editor)
    editor.set_vi_mode_enabled(True)
    qapp.processEvents()
    requested: list[tuple[int, object]] = []
    editor.taskEditRequested.connect(lambda block, anchor: requested.append((block, anchor)))

    _hover_block(editor, 0)
    button = editor.findChild(QToolButton, "taskHoverEditButton")
    QTest.mouseClick(button, Qt.LeftButton)
    assert requested and requested[0][0] == 0

    QTest.mouseMove(editor.viewport(), QPoint(40, editor.viewport().height() - 4))
    _hover_block(editor, 0)
    assert button.isVisible()
    editor._enter_vi_insert_mode()
    assert not button.isVisible()


def test_hover_edit_pencil_uses_dark_ink_on_light_theme(qtbot) -> None:
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    palette = editor.palette()
    palette.setColor(QPalette.Base, QColor("#ffffff"))
    palette.setColor(QPalette.Window, QColor("#ffffff"))
    editor.setPalette(palette)

    editor._style_task_hover_edit_button()

    button = editor.findChild(QToolButton, "taskHoverEditButton")
    assert button.palette().color(QPalette.ButtonText).name() == "#181818"
    assert "color: #181818" in button.styleSheet()


def test_vi_e_requests_editor_for_task_on_cursor_line(qtbot, qapp) -> None:
    editor = MarkdownEditor()
    editor.set_markdown("Not a task\n- [ ] Call Sarah\n")
    editor.set_task_hover_edit_enabled(True)
    qtbot.addWidget(editor)
    editor.set_vi_mode_enabled(True)
    editor.show()
    editor.setFocus()
    requested: list[tuple[int, object]] = []
    editor.taskEditRequested.connect(lambda block, anchor: requested.append((block, anchor)))

    task_block = editor.document().findBlockByNumber(1)
    editor.setTextCursor(QTextCursor(task_block))
    QTest.keyClick(editor, Qt.Key_E)

    assert requested and requested[0][0] == 1

    requested.clear()
    editor.setTextCursor(QTextCursor(editor.document().findBlockByNumber(0)))
    QTest.keyClick(editor, Qt.Key_E)
    assert requested == []


def test_non_vi_ctrl_alt_e_requests_editor_for_task_on_cursor_line(qtbot, qapp) -> None:
    editor = MarkdownEditor()
    editor.set_markdown("Not a task\n- [ ] Call Sarah\n")
    editor.set_task_hover_edit_enabled(True)
    qtbot.addWidget(editor)
    editor.show()
    editor.setFocus()
    requested: list[tuple[int, object]] = []
    editor.taskEditRequested.connect(lambda block, anchor: requested.append((block, anchor)))

    task_block = editor.document().findBlockByNumber(1)
    editor.setTextCursor(QTextCursor(task_block))
    QTest.keyClick(editor, Qt.Key_E, Qt.ControlModifier | Qt.AltModifier)

    assert requested and requested[0][0] == 1


@pytest.mark.parametrize("marker", ["☐", "☑", "()", "(x)", "(*)"])
def test_new_compact_task_opens_shared_editor_without_lookup_warning(qtbot, marker):
    from types import SimpleNamespace
    from sp.app.ui.main_window import MainWindow

    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.setPlainText(marker + "New task with spaces")
    editor.document().setModified(False)
    opened = []
    panel = SimpleNamespace(edit_task=lambda task, **kwargs: opened.append(task))
    owner = SimpleNamespace(editor=editor, current_path="/Page/Page.md", _dirty_flag=False,
                            right_panel=SimpleNamespace(task_panel=panel))
    MainWindow._edit_task_from_main_editor(owner, 0, QPoint(10, 10))
    assert len(opened) == 1
    assert opened[0]["text"] == "New task with spaces"
    assert opened[0]["line"] == 1
    assert opened[0]["status"] == ("todo" if marker in ("☐", "()") else "done")


def test_vi_space_toggles_task_on_cursor_line(qtbot, qapp) -> None:
    editor = MarkdownEditor()
    editor.set_markdown("- [ ] Call Sarah\n")
    qtbot.addWidget(editor)
    editor.set_vi_mode_enabled(True)
    editor.show()
    editor.setFocus()

    editor.setTextCursor(QTextCursor(editor.document().firstBlock()))
    QTest.keyClick(editor, Qt.Key_Space)
    assert editor.to_markdown().splitlines()[0] == "- [x] Call Sarah"

    QTest.keyClick(editor, Qt.Key_Space)
    assert editor.to_markdown().splitlines()[0] == "- [ ] Call Sarah"


def test_vi_r_removes_task_indicators_and_strips_metadata(qtbot, qapp) -> None:
    editor = MarkdownEditor()
    editor.set_markdown(
        "  () Call Sarah !! @phone >2026-08-20 <2026-08-21\n"
        "- [x] Email alex@example.com about important! @done\n"
    )
    qtbot.addWidget(editor)
    editor.set_vi_mode_enabled(True)
    editor.show()
    editor.setFocus()

    first = editor.document().findBlockByNumber(0)
    editor.setTextCursor(QTextCursor(first))
    QTest.keyClick(editor, Qt.Key_R)
    assert editor.document().findBlockByNumber(0).text() == "  - Call Sarah"

    second = editor.document().findBlockByNumber(1)
    editor.setTextCursor(QTextCursor(second))
    QTest.keyClick(editor, Qt.Key_R)
    assert second.text() == "- Email alex@example.com about important!"
    assert editor._is_task_line(first.text())[0] is False
    assert editor._is_task_line(second.text())[0] is False


def test_vi_r_ignores_non_task_lines(qtbot, qapp, monkeypatch) -> None:
    editor = MarkdownEditor()
    editor.set_markdown("Keep @tag !! <2026-08-21\n")
    qtbot.addWidget(editor)
    editor.set_vi_mode_enabled(True)
    editor.show()
    editor.setFocus()
    messages: list[str] = []
    monkeypatch.setattr(editor, "_status_message", lambda message, duration=2000: messages.append(message))

    QTest.keyClick(editor, Qt.Key_R)

    assert editor.toPlainText() == "Keep @tag !! <2026-08-21\n"
    assert messages == ["Cursor is not on a task."]


def test_main_window_routes_hovered_line_to_shared_task_editor(main_window, monkeypatch) -> None:
    panel = main_window.right_panel.task_panel
    assert panel is not None
    opened: list[tuple[dict, dict]] = []
    monkeypatch.setattr(
        panel,
        "edit_task",
        lambda task, **kwargs: opened.append((task, kwargs)) or True,
    )
    main_window.current_path = "/PageA/PageA.md"
    main_window.editor.set_context(str(main_window.vault_root), main_window.current_path)
    main_window.editor.set_markdown(
        "# Page A\n\n- [ ] Call Sarah !! @phone >2026-08-20 <2026-08-21\n"
    )
    main_window.editor.document().setModified(False)
    main_window._dirty_flag = False
    anchor = QPoint(200, 150)

    main_window._edit_task_from_main_editor(2, anchor)

    assert len(opened) == 1
    task, kwargs = opened[0]
    assert task["path"] == "/PageA/PageA.md"
    assert task["line"] == 3
    assert task["text"] == "Call Sarah"
    assert task["priority"] == 2
    assert task["tags"] == ["phone"]
    assert kwargs["parent"] is main_window
    assert kwargs["anchor_pos"] == anchor


def test_task_context_submenu_only_appears_on_editable_task_lines(qtbot) -> None:
    from PySide6.QtWidgets import QMenu
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.set_markdown("Plain text\n- [ ] Task\n")
    requested = []
    def provider(block, anchor):
        requested.append(block)
        result = QMenu(editor)
        result.addAction("Mark Complete")
        return result
    editor.task_context_menu_provider = provider
    menu = QMenu(editor)
    anchor = QPoint(10, 10)
    editor._add_task_actions_menu(menu, QTextCursor(editor.document().firstBlock()), anchor)
    assert menu.actions() == []
    cursor = QTextCursor(editor.document().findBlockByNumber(1))
    editor._add_task_actions_menu(menu, cursor, anchor)
    assert menu.actions()[0].text() == "Task actions"
    assert requested == [1]
    editor.setReadOnly(True)
    editor._add_task_actions_menu(menu, cursor, anchor)
    assert requested == [1]


def test_editor_task_context_action_saves_and_targets_clicked_task(qtbot, monkeypatch) -> None:
    from types import SimpleNamespace
    from sp.app.ui.main_window import MainWindow
    from sp.app.ui.task_panel import TaskPanel

    editor = MarkdownEditor()
    panel = TaskPanel()
    qtbot.addWidget(editor)
    qtbot.addWidget(panel)
    editor.set_markdown("Plain text\n- [ ] Clicked task\n")
    calls = []
    dummy = SimpleNamespace(editor=editor, right_panel=SimpleNamespace(task_panel=panel),
                            current_path="/Page/Page.md", _dirty_flag=True)
    def save(**kwargs):
        calls.append("save")
        dummy._dirty_flag = False
        editor.document().setModified(False)
    dummy._save_current_file = save
    monkeypatch.setattr(panel, "_apply_task_mutation", lambda tasks, **changes: calls.append((tasks, changes)))
    menu = MainWindow._main_editor_task_context_menu(dummy, 1, QPoint(10, 10))
    expected = panel._build_task_context_menu([{"task": {"status": "todo"}}])
    assert [a.text() for a in menu.actions()] == [a.text() for a in expected.actions()]
    assert calls == []
    menu.actions()[0].trigger()
    assert calls[0] == "save"
    tasks, changes = calls[1]
    assert tasks[0]["line"] == 2
    assert tasks[0]["text"] == "Clicked task"
    assert changes == {"status": "done", "restore_list_focus": False, "notify_editors": False}
