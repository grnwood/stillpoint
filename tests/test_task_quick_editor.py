from __future__ import annotations

from datetime import date

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QLabel, QMessageBox, QPlainTextEdit, QTextEdit

from sp.app.ui.save_changes_dialog import SaveChangesDialog
from sp.app import config
from sp.app.ui import task_quick_editor
from sp.app.ui.keyboard_shortcuts import vi_navigation_sequences
from sp.app.ui.task_quick_editor import TaskQuickEditor, parse_date_shortcut


@pytest.fixture(autouse=True)
def discard_unsaved_edits_during_cleanup(monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)


@pytest.mark.parametrize("system,expected", [("Darwin", "Cmd-Enter saves"), ("Windows", "Ctrl-Enter saves"), ("Linux", "Ctrl-Enter saves")])
def test_task_editor_save_hint_names_the_platform_modifier(qtbot, monkeypatch, system, expected):
    from sp.app.ui import keyboard_shortcuts
    monkeypatch.setattr(keyboard_shortcuts.platform, "system", lambda: system)
    editor = TaskQuickEditor({"text": "Task"})
    qtbot.addWidget(editor)
    assert editor.findChild(QLabel, "taskInspectorHint").text() == expected


@pytest.mark.parametrize("triage", [False, True])
def test_task_font_zoom_preserves_buffer_and_restores_after_cancel(qtbot, monkeypatch, tmp_path, triage):
    from PySide6.QtGui import QTextCursor
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    config.save_panel_font_size("task_editor_font_size", 12)
    config.save_panel_font_size("task_board_card_font_size", 17)
    task = {"text": "Task title", "notes": "\tIndented note with **emphasis**"}
    editor = TaskQuickEditor(task, triage=triage)
    qtbot.addWidget(editor)
    original = editor.values()
    cursor = editor.text_edit.textCursor()
    cursor.setPosition(1)
    cursor.setPosition(4, QTextCursor.KeepAnchor)
    editor.text_edit.setTextCursor(cursor)
    QTest.mouseClick(editor.font_zoom_in, Qt.LeftButton)
    QTest.mouseClick(editor.font_zoom_in, Qt.LeftButton)
    QTest.mouseClick(editor.font_zoom_out, Qt.LeftButton)
    assert editor.text_edit.font().pointSize() == 13
    if not triage:
        assert editor.notes_edit.font().pointSize() == 13
    assert editor.text_edit.textCursor().anchor() == 1
    assert editor.text_edit.textCursor().position() == 4
    assert editor.values() == original
    assert editor._edit_state() == editor._initial_edit_state
    editor.reject()
    reopened = TaskQuickEditor(task, triage=triage)
    qtbot.addWidget(reopened)
    assert reopened.text_edit.font().pointSize() == 13
    if not triage:
        assert reopened.notes_edit.font().pointSize() == 13
    if not triage:
        assert reopened.text_edit.highlighter._base_font_size == 13
    assert reopened.values() == original
    assert config.load_panel_font_size("task_board_card_font_size") == 17


@pytest.mark.parametrize("indent", ["\t", "    "])
def test_task_and_notes_are_separate_and_roundtrip_existing_indent(qtbot, indent):
    notes = indent + "First comment\n" + indent + "\tNested comment\n\n" + indent + "Last comment"
    editor = TaskQuickEditor({"text": "Task title", "notes": notes})
    qtbot.addWidget(editor)
    assert editor.text_edit.toPlainText() == "Task title"
    assert editor.notes_edit.toPlainText() == "First comment\nNested comment\n\nLast comment"
    assert editor.notes_edit.mapTo(editor, QPoint()).x() > editor.text_edit.mapTo(editor, QPoint()).x()
    assert editor.notes_edit.mapTo(editor, QPoint()).y() > editor.text_edit.mapTo(editor, QPoint()).y()
    editor.text_edit.load_task_text("Renamed task")
    assert editor.values()["notes"] == notes
    editor.notes_edit.load_task_text("First comment\n\tNested comment\n\nUpdated comment")
    values = editor.values()
    assert values["text"] == "Renamed task"
    assert values["notes"] == "\tFirst comment\n\tNested comment\n\n\tUpdated comment"
    assert values["expected_notes"] == notes


def test_task_editor_uses_normal_application_font(qtbot, qapp):
    editor = TaskQuickEditor({"text": "Task", "notes": "\tComment"})
    qtbot.addWidget(editor)
    for field in (editor, editor.text_edit, editor.notes_edit):
        assert field.font().family() == qapp.font().family()


def test_separate_task_notes_save_as_indented_markdown_without_changing_child_tasks(qtbot, tmp_path):
    from sp.app.task_mutations import TaskMutationTarget, task_editor_notes, mutate_task
    page = tmp_path / "Page" / "Page.md"
    page.parent.mkdir()
    content = "\t- [ ] Parent\n\t\tOriginal note\n\t\t- [ ] Child\n\t\t\tChild note\n- [ ] Sibling\n"
    page.write_text(content)
    target = TaskMutationTarget("/Page/Page.md", 1, "Parent", "todo")
    editor = TaskQuickEditor({"text": "Parent", "notes": task_editor_notes(content, target)})
    qtbot.addWidget(editor)
    editor.notes_edit.load_task_text("A comment\n\tMore detail")
    values = editor.values()
    mutate_task(tmp_path, target, text=values["text"], notes=values["notes"], expected_notes=values["expected_notes"])
    assert page.read_text() == "\t- [ ] Parent\n\t\tA comment\n\t\tMore detail\n\t\t- [ ] Child\n\t\t\tChild note\n- [ ] Sibling\n"


@pytest.mark.parametrize("vi_mode", [False, True])
def test_notes_tab_moves_focus_without_adding_indentation(qtbot, qapp, vi_mode):
    editor = TaskQuickEditor({"text": "Task", "notes": "\tA comment"}, vi_mode=vi_mode)
    qtbot.addWidget(editor)
    editor.notes_edit.setFocus()
    if vi_mode:
        QTest.keyClick(editor.notes_edit, Qt.Key_I)
    QTest.keyClick(editor.notes_edit, Qt.Key_Tab)
    assert editor.status.hasFocus()
    assert editor.notes_edit.toPlainText() == "A comment"
    assert editor.values()["notes"] == "\tA comment"
    QTest.keyClick(editor.status, Qt.Key_Tab, Qt.ShiftModifier)
    assert editor.notes_edit.hasFocus()
    QTest.keyClick(editor.notes_edit, Qt.Key_Tab, Qt.ShiftModifier)
    assert editor.text_edit.hasFocus()


@pytest.mark.parametrize("mime_type", ["text/plain", "text/markdown", "application/x-stillpoint-markdown"])
@pytest.mark.parametrize("vi_paste", [False, True])
def test_notes_paste_flattens_extra_indents_and_internal_tabs(qtbot, qapp, mime_type, vi_paste):
    from PySide6.QtCore import QMimeData
    text = "\tFirst comment\n\t\tSecond\tcomment\n    Third comment"
    mime = QMimeData()
    mime.setData(mime_type, text.encode())
    editor = TaskQuickEditor({"text": "Task"}, vi_mode=vi_paste)
    qtbot.addWidget(editor)
    editor.notes_edit.setFocus()
    if vi_paste:
        qapp.clipboard().setMimeData(mime)
        QTest.keyClick(editor.notes_edit, Qt.Key_P)
    else:
        editor.notes_edit.insertFromMimeData(mime)
    assert editor.notes_edit.toPlainText().rstrip("\n") == "First comment\nSecond comment\nThird comment"
    assert editor.values()["notes"] == "\tFirst comment\n\tSecond comment\n\tThird comment"


def test_enter_and_multiline_paste_from_title_go_to_notes(qtbot, qapp):
    from PySide6.QtCore import QMimeData
    editor = TaskQuickEditor({"text": "Call Sarah"})
    qtbot.addWidget(editor)
    editor.text_edit.setFocus()
    QTest.keyClick(editor.text_edit, Qt.Key_Return)
    assert editor.notes_edit.hasFocus()
    QTest.keyClicks(editor.notes_edit, "A comment")
    assert editor.values()["text"] == "Call Sarah"
    assert editor.values()["notes"] == "\tA comment"
    editor.text_edit.selectAll()
    mime = QMimeData()
    mime.setText("Call Bob\n\tAnother comment")
    editor.text_edit.insertFromMimeData(mime)
    assert editor.notes_edit.hasFocus()
    assert editor.values()["text"] == "Call Bob"
    assert editor.values()["notes"] == "\tA comment\n\tAnother comment"


@pytest.mark.parametrize("status,symbol", [("todo", "☐"), ("done", "☑")])
def test_completion_checkbox_tracks_status_without_editing_task_text(qtbot, status, symbol):
    editor = TaskQuickEditor({"text": "Task title", "notes": "\tA note", "status": status})
    qtbot.addWidget(editor)
    checkbox = editor.task_checkbox
    assert checkbox.text() == symbol
    assert checkbox.isChecked() == (status == "done")
    assert checkbox.mapTo(editor, QPoint()).x() < editor.text_edit.mapTo(editor, QPoint()).x()
    QTest.mouseClick(checkbox, Qt.LeftButton)
    expected = "todo" if status == "done" else "done"
    assert editor.status.currentData() == expected
    assert editor.values()["status"] == expected
    assert editor.values()["text"] == "Task title"
    assert editor.values()["notes"] == "\tA note"
    editor.status.setCurrentIndex(editor.status.findData(status))
    assert checkbox.text() == symbol
    assert checkbox.isChecked() == (status == "done")


def test_completion_checkbox_supports_keyboard_and_counts_as_unsaved_edit(qtbot, monkeypatch):
    editor = TaskQuickEditor({"text": "Task", "status": "todo"})
    qtbot.addWidget(editor)
    editor.task_checkbox.setFocus()
    QTest.keyClick(editor.task_checkbox, Qt.Key_Space)
    assert editor.task_checkbox.text() == "☑"
    prompts = []
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: prompts.append(args) or QMessageBox.Cancel)
    editor.reject()
    assert prompts and editor.isVisible()
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)


@pytest.mark.parametrize("screen_left", [0, -1920])
@pytest.mark.parametrize("near_right", [False, True])
def test_task_popup_stays_beside_row_on_source_monitor(qtbot, monkeypatch, screen_left, near_right):
    bounds = QRect(screen_left, 0, 1920, 1080)
    row = QRect(screen_left + (1500 if near_right else 40), 200, 410, 25)
    anchors = []
    def available(*, anchor, parent):
        anchors.append(anchor)
        return bounds
    monkeypatch.setattr(task_quick_editor, "popup_available_geometry", available)
    # A row's right edge can fall on the adjacent display. Use its actual
    # visible area to pick the monitor, and flip to the row's left if needed.
    editor = TaskQuickEditor({"text": "Task"}, anchor_rect=row,
                             anchor_pos=QPoint(bounds.right() + 1, 200))
    qtbot.addWidget(editor)
    assert anchors == [row.center()]
    assert bounds.contains(editor.geometry())
    if near_right:
        assert editor.x() + editor.width() < row.left()
    else:
        assert editor.x() >= row.right() + 11


@pytest.mark.parametrize("anchor_kind", ["row", "point", "none"])
@pytest.mark.parametrize("height", [720, 1080])
def test_task_editor_opens_raised_with_room_below(qtbot, monkeypatch, anchor_kind, height):
    bounds = QRect(-1920, 100, 1920, height)
    monkeypatch.setattr(task_quick_editor, "popup_available_geometry", lambda **kwargs: bounds)
    point = QPoint(bounds.right() - 10, bounds.bottom() - 15)
    kwargs = {"anchor_rect": QRect(point.x() - 300, point.y(), 300, 20)} if anchor_kind == "row" else {"anchor_pos": point} if anchor_kind == "point" else {}
    editor = TaskQuickEditor({"text": "Task", "notes": "\tA note", "path": "/Page/Page.md", "line": 5}, **kwargs)
    qtbot.addWidget(editor)
    assert bounds.contains(editor.geometry())
    assert editor.y() >= bounds.top() + 24
    assert editor.geometry().bottom() < bounds.bottom() - 48
    assert editor.geometry().center().y() < bounds.center().y()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("today", "2026-08-15"),
        ("tomorrow", "2026-08-16"),
        ("+3d", "2026-08-18"),
        ("+1w", "2026-08-22"),
        ("mon", "2026-08-17"),
        ("clear", ""),
        ("2026-09-01", "2026-09-01"),
    ],
)
def test_parse_date_shortcuts(value: str, expected: str) -> None:
    assert parse_date_shortcut(value, today=date(2026, 8, 15)) == expected


def test_parse_date_shortcut_rejects_unknown_value() -> None:
    with pytest.raises(ValueError, match="Unrecognized date"):
        parse_date_shortcut("after the conference", today=date(2026, 8, 15))


@pytest.mark.parametrize("vi_mode", [False, True])
def test_command_shift_j_k_cycle_fields_in_visual_order(qtbot, qapp, vi_mode):
    editor = TaskQuickEditor({"text": "alpha beta"}, vi_mode=vi_mode)
    qtbot.addWidget(editor)
    editor.text_edit.setFocus()
    fields = [editor.text_edit, editor.notes_edit, editor.status, editor.priority, editor.start,
              editor.due, editor.tags]
    for field in fields[1:] + fields[:1]:
        QTest.keyClick(editor.focusWidget(), Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
        qapp.processEvents()
        assert editor.focusWidget() is field
    for field in list(reversed(fields[1:])) + fields[:1]:
        QTest.keyClick(editor.focusWidget(), Qt.Key_K, Qt.ControlModifier | Qt.ShiftModifier)
        qapp.processEvents()
        assert editor.focusWidget() is field
    assert editor.text_edit.toPlainText() == "alpha beta"


@pytest.mark.parametrize("field_name", ["start", "due"])
def test_enter_in_date_field_opens_picker_without_saving(qtbot, monkeypatch, field_name):
    editor = TaskQuickEditor({"text": "Task"})
    qtbot.addWidget(editor)
    calls = []
    monkeypatch.setattr(editor, "_pick_date", lambda target, anchor: calls.append((target, anchor)))
    field = getattr(editor, field_name)
    field.setFocus()
    QTest.keyClick(field, Qt.Key_Return)
    assert calls == [(field, getattr(editor, field_name + "_picker").button)]
    assert editor.isVisible()


def test_vi_escape_keeps_inserted_text_and_indicator_inside_box(qtbot, qapp):
    editor = TaskQuickEditor({"text": "Task"}, vi_mode=True)
    qtbot.addWidget(editor)
    editor.text_edit.setFocus()
    QTest.keyClick(editor.text_edit, Qt.Key_I)
    QTest.keyClicks(editor.text_edit, "New ")
    changed = editor.text_edit.toPlainText()
    position = editor.text_edit.textCursor().position()
    QTest.keyClick(editor.text_edit, Qt.Key_Escape)
    assert editor.text_edit.textCursor().position() == position
    assert editor.text_edit.toPlainText() == changed
    assert not editor.text_edit._vi_insert_mode
    assert editor._vi_status_label.parent() is editor.status_bar
    assert editor._vi_status_label.text() == "INS"
    assert "background-color: transparent" in editor._vi_status_label.styleSheet()
    QTest.keyClick(editor.text_edit, Qt.Key_Escape)
    assert editor.text_edit.textCursor().positionInBlock() == 0
    assert editor.isVisible()


@pytest.mark.parametrize("field_name", ["text_edit", "notes_edit"])
@pytest.mark.parametrize("position", [0, 3, 100])
def test_backspace_in_navigation_mode_does_not_clear_task_or_notes(qtbot, field_name, position):
    editor = TaskQuickEditor({"text": "Task title", "notes": "\tA comment"}, vi_mode=True)
    qtbot.addWidget(editor)
    field = getattr(editor, field_name)
    field.setFocus()
    cursor = field.textCursor()
    cursor.setPosition(min(position, len(field.toPlainText())))
    field.setTextCursor(cursor)
    original = editor.values()
    QTest.keyClick(field, Qt.Key_Backspace)
    assert editor.values() == original
    assert not field._vi_insert_mode


@pytest.mark.parametrize("vi_mode", [False, True])
@pytest.mark.parametrize("field_name,expected", [("text_edit", "Tas title"), ("notes_edit", "Coment")])
def test_backspace_in_edit_mode_deletes_only_one_character(qtbot, vi_mode, field_name, expected):
    editor = TaskQuickEditor({"text": "Task title", "notes": "\tComment"}, vi_mode=vi_mode)
    qtbot.addWidget(editor)
    field = getattr(editor, field_name)
    field.setFocus()
    if vi_mode:
        QTest.keyClick(field, Qt.Key_I)
    cursor = field.textCursor()
    cursor.setPosition(4)
    field.setTextCursor(cursor)
    QTest.keyClick(field, Qt.Key_Backspace)
    assert field.toPlainText() == expected
    assert editor.values()["notes" if field_name == "text_edit" else "text"] == (
        "\tComment" if field_name == "text_edit" else "Task title")


@pytest.mark.parametrize("vi_mode", [False, True])
def test_title_tab_moves_to_notes_and_pasted_tabs_become_spaces(qtbot, vi_mode):
    from PySide6.QtCore import QMimeData
    editor = TaskQuickEditor({"text": "Task title", "notes": "\tComment"}, vi_mode=vi_mode)
    qtbot.addWidget(editor)
    editor.text_edit.setFocus()
    if vi_mode:
        QTest.keyClick(editor.text_edit, Qt.Key_I)
    editor.text_edit.selectAll()
    QTest.keyClick(editor.text_edit, Qt.Key_Tab)
    assert editor.notes_edit.hasFocus()
    assert editor.values()["text"] == "Task title"
    QTest.keyClick(editor.notes_edit, Qt.Key_Tab, Qt.ShiftModifier)
    assert editor.text_edit.hasFocus()
    assert editor.values()["text"] == "Task title"
    mime = QMimeData()
    mime.setText("Changed\ttitle")
    editor.text_edit.insertFromMimeData(mime)
    assert editor.values()["text"] == "Changed title"
    assert editor.values()["notes"] == "\tComment"


@pytest.mark.parametrize("keys", [(Qt.Key_D, Qt.Key_D), (Qt.Key_Delete,)])
@pytest.mark.parametrize("line", [1, 2])
def test_vi_delete_removes_current_note_line_and_can_undo(qtbot, keys, line):
    notes = "\tA long note " + "wrapped text " * 60 + "\n\tLast note"
    editor = TaskQuickEditor({"text": "Task", "notes": notes}, vi_mode=True)
    qtbot.addWidget(editor)
    editor.notes_edit.setFocus()
    cursor = editor.notes_edit.textCursor()
    cursor.setPosition(editor.notes_edit.document().findBlockByNumber(line - 1).position() + 2)
    editor.notes_edit.setTextCursor(cursor)
    for key in keys:
        QTest.keyClick(editor.notes_edit, key)
    expected_notes = "\tLast note" if line == 1 else notes.split("\n")[0]
    assert editor.values()["text"] == "Task"
    assert editor.values()["notes"] == expected_notes
    QTest.keyClick(editor.notes_edit, Qt.Key_U)
    assert editor.values()["notes"] == notes


def test_deleting_task_title_keeps_notes_and_requires_title_to_save(qtbot):
    editor = TaskQuickEditor({"text": "Task", "notes": "\tNote"}, vi_mode=True)
    qtbot.addWidget(editor)
    QTest.keyClicks(editor.text_edit, "dd")
    assert editor.values()["text"] == ""
    assert editor.values()["notes"] == "\tNote"
    QTest.keyClick(editor.text_edit, Qt.Key_Return, Qt.ControlModifier)
    assert editor.isVisible()
    assert editor.task_text_error.isVisible()


def test_task_editor_keeps_markdown_links_when_deleting_and_undoing_notes(qtbot):
    notes = "\tSee [Example](https://example.com)\n\tKeep this"
    editor = TaskQuickEditor({"text": "Task", "notes": notes}, vi_mode=True)
    qtbot.addWidget(editor)
    assert editor.values()["notes"] == notes
    cursor = editor.notes_edit.textCursor()
    cursor.setPosition(0)
    editor.notes_edit.setTextCursor(cursor)
    QTest.keyClicks(editor.notes_edit, "dd")
    assert editor.values()["notes"] == "\tKeep this"
    QTest.keyClick(editor.notes_edit, Qt.Key_U)
    assert editor.values()["notes"] == notes


def test_task_editor_vi_search_opens_find_and_replaces_within_task(qtbot):
    editor = TaskQuickEditor({"text": "Task", "notes": "\tOld note"}, vi_mode=True)
    qtbot.addWidget(editor)
    QTest.keyClick(editor.notes_edit, Qt.Key_Slash)
    assert editor.find_bar.isVisible()
    assert editor.notes_edit.search_find_next("Old")
    assert editor.notes_edit.search_replace_current("New")
    assert editor.values()["notes"] == "\tNew note"


@pytest.mark.parametrize("field_name,next_name", [("status", "priority"), ("tags", "text_edit")])
def test_field_cycle_leaves_open_dropdown(qtbot, qapp, field_name, next_name):
    editor = TaskQuickEditor({"text": "Task"}, known_tags=["work"],
                             page_search=lambda query: [":Projects:Work"])
    qtbot.addWidget(editor)
    field = getattr(editor, field_name)
    field.setFocus()
    if field_name == "status":
        field.showPopup()
        target = field.view()
    else:
        QTest.keyClicks(field, "work")
        QTest.qWait(75)
        target = getattr(editor, "_tag_completer" if field_name == "tags" else "_destination_completer").popup()
    assert target.isVisible()
    QTest.keyClick(target, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
    qapp.processEvents()
    assert editor.focusWidget() is getattr(editor, next_name)
    assert not target.isVisible()


def test_task_editor_round_trips_fields(qtbot) -> None:
    editor = TaskQuickEditor(
        {
            "text": "Call Sarah",
            "status": "todo",
            "priority": 2,
            "starts": "2026-08-20",
            "due": "2026-08-21",
            "tags": ["phone"],
            "path": "/People/Sarah/Sarah.md",
        }
    )
    qtbot.addWidget(editor)

    values = editor.values()

    assert values["text"] == "Call Sarah"
    assert values["priority"] == 2
    assert values["start"] == "2026-08-20"
    assert values["due"] == "2026-08-21"
    assert values["tags"] == ["phone"]


@pytest.mark.parametrize("modifier", [Qt.ControlModifier, Qt.MetaModifier])
def test_task_comments_allow_newline_and_date_popup_with_implied_indent(qtbot, monkeypatch, modifier):
    from PySide6.QtGui import QTextCursor
    class Calendar:
        def __init__(self, *args, **kwargs): pass
        def exec(self): return QDialog.Accepted
        def selected_date_text(self): return "2026-11-30"
    monkeypatch.setattr(task_quick_editor, "DateInsertDialog", Calendar)
    editor = TaskQuickEditor({"text": "Call Sarah", "notes": "\tExisting note"})
    qtbot.addWidget(editor)
    editor.notes_edit.setFocus()
    cursor = editor.notes_edit.textCursor()
    cursor.movePosition(QTextCursor.End)
    editor.notes_edit.setTextCursor(cursor)
    QTest.keyClick(editor.notes_edit, Qt.Key_Return)
    assert editor.isVisible()
    assert editor.notes_edit.toPlainText().endswith("\n")
    QTest.keyClick(editor.notes_edit, Qt.Key_D, modifier)
    QTest.keyClicks(editor.notes_edit, " Called, waiting for reply")
    values = editor.values()
    assert values["text"] == "Call Sarah"
    assert values["notes"] == "\tExisting note\n\t2026-11-30 Called, waiting for reply"
    assert values["expected_notes"] == "\tExisting note"
    assert editor.notes_edit.hasFocus()


def test_vi_o_opens_indented_note_and_enters_insert_mode(qtbot):
    editor = TaskQuickEditor({"text": "Call Sarah"}, vi_mode=True)
    qtbot.addWidget(editor)
    editor.text_edit.setFocus()
    QTest.keyClick(editor.text_edit, Qt.Key_O)
    assert editor.notes_edit._vi_insert_mode
    assert "background-color: transparent" not in editor._vi_status_label.styleSheet()
    assert editor.text_edit.toPlainText() == "Call Sarah"
    assert editor.notes_edit.toPlainText() == ""
    QTest.keyClicks(editor.notes_edit, "A note")
    QTest.keyClick(editor.notes_edit, Qt.Key_Escape)
    QTest.keyClick(editor.notes_edit, Qt.Key_O)
    assert editor.notes_edit.toPlainText() == "A note\n"
    QTest.keyClicks(editor.notes_edit, "Another note")
    assert editor.values()["notes"] == "\tA note\n\tAnother note"


@pytest.mark.parametrize("notes", ["", "\t  ", "\tFirst comment\n\tSecond comment"])
def test_title_o_starts_a_first_note_without_saving_an_empty_draft(qtbot, notes):
    editor = TaskQuickEditor({"text": "Task", "notes": notes}, vi_mode=True)
    qtbot.addWidget(editor)
    editor.text_edit.setFocus()
    QTest.keyClick(editor.text_edit, Qt.Key_O)
    assert editor.notes_edit.hasFocus()
    assert editor.notes_edit._vi_insert_mode
    assert editor.values()["notes"] == notes
    assert editor._edit_state() == editor._initial_edit_state
    assert editor.notes_edit.textCursor().position() == 0
    if notes.strip():
        assert editor.notes_edit.toPlainText() == "\nFirst comment\nSecond comment"
    assert "background-color: transparent" not in editor._vi_status_label.styleSheet()


def test_new_first_note_preserves_existing_notes_and_undo_removes_draft(qtbot):
    notes = "\tFirst [link](https://example.com)\n\tSecond note"
    editor = TaskQuickEditor({"text": "Task", "notes": notes}, vi_mode=True)
    qtbot.addWidget(editor)
    QTest.keyClick(editor.text_edit, Qt.Key_O)
    QTest.keyClicks(editor.notes_edit, "Newest note")
    assert editor.values()["notes"] == "\tNewest note\n" + notes
    assert editor.values()["expected_notes"] == notes
    assert editor.values()["text"] == "Task"
    QTest.keyClick(editor.notes_edit, Qt.Key_Escape)
    QTest.keyClick(editor.notes_edit, Qt.Key_U)
    assert editor.values()["notes"] == notes
    assert editor._edit_state() == editor._initial_edit_state


def test_untyped_first_note_does_not_prompt_on_close(qtbot, monkeypatch):
    editor = TaskQuickEditor({"text": "Task", "notes": "\tExisting note"}, vi_mode=True)
    qtbot.addWidget(editor)
    monkeypatch.setattr(task_quick_editor.TaskSaveChangesDialog, "question",
                        lambda *args: pytest.fail("An untouched note must not count as an edit"))
    QTest.keyClick(editor.text_edit, Qt.Key_O)
    editor.reject()
    assert editor.result() == QDialog.Rejected


@pytest.mark.parametrize("fullscreen", [False, True])
@pytest.mark.parametrize("save_date", [False, True])
def test_note_date_picker_stays_above_modal_editor_and_restores_focus(qtbot, monkeypatch, fullscreen, save_date):
    import sys
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QGuiApplication, QTextCursor
    from PySide6.QtWidgets import QApplication, QMainWindow
    from sp.app.ui.date_insert_dialog import DateInsertDialog

    window = QMainWindow()
    qtbot.addWidget(window)
    window.showFullScreen() if fullscreen else window.show()
    if fullscreen and QGuiApplication.platformName() == "cocoa":
        QTest.qWait(900)
    editor = TaskQuickEditor({"text": "Task", "notes": "\tA note "}, window)
    qtbot.addWidget(editor)
    editor.show()
    editor.notes_edit.setFocus()
    cursor = editor.notes_edit.textCursor()
    cursor.movePosition(QTextCursor.End)
    editor.notes_edit.setTextCursor(cursor)
    before = editor.notes_edit.toPlainText()
    observed = []

    class Calendar(DateInsertDialog):
        def exec(self):
            def choose():
                observed.append((self.isVisible(), QApplication.activeModalWidget() is self,
                                 self.windowHandle().transientParent() is editor.windowHandle(),
                                 self.windowType(), self.windowModality()))
                self._apply_date(date(2026, 12, 23))
                self.accept() if save_date else self.reject()
            QTimer.singleShot(80, self, choose)
            return super().exec()

    monkeypatch.setattr(task_quick_editor, "DateInsertDialog", Calendar)
    editor._insert_note_date(editor.notes_edit)
    expected_type = Qt.Dialog if sys.platform == "darwin" else Qt.Popup
    expected_modality = Qt.WindowModal if sys.platform == "darwin" else Qt.ApplicationModal
    assert observed == [(True, True, True, expected_type, expected_modality)]
    QTest.qWait(80)
    assert editor.notes_edit.hasFocus()
    assert editor.notes_edit.toPlainText() == before + ("2026-12-23" if save_date else "")
    assert window.isFullScreen() == fullscreen


@pytest.mark.parametrize("status", ["todo", "done"])
def test_space_toggles_completion_only_in_task_input_navigation_mode(qtbot, status):
    editor = TaskQuickEditor({"text": "Task", "notes": "\tA note", "status": status}, vi_mode=True)
    qtbot.addWidget(editor)
    editor.text_edit.setFocus()
    original = editor.values()
    QTest.keyClick(editor.text_edit, Qt.Key_Space)
    assert editor.values()["status"] == ("done" if status == "todo" else "todo")
    assert editor.task_checkbox.isChecked() == (status == "todo")
    assert editor.text_edit.hasFocus() and not editor.text_edit._vi_insert_mode
    assert editor.values()["text"] == original["text"]
    assert editor.values()["notes"] == original["notes"]
    QTest.keyClick(editor.text_edit, Qt.Key_Space)
    assert editor.values() == original
    editor.notes_edit.setFocus()
    QTest.keyClick(editor.notes_edit, Qt.Key_Space)
    assert editor.values()["status"] == status


@pytest.mark.parametrize("vi_mode", [False, True])
@pytest.mark.parametrize("field_name", ["text_edit", "notes_edit"])
def test_space_in_edit_mode_stays_a_space(qtbot, vi_mode, field_name):
    editor = TaskQuickEditor({"text": "Task", "notes": "\tA note"}, vi_mode=vi_mode)
    qtbot.addWidget(editor)
    field = getattr(editor, field_name)
    field.setFocus()
    if vi_mode:
        QTest.keyClick(field, Qt.Key_I)
    QTest.keyClick(field, Qt.Key_Space)
    assert field.toPlainText().startswith(" ")
    assert editor.status.currentData() == "todo"


def test_task_status_bar_uses_the_shared_ins_badge_and_tracks_focused_field(qtbot, qapp, monkeypatch, tmp_path):
    from PySide6.QtGui import QColor, QPalette
    from sp.app.ui.theme import theme_value
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    editor = TaskQuickEditor({"text": "Task", "notes": "\tComment"}, vi_mode=True)
    qtbot.addWidget(editor)
    badge = editor._vi_status_label
    assert badge.text() == "INS"
    assert editor.status_bar.isAncestorOf(editor.font_zoom_in)
    assert editor.status_bar.isAncestorOf(editor.font_zoom_out)
    assert editor.status_bar.y() > editor.notes_edit.mapTo(editor, QPoint()).y()
    assert not any(label.text() in ("NAV", "INSERT") for label in editor.findChildren(QLabel))
    assert editor.text_edit.viewportMargins().bottom() == 0
    assert editor.notes_edit.viewportMargins().bottom() == 0
    editor.text_edit.setFocus()
    QTest.keyClick(editor.text_edit, Qt.Key_I)
    qapp.processEvents()
    assert badge.palette().color(QPalette.Window) == QColor(theme_value("main_window.vi_badge.active_bg", "#ffd54d"))
    editor.notes_edit.setFocus()
    qapp.processEvents()
    assert "background-color: transparent" in badge.styleSheet()
    QTest.keyClick(editor.notes_edit, Qt.Key_I)
    QTest.mouseClick(editor.font_zoom_in, Qt.LeftButton)
    assert editor.notes_edit.hasFocus()
    assert "background-color: transparent" not in badge.styleSheet()
    editor.text_edit.setFocus()
    assert "background-color: transparent" not in badge.styleSheet()
    QTest.keyClick(editor.text_edit, Qt.Key_Escape)
    assert "background-color: transparent" in badge.styleSheet()


def test_vi_uppercase_o_opens_line_above_note_and_preserves_title(qtbot):
    from PySide6.QtGui import QTextCursor
    editor = TaskQuickEditor({"text": "Task", "notes": "\tOriginal note"}, vi_mode=True)
    qtbot.addWidget(editor)
    editor.notes_edit.setFocus()
    cursor = editor.notes_edit.textCursor()
    cursor.movePosition(QTextCursor.End)
    editor.notes_edit.setTextCursor(cursor)
    QTest.keyClick(editor.notes_edit, Qt.Key_O, Qt.ShiftModifier)
    QTest.keyClicks(editor.notes_edit, "New note")
    assert editor.text_edit.toPlainText() == "Task"
    assert editor.notes_edit.toPlainText() == "New note\nOriginal note"
    assert "background-color: transparent" not in editor._vi_status_label.styleSheet()


def test_task_editor_uses_colon_source_and_wrapping_task_field(qtbot) -> None:
    editor = TaskQuickEditor(
        {
            "text": "A very long task that needs to wrap instead of disappearing off the edge",
            "path": "/Projects/Launch/Launch.md",
            "line": 42,
        }
    )
    qtbot.addWidget(editor)

    source = editor.findChild(QLabel, "taskSourcePath")
    assert source is not None
    assert source.text() == ":Projects:Launch · line 42"
    assert not source.wordWrap()
    assert source.focusPolicy() == Qt.NoFocus
    assert editor.findChild(QLabel, "taskSourceLine") is None
    assert isinstance(editor.text_edit, QTextEdit)
    assert editor.text_edit.lineWrapMode() == QTextEdit.WidgetWidth

    editor.text_edit.setPlainText("first visual line")
    editor.notes_edit.setPlainText("second visual line")
    assert editor.values()["text"] == "first visual line"
    assert editor.values()["notes"] == "\tsecond visual line"


def test_arrow_and_vi_keys_cycle_editor_inputs(qtbot, qapp) -> None:
    editor = TaskQuickEditor({"text": "Call Sarah"}, vi_mode=True)
    qtbot.addWidget(editor)

    editor.text_edit.setFocus()
    QTest.keyClick(editor.text_edit, Qt.Key_Down)
    qapp.processEvents()
    assert editor.text_edit.hasFocus()
    QTest.keyClick(editor.text_edit, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
    assert editor.notes_edit.hasFocus()
    QTest.keyClick(editor.notes_edit, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
    assert editor.status.hasFocus()

    QTest.keyClick(editor.status, Qt.Key_J)
    qapp.processEvents()
    assert editor.status.hasFocus()
    assert editor.status.currentIndex() == 1
    QTest.keyClick(editor.status, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
    assert editor.priority.hasFocus()

    QTest.keyClick(editor.priority, Qt.Key_Up)
    qapp.processEvents()
    assert editor.status.hasFocus()


def test_task_editor_has_no_move_destination(qtbot) -> None:
    editor = TaskQuickEditor(
        {"text": "Call Sarah"},
        focus_field="destination",
    )
    qtbot.addWidget(editor)

    assert editor.destination.isHidden()
    assert editor.destination not in editor._focus_inputs
    assert editor.text_edit.hasFocus()
    assert editor.values()["destination"] is None


def test_tag_and_destination_completions(qtbot) -> None:
    searches: list[str] = []

    def search_pages(query: str) -> list[str]:
        searches.append(query)
        return [":Projects:Launch", ":Archive:Launch Notes"]

    editor = TaskQuickEditor(
        {"text": "Call Sarah"},
        known_tags=["work", "phone"],
        page_search=search_pages,
    )
    qtbot.addWidget(editor)

    editor.tags.setText("@work ph")
    editor.tags.setCursorPosition(len(editor.tags.text()))
    editor._replace_tag_completion("@phone")
    assert editor.tags.text() == "@work @phone"

    editor.destination.setText(":launch")
    editor._refresh_destination_completions()
    assert searches == ["launch"]
    assert editor._destination_model.stringList() == [
        ":Projects:Launch",
        ":Archive:Launch Notes",
    ]


def test_completers_are_attached_and_populated_during_typing(qtbot, qapp) -> None:
    editor = TaskQuickEditor(
        {"text": "Call Sarah"},
        triage=True,
        known_tags=["phone", "work"],
        page_search=lambda _query: [":Projects:Launch"],
    )
    qtbot.addWidget(editor)

    assert editor._tag_completer.widget() is editor.tags
    assert editor._destination_completer.widget() is editor.destination

    editor.tags.setFocus()
    QTest.keyClicks(editor.tags, "ph")
    qapp.processEvents()
    assert editor._tag_completer.completionCount() == 1

    editor.destination.setFocus()
    QTest.keyClicks(editor.destination, "lau")
    QTest.qWait(75)
    qapp.processEvents()
    assert editor._destination_completer.completionCount() == 1
    assert editor.destination.text() == "lau"
    assert not editor._destination_completer.popup().currentIndex().isValid()

    QTest.keyClick(editor.destination, Qt.Key_Down)
    QTest.keyClick(editor.destination, Qt.Key_Return)
    qapp.processEvents()
    assert editor.destination.text() == ":Projects:Launch"


def test_focused_inputs_use_vault_accent(qtbot) -> None:
    editor = TaskQuickEditor(
        {"text": "Call Sarah"},
        vault_accent_color="#12ab34",
    )
    qtbot.addWidget(editor)

    style = editor.styleSheet().lower()
    assert "qlineedit:focus" in style
    assert "qplaintextedit:focus" in style
    assert "qcombobox:focus" in style
    assert "border: 2px solid #12ab34" in style


@pytest.mark.parametrize("light", [False, True])
@pytest.mark.parametrize("accent_source", ["theme", "vault", "explicit"])
def test_task_editor_uses_effective_theme_palette_and_accent(qtbot, qapp, monkeypatch, light, accent_source):
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QWidget
    from sp.app.ui import theme
    parent = QWidget()
    qtbot.addWidget(parent)
    palette = parent.palette()
    background, surface, text = ("#f4f0e8", "#ffffff", "#242126") if light else ("#242129", "#16151b", "#eee9f1")
    for role, color in ((QPalette.Window, background), (QPalette.Base, surface), (QPalette.Text, text)):
        palette.setColor(role, QColor(color))
    parent.setPalette(palette)
    original = theme.theme_value
    monkeypatch.setattr(theme, "theme_value", lambda key, default=None:
        "#385a9c" if key == "ui.chrome.accent" else
        "#85c7ff" if key == "markdown_editor.syntax.link" else original(key, default))
    monkeypatch.setattr(config, "load_vault_accent_color", lambda: "#b04d78" if accent_source == "vault" else None)
    explicit = "#237c52" if accent_source == "explicit" else None
    expected = explicit or ("#b04d78" if accent_source == "vault" else "#385a9c")
    editor = TaskQuickEditor({"text": "Task"}, parent, vault_accent_color=explicit)
    qtbot.addWidget(editor)
    qapp.processEvents()
    assert editor.palette().color(QPalette.Window).name() == background
    assert editor.text_edit.palette().color(QPalette.Base).name() == surface
    assert editor.text_edit.palette().color(QPalette.Text).name() == text
    keys = editor.findChildren(QLabel, "taskInspectorKey")
    assert keys
    assert all(key.palette().color(QPalette.WindowText).name() == "#85c7ff" for key in keys)
    header = editor.findChild(QLabel, "taskInspectorHeader")
    assert header.palette().color(QPalette.WindowText).name() == "#85c7ff"
    assert editor.palette().color(QPalette.Highlight).name() == expected


def test_vi_shortcuts_navigate_destination_dropdown(qtbot, qapp) -> None:
    editor = TaskQuickEditor(
        {"text": "Call Sarah"},
        triage=True,
        vi_mode=True,
        page_search=lambda _query: [
            ":Projects:Launch",
            ":Archive:Launch Notes",
            ":People:Launch Team",
        ],
    )
    qtbot.addWidget(editor)
    editor.destination.setFocus()
    QTest.keyClicks(editor.destination, "lau")

    popup = editor._destination_completer.popup()
    forward_sequence, backward_sequence = vi_navigation_sequences()
    modifiers = Qt.MetaModifier if forward_sequence == "Meta+J" else Qt.ControlModifier | Qt.ShiftModifier
    assert not popup.currentIndex().isValid()

    shortcuts = {shortcut.key().toString(): shortcut for shortcut in editor._shortcuts}
    assert forward_sequence in shortcuts
    assert backward_sequence in shortcuts

    shortcuts[forward_sequence].activated.emit()
    assert popup.isVisible()
    assert popup.currentIndex().row() == 0
    QTest.keyClick(editor.destination, Qt.Key_J, modifiers)
    assert popup.currentIndex().row() == 1
    shortcuts[backward_sequence].activated.emit()
    assert popup.currentIndex().row() == 0

    QTest.keyClick(editor.destination, Qt.Key_Return)
    assert editor.destination.text() == ":Projects:Launch"


def test_vi_shortcuts_cycle_fields_when_destination_dropdown_is_inactive(qtbot) -> None:
    editor = TaskQuickEditor({"text": "Call Sarah"}, vi_mode=True)
    qtbot.addWidget(editor)
    shortcuts = {shortcut.key().toString(): shortcut for shortcut in editor._shortcuts}
    forward_sequence, backward_sequence = vi_navigation_sequences()

    editor.text_edit.setFocus()
    shortcuts[forward_sequence].activated.emit()
    assert editor.notes_edit.hasFocus()
    shortcuts[backward_sequence].activated.emit()
    assert editor.text_edit.hasFocus()


def test_escape_resets_destination_then_vi_shortcuts_cycle_fields(qtbot, qapp) -> None:
    editor = TaskQuickEditor(
        {"text": "Call Sarah"},
        triage=True,
        vi_mode=True,
        page_search=lambda _query: [":Projects:Launch"],
    )
    qtbot.addWidget(editor)
    editor.destination.setFocus()
    QTest.keyClicks(editor.destination, "lau")
    QTest.qWait(75)
    qapp.processEvents()
    assert editor._destination_completer.popup().isVisible()

    QTest.keyClick(editor.destination, Qt.Key_Escape)

    assert editor.destination.text() == ""
    assert not editor._destination_completer.popup().isVisible()
    assert editor._destination_browsing is False

    shortcuts = {shortcut.key().toString(): shortcut for shortcut in editor._shortcuts}
    _, backward_sequence = vi_navigation_sequences()
    shortcuts[backward_sequence].activated.emit()
    qapp.processEvents()
    assert editor.tags.hasFocus()


def test_task_text_uses_vi_navigation_and_requires_insert_mode(qtbot, qapp, monkeypatch) -> None:
    monkeypatch.setattr(config, "load_vi_cursor_style", lambda: "block")
    editor = TaskQuickEditor({"text": "alpha beta"}, vi_mode=True)
    qtbot.addWidget(editor)
    editor.text_edit.setFocus()
    cursor = editor.text_edit.textCursor()
    cursor.setPosition(0)
    editor.text_edit.setTextCursor(cursor)

    assert not editor.text_edit._vi_insert_mode
    assert editor._vi_status_label.text() == "INS"
    assert "background-color: transparent" in editor._vi_status_label.styleSheet()
    qapp.processEvents()
    nav_cursor = editor.text_edit.extraSelections()
    assert len(nav_cursor) == 1
    assert nav_cursor[0].cursor.selectedText() == "a"

    QTest.keyClick(editor.text_edit, Qt.Key_L)
    assert editor.text_edit.textCursor().position() == 1
    assert editor.text_edit.extraSelections()[0].cursor.selectedText() == "l"
    QTest.keyClick(editor.text_edit, Qt.Key_W)
    assert editor.text_edit.textCursor().position() > 1
    original = editor.text_edit.toPlainText()
    QTest.keyClicks(editor.text_edit, "zz")
    assert editor.text_edit.toPlainText() == original

    QTest.keyClick(editor.text_edit, Qt.Key_I)
    assert editor.text_edit._vi_insert_mode
    assert "background-color: transparent" not in editor._vi_status_label.styleSheet()
    assert editor.text_edit.extraSelections() == []
    QTest.keyClicks(editor.text_edit, "z")
    assert editor.text_edit.toPlainText() != original

    QTest.keyClick(editor.text_edit, Qt.Key_Escape)
    qapp.processEvents()
    assert not editor.text_edit._vi_insert_mode
    assert "background-color: transparent" in editor._vi_status_label.styleSheet()
    assert len(editor.text_edit.extraSelections()) == 1
    assert editor.result() == 0


def test_task_text_vi_q_and_semicolon_move_to_line_edges(qtbot) -> None:
    editor = TaskQuickEditor({"text": "alpha beta"}, vi_mode=True)
    qtbot.addWidget(editor)
    editor.text_edit.setFocus()
    cursor = editor.text_edit.textCursor()
    cursor.setPosition(5)
    editor.text_edit.setTextCursor(cursor)

    QTest.keyClick(editor.text_edit, Qt.Key_Q)
    assert editor.text_edit.textCursor().position() == 0

    QTest.keyClick(editor.text_edit, Qt.Key_Semicolon)
    assert editor.text_edit.textCursor().position() == len("alpha beta")


def test_tag_dropdown_vi_navigation_escape_reset_and_focus_handoff(qtbot, qapp) -> None:
    editor = TaskQuickEditor(
        {"text": "Call Sarah", "tags": ["work"]},
        vi_mode=True,
        known_tags=["phone", "photo"],
    )
    qtbot.addWidget(editor)
    editor.tags.setFocus()
    editor.tags.setCursorPosition(len(editor.tags.text()))
    QTest.keyClicks(editor.tags, " ph")
    qapp.processEvents()
    popup = editor._tag_completer.popup()
    assert popup.isVisible()
    assert not popup.currentIndex().isValid()

    shortcuts = {shortcut.key().toString(): shortcut for shortcut in editor._shortcuts}
    forward_sequence, backward_sequence = vi_navigation_sequences()
    shortcuts[forward_sequence].activated.emit()
    assert popup.currentIndex().row() == 0

    QTest.keyClick(editor.tags, Qt.Key_Escape)
    assert editor.tags.text() == "@work"
    assert not popup.isVisible()

    shortcuts[backward_sequence].activated.emit()
    qapp.processEvents()
    assert editor.due.hasFocus()


def test_combo_dropdown_vi_navigation_escape_reset_and_focus_handoff(qtbot) -> None:
    editor = TaskQuickEditor({"text": "Call Sarah"}, vi_mode=True)
    qtbot.addWidget(editor)
    editor.status.setFocus()
    editor.status.showPopup()
    shortcuts = {shortcut.key().toString(): shortcut for shortcut in editor._shortcuts}
    forward_sequence, _ = vi_navigation_sequences()

    shortcuts[forward_sequence].activated.emit()
    assert editor.status.currentIndex() == 1

    QTest.keyClick(editor.status.view(), Qt.Key_Escape)
    assert editor.status.currentIndex() == 0
    assert editor.status.hasFocus()

    shortcuts[forward_sequence].activated.emit()
    assert editor.priority.hasFocus()


@pytest.mark.parametrize("field_name,value", [("start", "2026-09-30"), ("due", "invalid date"),
                                             ("text_edit", "Changed task"), ("priority", 3)])
def test_escape_prompts_before_discarding_changed_field(qtbot, qapp, monkeypatch, field_name, value):
    from PySide6.QtWidgets import QMessageBox

    editor = TaskQuickEditor({"text": "Call Sarah", "priority": 1})
    qtbot.addWidget(editor)
    field = getattr(editor, field_name)
    field.setFocus()
    if field_name == "text_edit":
        field.setPlainText(value)
    elif field_name == "priority":
        field.setCurrentIndex(value)
    else:
        field.setText(value)
    changed = editor._edit_state()
    calls = []
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: calls.append(args) or QMessageBox.Cancel)
    QTest.keyClick(field, Qt.Key_Escape)
    assert len(calls) == 1
    assert editor.isVisible()
    assert editor._edit_state() == changed
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    QTest.keyClick(field, Qt.Key_Escape)
    assert not editor.isVisible()
    assert editor.result() == QDialog.Rejected


def test_required_destination_is_validated(qtbot, qapp) -> None:
    editor = TaskQuickEditor(
        {"text": "Call Sarah"},
        destination_required=True,
        dialog_title="Make Quick Capture a Task",
    )
    qtbot.addWidget(editor)
    editor.show()

    editor.accept()
    qapp.processEvents()
    assert editor.isVisible()
    assert editor.destination.hasFocus()
    assert editor.destination_error.isVisible()

    with pytest.raises(ValueError, match="destination"):
        editor.values()

    editor.destination.setText(":Projects:Launch")
    assert editor.values()["destination"] == ":Projects:Launch"


def test_date_picker_sets_selected_date(qtbot, monkeypatch) -> None:
    class FakeDateDialog:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def exec(self) -> int:
            return QDialog.Accepted

        def selected_date_text(self) -> str:
            return "2026-09-02"

    monkeypatch.setattr(task_quick_editor, "DateInsertDialog", FakeDateDialog)
    editor = TaskQuickEditor({"text": "Call Sarah"})
    qtbot.addWidget(editor)

    editor._pick_date(editor.due, editor.due_picker.button)

    assert editor.due.text() == "2026-09-02"


def test_task_editor_is_chromeless_and_source_is_informational(qtbot):
    from PySide6.QtGui import QPalette

    editor = TaskQuickEditor({"text": "Task", "path": "/Projects/Projects.md", "line": 12})
    qtbot.addWidget(editor)
    assert editor.windowFlags() & Qt.FramelessWindowHint
    source = editor.findChild(QLabel, "taskSourcePath")
    label = editor.findChild(QLabel, "taskInspectorSourceKey")
    assert source is not None and label is not None
    assert source.focusPolicy() == Qt.NoFocus
    expected = editor._inspector_colors.MUTED
    for widget in (source, label):
        widget.ensurePolished()
        assert widget.palette().color(QPalette.WindowText).name() == expected
    assert "border-bottom" not in editor.styleSheet()


@pytest.mark.parametrize("keyboard", [False, True])
def test_task_source_link_opens_page_after_closing_editor(qtbot, qapp, keyboard):
    opened = []
    task = {"text": "Task", "path": "/Projects/R&D/R&D.md", "line": 12}
    editor = TaskQuickEditor(task, open_page=lambda item: opened.append((item, editor.isVisible())))
    qtbot.addWidget(editor)
    source = editor.findChild(QLabel, "taskSourcePath")
    assert "Go to page" in source.toolTip()
    assert "R&amp;D" in source.text()
    if keyboard:
        source.setFocus()
        QTest.keyClick(source, Qt.Key_Return)
    else:
        QTest.mouseClick(source, Qt.LeftButton, pos=QPoint(20, source.height() // 2))
    assert not editor.isVisible()
    assert opened == []
    qapp.processEvents()
    assert opened == [(task, False)]
    assert editor.result() == QDialog.Rejected


@pytest.mark.parametrize("choice", [QMessageBox.Save, QMessageBox.Discard, QMessageBox.Cancel])
def test_task_source_link_respects_unsaved_edits(qtbot, qapp, monkeypatch, choice):
    opened = []
    editor = TaskQuickEditor({"text": "Task", "path": "/Page/Page.md"}, open_page=opened.append)
    qtbot.addWidget(editor)
    editor.text_edit.load_task_text("Changed task")
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: choice)
    source = editor.findChild(QLabel, "taskSourcePath")
    QTest.mouseClick(source, Qt.LeftButton, pos=QPoint(20, source.height() // 2))
    qapp.processEvents()
    assert editor.isVisible() == (choice == QMessageBox.Cancel)
    assert bool(opened) == (choice != QMessageBox.Cancel)
    if choice == QMessageBox.Save:
        assert editor.result() == QDialog.Accepted
        assert editor.values()["text"] == "Changed task"


def test_task_source_link_stays_in_editor_when_save_is_invalid(qtbot, qapp, monkeypatch):
    opened = []
    editor = TaskQuickEditor({"text": "Task", "path": "/Page/Page.md"}, open_page=opened.append)
    qtbot.addWidget(editor)
    editor.text_edit.load_task_text("")
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Save)
    editor.findChild(QLabel, "taskSourcePath").linkActivated.emit("source")
    qapp.processEvents()
    assert editor.isVisible()
    assert editor.task_text_error.isVisible()
    assert opened == []
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)


@pytest.mark.parametrize("field", ["status", "priority"])
def test_task_combo_plain_vi_keys_move_and_enter_selects(qtbot, qapp, field):
    editor = TaskQuickEditor({"text": "Task"}, vi_mode=True)
    qtbot.addWidget(editor)
    qapp.processEvents()
    combo = getattr(editor, field)
    combo.setFocus()
    combo.showPopup()
    QTest.keyClick(combo.view(), Qt.Key_J)
    assert combo.currentIndex() == 1
    QTest.keyClick(combo.view(), Qt.Key_K)
    assert combo.currentIndex() == 0
    QTest.keyClick(combo.view(), Qt.Key_J)
    QTest.keyClick(combo.view(), Qt.Key_Return)
    assert combo.currentIndex() == 1
    assert not combo.view().isVisible()
    assert editor.isVisible()


def test_escape_saves_dirty_task_when_requested(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    editor = TaskQuickEditor({"text": "Task"})
    qtbot.addWidget(editor)
    editor.text_edit.setPlainText("Changed task")
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Save)
    QTest.keyClick(editor.text_edit, Qt.Key_Escape)
    assert not editor.isVisible()
    assert editor.result() == QDialog.Accepted
    assert editor.values()["text"] == "Changed task"


def test_escape_unchanged_task_closes_without_prompt(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    editor = TaskQuickEditor({"text": "Task"})
    qtbot.addWidget(editor)
    def unexpected(*args):
        raise AssertionError("Unchanged task should not prompt")
    monkeypatch.setattr(SaveChangesDialog, "question", unexpected)
    QTest.keyClick(editor.text_edit, Qt.Key_Escape)
    assert not editor.isVisible()


def test_close_dirty_task_honors_cancel_and_discard(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    editor = TaskQuickEditor({"text": "Task"})
    qtbot.addWidget(editor)
    editor.tags.setText("@changed")
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Cancel)
    editor.close()
    assert editor.isVisible()
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    editor.close()
    assert not editor.isVisible()


def test_reverted_task_edits_close_without_prompt(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    editor = TaskQuickEditor({"text": "Task", "priority": 1})
    qtbot.addWidget(editor)
    editor.priority.setCurrentIndex(3)
    editor.priority.setCurrentIndex(1)
    def unexpected(*args):
        raise AssertionError("Reverted changes should not prompt")
    monkeypatch.setattr(SaveChangesDialog, "question", unexpected)
    editor.reject()
    assert not editor.isVisible()
