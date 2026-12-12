import pytest
from PySide6.QtCore import Qt, QEvent, QMimeData
from PySide6.QtWidgets import QApplication, QMenu
from PySide6.QtGui import QKeyEvent, QTextCursor
from PySide6.QtTest import QTest

from sp.app.ui.markdown_editor import MarkdownEditor


@pytest.mark.parametrize("level", range(1, 7))
def test_heading_status_tracks_raw_heading_at_cursor(qtbot, level):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.setPlainText("#" * level + " Title\nOrdinary text")
    assert editor.current_heading_status() == f"(Heading {level} - {'#' * level})"
    cursor = editor.textCursor()
    cursor.movePosition(QTextCursor.End)
    editor.setTextCursor(cursor)
    assert editor.current_heading_status() == ""


def test_heading_status_tracks_rendered_heading_and_ignores_code(qtbot):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.set_markdown("## Title\n\n```python\n## comment\n```\n")
    assert editor.current_heading_status() == "(Heading 2 - ##)"
    editor.setPlainText("```python\n## comment\n```\n")
    editor.highlighter.rehighlight()
    cursor = editor.document().find("comment")
    editor.setTextCursor(cursor)
    assert editor.current_heading_status() == ""


def _force_initial_paint(widget: MarkdownEditor, app: QApplication) -> None:
    widget.resize(400, 300)
    widget.show()
    for _ in range(10):
        app.processEvents()
        QTest.qWait(10)
        widget.repaint()
    app.processEvents()


def _wait_for(predicate, app: QApplication, timeout_ms: int = 400) -> bool:
    deadline = timeout_ms // 10
    for _ in range(max(1, deadline)):
        if predicate():
            return True
        app.processEvents()
        QTest.qWait(10)
    return predicate()


def test_vi_mode_defers_until_widget_paints(qapp: QApplication) -> None:
    editor = MarkdownEditor()
    editor.setPlainText("sample")
    editor.set_vi_mode_enabled(True)
    assert editor._vi_pending_activation is True
    assert editor._vi_mode_active is False
    _force_initial_paint(editor, qapp)
    assert _wait_for(lambda: editor._vi_has_painted, qapp)
    assert _wait_for(lambda: editor._vi_mode_active, qapp)
    assert editor._vi_pending_activation is False
    assert editor._vi_mode_active is True
    editor.close()


def test_vi_insert_command_survives_deferred_navigation_startup(qtbot, qapp):
    editor = MarkdownEditor()
    editor.setPlainText("sample")
    editor.set_vi_mode_enabled(True)
    assert editor._vi_pending_activation

    QTest.keyClick(editor, Qt.Key_I)
    qtbot.addWidget(editor)
    _force_initial_paint(editor, qapp)
    QTest.keyClicks(editor, "a")

    assert editor._vi_insert_mode
    assert editor.toPlainText() == "asample"


def test_vi_clipboard_cycle_tracks_selection(qapp: QApplication) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.setPlainText("alpha beta")
    editor.set_vi_mode_enabled(True)
    cursor = editor.textCursor()
    cursor.setPosition(0)
    cursor.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, 5)
    editor.setTextCursor(cursor)
    assert editor._vi_copy_to_buffer() is True
    assert editor._vi_clipboard == "alpha"
    editor._vi_cut_selection_or_char()
    assert editor._vi_clipboard == "alpha"
    assert editor.toPlainText().startswith(" beta")
    editor._vi_paste_buffer()
    assert editor.toPlainText().startswith("alpha beta")
    editor.close()


def test_vi_paste_prefers_internal_markdown_payload(qapp: QApplication) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.setPlainText("")
    editor.set_vi_mode_enabled(True)

    mime = QMimeData()
    mime.setText("plain clipboard text")
    mime.setData("application/x-stillpoint-markdown", b"[:duck:duck:go|Duck Duck Go]")
    QApplication.clipboard().setMimeData(mime)

    inserted = editor._vi_paste_buffer()

    assert inserted == "[:duck:duck:go|Duck Duck Go]"
    assert "[:duck:duck:go|Duck Duck Go]" in editor.to_markdown()
    editor.close()


def test_vi_copy_link_shortcut_falls_back_to_current_page(qapp: QApplication) -> None:
    editor = MarkdownEditor()
    editor.setPlainText("ordinary body text")
    editor._current_path = "/PageA/PageA.md"
    editor.set_vi_mode_enabled(True)
    copied_links: list[str] = []
    editor.linkCopied.connect(copied_links.append)

    handled = editor._handle_vi_keypress(QKeyEvent(
        QEvent.KeyPress,
        Qt.Key_L,
        Qt.ControlModifier | Qt.ShiftModifier,
        "L",
    ))

    assert handled is True
    assert copied_links == [":PageA"]
    assert editor._vi_clipboard == ":PageA"
    editor.close()


def test_vi_command_prompt_runs_global_substitution(monkeypatch, qapp: QApplication) -> None:
    editor = MarkdownEditor()
    editor.setPlainText("apple apple")

    monkeypatch.setattr(
        "sp.app.ui.markdown_editor.QInputDialog.getText",
        lambda *args, **kwargs: ("%s/apple/orange/g", True),
    )

    called: dict[str, str] = {}

    def fake_replace_all(old: str, new: str) -> int:
        called["old"] = old
        called["new"] = new
        return 2

    monkeypatch.setattr(editor, "search_replace_all", fake_replace_all)

    editor._open_vi_command_prompt()

    assert called == {"old": "apple", "new": "orange"}
    editor.close()


def test_vi_command_prompt_rejects_invalid_substitution(monkeypatch, qapp: QApplication) -> None:
    editor = MarkdownEditor()

    monkeypatch.setattr(
        "sp.app.ui.markdown_editor.QInputDialog.getText",
        lambda *args, **kwargs: ("%s/noslash/g", True),
    )

    messages: list[str] = []
    monkeypatch.setattr(editor, "_status_message", lambda msg, duration=2000: messages.append(msg))

    editor._open_vi_command_prompt()

    assert "Invalid substitution command." in messages
    editor.close()


def test_vi_insert_enter_does_not_activate_link(monkeypatch, qapp: QApplication) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.set_markdown("Example")
    editor.set_vi_mode_enabled(True)
    editor._enter_vi_insert_mode()
    monkeypatch.setattr(editor, "_link_under_cursor", lambda *_args, **_kwargs: "https://example.com")

    activated: list[str] = []
    editor.linkActivated.connect(lambda link: activated.append(link))

    QTest.keyClick(editor, Qt.Key_Return)

    assert activated == []
    editor.close()


def test_vi_insert_ctrl_enter_activates_link(monkeypatch, qapp: QApplication) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.set_markdown("Example")
    editor.set_vi_mode_enabled(True)
    editor._enter_vi_insert_mode()
    monkeypatch.setattr(editor, "_link_under_cursor", lambda *_args, **_kwargs: "https://example.com")

    activated: list[str] = []
    editor.linkActivated.connect(lambda link: activated.append(link))

    QTest.keyClick(editor, Qt.Key_Return, Qt.ControlModifier)

    assert activated == ["https://example.com"]
    editor.close()


def test_vi_f_opens_bookmark_picker_signal(qapp: QApplication) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.setPlainText("Example")
    editor.set_vi_mode_enabled(True)

    fired: list[bool] = []
    editor.bookmarkPickerRequested.connect(lambda: fired.append(True))

    QTest.keyClick(editor, Qt.Key_F)

    assert fired == [True]
    editor.close()


def test_vi_v_opens_vault_picker_signal(qapp: QApplication) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.setPlainText("Example")
    editor.set_vi_mode_enabled(True)

    fired: list[tuple[object, bool]] = []
    editor.vaultPickerRequested.connect(lambda point, prefer_above: fired.append((point, prefer_above)))

    QTest.keyClick(editor, Qt.Key_V)

    assert len(fired) == 1
    editor.close()


def test_non_vi_ctrl_alt_v_opens_vault_picker_signal(qapp: QApplication) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.setPlainText("Example")

    fired: list[tuple[object, bool]] = []
    editor.vaultPickerRequested.connect(lambda point, prefer_above: fired.append((point, prefer_above)))

    QTest.keyClick(editor, Qt.Key_V, Qt.ControlModifier | Qt.AltModifier)

    assert len(fired) == 1
    editor.close()


def test_navigation_escape_is_not_swallowed_by_blank_or_read_only_lines(
    qapp: QApplication,
) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    fired: list[bool] = []
    editor.navigationEscapePressed.connect(lambda: fired.append(True))

    for text, read_only in (("content\n", False), ("content\n   ", False), ("content", True)):
        editor._read_only_mode = read_only
        editor.setPlainText(text)
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.End)
        editor.setTextCursor(cursor)
        before = len(fired)

        QTest.keyClick(editor, Qt.Key_Escape)

        assert len(fired) == before + 1

    editor._read_only_mode = False
    editor.set_vi_mode_enabled(True)
    editor.setPlainText("")
    before = len(fired)

    QTest.keyClick(editor, Qt.Key_Escape)

    assert len(fired) == before + 1

    editor.close()


def test_empty_list_escape_clears_marker_then_becomes_navigation_escape(
    qapp: QApplication,
) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.setPlainText("- ")
    fired: list[bool] = []
    editor.navigationEscapePressed.connect(lambda: fired.append(True))

    QTest.keyClick(editor, Qt.Key_Escape)

    assert editor.toPlainText() == ""
    assert fired == []

    QTest.keyClick(editor, Qt.Key_Escape)

    assert fired == [True]
    editor.close()


@pytest.mark.parametrize("mode", ["off", "navigation", "insert"])
@pytest.mark.parametrize("line", ["\t", "    ", "\tindented text", "ordinary text"])
def test_escape_returns_to_column_one_without_changing_text(qtbot, mode, line):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    text = "First line\n" + line
    editor.setPlainText(text)
    editor.set_vi_mode_enabled(mode != "off")
    if mode == "insert":
        editor._enter_vi_insert_mode()
    cursor = editor.textCursor()
    cursor.movePosition(QTextCursor.End)
    editor.setTextCursor(cursor)

    QTest.keyClick(editor, Qt.Key_Escape)

    assert editor.textCursor().blockNumber() == 1
    assert editor.textCursor().positionInBlock() == (len(line) if mode == "insert" else 0)
    assert editor.toPlainText() == text
    if mode == "insert":
        assert not editor._vi_insert_mode
        QTest.keyClick(editor, Qt.Key_Escape)
        assert editor.textCursor().blockNumber() == 1
        assert editor.textCursor().positionInBlock() == 0


@pytest.mark.parametrize("cursor_style", ["line", "block"])
def test_vi_insert_escape_keeps_middle_of_line_edit_position(qtbot, cursor_style):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.setPlainText("First line\nalpha beta gamma")
    editor.set_vi_mode_enabled(True)
    editor._vi_pending_activation = False
    editor._enter_vi_navigation_mode()
    editor.set_vi_cursor_style(cursor_style)
    cursor = editor.textCursor()
    cursor.setPosition(len("First line\nalpha "))
    editor.setTextCursor(cursor)
    navigation_escapes = []
    editor.navigationEscapePressed.connect(lambda: navigation_escapes.append(True))

    QTest.keyClick(editor, Qt.Key_I)
    QTest.keyClicks(editor, "new ")
    edit_position = editor.textCursor().position()
    QTest.keyClick(editor, Qt.Key_Escape)

    assert not editor._vi_insert_mode
    assert editor.textCursor().position() == edit_position
    assert editor.toPlainText() == "First line\nalpha new beta gamma"
    assert navigation_escapes == []

    QTest.keyClick(editor, Qt.Key_Escape)

    assert editor.textCursor().blockNumber() == 1
    assert editor.textCursor().positionInBlock() == 0
    assert navigation_escapes == [True]


def test_ctrl_alt_r_removes_task_indicators_without_editor_escape(
    qapp: QApplication,
) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.setPlainText(
        "☐ First @work !! >2026-10-20\n"
        "☑ Second @home ! <2026-10-21\n"
        "ordinary text"
    )
    cursor = editor.textCursor()
    cursor.setPosition(0)
    cursor.movePosition(QTextCursor.Down, QTextCursor.KeepAnchor, 1)
    cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
    editor.setTextCursor(cursor)

    QTest.keyClick(editor, Qt.Key_R, Qt.ControlModifier | Qt.AltModifier)

    assert editor.toPlainText().splitlines() == [
        "- First",
        "- Second",
        "ordinary text",
    ]
    editor.close()


def test_ctrl_alt_r_removes_task_at_cursor(qapp: QApplication) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.setPlainText("☐ Keep the text @work !! >2026-10-20")
    cursor = editor.textCursor()
    cursor.setPosition(4)
    editor.setTextCursor(cursor)

    QTest.keyClick(editor, Qt.Key_R, Qt.ControlModifier | Qt.AltModifier)

    assert editor.toPlainText() == "- Keep the text"
    editor.close()


@pytest.mark.parametrize("vi_state", ["off", "navigation", "insert"])
def test_option_arrows_navigate_page_history_without_moving_cursor(
    vi_state: str,
    monkeypatch: pytest.MonkeyPatch,
    qapp: QApplication,
) -> None:
    editor = MarkdownEditor()
    editor.setPlainText("alpha beta gamma")
    cursor = editor.textCursor()
    cursor.setPosition(7)
    editor.setTextCursor(cursor)
    if vi_state != "off":
        editor.set_vi_mode_enabled(True)
        if vi_state == "insert":
            editor._enter_vi_insert_mode()

    navigated: list[int] = []
    monkeypatch.setattr(editor, "_trigger_history_navigation", navigated.append)

    QTest.keyClick(editor, Qt.Key_Left, Qt.AltModifier)
    QTest.keyClick(editor, Qt.Key_Right, Qt.AltModifier)

    assert navigated == [Qt.Key_Left, Qt.Key_Right]
    assert editor.textCursor().position() == 7
    editor.close()


def test_vi_m_without_selection_uses_move_page_callback(qapp: QApplication) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.setPlainText("Example")
    editor.set_vi_mode_enabled(True)
    editor._current_path = "/PageA/PageA.md"

    fired: list[bool] = []
    editor.set_move_page_callback(lambda: fired.append(True))

    QTest.keyClick(editor, Qt.Key_M)

    assert fired == [True]
    editor.close()


def test_move_page_is_a_direct_editor_context_action(qapp: QApplication) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor._current_path = "/PageA/PageA.md"
    fired: list[bool] = []
    editor.set_move_page_callback(lambda: fired.append(True))
    menu = QMenu(editor)

    action = editor._add_move_page_action(menu)

    assert action is not None
    assert action.text() == "Move Page…"
    assert action in menu.actions()
    assert action.menu() is None
    action.trigger()
    assert fired == [True]
    editor.close()


def test_move_text_is_direct_only_when_text_is_selected(
    qapp: QApplication, monkeypatch
) -> None:
    editor = MarkdownEditor()
    _force_initial_paint(editor, qapp)
    editor.setPlainText("Move this text")
    fired: list[bool] = []
    monkeypatch.setattr(
        editor,
        "_move_text_via_jump_dialog",
        lambda: fired.append(True),
    )
    menu_without_selection = QMenu(editor)

    assert editor._add_move_text_action(menu_without_selection) is None

    cursor = editor.textCursor()
    cursor.select(QTextCursor.SelectionType.Document)
    editor.setTextCursor(cursor)
    menu_with_selection = QMenu(editor)
    action = editor._add_move_text_action(menu_with_selection)

    assert action is not None
    assert action.text() == "Move Text…"
    assert action in menu_with_selection.actions()
    assert action.menu() is None
    action.trigger()
    assert fired == [True]
    editor.close()
