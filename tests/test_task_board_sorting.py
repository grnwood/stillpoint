from datetime import date, timedelta

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel

from sp.app import config, indexer
from sp.app.ui.keyboard_shortcuts_dialog import KeyboardShortcutsDialog
from tests.test_task_board import board_setup, card_texts


@pytest.fixture(autouse=True)
def isolated_preferences(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")


@pytest.fixture
def sorted_board(board_setup):
    board, page, _ = board_setup
    today = date.today()
    content = (
        f"☐ First @stage_next !! >{today+timedelta(days=5)} <{today+timedelta(days=2)}\n"
        f"☐ Second @stage_next ! >{today+timedelta(days=1)} <{today+timedelta(days=4)}\n"
        f"☐ Third @stage_next !!! >{today+timedelta(days=3)} <{today+timedelta(days=1)}\n"
        "☐ Fourth @stage_next\n☐ Doing @stage_doing\n☑ Finished\n"
    )
    page.write_text(content)
    indexer.index_page("/Project/Project.md", content)
    board.refresh()
    return board, page, content


@pytest.mark.parametrize("field,key,first,second,arrow", [
    ("start", Qt.Key_S, ["Second", "Third", "First", "Fourth"], ["First", "Third", "Second", "Fourth"], "↑"),
    ("due", Qt.Key_D, ["Third", "First", "Second", "Fourth"], ["Second", "First", "Third", "Fourth"], "↑"),
    ("priority", Qt.Key_P, ["Third", "First", "Second", "Fourth"], ["Fourth", "Second", "First", "Third"], "↓"),
])
@pytest.mark.parametrize("focus", ["card", "toolbar", "window"])
@pytest.mark.parametrize("keypad", [Qt.NoModifier, Qt.KeypadModifier])
def test_sort_shortcuts_cycle_one_column_and_restore_manual_order(sorted_board, field, key, first, second, arrow, focus, keypad):
    board, page, content = sorted_board
    cards = board.lists[1]
    cards.setCurrentRow(0)
    cards.item(2).setSelected(True)
    cards.setFocus()
    original_order = config.load_task_board_order()
    original_id = cards.currentItem().data(Qt.UserRole)["id"]
    buttons = board._column_sort_buttons["stage:@stage_next"]
    for expected, symbol in ((first, arrow), (second, "↓" if arrow == "↑" else "↑"),
                             (["First", "Second", "Third", "Fourth"], "off")):
        target = {"card": cards, "toolbar": board.card_zoom_in, "window": board}[focus]
        target.setFocus()
        QTest.keyClick(target, key, Qt.ShiftModifier | keypad)
        assert cards.hasFocus()
        assert card_texts(cards) == expected
        assert buttons[field].text().endswith(symbol)
        assert buttons[field].isChecked() == (symbol != "off")
        assert all(not button.isChecked() and button.text().endswith("off")
                   for other, button in buttons.items() if other != field)
        assert cards.currentItem().data(Qt.UserRole)["id"] == original_id
        assert {item.text() for item in cards.selectedItems()} == {"First", "Third"}
        assert card_texts(board.lists[2]) == ["Doing"]
        assert all(not button.isChecked() for button in board._column_sort_buttons["stage:@stage_doing"].values())
        assert board.filter_edit.text() == ""
    assert page.read_text() == content
    assert config.load_task_board_order() == original_order


def test_sort_switches_field_and_resets_direction_then_refresh_keeps_indicator(sorted_board):
    board, _, _ = sorted_board
    cards = board.lists[1]
    cards.setFocus()
    buttons = board._column_sort_buttons["stage:@stage_next"]
    for key in (Qt.Key_S, Qt.Key_S, Qt.Key_D, Qt.Key_S):
        QTest.keyClick(cards, key, Qt.ShiftModifier)
    assert buttons["start"].text() == "Start ↑"
    assert buttons["due"].text() == "Due off"
    board.refresh()
    assert buttons["start"].isChecked()
    assert card_texts(cards) == ["Second", "Third", "First", "Fourth"]


@pytest.mark.parametrize("field", ["start", "due", "priority"])
def test_mouse_sort_controls_follow_three_state_cycle(sorted_board, field):
    board, _, _ = sorted_board
    buttons = board._column_sort_buttons["stage:@stage_next"]
    assert all(button.text().endswith("off") and not button.isChecked() for button in buttons.values())
    button = buttons[field]
    expected = ("↓", "↑", "off") if field == "priority" else ("↑", "↓", "off")
    for indicator in expected:
        QTest.mouseClick(button, Qt.LeftButton)
        assert button.text().endswith(indicator)
        assert button.isChecked() == (indicator != "off")
        assert indicator == "off" or "first" in button.accessibleName()
    assert card_texts(board.lists[1]) == ["First", "Second", "Third", "Fourth"]


def test_column_header_focus_targets_its_column_even_when_another_card_was_focused(sorted_board):
    board, _, _ = sorted_board
    board.lists[1].setFocus()
    button = board._column_add_buttons["stage:@stage_doing"]
    button.setFocus()
    QTest.keyClick(button, Qt.Key_D, Qt.ShiftModifier)
    assert board._column_sort_buttons["stage:@stage_doing"]["due"].text() == "Due ↑"
    assert all(not button.isChecked() for button in board._column_sort_buttons["stage:@stage_next"].values())


def test_sort_equal_dates_keeps_manual_tie_order_in_both_directions(sorted_board):
    board, page, content = sorted_board
    today = date.today()
    content = content.replace(f">{today+timedelta(days=3)}", f">{today+timedelta(days=5)}")
    page.write_text(content)
    indexer.index_page("/Project/Project.md", content)
    board.refresh()
    button = board._column_sort_buttons["stage:@stage_next"]["start"]
    button.click()
    assert card_texts(board.lists[1]) == ["Second", "First", "Third", "Fourth"]
    button.click()
    assert card_texts(board.lists[1]) == ["First", "Third", "Second", "Fourth"]


def test_sort_in_empty_column_and_autorepeat_do_not_change_other_columns(sorted_board):
    board, _, _ = sorted_board
    board.filter_edit.setText("No matches")
    board._filter_changed()
    cards = board.lists[2]
    cards.setFocus()
    QTest.keyClick(cards, Qt.Key_P, Qt.ShiftModifier)
    button = board._column_sort_buttons["stage:@stage_doing"]["priority"]
    assert button.text() == "!! ↓" and not cards.count()
    QApplication.sendEvent(cards, QKeyEvent(QEvent.KeyPress, Qt.Key_P, Qt.ShiftModifier, "P", True))
    assert button.text() == "!! ↓"
    assert cards.hasFocus()


def test_search_can_type_sort_letters_and_both_shortcut_popups_document_sorts(sorted_board, qtbot):
    board, _, _ = sorted_board
    board.filter_edit.setFocus()
    for key, text in ((Qt.Key_S, "S"), (Qt.Key_D, "D"), (Qt.Key_P, "P")):
        QApplication.sendEvent(board.filter_edit, QKeyEvent(QEvent.KeyPress, key, Qt.ShiftModifier, text))
    assert board.filter_edit.text() == "SDP"
    assert not board._column_sorts
    board.open_shortcut_help()
    popup = next(dialog for dialog in board.findChildren(QDialog) if dialog.windowTitle() == "Task Board Shortcuts")
    assert isinstance(popup, KeyboardShortcutsDialog)
    popup.search_edit.setText("sort")
    text = popup.browser.toPlainText()
    assert "sort by start date" in text and "sort by due date" in text and "sort by priority" in text
    popup.close()
    dialog = KeyboardShortcutsDialog(board)
    qtbot.addWidget(dialog)
    dialog.search_edit.setText("kanban sort")
    text = dialog.browser.toPlainText()
    assert "sort by start date" in text and "sort by due date" in text and "sort by priority" in text
