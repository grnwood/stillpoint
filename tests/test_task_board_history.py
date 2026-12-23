import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication, QDialog, QMenu, QMessageBox

from sp.app.task_creation import append_new_task
from sp.app.ui import task_board
from sp.app.ui.keyboard_shortcuts_dialog import KeyboardShortcutsDialog
from tests.test_task_board import board_setup, card_texts


def find_task(board, text):
    return next(task for task in board.tasks.values() if task["text"] == text)


def snapshot(board, page):
    return page.read_text(), list(board._order_keys)


def test_mixed_board_changes_undo_and_redo_content_and_card_order(board_setup, monkeypatch):
    board, page, _ = board_setup
    states = [snapshot(board, page)]
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    monkeypatch.setattr(task_board.TaskQuickEditor, "exec", lambda dialog: QDialog.Accepted)
    monkeypatch.setattr(task_board.TaskQuickEditor, "values", lambda dialog: {
        "text": "Edited task", "notes": "First note\nSecond note", "priority": 2,
        "tags": ["stage_next", "project"], "start": "2026-12-23", "due": "2026-12-24"})
    board.edit_task(find_task(board, "First"))
    assert "\tFirst note\n\tSecond note" in page.read_text()
    states.append(snapshot(board, page))
    board.move_task(find_task(board, "Edited task")["id"], 2)
    states.append(snapshot(board, page))

    monkeypatch.setattr(task_board, "open_new_task_dialog", lambda *args, **kwargs:
                        append_new_task(board.vault_root, "/Project/Project.md", text="Added task",
                                        tags=kwargs["tags"]))
    board.new_task(1)
    states.append(snapshot(board, page))
    board.task_command(find_task(board, "Second"), "delete")
    states.append(snapshot(board, page))
    board.task_command(find_task(board, "Edited task"), "complete")
    states.append(snapshot(board, page))
    board.move_task(find_task(board, "Edited task")["id"], 3, board.lists[3].count())
    states.append(snapshot(board, page))
    assert len(board._history.entries) == 6

    for expected in reversed(states[:-1]):
        board.undo_button.click()
        assert snapshot(board, page) == expected
    assert not board.undo_button.isEnabled() and board.redo_button.isEnabled()
    for expected in states[1:]:
        board.redo_button.click()
        assert snapshot(board, page) == expected
    assert board.undo_button.isEnabled() and not board.redo_button.isEnabled()


def test_board_keeps_ten_changes_and_only_new_changes_replace_redo(board_setup):
    board, page, _ = board_setup
    states = [snapshot(board, page)]
    for number in range(12):
        board.task_command(find_task(board, "First"), "complete" if number % 2 == 0 else "reopen")
        states.append(snapshot(board, page))
    assert len(board._history.entries) == 10
    for expected in reversed(states[2:-1]):
        board.undo_move()
        assert snapshot(board, page) == expected
    board.undo_move()
    assert snapshot(board, page) == states[2]
    for expected in states[3:]:
        board.redo_move()
        assert snapshot(board, page) == expected
    board.undo_move()
    pending = board._history.pending(redo=True)
    task = find_task(board, "First")
    board.task_command(task, "complete")  # Already complete: preserve the redo branch.
    assert board._history.pending(redo=True) is pending
    board.move_task(task["id"], 2)
    assert board._history.pending(redo=True) is None
    assert not board.redo_button.isEnabled()


@pytest.mark.parametrize("redo", [False, True])
def test_board_history_conflicts_preserve_external_edits_and_history_position(board_setup, monkeypatch, redo):
    board, page, _ = board_setup
    board.task_command(find_task(board, "First"), "complete")
    if redo:
        board.undo_move()
    page.write_text(page.read_text() + "\nExternal edit\n")
    expected = snapshot(board, page)
    cursor = board._history.cursor
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    board._navigate_board_history(redo=redo)
    assert snapshot(board, page) == expected
    assert board._history.cursor == cursor
    assert warnings and "changed after the action" in warnings[0]


def test_grouped_move_is_one_history_action_and_redo_restores_group(board_setup):
    board, page, _ = board_setup
    source = board.lists[1]
    ids = [source.item(row).data(Qt.UserRole)["id"] for row in (0, 1)]
    original = snapshot(board, page)
    board.move_tasks(ids, 2)
    moved = snapshot(board, page)
    assert len(board._history.entries) == 1
    board.undo_move()
    assert snapshot(board, page) == original
    board.redo_move()
    assert snapshot(board, page) == moved
    assert card_texts(board.lists[2])[-2:] == ["First", "Second"]


def test_hidden_done_completion_undo_and_redo_keep_source_column_usable(board_setup):
    board, page, _ = board_setup
    board.show_done.setChecked(False)
    board.move_task(find_task(board, "First")["id"], 2)
    source = board.lists[2]
    source.setCurrentRow(0)
    source.setFocus()
    before = page.read_text()
    QTest.keyClick(source, Qt.Key_Right, Qt.ControlModifier | Qt.ShiftModifier)
    completed = page.read_text()
    assert completed != before and board._done_feedback is not None
    QTest.keyClick(source, Qt.Key_U)
    assert page.read_text() == before and board._done_feedback is None
    QTest.keyClick(source, Qt.Key_Y)
    assert page.read_text() == completed
    assert source.hasFocus() and board.lists[-1].isHidden()
    assert not board.lists[-1].count()


def test_failed_task_change_preserves_existing_redo_branch(board_setup, monkeypatch):
    board, page, _ = board_setup
    board.task_command(find_task(board, "First"), "complete")
    board.undo_move()
    expected = snapshot(board, page)
    pending = board._history.pending(redo=True)

    def conflict(*args, **kwargs):
        raise task_board.TaskConflictError("Task changed")

    warnings = []
    monkeypatch.setattr(task_board, "mutate_task", conflict)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    board.task_command(find_task(board, "Second"), "complete")
    assert warnings == ["Task changed"]
    assert snapshot(board, page) == expected
    assert board._history.pending(redo=True) is pending
    assert board.redo_button.isEnabled()


@pytest.mark.parametrize("surface", ["cards", "empty", "toolbar", "window"])
@pytest.mark.parametrize("undo_key,undo_mods,redo_key,redo_mods", [
    (Qt.Key_U, Qt.NoModifier, Qt.Key_Y, Qt.NoModifier),
    (Qt.Key_Z, Qt.ControlModifier, Qt.Key_Y, Qt.ControlModifier),
    (Qt.Key_Z, Qt.MetaModifier, Qt.Key_Y, Qt.MetaModifier),
    (Qt.Key_Z, Qt.ControlModifier, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier),
    (Qt.Key_Z, Qt.MetaModifier, Qt.Key_Z, Qt.MetaModifier | Qt.ShiftModifier),
])
def test_board_history_shortcuts_work_from_cards_empty_columns_and_toolbar(
        board_setup, surface, undo_key, undo_mods, redo_key, redo_mods):
    board, page, _ = board_setup
    original = page.read_text()
    board.task_command(find_task(board, "First"), "complete")
    edited = page.read_text()
    target = {"cards": board.lists[1], "empty": board.lists[0],
              "toolbar": board.fullscreen_button, "window": board}[surface]
    board.show()
    target.setFocus()
    QTest.keyClick(target, undo_key, undo_mods)
    assert page.read_text() == original
    QTest.keyClick(target, redo_key, redo_mods)
    assert page.read_text() == edited
    assert not board.filter_edit.text()


def test_search_keeps_text_undo_and_u_y_are_typed(board_setup):
    board, page, _ = board_setup
    board.task_command(find_task(board, "First"), "complete")
    expected = page.read_text()
    board.filter_edit.setFocus()
    QTest.keyClicks(board.filter_edit, "uy")
    assert board.filter_edit.text() == "uy"
    QTest.keySequence(board.filter_edit, QKeySequence(QKeySequence.Undo))
    assert not board.filter_edit.text()
    QTest.keySequence(board.filter_edit, QKeySequence(QKeySequence.Redo))
    assert board.filter_edit.text() == "uy"
    assert page.read_text() == expected
    assert board._history.cursor == 1


def test_empty_search_does_not_undo_board_changes(board_setup):
    board, page, _ = board_setup
    board.task_command(find_task(board, "First"), "complete")
    expected = page.read_text()
    board.filter_edit.setFocus()
    QTest.keyClick(board.filter_edit, Qt.Key_Z, Qt.ControlModifier)
    QTest.keyClick(board.filter_edit, Qt.Key_Y, Qt.ControlModifier)
    assert page.read_text() == expected
    assert board._history.cursor == 1


def test_card_shortcuts_claim_priority_over_window_shortcuts(board_setup):
    board, page, original = board_setup
    board.task_command(find_task(board, "First"), "complete")
    calls = []
    shortcut = QShortcut(QKeySequence("Ctrl+Z"), board)
    shortcut.activated.connect(lambda: calls.append("other shortcut"))
    board.lists[1].setFocus()
    QTest.keyClick(board.lists[1], Qt.Key_Z, Qt.ControlModifier)
    assert not calls
    assert page.read_text() == original


def test_card_context_menu_undo_redo_tracks_history(board_setup):
    board, page, original = board_setup
    board.task_command(find_task(board, "First"), "complete")
    cards = board.lists[1]
    menu = cards._card_menu(find_task(board, "Second"))
    undo = next(action for action in menu.actions() if action.text().startswith("Undo Last Change"))
    assert not any(action.text().startswith("Redo Last Change") for action in menu.actions())
    undo.trigger()
    assert page.read_text() == original
    menu.close()
    menu = cards._card_menu(find_task(board, "Second"))
    redo = next(action for action in menu.actions() if action.text().startswith("Redo Last Change"))
    redo.trigger()
    assert "- [x] First" in page.read_text()
    menu.close()
    empty_menu = QMenu(board)
    board._add_history_menu(empty_menu)
    assert [action.isEnabled() for action in empty_menu.actions() if not action.isSeparator()] == [True, False, True]


@pytest.mark.parametrize("surface", ["cards", "empty", "toolbar", "window"])
def test_shift_h_opens_read_only_board_history_with_live_undo_redo_state(board_setup, surface):
    board, _, _ = board_setup
    for number in range(12):
        board.task_command(find_task(board, "First"), "complete" if number % 2 == 0 else "reopen")
    board.undo_move()
    target = {"cards": board.lists[1], "empty": board.lists[0],
              "toolbar": board.fullscreen_button, "window": board}[surface]
    target.setFocus()
    QTest.keyClick(target, Qt.Key_H, Qt.ShiftModifier)
    dialog = board._task_history_dialog
    assert dialog.isVisible() and dialog.windowTitle() == "Task Board History"
    assert dialog.table.rowCount() == 10
    assert dialog.table.editTriggers() == QAbstractItemView.NoEditTriggers
    assert dialog.table.item(0, 2).text() == "Undone"
    assert dialog.table.item(1, 2).text() == "Applied"
    assert dialog.summary.text() == "9 applied · 1 undone · 10 retained"
    assert dialog.next_undo.text() == "Next undo: " + board._history.pending().description
    assert dialog.next_redo.text() == "Next redo: " + board._history.pending(redo=True).description
    board.undo_move()
    assert dialog.summary.text() == "8 applied · 2 undone · 10 retained"
    board.redo_move()
    assert dialog.summary.text() == "9 applied · 1 undone · 10 retained"
    board.show_history()
    assert board._task_history_dialog is dialog
    dialog.reject()
    assert board._task_history_dialog is None
    board.history_button.click()
    assert board._task_history_dialog is not dialog
    board._task_history_dialog.reject()


def test_history_binding_preserves_left_movement_and_search_typing(board_setup):
    board, _, _ = board_setup
    cards = board.lists[2]
    cards.setCurrentRow(0)
    cards.setFocus()
    task_id = cards.currentItem().data(Qt.UserRole)["id"]
    QTest.keyClick(cards, Qt.Key_H, Qt.ControlModifier | Qt.ShiftModifier)
    assert board._task_lanes[task_id] == 1
    assert getattr(board, "_task_history_dialog", None) is None
    QTest.keyClick(board.lists[1], Qt.Key_H)
    assert board.lists[0].hasFocus()
    board.filter_edit.setFocus()
    QTest.keyClicks(board.filter_edit, "Huy")
    assert board.filter_edit.text() == "Huy"
    assert getattr(board, "_task_history_dialog", None) is None


def test_both_shortcut_popups_document_undo_redo_and_history(board_setup, qtbot):
    board, _, _ = board_setup
    board.open_shortcut_help()
    popup = next(dialog for dialog in board.findChildren(KeyboardShortcutsDialog)
                 if dialog.windowTitle() == "Task Board Shortcuts")
    main = KeyboardShortcutsDialog(board)
    qtbot.addWidget(main)
    for dialog in (popup, main):
        dialog.search_edit.setText("kanban task changes history")
        text = dialog.browser.toPlainText()
        assert "Undo up to 10 task changes" in text and "Redo undone task change" in text
        assert "View task edit history" in text and "Shift+H" in text
        for key in ("Ctrl+Z", "Ctrl+Y", "Ctrl+Shift+Z"):
            assert QKeySequence(key).toString(QKeySequence.NativeText) in text
    popup.reject()
    main.reject()


@pytest.mark.parametrize("surface", ["cards", "empty", "toolbar", "window"])
def test_slash_focuses_board_search_without_inserting_slash(board_setup, surface):
    board, _, _ = board_setup
    board.filter_edit.setText("First")
    target = {"cards": board.lists[1], "empty": board.lists[0],
              "toolbar": board.fullscreen_button, "window": board}[surface]
    target.setFocus()
    QTest.keyClick(target, Qt.Key_Slash)
    assert board.filter_edit.hasFocus()
    assert board.filter_edit.text() == "First"
    assert board.filter_edit.selectedText() == "First"
    QTest.keyClicks(board.filter_edit, "Second/task")
    assert board.filter_edit.text() == "Second/task"


@pytest.mark.parametrize("save", [False, True])
def test_board_o_adds_first_note_only_after_save(board_setup, monkeypatch, save):
    board, page, original = board_setup
    monkeypatch.setattr(task_board.config, "load_vi_mode_enabled", lambda: True)
    task = find_task(board, "First")
    cards = board.lists[1]
    cards.setCurrentRow(0)
    cards.setFocus()
    observations = []

    def edit(dialog):
        dialog.show()
        dialog.activateWindow()
        QApplication.processEvents()
        observations.append((dialog.focusWidget() is dialog.notes_edit, dialog.notes_edit._vi_insert_mode,
                             dialog.notes_edit.textCursor().position()))
        QTest.keyClicks(dialog.notes_edit, "New note")
        observations.append(page.read_text() == original)
        dialog.hide()
        return QDialog.Accepted if save else QDialog.Rejected

    monkeypatch.setattr(task_board.TaskQuickEditor, "exec", edit)
    QTest.keyClick(cards, Qt.Key_O)
    assert observations == [(True, True, 0), True]
    if save:
        assert page.read_text().splitlines()[task["line"]] == "\tNew note"
        assert len(board._history.entries) == 1
        board.undo_move()
    assert page.read_text() == original


def test_display_changes_do_not_consume_history(board_setup):
    board, _, _ = board_setup
    board._cycle_column_sort(1, "priority")
    board.filter_edit.setText("First")
    board._filter_changed()
    board.show_done.setChecked(False)
    board._zoom_cards(1)
    assert not board._history.entries
    assert not board.undo_button.isEnabled() and not board.redo_button.isEnabled()
