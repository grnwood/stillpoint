from datetime import date

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog

from sp.app.ui import date_insert_dialog, task_quick_editor


class FixedDate(date):
    @classmethod
    def today(cls):
        return cls(2026, 12, 10)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(date_insert_dialog, "date", FixedDate)
    monkeypatch.setattr(task_quick_editor, "date", FixedDate)


@pytest.mark.parametrize("expression,expected", [
    ("today", "2026-12-10"), ("tomorrow", "2026-12-11"),
    ("next week", "2026-12-14"), ("next monday", "2026-12-14"),
])
def test_picker_converts_recognized_expression_and_leaves_it_selected(qtbot, expression, expected):
    dialog = date_insert_dialog.DateInsertDialog(allow_nav_keys=False)
    qtbot.addWidget(dialog)
    edit = dialog.date_edit
    edit.setFocus()
    edit.selectAll()
    QTest.keyClicks(edit, expression)
    QTest.qWait(350)
    assert edit.text() == expected
    assert edit.selectedText() == expected
    assert edit.hasFocus()
    assert dialog.selected_date_text() == expected
    assert dialog.isVisible()
    QTest.keyClick(edit, Qt.Key_Return)
    assert dialog.result() == QDialog.Accepted


@pytest.mark.parametrize("field", ["start", "due"])
@pytest.mark.parametrize("expression,expected", [
    ("today", "2026-12-10"), ("tomorrow", "2026-12-11"),
    ("next week", "2026-12-17"), ("monday", "2026-12-14"),
])
def test_task_start_and_due_use_existing_parser_and_select_the_result(qtbot, field, expression, expected):
    editor = task_quick_editor.TaskQuickEditor({"text": "Call Sarah"})
    qtbot.addWidget(editor)
    edit = getattr(editor, field)
    edit.setFocus()
    QTest.keyClicks(edit, expression)
    QTest.qWait(350)
    assert edit.text() == edit.selectedText() == expected
    assert edit.hasFocus()
    assert editor.values()[field] == expected
    editor.accept()


def test_longer_weekday_can_be_finished_before_completion(qtbot):
    dialog = date_insert_dialog.DateInsertDialog(allow_nav_keys=False)
    qtbot.addWidget(dialog)
    dialog.date_edit.selectAll()
    QTest.keyClicks(dialog.date_edit, "next fri")
    QTest.qWait(100)
    assert dialog.date_edit.text() == "next fri"
    QTest.keyClicks(dialog.date_edit, "day")
    assert dialog.date_edit.text() == "next friday"
    QTest.qWait(350)
    assert dialog.date_edit.selectedText() == "2026-12-11"


def test_highlighted_completion_can_be_replaced_by_typing(qtbot):
    dialog = date_insert_dialog.DateInsertDialog(allow_nav_keys=False)
    qtbot.addWidget(dialog)
    dialog.date_edit.selectAll()
    QTest.keyClicks(dialog.date_edit, "today")
    QTest.qWait(350)
    QTest.keyClicks(dialog.date_edit, "tomorrow")
    assert dialog.date_edit.text() == "tomorrow"
    QTest.qWait(350)
    assert dialog.date_edit.selectedText() == "2026-12-11"


def test_incomplete_picker_text_remains_untouched_and_cannot_be_accepted(qtbot):
    dialog = date_insert_dialog.DateInsertDialog(allow_nav_keys=False)
    qtbot.addWidget(dialog)
    dialog.date_edit.selectAll()
    QTest.keyClicks(dialog.date_edit, "next ")
    QTest.qWait(350)
    assert dialog.date_edit.text() == "next "
    assert dialog.selected_date_text() is None
    QTest.keyClick(dialog.date_edit, Qt.Key_Return)
    assert dialog.isVisible()


def test_completion_on_tab_does_not_take_focus_back(qtbot):
    editor = task_quick_editor.TaskQuickEditor({"text": "Call Sarah"})
    qtbot.addWidget(editor)
    editor.start.setFocus()
    QTest.keyClicks(editor.start, "tomorrow")
    QTest.keyClick(editor.start, Qt.Key_Tab)
    assert editor.start.text() == "2026-12-11"
    assert not editor.start.hasFocus()
    QTest.qWait(350)
    assert not editor.start.hasFocus()
    editor.accept()


def test_valid_iso_date_keeps_manual_cursor_position(qtbot):
    dialog = date_insert_dialog.DateInsertDialog(allow_nav_keys=False)
    qtbot.addWidget(dialog)
    dialog.date_edit.setText("2026-12-10")
    dialog.date_edit.setCursorPosition(8)
    QTest.qWait(350)
    assert dialog.date_edit.cursorPosition() == 8
    assert not dialog.date_edit.hasSelectedText()
