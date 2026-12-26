import pytest
from PySide6.QtCore import QPoint, QRect, QSize, QTimer, Qt
from PySide6.QtGui import QTextTable
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QSizeGrip

from sp.app import config
from sp.app.ui.map_panel import MapPanel, _map_popup_position
from sp.app.ui.save_changes_dialog import TaskSaveChangesDialog


@pytest.fixture(autouse=True)
def dismiss_unanswered_node_prompt(qapp):
    timer = QTimer()

    def dismiss():
        box = QApplication.activeModalWidget()
        if isinstance(box, TaskSaveChangesDialog):
            box.done(QMessageBox.Discard)

    timer.timeout.connect(dismiss)
    timer.start(3000)
    yield
    timer.stop()


@pytest.fixture
def panel(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    monkeypatch.setattr(config, "load_vi_mode_enabled", lambda: False)
    widget = MapPanel()
    widget.set_window_mode_control(visible=True)
    widget.resize(1000, 700)
    qtbot.addWidget(widget)
    widget.set_content("/Page.md", "# Root\n\n## Details\n\n| Name | Value |\n| --- | --- |\n| A | 42 |\n\n### Child\nKeep child content.\n")
    node = next(node for node in widget._collect_nodes(widget._latest_root) if node.label == "Details")
    widget._set_selected_node(node)
    return widget


def has_table(frame):
    return isinstance(frame, QTextTable) or any(has_table(child) for child in frame.childFrames())


def test_body_popup_vi_escape_keeps_position_then_moves_to_column_zero(panel, monkeypatch):
    from PySide6.QtGui import QTextCursor
    monkeypatch.setattr(config, "load_vi_mode_enabled", lambda: True)
    panel._edit_selected_body()
    popup = panel._body_editor
    popup.set_reading_view(False)
    popup.editor.setPlainText("Some content here")
    popup.editor._vi_pending_activation = False
    popup.editor._enter_vi_navigation_mode()
    cursor = popup.editor.textCursor()
    cursor.setPosition(5)
    popup.editor.setTextCursor(cursor)
    QTest.keyClick(popup.editor, Qt.Key_I)
    QTest.keyClicks(popup.editor, "new ")
    position = popup.editor.textCursor().position()
    QTest.keyClick(popup.editor, Qt.Key_Escape)
    assert not popup.editor._vi_insert_mode
    assert popup.editor.textCursor().position() == position
    QTest.keyClick(popup.editor, Qt.Key_Escape)
    assert popup.editor.textCursor().positionInBlock() == 0
    assert panel._body_editor is popup
    monkeypatch.setattr(TaskSaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    popup.reject()


def test_enter_opens_rendered_table_and_second_enter_edits(panel):
    original = panel._current_markdown
    QTest.keyClick(panel.preview_label, Qt.Key_Return)
    tooltip = panel._content_tooltip
    QTest.qWait(20)
    assert tooltip.isVisible()
    assert has_table(tooltip._editor.document().rootFrame())
    assert panel._body_editor is None
    assert panel._current_markdown == original
    QTest.keyClick(tooltip._editor, Qt.Key_Return)
    popup = panel._body_editor
    assert popup is not None and popup.isVisible()
    assert not tooltip.isVisible()
    assert "| A | 42 |" in popup.editor.to_markdown()
    assert "Child" not in popup.editor.to_markdown()


def test_plain_node_click_opens_reader_without_activating_main_editor(panel):
    activations = []
    panel.headingActivated.connect(lambda *args: activations.append(args))
    node = panel._selected_node()
    x, y, width, height = panel._node_hitboxes[node.node_id]
    ox, oy = panel._preview_pixmap_offset()
    point = QPoint(round(ox + (x + width / 2) * panel._zoom_factor),
                   round(oy + (y + height / 2) * panel._zoom_factor))
    QTest.mouseClick(panel.preview_label, Qt.LeftButton, pos=point)
    assert panel._content_tooltip.isVisible()
    assert activations == []
    assert panel._body_editor is None


def test_double_click_reading_popup_enters_edit_mode(panel):
    panel._show_selected_node_note_popup()
    browser = panel._content_tooltip._editor
    QTest.mouseDClick(browser.viewport(), Qt.LeftButton, pos=QPoint(30, 30))
    assert panel._body_editor is not None
    assert panel._body_editor.editor.isVisible()


def test_edit_popup_keeps_rendered_heading_read_only(panel):
    panel._show_selected_node_note_popup()
    reader = panel._content_tooltip._editor
    heading_format = reader.document().begin().begin().fragment().charFormat()
    QTest.keyClick(reader, Qt.Key_Return)
    popup = panel._body_editor
    heading = popup.heading_view.browser
    edit_format = heading.document().begin().begin().fragment().charFormat()

    assert heading.toPlainText().replace("\u200b", "") == "Details"
    assert heading.isReadOnly()
    assert heading.textInteractionFlags() == Qt.NoTextInteraction
    assert "read-only" in popup.heading_view.toolTip()
    assert edit_format.fontPointSize() == heading_format.fontPointSize()
    assert edit_format.fontWeight() == heading_format.fontWeight()
    assert edit_format.foreground().color() != heading_format.foreground().color()
    assert "Details" not in popup.editor.toPlainText()

    popup.set_reading_view(True)
    assert popup.reading_view.browser.document().begin().text().replace("\u200b", "") == "Details"
    popup.set_reading_view(False)
    assert popup.heading_view.isVisible()
    popup.editor.setPlainText("Changed body")
    QTest.keyClick(popup.editor, Qt.Key_Return, Qt.ControlModifier)
    assert panel._current_markdown.count("## Details") == 1
    assert "Changed body" in panel._current_markdown


def test_reader_to_edit_reuses_heading_without_building_draft_reader(panel, monkeypatch):
    panel._show_selected_node_note_popup()
    renders = []
    reader = panel._content_tooltip.reading_view
    original_render = reader.set_markdown
    monkeypatch.setattr(reader, "set_markdown", lambda *args, **kwargs: renders.append(args))
    QTest.keyClick(reader.browser, Qt.Key_Return)
    popup = panel._body_editor

    assert renders == []
    assert popup._reading_view is None
    assert popup.editor._post_load_paint_guard_until == 0
    document = popup.heading_view.browser.document()
    popup.apply_font_sizes(popup._read_font_size, popup._edit_font_size)
    assert popup.heading_view.browser.document() is document
    assert popup._reading_view is None

    monkeypatch.setattr(reader, "set_markdown", original_render)
    popup.editor.setPlainText("Uncommitted draft")
    QTest.keyClick(popup.editor, Qt.Key_Space, Qt.ControlModifier)
    assert popup._reading_view is not None
    assert "Uncommitted draft" in popup.reading_view.browser.toPlainText()
    QTest.keyClick(popup.reading_view.browser, Qt.Key_Return)
    assert popup.editor.toPlainText() == "Uncommitted draft"
    assert popup.heading_view.browser.document() is document
    monkeypatch.setattr(TaskSaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    popup.reject()


@pytest.mark.parametrize("modifier", [Qt.ControlModifier, Qt.MetaModifier])
def test_ctrl_cmd_space_toggles_reading_editing_without_losing_draft(panel, modifier):
    panel._show_selected_node_note_popup()
    QTest.keyClick(panel._content_tooltip._editor, Qt.Key_Space, modifier)
    popup = panel._body_editor
    assert popup is not None
    draft = "Draft words\n\n| Name | Value |\n| --- | --- |\n| B | 99 |\n"
    popup.editor.set_markdown(draft)
    before = popup.editor.to_markdown()
    original = panel._current_markdown
    QTest.keyClick(popup.editor, Qt.Key_Space, modifier)
    QTest.qWait(20)
    assert popup._reading_view_enabled
    assert has_table(popup.reading_view.browser.document().rootFrame())
    assert "Draft words" in popup.reading_view.browser.toPlainText()
    QTest.keyClick(popup.reading_view.browser, Qt.Key_Space, modifier)
    assert not popup._reading_view_enabled
    assert popup.editor.to_markdown() == before
    assert panel._current_markdown == original
    QTest.keyClick(popup.editor, Qt.Key_Return, Qt.ControlModifier)
    assert panel._body_editor is None
    assert "Draft words" in panel._current_markdown
    assert "Keep child content." in panel._current_markdown


@pytest.mark.parametrize("trigger", ["enter", "double_click"])
def test_draft_reading_view_can_return_to_editing(panel, trigger):
    panel._edit_selected_body()
    popup = panel._body_editor
    popup.set_reading_view(True)
    if trigger == "enter":
        QTest.keyClick(popup.reading_view.browser, Qt.Key_Return)
    else:
        QTest.mouseDClick(popup.reading_view.browser.viewport(), Qt.LeftButton, pos=QPoint(30, 30))
    assert not popup._reading_view_enabled
    assert popup.editor.isVisible()


@pytest.mark.parametrize("reading", [False, True])
@pytest.mark.parametrize("key", [Qt.Key_Return, Qt.Key_Enter])
@pytest.mark.parametrize("modifier", [Qt.ControlModifier, Qt.MetaModifier])
@pytest.mark.parametrize("keypad", [Qt.NoModifier, Qt.KeypadModifier])
def test_body_popup_save_shortcut(panel, reading, key, modifier, keypad):
    panel._edit_selected_body()
    popup = panel._body_editor
    popup.editor.setPlainText("Saved with the keyboard")
    popup.set_reading_view(reading)
    target = popup.reading_view.browser if reading else popup.editor
    saves = []
    panel.headingReorderRequested.connect(lambda *args: saves.append(args))

    QTest.keyClick(target, key, modifier | keypad)

    assert panel._body_editor is None
    assert "Saved with the keyboard" in panel._current_markdown
    assert "Keep child content." in panel._current_markdown
    assert len(saves) == 1


@pytest.mark.parametrize("edit_key", [Qt.Key_I, Qt.Key_O])
def test_enter_opens_reader_then_focused_vi_navigation(panel, monkeypatch, edit_key):
    monkeypatch.setattr(config, "load_vi_mode_enabled", lambda: True)
    panel.set_content("/Page.md", "# Root\n\n## Details\nbody text\n")
    original = panel._current_markdown
    QTest.keyClick(panel.preview_label, Qt.Key_Return)
    assert panel._content_tooltip.isVisible()
    assert panel._body_editor is None
    QTest.keyClick(panel._content_tooltip._editor, Qt.Key_Return)
    popup = panel._body_editor
    assert popup.focusWidget() is popup.editor
    QApplication.processEvents()
    assert QApplication.focusWidget() is popup.editor
    assert not popup.editor._vi_insert_mode

    initial_position = popup.editor.textCursor().position()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_L)
    assert popup.editor.textCursor().position() == initial_position + 1
    assert popup.editor.toPlainText() == "body text\n"

    QTest.keyClick(QApplication.focusWidget(), edit_key)
    assert popup.editor._vi_insert_mode
    QTest.qWait(60)
    assert QApplication.focusWidget() is popup.editor
    QTest.keyClicks(QApplication.focusWidget(), "a")
    assert popup.editor.toPlainText() == ("baody text\n" if edit_key == Qt.Key_I else "body text\na\n")
    assert popup.editor._vi_insert_mode

    QTest.keyClick(popup.editor, Qt.Key_Escape)
    assert panel._body_editor is popup
    assert not popup._reading_view_enabled
    assert popup.editor._vi_mode_active
    assert not popup.editor._vi_insert_mode
    assert panel._current_markdown == original
    monkeypatch.setattr(TaskSaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    popup.reject()


@pytest.mark.parametrize("bounds", [QRect(0, 0, 1200, 800), QRect(0, 0, 480, 260)])
def test_read_and_edit_popups_fit_on_screen_and_share_border(panel, monkeypatch, bounds):
    monkeypatch.setattr("sp.app.ui.map_panel.popup_available_geometry", lambda **kwargs: bounds)
    panel._show_selected_node_note_popup()
    reader = panel._content_tooltip
    QTest.qWait(20)
    reader_size = reader.size()
    reader_position = reader.pos()
    assert bounds.contains(reader.frameGeometry())
    QTest.keyClick(reader._editor, Qt.Key_Return)
    popup = panel._body_editor
    assert popup.size() == reader_size
    assert popup.pos() == reader_position
    assert bounds.contains(popup.frameGeometry())
    assert popup.windowFlags() & Qt.FramelessWindowHint
    assert popup.layout().contentsMargins() == reader.layout().contentsMargins()
    assert popup.styleSheet() == reader.styleSheet().replace("mapContentTooltip", "mapBodyEditor")
    assert popup.font_smaller_button.isVisible()
    assert popup.font_larger_button.isVisible()


@pytest.mark.parametrize(("reader_position", "expected_position"), [
    (QPoint(120, 90), QPoint(120, 90)),
    (QPoint(450, 550), QPoint(272, 432)),
])
@pytest.mark.parametrize("modifiers", [Qt.NoModifier, Qt.ControlModifier])
def test_switching_from_reader_to_larger_editor_only_moves_it_to_fit(
    panel, monkeypatch, reader_position, expected_position, modifiers,
):
    bounds = QRect(0, 0, 900, 800)
    monkeypatch.setattr("sp.app.ui.map_panel.popup_available_geometry", lambda **kwargs: bounds)
    sizes = {"read": (400, 220), "edit": (620, 360)}
    monkeypatch.setattr(config, "load_map_popup_size", sizes.get)
    assert panel._show_selected_node_note_popup()
    reader = panel._content_tooltip
    reader.move(reader_position)

    QTest.keyClick(reader._editor, Qt.Key_Return, modifiers)

    editor = panel._body_editor
    assert editor.size() == QSize(*sizes["edit"])
    assert editor.pos() == expected_position
    assert bounds.contains(editor.frameGeometry())


@pytest.mark.parametrize(("anchor", "side"), [
    (QRect(-888, 300, 35, 30), "right"),
    (QRect(-47, 300, 35, 30), "left"),
    (QRect(-470, 52, 35, 30), "below"),
    (QRect(-470, 635, 35, 30), "above"),
])
def test_map_popup_uses_free_space_around_each_screen_edge(anchor, side):
    bounds = QRect(-900, 40, 900, 640)
    size = QSize(520, 250)
    popup = QRect(_map_popup_position(anchor, size, bounds), size)
    assert bounds.contains(popup)
    assert {
        "right": popup.left() > anchor.right(),
        "left": popup.right() < anchor.left(),
        "below": popup.top() > anchor.bottom(),
        "above": popup.bottom() < anchor.top(),
    }[side]


def test_map_popup_sizes_persist_globally_without_positions(panel, qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    bounds = QRect(0, 0, 800, 800)
    monkeypatch.setattr("sp.app.ui.map_panel.popup_available_geometry", lambda **kwargs: bounds)

    def resize_by_drag(popup, delta):
        grip = popup.findChild(QSizeGrip)
        start_size = popup.size()
        start = grip.rect().center()
        QTest.mousePress(grip, Qt.LeftButton, pos=start)
        QTest.mouseMove(grip, start + delta)
        QTest.mouseRelease(grip, Qt.LeftButton, pos=grip.rect().center())
        assert popup.size() == QSize(start_size.width() + delta.x(), start_size.height() + delta.y())

    assert panel._show_selected_node_note_popup()
    reader = panel._content_tooltip
    reader.move(60, 70)
    header = reader.header
    start = QPoint(4, 4)
    QTest.mousePress(header, Qt.LeftButton, pos=start)
    QTest.mouseMove(header, start + QPoint(20, 15))
    QTest.mouseRelease(header, Qt.LeftButton, pos=start)
    assert reader.pos() == QPoint(80, 85)
    resize_by_drag(reader, QPoint(80, 50))
    saved_reader = reader.size()

    assert panel._edit_selected_body()
    editor = panel._body_editor
    editor.move(40, 55)
    resize_by_drag(editor, QPoint(30, 25))
    saved_editor = editor.size()
    editor.reject()
    assert saved_reader != saved_editor

    reopened = MapPanel()
    qtbot.addWidget(reopened)
    reopened.set_window_mode_control(visible=True)
    reopened.set_content("/Another.md", "# Another\n\n## Different node\nBody text\n")
    reopened._set_selected_node(reopened._latest_root.children[0])
    anchor = QRect(735, 350, 48, 24)
    monkeypatch.setattr(reopened, "_node_popup_anchor", lambda _node: anchor)
    assert reopened._show_selected_node_note_popup()
    assert reopened._content_tooltip.size() == saved_reader
    assert reopened._content_tooltip.geometry().right() < anchor.left()
    reader_position = reopened._content_tooltip.pos()
    assert reopened._edit_selected_body()
    assert reopened._body_editor.size() == saved_editor
    assert reopened._body_editor.pos() == reader_position
    reopened._body_editor.reject()

    assert reopened._edit_selected_body()
    assert reopened._body_editor.geometry().right() < anchor.left()
    reopened._body_editor.reject()

    bounds.setSize(QSize(480, 260))
    anchor.moveTo(410, 215)
    assert reopened._show_selected_node_note_popup()
    assert bounds.contains(reopened._content_tooltip.frameGeometry())
    reopened._content_tooltip.hide()
    bounds.setSize(QSize(800, 800))
    anchor.moveTo(15, 100)
    assert reopened._show_selected_node_note_popup()
    assert reopened._content_tooltip.size() == saved_reader
    assert reopened._content_tooltip.geometry().left() > anchor.right()


def test_map_popup_uses_size_from_previous_geometry_preference(panel, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    monkeypatch.setattr("sp.app.ui.map_panel.popup_available_geometry", lambda **kwargs: QRect(0, 0, 800, 800))
    anchor = QRect(725, 400, 48, 24)
    monkeypatch.setattr(panel, "_node_popup_anchor", lambda _node: anchor)
    reader = panel._content_tooltip
    reader.setGeometry(30, 40, 590, 355)
    config._update_global_config({"map_read_popup_geometry": bytes(reader.saveGeometry().toBase64()).decode("ascii")})
    assert panel._show_selected_node_note_popup()
    assert reader.size() == QSize(590, 355)
    assert reader.geometry().right() < anchor.left()


def test_read_and_edit_font_buttons_persist_separate_sizes(qtbot, monkeypatch):
    state = {"map_read_font_size": 12, "map_edit_font_size": 15}
    monkeypatch.setattr(config, "_read_global_config", lambda: state)
    monkeypatch.setattr(config, "_update_global_config", state.update)
    monkeypatch.setattr(config, "load_vi_mode_enabled", lambda: False)

    def create():
        widget = MapPanel()
        widget.set_window_mode_control(visible=True)
        qtbot.addWidget(widget)
        widget.set_content("/Page.md", "# Root\n\n## Details\nBody content.\n")
        node = next(node for node in widget._collect_nodes(widget._latest_root) if node.label == "Details")
        widget._set_selected_node(node)
        return widget

    widget = create()
    widget._show_selected_node_note_popup()
    reader = widget._content_tooltip
    original = widget._current_markdown
    canvas_zoom = widget._zoom_factor
    reader.font_larger_button.click()
    assert state["map_read_font_size"] == 13
    assert state["map_edit_font_size"] == 15
    assert reader.reading_view._base_font_point_size == 13
    reader.font_smaller_button.click()
    assert state["map_read_font_size"] == 12
    widget._edit_selected_body()
    popup = widget._body_editor
    assert popup.editor.font().pointSize() == 15
    draft = popup.editor.to_markdown()
    popup.font_larger_button.click()
    assert popup.editor.font().pointSize() == 16
    assert state["map_edit_font_size"] == 16
    popup.set_reading_view(True)
    assert popup.reading_view._base_font_point_size == 12
    popup.font_larger_button.click()
    assert state["map_read_font_size"] == 13
    assert popup.reading_view._base_font_point_size == 13
    assert popup.editor.font().pointSize() == 16
    popup.set_reading_view(False)
    assert popup.editor.to_markdown() == draft
    assert widget._current_markdown == original
    assert widget._zoom_factor == canvas_zoom
    popup.reject()
    widget.close()
    restored = create()
    restored._show_selected_node_note_popup()
    assert restored._content_tooltip.reading_view._base_font_point_size == 13
    restored._edit_selected_body()
    assert restored._body_editor.editor.font().pointSize() == 16


def test_map_content_font_size_preferences_validate_and_clamp(monkeypatch):
    state = {"map_read_font_size": "invalid", "map_edit_font_size": 100}
    monkeypatch.setattr(config, "_read_global_config", lambda: state)
    monkeypatch.setattr(config, "_update_global_config", state.update)
    assert config.load_map_content_font_size("read", 12) == 12
    assert config.load_map_content_font_size("edit") == 36
    config.save_map_content_font_size("edit", -1)
    assert state["map_edit_font_size"] == 8
    with pytest.raises(ValueError):
        config.save_map_content_font_size("other", 12)


def test_hover_preview_and_clicked_preview_reuse_content_controls_and_position(panel, monkeypatch):
    node = panel._selected_node()
    panel._content_preview_enabled = True
    panel._schedule_hover_tooltip(node, panel._node_popup_anchor(node).center())
    panel._show_hover_tooltip()
    reader = panel._content_tooltip
    geometry = reader.geometry()
    html = reader.reading_view.last_html
    assert reader._close_btn.isVisible()
    assert reader._edit_hint.isVisible()
    assert reader.header.isVisible()
    assert reader.header.mode.text() == "Reading"
    assert reader.header.title.toolTip() == "Map note · Details"
    assert reader._edit_hint.y() > reader.reading_view.y()
    monkeypatch.setattr(reader, "show_markdown", lambda *args, **kwargs: pytest.fail("reopened hover preview"))
    x, y, width, height = panel._node_hitboxes[node.node_id]
    ox, oy = panel._preview_pixmap_offset()
    point = QPoint(round(ox + (x + width / 2) * panel._zoom_factor),
                   round(oy + (y + height / 2) * panel._zoom_factor))
    QTest.mouseClick(panel.preview_label, Qt.LeftButton, pos=point)
    assert panel._content_tooltip is reader
    assert reader.isVisible()
    assert reader._is_pinned
    assert reader.geometry() == geometry
    assert reader.reading_view.last_html == html
    assert panel._selected_note_popup_active


def test_popup_header_stays_compact_with_long_node_title(panel):
    panel._show_selected_node_note_popup()
    reader = panel._content_tooltip
    title = "A very long heading with enough words to exceed the popup title bar " * 3
    reader.header.title.set_title(title)
    QTest.qWait(20)
    assert reader.header.title.toolTip() == "Map note · " + title
    assert reader.header.title.text() != reader.header.title.toolTip()
    assert reader.header.height() < 60
    panel._edit_selected_body()
    popup = panel._body_editor
    assert popup.header.mode.text() == "Editing"
    assert popup.header.title.toolTip() == "Map note · Details"
    popup.set_reading_view(True)
    assert popup.header.mode.text() == "Reading"


@pytest.mark.parametrize("trigger", ["enter", "click"])
@pytest.mark.parametrize("hover_enabled", [False, True])
def test_sidebar_navigates_without_hover_or_click_popups(panel, trigger, hover_enabled):
    panel.set_window_mode_control(visible=False)
    panel._content_preview_enabled = hover_enabled
    node = panel._selected_node()
    activations = []
    panel.headingActivated.connect(lambda *args: activations.append(args))
    panel._schedule_hover_tooltip(node, panel._node_popup_anchor(node).center())
    assert not panel._tooltip_timer.isActive()
    panel._hovered_node_id = node.node_id
    panel._show_hover_tooltip()
    assert not panel._content_tooltip.isVisible()
    if trigger == "enter":
        QTest.keyClick(panel.preview_label, Qt.Key_Return)
    else:
        x, y, width, height = panel._node_hitboxes[node.node_id]
        ox, oy = panel._preview_pixmap_offset()
        point = QPoint(round(ox + (x + width / 2) * panel._zoom_factor),
                       round(oy + (y + height / 2) * panel._zoom_factor))
        QTest.mouseClick(panel.preview_label, Qt.LeftButton, pos=point)
    assert activations == [(panel._current_page_path, node.line_number)]
    assert not panel._content_tooltip.isVisible()
    assert not panel._edit_selected_body()
    assert panel._body_editor is None
    for button in (panel.note_toggle_btn, panel.note_font_smaller_btn, panel.note_font_larger_btn):
        assert not button.isVisible()


def test_returning_to_sidebar_closes_detached_popups(panel, monkeypatch):
    monkeypatch.setattr(TaskSaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    original = panel._current_markdown
    panel._show_selected_node_note_popup()
    assert panel._content_tooltip.isVisible()
    panel.set_window_mode_control(visible=False)
    assert not panel._content_tooltip.isVisible()
    panel.set_window_mode_control(visible=True)
    panel._edit_selected_body()
    panel._body_editor.editor.insertPlainText("Unsaved draft")
    panel.set_window_mode_control(visible=False)
    assert panel._body_editor is None
    assert panel._current_markdown == original


@pytest.mark.parametrize("trigger", ["enter", "click"])
def test_sidebar_click_and_enter_scroll_main_editor(main_window, monkeypatch, trigger):
    from PySide6.QtWidgets import QApplication

    monkeypatch.setattr(main_window, "_save_current_file", lambda *args, **kwargs: None)
    main_window._open_file("/PageA/PageA.md")
    QApplication.processEvents()
    main_window.editor.setPlainText("# Root\n\n## Section\nBody text\n")
    right = main_window.right_panel
    if right.map_panel is None:
        right._add_map_tab()
    panel = right.map_panel
    right.tabs.setCurrentWidget(panel)
    panel.set_content(main_window.current_path, main_window.editor.toPlainText())
    node = next(node for node in panel._collect_nodes(panel._latest_root) if node.label == "Section")
    panel._set_selected_node(node)
    panel.preview_label.setFocus()
    if trigger == "enter":
        QTest.keyClick(panel.preview_label, Qt.Key_Return)
    else:
        x, y, width, height = panel._node_hitboxes[node.node_id]
        ox, oy = panel._preview_pixmap_offset()
        point = QPoint(round(ox + (x + width / 2) * panel._zoom_factor),
                       round(oy + (y + height / 2) * panel._zoom_factor))
        QTest.mouseClick(panel.preview_label, Qt.LeftButton, pos=point)
    QTest.qWait(50)
    assert main_window.editor.textCursor().blockNumber() == 2
    assert panel.preview_label.hasFocus()
    assert not panel._content_tooltip.isVisible()
    assert panel._body_editor is None


@pytest.mark.parametrize("large_width", ["", "{width=600}"])
def test_map_images_fit_popups_without_changing_markdown(panel, qtbot, tmp_path, monkeypatch, large_width):
    from PySide6.QtGui import QImage, QTextCursor

    monkeypatch.setattr(config, "get_active_vault", lambda: str(tmp_path))
    page_dir = tmp_path / "Notes"
    page_dir.mkdir()
    image = QImage(600, 300, QImage.Format_RGB32)
    image.fill(Qt.red)
    assert image.save(str(page_dir / "image.png"))
    portrait = QImage(300, 600, QImage.Format_RGB32)
    portrait.fill(Qt.blue)
    assert portrait.save(str(page_dir / "portrait.png"))
    body = (f"![large](./image.png){large_width}\n\n"
            "![small](./image.png){width=100}\n\n![portrait](./portrait.png)\n")
    original = "# Root\n\n## Details\n\n" + body
    panel.set_content("/Notes/Page.md", original)
    panel._set_selected_node(next(node for node in panel._collect_nodes(panel._latest_root) if node.label == "Details"))

    def image_fragments(editor):
        fragments = []
        block = editor.document().begin()
        while block.isValid():
            for iterator in block:
                fragment = iterator.fragment()
                if fragment.isValid() and fragment.charFormat().isImageFormat():
                    fragments.append(fragment)
            block = block.next()
        return fragments

    def widths(editor):
        return [fragment.charFormat().toImageFormat().width() for fragment in image_fragments(editor)]

    panel._show_selected_node_note_popup()
    reader = panel._content_tooltip
    reader.resize(340, 400)
    QTest.qWait(250)
    assert len(widths(reader._editor)) == 3 and 100 < widths(reader._editor)[0] < 340
    assert widths(reader._editor)[1] == 100
    narrow = widths(reader._editor)[0]
    reader.resize(750, 260)
    QTest.qWait(250)
    assert 100 < widths(reader._editor)[0] < 400
    assert widths(reader._editor)[1] == 100
    large_format = image_fragments(reader._editor)[0].charFormat().toImageFormat()
    assert large_format.height() == pytest.approx(large_format.width() / 2)
    assert large_format.height() <= reader._editor.viewport().height()
    portrait_format = image_fragments(reader._editor)[2].charFormat().toImageFormat()
    assert portrait_format.height() <= reader._editor.viewport().height()
    assert portrait_format.height() == pytest.approx(portrait_format.width() * 2)
    short_portrait_width = portrait_format.width()
    reader.resize(750, 600)
    QTest.qWait(250)
    assert widths(reader._editor)[0] == 600
    assert widths(reader._editor)[2] > short_portrait_width
    assert narrow < 600

    assert panel._edit_selected_body()
    popup = panel._body_editor
    popup.resize(340, 400)
    editor = popup.editor
    QTest.qWait(250)
    assert len(image_fragments(editor)) == 3

    def rendered_height(index=0):
        cursor = QTextCursor(editor.document())
        cursor.setPosition(image_fragments(editor)[index].position() + 1)
        return editor.cursorRect(cursor).height()

    QTest.qWait(250)
    assert 100 < rendered_height() < 170
    popup.resize(750, 260)
    QTest.qWait(250)
    assert 50 < rendered_height() < 200
    assert rendered_height() <= editor.viewport().height()
    assert rendered_height(1) == 50
    assert rendered_height(2) <= editor.viewport().height()
    short_portrait_height = rendered_height(2)
    popup.resize(750, 600)
    QTest.qWait(250)
    assert rendered_height() == 300
    assert rendered_height(2) > short_portrait_height
    assert body.strip() in editor.to_markdown()
    popup.set_reading_view(True)
    QTest.qWait(250)
    assert widths(popup.reading_view.browser)[:2] == [600, 100]
    changes = []
    panel.headingReorderRequested.connect(lambda *args: changes.append(args))
    popup.saveRequested.emit()
    assert panel._body_editor is None
    assert panel._current_markdown == original
    assert not changes


def test_detached_map_receives_hydrated_main_editor_images(main_window, qtbot, monkeypatch):
    from pathlib import Path
    from PySide6.QtGui import QImage, QTextCursor, QTextDocument
    from PySide6.QtCore import QUrl

    monkeypatch.setattr("sp.app.ui.main_window.sys.platform", "linux")
    monkeypatch.setattr(config, "has_active_vault", lambda: True)
    monkeypatch.setattr(config, "get_active_vault", lambda: main_window.vault_root)
    monkeypatch.setattr(main_window, "_save_current_file", lambda *args, **kwargs: None)
    monkeypatch.setattr(main_window, "_apply_geometry_persistence", lambda *args: None)
    main_window._open_file("/PageA/PageA.md")
    image = QImage(600, 300, QImage.Format_RGB32)
    image.fill(Qt.red)
    assert image.save(str(Path(main_window.vault_root) / "PageA" / "image.png"))
    original = "# Root\n\n## Follow-up\nA quote 🙂\n\n![quote](./image.png){width=300}\n"
    main_window.editor.set_markdown(original)
    QTest.qWait(500)
    assert "\ufffc" in main_window.editor.toPlainText()
    assert main_window.editor.to_markdown() == original

    main_window._open_map_panel_window()
    panel = main_window._detached_map_panels[0]
    qtbot.addWidget(panel.window())
    QTest.qWait(80)
    assert panel._current_markdown == original
    node = next(node for node in panel._collect_nodes(panel._latest_root) if node.label == "Follow-up")
    panel._set_selected_node(node)
    assert panel._show_selected_node_note_popup()
    reader = panel._content_tooltip.reading_view
    QTest.qWait(150)
    assert "![quote](./image.png){width=300}" in reader.last_markdown
    assert reader._image_layout
    source = reader.browser.document().baseUrl().resolved(QUrl("./image.png"))
    rendered = reader.browser.document().resource(QTextDocument.ImageResource, source)
    assert rendered is not None

    assert panel._edit_selected_body()
    popup = panel._body_editor
    QTest.qWait(250)
    assert "\ufffc" in popup.editor.toPlainText()
    assert "![quote](./image.png){width=300}" in popup.editor.to_markdown()
    cursor = popup.editor.textCursor()
    cursor.movePosition(QTextCursor.Start)
    cursor.insertText("Updated\n")
    monkeypatch.setattr(main_window, "_editor_has_focus", lambda: False)
    popup.saveRequested.emit()
    pending = main_window._pending_map_sync_entry(main_window.current_path)
    assert pending is not None
    assert "Updated\n" in pending["content"]
    assert "![quote](./image.png){width=300}" in pending["content"]
    assert "\ufffc" not in pending["content"]
    main_window._apply_pending_editor_sync_if_needed(main_window.current_path)
    QTest.qWait(500)
    assert "\ufffc" in main_window.editor.toPlainText()
    assert "![quote](./image.png){width=300}" in main_window.editor.to_markdown()
    main_window._refresh_detached_map_panels(main_window.current_path)
    assert "![quote](./image.png){width=300}" in panel._current_markdown


@pytest.mark.parametrize("choice", [QMessageBox.Save, QMessageBox.Discard, QMessageBox.Cancel])
def test_dirty_map_editor_escape_uses_task_keyboard_confirmation(panel, choice):
    original = panel._current_markdown
    assert panel._edit_selected_body()
    popup = panel._body_editor
    assert not popup.is_dirty()
    assert popup.header.mode.text() == "Editing"
    initial = popup.editor.to_markdown()
    popup.editor.setPlainText("Updated node\n")
    assert popup.is_dirty()
    assert "Unsaved" in popup.header.mode.text()
    popup.set_reading_view(True)
    assert popup.header.mode.text() == "Reading · Unsaved"
    popup.set_reading_view(False)
    popup.editor.setPlainText(initial)
    assert not popup.is_dirty()
    assert popup.header.mode.text() == "Editing"
    popup.editor.setPlainText("Updated node")

    errors = []

    def choose():
        box = QApplication.activeModalWidget()
        try:
            assert isinstance(box, TaskSaveChangesDialog)
            QTest.qWait(20)
            assert box.windowTitle() == "Unsaved node edits"
            save = box.button(QMessageBox.Save)
            forget = box.button(QMessageBox.Discard)
            assert save.text() == "Save changes"
            assert forget.text() == "Forget changes"
            assert save.hasFocus()
            if choice == QMessageBox.Discard:
                QTest.keyClick(save, Qt.Key_Tab)
                assert forget.hasFocus()
                QTest.keyClick(forget, Qt.Key_Return)
            elif choice == QMessageBox.Cancel:
                QTest.keyClick(save, Qt.Key_Escape)
            else:
                QTest.keyClick(save, Qt.Key_Return)
        except BaseException as exc:
            errors.append(exc)
            if box:
                box.done(QMessageBox.Cancel)

    QTimer.singleShot(0, choose)
    QTest.keyClick(popup.editor, Qt.Key_Escape)
    assert not errors
    if choice == QMessageBox.Cancel:
        QTest.qWait(50)
        assert panel._body_editor is popup
        assert popup.isVisible()
        assert popup.is_dirty()
        assert popup.editor.toPlainText() == "Updated node"
        assert panel._current_markdown == original
        QTest.keyClick(popup.editor, Qt.Key_Return, Qt.ControlModifier)
        assert panel._body_editor is None
        assert "Updated node" in panel._current_markdown
    else:
        assert panel._body_editor is None
        assert ("Updated node" in panel._current_markdown if choice == QMessageBox.Save
                else panel._current_markdown == original)


def test_dirty_map_editor_close_preserves_draft_if_prompt_or_save_is_cancelled(panel, monkeypatch):
    assert panel._edit_selected_body()
    popup = panel._body_editor
    popup.editor.setPlainText("## Invalid heading")
    prompts = []
    monkeypatch.setattr(TaskSaveChangesDialog, "question",
                        lambda *args: prompts.append(args) or QMessageBox.Save)
    popup.close()
    assert len(prompts) == 1
    assert popup.isVisible()
    assert popup.is_dirty()
    assert "Use the map controls" in popup.error_label.text()
    monkeypatch.setattr(TaskSaveChangesDialog, "question", lambda *args: QMessageBox.Cancel)
    assert not panel.close()
    assert panel.isVisible()
    assert popup.isVisible()
    assert popup.editor.toPlainText() == "## Invalid heading"
    monkeypatch.setattr(TaskSaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    assert panel.close()
    assert panel._body_editor is None


@pytest.mark.parametrize("mode", ["normal", "vi_insert", "vi_navigation"])
@pytest.mark.parametrize("key", [Qt.Key_Return, Qt.Key_Enter])
def test_enter_on_map_image_edits_text_without_opening_image_editor(panel, tmp_path, monkeypatch, mode, key):
    from PySide6.QtGui import QImage, QTextCursor

    monkeypatch.setattr(config, "get_active_vault", lambda: str(tmp_path))
    monkeypatch.setattr(config, "load_vi_mode_enabled", lambda: mode != "normal")
    image = QImage(300, 200, QImage.Format_RGB32)
    image.fill(Qt.red)
    assert image.save(str(tmp_path / "image.png"))
    panel.set_content("/Page.md", "# Root\n\n## Details\n\n![image](./image.png)\n")
    panel._set_selected_node(next(node for node in panel._collect_nodes(panel._latest_root) if node.label == "Details"))
    assert panel._edit_selected_body()
    popup = panel._body_editor
    QTest.qWait(250)
    assert "\ufffc" in popup.editor.toPlainText()
    assert not popup.is_dirty()
    if mode == "vi_insert":
        popup.editor._enter_vi_insert_mode()
    opens = []
    monkeypatch.setattr(popup.editor, "_open_image_editor", lambda *args: opens.append(args))
    cursor = popup.editor.textCursor()
    cursor.setPosition(popup.editor.toPlainText().index("\ufffc") + 1)
    popup.editor.setTextCursor(cursor)
    blocks_before = popup.editor.document().blockCount()
    QTest.keyClick(popup.editor, key)
    assert not opens
    if mode == "vi_navigation":
        assert popup.editor.document().blockCount() == blocks_before
        assert not popup.is_dirty()
    else:
        assert popup.editor.document().blockCount() == blocks_before + 1
        assert popup.is_dirty()
    QTest.keyClick(popup.editor, Qt.Key_Return, Qt.ControlModifier)
    assert panel._body_editor is None
    assert "![image](./image.png)" in panel._current_markdown
