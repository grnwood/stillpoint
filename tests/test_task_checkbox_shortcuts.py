from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from sp.app.ui.markdown_editor import MarkdownEditor
from sp.webserver.server import WebServer


@pytest.mark.parametrize("marker", ["☐", "☑"])
@pytest.mark.parametrize("indent", ["", "    "])
def test_enter_before_checkbox_inserts_plain_newline(qtbot, marker, indent):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    text = indent + marker + " existing task"
    editor.setPlainText(text)
    cursor = editor.textCursor()
    cursor.setPosition(len(indent))
    editor.setTextCursor(cursor)
    QTest.keyClick(editor, Qt.Key_Return)
    assert editor.toPlainText() == "\n" + text
    editor.undo()
    assert editor.toPlainText() == text


@pytest.mark.parametrize("position", [2, 7, 15])
def test_enter_after_checkbox_keeps_task_continuation(qtbot, position):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.setPlainText("☐ existing task")
    cursor = editor.textCursor()
    cursor.setPosition(position)
    editor.setTextCursor(cursor)
    QTest.keyClick(editor, Qt.Key_Return)
    assert editor.toPlainText().rstrip() == "☐ existing task\n☐"


def test_editor_renders_paren_checkbox_shortcut_as_task_symbol(qtbot) -> None:
    editor = MarkdownEditor()
    qtbot.addWidget(editor)

    display = editor._to_display("() follow up\n")
    assert display == "☐ follow up\n"

    is_task, indent, state, content = editor._is_task_line("() follow up")
    assert is_task is True
    assert indent == ""
    assert state == " "
    assert content == "follow up"



def test_webserver_renders_paren_checkbox_shortcut() -> None:
    rendered = WebServer._rewrite_task_and_dash_markers("() follow up")
    assert 'md-checkbox md-checkbox--unchecked' in rendered
    assert rendered.endswith("follow up")


@pytest.mark.parametrize("vi", [False, True])
def test_typing_paren_task_keeps_spaces_and_produces_an_indexable_task(qtbot, vi):
    from sp.app import indexer

    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.set_vi_mode_enabled(vi)
    if vi:
        editor._enter_vi_insert_mode()
    QTest.keyClicks(editor, "()")
    assert editor.toPlainText() == "()"
    QTest.keyClick(editor, Qt.Key_Space)
    assert editor.toPlainText().startswith("☐ ")
    position = editor.textCursor().position()
    QTest.keyClicks(editor, "  ")
    assert editor.textCursor().position() == position + 2
    QTest.keyClicks(editor, "First task with spaces")
    markdown = editor.to_markdown()
    assert markdown.splitlines()[0] == "- [ ] First task with spaces"
    assert indexer.extract_tasks("/Page.md", markdown)[0]["text"] == "First task with spaces"


@pytest.mark.parametrize("marker", ["☐", "☑"])
def test_compact_checkbox_is_saved_with_required_task_separator(qtbot, marker):
    from sp.app import indexer

    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.setPlainText(marker + "Task without a separator")
    assert editor.toPlainText() == marker + " Task without a separator"
    task = indexer.extract_tasks("/Page.md", editor.to_markdown())[0]
    assert task["text"] == "Task without a separator"
    assert task["status"] == ("done" if marker == "☑" else "todo")


def test_empty_task_conversion_preserves_following_lines(qtbot):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.set_markdown("- [ ] \n\nParagraph\n- [ ] Later task\n")
    lines = editor.to_markdown().splitlines()
    assert lines[0].strip() == "- [ ]"
    assert lines[1:] == ["", "Paragraph", "- [ ] Later task"]
