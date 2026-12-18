from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt, QUrl
from PySide6.QtGui import QColor, QImage, QKeyEvent, QKeySequence, QPalette, QTextCursor
from PySide6.QtTest import QTest

from sp.app.folder_navigator.core import read_text
from sp.app.folder_navigator.window import Tab
from sp.app.ui.markdown_preview import MarkdownReadingView, READING_CURSOR_GUTTER
from sp.markdown_html import nearest_source_anchor, render_markdown_html


TABLE_MARKDOWN = """# Report

| Name | Status |
| --- | --- |
| Alpha | Ready |

![diagram](diagram.png){width=300}
"""


@pytest.mark.parametrize("blank_lines", [1, 2, 3])
@pytest.mark.parametrize("marker", ["---", "***", "___"])
def test_reading_rule_keeps_source_blank_lines_and_heading_anchor(qtbot, blank_lines, marker):
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view._editor_line_spacing = 20
    prefix = "- Customer communications.\n- Last item."
    source = prefix + "\n" * (blank_lines + 1) + marker + "\n\n## Contract\n"
    view.set_markdown(source)
    rule_line = 3 + blank_lines
    rule_position = view._source_line_positions[rule_line]
    cursor = QTextCursor(view.browser.document())
    cursor.setPosition(rule_position)
    table = cursor.currentTable()
    assert table is not None
    assert table.format().topMargin() == blank_lines * 20 + 6
    assert table.format().bottomMargin() == 6
    heading_position = view._source_line_positions[rule_line + 2]
    cursor.setPosition(heading_position)
    assert cursor.currentTable() is None
    assert cursor.blockFormat().headingLevel() == 2
    assert cursor.blockFormat().topMargin() == 20
    assert heading_position > table.lastPosition()


@pytest.mark.parametrize("gap", ["\n\n", "\n"])
def test_main_reading_copy_controls_for_table_and_code(main_window, gap):
    from PySide6.QtWidgets import QApplication

    window = main_window
    code = '```python\nprint("hello")\n```\n'
    table = '| Name | Value |\n| --- | --- |\n| A | 1 |\n'
    window.editor.set_markdown('Example' + gap + code + 'Table follows' + gap + table)
    window.resize(1000, 800)
    window.show()
    window._set_reading_view_enabled(True)
    QTest.qWait(80)
    view = window.reading_view
    assert [kind for _, _, kind in view._copy_buttons] == ['code', 'table']
    for (button, _, _), expected in zip(view._copy_buttons, (code, table)):
        assert button.isVisible()
        button.click()
        mime = QApplication.clipboard().mimeData()
        if expected == table:
            assert mime.hasHtml()
            assert "<table" in mime.html()
            assert mime.text() == "Name\tValue\nA\t1"
            assert bytes(mime.data("application/x-stillpoint-markdown")).decode().rstrip() == table.rstrip()
        else:
            assert mime.text().rstrip() == expected.rstrip()
            assert not mime.hasHtml()
        assert button.text() == 'Copied'
        assert button._copy_feedback_animation.duration() == 220
    QTest.qWait(1550)
    assert all(button.text() == '' for button, _, _ in view._copy_buttons)


def test_main_reading_t_picker_navigates_reader(main_window, monkeypatch):
    from PySide6.QtWidgets import QLineEdit

    window = main_window
    window.editor.set_markdown("# First\n\nText\n\n## Last")
    window._toc_headings = [
        {"title": "First", "line": 1, "position": 0, "level": 1},
        {"title": "Last", "line": 5,
         "position": window.editor.document().findBlockByNumber(4).position(), "level": 2},
    ]
    window.show()
    window._set_reading_view_enabled(True)
    window.activateWindow()
    window.reading_view.browser.setFocus()
    QTest.keyClick(window.reading_view.browser, Qt.Key_T)
    QTest.qWait(30)
    picker = window._heading_picker
    assert picker.isVisible()
    query = picker.findChild(QLineEdit)
    query.setText("Last")
    navigated = []
    monkeypatch.setattr(window.reading_view, "scroll_to_source_line", lambda line: navigated.append(line))
    QTest.keyClick(query, Qt.Key_Return)
    QTest.qWait(30)
    assert navigated == [5]
    assert window._reading_view_enabled
    assert window.reading_view.browser.hasFocus()


def test_main_reading_background_control_uses_shared_picker(main_window, monkeypatch):
    from sp.app import config

    state = {}
    monkeypatch.setattr(config, "_update_global_config", state.update)
    button = main_window._reading_theme_button
    assert button is main_window.reading_view.theme_toggle
    assert button.width() >= 40
    main_window.reading_view._apply_background("white")
    button.click()
    assert state["reading_view_background"] == "theme"
    main_window.reading_view._background_actions["paper"].trigger()
    assert state["reading_view_background"] == "paper"
    assert main_window.reading_view._paper_color.name() == "#f5f0e6"


def test_reading_background_picker_cycles_and_syncs(qtbot, monkeypatch):
    from sp.app import config

    state = {"reading_view_background": "white"}
    monkeypatch.setattr(config, "_read_global_config", lambda: state)
    monkeypatch.setattr(config, "_update_global_config", state.update)
    first, second = MarkdownReadingView(), MarkdownReadingView()
    qtbot.addWidget(first)
    qtbot.addWidget(second)
    for name, color in (("theme", None), ("paper", "#f5f0e6"),
                        ("mist", "#e5e7eb"), ("dusk", "#252a30"),
                        ("white", "#ffffff")):
        first.theme_toggle.click()
        assert state["reading_view_background"] == name
        assert second._reading_background == name
        assert second._background_actions[name].isChecked()
        if color:
            assert second._paper_color.name() == color
    first._background_actions["paper"].trigger()
    second.set_theme_palette(QPalette())
    assert second._reading_background == "paper"
    assert second._paper_color.name() == "#f5f0e6"


@pytest.mark.parametrize("anchors", [False, True])
def test_indented_task_notes_render_formatting_instead_of_code(anchors):
    rendered = render_markdown_html(
        "## daily team sync up\n"
        "- [ ] look into this @todo\n    \n"
        "    **Everyone: received a message**\n"
        "    *Hi there*\n\n"
        "    [https://example.com|Demo]\n\n---\n\n"
        "    unrelated code",
        source_anchors=anchors,
    )
    assert "<strong>Everyone: received a message</strong>" in rendered
    assert "<em>Hi there</em>" in rendered
    assert 'href="https://example.com"' in rendered
    assert "unrelated code\n</code></pre>" in rendered
    assert rendered.count("<pre>") == 1


def test_shared_markdown_renderer_keeps_print_quality_and_source_anchors() -> None:
    rendered = render_markdown_html(TABLE_MARKDOWN, source_anchors=True)

    assert "<table>" in rendered
    assert "Name</th>" in rendered
    assert 'style="width: 300px;"' in rendered
    assert 'id="sp-source-3"' in rendered
    assert "&#8203;</span></p>" not in rendered
    assert nearest_source_anchor(TABLE_MARKDOWN, 5) == "sp-source-3"

    ruled = render_markdown_html("---\n\n# Heading", source_anchors=True)
    assert '<hr id="sp-source-1" />' in ruled
    assert "<hr /><span" not in ruled

    italic_rows = render_markdown_html(
        "    *- A new virtual location will be configured*\n"
        "    *- The EGC items will be configured*",
        source_anchors=True,
    )
    assert "<pre>" not in italic_rows
    assert "<em>- A new virtual location will be configured</em>" in italic_rows


def test_reading_view_renders_live_markdown_without_a_print_url(
    qtbot, tmp_path: Path
) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)

    view.set_markdown(TABLE_MARKDOWN, base_directory=tmp_path, source_line=4)

    assert "<table>" in view.last_html
    assert "print-token" not in view.last_html
    assert view.browser.document().baseUrl() == QUrl.fromLocalFile(str(tmp_path) + "/")
    assert "Alpha" in view.browser.toPlainText()
    assert view.layout().indexOf(view.browser) < view.layout().indexOf(view.find_bar)
    view.find_query.setText("Alpha")
    view.find_next()
    assert view.browser.textCursor().selectedText() == "Alpha"


def test_reading_view_preserves_loose_ordered_list_numbering(qtbot) -> None:
    text = "# Elders\n\n1. First elder\n\n2. Second elder\n\n3. Third elder"
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.set_markdown(text)

    assert view.last_html.count("<ol>") == 1
    document = view.browser.document()
    items = []
    block = document.begin()
    while block.isValid():
        if "elder" in block.text():
            items.append(block.textList().itemText(block))
        block = block.next()
    assert items == ["1.", "2.", "3."]
    assert [line for _position, line in view._source_positions] == [1, 3, 5, 7]


def test_reading_view_keeps_source_positions_for_image_only_blocks(qtbot) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.set_markdown("First\n\n![image](missing.png)\n\nLast", source_line=3)

    assert [line for _position, line in view._source_positions] == [1, 3, 5]
    assert view.current_source_line() == 3


def test_reading_view_tracks_hard_break_source_lines(qtbot, qapp) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.resize(500, 260)
    view.show()
    view.set_markdown("[ ] First\n[ ] Second\n[ ] Third", source_line=3)
    qapp.processEvents()
    qapp.processEvents()

    assert view.current_source_line() == 3


def test_folder_markdown_tab_toggles_preview_and_restores_selection(
    qtbot, tmp_path: Path
) -> None:
    page = tmp_path / "report.md"
    page.write_text(TABLE_MARKDOWN, encoding="utf-8")
    tab = Tab(page, read_text(page), markdown=True, root=tmp_path)
    qtbot.addWidget(tab)
    cursor = tab.editor.textCursor()
    cursor.setPosition(2)
    cursor.setPosition(8, QTextCursor.KeepAnchor)
    tab.editor.setTextCursor(cursor)
    status_layout = tab.editor_status.layout()
    assert status_layout.indexOf(tab.reading_toggle) < status_layout.indexOf(
        tab.cursor_status
    )
    assert tab.reading_toggle.text() == ""
    assert not tab.reading_toggle.icon().isNull()
    read_icon_key = tab.reading_toggle.icon().cacheKey()
    file_status = tab.file_status.text()

    tab.set_reading_view(True)

    assert tab.reading_view_enabled
    assert tab.reading_toggle.isChecked()
    assert tab.reading_toggle.text() == ""
    assert tab.reading_toggle.accessibleName() == "Switch to edit mode"
    assert tab.reading_toggle.icon().cacheKey() != read_icon_key
    assert tab.file_status.text() == file_status
    assert tab.editor_view_stack.currentWidget() is tab.reading_view
    assert "<table>" in tab.reading_view.last_html

    tab.set_reading_view(False)

    assert tab.editor_view_stack.currentWidget() is tab.editor
    assert not tab.reading_toggle.isChecked()
    assert tab.reading_toggle.text() == ""
    assert tab.reading_toggle.accessibleName() == "Switch to reading mode"
    assert tab.file_status.text() == file_status
    assert tab.editor.textCursor().anchor() == 2
    assert tab.editor.textCursor().position() == 8


def test_folder_markdown_tab_hands_cursor_position_both_directions(
    qtbot, qapp, tmp_path: Path
) -> None:
    markdown = "\n\n".join(f"Paragraph {index}" for index in range(40))
    page = tmp_path / "handoff.md"
    page.write_text(markdown, encoding="utf-8")
    tab = Tab(page, read_text(page), markdown=True, root=tmp_path)
    qtbot.addWidget(tab)
    tab.resize(640, 320)
    tab.show()

    edit_line = 21
    edit_block = tab.editor.document().findBlockByNumber(edit_line - 1)
    cursor = QTextCursor(edit_block)
    cursor.movePosition(QTextCursor.Right, QTextCursor.MoveAnchor, 4)
    tab.editor.setTextCursor(cursor)
    tab.set_reading_view(True)
    qapp.processEvents()
    qapp.processEvents()

    assert tab.reading_view.current_source_line() == edit_line

    reading_line = 61
    reading_cursor = tab.reading_view._cursor_for_source_anchor(
        f"sp-source-{reading_line}"
    )
    assert reading_cursor is not None
    tab.reading_view.browser._reading_cursor = reading_cursor
    tab.reading_view.browser.refresh_reading_cursor()
    tab.set_reading_view(False)

    assert tab.editor.textCursor().blockNumber() + 1 == reading_line


def test_reading_heading_sizes_match_editor(qtbot, qapp) -> None:
    from sp.app.ui.markdown_editor import MarkdownEditor

    editor = MarkdownEditor()
    view = MarkdownReadingView()
    qtbot.addWidget(editor)
    qtbot.addWidget(view)
    editor.set_font_point_size(16)
    markdown = "\n\n".join("#" * level + f" Heading {level}" for level in range(1, 6))
    editor.set_markdown(markdown)
    view.match_editor_layout(editor)
    view.set_markdown(markdown)
    qapp.processEvents()

    for level in range(1, 6):
        block = editor.document().findBlockByNumber((level - 1) * 2)
        editor_size = max(span.format.fontPointSize() for span in block.layout().formats())
        reader_cursor = view.browser.document().find(f"Heading {level}")
        assert reader_cursor.charFormat().fontPointSize() == pytest.approx(editor_size)
    assert view.browser.viewportMargins() == editor.viewportMargins()
    assert view.browser.document().documentMargin() == editor.document().documentMargin()


@pytest.mark.parametrize("level", range(1, 6))
def test_reading_heading_geometry_matches_editor_after_zoom(qtbot, qapp, level):
    from sp.app.ui.markdown_editor import MarkdownEditor

    editor = MarkdownEditor()
    view = MarkdownReadingView()
    qtbot.addWidget(editor)
    qtbot.addWidget(view)
    editor.resize(800, 500)
    view.resize(800, 500)
    view.header.hide()
    editor.show()
    view.show()
    markdown = f"Before\n\n{'#' * level} Matching heading\n\nAfter"
    editor.set_markdown(markdown)
    QTest.qWait(30)
    for size in (12, 17, 14, 28):
        editor.set_font_point_size(size)
        view.match_editor_layout(editor)
        view.set_markdown(editor.to_markdown())
        qapp.processEvents()
        editor_rects = [editor.cursorRect(QTextCursor(editor.document().findBlockByNumber(n)))
                        for n in (0, 2, 4)]
        reader_rects = [view.browser.cursorRect(view.browser.document().find(text))
                        for text in ("Before", "Matching heading", "After")]
        assert abs(reader_rects[1].height() - editor_rects[1].height()) <= 2
        for index in (1, 2):
            edit_gap = editor_rects[index].top() - editor_rects[index - 1].top()
            read_gap = reader_rects[index].top() - reader_rects[index - 1].top()
            assert abs(edit_gap - read_gap) <= 2


def test_reading_toggle_preserves_passage_height_and_selection(qtbot, qapp, tmp_path) -> None:
    markdown = "\n\n".join(f"## Heading {index}\n\nParagraph {index}" for index in range(60))
    page = tmp_path / "position.md"
    page.write_text(markdown, encoding="utf-8")
    tab = Tab(page, read_text(page), markdown=True, root=tmp_path)
    qtbot.addWidget(tab)
    tab.resize(700, 500)
    tab.show()
    QTest.qWait(50)
    cursor = QTextCursor(tab.editor.document().findBlockByNumber(82))
    cursor.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, 4)
    tab.editor.setTextCursor(cursor)
    tab.editor.ensureCursorVisible()
    tab.editor.verticalScrollBar().setValue(tab.editor.verticalScrollBar().value() + 130)
    saved_cursor = (tab.editor.textCursor().anchor(), tab.editor.textCursor().position())
    saved_scroll = tab.editor.verticalScrollBar().value()
    source_line, screen_y = tab.reading_view.editor_view_position(tab.editor)

    tab.set_reading_view(True)
    assert tab._reading_saved_cursor == saved_cursor
    QTest.qWait(50)
    reading_line, reading_y = tab.reading_view.reading_view_position()
    assert reading_line == source_line
    assert abs(reading_y - screen_y) <= 2
    tab.set_reading_view(False)
    assert tab.editor.verticalScrollBar().value() == saved_scroll
    assert (tab.editor.textCursor().anchor(), tab.editor.textCursor().position()) == saved_cursor

    tab.set_reading_view(True)
    QTest.qWait(50)
    scrollbar = tab.reading_view.browser.verticalScrollBar()
    scrollbar.setValue(scrollbar.value() + 250)
    reading_line, reading_y = tab.reading_view.reading_view_position()
    tab.set_reading_view(False)
    assert tab.editor.textCursor().blockNumber() + 1 == reading_line
    edit_y = tab.editor.viewport().mapToGlobal(tab.editor.cursorRect().topLeft()).y()
    assert abs(edit_y - reading_y) <= 2


def test_main_reading_toggle_keeps_visible_passage_with_caret_offscreen(main_window) -> None:
    window = main_window
    window.current_path = "/position.md"
    window.editor.set_markdown("\n\n".join(f"Paragraph {index}" for index in range(100)))
    window.resize(900, 600)
    window.show()
    QTest.qWait(50)
    cursor = window.editor.textCursor()
    cursor.movePosition(QTextCursor.Start)
    window.editor.setTextCursor(cursor)
    window.editor.verticalScrollBar().setValue(900)
    saved_scroll = window.editor.verticalScrollBar().value()
    source_line, screen_y = window.reading_view.editor_view_position(window.editor)
    assert source_line > 1

    window._set_reading_view_enabled(True)
    QTest.qWait(50)
    reading_line, reading_y = window.reading_view.reading_view_position()
    assert reading_line == source_line
    assert abs(reading_y - screen_y) <= 2
    window._set_reading_view_enabled(False)
    assert window.editor.verticalScrollBar().value() == saved_scroll
    assert window.editor.textCursor().position() == 0
    window.editor.document().setModified(False)
    window._dirty_flag = False
    window.current_path = None


@pytest.mark.parametrize("vi_state", ["off", "navigation", "insert"])
def test_main_reading_alt_navigation_matches_editor(main_window, monkeypatch, qapp, vi_state):
    window = main_window
    window.current_path = "/PageA/PageA.md"
    window.editor._current_path = window.current_path
    source = "# Page\n\nReading should keep page navigation available."
    window.editor.set_markdown(source)
    window._vi_enabled = vi_state != "off"
    window.editor.set_vi_mode_enabled(window._vi_enabled)
    if vi_state == "insert":
        window.editor._enter_vi_insert_mode()
    navigated = []
    for action in ("history_back", "hierarchy_down", "hierarchy_up", "history_forward"):
        monkeypatch.setattr(window, f"_navigate_{action}", lambda action=action: navigated.append(action))
    window.activateWindow()
    window.editor.setFocus()
    qapp.processEvents()
    keys = (Qt.Key_H, Qt.Key_J, Qt.Key_K, Qt.Key_L)
    for key in keys:
        QTest.keyClick(window.editor, key, Qt.AltModifier)
    editor_navigation = navigated[:]
    navigated.clear()
    source_before_reading = window.editor.to_markdown()
    window.editor.document().setModified(False)
    window._dirty_flag = False

    window._set_reading_view_enabled(True)
    qapp.processEvents()
    cursor_position = window.reading_view.browser._reading_cursor.position()
    for key in keys:
        QTest.keyClick(window.reading_view.browser, key, Qt.AltModifier)

    expected = [] if vi_state == "off" else [
        "history_back", "hierarchy_down", "hierarchy_up", "history_forward",
    ]
    assert editor_navigation == navigated == expected
    assert window._reading_view_enabled
    assert window.reading_view.browser.hasFocus()
    assert window.reading_view.browser._reading_cursor.position() == cursor_position
    assert window.editor.to_markdown() == source_before_reading
    window.editor.document().setModified(False)
    window._dirty_flag = False


@pytest.mark.parametrize("blocked", ["no_page", "navigation_disabled"])
def test_reading_alt_navigation_respects_editor_guards(main_window, monkeypatch, qapp, blocked):
    window = main_window
    window.current_path = "/PageA/PageA.md"
    window.editor._current_path = None if blocked == "no_page" else window.current_path
    window.editor.set_page_navigation_enabled(blocked != "navigation_disabled")
    window.editor.set_markdown("# Page")
    window._vi_enabled = True
    window.editor.set_vi_mode_enabled(True)
    navigated = []
    for action in ("history_back", "hierarchy_down", "hierarchy_up", "history_forward"):
        monkeypatch.setattr(window, f"_navigate_{action}", lambda: navigated.append(True))
    window._set_reading_view_enabled(True)
    qapp.processEvents()
    for key in (Qt.Key_H, Qt.Key_J, Qt.Key_K, Qt.Key_L):
        QTest.keyClick(window.reading_view.browser, key, Qt.AltModifier)
    assert not navigated
    assert window._reading_view_enabled
    window.editor.document().setModified(False)
    window._dirty_flag = False


def test_reading_view_supports_vi_document_navigation(qtbot, qapp) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.resize(420, 240)
    view.set_markdown("\n\n".join(f"Paragraph {index}" for index in range(80)))
    view.set_vi_enabled(True)
    view.set_vi_cursor_style("line")
    view.show()
    qapp.processEvents()
    scrollbar = view.browser.verticalScrollBar()
    assert scrollbar.maximum() > 0
    assert not view.browser.extraSelections()
    marker = view.browser.vi_rail_rect()
    assert marker.width() == 4
    assert marker.height() <= view.browser.fontMetrics().height() + 4
    assert marker.right() < 40
    text_cursor = QTextCursor(view.browser._reading_cursor.block())
    assert view.browser.cursorRect(text_cursor).left() - marker.right() >= 12

    initial_position = view.browser._reading_cursor.position()
    initial_marker_top = marker.top()
    QTest.keyClick(view.browser, Qt.Key_Down)
    assert view.browser._reading_cursor.position() > initial_position
    assert view.browser.verticalScrollBar().value() == scrollbar.minimum()
    assert view.browser.vi_rail_rect().top() > initial_marker_top

    arrow_position = view.browser._reading_cursor.position()
    QTest.keyClick(view.browser, Qt.Key_Up)
    assert view.browser._reading_cursor.position() < arrow_position
    QTest.keyClick(view.browser, Qt.Key_J)

    QTest.keyClick(view.browser, Qt.Key_G, Qt.ShiftModifier)
    assert scrollbar.value() == scrollbar.maximum()
    QTest.keyClick(view.browser, Qt.Key_G)
    QTest.keyClick(view.browser, Qt.Key_G)
    assert scrollbar.value() == scrollbar.minimum()

    QTest.keyClick(
        view.browser,
        Qt.Key_J,
        Qt.ControlModifier | Qt.ShiftModifier,
    )
    QTest.qWait(160)
    assert scrollbar.value() > scrollbar.minimum()
    assert not view.browser.extraSelections()
    assert not view.browser.vi_rail_rect().isEmpty()


@pytest.fixture
def link_reader(qtbot, qapp):
    def build(source, *, vi=True, width=700):
        view = MarkdownReadingView()
        qtbot.addWidget(view)
        view.set_header_visible(False)
        view.resize(width, 400)
        view.set_markdown(source)
        view.set_vi_enabled(vi)
        view.focus_reader()
        qapp.processEvents()
        qapp.processEvents()
        return view
    return build


@pytest.mark.parametrize("vi,forward,backward", [
    (True, Qt.Key_L, Qt.Key_H),
    (True, Qt.Key_Right, Qt.Key_Left),
    (False, Qt.Key_Right, Qt.Key_Left),
])
def test_reading_horizontal_keys_cycle_current_line_links(link_reader, vi, forward, backward):
    view = link_reader("Lead [First](https://example.com/one) and [Second](https://example.com/two)", vi=vi)
    reader = view.browser
    initial_position = reader._reading_cursor.position()
    initial_text = reader.toPlainText()

    def highlighted_text():
        selections = reader.extraSelections()
        assert len(selections) == 1
        assert selections[0].format.background().style() != Qt.NoBrush
        assert reader.vi_rail_rect().isEmpty()
        return selections[0].cursor.selectedText()

    QTest.keyClick(reader, forward)
    assert highlighted_text() == "First"
    QTest.keyClick(reader, forward)
    assert highlighted_text() == "Second"
    QTest.keyClick(reader, forward)
    assert highlighted_text() == "First"
    QTest.keyClick(reader, backward)
    assert highlighted_text() == "Second"
    QTest.keyClick(reader, Qt.Key_Escape)
    assert not reader.extraSelections()
    assert not reader.vi_rail_rect().isEmpty()
    QTest.keyClick(reader, backward)
    assert highlighted_text() == "Second"
    assert reader._reading_cursor.position() == initial_position
    assert reader.toPlainText() == initial_text


@pytest.mark.parametrize("source,expected", [
    ("Lead [:Target|A vault page]", ":Target"),
    ("Lead [Website](https://example.com/path?q=one&v=two)", "https://example.com/path?q=one&v=two"),
])
@pytest.mark.parametrize("enter", [Qt.Key_Return, Qt.Key_Enter])
def test_reading_enter_activates_highlighted_link_through_existing_route(link_reader, source, expected, enter):
    view = link_reader(source)
    activated = []
    view.linkActivated.connect(activated.append)
    QTest.keyClick(view.browser, enter)
    assert not activated
    QTest.keyClick(view.browser, Qt.Key_Right)
    QTest.keyClick(view.browser, enter)
    assert activated == [expected]


@pytest.mark.parametrize("href", ["other.md", "#section", "other.md#section"])
def test_reading_keyboard_link_resolves_like_mouse_click(link_reader, tmp_path, qapp, href):
    view = link_reader("A placeholder")
    view.set_markdown(f"Lead [A link]({href})", base_directory=tmp_path)
    qapp.processEvents()
    activated = []
    view.linkActivated.connect(activated.append)
    reader = view.browser
    cursor = reader.document().find("A link")
    point = reader.cursorRect(cursor).center()
    point.setX(point.x() - reader.fontMetrics().horizontalAdvance("k") // 2)
    QTest.mouseClick(reader.viewport(), Qt.LeftButton, pos=point)
    assert len(activated) == 1
    QTest.keyClick(reader, Qt.Key_Right)
    QTest.keyClick(reader, Qt.Key_Return)
    assert len(activated) == 2
    assert activated[0] == activated[1]


@pytest.mark.parametrize("key", [Qt.Key_J, Qt.Key_K, Qt.Key_Down, Qt.Key_Up])
def test_reading_vertical_navigation_returns_link_focus_to_rail(link_reader, key):
    view = link_reader("Before\n\nLead [First](https://example.com/one) and [Second](https://example.com/two)\n\nAfter")
    reader = view.browser
    reader._reading_cursor = QTextCursor(reader.document().find("Lead").block())
    reader.refresh_reading_cursor()
    QTest.keyClick(reader, Qt.Key_L)
    QTest.keyClick(reader, Qt.Key_L)
    assert reader.extraSelections()[0].cursor.selectedText() == "Second"
    original_position = reader._reading_cursor.position()
    activated = []
    view.linkActivated.connect(activated.append)

    QTest.keyClick(reader, key)

    assert reader._reading_cursor.position() != original_position
    assert not reader.extraSelections()
    assert not reader.vi_rail_rect().isEmpty()
    QTest.keyClick(reader, Qt.Key_Return)
    assert not activated
    QTest.keyClick(reader, Qt.Key_K if key in (Qt.Key_J, Qt.Key_Down) else Qt.Key_J)
    QTest.keyClick(reader, Qt.Key_L)
    assert reader.extraSelections()[0].cursor.selectedText() == "First"


def test_reading_link_focus_stays_on_rendered_line_of_wrapped_paragraph(link_reader):
    view = link_reader("[First](https://example.com/one) " + "middle words " * 35
                       + "[Last](https://example.com/two)", width=420)
    reader = view.browser
    first = reader.document().find("First")
    last = reader.document().find("Last")
    assert first.block() == last.block()
    assert reader.cursorRect(first).top() < reader.cursorRect(last).top()
    reader._reading_cursor = QTextCursor(first)
    reader._reading_cursor.clearSelection()
    for _ in range(3):
        QTest.keyClick(reader, Qt.Key_Right)
        assert reader.extraSelections()[0].cursor.selectedText() == "First"
    reader._clear_link_focus()
    reader._reading_cursor = QTextCursor(last)
    reader._reading_cursor.clearSelection()
    QTest.keyClick(reader, Qt.Key_Left)
    assert reader.extraSelections()[0].cursor.selectedText() == "Last"


def test_reading_link_focus_joins_bold_fragments_and_clears_on_new_page(link_reader, qapp):
    view = link_reader("Lead [A **bold** link](https://example.com/one) and [Other](https://example.com/two)")
    reader = view.browser
    QTest.keyClick(reader, Qt.Key_Right)
    assert reader.extraSelections()[0].cursor.selectedText() == "A bold link"
    qapp.processEvents()
    assert reader.extraSelections()[0].cursor.selectedText() == "A bold link"
    QTest.keyClick(reader, Qt.Key_Right)
    assert reader.extraSelections()[0].cursor.selectedText() == "Other"
    view.set_markdown("A new page without links")
    qapp.processEvents()
    activated = []
    view.linkActivated.connect(activated.append)
    QTest.keyClick(reader, Qt.Key_Right)
    QTest.keyClick(reader, Qt.Key_Return)
    assert not activated
    assert not reader.extraSelections()
    assert not reader.vi_rail_rect().isEmpty()


def test_reading_view_arrows_reveal_navigation_cursor_without_vi(qtbot, qapp) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.resize(420, 240)
    view.set_markdown("\n\n".join(f"Paragraph {index}" for index in range(20)))
    view.set_vi_enabled(False)
    view.show()
    view.focus_reader()
    qapp.processEvents()

    initial_position = view.browser._reading_cursor.position()
    assert view.browser.vi_rail_rect().isEmpty()

    QTest.keyClick(view.browser, Qt.Key_Down)

    assert view.browser._reading_cursor.position() > initial_position
    assert not view.browser.vi_rail_rect().isEmpty()

    down_position = view.browser._reading_cursor.position()
    QTest.keyClick(view.browser, Qt.Key_Up)
    assert view.browser._reading_cursor.position() < down_position


def test_reading_view_arrows_cross_horizontal_rule_in_both_directions(
    qtbot, qapp
) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.resize(420, 240)
    view.set_markdown("Before the rule\n\n---\n\nAfter the rule")
    view.set_vi_enabled(False)
    view.show()
    view.focus_reader()
    qapp.processEvents()
    before_cursor = view._cursor_for_source_anchor("sp-source-1")
    assert before_cursor is not None
    view.browser._reading_cursor = before_cursor

    assert "Before the rule" in view.browser._reading_cursor.block().text()
    QTest.keyClick(view.browser, Qt.Key_Down)
    after_position = view.browser._reading_cursor.position()
    assert "After the rule" in view.browser._reading_cursor.block().text()

    QTest.keyClick(view.browser, Qt.Key_Up)

    assert view.browser._reading_cursor.position() < after_position
    assert "Before the rule" in view.browser._reading_cursor.block().text()


def test_reading_view_vi_slash_opens_and_focuses_search(qtbot, qapp) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.set_markdown("Alpha\n\nBeta")
    view.set_vi_enabled(True)
    view.show()
    view.focus_reader()
    qapp.processEvents()

    assert view.find_bar.isHidden()
    QTest.keyClick(view.browser, Qt.Key_Slash)
    qapp.processEvents()

    assert not view.find_bar.isHidden()
    assert view.find_query.hasFocus()


def test_reading_vi_cursor_crosses_a_tall_image_smoothly(
    qtbot, qapp, tmp_path: Path
) -> None:
    image_path = tmp_path / "tall.png"
    image = QImage(493, 364, QImage.Format_RGB32)
    image.fill(QColor("#4488aa"))
    assert image.save(str(image_path))

    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.resize(420, 220)
    view.set_markdown(
        "Before\n\n![image](tall.png)\n\nAfter",
        base_directory=tmp_path,
    )
    view.set_vi_enabled(True)
    view.show()
    qapp.processEvents()
    qapp.processEvents()
    QTest.qWait(view.ZOOM_DEBOUNCE_MS + 30)
    assert view.browser.horizontalScrollBar().maximum() == 0

    QTest.keyClick(view.browser, Qt.Key_J)
    assert "\ufffc" in view.browser._reading_cursor.block().text()
    QTest.keyClick(view.browser, Qt.Key_J)
    QTest.qWait(240)
    assert "After" in view.browser._reading_cursor.block().text()
    assert view.browser.verticalScrollBar().value() > 0


def test_reading_view_handles_macos_vi_page_chord_with_image(
    qtbot, qapp, tmp_path: Path, monkeypatch
) -> None:
    import sp.app.ui.keyboard_shortcuts as keyboard_shortcuts

    monkeypatch.setattr(keyboard_shortcuts.platform, "system", lambda: "Darwin")
    image_path = tmp_path / "tall.png"
    image = QImage(493, 364, QImage.Format_RGB32)
    image.fill(QColor("#4488aa"))
    assert image.save(str(image_path))

    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.resize(420, 220)
    view.set_markdown(
        "Before\n\n![image](tall.png)\n\nAfter\n\n" + "More text\n\n" * 20,
        base_directory=tmp_path,
    )
    view.set_vi_enabled(True)
    view.show()
    view.focus_reader()
    qapp.processEvents()
    start = view.browser.verticalScrollBar().value()

    view.browser.keyPressEvent(
        QKeyEvent(
            QEvent.KeyPress,
            Qt.Key_J,
            Qt.MetaModifier | Qt.ShiftModifier,
            "J",
        )
    )
    QTest.qWait(160)

    assert view.browser.verticalScrollBar().value() > start


@pytest.mark.parametrize("requested_width", [None, 180, 500])
def test_reading_images_reflow_with_the_content_column(
    qtbot, qapp, tmp_path: Path, requested_width
) -> None:
    image_path = tmp_path / "responsive.svg"
    image_path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="600" '
        'viewBox="0 0 1200 600"><rect width="1200" height="600" '
        'fill="#4488aa"/></svg>',
        encoding="utf-8",
    )
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.resize(420, 300)
    view.show()
    sizing = f"{{width={requested_width}}}" if requested_width else ""
    view.set_markdown(
        f"Before\n\n![diagram](responsive.svg){sizing}\n\nAfter",
        base_directory=tmp_path,
    )
    qapp.processEvents()
    qapp.processEvents()

    def image_dimensions() -> tuple[float, float]:
        block = view.browser.document().begin()
        while block.isValid():
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                if fragment.isValid() and fragment.charFormat().isImageFormat():
                    image_format = fragment.charFormat().toImageFormat()
                    return image_format.width(), image_format.height()
                iterator += 1
            block = block.next()
        raise AssertionError("Rendered image was not found")

    narrow_width, narrow_height = image_dimensions()
    assert narrow_width == pytest.approx(
        min(requested_width or 1200, view.browser.viewport().width() - 80 - READING_CURSOR_GUTTER)
    )
    assert narrow_height == pytest.approx(narrow_width / 2)

    view.resize(700, 300)
    QTest.qWait(view.ZOOM_DEBOUNCE_MS + 30)
    qapp.processEvents()
    wide_width, wide_height = image_dimensions()
    assert wide_width >= narrow_width
    assert wide_width == pytest.approx(
        min(requested_width or 1200, view.browser.viewport().width() - 80 - READING_CURSOR_GUTTER)
    )
    assert wide_height == pytest.approx(wide_width / 2)


def test_reading_view_defaults_white_and_can_persist_theme_colors(
    qtbot, monkeypatch
) -> None:
    import sp.app.ui.markdown_preview as preview_module

    state = {"enabled": False}
    monkeypatch.setattr(preview_module.config, "load_reading_view_background",
                        lambda: "theme" if state["enabled"] else "white")
    monkeypatch.setattr(preview_module.config, "save_reading_view_background", lambda value: None)
    values = {
        "markdown_preview.paper_bg": "#fdfaf2",
        "markdown_preview.text": "#201a16",
        "markdown_preview.table_header_bg": "#ddd2bf",
    }
    monkeypatch.setattr(
        preview_module.config,
        "load_reading_view_use_theme_colors",
        lambda: state["enabled"],
    )
    monkeypatch.setattr(
        preview_module.config,
        "save_reading_view_use_theme_colors",
        lambda enabled: state.__setitem__("enabled", enabled),
    )
    monkeypatch.setattr(
        preview_module,
        "theme_value",
        lambda path, default=None: values.get(path, default),
    )
    view = MarkdownReadingView()
    qtbot.addWidget(view)

    assert not view.theme_toggle.isChecked()
    assert "background: #ffffff" in view._css
    assert "background: #fdfaf2" not in view._css

    view.theme_toggle.click()

    assert state["enabled"] is True
    assert view.theme_toggle.isChecked()
    assert "background: #fdfaf2" in view._css
    assert "font-size: 22.80pt" in view._css
    assert "border: 2px solid" in view._css
    assert "background: #ddd2bf" in view._css
    assert "margin-top: 0.2em" in view._css
    assert "table.reading-rule" in view._css

    restored = MarkdownReadingView()
    qtbot.addWidget(restored)
    assert restored.theme_toggle.isChecked()
    assert "background: #fdfaf2" in restored._css


def test_reading_view_theme_mode_uses_live_palette_when_preview_is_stock(
    qtbot, monkeypatch
) -> None:
    import sp.app.ui.markdown_preview as preview_module
    monkeypatch.setattr(preview_module.config, "load_reading_view_background", lambda: "white")
    monkeypatch.setattr(preview_module.config, "save_reading_view_background", lambda value: None)

    monkeypatch.setattr(
        preview_module.config,
        "load_reading_view_use_theme_colors",
        lambda: False,
    )
    monkeypatch.setattr(
        preview_module.config,
        "save_reading_view_use_theme_colors",
        lambda _enabled: None,
    )
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    dark = QPalette(view.palette())
    dark.setColor(QPalette.Base, QColor("#101826"))
    dark.setColor(QPalette.Text, QColor("#e8edf5"))
    dark.setColor(QPalette.AlternateBase, QColor("#172235"))
    dark.setColor(QPalette.Mid, QColor("#52627a"))
    dark.setColor(QPalette.Link, QColor("#77b7ff"))
    view.setPalette(dark)

    view.theme_toggle.click()

    assert "background: #101826" in view._css
    assert "color: #e8edf5" in view._css
    assert "background: #172235" in view._css


@pytest.mark.parametrize("custom_preview", [False, True])
def test_dark_reading_table_grid_is_visible_in_rendered_cells(
    qtbot, monkeypatch, custom_preview
) -> None:
    import sp.app.ui.markdown_preview as preview_module

    values = {
        "markdown_preview.paper_bg": "#081c19",
        "markdown_preview.text": "#d4f5ef",
        "markdown_preview.border": "#102821",
        "markdown_preview.table_header_bg": "#102c26",
    } if custom_preview else {}
    monkeypatch.setattr(
        preview_module, "theme_value", lambda path, default=None: values.get(path, default)
    )
    monkeypatch.setattr(
        preview_module.config, "load_reading_view_use_theme_colors", lambda: True
    )
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    palette = QPalette(view.palette())
    for role, color in (
        (QPalette.Base, "#081c19"),
        (QPalette.Text, "#d4f5ef"),
        (QPalette.Mid, "#102821"),
        (QPalette.AlternateBase, "#102c26"),
    ):
        palette.setColor(role, QColor(color))
    view.setPalette(palette)
    view._apply_palette()
    view.set_markdown("| Name | Status |\n| --- | --- |\n| Alpha | Ready |")
    table = next(iter(view.browser.document().rootFrame().childFrames()))
    for row in range(2):
        cell = table.cellAt(row, 0).format().toTableCellFormat()
        assert cell.topBorder() == 1
        assert cell.topBorderBrush().color().lightness() > 100
    assert table.format().border() == 2


def test_host_reading_palette_overrides_global_preview_and_refreshes_lists(qtbot, monkeypatch):
    import sp.app.ui.markdown_preview as preview_module

    values = {
        "markdown_preview.paper_bg": "#00251f",
        "markdown_preview.text": "#caffef",
        "markdown_editor.syntax.bold": "#cadd21",
    }
    monkeypatch.setattr(
        preview_module, "theme_value", lambda path, default=None: values.get(path, default)
    )
    monkeypatch.setattr(
        preview_module.config, "load_reading_view_background", lambda: "theme"
    )
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.set_markdown("Paragraph\n\n* **canStart()** is the gatekeeper\n* start() is the worker")
    palette = QPalette(view.palette())
    palette.setColor(QPalette.Base, QColor("#320a18"))
    palette.setColor(QPalette.Text, QColor("#f4f7fb"))
    view.set_theme_palette(palette)
    assert "background: #320a18" in view.last_html
    assert "background: #00251f" not in view.last_html
    block = view.browser.document().begin()
    list_blocks = 0
    while block.isValid():
        if block.textList():
            list_blocks += 1
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                if fragment.text().strip("\u200b "):
                    expected = "#cadd21" if fragment.charFormat().fontWeight() >= 600 else "#f4f7fb"
                    assert fragment.charFormat().foreground().color() == QColor(expected)
                iterator += 1
        block = block.next()
    assert list_blocks == 2
    # White-paper mode still works with a folder-specific palette.
    view._apply_theme_mode(False)
    assert "background: #ffffff" in view.last_html


def test_reading_view_materializes_checkbox_glyphs(qtbot) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.set_markdown("[ ] Open item\n[x] Completed item")

    rendered = view.browser.toPlainText()
    assert "☐ Open item" in rendered
    assert "☑ Completed item" in rendered


def test_reading_view_zoom_scales_all_document_typography(qtbot, qapp) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.resize(640, 480)
    view.show()
    view.set_markdown(
        "# Heading\n\nParagraph\n\n| Column |\n| --- |\n| Cell |\n\n`Code`"
    )

    def sizes() -> dict[str, float]:
        wanted = {"Heading", "Paragraph", "Column", "Cell", "Code"}
        result: dict[str, float] = {}
        block = view.browser.document().begin()
        while block.isValid():
            text = block.text().replace("\u200b", "").strip()
            if text in wanted:
                result[text] = block.charFormat().fontPointSize()
            block = block.next()
        return result

    before = sizes()
    assert before["Column"] == pytest.approx(before["Paragraph"])
    assert before["Cell"] == pytest.approx(before["Paragraph"])
    assert before["Code"] == pytest.approx(before["Paragraph"])
    view.zoom_in(2)
    QTest.qWait(view.ZOOM_DEBOUNCE_MS + 30)
    qapp.processEvents()
    after = sizes()

    assert before.keys() == after.keys()
    for label in before:
        assert after[label] > before[label]
        assert after[label] / before[label] == pytest.approx(1.21, rel=0.03)


def test_reading_view_zoom_debounces_expensive_renders(
    qtbot, qapp, monkeypatch
) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.resize(640, 480)
    view.set_markdown("# Heading\n\nParagraph")
    view.show()
    qapp.processEvents()
    original_set_markdown = view.set_markdown
    renders: list[int] = []

    def record_render(*args, **kwargs):
        renders.append(view._zoom_steps)
        return original_set_markdown(*args, **kwargs)

    monkeypatch.setattr(view, "set_markdown", record_render)
    view.zoom_in()
    view.zoom_in()
    view.zoom_in()

    assert renders == []
    QTest.qWait(view.ZOOM_DEBOUNCE_MS + 30)
    qapp.processEvents()
    assert renders == [3]


def test_shared_zoom_batches_editor_and_reader_work_and_preserves_position(qtbot, qapp, monkeypatch):
    from sp.app.ui.markdown_editor import MarkdownEditor

    editor = MarkdownEditor()
    view = MarkdownReadingView()
    qtbot.addWidget(editor)
    qtbot.addWidget(view)
    editor.set_font_point_size(12)
    editor.set_markdown("\n\n".join(f"Paragraph {index}" for index in range(80)))
    view.resize(640, 400)
    view.show()
    view.match_editor_layout(editor)
    view.set_markdown(editor.to_markdown(), source_line=41, anchor_global_y=120)
    QTest.qWait(30)
    initial_line, initial_y = view.reading_view_position()
    applied, layouts = [], []
    load = view._load_reader_document

    def record_load():
        layouts.append(view.browser.document().isLayoutEnabled())
        load()

    def apply_zoom(delta):
        applied.append(delta)
        editor.set_font_point_size(editor.font().pointSize() + delta)
        view.refresh_editor_layout(editor)

    monkeypatch.setattr(view, "_load_reader_document", record_load)
    for delta in (1, 1, 1, -1, 1, 1):
        view.defer_editor_zoom(delta, apply_zoom)
    assert applied == []
    assert layouts == []
    QTest.qWait(90)
    assert applied == [4]
    assert layouts == [False]
    assert view.browser.document().isLayoutEnabled()
    assert view._base_font_point_size == editor.font().pointSizeF() == 16
    qapp.processEvents()
    qapp.processEvents()
    line, screen_y = view.reading_view_position()
    assert line == initial_line
    assert abs(screen_y - initial_y) <= 2
    view.defer_editor_zoom(1, apply_zoom)
    view.flush_editor_zoom()
    QTest.qWait(90)
    assert applied == [4, 1]


def test_shared_zoom_reversal_at_limit_retains_each_wheel_step(qtbot):
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    applied = []
    for delta in (1, 1, -1):
        view.defer_editor_zoom(delta, applied.append, current=24, minimum=6, maximum=24)
    view.flush_editor_zoom()
    assert applied == [-1]


def test_folder_markdown_ctrl_space_toggles_reading_view(
    qtbot, qapp, tmp_path: Path
) -> None:
    page = tmp_path / "keyboard.md"
    page.write_text(TABLE_MARKDOWN, encoding="utf-8")
    tab = Tab(page, read_text(page), markdown=True, root=tmp_path)
    qtbot.addWidget(tab)
    tab.resize(640, 480)
    tab.show()
    tab.editor.setFocus()
    qapp.processEvents()

    QTest.keyClick(tab.editor, Qt.Key_Space, Qt.ControlModifier)
    assert tab.reading_view_enabled
    QTest.keyClick(tab.reading_view.browser, Qt.Key_Space, Qt.ControlModifier)
    assert not tab.reading_view_enabled


def test_stillpoint_reading_view_action_renders_unsaved_buffer_and_restores_cursor(
    main_window, qtbot, qapp, monkeypatch, tmp_path: Path
) -> None:
    main_window.vault_root = str(tmp_path)
    main_window.current_path = "/report.md"
    main_window.editor.set_markdown(TABLE_MARKDOWN)
    cursor = main_window.editor.textCursor()
    cursor.setPosition(4)
    main_window.editor.setTextCursor(cursor)
    initial_reading_zoom = main_window.reading_view._zoom_steps
    initial_editor_size = main_window.font_size
    main_window._adjust_markdown_font_size(1)
    assert main_window.reading_view._zoom_steps == initial_reading_zoom
    main_window._adjust_markdown_font_size(-1)
    assert main_window.font_size == initial_editor_size
    assert main_window._action_reading_view.text() == "Reading View"
    assert main_window._action_reading_view.toolTip().startswith(
        "Switch to reading mode"
    )
    assert not main_window._action_reading_view.icon().isNull()
    read_icon_key = main_window._action_reading_view.icon().cacheKey()

    main_window._action_reading_view.trigger()

    assert QKeySequence("Ctrl+Space") in {
        shortcut.key() for shortcut in main_window._reading_view_shortcuts
    }
    assert main_window._action_reading_view not in main_window.toolbar.actions()
    assert (
        main_window._reading_mode_button.defaultAction()
        is main_window._action_reading_view
    )
    main_window._update_main_cursor_status()
    qapp.processEvents()
    assert main_window._reading_mode_button.isVisible()
    assert main_window._reading_mode_button.mapTo(
        main_window._editor_status, QPoint()
    ).x() < main_window._cursor_status_label.mapTo(
        main_window._editor_status, QPoint()
    ).x()
    assert main_window.reading_view.header.isHidden()
    assert main_window._reading_view_enabled
    assert main_window._action_reading_view.text() == "Edit View"
    assert main_window._action_reading_view.toolTip().startswith("Switch to edit mode")
    assert main_window._action_reading_view.icon().cacheKey() != read_icon_key
    edit_icon_key = main_window._action_reading_view.icon().cacheKey()
    assert main_window._editor_view_stack.currentWidget() is main_window.reading_view
    assert "<table>" in main_window.reading_view.last_html
    editor_size_in_reading_view = main_window.font_size
    main_window._adjust_reading_view_zoom(1)
    assert main_window.font_size == editor_size_in_reading_view
    QTest.qWait(90)
    assert main_window.font_size == editor_size_in_reading_view + 1
    assert main_window.reading_view._base_font_point_size == main_window.font_size
    assert main_window.reading_view._zoom_steps == 0
    main_window._adjust_reading_view_zoom(-1)

    main_window._action_reading_view.trigger()

    assert not main_window._reading_view_enabled
    assert main_window._action_reading_view.text() == "Reading View"
    assert main_window._action_reading_view.icon().cacheKey() != edit_icon_key
    assert main_window._editor_view_stack.currentWidget() is main_window.editor
    assert main_window.editor.textCursor().position() == 4

    main_window._action_reading_view.trigger()
    main_window.current_path = None
    main_window.editor.document().setModified(False)
    main_window._dirty_flag = False
    main_window._open_file("/PageB/PageB.md", force=True)
    qapp.processEvents()

    assert "PageB" in main_window.reading_view.browser.toPlainText()
    main_window._action_reading_view.trigger()
    assert main_window.current_path == "/PageB/PageB.md"

    linked = tmp_path / "linked.md"
    linked.write_text("# Linked", encoding="utf-8")
    opened: list[str] = []
    monkeypatch.setattr(main_window, "_open_file", opened.append)
    main_window._open_reading_view_link(QUrl.fromLocalFile(str(linked)).toString())
    assert opened == ["/linked.md"]


def test_folder_window_reading_action_tracks_active_markdown_tab(
    qapp, monkeypatch, tmp_path: Path
) -> None:
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    page = root / "report.md"
    page.write_text(TABLE_MARKDOWN, encoding="utf-8")
    window = Window(root)
    try:
        window.open_file(page, pinned=True)
        qapp.processEvents()

        assert window.reading_view_action.isEnabled()
        assert window.active_tab().editor._primary_wheel_zoom_filters
        assert window.active_tab().reading_view.browser._primary_wheel_zoom_filters
        assert QKeySequence("Ctrl+Space") in {
            shortcut.key() for shortcut in window.active_tab().reading_view_shortcuts
        }
        initial_editor_zoom = window.editor_zoom_steps
        window._zoom_active_view(1)
        assert window.editor_zoom_steps == initial_editor_zoom + 1
        assert window.active_tab().reading_view._zoom_steps == 0
        window.reading_view_action.trigger()

        assert window.active_tab().reading_view_enabled
        assert window.reading_view_action.isChecked()
        assert "Alpha" in window.active_tab().reading_view.browser.toPlainText()
        editor_zoom_in_reading_view = window.editor_zoom_steps
        window._zoom_active_view(1)
        assert window.editor_zoom_steps == editor_zoom_in_reading_view
        QTest.qWait(90)
        assert window.editor_zoom_steps == editor_zoom_in_reading_view + 1
        tab = window.active_tab()
        assert tab.reading_view._zoom_steps == 0
        assert tab.reading_view._base_font_point_size == tab.editor.font().pointSizeF()
        window._zoom_active_view(1)
        window.active_tab().reading_view.edit_button.click()
        assert not window.reading_view_action.isChecked()
        assert window.editor_zoom_steps == editor_zoom_in_reading_view + 2
    finally:
        window.close()


@pytest.mark.parametrize("indent", ["  ", "    ", "\t"])
@pytest.mark.parametrize("loose", [False, True])
def test_reading_view_preserves_nested_bullets(qtbot, indent, loose) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    gap = "\n\n" if loose else "\n"
    view.set_markdown(gap.join([
        "* **Review context**",
        indent + "* Fetch each review's data",
        indent * 2 + "* Add `fetchData()`",
        "* Queueable work",
        indent + "* Use `localWork()`",
    ]))
    items = []
    block = view.browser.document().begin()
    while block.isValid():
        if block.textList():
            items.append((block.text().replace("\u200b", ""),
                          block.textList().format().indent()))
        block = block.next()
    assert [depth for _, depth in items] == [1, 2, 3, 1, 2]
    assert [label for label, _ in items] == [
        "Review context", "Fetch each review's data", "Add fetchData()",
        "Queueable work", "Use localWork()",
    ]
    assert view.browser.document().find("Review context").charFormat().fontWeight() >= 700


def test_reading_view_bold_accepts_space_before_closing_markers(qtbot) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.set_markdown(
        "* **No dependencies causing loops... **\n"
        "  * Mitigated with runLast"
    )
    assert "**" not in view.browser.toPlainText()
    cursor = view.browser.document().find("No dependencies causing loops...")
    assert cursor.charFormat().fontWeight() >= 700
    child = view.browser.document().find("Mitigated with runLast")
    assert child.block().textList().format().indent() == 2


@pytest.mark.parametrize("indent", ["  ", "\t"])
def test_reading_view_keeps_tabbed_prose_indentation(qtbot, indent) -> None:
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    view.set_markdown(
        "Runs on create.\n"
        + indent + "if `initial`:\n"
        + indent * 2 + "**Evaluate decisions**\n"
        + indent + "else:\n"
        + indent * 2 + "Load records"
    )
    width = len(indent.expandtabs(4))
    rendered = view.browser.toPlainText()
    assert "\n" + " " * width + "if initial:" in rendered
    assert "\n" + " " * (width * 2) + "Evaluate decisions" in rendered
    assert view.browser.document().find("Evaluate decisions").charFormat().fontWeight() >= 700
    assert "<pre>" not in view.last_html


def test_reader_indexes_source_anchors_once_per_revision(monkeypatch, qtbot):
    import sp.markdown_html as html
    from sp.app.ui import markdown_preview as preview

    calls = []
    scan = html.source_block_lines

    def count_scan(markdown):
        calls.append(markdown)
        return scan(markdown)

    monkeypatch.setattr(html, "source_block_lines", count_scan)
    monkeypatch.setattr(preview, "source_block_lines", count_scan)
    reader = preview.MarkdownReadingView()
    qtbot.addWidget(reader)
    first = "\n\n".join(f"```text\nblock {i}\n```" for i in range(12))
    second = "# Heading\n\n" + first
    for document in (first, second):
        reader.set_markdown(document)
        assert len(reader._copy_buttons) == 12
        assert reader.source_block_line(2) >= 1
        reader.scroll_to_source_line(5)
    assert calls == [first, second]
