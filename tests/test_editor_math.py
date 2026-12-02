import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest

from sp.app.ui.markdown_editor import MarkdownEditor
from sp.app.ui.task_text_editor import TaskTextEditor


@pytest.mark.parametrize("editor_type", [MarkdownEditor, TaskTextEditor])
@pytest.mark.parametrize("vi", [False, True])
def test_math_shortcut_in_shared_editors(qtbot, qapp, editor_type, vi):
    editor = editor_type()
    qtbot.addWidget(editor)
    editor.setPlainText("8 + 16 + 16 =   \nKeep this line")
    editor.set_vi_mode_enabled(vi)
    editor.show()
    editor.activateWindow()
    editor.setFocus()
    qapp.processEvents()
    assert editor.hasFocus()
    QTest.keyClick(editor, Qt.Key_E, Qt.ControlModifier | Qt.ShiftModifier)
    assert editor.toPlainText() == "8 + 16 + 16 = 40\nKeep this line"
    assert editor.textCursor().positionInBlock() == len("8 + 16 + 16 = 40")
    editor.undo()
    assert editor.toPlainText() == "8 + 16 + 16 =   \nKeep this line"


def test_selection_in_prose_and_recalculation(qtbot):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.setPlainText("Cost 🙂: (8 + 16) * 2. Notes stay here.")
    editor.setTextCursor(editor.document().find("(8 + 16) * 2"))
    assert editor.evaluate_math_at_cursor()
    assert editor.toPlainText() == "Cost 🙂: (8 + 16) * 2 = 48. Notes stay here."
    editor.setTextCursor(editor.document().find("(8 + 16) * 2 = 48"))
    assert editor.evaluate_math_at_cursor()
    assert editor.toPlainText().count(" = ") == 1
    editor.undo()
    assert editor.toPlainText() == "Cost 🙂: (8 + 16) * 2. Notes stay here."


@pytest.mark.parametrize("text", ["8/0 =", "8+16 = keep this", "not math", "8+16\ninvalid line"])
def test_invalid_math_preserves_document_and_cursor(qtbot, monkeypatch, text):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.setPlainText(text)
    cursor = editor.textCursor()
    cursor.select(QTextCursor.Document)
    editor.setTextCursor(cursor)
    messages = []
    monkeypatch.setattr(editor, "_status_message", lambda text, *args: messages.append(text))
    assert not editor.evaluate_math_at_cursor()
    assert editor.toPlainText() == text
    assert editor.textCursor().selection().toPlainText() == text
    assert messages and messages[-1].startswith("Math:")


def test_math_respects_read_only(qtbot):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.setPlainText("8+16 =")
    editor.set_read_only_mode(True)
    assert not editor.evaluate_math_at_cursor()
    assert editor.toPlainText() == "8+16 ="


@pytest.mark.parametrize("nested_dialog", [False, True])
def test_math_errors_reach_status_bar(qtbot, nested_dialog):
    from PySide6.QtWidgets import QDialog, QMainWindow
    window = QMainWindow()
    qtbot.addWidget(window)
    parent = QDialog(window) if nested_dialog else window
    editor = MarkdownEditor(parent)
    editor.setPlainText("(55)(5*5) =")
    assert editor.evaluate_math_at_cursor()
    assert editor.toPlainText() == "(55)(5*5) = 1375"
    editor.setPlainText("55 / 0 =")
    assert not editor.evaluate_math_at_cursor()
    assert "division by zero" in window.statusBar().currentMessage()
    assert editor.toPlainText() == "55 / 0 ="


@pytest.mark.parametrize("editor_type", [MarkdownEditor, TaskTextEditor])
def test_selected_lines_total_and_undo(qtbot, editor_type):
    editor = editor_type()
    qtbot.addWidget(editor)
    source = "8\n16\n16\nKeep this note"
    editor.setPlainText(source)
    cursor = editor.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(len("8\n16\n16\n"), QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)
    assert editor.evaluate_math_at_cursor()
    assert editor.toPlainText() == "8\n16\n16\nTotal = 40\nKeep this note"
    editor.undo()
    assert editor.toPlainText() == source


def test_selected_lines_recalculate_total_and_preserve_notes(qtbot):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.setPlainText("8\n16\n32\nTotal = 40\nKeep this note")
    cursor = editor.textCursor()
    cursor.setPosition(1)
    cursor.setPosition(len("8\n16\n32\nTotal = 40"), QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)
    assert editor.evaluate_math_at_cursor()
    assert editor.toPlainText() == "8\n16\n32\nTotal = 56\nKeep this note"


@pytest.mark.parametrize("editor_type", [MarkdownEditor, TaskTextEditor])
@pytest.mark.parametrize("boundary", ["Other note\n\n", "# Costs\n", "Total = 999\n", ""])
def test_total_line_sums_preceding_labeled_rows(qtbot, editor_type, boundary):
    editor = editor_type()
    qtbot.addWidget(editor)
    source = boundary + "one 25\n two 25\n three 75\n total =\nKeep this note"
    editor.setPlainText(source)
    editor.setTextCursor(editor.document().find(" total ="))
    cursor = editor.textCursor()
    cursor.clearSelection()
    editor.setTextCursor(cursor)
    source = editor.toPlainText()
    editor.document().clearUndoRedoStacks()
    assert editor.evaluate_math_at_cursor()
    expected = source.replace(" total =\n", " total = 125\n")
    assert editor.toPlainText() == expected
    assert editor.evaluate_math_at_cursor()
    assert editor.toPlainText() == expected
    editor.undo()
    assert editor.toPlainText() == source


def test_total_line_invalid_row_preserves_document_and_reports_status(qtbot, monkeypatch):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    source = "one 25\n two invalid\n three 75\ntotal ="
    editor.setPlainText(source)
    cursor = editor.textCursor()
    cursor.movePosition(QTextCursor.End)
    editor.setTextCursor(cursor)
    messages = []
    monkeypatch.setattr(editor, "_status_message", lambda text, *args: messages.append(text))
    assert not editor.evaluate_math_at_cursor()
    assert editor.toPlainText() == source
    assert "Line 2:" in messages[-1]
