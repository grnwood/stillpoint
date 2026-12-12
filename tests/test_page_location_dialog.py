from pathlib import Path

from PySide6.QtCore import QPoint, QUrl
from PySide6.QtGui import QAction, QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu

from sp.app.ui.page_location_dialog import (
    PageLocation, PageLocationDialog, editor_page_location, local_page_location, location_diagram,
)


def test_location_uses_parent_and_child_titles_and_unsaved_current_title(tmp_path):
    parent = tmp_path / "projects" / "projects.md"
    current = parent.parent / "alpha" / "alpha.md"
    child = current.parent / "research" / "research.md"
    for path, title in ((parent, "All Projects"), (current, "Saved title"), (child, "Research & Evidence")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {title}\n")
    location = local_page_location(tmp_path, current, "# Working title\n")
    assert location.parents == ["All Projects"]
    assert location.current == "Working title"
    assert location.children == ["Research & Evidence"]
    assert location.parent_paths == ["/projects/projects.md"]
    assert location.child_paths == ["/projects/alpha/research/research.md"]
    diagram = "\n".join(text for text, _ in location_diagram(location))
    assert "All Projects\n    └── Working title  ◀ YOU ARE HERE\n        └── Research & Evidence" in diagram


def test_vault_root_page_shows_top_level_pages(tmp_path):
    root_page = tmp_path / tmp_path.name / f"{tmp_path.name}.md"
    child = tmp_path / "Child" / "Child.md"
    for path, title in ((root_page, "Home"), (child, "Child page")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {title}\n")
    location = local_page_location(tmp_path, root_page)
    assert location.parents == []
    assert location.current == "Home"
    assert location.children == ["Child page"]


def test_location_dialog_escapes_titles_and_copies_full_diagram(qapp):
    location = PageLocation("Vault", "Projects/Projects.md", [], "<script> & stuff", ["Child"])
    dialog = PageLocationDialog(location)
    try:
        text = dialog.diagram.toPlainText()
        assert "<script> & stuff  ◀ YOU ARE HERE" in text
        assert "└── Child" in text
        marker = dialog.diagram.document().find("YOU ARE HERE")
        marker_format = marker.charFormat()
        assert marker_format.background().color() == dialog.palette().highlight().color()
        assert marker_format.foreground().color().name() in {"#000000", "#ffffff"}
        assert marker_format.fontWeight() >= 700
        dialog._copy_diagram()
        assert qapp.clipboard().text() == text
    finally:
        dialog.close()


def _trigger_location(menu):
    actions = [action for action in menu.actions() if action.text() == "Where am I?"]
    assert len(actions) == 1
    actions[0].trigger()
    menu.deleteLater()


def test_stillpoint_reading_and_edit_menus_open_location(main_window, monkeypatch):
    shown = []
    monkeypatch.setattr(PageLocationDialog, "exec", lambda dialog: shown.append(dialog.diagram.toPlainText()))
    main_window._open_file("/PageA/PageA.md")
    menu = QMenu()
    main_window.editor._add_view_mode_actions(menu)
    _trigger_location(menu)
    main_window._set_reading_view_enabled(True)
    _trigger_location(main_window.reading_view.browser.createStandardContextMenu())
    assert len(shown) == 2
    assert all("PageA  ◀ YOU ARE HERE" in diagram and "Child1" in diagram for diagram in shown)
    assert main_window._reading_view_enabled


def test_folder_navigator_reading_edit_and_source_menus(tmp_path, monkeypatch, qapp):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    shown = []
    monkeypatch.setattr(PageLocationDialog, "exec", lambda dialog: shown.append(dialog.diagram.toPlainText()))
    page, source = tmp_path / "note.md", tmp_path / "example.py"
    page.write_text("# My note\n")
    source.write_text("print('hello')\n")
    window = Window(tmp_path)
    monkeypatch.setattr(window, "_review_dirty", lambda tabs: True)
    try:
        window.open_file(page)
        assert any(action.text() == "Where am I?" for action in window._collect_command_actions())
        tab = window.active_tab()
        _trigger_location(window._create_editor_context_menu(tab, QPoint()))
        tab.set_reading_view(True)
        _trigger_location(tab.reading_view.browser.createStandardContextMenu())
        assert tab.reading_view_enabled
        window.open_file(source)
        _trigger_location(window._create_editor_context_menu(window.active_tab(), QPoint()))
        assert len(shown) == 3
        assert "My note  ◀ YOU ARE HERE" in shown[0]
        assert "My note  ◀ YOU ARE HERE" in shown[1]
        assert "example  ◀ YOU ARE HERE" in shown[2]
    finally:
        window.close()


def test_remote_location_reads_direct_children_without_local_files(qapp, tmp_path):
    from sp.app.ui.markdown_editor import MarkdownEditor

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"tree": [{"path": "/Projects/Alpha", "children": [{"name": "Research"}]}]}

    class Client:
        def get(self, url, params):
            assert url == "/api/vault/tree"
            assert params["path"] == "/Projects/Alpha"
            assert params["recursive"] == "false"
            return Response()

    editor = MarkdownEditor()
    try:
        editor.set_context(str(tmp_path), "/Projects/Alpha/Alpha.md")
        editor.set_markdown("# Active title\n")
        editor._remote_mode = True
        editor._http_client = Client()
        location = editor_page_location(editor)
        assert location.current == "Active title"
        assert location.parents == ["Projects"]
        assert location.children == ["Research"]
        assert location.child_paths == ["/Projects/Alpha/Research/Research.md"]
    finally:
        editor.close()


def test_colon_breadcrumb_steps_link_to_actual_pages(tmp_path, qapp):
    from PySide6.QtCore import Qt

    parent = tmp_path / "Journal" / "Journal.md"
    current = parent.parent / "asdf" / "asdf.md"
    for path in (parent, current):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# A title different from the filename\n")
    dialog = PageLocationDialog(local_page_location(tmp_path, current))
    try:
        document = QTextDocument()
        document.setHtml(dialog.path_label.text())
        assert document.toPlainText() == ":Journal:asdf"
        import re
        keys = re.findall(r'href="([^"]+)"', dialog.path_label.text())
        assert [dialog._link_targets[key] for key in keys] == ["/Journal/Journal.md", "/Journal/asdf/asdf.md"]
        dialog.show()
        qapp.processEvents()
        # Click the child in the diagram, through QTextBrowser's real anchor handling.
        cursor = dialog.diagram.document().find("YOU ARE HERE")
        cursor.setPosition(cursor.selectionStart() - 10)
        # The title is long enough that this lands inside the linked page title.
        position = dialog.diagram.cursorRect(cursor).center()
        assert dialog.diagram.anchorAt(position)
        QTest.mouseClick(dialog.diagram.viewport(), Qt.LeftButton, pos=position)
        assert dialog.selected_path == "/Journal/asdf/asdf.md"
    finally:
        dialog.close()


def test_location_tree_and_breadcrumb_load_stillpoint_pages(main_window, monkeypatch):
    main_window._open_file("/PageA/PageA.md")
    main_window._set_reading_view_enabled(True)

    def click_child(dialog):
        key = next(key for key, path in dialog._link_targets.items() if path == "/PageA/Child1/Child1.md")
        dialog.diagram.anchorClicked.emit(QUrl(key))

    monkeypatch.setattr(PageLocationDialog, "exec", click_child)
    _trigger_location(main_window.reading_view.browser.createStandardContextMenu())
    assert main_window.current_path == "/PageA/Child1/Child1.md"
    assert main_window._reading_view_enabled

    def click_parent(dialog):
        key = next(key for key, path in dialog._link_targets.items() if path == "/PageA/PageA.md")
        dialog.path_label.linkActivated.emit(key)

    monkeypatch.setattr(PageLocationDialog, "exec", click_parent)
    _trigger_location(main_window.reading_view.browser.createStandardContextMenu())
    assert main_window.current_path == "/PageA/PageA.md"
    assert main_window._reading_view_enabled


def test_location_links_load_folder_navigator_pages(tmp_path, monkeypatch, qapp):
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    parent = tmp_path / "Journal" / "Journal.md"
    child = parent.parent / "asdf" / "asdf.md"
    for path in (parent, child):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {path.stem}\n")
    window = Window(tmp_path)
    monkeypatch.setattr(window, "_review_dirty", lambda tabs: True)
    try:
        window.open_file(parent)
        window.active_tab().set_reading_view(True)

        def click_child(dialog):
            key = next(key for key, path in dialog._link_targets.items() if path == "/Journal/asdf/asdf.md")
            dialog.diagram.anchorClicked.emit(QUrl(key))

        monkeypatch.setattr(PageLocationDialog, "exec", click_child)
        _trigger_location(window.active_tab().reading_view.browser.createStandardContextMenu())
        assert window.active_tab().path == child
        assert window.active_tab().reading_view_enabled

        def click_parent(dialog):
            key = next(key for key, path in dialog._link_targets.items() if path == "/Journal/Journal.md")
            dialog.path_label.linkActivated.emit(key)

        monkeypatch.setattr(PageLocationDialog, "exec", click_parent)
        _trigger_location(window.active_tab().reading_view.browser.createStandardContextMenu())
        assert window.active_tab().path == parent
        assert window.active_tab().reading_view_enabled
    finally:
        window.close()


def test_location_vi_shortcut_in_folder_navigator(tmp_path, monkeypatch, qapp):
    from PySide6.QtCore import Qt
    from sp.app.folder_navigator.window import Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    folder = tmp_path / "project"
    folder.mkdir()
    source = folder / "script.py"
    source.write_text("print('hello')\n", encoding="utf-8")
    page = folder / "guide.md"
    page.write_text("# Guide\n", encoding="utf-8")
    shown = []
    monkeypatch.setattr(PageLocationDialog, "exec", lambda dialog: shown.append(dialog.diagram.toPlainText()))

    window = Window(tmp_path)
    try:
        window.show()
        window.tree.vi_enabled = True
        window.reveal_tree(folder)
        QTest.keyClick(window.tree, Qt.Key_V, Qt.ShiftModifier)
        assert "project  ◀ YOU ARE HERE" in shown[-1]
        assert "script.py" in shown[-1]

        window.open_file(source, pinned=True)
        editor = window.active_tab().editor
        editor.set_vi_mode_enabled(True)
        editor.setFocus()
        QTest.keyClick(editor, Qt.Key_V, Qt.ShiftModifier)
        assert "script  ◀ YOU ARE HERE" in shown[-1]

        window.open_file(page, pinned=True)
        tab = window.active_tab()
        tab.editor.set_vi_mode_enabled(True)
        tab.set_reading_view(True)
        QTest.keyClick(tab.reading_view.browser, Qt.Key_V, Qt.ShiftModifier)
        assert "Guide  ◀ YOU ARE HERE" in shown[-1]

        window.findChild(QAction, "whereAmIAction").trigger()
        assert len(shown) == 4
    finally:
        window.close()


def test_location_command_palette_and_vi_shortcut(main_window, monkeypatch):
    from PySide6.QtCore import Qt

    shown = []
    monkeypatch.setattr(PageLocationDialog, "exec", lambda dialog: shown.append(dialog.diagram.toPlainText()))
    main_window._open_file("/PageA/PageA.md")
    actions = [action for label, action in main_window._collect_menu_actions()
               if label == "View / Where am I?"]
    assert len(actions) == 1
    actions[0].trigger()
    main_window.editor.set_vi_mode_enabled(True)
    QTest.keyClick(main_window.editor, Qt.Key_V, Qt.ShiftModifier)
    main_window._set_reading_view_enabled(True)
    main_window.reading_view.browser.set_vi_state(True)
    QTest.keyClick(main_window.reading_view.browser, Qt.Key_V, Qt.ShiftModifier)
    assert len(shown) == 3
    assert all("PageA  ◀ YOU ARE HERE" in diagram for diagram in shown)


def test_location_keyboard_selection_starts_at_current_page_and_opens_child(qapp):
    from PySide6.QtCore import Qt

    location = PageLocation("Vault", "Parent/Here/Here.md", ["Parent"], "Here", ["Child"],
                            parent_paths=["/Parent/Parent.md"],
                            child_paths=["/Parent/Here/Child/Child.md"], root_path="/")
    dialog = PageLocationDialog(location)
    try:
        dialog.show()
        qapp.processEvents()
        browser = dialog.diagram
        assert browser.textCursor().blockNumber() == 2
        QTest.keyClick(browser, Qt.Key_Up)
        assert browser.textCursor().blockNumber() == 1
        QTest.keyClick(browser, Qt.Key_K)
        QTest.keyClick(browser, Qt.Key_K)
        assert browser.textCursor().blockNumber() == 0
        QTest.keyClick(browser, Qt.Key_J)
        QTest.keyClick(browser, Qt.Key_Down)
        QTest.keyClick(browser, Qt.Key_J)
        QTest.keyClick(browser, Qt.Key_Down)
        assert browser.textCursor().blockNumber() == 3
        QTest.keyClick(browser, Qt.Key_Return)
        assert dialog.selected_path == "/Parent/Here/Child/Child.md"
    finally:
        dialog.close()


def test_location_keyboard_skips_unavailable_pages_and_empty_child_note(qapp):
    from PySide6.QtCore import Qt

    dialog = PageLocationDialog(PageLocation("Vault", "Here.md", [], "Here", []))
    try:
        QTest.keyClick(dialog.diagram, Qt.Key_K)
        QTest.keyClick(dialog.diagram, Qt.Key_J)
        QTest.keyClick(dialog.diagram, Qt.Key_Down)
        assert dialog.diagram.textCursor().blockNumber() == 1
        QTest.keyClick(dialog.diagram, Qt.Key_Enter)
        assert dialog.selected_path == "/Here.md"
    finally:
        dialog.close()


def test_location_links_use_editor_theme_link_color(qapp, monkeypatch):
    from PySide6.QtGui import QColor
    from sp.app.ui import page_location_dialog

    original = page_location_dialog.theme_color
    monkeypatch.setattr(page_location_dialog, "theme_color",
                        lambda key, default: QColor("#83caff") if key == "markdown_editor.syntax.link"
                        else original(key, default))
    dialog = PageLocationDialog(PageLocation("Vault", "Here.md", [], "Here", []))
    try:
        assert "#83caff" in dialog.path_label.text()
        cursor = dialog.diagram.document().find("Here")
        assert cursor.charFormat().foreground().color().name() == "#83caff"
    finally:
        dialog.close()


def test_location_is_frameless_popup_with_escape_dismissal(qapp):
    from PySide6.QtCore import Qt

    dialog = PageLocationDialog(PageLocation("Vault", "Here.md", [], "Here", []))
    try:
        assert dialog.windowType() == Qt.Popup
        assert dialog.windowFlags() & Qt.FramelessWindowHint
        assert dialog.windowFlags() & Qt.NoDropShadowWindowHint
        dialog.show()
        qapp.processEvents()
        QTest.keyClick(dialog.diagram, Qt.Key_Escape)
        assert not dialog.isVisible()
        assert dialog.selected_path is None
    finally:
        dialog.close()
